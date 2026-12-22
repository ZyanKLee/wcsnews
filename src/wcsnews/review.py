"""Der Prüfer: liest die letzten Beiträge eines Kandidaten und stuft ihn ein.

Stufe 1 sind Regeln ohne Modell. Sie entscheiden die klaren Fälle:
  ablehnen  Adresse auf der Blocklist, seit einem Jahr kein Beitrag, über 40 % Werbung
  ok        unter 10 % Werbung und ein Beleg für den DACH-Raum
Alles dazwischen ist ein Grenzfall. Ihn beurteilt Stufe 2, die Copilot-CLI (siehe copilot.py).
Ist sie nicht erreichbar, wartet der Fund bis zum nächsten Lauf ("wait"), er kommt nie ungeprüft durch.
Die Werbeerkennung ist dieselbe wie im täglichen Feed (ADVERTISING in feeds.py).
"""

import html
import json
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from .candidates import Candidate, ReviewerUnavailable, is_person
from .feeds import ADVERTISING, SourceUnavailable, TemporaryFailure, fetch_source
from .geo import COUNTRIES, STATES, normalize_city

REJECT_ABOVE, OK_BELOW = 0.40, 0.10  # Anteil der Beiträge mit Werbung
SAMPLE, MIN_SAMPLE = 20, 5  # so viele Beiträge zählen, so viele braucht ein klares Urteil
ACTIVE_DAYS = 365
GERMAN_SHARE = 0.15  # Anteil häufiger deutscher Wörter, ab dem ein Text als deutsch gilt
GERMAN_WORDS = {
    "der", "die", "das", "und", "ist", "nicht", "ein", "eine", "mit", "für", "von", "zu", "den", "im", "auf",
    "wir", "ihr", "du", "ich", "es", "sich", "auch", "dem", "des", "wie", "bei", "aus", "oder", "am", "zum",
    "zur", "als", "nach", "über", "mehr", "noch", "wird", "sind", "dein", "deine", "euch", "unser",
}  # fmt: skip
WCS = re.compile(r"\bwcs\b|west[ -]?coast|westie|swing", re.IGNORECASE)  # Hinweis, dass es um diesen Tanz geht
# Titel der Zwischenseiten, mit denen Server Programme abwehren. Der Inhalt dahinter bleibt dem Lauf verborgen.
# Er umgeht die Abwehr nicht, sondern sagt auf der Karte, dass er die Seite nicht lesen konnte.
CHALLENGE = re.compile(r"<title[^>]*>\s*(one moment, please|just a moment|attention required|checking your browser"
                       r"|einen moment,? bitte|bot verification|ddos-guard)", re.IGNORECASE)
# Hinweise auf ein Geschäft: Tanzschule, Bildungsträger, Festival, Preise. Dann entscheidet das Modell.
COMMERCIAL = re.compile(r"tanzschul|tanzstudio|dance ?(school|studio)|\badtv\b|volkshochschul|\bvhs\b|bildungswerk|festival"
                        r"|\bkurs|unterricht|\bclasses\b|\blessons?\b|preise|tickets?\b|warenkorb|€|\bCHF\b", re.IGNORECASE)
IMPRINT = re.compile(r"""href=["']([^"'#]*(?:impressum|imprint|legal-notice)[^"'#]*)["']""", re.IGNORECASE)
LEGAL = re.compile(r".{0,60}(?:tanzschule|\bGmbH\b|\bGbR\b|\bUG\b|\be\. ?K\.|\bInhaber|Einzelunternehm|Kleinunternehm|Umsatzsteuer"
                   r"|\be\. ?V\.|Vereinsregister|gemeinnützig).{0,40}", re.IGNORECASE)
CLUB = re.compile(r".{0,60}(?:\be\. ?V\.|gemeinnützig|Vereinssatzung|Mitgliederversammlung).{0,40}")
EXCERPT = 2000  # so viele Zeichen der Startseite liest das Modell
EVENTS_FACT = "Termine, etwa"  # Kartenzeile mit Titeln aus den Kalendern, belegt auch den Tanz
COUNTRY_WORDS = re.compile(r"deutschland|österreich|schweiz|germany|austria|switzerland|\bdach\b", re.IGNORECASE)


@dataclass(frozen=True)
class Review:
    verdict: str  # ok | reject | wait (und zwischendurch borderline)
    reason: str = ""
    note: str = ""  # Hinweis für die Karte, etwa „Grenzfall: …“
    facts: dict[str, str] = field(default_factory=dict)
    titles: list[str] = field(default_factory=list)
    excerpt: str = ""  # Anfang der Startseite, nur für das Modell, nicht für die Karte
    clubs: list[str] = field(default_factory=list)  # Stellen, an denen die Startseite einen Verein nennt, ebenso
    legal: list[str] = field(default_factory=list)  # Stellen zur Rechtsform aus dem Impressum, ebenso


Judge = Callable[[Candidate, Review], tuple[str, str]]  # (ok | reject, ein Satz Begründung)


