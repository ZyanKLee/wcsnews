"""Orte von Terminen bestimmen: Stadtname aus der Ortsangabe und Koordinaten der Stadt.

Die Koordinaten kommen von Nominatim (OpenStreetMap) und liegen danach in
data/geocache.json. Jede Stadt wird so nur einmal abgefragt. Unbekannte Städte merkt sich
der Cache als null und fragt sie nicht erneut ab.
"""

import json
import re
import time
from pathlib import Path

import httpx

# Bei diesen Städten zählt ein Stadtteil hinter dem Bindestrich zur Stadt selbst
BIG_CITIES = {
    "Berlin", "Bremen", "Dortmund", "Dresden", "Düsseldorf", "Essen", "Frankfurt",
    "Hamburg", "Hannover", "Köln", "Leipzig", "München", "Nürnberg", "Stuttgart",
}  # fmt: skip
NOMINATIM = "https://nominatim.openstreetmap.org/search"


def city_of(location: str) -> str:
    """Letzter Teil der Ortsangabe ohne Postleitzahl, Klammer und Stadtteil."""
    if "," not in location:
        return ""
    city = location.rsplit(",", 1)[1]
    city = re.sub(r"\(.*?\)|\(.*$", "", city)
    city = re.sub(r"^\s*(D-)?\d{4,5}\s+", "", city).strip()
    head = city.split("-", 1)[0].strip()
    if head in BIG_CITIES:
        city = head
    return city if re.fullmatch(r"[^\d]{2,40}", city) else ""


class Geocoder:
    def __init__(self, cache_path: Path, client: httpx.Client | None):
        self.path = Path(cache_path)
        self.client = client
        self.cache = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.asked = False

    def locate(self, city: str) -> tuple[float, float] | None:
        if city not in self.cache and self.client is not None:
            if self.asked:
                time.sleep(1.1)  # Nominatim erlaubt eine Anfrage pro Sekunde
            self.asked = True
            self.cache[city] = self._ask(city)
        found = self.cache.get(city)
        return (found[0], found[1]) if found else None

    def _ask(self, city: str) -> list[float] | None:
        try:
            response = self.client.get(
                NOMINATIM,
                params={"q": city, "featureType": "settlement", "format": "json", "limit": 1},
            )
            response.raise_for_status()
            hits = response.json()
        except (httpx.HTTPError, ValueError):
            return None
        if not hits:
            return None
        return [round(float(hits[0]["lat"]), 4), round(float(hits[0]["lon"]), 4)]

    def save(self) -> None:
        self.path.write_text(
            json.dumps(self.cache, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
            encoding="utf-8",
        )
