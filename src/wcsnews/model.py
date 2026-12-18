"""Datenmodell: ein Beitrag im Feed und eine Ausgabe (ein Tag)."""

from dataclasses import asdict, dataclass
from datetime import date, datetime

# Reihenfolge der Abschnitte auf der Seite
SECTIONS = [
    ("video", "Videos"),
    ("short", "Shorts & Reels"),
    ("news", "News & Blogs"),
]


@dataclass(frozen=True)
class Item:
    url: str
    title: str
    source: str
    kind: str  # news | video | short
    published: str  # ISO 8601, UTC
    lang: str = ""
    summary: str = ""
    thumbnail: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def published_at(self) -> datetime:
        return datetime.fromisoformat(self.published)


@dataclass(frozen=True)
class Edition:
    day: date
    items: list[Item]

    def section(self, kind: str) -> list[Item]:
        return [i for i in self.items if i.kind == kind]
