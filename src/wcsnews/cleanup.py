"""Der Aufräumer: schlägt tote und verwerbte Quellen zum Entfernen vor, je Quelle ein Pull Request.

  Merge               entfernt den Eintrag.
  Schließen ohne Merge behält ihn; der Aufräumer fragt frühestens nach KEEP_DAYS wieder.

Gründe: seit DOWN_DAYS nicht erreichbar, seit einem Jahr kein Beitrag, überwiegend Werbung, Kalender ohne Termine.
Antwortet eine Quelle nur gerade nicht, geschieht nichts. Wie lange sie schon stumm ist, merken sich die täglichen
Läufe in source-status.json und community-status.json.
"""

import hashlib
import re
import tomllib
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import httpx

from . import community
from .calendars import load_calendars, parse
from .candidates import check_data, one_line
from .event_types import load_event_types
from .feeds import ADVERTISING, SourceUnavailable, TemporaryFailure, feed_url, fetch_source, slugify
from .ical import upcoming
from .review import ACTIVE_DAYS, MIN_SAMPLE, REJECT_ABOVE, SAMPLE
from .store import ItemStore

DOWN_DAYS = 30
KEEP_DAYS = 180
MAX_OPEN = 3  # so viele Aufräum-PRs sind höchstens gleichzeitig offen
PREFIX = "aufraeumen/"


@dataclass(frozen=True)
class Finding:
    what: str  # source | site | calendar
    name: str
    url: str
    reason: str

    @property
    def slug(self) -> str:
        """Bleibt gleich, solange die Adresse gleich bleibt: Daran erkennt der Lauf frühere Vorschläge."""
        return f"{slugify(self.name)[:40].strip('-')}-{hashlib.sha256(f'{self.what} {self.url}'.encode()).hexdigest()[:8]}"


# --- Finden -----------------------------------------------------------------------------------


def down_reason(status: dict, url: str, today: date) -> str:
    since = status.get(url, {}).get("down_since")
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


def find(client: httpx.Client, data: Path, sources: list[dict], today: date) -> list[Finding]:
    """sources: alle Quellen des täglichen Laufs, auch die Feeds der Community-Seiten."""
    source_status = community.load_status(data / "source-status.json")
    site_status = community.load_status(data / "community-status.json")
    last: dict[str, date] = {}
    for item in ItemStore(data / "items.json").load():
        last[item.source] = max(last.get(item.source, date.min), item.published_at.date())
    found = []
    for site in community.load_sites(data / "community.toml"):
        if reason := down_reason(site_status, site["url"], today):
            found.append(Finding("site", site["name"], site["url"], reason))
    for source in sources:
        url = feed_url(source)
        reason = down_reason(source_status, url, today) or source_reason(client, source, last.get(source["name"]), today)
        if reason:
            found.append(Finding("source", source["name"], url, reason))
    types = load_event_types(data / "event-types.toml")
    for calendar in load_calendars(data / "calendars.toml"):
        reason = down_reason(source_status, calendar["url"], today) or calendar_reason(client, calendar, types, today)
        if reason:
            found.append(Finding("calendar", calendar["name"], calendar["url"], reason))
    return found


# --- Entfernen --------------------------------------------------------------------------------


def remove_block(text: str, table: str, index: int) -> str:
    """Entfernt den index-ten Block [[table]]. Kommentare, die zum nächsten Block gehören, bleiben stehen."""
    before = tomllib.loads(text)[table]
    lines = text.splitlines(keepends=True)
    heads = [n for n, line in enumerate(lines) if line.startswith("[[")]
    start = [n for n in heads if lines[n].startswith(f"[[{table}]]")][index]
    end = next((n for n in heads if n > start), len(lines))
    while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].startswith("#")):
        end -= 1
    while end < len(lines) and not lines[end].strip():
        end += 1
    new = "".join(lines[:start] + lines[end:]).rstrip("\n") + "\n"
    if tomllib.loads(new).get(table, []) != before[:index] + before[index + 1:]:
        raise ValueError(f"Der Block [[{table}]] Nr. {index + 1} ließ sich nicht sauber entfernen")
    return new


