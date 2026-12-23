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
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import date
from pathlib import Path
from typing import NamedTuple

import httpx

from .actors import (
    KIND_LABELS, YOUTUBE_ID, Actor, Actors, Address, address_for, fold, normalize_url, person_ids, render_address, slug_for,
)
from .event_types import load_event_types
from .manual import load_manual
from .memory import Memory
from .own_events import load_own_events

MAX_OPEN = 5
# Wie viele Kandidaten ein Lauf je freiem Platz prüfen darf, bevor er aufgibt, und wie viele insgesamt.
# Schätzung: Von etwa fünf geprüften Funden besteht einer. Nach den ersten Läufen anhand der Zahlen anpassen.
CHECKS_PER_SLOT, MAX_CHECKS = 5, 30
NAME_FACT = "Name"  # Hinweis auf der Karte
SCOPE_FACT = "Art und Ort"  # Hinweis auf der Karte
LONG_NAME = 40  # darüber steckt meist ein Slogan darin
MAX_MORE = 10  # weitere Adressen je Fund
LABEL, ACCEPTED, REJECTED = "kandidat", "angenommen", "abgelehnt"
# Art des Kandidaten -> Anzeigename
KINDS = {"youtube": "YouTube-Kanal", "blog": "Blog oder Microblog", "podcast": "Podcast", "community": "Community-Seite",
         "calendar": "Kalender (iCal)"}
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
    more: list[str] = field(default_factory=list)  # weitere Seiten und Profile desselben Akteurs
    facts: dict[str, str] = field(default_factory=dict)  # zusätzliche Zeilen der Karte (Fundort, Werbeanteil …)
    titles: list[str] = field(default_factory=list)  # Beispieltitel für die Karte
    sources: list[str] = field(default_factory=list)  # Ankündigungen einer Person, Stoff für die Beschreibung
    note: str = ""  # Hinweis ganz oben auf der Karte, etwa „Grenzfall: …“
    actor: str | None = None  # Kennung des Akteurs, zu dem die Adresse gehört; "" = ein neuer, None = noch nicht nachgesehen

    @classmethod
    def from_dict(cls, data: dict) -> "Candidate":
        return cls(**{k: v for k, v in data.items() if k in {f.name for f in fields(cls)}})


def is_person(c: Candidate) -> bool:
    return c.kind == "community" and c.site_kind == "dancer"


def label(c: Candidate) -> str:
    return KIND_LABELS["dancer"] if is_person(c) else KINDS[c.kind]


def mentions(text: str, name: str) -> bool:
    """Nennt der Text diese Person? Groß- und Kleinschreibung zählen nicht, und bei Paaren darf der Nachname nur
    einmal stehen: „ERIKA UND TOM LABUDE“ nennt auch Erika Labude."""
    text, name = fold(text), fold(name)
    if name in text:
        return True
    first, _, last = name.partition(" ")
    return bool(last) and re.search(rf"\b{re.escape(first)}\s+(?:&|\+|und|and)\s+[\w-]+\s+{re.escape(last)}\b", text) is not None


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
    seen = {normalize_url(c.url)}
    more = [u.strip() for u in c.more if u.strip()]
    c = replace(c, more=[u for u in more if not (normalize_url(u) in seen or seen.add(normalize_url(u)))][:MAX_MORE])
    for url in (c.url, c.feed, *c.more):
        if url and not url.startswith("https://"):
            raise ValueError(f"Nur https-Adressen sind erlaubt: {url}")
    if c.kind == "youtube":
        if not YOUTUBE_ID.fullmatch(c.youtube):
            raise ValueError("Die YouTube-Kanal-ID fehlt oder ist ungültig (UC…, 24 Zeichen)")
    elif not c.url and not is_person(c):  # bei Tanzenden darf sie im Issue noch fehlen, siehe accept
        raise ValueError("Die Adresse fehlt")
    if c.kind in {"community", "calendar"} and not c.region:
        raise ValueError("Der Ort fehlt")
    if c.kind == "community" and c.site_kind not in KIND_LABELS:
        raise ValueError(f"Unbekannte Art der Seite '{c.site_kind}'")
    return c


# --- Wiedererkennung --------------------------------------------------------------------------


def identities(c: Candidate) -> set[str]:
    """Woran man einen Kandidaten wiedererkennt: Kanal-ID oder normalisierte Adresse."""
    found = {f"youtube:{c.youtube}"} if c.youtube else set()
    if is_person(c):
        found |= person_ids(c.name)
    return found | {normalize_url(u) for u in (c.url, c.feed, *c.more) if u}


