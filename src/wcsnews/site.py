"""Baut die statische Website aus Feed, Community-Liste und Terminen."""

import shutil
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .community import KIND_LABELS
from .event_types import EventTypes, load_event_types
from .model import KINDS, Item

HERE = Path(__file__).parent
SITE_NAME = "WCS Neuigkeiten"
FRONT_PAGE_ITEMS = 60  # so viele Beiträge zeigt die Startseite, ältere stehen im Archiv
FEED_ITEMS = 50
# Die Seiten des Feeds. Videos liegen auf der Startseite, Blogs und News in einem Unterordner.
SECTIONS = [
    {"key": "videos", "prefix": "", "title": "Videos", "kinds": ("video", "short"),
     "intro": "Videos und Shorts aus der Community, neueste zuerst."},
    {"key": "blogs", "prefix": "blogs/", "title": "Blogs & News", "kinds": ("news",),
     "intro": "Artikel, Blogs und Ankündigungen aus der Community, neueste zuerst."},
]  # fmt: skip
MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember"]  # fmt: skip


def german_date(day) -> str:
    return f"{day.day}. {MONTHS[day.month - 1]} {day.year}"


WEEKDAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]


def german_weekday(iso: str) -> str:
    day = date.fromisoformat(iso)
    return f"{WEEKDAYS[day.weekday()]}, {german_date(day)}"


def german_month(key: str) -> str:
    year, month = key.split("-")
    return f"{MONTHS[int(month) - 1]} {year}"


def by_month(items: list[Item]) -> dict[str, list[Item]]:
    """Beiträge nach Monat ihres Erscheinens, neuester Monat zuerst."""
    months: dict[str, list[Item]] = {}
    for item in sorted(items, key=lambda i: i.published, reverse=True):
        months.setdefault(item.published[:7], []).append(item)
    return months


def build_site(
    items: list[Item],
    sites: list[dict],
    status: dict,
    events: list,
    output: Path,
    site_url: str = "",
    plausible: str | None = None,
    types: EventTypes | None = None,
) -> None:
    """Ohne site_url bleiben alle Links relativ, die Seite lässt sich dann lokal ansehen."""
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
    env.filters["german_month"] = german_month
    env.filters["german_day"] = lambda iso: german_date(date.fromisoformat(iso[:10]))
    shared = {
        "site_name": SITE_NAME,
        "plausible": plausible,
        "site_url": site_url.rstrip("/"),
    }

    def write(path: str, template: str, **context) -> None:
        target = output / path
        target.parent.mkdir(parents=True, exist_ok=True)
        depth = path.count("/")
        root = "../" * depth
        target.write_text(
            env.get_template(template).render(**{**shared, "root": root, **context}), encoding="utf-8"
        )

    items = sorted(items, key=lambda i: i.published, reverse=True)
    for section in SECTIONS:
        mine = [i for i in items if i.kind in section["kinds"]]
        months = by_month(mine)
        kinds = [k for k in KINDS if k[0] in section["kinds"] and any(i.kind == k[0] for i in mine)]
        prefix = section["prefix"]
        common = {"section": section, "kinds": kinds, "active": section["key"]}
        write(f"{prefix}index.html", "feed.html", months=by_month(mine[:FRONT_PAGE_ITEMS]),
              more=len(mine) > FRONT_PAGE_ITEMS, **common)  # fmt: skip
        keys = list(months)
        for n, key in enumerate(keys):
            write(
                f"{prefix}archiv/{key}/index.html",
                "feed.html",
                months={key: months[key]},
                month=key,
                newer=keys[n - 1] if n > 0 else None,
                older=keys[n + 1] if n + 1 < len(keys) else None,
                **common,
            )
        write(f"{prefix}archiv/index.html", "archive.html", months=months, **common)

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
        env.get_template("feed.xml").render(**shared, items=items[:FEED_ITEMS], updated=updated),
        encoding="utf-8",
    )
