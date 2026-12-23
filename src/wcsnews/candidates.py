"""Neue Quellen: Vorschlag als Issue, Freigabe per Kommentar, Aufnahme per Pull Request.

Ablauf
  propose   legt für einen Kandidaten ein Issue mit einer Karte an (höchstens MAX_OPEN offene).
  „ok“      im Issue: accept legt einen Pull Request mit dem fertigen Eintrag an. Gemergt wird von Hand.
  „nein“    im Issue (oder Schließen ohne Kommentar): reject trägt den Fund in data/rejected.toml ein,
            damit er nie wiederkehrt.

Reagieren darf nur der Inhaber des Repositories. Das Issue trägt den Kandidaten als Kommentar im
Text, daraus liest der Lauf ihn wieder. Der Text stammt aus dem Netz und gilt als Daten, nie als Befehl.
"""

import json
import re
import subprocess
import tomllib
import unicodedata
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import date
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

import httpx

from . import community
from .calendars import load_calendars
from .event_types import load_event_types
from .own_events import load_own_events

MAX_OPEN = 5
# Wie viele Kandidaten ein Lauf je freiem Platz prüfen darf, bevor er aufgibt, und wie viele insgesamt.
# Schätzung: Von etwa fünf geprüften Funden besteht einer. Nach den ersten Läufen anhand der Zahlen anpassen.
CHECKS_PER_SLOT, MAX_CHECKS = 5, 30
LABEL, ACCEPTED, REJECTED = "kandidat", "angenommen", "abgelehnt"
# Art des Kandidaten -> (Datei, Anzeigename)
KINDS = {
    "youtube": ("sources.toml", "YouTube-Kanal"),
    "blog": ("sources.toml", "Blog oder Microblog"),
    "podcast": ("sources.toml", "Podcast"),
    "community": ("community.toml", "Community-Seite"),
    "calendar": ("calendars.toml", "Kalender (iCal)"),
}
SOURCE_KINDS = {"news", "video", "reel", "podcast"}
YOUTUBE_ID = re.compile(r"UC[\w-]{22}")
MARKER = re.compile(r"<!-- wcsnews-candidate (.*?) -->", re.DOTALL)
YES = re.compile(r"^(ok|okay|ja|yes)\W*$", re.IGNORECASE)
NO = re.compile(r"^(nein|nee|nö|no)\b[\s,.:;!–—-]*(weil\b[\s,:]*)?(?P<reason>.*)$", re.IGNORECASE | re.DOTALL)
HINT = (
    "Ich verstehe `ok` (Pull Request anlegen) und `nein` oder `nein, weil …` (ablehnen, für immer). "
    "Einen Änderungswunsch beschreiben Sie in einem Satz, etwa „Ort ist Linz“."
)


class ReviewerUnavailable(Exception):
    """Das Sprachmodell antwortet nicht oder unbrauchbar. Der Fund oder der Kommentar wartet."""


class Outcome(NamedTuple):
    status: str  # issue | skipped | rejected | waiting
    message: str


@dataclass(frozen=True)
class Candidate:
    kind: str  # Schlüssel aus KINDS
    name: str
    url: str = ""  # Seite, Feed oder iCal-Datei; bei YouTube der Kanal
    youtube: str = ""  # Kanal-ID (UC…), nur bei kind = youtube
    region: str = ""  # Ort, Pflicht bei community und calendar
    lang: str = "de"
    description: str = ""
    site_kind: str = "community"  # nur bei kind = community: community, club, dancer, event, info
    feed: str = ""  # nur bei kind = community: Feed der Seite
    facts: dict[str, str] = field(default_factory=dict)  # zusätzliche Zeilen der Karte (Fundort, Werbeanteil …)
    titles: list[str] = field(default_factory=list)  # Beispieltitel für die Karte
    sources: list[str] = field(default_factory=list)  # Ankündigungen einer Person, Stoff für die Beschreibung
    note: str = ""  # Hinweis ganz oben auf der Karte, etwa „Grenzfall: …“

    @classmethod
    def from_dict(cls, data: dict) -> "Candidate":
        return cls(**{k: v for k, v in data.items() if k in {f.name for f in fields(cls)}})


def is_person(c: Candidate) -> bool:
    return c.kind == "community" and c.site_kind == "dancer"


