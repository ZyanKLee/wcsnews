"""Der Feed als eine Datei: data/items.json, neueste Beiträge zuerst.

Jeder Beitrag kommt genau einmal hinein, beim ersten Lauf, der ihn sieht. Einmal
gespeicherte Beiträge ändern sich nicht mehr.
"""

import json
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

from .model import Item

MAX_AGE_DAYS = 365


class ItemStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> list[Item]:
        if not self.path.exists():
            return []
        return [Item(**i) for i in json.loads(self.path.read_text(encoding="utf-8"))["items"]]

    def save(self, items: list[Item]) -> None:
        items = sorted(items, key=lambda i: (i.published, i.url), reverse=True)
        data = {"items": [i.to_dict() for i in items]}
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def new_items(candidates: list[Item], known: list[Item], today: date) -> list[Item]:
    """Beiträge, die noch nicht im Feed stehen, mit dem heutigen Fundtag. Doppelte
    Adressen unter den Kandidaten zählen einmal. Ältere Beiträge als MAX_AGE_DAYS kommen
    nicht mehr hinein, etwa wenn eine neue Quelle ihre ganze Geschichte im Feed hat."""
    seen = {i.url for i in known}
    oldest = (today - timedelta(days=MAX_AGE_DAYS)).isoformat()
    fresh = []
    for item in candidates:
        if item.url not in seen and item.published[:10] >= oldest:
            seen.add(item.url)
            fresh.append(replace(item, found=today.isoformat()))
    return fresh
