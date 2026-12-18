"""Termine aus iCal-Kalendern lesen und als kommende Termine speichern."""

import json
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

LOCAL = ZoneInfo("Europe/Berlin")
HORIZON_DAYS = 120  # so weit im Voraus zeigt die Seite Termine


@dataclass(frozen=True)
class Event:
    title: str
    day: str  # JJJJ-MM-TT, deutsche Ortszeit
    time: str  # HH:MM oder "" bei ganztägigen Terminen
    location: str
    url: str
    source: str
    region: str

    def to_dict(self) -> dict:
        return asdict(self)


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


def parse_ical(text: str, *, source: str, region: str, event_url: str) -> list[Event]:
    """event_url darf {uid} enthalten, zum Beispiel https://…/calendar/#event={uid}."""
    events, current = [], None
    for line in _unfold(text):
        if line == "BEGIN:VEVENT":
            current = {}
        elif line == "END:VEVENT" and current is not None:
            start, all_day = _when(*current.get("DTSTART", ("", "")))
            if start is not None and current.get("SUMMARY"):
                uid = current.get("UID", ("", ""))[1]
                url = current.get("URL", ("", ""))[1].strip()
                if not url.startswith("https://"):
                    url = event_url.replace("{uid}", uid)
                events.append(
                    Event(
                        title=_unescape(current["SUMMARY"][1]),
                        day=start.date().isoformat(),
                        time="" if all_day else start.strftime("%H:%M"),
                        location=_unescape(current.get("LOCATION", ("", ""))[1]),
                        url=url,
                        source=source,
                        region=region,
                    )
                )
            current = None
        elif current is not None and ":" in line:
            head, _, value = line.partition(":")
            name, _, params = head.partition(";")
            current.setdefault(name.upper(), (params, value))
    return events


def upcoming(events: list[Event], today: date) -> list[Event]:
    last = today + timedelta(days=HORIZON_DAYS)
    unique = {(e.day, e.time, e.title, e.source): e for e in events}
    return sorted(
        (e for e in unique.values() if today <= date.fromisoformat(e.day) <= last),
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
