"""Von Hand eingetragene Beiträge, vor allem Instagram-Reels.

Instagram erlaubt kein automatisches Auslesen. Wer ein gutes Reel findet, trägt es in
data/manual.toml ein, der nächste Lauf nimmt es in den Feed auf. Mit actor = "kennung" steht der Name des Akteurs dabei.
"""

import tomllib
from datetime import UTC, datetime
from pathlib import Path

from .model import Item

KINDS = {"news", "video", "short"}


def load_manual(path: Path) -> list[Item]:
    path = Path(path)
    if not path.exists():
        return []
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    items = []
    for entry in data.get("item", []):
        if not entry["url"].startswith("https://") or entry.get("kind", "short") not in KINDS:
            raise ValueError(f"Ungültiger Eintrag in {path}: {entry['url']}")
        published = datetime.fromisoformat(str(entry["date"])).replace(tzinfo=UTC)
        items.append(
            Item(
                url=entry["url"],
                title=entry["title"],
                source=entry.get("source", "Empfehlung"),
                actor=entry.get("actor", ""),
                kind=entry.get("kind", "short"),
                published=published.isoformat(),
                summary=entry.get("note", ""),
            )
        )
    return items
