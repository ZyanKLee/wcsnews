"""Baut die statische Website aus den gespeicherten Ausgaben."""

import shutil
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .community import KIND_LABELS
from .event_types import EventTypes, load_event_types
from .model import SECTIONS, Edition

HERE = Path(__file__).parent
SITE_NAME = "WCS Neuigkeiten"
MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember"]  # fmt: skip


def german_date(day) -> str:
    return f"{day.day}. {MONTHS[day.month - 1]} {day.year}"


WEEKDAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]


def german_weekday(iso: str) -> str:
    day = date.fromisoformat(iso)
    return f"{WEEKDAYS[day.weekday()]}, {german_date(day)}"


def build_site(
    editions: list[Edition],
    sites: list[dict],
    status: dict,
    events: list,
    output: Path,
    site_url: str = "",
    plausible: str | None = None,
    types: EventTypes | None = None,
) -> None:
    """editions: neueste zuerst. Ohne site_url bleiben alle Links relativ (lokal ansehbar)."""
    types = types or load_event_types()
    if plausible is not None and not plausible.startswith("https://"):
        raise ValueError("Das Plausible-Skript muss eine https-Adresse sein")
    output = Path(output)
    if output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True)
    shutil.copytree(HERE / "static", output, dirs_exist_ok=True)

    env = Environment(
        loader=FileSystemLoader(HERE / "templates"),
        autoescape=select_autoescape(["html", "xml"]),  # fremder Text ist nie HTML
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["german_date"] = german_date
    shared = {
        "site_name": SITE_NAME,
        "sections": SECTIONS,
        "plausible": plausible,
        "site_url": site_url.rstrip("/"),
    }

    def write(path: str, template: str, **context) -> None:
        target = output / path
        target.parent.mkdir(parents=True, exist_ok=True)
        depth = path.count("/")
        root = "../" * depth
        target.write_text(
            env.get_template(template).render(**shared, root=root, **context), encoding="utf-8"
        )

    latest = editions[0] if editions else None
    write("index.html", "edition.html", edition=latest, active="feed",
          previous=editions[1] if len(editions) > 1 else None)  # fmt: skip
    for i, edition in enumerate(editions):
        write(
            f"{edition.day.isoformat()}/index.html",
            "edition.html",
            edition=edition,
            active="archive",
            previous=editions[i + 1] if i + 1 < len(editions) else None,
            following=editions[i - 1] if i > 0 else None,
        )
    write("archiv/index.html", "archive.html", editions=editions, active="archive")

    groups = {}
    for site in sites:
        info = status.get(site["url"], {})
        groups.setdefault(site["kind"], []).append({**site, "down_since": info.get("down_since")})
    write("community/index.html", "community.html", groups=groups, labels=KIND_LABELS, active="community")

    days = {}
    for event in events:
        days.setdefault(event.day, []).append(event)
    cities = Counter(e.city or e.region for e in events)
    places = {
        e.city: [e.lat, e.lon] for e in events if e.city and e.lat is not None
    }  # Koordinaten je Stadt für Karte und Umkreis
    write(
        "termine/index.html",
        "events.html",
        days=days,
        active="events",
        german_day=german_weekday,
        german_short=lambda iso: date.fromisoformat(iso).strftime("%d.%m."),
        types=[t for t in types.types if any(e.type == t.key for e in events)],
        type_of={t.key: t for t in types.types},
        cities=sorted(cities.items()),
        places=places,
    )

    updated = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    (output / "feed.xml").write_text(
        env.get_template("feed.xml").render(**shared, editions=editions[:30], updated=updated),
        encoding="utf-8",
    )
