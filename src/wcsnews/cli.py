"""Befehle:  wcsnews collect | check-community | collect-events | site | youtube-id | propose | discover | cleanup | slots | handle-event | actors | check-data"""

import argparse
import json
import os
import sys
from functools import partial
from dataclasses import replace
from datetime import UTC, datetime
from itertools import chain, islice
from pathlib import Path

from . import candidates as proposals
from . import cleanup as cleaning
from . import discover as discovering
from . import review as reviewing
from .actors import KIND_LABELS, Actors
from .copilot import Copilot
from .describing import describe
from .calendars import DEFAULT_COVER_KM, merge, parse, without_cities
from .feeds import SourceUnavailable, fetch_source, is_reachable, is_youtube_short, make_client, run_queue
from .event_types import load_event_types
from .geo import Geocoder, city_of, normalize_city
from .ical import load_events, save_events, upcoming
from .manual import load_manual
from .memory import Memory
from .own_events import SOURCE as OWN_SOURCE
from .own_events import load_own_events
from .site import build_site
from .store import ItemStore, new_items

DATA = Path("data")


def collect(args) -> int:
    """Alle Quellen lesen und neue Beiträge an den Feed anhängen."""
    store = ItemStore(DATA / "items.json")
    known = store.load()
    today = datetime.now(UTC).date()
    candidates, failures, outcomes = [], [], []
    sources = Actors(DATA).feeds()
    with make_client(defer=True) as client, make_client() as patient:
        # Antwortet eine Quelle nicht, kommt sie ans Ende der Warteschlange; die anderen sind inzwischen dran.
        for source, (items, error) in zip(sources, run_queue(sources, lambda s: fetch_source(client, s))):
            outcomes.append((source, error is None))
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
    Memory(DATA).record(outcomes, today)  # für den Aufräumer
    print(f"{len(fresh)} neue Beiträge, {len(known) + len(fresh)} insgesamt, {len(failures)} Quellen gestört.")
    return 0


def check_community(args) -> int:
    checked = Actors(DATA).pages()
    with make_client(defer=True) as client:
        outcomes = run_queue(checked, lambda s: is_reachable(client, s["url"]))
    reachable = [(page, error is None and bool(ok)) for page, (ok, error) in zip(checked, outcomes)]
    Memory(DATA).record(reachable, datetime.now(UTC).date())
    for page, ok in reachable:
        if not ok:
            print(f"::warning::{page['url']} antwortet nicht")
    return 0


def origin_of(address: dict) -> tuple[str, str]:
    """Woran Beiträge und Termine ihre Adresse erkennen: Kennung des Akteurs und Kürzel."""
    return address["actor"], address["address"]


def locate(event, geocoder):
    """Stadt und Koordinaten eines Termins. Ist die Stadt unbekannt, gilt die Region."""
    city = normalize_city(event.city) if event.city else city_of(event.location)
    where = geocoder.locate(city) if city else None
    if where is None and event.region:
        city, where = event.region, geocoder.locate(event.region)
    lat, lon = where or (None, None)
    return replace(event, city=city, lat=lat, lon=lon)


def collect_events(args) -> int:
    """Alle Kalender der Akteure lesen. Fällt einer aus, bleiben seine alten Termine."""
    calendars = Actors(DATA).calendars()
    path = DATA / "events.json"
    today = datetime.now(UTC).date()
    kept = load_events(path)
    types = load_event_types(DATA / "event-types.toml")
    found: dict[tuple[str, str], list] = {}

    def read(calendar):
        response = client.get(calendar["url"])
        response.raise_for_status()
        return parse(calendar, response.text, types, today)

    with make_client(defer=True) as client, make_client() as patient:
        geocoder = Geocoder(DATA / "geocache.json", patient)
        outcomes = list(run_queue(calendars, read))
        Memory(DATA).record([(c, error is None) for c, (_, error) in zip(calendars, outcomes)], today)  # für den Aufräumer
        for calendar, (events, error) in zip(calendars, outcomes):
            origin = origin_of(calendar)
            if error is not None:
                print(f"::warning::Kalender {calendar['name']}: {error}")
                events = [e for e in kept if e.origin == origin]
            events = without_cities(events, calendar.get("exclude_cities", []))
            events = [e for e in events if e.type not in types.excluded()]
            found[origin] = [locate(e, geocoder) for e in upcoming(events, today)]
        try:
            own = load_own_events(DATA / "termine.ics", types, today)
        except ValueError as error:  # ein Tippfehler hält die anderen Termine nicht auf
            print(f"::warning::{error}")
            own = [e for e in kept if e.source == OWN_SOURCE]
        own = [locate(e, geocoder) for e in upcoming(own, today)]
        geocoder.save()
    local = [e for c in calendars if c["role"] == "local" for e in found[origin_of(c)]]
    fallback = [e for c in calendars if c["role"] == "fallback" for e in found[origin_of(c)]]
    cover = {origin_of(c): c.get("covers_km", DEFAULT_COVER_KM) for c in calendars}
    events = upcoming(merge(local, fallback, cover, own), today)
    save_events(path, events, today)
    for calendar in calendars:
        shown = sum(e.origin == origin_of(calendar) for e in events)
        print(f"{calendar['name']}: {len(found[origin_of(calendar)])} gelesen, {shown} gezeigt")
    print(f"Von Hand eingetragen: {len(own)}")
    return 0


