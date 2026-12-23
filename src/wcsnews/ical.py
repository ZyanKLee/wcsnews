"""Termine aus iCal-Kalendern lesen und als kommende Termine speichern."""

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .event_types import EventTypes
from .model import stored

LOCAL = ZoneInfo("Europe/Berlin")
HORIZON_DAYS = 120  # so weit im Voraus zeigt die Seite Termine


@dataclass(frozen=True)
class Event:
    title: str
    day: str  # JJJJ-MM-TT, deutsche Ortszeit
    time: str  # HH:MM oder "" bei ganztägigen Terminen
    location: str
    url: str
    region: str
    source: str = ""  # Anzeigename, siehe model.Item
    actor: str = ""  # Kennung des Akteurs, leer bei Terminen von Hand
    address: str = ""  # Kürzel seines Kalenders
    type: str = "sonstiges"
    city: str = ""
    lat: float | None = None
    lon: float | None = None
    end_day: str = ""  # letzter Tag mehrtägiger Termine, sonst leer

    def to_dict(self) -> dict:
        return stored(self)

    @property
    def origin(self) -> tuple[str, str]:
        """Aus welchem Kalender der Termin stammt."""
        return (self.actor, self.address) if self.actor else ("", self.source)


def _unfold(text: str) -> list[str]:
    """Folgezeilen beginnen mit Leerzeichen oder Tab und gehören zur Zeile davor."""
    lines: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    return lines


def _unescape(value: str) -> str:
    return re.sub(r"\\([nN,;\\])", lambda m: "\n" if m[1] in "nN" else m[1], value).strip()


def _when(params: str, value: str) -> tuple[datetime | None, bool]:
    """Liefert Zeitpunkt in deutscher Ortszeit und ob der Termin ganztägig ist."""
    value = value.strip()
    try:
        if len(value) == 8:
            return datetime.combine(datetime.strptime(value, "%Y%m%d").date(), time(0), LOCAL), True
        moment = datetime.strptime(value.rstrip("Z"), "%Y%m%dT%H%M%S")
    except ValueError:
        return None, False
    if value.endswith("Z"):
        from datetime import UTC

        return moment.replace(tzinfo=UTC).astimezone(LOCAL), False
    tzid = re.search(r"TZID=([^;:]+)", params)
    try:
        zone = ZoneInfo(tzid.group(1)) if tzid else LOCAL
    except Exception:  # unbekannte Zeitzone: deutsche Ortszeit annehmen
        zone = LOCAL
    return moment.replace(tzinfo=zone).astimezone(LOCAL), False


def _last_day(start: datetime, dtend: tuple[str, str]) -> str:
    """Letzter Tag eines mehrtägigen Termins, sonst leer. Eine Party bis nach Mitternacht ist nicht zweitägig."""
    end, whole_day = _when(*dtend)
    if end is None:
        return ""
    if whole_day:
        end -= timedelta(days=1)  # iCal nennt bei ganztägigen Terminen den Tag danach
    elif end - start < timedelta(hours=18):
        return ""
    return end.date().isoformat() if end.date() > start.date() else ""


WEEKDAY_CODES = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]


def _occurrences(start: datetime, rule: str, excluded: set[str], last: date) -> list[datetime]:
    """Wiederholungen eines Termins. Unterstützt wird nur FREQ=WEEKLY (mit BYDAY, INTERVAL,
    UNTIL, COUNT), alles andere zählt als Einzeltermin."""
    parts = dict(p.split("=", 1) for p in rule.split(";") if "=" in p)
    if parts.get("FREQ") != "WEEKLY":
        return [start]
    interval = int(parts.get("INTERVAL", 1))
    codes = [c[-2:] for c in parts.get("BYDAY", WEEKDAY_CODES[start.weekday()]).split(",")]
    weekdays = sorted(WEEKDAY_CODES.index(c) for c in codes if c in WEEKDAY_CODES)
    until = last
    if "UNTIL" in parts:
        until_moment, _ = _when("", parts["UNTIL"])
        if until_moment is not None:
            until = min(until, until_moment.date())
    limit = int(parts["COUNT"]) if "COUNT" in parts else None
    week_start = start.date() - timedelta(days=start.weekday())
    found: list[datetime] = []
    count = 0
    while week_start <= until:
        for weekday in weekdays:
            day = week_start + timedelta(days=weekday)
            if day < start.date():
                continue
            count += 1
            if limit is not None and count > limit:
                return found
            if day <= until and day.strftime("%Y%m%d") not in excluded:
                found.append(datetime.combine(day, start.time(), LOCAL))
        week_start += timedelta(weeks=interval)
    return found


def parse_ical(
    text: str,
    *,
    source: str,
    region: str,
    event_url: str,
    types: EventTypes,
    today: date | None = None,
    spans: bool = False,
) -> list[Event]:
    """event_url darf {uid} enthalten, zum Beispiel https://…/calendar/#event={uid}.
    spans: DTEND lesen und mehrtägige Termine als solche führen."""
    last = (today or date.today()) + timedelta(days=HORIZON_DAYS)
    events, current = [], None
    for line in _unfold(text):
        if line == "BEGIN:VEVENT":
            current = {}
            excluded = set()
        elif line == "END:VEVENT" and current is not None:
            start, all_day = _when(*current.get("DTSTART", ("", "")))
            if start is not None and current.get("SUMMARY"):
                uid = current.get("UID", ("", ""))[1]
                url = current.get("URL", ("", ""))[1].strip()
                if not url.startswith("https://"):
                    url = event_url.replace("{uid}", uid)
                rule = current.get("RRULE", ("", ""))[1]
                title = _unescape(current["SUMMARY"][1])
                kind = types.classify(title, _unescape(current.get("CATEGORIES", ("", ""))[1]))
                end_day = _last_day(start, current.get("DTEND", ("", ""))) if spans and not rule else ""
                for moment in _occurrences(start, rule, excluded, last) if rule else [start]:
                    events.append(
                        Event(
                            title=title,
                            day=moment.date().isoformat(),
                            time="" if all_day else moment.strftime("%H:%M"),
                            location=_unescape(current.get("LOCATION", ("", ""))[1]),
                            url=url,
                            source=source,
                            region=region,
                            type=kind,
                            end_day=end_day,
                        )
                    )
            current = None
        elif current is not None and ":" in line:
            head, _, value = line.partition(":")
            name, _, params = head.partition(";")
            if name.upper() == "EXDATE":
                excluded.update(v[:8] for v in value.split(","))
            else:
                current.setdefault(name.upper(), (params, value))
    return events


def upcoming(events: list[Event], today: date) -> list[Event]:
    last = today + timedelta(days=HORIZON_DAYS)
    unique = {(e.day, e.time, e.title, e.origin): e for e in events}
    return sorted(
        (
            e
            for e in unique.values()
            if today <= date.fromisoformat(e.end_day or e.day) and date.fromisoformat(e.day) <= last
        ),
        key=lambda e: (e.day, e.time, e.title),
    )


def save_events(path: Path, events: list[Event], today: date) -> None:
    data = {"updated": today.isoformat(), "events": [e.to_dict() for e in events]}
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def load_events(path: Path) -> list[Event]:
    path = Path(path)
    if not path.exists():
        return []
    return [Event(**e) for e in json.loads(path.read_text(encoding="utf-8"))["events"]]