def known_identities(data: Path) -> set[str]:
    """Alles, was schon bei einem Akteur steht oder abgelehnt wurde."""
    return Actors(data).identities() | {r["id"] for r in Memory(data).rejections()}


# --- Einträge in die Datendateien -------------------------------------------------------------


def addresses_of(c: Candidate) -> list[Address]:
    """Die Adressen des Funds, als letzte die weiteren Seiten und Profile."""
    return _main_addresses(c) + [address_for(url) for url in c.more]


def _main_addresses(c: Candidate) -> list[Address]:
    if c.kind == "youtube":
        return [Address("youtube", "youtube", {"youtube": c.youtube, "lang": c.lang})]
    if c.kind in {"blog", "podcast"}:
        return [Address(c.kind, "feed", {"url": c.url, "kind": "news" if c.kind == "blog" else "podcast", "lang": c.lang})]
    if c.kind == "calendar":
        return [Address("kalender", "calendar", {"url": c.url, "role": "local", "format": "ical"})]
    feed = [Address("blog", "feed", {"url": c.feed, "kind": "news", "lang": c.lang})] if c.feed else []
    return ([address_for(c.url)] if c.url else []) + feed


def fields_of(c: Candidate, actor: Actor | None) -> dict:
    """Was der Fund außer Adressen einträgt. Bei einem bekannten Akteur nur, was ihm fehlt: Ort und Aufnahme in die Sammlung."""
    found = {} if actor else {"name": c.name}
    if c.kind == "community" and not (actor and actor.listed):
        found |= {"listed": True, "kind": c.site_kind, "description": c.description}
    if c.region and not (actor and actor.region):
        found["region"] = c.region
    return found


def draft(actors: Actors, c: Candidate) -> Actor:
    """Der Akteur, wie er nach der Aufnahme aussieht. Wirft ValueError, wenn etwas fehlt oder schon vergeben ist."""
    return actors.extended(c.actor or "", addresses_of(c), **fields_of(c, actors.get(c.actor or "")))


def entry_block(c: Candidate, actor: Actor | None = None) -> tuple[str, str]:
    """Dateiname und Eintrag für die Karte: die ganze Datei, bei einem bekannten Akteur nur, was dazukommt."""
    if actor is None:
        new = Actor(slug_for(c.name) or "akteur", addresses=tuple(addresses_of(c)), **fields_of(c, None))
        return f"akteure/{new.id}.toml", new.render()
    known = {a.identity for a in actor.addresses}
    rows = "\n".join(f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in fields_of(c, actor).items() if v)
    blocks = [rows] * bool(rows) + [render_address(a) for a in addresses_of(c) if a.identity not in known]
    return f"akteure/{actor.id}.toml", "\n\n".join(blocks) + "\n"


def with_actor(actors: Actors, c: Candidate) -> Candidate:
    """Der Fund mit dem Akteur, zu dem er vermutlich gehört, sofern das noch niemand entschieden hat."""
    return replace(c, actor=actors.owner(c.name, c.url, c.feed, *c.more, region=c.region)) if c.actor is None else c


def add_entry(data: Path, c: Candidate) -> Actor:
    actors = Actors(data)
    actor = draft(actors, with_actor(actors, c))
    actors.save(actor)
    return actor


def add_rejected(data: Path, c: Candidate, reason: str, today: date) -> None:
    """Lehnt die Adresse ab, bei Tanzenden die Person, außer der Fund ergänzt nur einen bekannten Akteur."""
    ident = f"youtube:{c.youtube}" if c.youtube else min(person_ids(c.name)) if is_person(c) and not (c.actor and c.url) else normalize_url(c.url)
    Memory(data).reject(ident, c.name, c.url, one_line(reason), c.actor or "", today)


def check_data(data: Path) -> None:
    """Lädt alle Quelldateien mit denselben Prüfungen wie der Lauf. Wirft bei Fehlern."""
    actors = Actors(data)
    known_identities(data)  # lädt auch rejected.toml
    for item in load_manual(data / "manual.toml"):
        if item.actor and not actors.get(item.actor):
            raise ValueError(f"manual.toml: Den Akteur „{item.actor}“ gibt es nicht ({item.url})")
    if (data / "termine.ics").exists():
        load_own_events(data / "termine.ics", load_event_types(data / "event-types.toml"), date.today())


# --- Karte im Issue ---------------------------------------------------------------------------