def load_blocklist(path: Path, key: str = "hosts") -> list[str]:
    """Adressen aus data/blocklist.toml: hosts (immer ablehnen) oder skip_hosts (gar nicht erst vorschlagen)."""
    path = Path(path)
    return tomllib.loads(path.read_text(encoding="utf-8")).get(key, []) if path.exists() else []


def load_places(path: Path) -> set[str]:
    """Städte, die der Lauf schon kennt (geocache.json)."""
    path = Path(path)
    return {city for city, where in json.loads(path.read_text(encoding="utf-8")).items() if where} if path.exists() else set()


def blocked(url: str, hosts: list[str]) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in hosts)


def german_share(text: str) -> float:
    words = re.findall(r"[a-zäöüß]+", text.lower())
    return sum(w in GERMAN_WORDS for w in words) / len(words) if words else 0.0


def find_place(text: str, places: set[str]) -> str:
    """Die erste bekannte Stadt, die im Text vorkommt (längste Namen zuerst). Leer, wenn keine."""
    for city in sorted(places, key=len, reverse=True):
        if len(city) >= 4 and re.search(rf"\b{re.escape(city)}\b", text):
            return city
    return ""


def dach_evidence(c: Candidate, text: str, places: set[str]) -> str:
    """Womit sich der Bezug zum deutschsprachigen Raum belegen lässt. Leer: gar nicht."""
    region = c.region.strip()
    if region and (normalize_city(region) in places or region.lower() in COUNTRIES | STATES):
        return f"Ort {region}"
    if found := COUNTRY_WORDS.search(text):
        return f"Erwähnung „{found.group(0)}“"
    if city := find_place(text, places):
        return f"Ort {city} erwähnt"
    return "deutschsprachig" if german_share(text) >= GERMAN_SHARE else ""


def _get(client: httpx.Client, url: str) -> str:
    try:
        response = client.get(url)
        response.raise_for_status()
    except TemporaryFailure:
        raise
    except httpx.HTTPError as error:
        raise SourceUnavailable(f"{url}: {error}") from error
    return response.text


def _page_text(client: httpx.Client, url: str) -> str | None:
    """Der Text der Seite, oder None, wenn der Server statt der Seite seine Bot-Abwehr schickt."""
    markup = _get(client, url)
    return None if CHALLENGE.search(markup) else _strip(markup)


def _strip(markup: str) -> str:
    markup = re.sub(r"<(script|style)\b.*?</\1\s*>", " ", markup, flags=re.IGNORECASE | re.DOTALL)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", markup))).strip()


def _source(c: Candidate) -> dict | None:
    """Der Feed, den der Lauf lesen würde (mit Werbung, damit sie sich zählen lässt)."""
    if c.kind == "youtube":
        return {"name": c.name, "youtube": c.youtube, "review": True}
    if c.kind in {"blog", "podcast"}:
        return {"name": c.name, "url": c.url, "kind": "news" if c.kind == "blog" else "podcast", "review": True}
    if c.kind == "community" and c.feed:
        return {"name": c.name, "url": c.feed, "kind": "news", "review": True}
    return None


def assess(client: httpx.Client, c: Candidate, today: date, places: set[str], hosts: list[str]) -> Review:
    """Stufe 1: Regeln ohne Modell. Das Ergebnis ist ok, reject, borderline oder wait."""
    if any(blocked(u, hosts) for u in (c.url, c.feed) if u):
        return Review("reject", "Verkaufs- oder Werbeplattform (Blocklist)")
    try:
        if c.kind == "calendar":
            return _assess_calendar(client, c, places)
        source = _source(c)
        if source is None:
            return _assess_page(client, c, places)
        posts = sorted(fetch_source(client, source), key=lambda i: i.published, reverse=True)[:SAMPLE]
    except (SourceUnavailable, TemporaryFailure) as error:
        return Review("wait", f"nicht erreichbar: {error}")
    if not posts or (today - posts[0].published_at.date()).days > ACTIVE_DAYS:
        if c.kind == "community":  # die Seite kann leben, auch wenn ihr Feed still ist: Copilot entscheidet
            return Review("borderline", facts={"Feed": f"seit über {ACTIVE_DAYS} Tagen kein Beitrag", "Prüfung": "Regeln"})
        return Review("reject", f"seit über {ACTIVE_DAYS} Tagen kein Beitrag")
    flagged = [p for p in posts if ADVERTISING.search(f"{p.title} {p.summary}")]
    share = len(flagged) / len(posts)
    text = " ".join(f"{p.title} {p.summary}" for p in posts) + f" {c.name} {c.description}"
    evidence = dach_evidence(c, text, places)
    facts = {
        "Beiträge geprüft": str(len(posts)),
        "Werbeanteil": f"{len(flagged)} von {len(posts)} ({round(share * 100)} %)",
        "Letzter Beitrag": posts[0].published_at.date().isoformat(),
        "DACH-Beleg": evidence or "keiner gefunden",
        "Prüfung": "Regeln",
    }
    about_wcs = bool(WCS.search(f"{text} {c.facts.get(EVENTS_FACT, '')}"))
    if not about_wcs:
        facts["West Coast Swing"] = "kein Beitrag nennt ihn"
    if flagged:
        facts["Auffällige Titel"] = " · ".join(p.title for p in flagged[:3])
    titles = [p.title for p in posts if p not in flagged][:3]
    if share > REJECT_ABOVE and len(posts) >= MIN_SAMPLE:
        return Review("reject", f"überwiegend Werbung ({round(share * 100)} % der letzten {len(posts)} Beiträge)", facts=facts, titles=titles)
    clear = len(posts) >= MIN_SAMPLE and share < OK_BELOW and evidence and about_wcs
    return Review("ok" if clear else "borderline", facts=facts, titles=titles)


