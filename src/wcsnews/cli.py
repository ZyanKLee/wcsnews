"""Befehle:  wcsnews collect | check-community | collect-events | site | youtube-id"""

import argparse
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from . import community
from .edition import EditionStore, select
from .feeds import SourceUnavailable, fetch_source, is_reachable, is_youtube_short, make_client
from .event_types import load_event_types
from .geo import Geocoder, city_of
from .ical import load_events, parse_ical, save_events, upcoming
from .manual import load_manual
from .model import Edition
from .site import build_site

DATA = Path("data")


def collect(args) -> int:
    import tomllib

    store = EditionStore(DATA / "editions")
    today = datetime.now(UTC).date() if args.day is None else datetime.fromisoformat(args.day).date()
    if store.exists(today) and not args.force:
        print(f"Die Ausgabe vom {today} gibt es schon.")
        return 0

    sources = tomllib.loads((DATA / "sources.toml").read_text(encoding="utf-8"))["source"]
    sites = community.load_sites(DATA / "community.toml")
    sources += [
        {"name": s["name"], "kind": "news", "lang": "de", "url": s["feed"]}
        for s in sites
        if s.get("feed") and s["feed"] not in {x.get("url") for x in sources}
    ]

    candidates, failures = [], []
    with make_client() as client:
        for source in sources:
            try:
                candidates += fetch_source(client, source)
            except SourceUnavailable as error:
                failures.append(str(error))
        candidates += load_manual(DATA / "manual.toml")
        seen = store.seen_urls()
        items = select(candidates, seen, today)
        # Kurzvideos erst jetzt prüfen: Das kostet eine Anfrage je Video.
        items = [
            i.__class__(**{**i.to_dict(), "kind": "short"})
            if i.kind == "video" and is_youtube_short(client, i.url)
            else i
            for i in items
        ]

    for failure in failures:
        print(f"::warning::{failure}")
    if not candidates:
        print("Keine Quelle hat geantwortet, es entsteht keine Ausgabe.", file=sys.stderr)
        return 1
    store.save(Edition(today, items))
    print(f"Ausgabe vom {today}: {len(items)} Beiträge, {len(failures)} Quellen gestört.")
    return 0


def check_community(args) -> int:
    sites = community.load_sites(DATA / "community.toml")
    path = DATA / "community-status.json"
    with make_client() as client:
        reachable = {s["url"]: is_reachable(client, s["url"]) for s in sites}
    status = community.update_status(community.load_status(path), reachable, datetime.now(UTC).date())
    community.save_status(path, status)
    for url, ok in reachable.items():
        if not ok:
            print(f"::warning::{url} antwortet nicht")
    return 0


def locate(event, geocoder):
    """Stadt und Koordinaten eines Termins. Ist die Stadt unbekannt, gilt die Region der Seite."""
    city = city_of(event.location)
    where = geocoder.locate(city) if city else None
    if where is None:
        city, where = event.region, geocoder.locate(event.region)
    lat, lon = where or (None, None)
    return replace(event, city=city, lat=lat, lon=lon)


def collect_events(args) -> int:
    """Kalender aller Seiten mit "ical" lesen. Ausfälle behalten die alten Termine der Seite."""
    sites = [s for s in community.load_sites(DATA / "community.toml") if s.get("ical")]
    path = DATA / "events.json"
    today = datetime.now(UTC).date()
    kept = load_events(path)
    types = load_event_types(DATA / "event-types.toml")
    events, failed = [], set()
    with make_client() as client:
        for s in sites:
            try:
                addresses = [s["ical"]] if isinstance(s["ical"], str) else s["ical"]
                for address in addresses:
                    response = client.get(address)
                    response.raise_for_status()
                    events += parse_ical(
                        response.text, source=s["name"], region=s["region"],
                        event_url=s.get("event_url", s["url"]), types=types, today=today,
                    )  # fmt: skip
            except Exception as error:  # eine kaputte Quelle darf die anderen nicht stoppen
                failed.add(s["name"])
                print(f"::warning::Kalender von {s['name']}: {error}")
    events += [e for e in kept if e.source in failed]
    events = upcoming(events, today)
    with make_client() as client:
        geocoder = Geocoder(DATA / "geocache.json", client)
        events = [locate(e, geocoder) for e in events]
        geocoder.save()
    save_events(path, events, today)
    print(f"{len(events)} kommende Termine aus {len(sites)} Kalendern.")
    return 0 if len(failed) < len(sites) or not sites else 1


def site(args) -> int:
    build_site(
        EditionStore(DATA / "editions").load_all(),
        community.load_sites(DATA / "community.toml"),
        community.load_status(DATA / "community-status.json"),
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

    p = commands.add_parser("collect", help="Quellen lesen und die Ausgabe des Tages speichern")
    p.add_argument("--day", help="Tag als JJJJ-MM-TT, Standard: heute (UTC)")
    p.add_argument("--force", action="store_true", help="vorhandene Ausgabe ersetzen")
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