def no_mentions(text: str) -> str:
    """Niemand soll eine Nachricht bekommen, weil ein fremder Text ein @ enthält. Adressen bleiben ganz, sonst führte
    ein Klick auf youtube.com/@name ins Leere; GitHub liest darin keine Erwähnung."""
    return re.sub(r"https://[^\s<>|]+|@", lambda m: "@\u200b" if m[0] == "@" else m[0], text)


def _cell(text: str, limit: int = 300) -> str:
    return no_mentions(one_line(text, limit).replace("|", "\\|"))  # kein Tabellenbruch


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


def issue_body(c: Candidate, actor: Actor | None = None) -> str:
    """actor: der bekannte Akteur, zu dem der Fund gehört."""
    where = c.url or (f"https://www.youtube.com/channel/{c.youtube}" if c.youtube else "fehlt noch")
    rows = [("Art", label(c)), ("Gehört zu", f"{actor.name} (`{actor.id}`)" if actor else ""), ("Adresse", where), ("Weitere Adressen", " · ".join(c.more)), ("Ort", c.region), ("Sprache", c.lang), *c.facts.items()]
    lines = [marker(c), ""]
    if c.note:
        lines += [f"> **{_cell(c.note)}**", ""]
    if c.description:
        lines += [_cell(c.description), ""]
    lines += ["| | |", "|---|---|", *(f"| {_cell(k)} | {_cell(v, 2000)} |" for k, v in rows if v), ""]
    if c.titles:
        lines += ["**Beispieltitel**", *(f"- {_cell(t)}" for t in c.titles), ""]
    filename, block = entry_block(c, actor)
    fence = "`" * max(3, max((len(run) for run in re.findall(r"`+", block)), default=0) + 1)  # Text kann ``` enthalten
    lines += [f"**{'Ergänzung' if actor else 'Eintrag'} in `data/{filename}`**", f"{fence}toml", block.rstrip("\n"), fence, "",
              "**Antwort:** Ein Kommentar `ok` legt den Pull Request an. `nein, weil …` lehnt ab und merkt den Fund "
              "für immer vor. Schließen ohne Kommentar lehnt ohne Grund ab."
              + (f" Beides betrifft nur diese Adresse, der Eintrag von {_cell(actor.name)} bleibt. Stimmt die Zuordnung nicht, "
                 "schreiben Sie, zu wem die Adresse gehört oder dass sie einen eigenen Eintrag bekommen soll." if actor else "")]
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

    def open_cleanup_prs(self, prefix: str) -> list[dict]:
        pulls = self._call("GET", "/pulls", params={"state": "open", "per_page": 100})
        return [p for p in pulls if p["head"]["ref"].startswith(prefix)]

    def declined_cleanup_prs(self, prefix: str) -> list[dict]:
        """Zuletzt ohne Merge geschlossene PRs des Aufräumers. Die neuesten hundert PRs genügen, siehe cleanup.record_kept."""
        pulls = self._call("GET", "/pulls", params={"state": "closed", "sort": "updated", "direction": "desc", "per_page": 100})
        return [p for p in pulls if p["head"]["ref"].startswith(prefix) and not p["merged_at"]]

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
        """Legt den Pull Request an und startet seine Tests, denn für den Automaten täte GitHub das nicht von selbst."""
        pr = self._call("POST", "/pulls", json={"head": head, "base": base, "title": title, "body": body})
        try:
            self._call("POST", "/actions/workflows/tests.yml/dispatches", json={"ref": head})
        except httpx.HTTPError as error:  # der Pull Request steht, daran soll die Antwort nicht scheitern
            print(f"::warning::Tests für {head} nicht gestartet: {one_line(str(error))}")
        return pr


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
                try:
                    self.run("pull", "--rebase")
                except subprocess.CalledProcessError:
                    self.run("rebase", "--abort")  # sonst scheitert auch das Nachholen (answer_all) im selben Lauf
                    raise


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
            c = with_actor(Actors(data), c)
            add_rejected(data, c, result.reason, today or date.today())
            return Outcome("rejected", f"Abgelehnt ({result.reason}): {c.name}")
        c = replace(c, facts={**c.facts, **result.facts}, titles=result.titles or c.titles, note=result.note or c.note)
    if describe is not None:
        c = validate(describe(c))
    c = with_actor(actors := Actors(data), c)
    if c.actor and (before := Memory(data).rejections(c.actor)):
        shown = " · ".join(f"{r.get('url') or r['id']}" + (f" ({r['reason']})" if r.get("reason") else "") for r in before)
        c = replace(c, facts={**c.facts, "Schon abgelehnt": f"bei diesem Akteur: {shown}"})
    if len(c.name) > LONG_NAME and NAME_FACT not in c.facts:
        c = replace(c, facts={**c.facts, NAME_FACT: "bitte prüfen, er ist lang und enthält vielleicht einen Slogan"})
    issue = gh.create_issue(issue_title(c), issue_body(c, actors.get(c.actor)))
    return Outcome("issue", f"Issue #{issue['number']} angelegt: {c.name}")