def _remove_where(path: Path, table: str, matches) -> None:
    text = path.read_text(encoding="utf-8")
    entries = tomllib.loads(text).get(table, [])
    for index in reversed([n for n, entry in enumerate(entries) if matches(entry)]):
        text = remove_block(text, table, index)
    path.write_text(text, encoding="utf-8")


def remove(data: Path, f: Finding) -> None:
    if f.what == "site":
        _remove_where(data / "community.toml", "site", lambda s: s["url"] == f.url)
    elif f.what == "calendar":
        _remove_where(data / "calendars.toml", "calendar", lambda c: c["url"] == f.url)
    else:
        _remove_where(data / "sources.toml", "source", lambda s: feed_url(s) == f.url)
        # Der tägliche Lauf liest auch die Feeds der Community-Seiten. Die Seite bleibt, nur ihr Feed geht.
        path = data / "community.toml"
        text = path.read_text(encoding="utf-8")
        path.write_text(re.sub(rf'^feed\s*=\s*"{re.escape(f.url)}"[^\n]*\n', "", text, flags=re.MULTILINE), encoding="utf-8")
    check_data(data)


# --- Der Lauf ---------------------------------------------------------------------------------


def already_proposed(prs: list[dict], f: Finding, today: date) -> bool:
    """Liegt schon ein PR vor, oder hat der Inhaber einen vor Kurzem ohne Merge geschlossen?"""
    branch = re.compile(rf"{re.escape(PREFIX + f.slug)}-\d{{4}}-\d\d-\d\d")
    for pr in prs:
        if not branch.fullmatch(pr["head"]["ref"]):
            continue
        if pr["state"] == "open":
            return True
        if not pr.get("merged_at") and today - date.fromisoformat(pr["closed_at"][:10]) < timedelta(days=KEEP_DAYS):
            return True
    return False


EFFECT = {
    "source": "Der tägliche Lauf liest die Quelle nicht mehr, ihre Beiträge verschwinden von der Seite. "
              "Ein Eintrag in der Community-Sammlung bleibt bestehen.",
    "site": "Die Seite verschwindet aus der Community-Sammlung.",
    "calendar": "Die Termine dieses Kalenders verschwinden von der Seite.",
}


def pr_body(f: Finding) -> str:
    return (f"**{one_line(f.name)}**: {f.reason}.\n\nAdresse: {f.url}\n\n{EFFECT[f.what]}\n\n"
            f"**Merge** entfernt den Eintrag. **Schließen ohne Merge** behält ihn, der Aufräumer fragt dann "
            f"frühestens in {KEEP_DAYS} Tagen wieder.")


def run(gh, git, data: Path, client: httpx.Client, sources: list[dict], today: date) -> list[str]:
    prs = gh.cleanup_prs(PREFIX)
    slots = MAX_OPEN - sum(pr["state"] == "open" for pr in prs)
    if slots <= 0:
        return [f"{MAX_OPEN} Aufräum-PRs warten schon, die Prüfung entfällt."]
    log, main = [], gh.default_branch()
    findings = find(client, data, sources, today)
    for f in findings:
        if already_proposed(prs, f, today):
            log.append(f"Schon vorgeschlagen oder behalten: {f.name}")
            continue
        if slots == 0:
            log.append(f"Kein Platz mehr, wartet auf den nächsten Lauf: {f.name} ({f.reason})")
            continue
        branch = f"{PREFIX}{f.slug}-{today.isoformat()}"
        git.start_branch(branch)
        remove(data, f)
        git.publish_branch(f"Entfernen: {f.name}", branch)
        git.back_to(main)
        pr = gh.create_pr(branch, main, f"Entfernen: {one_line(f.name, 80)} ({f.reason})", pr_body(f))
        slots -= 1
        log.append(f"PR #{pr['number']}: {f.name} ({f.reason})")
    return log + [f"{len(findings)} Quellen auffällig."]
