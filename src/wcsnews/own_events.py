"""Von Hand eingetragene Termine aus data/termine.ics, ein VEVENT je Termin.

Für Termine, die in keinem Kalender der Sammlung stehen. Sie erscheinen immer und gewinnen gegen denselben Termin
aus einer anderen Quelle. Anders als ein lokaler Kalender verdrängen sie aber keine Termine der Sammelquellen in
ihrer Gegend. Die Datei schreibt ein Mensch, darum prüft load_own_events sie streng.
"""

from datetime import date
from pathlib import Path

from .event_types import EventTypes
from .geo import city_of
from .ical import Event, _unescape, _unfold, _when, parse_ical

SOURCE = "WCS Neuigkeiten"  # steht auf der Seite als Quelle


def _entries(text: str, path: Path) -> list[dict]:
    lines = [line.strip() for line in _unfold(text) if line.strip()]
    if not lines or lines[0] != "BEGIN:VCALENDAR" or lines[-1] != "END:VCALENDAR":
        raise ValueError(f"{path}: Die Datei muss mit BEGIN:VCALENDAR beginnen und mit END:VCALENDAR enden")
    entries, current = [], None
    for line in lines:
        if line == "BEGIN:VEVENT":
            if current is not None:
                raise ValueError(f"{path}: Vor dem {len(entries) + 2}. Termin fehlt END:VEVENT")
            current = {}
        elif line == "END:VEVENT":
            if current is None:
                raise ValueError(f"{path}: END:VEVENT ohne BEGIN:VEVENT")
            entries.append(current)
            current = None
        elif current is not None and ":" in line:
            head, _, value = line.partition(":")
            name, _, params = head.partition(";")
            current.setdefault(name.upper(), (params, value.strip()))
    if current is not None:
        raise ValueError(f"{path}: Beim letzten Termin fehlt END:VEVENT")
    return entries


def _problem(entry: dict, types: EventTypes) -> str:
    """Was an einem Eintrag nicht stimmt, leer wenn alles passt."""
    def value(name: str) -> str:
        return _unescape(entry.get(name, ("", ""))[1])

    if missing := [n for n in ("SUMMARY", "DTSTART", "LOCATION", "URL") if not value(n)]:
        return f"es fehlt {', '.join(missing)}"
    start, _ = _when(*entry["DTSTART"])
    if start is None:
        return "DTSTART ist unlesbar, richtig ist 20270122 oder 20270122T200000"
    if "DTEND" in entry:
        end, _ = _when(*entry["DTEND"])
        if end is None or end <= start:
            return "DTEND ist unlesbar oder liegt nicht nach DTSTART"
    if not value("URL").startswith("https://"):
        return "URL muss mit https:// beginnen"
    if not city_of(value("LOCATION")):
        return "LOCATION braucht am Ende die Stadt, etwa „Saal, Straße 1, 01156 Dresden“"
    if "RRULE" in entry and "FREQ=WEEKLY" not in entry["RRULE"][1]:
        return "RRULE kann nur wöchentliche Wiederholungen (FREQ=WEEKLY)"
    if types.classify(value("SUMMARY"), value("CATEGORIES")) in types.excluded():
        return "gilt als Kurs und würde nicht erscheinen; CATEGORIES auf party, workshop, festival oder stammtisch setzen"
    return ""


def load_own_events(path: Path, types: EventTypes, today: date) -> list[Event]:
    path = Path(path)
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    for number, entry in enumerate(_entries(text, path), 1):
        if problem := _problem(entry, types):
            name = _unescape(entry.get("SUMMARY", ("", ""))[1]) or "ohne Titel"
            raise ValueError(f"{path}: {number}. Termin ({name}): {problem}")
    return parse_ical(text, source=SOURCE, region="", event_url="", types=types, today=today, spans=True)
