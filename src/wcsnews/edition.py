"""Eine Ausgabe auswählen und speichern. Gespeicherte Ausgaben ändern sich nie mehr."""

import json
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from pathlib import Path

from .model import Edition, Item

WINDOW_DAYS = 7  # so alt darf ein Beitrag höchstens sein
MAX_PER_SOURCE = 4
MAX_ITEMS = 40


def select(
    candidates: Iterable[Item], seen_urls: set[str], today: date, *, now: datetime | None = None
) -> list[Item]:
    """Neue Beiträge der letzten Tage, neueste zuerst, je Quelle höchstens MAX_PER_SOURCE."""
    now = now or datetime.combine(today, datetime.max.time()).astimezone()
    oldest = now - timedelta(days=WINDOW_DAYS)
    fresh = {}
    for item in candidates:
        if item.url in seen_urls or item.url in fresh:
            continue
        if not (oldest <= item.published_at <= now + timedelta(hours=1)):
            continue
        fresh[item.url] = item
    chosen, per_source = [], {}
    for item in sorted(fresh.values(), key=lambda i: i.published, reverse=True):
        if per_source.get(item.source, 0) >= MAX_PER_SOURCE:
            continue
        per_source[item.source] = per_source.get(item.source, 0) + 1
        chosen.append(item)
    return chosen[:MAX_ITEMS]


class EditionStore:
    def __init__(self, directory: Path):
        self.directory = Path(directory)

    def path(self, day: date) -> Path:
        return self.directory / f"{day.isoformat()}.json"

    def exists(self, day: date) -> bool:
        return self.path(day).exists()

    def save(self, edition: Edition) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        data = {"day": edition.day.isoformat(), "items": [i.to_dict() for i in edition.items]}
        self.path(edition.day).write_text(
            json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )

    def load_all(self) -> list[Edition]:
        """Alle Ausgaben, neueste zuerst."""
        editions = []
        for file in sorted(self.directory.glob("*.json"), reverse=True):
            data = json.loads(file.read_text(encoding="utf-8"))
            editions.append(
                Edition(date.fromisoformat(data["day"]), [Item(**i) for i in data["items"]])
            )
        return editions

    def seen_urls(self, before: date | None = None) -> set[str]:
        """Adressen aller Beiträge früherer Ausgaben (vor dem Tag before, falls angegeben)."""
        return {
            item.url
            for edition in self.load_all()
            if before is None or edition.day < before
            for item in edition.items
        }
