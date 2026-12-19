"""Datenmodell: ein Beitrag im Feed."""

from dataclasses import asdict, dataclass
from datetime import datetime

# Arten von Beiträgen, in der Reihenfolge der Filter auf der Seite
KINDS = [
    ("video", "Videos", "🎬"),
    ("short", "Shorts & Reels", "📱"),
    ("news", "News & Blogs", "📰"),
    ("podcast", "Podcasts", "🎙"),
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
    found: str = ""  # Tag, an dem der Lauf den Beitrag zuerst gesehen hat (JJJJ-MM-TT)

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def published_at(self) -> datetime:
        return datetime.fromisoformat(self.published)
