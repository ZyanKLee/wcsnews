"""Kalender lesen (iCal, FOMO.dance, Weekenders) und zu einer Terminliste zusammenführen.

Lokale Kalender gelten immer. Sammelquellen ("fallback") füllen nur Lücken: Ihre Termine
fallen weg, wenn sie nahe einer Stadt liegen, für die ein lokaler Kalender Termine führt.
Siehe data/calendars.toml.
"""

import json
import math
import re
import tomllib
from datetime import date, datetime, timedelta
from pathlib import Path

from .event_types import EventTypes
from .geo import city_of
from .ical import LOCAL, Event, parse_ical

DEFAULT_COVER_KM = 25
FORMATS = {"ical", "fomo", "weekenders"}
# Diese Wörter verraten nicht, ob zwei Titel denselben Termin meinen
COMMON_WORDS = {
    "west", "coast", "swing", "wcs", "party", "social", "workshop", "festival", "weekend",
    "event", "dance", "dancing", "with", "mit", "und", "and", "the", "der", "die", "das",
}  # fmt: skip


def load_calendars(path: Path) -> list[dict]:
    calendars = tomllib.loads(Path(path).read_text(encoding="utf-8")).get("calendar", [])
    for c in calendars:
        if c.get("role") not in {"local", "fallback"} or c.get("format") not in FORMATS:
            raise ValueError(f"{path}: role oder format bei {c.get('name')} ungültig")
        if not c["url"].startswith("https://"):
            raise ValueError(f"{path}: nur https-Adressen, {c['name']}")
        if c["role"] == "local" and not c.get("region"):
            raise ValueError(f"{path}: {c['name']} braucht eine region")
    return calendars


def parse(calendar: dict, body: str, types: EventTypes, today: date) -> list[Event]:
    if calendar["format"] == "ical":
        return parse_ical(
            body,
            source=calendar["name"],
            region=calendar.get("region", ""),
            event_url=calendar.get("event_url", calendar["url"]),
            types=types,
            today=today,
        )
    countries = {c.upper() for c in calendar.get("countries", ["DE"])}
    if calendar["format"] == "fomo":
        return parse_fomo(json.loads(body), calendar["name"], types, countries)
    return parse_weekenders(json.loads(body), calendar["name"], types, countries)


def without_cities(events: list[Event], names: list[str]) -> list[Event]:
    """Termine fallen weg, wenn Stadt oder Ortsangabe einen der Namen enthält."""
    if not names:
        return events
    pattern = re.compile(r"(?<!\w)(" + "|".join(re.escape(n) for n in names) + r")(?!\w)", re.IGNORECASE)
    return [e for e in events if not pattern.search(f"{e.city} {e.location}")]


def _first_https(*urls) -> str:
    return next((u for u in urls if isinstance(u, str) and u.startswith("https://")), "")


def parse_fomo(feed: dict, source: str, types: EventTypes, countries: set[str]) -> list[Event]:
    """JSON-Feed von fomo.dance/api/calendar/feed."""
    events = []
    for item in feed.get("items", []):
        if item.get("is_cancelled"):
            continue
        place = item.get("location_info") or {}
        country = (place.get("country") or "").upper()
        location = place.get("address") or place.get("name") or ""
        if not country and re.search(r",\s*(Germany|Deutschland)$", place.get("name") or ""):
            country = "DE"
        if country not in countries:
            continue
        try:
            start = datetime.fromisoformat(item["start_date"])
            end = datetime.fromisoformat(item.get("end_date") or item["start_date"])
        except (KeyError, ValueError):
            continue
        links = item.get("external_links") or {}
        url = _first_https(*(links.get("optional_urls") or []), links.get("registration"))
        venue = place.get("venue_name") or ""
        city = place.get("city") or ""
        events.append(
            Event(
                title=item.get("event_name", "").strip(),
                day=start.date().isoformat(),
                time="" if start.time().isoformat() == "00:00:00" else start.strftime("%H:%M"),
                location=", ".join(p for p in (venue, location) if p) or city,
                url=url or "https://fomo.dance/",
                source=source,
                region="",
                type=types.classify(item.get("event_name", ""), item.get("event_type", "")),
                city=city,
                # Eine Party bis nach Mitternacht ist kein zweitägiger Termin
                end_day=end.date().isoformat()
                if end.date() > start.date() and end - start >= timedelta(hours=18)
                else "",
            )
        )
    return [e for e in events if e.title]


def parse_weekenders(data: dict, source: str, types: EventTypes, countries: set[str]) -> list[Event]:
    """events.json von weekenders.dance. Bekannt ist nur der Sonntag des Wochenendes."""
    events = []
    for item in data.get("events", []):
        if (item.get("country_code") or "").upper() not in countries:
            continue
        try:
            sunday = date.fromisoformat(item["sunday"])
        except (KeyError, ValueError):
            continue
        place = item.get("location") or {}
        links = [link.get("url") for link in item.get("links") or []]
        events.append(
            Event(
                title=item.get("name", "").strip(),
                day=(sunday - timedelta(days=2)).isoformat(),
                time="",
                location=place.get("address") or place.get("name") or "",
                url=_first_https(*links) or "https://weekenders.dance/",
                source=source,
                region="",
                type=types.classify(item.get("name", ""), "festival"),
                end_day=sunday.isoformat(),
            )
        )
    return [e for e in events if e.title]


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def _words(title: str) -> set[str]:
    words = set(re.findall(r"[a-zäöüß0-9]{4,}", title.lower()))
    return words - COMMON_WORDS


def same_event(a: Event, b: Event) -> bool:
    """Gleiche Stadt, überlappende Tage und ein gemeinsames bezeichnendes Wort im Titel."""
    if a.city != b.city:
        return False
    if a.day > (b.end_day or b.day) or b.day > (a.end_day or a.day):
        return False
    return bool(_words(a.title) & _words(b.title))


def _without_duplicates(events: list[Event]) -> list[Event]:
    """Doppelte Termine aus mehreren Quellen: der erste gewinnt."""
    kept: list[Event] = []
    for event in events:
        if not any(same_event(event, k) and event.source != k.source for k in kept):
            kept.append(event)
    return kept


def merge(local: list[Event], fallback: list[Event], cover_km: dict[str, float], own: list[Event] = ()) -> list[Event]:
    """Lokale Termine plus die Termine der Sammelquellen, die in keiner abgedeckten Gegend liegen.
    Doppelte Termine aus mehreren Quellen erscheinen einmal, der Kalender weiter oben in
    calendars.toml gewinnt.

    own: von Hand eingetragene Termine. Sie gewinnen gegen Doppelte, decken aber keine Gegend ab.
    cover_km: Umkreis je lokalem Kalender (Name der Quelle). Termine ohne Koordinaten können
    nicht verglichen werden: Sie bleiben nur, wenn ihre Stadt in keinem lokalen Termin vorkommt.
    """
    covered = {
        (e.lat, e.lon, cover_km.get(e.source, DEFAULT_COVER_KM))
        for e in local
        if e.lat is not None
    }
    local_cities = {e.city for e in local if e.city}

    def is_covered(e: Event) -> bool:
        if e.city in local_cities:
            return True
        if e.lat is None:
            return False
        return any(distance_km((e.lat, e.lon), (lat, lon)) <= km for lat, lon, km in covered)

    return _without_duplicates([*own] + local + [e for e in fallback if not is_covered(e)])


__all__ = ["LOCAL", "load_calendars", "merge", "parse", "same_event"]
