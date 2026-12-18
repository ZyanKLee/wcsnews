"""Einheitliche Arten von Terminen, beschrieben in data/event-types.toml."""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path("data/event-types.toml")
FALLBACK = "sonstiges"


@dataclass(frozen=True)
class EventType:
    key: str
    label: str
    emoji: str
    color: str
    definition: str
    categories: tuple[str, ...]
    keywords: tuple[str, ...]
    exclude: bool = False  # Termine dieser Art erscheinen nicht auf der Seite


@dataclass(frozen=True)
class EventTypes:
    types: tuple[EventType, ...]  # Reihenfolge auf der Seite
    keyword_order: tuple[str, ...]

    def __getitem__(self, key: str) -> EventType:
        return next(t for t in self.types if t.key == key)

    def excluded(self) -> set[str]:
        return {t.key for t in self.types if t.exclude}

    def classify(self, title: str, categories: str) -> str:
        """Kategorie aus dem Kalender vor Wörtern im Titel, sonst "sonstiges"."""
        for category in (c.strip().lower() for c in categories.split(",")):
            for kind in self.types:
                if category in kind.categories:
                    return kind.key
        text = title.lower()
        for key in self.keyword_order:
            if any(re.search(re.escape(word), text) for word in self[key].keywords):
                return key
        return FALLBACK


def load_event_types(path: Path = DEFAULT_PATH) -> EventTypes:
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    types = tuple(
        EventType(
            key=t["key"],
            label=t["label"],
            emoji=t["emoji"],
            color=t["color"],
            definition=t["definition"],
            categories=tuple(c.lower() for c in t.get("categories", [])),
            keywords=tuple(k.lower() for k in t.get("keywords", [])),
            exclude=bool(t.get("exclude", False)),
        )
        for t in data["type"]
    )
    keys = [t.key for t in types]
    if len(set(keys)) != len(keys) or FALLBACK not in keys:
        raise ValueError(f"{path}: Kennungen doppelt oder '{FALLBACK}' fehlt")
    if not re.fullmatch(r"(#[0-9a-fA-F]{6},?)+", ",".join(t.color for t in types)):
        raise ValueError(f"{path}: Farben bitte als #rrggbb angeben")
    order = tuple(data.get("keyword_order", keys))
    if unknown := set(order) - set(keys):
        raise ValueError(f"{path}: unbekannte Arten in keyword_order: {unknown}")
    return EventTypes(types, order)
