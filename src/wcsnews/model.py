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


def stored(entry) -> dict:
    """Beitrag oder Termin zum Speichern: Stammt er von der Adresse eines Akteurs, steht dessen Name nicht dabei."""
    data = asdict(entry)
    for name in ("source",) if entry.address else ("actor", "address") if not entry.actor else ("address",):
        del data[name]
    return data


@dataclass(frozen=True)
class Item:
    url: str
    title: str
    kind: str  # news | video | short | podcast
    published: str  # ISO 8601, UTC
    source: str = ""  # Anzeigename; gespeichert nur bei Beiträgen von Hand, sonst gilt der Name des Akteurs
    actor: str = ""  # Kennung des Akteurs
    address: str = ""  # Kürzel seiner Adresse, leer bei Beiträgen von Hand
    lang: str = ""
    summary: str = ""
    thumbnail: str = ""
    found: str = ""  # Tag, an dem der Lauf den Beitrag zuerst gesehen hat (JJJJ-MM-TT)

    def to_dict(self) -> dict:
        return stored(self)

    @property
    def published_at(self) -> datetime:
        return datetime.fromisoformat(self.published)
