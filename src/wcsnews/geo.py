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
    "Wien", "Zürich",
}  # fmt: skip
NOMINATIM = "https://nominatim.openstreetmap.org/search"


COUNTRIES = {
    "germany", "deutschland", "de", "deu", "austria", "österreich", "at", "aut",
    "switzerland", "schweiz", "suisse", "ch", "che",
}  # fmt: skip
STATES = {
    "baden-württemberg", "bw", "bayern", "bavaria", "berlin", "brandenburg", "bremen",
    "hamburg", "hessen", "mecklenburg-vorpommern", "niedersachsen", "nordrhein-westfalen",
    "nrw", "rheinland-pfalz", "saarland", "sachsen", "sachsen-anhalt", "schleswig-holstein",
    "thüringen", "burgenland", "kärnten", "niederösterreich", "oberösterreich", "steiermark",
    "tirol", "vorarlberg",
}  # fmt: skip
ALIASES = {
    "Cologne": "Köln", "Munich": "München", "Nuremberg": "Nürnberg",
    "Frankfurt am Main": "Frankfurt", "Freiburg im Breisgau": "Freiburg",
    "Vienna": "Wien", "Zurich": "Zürich", "Lucerne": "Luzern", "Berne": "Bern",
}  # fmt: skip


def normalize_city(city: str) -> str:
    """Einheitlicher Stadtname: deutsche Form, ohne Zusatz und ohne Stadtteil."""
    city = ALIASES.get(city.strip(), city.strip())
    head = city.split("-", 1)[0].strip()
    return head if head in BIG_CITIES else city


def city_of(location: str) -> str:
    """Stadt aus einer Ortsangabe wie "Saal, Straße 1, 38100 Braunschweig" oder
    "Studio, Straße 9, Aachen, NRW, 52070, Germany". Von hinten gelesen: Land,
    Bundesland und nackte Postleitzahl überspringen, Klammer und Stadtteil abschneiden."""
    parts = [p.strip() for p in location.split(",")]
    if len(parts) < 2:
        return ""
    for part in reversed(parts):
        part = re.sub(r"\(.*?\)|\(.*$", "", part).strip()
        if part.lower() in COUNTRIES or re.fullmatch(r"(D-)?\d{4,5}", part):
            continue
        city = re.sub(r"^(D-)?\d{4,5}\s+", "", part).strip()
        if city.lower() in STATES and city not in BIG_CITIES:
            continue
        city = normalize_city(city)
        return city if re.fullmatch(r"[^\d]{2,40}", city) else ""
    return ""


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
                params={
                    "q": city,
                    "featureType": "settlement",
                    "countrycodes": "de,at,ch",  # sonst landet "Kirchheim" in Frankreich
                    "format": "json",
                    "limit": 1,
                },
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