def site(args) -> int:
    # Beiträge und Termine entfernter Adressen verschwinden von der Seite
    actors = Actors(DATA)
    shown = {origin_of(a) for a in actors.feeds() + actors.calendars()}
    by_hand = {(i.actor, i.source) for i in load_manual(DATA / "manual.toml")}

    def named(entries: list) -> list:
        return [replace(e, source=actors.name(e.actor, e.source)) for e in entries]

    items = [i for i in ItemStore(DATA / "items.json").load()
             if ((i.actor, i.address) in shown if i.address else (i.actor, i.source) in by_hand)]
    build_site(
        named(items),
        actors.collection(),
        named([e for e in load_events(DATA / "events.json") if not e.address or e.origin in shown]),
        Path(args.output),
        site_url=args.site_url or "",
        plausible=args.plausible,
        types=load_event_types(DATA / "event-types.toml"),
    )
    print(f"Seite gebaut in {args.output}")
    return 0


def youtube_id(args) -> int:
    """Kanal-Kennung zu einem @Namen finden, für das Feld youtube einer Adresse."""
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


def github() -> proposals.GitHub:
    return proposals.GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])


def propose(args) -> int:
    """Einen Kandidaten als Issue vorschlagen (von Hand oder aus einer JSON-Datei)."""
    if args.file:
        found = proposals.Candidate.from_dict(json.loads(Path(args.file).read_text(encoding="utf-8")))
    else:
        found = proposals.Candidate(
            kind=args.kind, name=args.name, url=args.url or "", youtube=args.youtube or "", region=args.region or "",
            lang=args.lang, description=args.description or "", site_kind=args.site_kind, feed=args.feed or "",
        )
    gh, today = github(), datetime.now(UTC).date()
    if not args.review:
        print(proposals.propose(gh, DATA, found).message)
        return 0
    with make_client() as client:
        hosts, places = reviewing.load_blocklist(DATA / "blocklist.toml"), reviewing.load_places(DATA / "geocache.json")
        outcome = proposals.propose(
            gh, DATA, found, today=today,
            review=lambda c: reviewing.check(c, client, Copilot().judge, places, hosts, today),
            describe=None if args.description else partial(describe, client, Copilot().describe),
        )
    if outcome.status == "rejected":  # rejected.toml ist geändert, jetzt veröffentlichen
        proposals.Git().publish_main(f"Abgelehnt: {found.name}", gh.default_branch())
    print(outcome.message)
    return 0


