"""Einmaliger Umzug von sources.toml, community.toml und calendars.toml nach data/akteure/.

  python scripts/umzug_akteure.py ALTER_DATA_ORDNER NEUER_DATA_ORDNER

Liest auch items.json und events.json des alten Ordners und schreibt sie mit Verweis auf Akteur und Kürzel in den neuen.
Nach dem Merge löschen.
"""

import json
import sys
import tomllib
from dataclasses import replace
from pathlib import Path

from wcsnews.actors import Actors, Address, address_for, slug_for

RENAMED = {
    "D-Town Swing (Düsseldorf)": "D-Town Swing", "WCS Festival (Düsseldorf)": "WCS Festival",
    "Spring Time Swing (Freiburg)": "Spring Time Swing", "Swingtzerland (Zürich)": "Swingtzerland",
    "Hep Cat Club (Augsburg Westie Station)": "Hep Cat Club", "West Coast Swing Dresden 🏳️‍🌈 🇪🇺": "West Coast Swing Dresden",
    "Mejrem Halidovic (Instagram)": "Mejrem Halidovic", "Ekaterina Wolff (Instagram)": "Ekaterina Wolff",
    "Philipp & Ekaterina Wolff (Instagram)": "Philipp & Ekaterina Wolff",
}
REGIONS = {"D-Town Swing": "Düsseldorf", "WCS Festival": "Düsseldorf", "Spring Time Swing": "Freiburg", "Swingtzerland": "Zürich",
           "Hep Cat Club": "Augsburg", "West Coast Swing Dresden": "Dresden", "West Coast Swing Regensburg": "Regensburg",
           "West Coast Swing Ruhrgebiet": "Ruhrgebiet", "WestySession Hamburg": "Hamburg"}
IDS = {"broam-der-podcast-der-wcs-community": "broam"}
NOTES = {  # aus den Kommentaren der alten Dateien
    "Hep Cat Club": "Tanzstudio, zeigt auch andere Swing-Tänze, darum keywords.",
    "Joshua & Maïna": "Joshua Schubert steht für Deutschland in der WSDC-Rangliste (Annie Hirsch Award).",
    "Dimitri Hector": "Steht mit deutscher Flagge in der WSDC-Rangliste, tanzt aber viel im Ausland.",
}


def main(old: Path, new: Path) -> None:
    def load(name: str, table: str) -> list[dict]:
        return tomllib.loads((old / name).read_text(encoding="utf-8"))[table]

    found: dict[str, tuple[dict, list[Address]]] = {}
    origin: dict[tuple[str, str], str] = {}  # (Art, alter Name) -> Identität der Adresse

    def entry(name: str) -> tuple[dict, list[Address]]:
        name = RENAMED.get(name, name)
        fields = {"name": name} | ({"region": REGIONS[name]} if name in REGIONS else {}) | ({"note": NOTES[name]} if name in NOTES else {})
        return found.setdefault(name, (fields, []))

    for s in load("community.toml", "site"):
        fields, addresses = entry(s["name"])
        fields |= {"listed": True, **{k: s[k] for k in ("region", "kind", "description")}}
        addresses.append(address_for(s["url"]))
        if not s.get("check", True) and address_for(s["url"]).type != "profile":
            raise SystemExit(f"check = false ohne Profil: {s['name']}")
        if s.get("feed"):
            addresses.append(Address("blog", "feed", {"url": s["feed"], "kind": "news", "lang": "de"}))
            origin["item", s["name"]] = addresses[-1].identity
    for s in load("sources.toml", "source"):
        _, addresses = entry(s["name"])
        rest = {k: v for k, v in s.items() if k != "name"}
        if "youtube" in s:
            del rest["kind"]
            address = Address("youtube", "youtube", rest)
        else:
            address = Address("podcast" if s["kind"] == "podcast" else "blog", "feed", rest)
        origin["item", s["name"]] = address.identity
        if address.identity not in {a.identity for a in addresses}:
            addresses.append(address)
    for role in ("local", "fallback"):
        for rank, c in enumerate([c for c in load("calendars.toml", "calendar") if c["role"] == role], 1):
            fields, addresses = entry(c["name"])
            region = c.pop("region", "")
            if role == "local" and fields.setdefault("region", region) != region:
                raise SystemExit(f"Kalender und Seite nennen verschiedene Orte: {c['name']}")
            address = Address("kalender", "calendar", {k: v for k, v in c.items() if k != "name"} | {"rank": rank})
            origin["event", c["name"]] = address.identity
            addresses.append(address)

    for path in (new / "akteure").glob("*.toml"):
        path.unlink()
    (new / "items.json").unlink(missing_ok=True)  # sonst gälten die Kürzel als vergeben
    actors = Actors(new)
    for fields, addresses in found.values():
        actor = actors.extended("", addresses, **fields)
        if actor.id != slug_for(fields["name"]):
            raise SystemExit(f"Kennung doppelt: {actor.id}")
        actor = replace(actor, id=IDS.get(actor.id, actor.id))
        actors.save(actor)
    where = {a.identity: {"actor": actor.id, "address": a.key} for actor in Actors(new) for a in actor.addresses}

    def moved(kind: str, row: dict) -> dict:
        target = where[origin[kind, row["source"]]] if (kind, row["source"]) in origin else None
        out = {}
        for k, v in row.items():
            out |= {k: v} if k != "source" or target is None else target
        if target is None:
            print(f"ohne Akteur: {kind} {row['source']}")
        return out

    for name, table, kind in (("items.json", "items", "item"), ("events.json", "events", "event")):
        data = json.loads((old / name).read_text(encoding="utf-8"))
        data[table] = [moved(kind, row) for row in data[table]]
        (new / name).write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(found)} Akteure, {sum(len(a) for _, a in found.values())} Adressen")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
