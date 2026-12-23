"""Das Gedächtnis: was wir über Adressen entschieden und gemessen haben.

  Ablehnungen  data/rejected.toml, geschrieben, wenn der Inhaber oder der Prüfer nein sagt
  Zustand      data/status.json, geschrieben vom täglichen Lauf: welche Adressen seit wann nicht antworten
Beide nennen den Akteur, soweit es ihn gibt. „Behalten“ steht als kept an der Adresse selbst, siehe Actors.keep.
"""

import json
import tomllib
from collections.abc import Iterable
from datetime import date
from pathlib import Path

from .actors import Actors


class Memory:
    def __init__(self, data: Path):
        self.data = Path(data)
        self._rejected, self._status = self.data / "rejected.toml", self.data / "status.json"

    # Ablehnungen

    def rejections(self, actor: str = "") -> list[dict]:
        """Alle Ablehnungen, oder nur die Adressen, die wir bei diesem Akteur abgelehnt haben."""
        if not self._rejected.exists():
            return []
        found = tomllib.loads(self._rejected.read_text(encoding="utf-8")).get("rejected", [])
        return [r for r in found if r.get("actor") == actor] if actor else found

    def reject(self, id: str, name: str, url: str, reason: str, actor: str, today: date) -> None:
        rows = [("id", id), ("actor", actor), ("name", name), ("url", url), ("reason", reason), ("date", today.isoformat())]
        block = "[[rejected]]\n" + "\n".join(f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in rows if v) + "\n"
        old = self._rejected.read_text(encoding="utf-8") if self._rejected.exists() else "# Abgelehnte Funde. Der Lauf schlägt sie nie wieder vor.\n"
        new = old.rstrip("\n") + "\n\n" + block
        tomllib.loads(new)  # wirft, wenn der Block die Datei zerstört
        self._rejected.write_text(new, encoding="utf-8")

    # Zustand

    def _silent(self) -> dict[str, dict[str, dict]]:
        """Kennung -> Kürzel -> {url, since}. Nur Adressen, die nicht antworten."""
        return json.loads(self._status.read_text(encoding="utf-8")) if self._status.exists() else {}

    def record(self, outcomes: Iterable[tuple[dict, bool]], today: date) -> None:
        """Merkt sich, welche dieser Adressen (aus Actors.feeds, pages, calendars) antworten. Andere bleiben, wie sie waren.
        Was kein Akteur mehr hat, vergisst es."""
        silent = self._silent()
        for address, ok in outcomes:
            mine = silent.setdefault(address["actor"], {})
            if ok:
                mine.pop(address["address"], None)
            else:
                mine[address["address"]] = {"url": _url(address), "since": self.silent_since(address) or today.isoformat()}
        known = {(actor.id, a.key) for actor in Actors(self.data) for a in actor.addresses}
        silent = {id: {k: v for k, v in mine.items() if (id, k) in known} for id, mine in silent.items()}
        self._status.write_text(json.dumps({id: mine for id, mine in silent.items() if mine}, ensure_ascii=False, indent=1,
                                           sort_keys=True) + "\n", encoding="utf-8")

    def silent_since(self, address: dict) -> str:
        """Seit wann die Adresse nicht antwortet, sonst leer. Nach einem Umzug auf eine neue url zählt es von vorn."""
        entry = self._silent().get(address["actor"], {}).get(address["address"], {})
        return entry["since"] if entry and entry["url"] == _url(address) else ""


def _url(address: dict) -> str:
    return address.get("url") or address["youtube"]
