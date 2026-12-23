"""Der Aufräumer: schlägt tote und verwerbte Adressen zum Entfernen vor, je Adresse ein Pull Request.

  Merge               entfernt die Adresse, die übrigen des Akteurs bleiben.
  Schließen ohne Merge behält sie; der Aufräumer fragt frühestens nach KEEP_DAYS wieder.

Gründe: seit DOWN_DAYS nicht erreichbar, seit einem Jahr kein Beitrag, überwiegend Werbung, Kalender ohne Termine.
Antwortet eine Quelle nur gerade nicht, geschieht nichts. Wie lange sie schon stumm ist, weiß das
Gedächtnis (memory.py).
"""

import hashlib
import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import httpx

from .actors import Actors
from .calendars import parse
from .candidates import one_line
from .event_types import load_event_types
from .feeds import ADVERTISING, SourceUnavailable, TemporaryFailure, feed_url, fetch_source, slugify
from .ical import upcoming
from .memory import Memory
from .review import ACTIVE_DAYS, MIN_SAMPLE, REJECT_ABOVE, SAMPLE
from .store import ItemStore

DOWN_DAYS = 30
KEEP_DAYS = 180
LOOK_BACK_DAYS = 14  # so lange zurück holt ein Lauf Entscheidungen nach, die der Workflow verpasst hat
MAX_OPEN = 3  # so viele Aufräum-PRs sind höchstens gleichzeitig offen
PREFIX = "aufraeumen/"


@dataclass(frozen=True)
class Finding:
    what: str  # source | site | calendar
    name: str
    url: str
    reason: str
    actor: str = ""  # Kennung
    address: str = ""  # Kürzel

    @property
    def slug(self) -> str:
        return f"{self.actor or slugify(self.name)[:40].strip('-')}-{self.mark}"

    @property
    def mark(self) -> str:
        """Bleibt gleich, solange die Adresse gleich bleibt: Daran erkennt der Lauf frühere Vorschläge."""
        return hashlib.sha256(f"{self.what} {self.url}".encode()).hexdigest()[:8]


# --- Finden -----------------------------------------------------------------------------------


def down_reason(memory: Memory, address: dict, today: date) -> str:
    since = memory.silent_since(address)
    if since and (today - date.fromisoformat(since)).days >= DOWN_DAYS:
        return f"antwortet seit {since} nicht"
    return ""


def source_reason(client: httpx.Client, source: dict, last_known: date | None, today: date) -> str:
    """Warum die Quelle weg sollte, sonst leer. last_known: jüngster Beitrag, den der Feed schon enthält."""
    try:
        posts = fetch_source(client, {**source, "review": True})
    except (SourceUnavailable, TemporaryFailure, httpx.HTTPError):
        return ""
    posts = sorted(posts, key=lambda p: p.published, reverse=True)[:SAMPLE]
    dates = [p.published_at.date() for p in posts[:1]] + ([last_known] if last_known else [])
    if not dates:
        return "der Feed enthält keinen Beitrag"
    if (today - max(dates)).days > ACTIVE_DAYS:
        return f"letzter Beitrag am {max(dates).isoformat()}"
    ads = sum(bool(ADVERTISING.search(f"{p.title} {p.summary}")) for p in posts)
    if len(posts) >= MIN_SAMPLE and ads / len(posts) > REJECT_ABOVE:
        return f"überwiegend Werbung ({ads} der letzten {len(posts)} Beiträge)"
    return ""


def calendar_reason(client: httpx.Client, calendar: dict, types, today: date) -> str:
    try:
        response = client.get(calendar["url"])
        response.raise_for_status()
        events = parse(calendar, response.text, types, today)
    except (TemporaryFailure, httpx.HTTPError, ValueError):
        return ""
    return "" if upcoming(events, today) else "der Kalender enthält keine kommenden Termine"


def find(client: httpx.Client, data: Path, today: date) -> list[Finding]:
    actors = Actors(data)
    memory = Memory(data)
    last: dict[tuple[str, str], date] = {}
    for item in ItemStore(data / "items.json").load():
        origin = (item.actor, item.address)
        last[origin] = max(last.get(origin, date.min), item.published_at.date())
    found = []

    def note(what: str, address: dict, url: str, reason: str) -> None:
        if reason:
            found.append(Finding(what, address["name"], url, reason, address["actor"], address["address"]))

    for page in actors.pages():
        note("site", page, page["url"], down_reason(memory, page, today))
    for source in actors.feeds():
        url = feed_url(source)
        note("source", source, url, down_reason(memory, source, today)
             or source_reason(client, source, last.get((source["actor"], source["address"])), today))
    types = load_event_types(data / "event-types.toml")
    for calendar in actors.calendars():
        note("calendar", calendar, calendar["url"], down_reason(memory, calendar, today)
             or calendar_reason(client, calendar, types, today))
    return found


# --- Der Lauf ---------------------------------------------------------------------------------


def _branch_of(mark: str) -> re.Pattern:
    return re.compile(rf"{re.escape(PREFIX)}.*-{mark}-\d{{4}}-\d\d-\d\d")  # der Name davor darf sich ändern