def discover(args) -> int:
    """Neue Quellen suchen, prüfen und als Issues vorschlagen. --dry-run: nur ansehen, nichts anlegen."""
    today = datetime.now(UTC).date()
    with make_client() as client:
        if args.dry_run:
            hosts, places = reviewing.load_blocklist(DATA / "blocklist.toml"), reviewing.load_places(DATA / "geocache.json")
            found_ones = chain(islice(discovering.persons(client, DATA, None), args.limit // 3),
                              islice(discovering.media(client, DATA), args.limit // 3), discovering.candidates(client, DATA))
            for n, found in enumerate(found_ones, 1):
                verdict = reviewing.check(found, client, None, places, hosts, today)
                print(f"{verdict.verdict:10} {found.kind:9} {found.name[:40]:40} {found.url or found.youtube} | "
                      f"{found.facts.get('Fundort', '')} | {verdict.reason}")
                if n >= args.limit:
                    break
            return 0
        copilot = Copilot()
        for line in discovering.run(github(), proposals.Git(), DATA, client, copilot.judge, today, copilot.people,
                                     partial(describe, client, copilot.describe)):
            print(line)
    return 0


def cleanup(args) -> int:
    """Tote und verwerbte Quellen als Pull Request zum Entfernen vorschlagen. --dry-run: nur ansehen."""
    today = datetime.now(UTC).date()
    if args.record_kept:
        print("\n".join(cleaning.record_kept(github(), proposals.Git(), DATA, today)) or "Nichts zu vermerken.")
        return 0
    with make_client() as client:
        if args.dry_run:
            for f in cleaning.find(client, DATA, today):
                print(f"{f.what:9} {f.name}: {f.reason}")
            return 0
        for line in cleaning.run(github(), proposals.Git(), DATA, client, today):
            print(line)
    return 0


def slots(args) -> int:
    """Gibt aus, wie viele neue Funde Platz haben (0 = die Suche kann entfallen)."""
    print(proposals.free_slots(github()))
    return 0


def site_probe() -> discovering.Probe:
    return discovering.Probe(make_client(), DATA)


def handle_event(args) -> int:
    """Auf einen Kommentar im Kandidaten-Issue oder dessen Schließen reagieren (aus dem Workflow)."""
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    result = proposals.handle_event(
        github(), proposals.Git(), DATA, os.environ["GITHUB_REPOSITORY_OWNER"],
        os.environ["GITHUB_EVENT_NAME"], event, datetime.now(UTC).date(), reviser=Copilot(), probe=site_probe(),
    )
    print(result)
    return 0


def answer_open(args) -> int:
    """Kommentare nachholen, auf die noch keine Antwort kam. Setzt den Arbeitsordner auf main zurück (nur im Workflow)."""
    log, ok = proposals.answer_all(github(), proposals.Git(), DATA, os.environ["GITHUB_REPOSITORY_OWNER"],
                                   datetime.now(UTC).date(), reviser=Copilot(), probe=site_probe())
    print("\n".join(log))
    return 0 if ok else 1


def list_actors(args) -> int:
    """Alle Akteure auf einen Blick, * = in der Sammlung. Mit Kennung oder Namen: alles, was wir über einen wissen."""
    actors = Actors(DATA)
    if args.actor:
        id = actors.find(args.actor)
        if not id:
            print(f"Den Akteur „{args.actor}“ gibt es nicht.", file=sys.stderr)
            return 1
        actor, memory = actors.get(id), Memory(DATA)
        print(f"{actor.name} ({id}){', in der Sammlung' if actor.listed else ''}")
        for a in actor.addresses:
            since, kept = memory.silent_since({**a.fields, "actor": id, "address": a.key}), a.fields.get("kept")
            print(f"  {a.key:12} {a.url}" + (f" | antwortet seit {since} nicht" if since else "") + (f" | behalten am {kept}" if kept else ""))
        for r in memory.rejections(id):
            print(f"  abgelehnt    {r.get('url') or r['id']} | {r['date']}: {r.get('reason', 'ohne Grund')}")
        return 0
    for a in actors:
        print(f"{'*' if a.listed else ' '} {a.id:32} {a.name[:42]:42} {a.region:14} {', '.join(x.key for x in a.addresses)}")
    return 0


def check_data(args) -> int:
    proposals.check_data(DATA)
    print("Datendateien in Ordnung.")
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

    p = commands.add_parser("propose", help="Einen neuen Fund als Issue vorschlagen")
    p.add_argument("--file", help="JSON-Datei mit dem Kandidaten statt der Einzelangaben")
    p.add_argument("--kind", choices=sorted(proposals.KINDS))
    p.add_argument("--name")
    p.add_argument("--url")
    p.add_argument("--youtube", help="Kanal-ID (UC…), nur bei kind youtube")
    p.add_argument("--region")
    p.add_argument("--lang", default="de")
    p.add_argument("--description")
    p.add_argument("--site-kind", default="community", choices=sorted(KIND_LABELS))
    p.add_argument("--feed")
    p.add_argument("--review", action="store_true",
                   help="Prüfer einschalten: Werbung und DACH-Bezug prüfen, Klares lehnt er selbst ab")
    p.set_defaults(run=propose)

    p = commands.add_parser("discover", help="Neue Quellen suchen und als Issues vorschlagen")
    p.add_argument("--dry-run", action="store_true", help="Nur ansehen: Kandidaten und Urteile ausgeben, nichts anlegen")
    p.add_argument("--limit", type=int, default=15, help="bei --dry-run: so viele Kandidaten ansehen")
    p.set_defaults(run=discover)

    p = commands.add_parser("cleanup", help="Tote und verwerbte Quellen zum Entfernen vorschlagen")
    p.add_argument("--dry-run", action="store_true", help="Nur ansehen, nichts anlegen")
    p.add_argument("--record-kept", action="store_true", help="Nur vermerken, was der Inhaber behalten will (Workflow)")
    p.set_defaults(run=cleanup)

    p = commands.add_parser("slots", help="Wie viele neue Funde noch Platz haben")
    p.set_defaults(run=slots)

    p = commands.add_parser("handle-event", help="Auf einen Kommentar im Fund-Issue reagieren (Workflow)")
    p.set_defaults(run=handle_event)

    p = commands.add_parser("answer-open", help="Unbeantwortete Kommentare in Fund-Issues nachholen (Workflow)")
    p.set_defaults(run=answer_open)

    p = commands.add_parser("actors", help="Alle Akteure auflisten, * = in der Sammlung")
    p.add_argument("actor", nargs="?", help="Kennung oder Name: alles über diesen einen")
    p.set_defaults(run=list_actors)

    p = commands.add_parser("check-data", help="Quelldateien prüfen")
    p.set_defaults(run=check_data)

    args = parser.parse_args()
    sys.exit(args.run(args))