def _is_candidate(issue: dict) -> bool:
    labels = {label["name"] for label in issue.get("labels", [])}
    is_bot = issue.get("user", {}).get("login", "").endswith("[bot]")
    return LABEL in labels and not labels & {ACCEPTED, REJECTED} and is_bot and "pull_request" not in issue


def accept(gh: GitHub, git: Git, data: Path, issue: dict) -> str:
    number, c = issue["number"], read_marker(issue["body"])
    branch = f"kandidat/{number}"
    git.start_branch(branch)
    c = with_actor(before := Actors(data), c)
    known = before.get(c.actor)
    _, block = entry_block(c, known)
    actor = add_entry(data, c)
    check_data(data)
    title = f"Adresse ergänzen: {actor.name}" if known else f"Quelle aufnehmen: {actor.name}"
    git.publish_branch(title, branch, retry=True)
    body = f"{'Ergänzung' if known else 'Aufnahme'} in `data/akteure/{actor.id}.toml` auf Vorschlag aus #{number}.\n\n```toml\n{block.rstrip()}\n```\n\nCloses #{number}"
    pr = gh.create_pr(branch, gh.default_branch(), title, body)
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
               "description": "Beschreibung", "site_kind": "Art der Seite", "feed": "Feed", "actor": "Akteur", "more": "Weitere Adressen"}


def known_facts(c: Candidate, probe) -> str:
    """Was der Automat über den Fund weiß, als Liste für einen Kommentar."""
    lines = probe.facts(c) if probe else []
    return "".join(f"\n- {no_mentions(one_line(line, 400))}" for line in lines)


def missing_urls(comment: str, c: Candidate) -> list[str]:
    """Adressen aus dem Kommentar, die der Fund nicht trägt: Das Modell kann eine übersehen, der Inhaber soll es erfahren."""
    named = [u.rstrip(".,;:!?)]“”\"'") for u in re.findall(r"https?://[^\s<>]+", comment)]
    return [u for u in dict.fromkeys(named) if normalize_url(u) not in identities(c) and not (c.youtube and c.youtube in u)]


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
        actors = Actors(data)
        if wanted := changes.get("actor"):
            if not (found := actors.find(wanted)):
                raise ValueError(f"Den Akteur „{one_line(wanted, 80)}“ kenne ich nicht")
            changes = {**changes, "actor": found}
        elif "actor" not in changes and not c.actor and changes.keys() & {"name", "url", "feed", "more"}:
            if found := with_actor(actors, replace(c, **changes, actor=None)).actor:
                changes = {**changes, "actor": found}
        new = validate(replace(c, **changes))
        done = {fact for name, fact in (("description", "Beschreibung"), ("name", NAME_FACT), ("region", SCOPE_FACT), ("site_kind", SCOPE_FACT)) if name in changes}
        new = replace(new, facts={k: v for k, v in new.facts.items() if k not in done})  # diese Hinweise sind erledigt
        if (identities(new) - identities(c)) & known_identities(data):
            raise ValueError("Die neue Adresse ist schon bekannt oder abgelehnt")
        if probe:
            probe.verify(new, changes.keys())
    except (ValueError, TypeError) as error:
        facts = known_facts(c, probe)
        gh.comment(number, f"Das geht so nicht: {error}. Die Karte bleibt, wie sie war."
                   + (f"\n\nDas weiß ich über den Fund:{facts}" if facts else ""))
        return f"Änderung abgelehnt: {error}"
    gh.update_issue(number, issue_title(new), issue_body(new, actors.get(new.actor or "")))
    def value(find: Candidate, name: str) -> str:
        found = getattr(find, name)
        return (" · ".join(found) if isinstance(found, list) else found) or "–"

    shown = ", ".join(f"{FIELD_NAMES[k]}: {value(c, k)} → {value(new, k)}" for k in changes)
    missing = missing_urls(comment, new)
    gh.comment(number, no_mentions(f"Geändert: {shown}." + (f"\n\nNicht auf der Karte steht: {' · '.join(missing)}." if missing else "")
                                   + " Passt es so, antworten Sie mit `ok`."))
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
        try:
            draft(actors := Actors(data), with_actor(actors, c))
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
