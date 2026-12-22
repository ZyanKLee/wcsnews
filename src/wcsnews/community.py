"""Die Sammlung der Community-Seiten samt täglicher Erreichbarkeitsprüfung."""

import json
import tomllib
from datetime import date
from pathlib import Path

KIND_LABELS = {"community": "Gruppen & Stammtische", "club": "Vereine", "dancer": "Tanzende", "event": "Festivals",
               "info": "Kalender & Verzeichnisse"}  # Reihenfolge der Überschriften


def load_sites(path: Path) -> list[dict]:
    sites = tomllib.loads(Path(path).read_text(encoding="utf-8")).get("site", [])
    for site in sites:
        if not site["url"].startswith("https://"):
            raise ValueError(f"Nur https-Adressen sind erlaubt: {site['url']}")
        if site["kind"] not in KIND_LABELS:
            raise ValueError(f"Unbekannte Art '{site['kind']}' bei {site['name']}")
    return sorted(sites, key=lambda s: (s["region"], s["name"]))


def update_status(previous: dict, reachable: dict[str, bool], today: date) -> dict:
    """Merkt sich je Seite, seit wann sie nicht antwortet (null = antwortet)."""
    status = {}
    for url, ok in reachable.items():
        was_down_since = previous.get(url, {}).get("down_since")
        status[url] = {
            "checked": today.isoformat(),
            "down_since": None if ok else (was_down_since or today.isoformat()),
        }
    return status


def record_status(path: Path, reachable: dict[str, bool], today: date) -> None:
    """Ergänzt die Datei um diese Adressen. Andere Adressen darin bleiben unverändert."""
    previous = load_status(path)
    save_status(path, {**previous, **update_status(previous, reachable, today)})


def load_status(path: Path) -> dict:
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_status(path: Path, status: dict) -> None:
    Path(path).write_text(json.dumps(status, indent=1, sort_keys=True) + "\n", encoding="utf-8")