def _assess_page(client: httpx.Client, c: Candidate, places: set[str]) -> Review:
    """Seite ohne Feed: nur der Text der Startseite lässt sich auf Werbung prüfen."""
    text = _page_text(client, c.url)
    if text is None:
        return Review("borderline", facts={"Startseite": "nicht lesbar (Bot-Abwehr), bitte selbst ansehen",
                                           "DACH-Beleg": dach_evidence(c, c.description, places) or "keiner gefunden", "Prüfung": "Regeln"})
    hits = ADVERTISING.findall(text)
    evidence = dach_evidence(c, f"{text} {c.description}", places)
    facts = {"Werbebegriffe auf der Startseite": str(len(hits)), "DACH-Beleg": evidence or "keiner gefunden",
             "Prüfung": "Regeln"}
    about_wcs = bool(WCS.search(f"{text} {c.facts.get(EVENTS_FACT, '')}"))
    if not about_wcs:
        facts["West Coast Swing"] = "die Startseite nennt ihn nicht"
    return Review("ok" if not hits and evidence and about_wcs else "borderline", facts=facts)


def _assess_calendar(client: httpx.Client, c: Candidate, places: set[str]) -> Review:
    text = _get(client, c.url)  # iCal ist Text, kein HTML
    events = text.count("BEGIN:VEVENT")
    if "BEGIN:VCALENDAR" not in text or events == 0:
        return Review("reject", "kein lesbarer Kalender mit Terminen")
    evidence = dach_evidence(c, text[:20000], places)
    facts = {"Termine im Kalender": str(events), "DACH-Beleg": evidence or "keiner gefunden", "Prüfung": "Regeln"}
    return Review("ok" if evidence else "borderline", facts=facts)


def _look_at_site(client: httpx.Client, c: Candidate, review: Review) -> Review:
    """Kommerzielle Tanzschulen, Bildungsträger und Festivals gehören nicht in die Community-Sammlung. Ob eine Seite
    dazu zählt, erkennt keine Regel sicher (auch Vereine geben Kurse): Beim kleinsten Hinweis entscheidet das Modell.
    Die Rechtsform steht im Impressum, die Startseite nennt sie oft nicht."""
    text, legal = "", []
    try:
        markup = _get(client, c.url)
        if not CHALLENGE.search(markup):
            text = _strip(markup)
            if imprint := IMPRINT.search(markup):
                legal = LEGAL.findall(_page_text(client, urljoin(c.url, html.unescape(imprint.group(1)))) or "")[:6]
    except (SourceUnavailable, TemporaryFailure, httpx.InvalidURL):
        pass  # die Karte nennt schon, was fehlt
    hint = COMMERCIAL.search(" ".join([c.name, c.url, c.description, text, *legal]))
    return replace(review, verdict="borderline" if hint else review.verdict, excerpt=text[:EXCERPT],
                   clubs=CLUB.findall(text)[:5], legal=legal)


def check(c: Candidate, client: httpx.Client, judge: Judge | None, places: set[str], hosts: list[str], today: date) -> Review:
    """Stufe 1, bei Grenzfällen dazu Stufe 2. Ohne erreichbares Modell wartet der Grenzfall."""
    if is_person(c) and not blocked(c.url, hosts):  # die Regeln gelten Seiten von Gruppen; über Personen urteilt der Inhaber
        return Review("ok", facts={"Prüfung": "Name aus einer Ankündigung; Profil und Bezug zum DACH-Raum bitte selbst ansehen"})
    review = assess(client, c, today, places, hosts)
    if c.kind == "community" and review.verdict in {"ok", "borderline"}:
        review = _look_at_site(client, c, review)
    if review.verdict != "borderline":
        return review
    try:
        if judge is None:
            raise ReviewerUnavailable("kein Sprachmodell eingerichtet")
        verdict, reason = judge(c, review)
    except ReviewerUnavailable as error:
        return replace(review, verdict="wait", reason=str(error))
    facts = {**review.facts, "Prüfung": "Regeln und Copilot"}
    if verdict == "ok":
        return replace(review, verdict="ok", note=f"Grenzfall: {reason}", facts=facts)
    return replace(review, verdict="reject", reason=reason, facts=facts)