def is_kept(actors: Actors, f: Finding, today: date) -> bool:
    kept = next(a.fields.get("kept") for a in actors.get(f.actor).addresses if a.key == f.address)
    return bool(kept) and today - date.fromisoformat(kept) < timedelta(days=KEEP_DAYS)


def record_kept(gh, git, data: Path, today: date) -> list[str]:
    """Trägt ein, welche Adressen der Inhaber behalten will: Er hat ihren PR ohne Merge geschlossen. Läuft nach jedem
    Schließen und vor jedem Aufräumen, denn GitHub verwirft wartende Läufe, wenn mehrere zugleich anstehen."""
    actors, log = Actors(data), []
    addresses = ([("site", a, a["url"]) for a in actors.pages()] + [("source", a, feed_url(a)) for a in actors.feeds()]
                 + [("calendar", a, a["url"]) for a in actors.calendars()])
    for pr in gh.declined_cleanup_prs(PREFIX):
        closed = date.fromisoformat(pr["closed_at"][:10])
        if (today - closed).days > LOOK_BACK_DAYS:
            continue
        for what, a, url in addresses:
            f = Finding(what, a["name"], url, "", a["actor"], a["address"])
            if _branch_of(f.mark).fullmatch(pr["head"]["ref"]) and a.get("kept", "") < closed.isoformat():
                actors.keep(f.actor, f.address, closed)
                log.append(f"Behalten: {f.name}, {f.address}")
    if log:
        git.publish_main(log[0] if len(log) == 1 else f"Behalten: {len(log)} Adressen", gh.default_branch())
    return log


def waits_for_other(prs: list[dict], f: Finding) -> bool:
    """Liegt zum selben Akteur schon ein PR? Zwei zugleich änderten dieselbe Datei, und der zweite kennte die Folge nicht."""
    branch = re.compile(rf"{re.escape(PREFIX + f.actor)}-[0-9a-f]{{8}}-\d{{4}}-\d\d-\d\d")
    return any(branch.fullmatch(pr["head"]["ref"]) or _branch_of(f.mark).fullmatch(pr["head"]["ref"]) for pr in prs)


EFFECT = {
    "source": "Der tägliche Lauf liest die Adresse nicht mehr, ihre Beiträge verschwinden von der Seite.",
    "site": "Die Sammlung verlinkt nicht mehr auf diese Adresse.",
    "calendar": "Die Termine dieses Kalenders verschwinden von der Seite.",
}


def consequence(actors: Actors, f: Finding) -> str:
    before, after = actors.get(f.actor), actors.without(f.actor, f.address)
    if after is None:
        return "Es ist die letzte Adresse, darum wird der Akteur ganz gelöscht" + (" und verlässt die Sammlung." if before.listed else ".")
    if before.listed and not after.listed:
        return "Ihm bleibt keine Seite und kein Profil, darum verlässt er die Sammlung. Seine übrigen Adressen liest der Lauf weiter."
    return "Der Akteur und seine übrigen Adressen bleiben."


def pr_body(f: Finding, effect: str) -> str:
    return (f"**{one_line(f.name)}**: {f.reason}.\n\nAdresse: {f.url}\n\n{EFFECT[f.what]} {effect}\n\n"
            f"**Merge** entfernt die Adresse. **Schließen ohne Merge** behält sie, der Aufräumer fragt dann "
            f"frühestens in {KEEP_DAYS} Tagen wieder.")


def run(gh, git, data: Path, client: httpx.Client, today: date) -> list[str]:
    kept = record_kept(gh, git, data, today)
    prs = gh.open_cleanup_prs(PREFIX)
    slots = MAX_OPEN - len(prs)
    if slots <= 0:
        return [*kept, f"{MAX_OPEN} Aufräum-PRs warten schon, die Prüfung entfällt."]
    log, main = kept, gh.default_branch()
    busy: set[str] = set()  # Akteure, für die dieser Lauf schon einen PR anlegt
    findings = find(client, data, today)
    for f in findings:
        if is_kept(Actors(data), f, today):
            log.append(f"Soll bleiben: {f.name}")
            continue
        if f.actor in busy or waits_for_other(prs, f):
            log.append(f"Zu diesem Akteur liegt schon ein PR, wartet: {f.name} ({f.reason})")
            continue
        if slots == 0:
            log.append(f"Kein Platz mehr, wartet auf den nächsten Lauf: {f.name} ({f.reason})")
            continue
        branch = f"{PREFIX}{f.slug}-{today.isoformat()}"
        git.start_branch(branch)
        actors = Actors(data)
        effect = consequence(actors, f)
        actors.remove_address(f.actor, f.address)
        git.publish_branch(f"Entfernen: {f.name}", branch)
        git.back_to(main)
        pr = gh.create_pr(branch, main, f"Entfernen: {one_line(f.name, 80)} ({f.reason})", pr_body(f, effect))
        slots -= 1
        busy.add(f.actor)
        log.append(f"PR #{pr['number']}: {f.name} ({f.reason})")
    return log + [f"{len(findings)} Adressen auffällig."]