def label(c: Candidate) -> str:
    return community.KIND_LABELS["dancer"] if is_person(c) else KINDS[c.kind][1]


def fold(text: str) -> str:
    """Kleinschreibung ohne Akzente und Umlautpunkte, zum Vergleichen von Namen."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(ch))


def mentions(text: str, name: str) -> bool:
    """Nennt der Text diese Person? Groß- und Kleinschreibung zählen nicht, und bei Paaren darf der Nachname nur
    einmal stehen: „ERIKA UND TOM LABUDE“ nennt auch Erika Labude."""
    text, name = fold(text), fold(name)
    if name in text:
        return True
    first, _, last = name.partition(" ")
    return bool(last) and re.search(rf"\b{re.escape(first)}\s+(?:&|\+|und|and)\s+[\w-]+\s+{re.escape(last)}\b", text) is not None


def person_ids(name: str) -> set[str]:
    """Kennungen der Personen in einem Namen. „Philipp & Ekaterina Wolff (Instagram)“ sind zwei."""
    name = re.sub(r"\(.*?\)", " ", fold(name))
    parts = [re.findall(r"[a-z0-9]+", part) for part in re.split(r"\s(?:&|\+|und|and)\s", name)]
    parts = [words for words in parts if words]
    return {"person:" + "-".join(words if len(words) > 1 else words + parts[-1][-1:]) for words in parts}


def one_line(text: str, limit: int = 300) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def validate(c: Candidate) -> Candidate:
    """Bereinigt die Felder und weist Unbrauchbares ab. Wirft ValueError."""
    if c.kind not in KINDS:
        raise ValueError(f"Unbekannte Art '{c.kind}'")
    c = Candidate(**{**asdict(c), "name": one_line(c.name, 80), "region": one_line(c.region, 60),
                     "description": one_line(c.description), "lang": one_line(c.lang, 5).lower() or "de"})
    if not c.name:
        raise ValueError("Der Name fehlt")
    for url in (c.url, c.feed):
        if url and not url.startswith("https://"):
            raise ValueError(f"Nur https-Adressen sind erlaubt: {url}")
    if c.kind == "youtube":
        if not YOUTUBE_ID.fullmatch(c.youtube):
            raise ValueError("Die YouTube-Kanal-ID fehlt oder ist ungültig (UC…, 24 Zeichen)")
    elif not c.url and not is_person(c):  # bei Tanzenden darf sie im Issue noch fehlen, siehe accept
        raise ValueError("Die Adresse fehlt")
    if c.kind in {"community", "calendar"} and not c.region:
        raise ValueError("Der Ort fehlt")
    if c.kind == "community" and c.site_kind not in community.KIND_LABELS:
        raise ValueError(f"Unbekannte Art der Seite '{c.site_kind}'")
    return c


# --- Wiedererkennung --------------------------------------------------------------------------


def normalize_url(url: str) -> str:
    parts = urlsplit(url.strip())
    text = (parts.hostname or "").lower().removeprefix("www.") + parts.path.rstrip("/").lower()
    return f"{text}?{parts.query}" if parts.query else text


def identities(c: Candidate) -> set[str]:
    """Woran man einen Kandidaten wiedererkennt: Kanal-ID oder normalisierte Adresse."""
    found = {f"youtube:{c.youtube}"} if c.youtube else set()
    if is_person(c):
        found |= person_ids(c.name)
    return found | {normalize_url(u) for u in (c.url, c.feed) if u}


def _url_identities(url: str) -> set[str]:
    channel = re.search(r"channel_id=(UC[\w-]{22})", url)
    return {f"youtube:{channel.group(1)}"} if channel else {normalize_url(url)}


def load_rejected(path: Path) -> list[dict]:
    path = Path(path)
    return tomllib.loads(path.read_text(encoding="utf-8")).get("rejected", []) if path.exists() else []


def known_identities(data: Path) -> set[str]:
    """Alles, was schon in den Quellen steht oder abgelehnt wurde."""
    found: set[str] = set()
    for s in tomllib.loads((data / "sources.toml").read_text(encoding="utf-8")).get("source", []):
        found |= {f"youtube:{s['youtube']}"} if s.get("youtube") else _url_identities(s["url"])
    for s in community.load_sites(data / "community.toml"):
        for url in (s["url"], s.get("feed")):
            found |= _url_identities(url) if url else set()
        if s["kind"] == "dancer":
            found |= person_ids(s["name"])
    for c in load_calendars(data / "calendars.toml"):
        found |= _url_identities(c["url"])
    for r in load_rejected(data / "rejected.toml"):
        found.add(r["id"])
    return found


# --- Einträge in die Datendateien -------------------------------------------------------------


def _q(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)  # JSON-Zeichenketten sind gültiges TOML


def entry_block(c: Candidate) -> tuple[str, str]:
    """Dateiname und TOML-Block, wie ihn die Quelldateien erwarten."""
    if c.kind == "youtube":
        head, rows = "source", [("name", c.name), ("kind", "video"), ("lang", c.lang), ("youtube", c.youtube)]
    elif c.kind in {"blog", "podcast"}:
        head, rows = "source", [("name", c.name), ("kind", "news" if c.kind == "blog" else "podcast"), ("lang", c.lang), ("url", c.url)]
    elif c.kind == "community":
        head = "site"
        rows = [("name", c.name), ("url", c.url), ("region", c.region), ("kind", c.site_kind),
                ("description", c.description), ("feed", c.feed)]
    else:
        head, rows = "calendar", [("name", c.name), ("role", "local"), ("format", "ical"), ("url", c.url),
                                  ("region", c.region)]
    body = "\n".join(f"{key} = {_q(value)}" for key, value in rows if value)
    if c.kind == "community" and (urlsplit(c.url).hostname or "").removeprefix("www.") == "instagram.com":
        body += "\ncheck = false"  # Instagram leitet Programme auf die Anmeldeseite um
    return KINDS[c.kind][0], f"[[{head}]]\n{body}\n"


def _append(path: Path, block: str) -> None:
    new = path.read_text(encoding="utf-8").rstrip("\n") + "\n\n" + block
    tomllib.loads(new)  # wirft, wenn der Block die Datei zerstört
    path.write_text(new, encoding="utf-8")


def _insert(path: Path, block: str, position: int) -> None:
    """Setzt den Block hinter einen vorhandenen. Hingen alle Funde ans Dateiende an, stünden sie an derselben
    Stelle, und nach dem ersten Merge hätte jeder weitere offene PR einen Konflikt."""
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    heads = [n for n, line in enumerate(lines) if line.startswith("[[")]
    if not heads:
        return _append(path, block)
    index = position % len(heads)
    end = heads[index + 1] if index + 1 < len(heads) else len(lines)
    while not lines[end - 1].strip() or lines[end - 1].startswith("#"):  # gehören zum nächsten Block
        end -= 1
    if not lines[end - 1].endswith("\n"):
        lines[end - 1] += "\n"
    new = "".join(lines[:end]) + "\n" + block + "".join(lines[end:])
    tomllib.loads(new)
    path.write_text(new, encoding="utf-8")


def add_entry(data: Path, c: Candidate, position: int = 0) -> str:
    """position: die Nummer des Issues, damit gleichzeitige Funde an verschiedenen Stellen landen."""
    filename, block = entry_block(c)
    _insert(data / filename, block, position)
    return block


def add_rejected(data: Path, c: Candidate, reason: str, today: date) -> None:
    path = data / "rejected.toml"
    if not path.exists():
        path.write_text("# Abgelehnte Funde. Der Lauf schlägt sie nie wieder vor.\n", encoding="utf-8")
    ident = f"youtube:{c.youtube}" if c.youtube else min(person_ids(c.name)) if is_person(c) else normalize_url(c.url)
    rows = [("id", ident), ("name", c.name), ("url", c.url), ("reason", one_line(reason)), ("date", today.isoformat())]
    _append(path, "[[rejected]]\n" + "\n".join(f"{k} = {_q(v)}" for k, v in rows if v) + "\n")


def check_data(data: Path) -> None:
    """Lädt alle Quelldateien mit denselben Prüfungen wie der Lauf. Wirft bei Fehlern."""
    for s in tomllib.loads((data / "sources.toml").read_text(encoding="utf-8"))["source"]:
        if s["kind"] not in SOURCE_KINDS or not (s.get("url") or s.get("youtube")):
            raise ValueError(f"Quelle unbrauchbar: {s.get('name')}")
    known_identities(data)  # lädt community.toml, calendars.toml und rejected.toml
    if (data / "termine.ics").exists():
        load_own_events(data / "termine.ics", load_event_types(data / "event-types.toml"), date.today())


# --- Karte im Issue ---------------------------------------------------------------------------


def _cell(text: str) -> str:
    return one_line(text).replace("|", "\\|").replace("@", "@\u200b")  # keine Erwähnungen, kein Tabellenbruch


def marker(c: Candidate) -> str:
    text = json.dumps(asdict(c), ensure_ascii=True).replace("--", "\\u002d\\u002d").replace(">", "\\u003e")
    return f"<!-- wcsnews-candidate {text} -->"


def read_marker(body: str) -> Candidate:
    found = MARKER.search(body or "")
    if not found:
        raise ValueError("Das Issue enthält keinen Kandidaten")
    return validate(Candidate.from_dict(json.loads(found.group(1))))


def issue_title(c: Candidate) -> str:
    return f"{label(c)}: {one_line(c.name, 80)}"


def issue_body(c: Candidate) -> str:
    where = c.url or (f"https://www.youtube.com/channel/{c.youtube}" if c.youtube else "fehlt noch")
    rows = [("Art", label(c)), ("Adresse", where), ("Ort", c.region), ("Sprache", c.lang), *c.facts.items()]
    lines = [marker(c), ""]
    if c.note:
        lines += [f"> **{_cell(c.note)}**", ""]
    if c.description:
        lines += [_cell(c.description), ""]
    lines += ["| | |", "|---|---|", *(f"| {_cell(k)} | {_cell(v)} |" for k, v in rows if v), ""]
    if c.titles:
        lines += ["**Beispieltitel**", *(f"- {_cell(t)}" for t in c.titles), ""]
    filename, block = entry_block(c)
    fence = "`" * max(3, max((len(run) for run in re.findall(r"`+", block)), default=0) + 1)  # Text kann ``` enthalten
    lines += [f"**Eintrag in `data/{filename}`**", f"{fence}toml", block.rstrip("\n"), fence, "",
              "**Antwort:** Ein Kommentar `ok` legt den Pull Request an. `nein, weil …` lehnt ab und merkt den Fund "
              "für immer vor. Schließen ohne Kommentar lehnt ohne Grund ab."]
    return "\n".join(lines)


def parse_reply(text: str) -> tuple[str, str]:
    """('ok', '') | ('nein', Grund) | ('unklar', '')."""
    text = (text or "").strip()
    if YES.match(text):
        return "ok", ""
    no = NO.match(text)
    if no:
        return "nein", one_line(no.group("reason"))
    return "unklar", ""


# --- GitHub -----------------------------------------------------------------------------------


class GitHub:
    """Die wenigen Aufrufe der REST-Schnittstelle, die dieser Ablauf braucht."""

    def __init__(self, repo: str, token: str, client: httpx.Client | None = None):
        self.repo = repo
        self.http = client or httpx.Client(
            base_url="https://api.github.com", timeout=30,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28"},
        )

    def _call(self, method: str, path: str, **kwargs):
        response = self.http.request(method, f"/repos/{self.repo}{path}", **kwargs)
        response.raise_for_status()
        return response.json() if response.content else None

    def default_branch(self) -> str:
        return self._call("GET", "")["default_branch"]

    def open_candidates(self) -> list[dict]:
        issues = self._call("GET", "/issues", params={"labels": LABEL, "state": "open", "per_page": 100})
        return [i for i in issues if "pull_request" not in i]

    def open_candidate_prs(self) -> list[dict]:
        pulls = self._call("GET", "/pulls", params={"state": "open", "per_page": 100})
        return [p for p in pulls if p["head"]["ref"].startswith("kandidat/")]

    def update_issue(self, number: int, title: str, body: str) -> None:
        self._call("PATCH", f"/issues/{number}", json={"title": title, "body": body})

    def cleanup_prs(self, prefix: str) -> list[dict]:
        """Alle PRs des Aufräumers, auch geschlossene: Ein geschlossener PR heißt „behalten“."""
        found, page = [], 1
        while pulls := self._call("GET", "/pulls", params={"state": "all", "per_page": 100, "page": page}):
            found += [p for p in pulls if p["head"]["ref"].startswith(prefix)]
            page += 1
        return found

    def create_issue(self, title: str, body: str) -> dict:
        return self._call("POST", "/issues", json={"title": title, "body": body, "labels": [LABEL]})

    def comments(self, number: int) -> list[dict]:
        found, page = [], 1
        while batch := self._call("GET", f"/issues/{number}/comments", params={"per_page": 100, "page": page}):
            found += batch
            page += 1
        return found

    def comment(self, number: int, text: str) -> None:
        self._call("POST", f"/issues/{number}/comments", json={"body": text})

    def add_label(self, number: int, label: str) -> None:
        self._call("POST", f"/issues/{number}/labels", json={"labels": [label]})

    def close(self, number: int) -> None:
        self._call("PATCH", f"/issues/{number}", json={"state": "closed", "state_reason": "not_planned"})

    def create_pr(self, head: str, base: str, title: str, body: str) -> dict:
        return self._call("POST", "/pulls", json={"head": head, "base": base, "title": title, "body": body})


class Git:
    """Die wenigen Git-Befehle des Ablaufs. Name und Adresse des Absenders setzt der Workflow."""

    def run(self, *args: str) -> None:
        subprocess.run(["git", *args], check=True)

    def start_branch(self, branch: str) -> None:
        self.run("switch", "-C", branch)

    def reset_to(self, branch: str) -> None:
        """Zurück auf den veröffentlichten Stand, auch wenn ein Fund mittendrin scheiterte."""
        self.run("fetch", "origin", branch)
        self.run("switch", "--discard-changes", branch)
        self.run("reset", "--hard", f"origin/{branch}")

    def back_to(self, branch: str) -> None:
        self.run("switch", branch)

    def publish_branch(self, message: str, branch: str, retry: bool = False) -> None:
        """retry: Der Branch darf vom gescheiterten Versuch stehen, etwa wenn GitHub den Pull Request ablehnte."""
        self.run("add", "data")
        self.run("commit", "-m", message)
        self.run("push", *(["--force"] if retry else []), "-u", "origin", branch)

    def publish_main(self, message: str, main: str) -> None:
        self.run("add", "data")
        self.run("commit", "-m", message)
        for attempt in range(3):
            try:
                self.run("push", "origin", f"HEAD:{main}")
                return
            except subprocess.CalledProcessError:
                if attempt == 2:
                    raise
                self.run("pull", "--rebase")


# --- Ablauf -----------------------------------------------------------------------------------


def free_slots(gh: GitHub, limit: int = MAX_OPEN) -> int:
    """Wie viele neue Funde noch Platz haben. Zuerst zählen die offenen Issues, dann die offenen PRs.

    Ein angenommenes Issue bleibt bis zum Merge offen und zählt schon als Issue; sein PR zählt nicht doppelt.
    Wer vor der Suche nach neuen Quellen nachsieht, ob Platz ist, spart sich die Suche bei 0.
    """
    issues = gh.open_candidates()
    waiting_for_merge = {f"kandidat/{i['number']}" for i in issues}
    prs = [p for p in gh.open_candidate_prs() if p["head"]["ref"] not in waiting_for_merge]
    return max(0, limit - len(issues) - len(prs))


def check_budget(slots: int) -> int:
    """Höchstzahl der Prüfungen eines Laufs. 0 freie Plätze: keine Suche."""
    return min(slots * CHECKS_PER_SLOT, MAX_CHECKS)


def propose(gh: GitHub, data: Path, c: Candidate, limit: int = MAX_OPEN, review: Callable | None = None,
            today: date | None = None, describe: Callable[[Candidate], Candidate] | None = None) -> Outcome:
    """Legt ein Issue an. Mit `review` (siehe review.check) prüft der Prüfer den Fund vorher. Mit `describe`
    (siehe describing.describe) bekommt er eine neue Beschreibung, aber erst, wenn er bestanden hat.

    Zuerst die billigen Prüfungen (bekannt, schon als Issue, kein Platz), dann erst die Beiträge des Kandidaten.
    Ein abgelehnter Fund steht danach in rejected.toml, die Datei muss der Aufrufer noch veröffentlichen.
    """
    c = validate(c)
    if identities(c) & known_identities(data):
        return Outcome("skipped", f"Übersprungen, schon bekannt oder abgelehnt: {c.name}")
    if any(identities(c) & identities(read_marker(i["body"])) for i in gh.open_candidates() if MARKER.search(i["body"] or "")):
        return Outcome("skipped", f"Übersprungen, liegt schon als Issue vor: {c.name}")
    if free_slots(gh, limit) == 0:
        return Outcome("skipped", f"Übersprungen, {limit} Funde warten schon auf eine Antwort oder einen Merge: {c.name}")
    if review is not None:
        result = review(c)
        if result.verdict == "wait":
            return Outcome("waiting", f"Wartet auf den nächsten Lauf ({result.reason}): {c.name}")
        if result.verdict == "reject":
            add_rejected(data, c, result.reason, today or date.today())
            return Outcome("rejected", f"Abgelehnt ({result.reason}): {c.name}")
        c = replace(c, facts={**c.facts, **result.facts}, titles=result.titles or c.titles, note=result.note or c.note)
    if describe is not None:
        c = validate(describe(c))
    issue = gh.create_issue(issue_title(c), issue_body(c))
    return Outcome("issue", f"Issue #{issue['number']} angelegt: {c.name}")


def _is_candidate(issue: dict) -> bool:
    labels = {label["name"] for label in issue.get("labels", [])}
    is_bot = issue.get("user", {}).get("login", "").endswith("[bot]")
    return LABEL in labels and not labels & {ACCEPTED, REJECTED} and is_bot and "pull_request" not in issue


def accept(gh: GitHub, git: Git, data: Path, issue: dict) -> str:
    number, c = issue["number"], read_marker(issue["body"])
    branch = f"kandidat/{number}"
    git.start_branch(branch)
    block = add_entry(data, c, number)
    check_data(data)
    git.publish_branch(f"Quelle aufnehmen: {c.name}", branch, retry=True)
    body = f"Aufnahme auf Vorschlag aus #{number}.\n\n```toml\n{block.rstrip()}\n```\n\nCloses #{number}"
    pr = gh.create_pr(branch, gh.default_branch(), f"Quelle aufnehmen: {c.name}", body)
    gh.add_label(number, ACCEPTED)
    gh.comment(number, f"Pull Request #{pr['number']} liegt bereit.")
    return f"PR #{pr['number']} für {c.name}"


def reject(gh: GitHub, git: Git, data: Path, issue: dict, reason: str, today: date) -> str:
    number, c = issue["number"], read_marker(issue["body"])
    add_rejected(data, c, reason, today)
    check_data(data)
    git.publish_main(f"Abgelehnt: {c.name}", gh.default_branch())
    gh.add_label(number, REJECTED)  # zuerst, damit das Schließen unten nicht noch einmal auslöst
    gh.comment(number, "Vermerkt in `data/rejected.toml`, der Fund kehrt nicht wieder."
               + (f" Grund: {reason}" if reason else ""))
    gh.close(number)
    return f"{c.name} abgelehnt"


FIELD_NAMES = {"kind": "Art", "name": "Name", "url": "Adresse", "youtube": "Kanal-ID", "region": "Ort", "lang": "Sprache",
               "description": "Beschreibung", "site_kind": "Art der Seite", "feed": "Feed"}


def known_facts(c: Candidate, probe) -> str:
    """Was der Automat über den Fund weiß, als Liste für einen Kommentar."""
    lines = probe.facts(c) if probe else []
    return "".join(f"\n- {one_line(line, 400)}" for line in lines).replace("@", "@\u200b")


def revise(gh: GitHub, data: Path, issue: dict, comment: str, reviser, probe=None) -> str:
    """Ein Kommentar, der weder ok noch nein ist: Das Modell übersetzt ihn in Feldänderungen, der Code prüft sie.
    Verlangt er keine Änderung, etwa weil er eine Frage ist, antwortet der Code mit dem, was er über den Fund weiß."""
    number, c = issue["number"], read_marker(issue["body"])
    try:
        changes = reviser.revise(c, comment) if reviser else {}
    except ReviewerUnavailable as error:
        gh.comment(number, f"Das Sprachmodell ist gerade nicht erreichbar, bitte später noch einmal. {HINT}")
        return f"Änderung wartet: {error}"
    if not changes:
        facts = known_facts(c, probe)
        gh.comment(number, f"Das weiß ich über den Fund:{facts}\n\n{HINT}" if facts else HINT)
        return "Keine Änderung verlangt, Auskunft gegeben"
    try:
        new = validate(replace(c, **changes))
        if "description" in changes:  # der Hinweis „bitte prüfen“ ist erledigt
            new = replace(new, facts={k: v for k, v in new.facts.items() if k != "Beschreibung"})
        if (identities(new) - identities(c)) & known_identities(data):
            raise ValueError("Die neue Adresse ist schon bekannt oder abgelehnt")
        if probe:
            probe.verify(new, changes.keys())
    except (ValueError, TypeError) as error:
        facts = known_facts(c, probe)
        gh.comment(number, f"Das geht so nicht: {error}. Die Karte bleibt, wie sie war."
                   + (f"\n\nDas weiß ich über den Fund:{facts}" if facts else ""))
        return f"Änderung abgelehnt: {error}"
    gh.update_issue(number, issue_title(new), issue_body(new))
    shown = ", ".join(f"{FIELD_NAMES[k]}: {getattr(c, k) or '–'} → {getattr(new, k) or '–'}" for k in changes)
    gh.comment(number, f"Geändert: {shown}. Passt es so, antworten Sie mit `ok`.".replace("@", "@\u200b"))
    return f"Fund geändert: {shown}"


def handle_event(gh: GitHub, git: Git, data: Path, owner: str, event_name: str, event: dict, today: date,
                 reviser=None, probe=None) -> str:
    """Reagiert auf einen Kommentar im Issue oder auf dessen Schließen. Nur der Inhaber darf."""
    issue = event.get("issue", {})
    if event.get("sender", {}).get("login", "").lower() != owner.lower():
        return "Ignoriert: nicht der Inhaber"
    if not _is_candidate(issue):
        return "Ignoriert: kein offener Kandidat"
    if event_name == "issues" and event.get("action") == "closed":
        return reject(gh, git, data, issue, "", today)
    if event_name != "issue_comment" or event.get("action") != "created" or issue.get("state") != "open":
        return "Ignoriert: kein neuer Kommentar"
    answer, reason = parse_reply(event["comment"]["body"])
    if answer == "ok":
        c = read_marker(issue["body"])
        if is_person(c) and not c.url:
            gh.comment(issue["number"], "Es fehlt noch die Adresse. Nennen Sie das Profil in einem Kommentar, etwa "
                                        "„Profil ist https://www.instagram.com/…“, danach genügt `ok`.")
            return "Aufnahme wartet auf die Adresse"
        if probe and c.kind == "calendar":  # ein kaputter Kalender würde in jedem Lauf warnen
            try:
                probe.verify(c, {"url"})
            except ValueError as error:
                gh.comment(issue["number"], f"Ich lege keinen Pull Request an: {error}.")
                return f"Aufnahme abgelehnt: {error}"
        return accept(gh, git, data, issue)
    if answer == "nein":
        return reject(gh, git, data, issue, reason, today)
    return revise(gh, data, issue, event["comment"]["body"], reviser, probe)


def answer_all(gh: GitHub, git: Git, data: Path, owner: str, today: date, reviser=None, probe=None) -> tuple[list[str], bool]:
    """Beantwortet jeden offenen Fund, in dem der Inhaber das letzte Wort hat. Gibt Protokoll und Erfolg zurück.

    Der Automat antwortet auf jeden Kommentar. Steht dort noch keiner von ihm, ist der Kommentar unbeantwortet, etwa
    weil ein Lauf scheiterte oder GitHub ihn verwarf (von mehreren wartenden Läufen behält es nur den letzten).
    """
    log, ok, main = [], True, gh.default_branch()
    for issue in gh.open_candidates():
        comments = gh.comments(issue["number"])
        if not comments or comments[-1]["user"]["login"].lower() != owner.lower():
            continue
        if not _is_candidate(issue):
            continue
        git.reset_to(main)  # jeder Fund beginnt beim veröffentlichten Stand
        event = {"action": "created", "issue": issue, "comment": comments[-1], "sender": comments[-1]["user"]}
        try:
            log.append(f"#{issue['number']}: " + handle_event(gh, git, data, owner, "issue_comment", event, today, reviser, probe))
        except (ValueError, httpx.HTTPError, subprocess.CalledProcessError) as error:
            ok = False
            log.append(f"::error::#{issue['number']} gescheitert: {one_line(str(error))}")
        git.reset_to(main)
    return log or ["Kein unbeantworteter Kommentar."], ok
