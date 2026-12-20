"""Befehle:  wcsnews collect | check-community | collect-events | site | youtube-id"""

import argparse
import sys
import tomllib
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from . import community
from .calendars import DEFAULT_COVER_KM, load_calendars, merge, parse, without_cities
from .feeds import SourceUnavailable, fetch_source, is_reachable, is_youtube_short, make_client, run_queue
from .event_types import load_event_types
from .geo import Geocoder, city_of, normalize_city
from .ical import load_events, save_events, upcoming
from .manual import load_manual
from .site import build_site
from .store import ItemStore, new_items

DATA = Path("data")


def load_sources() -> list[dict]:
    """Quellen aus sources.toml und die Feeds der Community-Seiten."""
    sources = tomllib.loads((DATA / "sources.toml").read_text(encoding="utf-8"))["source"]
    sites = community.load_sites(DATA / "community.toml")
    return sources + [
        {"name": s["name"], "kind": "news", "lang": "de", "url": s["feed"]}
        for s in sites
        if s.get("feed") and s["feed"] not in {x.get("url") for x in sources}
    ]


def collect(args) -> int:
    """Alle Quellen lesen und neue Beiträge an den Feed anhängen."""
    store = ItemStore(DATA / "items.json")
    known = store.load()
    today = datetime.now(UTC).date()
    candidates, failures = [], []
    sources = load_sources()
    with make_client(defer=True) as client, make_client() as patient:
        # Antwortet eine Quelle nicht, kommt sie ans Ende der Warteschlange; die anderen sind inzwischen dran.
        for source, (items, error) in zip(sources, run_queue(sources, lambda s: fetch_source(client, s))):
            if error is None:
                candidates += items
            else:
                failures.append(str(error) if isinstance(error, SourceUnavailable) else f"{source['name']}: {error}")
        candidates += load_manual(DATA / "manual.toml")
        fresh = new_items(candidates, known, today)
        # Kurzvideos nur bei neuen Beiträgen prüfen: Das kostet eine Anfrage je Video.
        fresh = [
            replace(i, kind="short") if i.kind == "video" and is_youtube_short(patient, i.url) else i
            for i in fresh
        ]
    for failure in failures:
        print(f"::warning::{failure}")
    store.save(known + fresh)
    print(f"{len(fresh)} neue Beiträge, {len(known) + len(fresh)} insgesamt, {len(failures)} Quellen gestört.")
    return 0


def check_community(args) -> int:
    sites = community.load_sites(DATA / "community.toml")
    path = DATA / "community-status.json"
    checked = [s for s in sites if s.get("check", True)]
    with make_client(defer=True) as client:
        outcomes = run_queue(checked, lambda s: is_reachable(client, s["url"]))
    reachable = {s["url"]: error is None and ok for s, (ok, error) in zip(checked, outcomes)}
    status = community.update_status(community.load_status(path), reachable, datetime.now(UTC).date())
    community.save_status(path, status)
    for url, ok in reachable.items():
        if not ok:
            print(f"::warning::{url} antwortet nicht")
    return 0


def locate(event, geocoder):
    """Stadt und Koordinaten eines Termins. Ist die Stadt unbekannt, gilt die Region."""
    city = normalize_city(event.city) if event.city else city_of(event.location)
    where = geocoder.locate(city) if city else None
    if where is None and event.region:
        city, where = event.region, geocoder.locate(event.region)
    lat, lon = where or (None, None)
    return replace(event, city=city, lat=lat, lon=lon)


def collect_events(args) -> int:
    """Alle Kalender aus calendars.toml lesen. Fällt einer aus, bleiben seine alten Termine."""
    calendars = load_calendars(DATA / "calendars.toml")
    path = DATA / "events.json"
    today = datetime.now(UTC).date()
    kept = load_events(path)
    types = load_event_types(DATA / "event-types.toml")
    found: dict[str, list] = {}

    def read(calendar):
        response = client.get(calendar["url"])
        response.raise_for_status()
        return parse(calendar, response.text, types, today)

    with make_client(defer=True) as client, make_client() as patient:
        geocoder = Geocoder(DATA / "geocache.json", patient)
        outcomes = run_queue(calendars, read)
        for calendar, (events, error) in zip(calendars, outcomes):
            name = calendar["name"]
            if error is not None:
                print(f"::warning::Kalender {name}: {error}")
                events = [e for e in kept if e.source == name]
            events = without_cities(events, calendar.get("exclude_cities", []))
            events = [e for e in events if e.type not in types.excluded()]
            found[name] = [locate(e, geocoder) for e in upcoming(events, today)]
        geocoder.save()
    local = [e for c in calendars if c["role"] == "local" for e in found[c["name"]]]
    fallback = [e for c in calendars if c["role"] == "fallback" for e in found[c["name"]]]
    cover = {c["name"]: c.get("covers_km", DEFAULT_COVER_KM) for c in calendars}
    events = upcoming(merge(local, fallback, cover), today)
    save_events(path, events, today)
    for calendar in calendars:
        shown = sum(e.source == calendar["name"] for e in events)
        print(f"{calendar['name']}: {len(found[calendar['name']])} gelesen, {shown} gezeigt")
    return 0


def site(args) -> int:
    # Beiträge entfernter Quellen verschwinden von der Seite
    shown = {s["name"] for s in load_sources()} | {i.source for i in load_manual(DATA / "manual.toml")}
    build_site(
        [i for i in ItemStore(DATA / "items.json").load() if i.source in shown],
        community.load_sites(DATA / "community.toml"),
        load_events(DATA / "events.json"),
        Path(args.output),
        site_url=args.site_url or "",
        plausible=args.plausible,
        types=load_event_types(DATA / "event-types.toml"),
    )
    print(f"Seite gebaut in {args.output}")
    return 0


def youtube_id(args) -> int:
    """Kanal-Kennung zu einem @Namen finden, für data/sources.toml."""
    import re

    handle = args.handle.lstrip("@")
    with make_client() as client:
        page = client.get(f"https://www.youtube.com/@{handle}").text
    found = re.search(r"channel_id=(UC[\w-]{22})", page)
    if not found:
        print("Kanal nicht gefunden.", file=sys.stderr)
        return 1
    print(found.group(1))
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="wcsnews")
    commands = parser.add_subparsers(required=True)

    p = commands.add_parser("collect", help="Quellen lesen, neue Beiträge an den Feed anhängen")
    p.set_defaults(run=collect)

    p = commands.add_parser("check-community", help="Prüfen, ob die Community-Seiten antworten")
    p.set_defaults(run=check_community)

    p = commands.add_parser("collect-events", help="Termine aus den iCal-Kalendern holen")
    p.set_defaults(run=collect_events)

    p = commands.add_parser("site", help="Website bauen")
    p.add_argument("--output", default="_site")
    p.add_argument("--site-url")
    p.add_argument("--plausible")
    p.set_defaults(run=site)

    p = commands.add_parser("youtube-id", help="Kanal-ID zu einem @Namen ausgeben")
    p.add_argument("handle")
    p.set_defaults(run=youtube_id)

    args = parser.parse_args()
    sys.exit(args.run(args))
