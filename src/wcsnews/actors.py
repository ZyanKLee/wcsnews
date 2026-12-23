"""Das Verzeichnis der Akteure: data/akteure/, eine Datei je Akteur. Der Dateiname ist die Kennung.

Nur dieses Modul kennt das Format. Es liest und prüft die Dateien, erkennt bekannte Adressen und Namen wieder,
ergänzt und entfernt Adressen. Alle anderen fragen nach dem Ausschnitt, den sie brauchen: collection, pages, feeds,
calendars. Die Felder erklärt die README unter „Akteure“.
"""

import json
import re
import tomllib
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

KIND_LABELS = {"community": "Gruppen & Stammtische", "club": "Vereine", "dancer": "Tanzende", "event": "Festivals",
               "info": "Kalender & Verzeichnisse"}  # Reihenfolge der Überschriften
YOUTUBE_ID = re.compile(r"UC[\w-]{22}")
SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
FEED_KINDS = {"news", "video", "reel", "podcast"}
ROLES, FORMATS = ("local", "fallback"), {"ical", "fomo", "weekenders"}
DEFAULT_RANK = 100  # Kalender ohne rank kommen nach denen mit
# Felder je Art der Adresse, in der Reihenfolge, in der sie in der Datei stehen: (Pflicht, freiwillig)
FILTERS = ("keywords", "skip_categories", "skip_urls")
FIELDS = {
    "page": (("url",), ("kept", "note")),
    "profile": (("url",), ("kept", "note")),
    "feed": (("url", "kind"), ("lang", "scrape", "episode_page", "episode_url", *FILTERS, "kept", "note")),
    "youtube": (("youtube",), ("lang", *FILTERS, "kept", "note")),
    "calendar": (("url", "role", "format"), ("rank", "event_url", "covers_km", "countries", "exclude_cities", "kept", "note")),
}
LISTS, NUMBERS = {*FILTERS, "countries", "exclude_cities"}, {"rank", "covers_km"}
KEYS = {"page": "seite", "feed": "blog", "youtube": "youtube", "calendar": "kalender"}  # Kürzel neuer Adressen
PLATFORMS = {"instagram.com": "Instagram", "facebook.com": "Facebook", "tiktok.com": "TikTok", "youtube.com": "YouTube"}
SOCIAL = set(PLATFORMS)  # Adressen dort sind Profile, keine Seiten
LOGIN_WALL = SOCIAL - {"youtube.com"}  # leiten Programme auf die Anmeldeseite um, die Prüfung sagt dort nichts


# --- Wiedererkennung --------------------------------------------------------------------------


def fold(text: str) -> str:
    """Kleinschreibung ohne Akzente und Umlautpunkte, zum Vergleichen von Namen."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(ch))


def person_ids(name: str) -> set[str]:
    """Kennungen der Personen in einem Namen. „Philipp & Ekaterina Wolff (Instagram)“ sind zwei."""
    name = re.sub(r"\(.*?\)", " ", fold(name))
    parts = [re.findall(r"[a-z0-9]+", part) for part in re.split(r"\s(?:&|\+|und|and)\s", name)]
    parts = [words for words in parts if words]
    return {"person:" + "-".join(words if len(words) > 1 else words + parts[-1][-1:]) for words in parts}


def host_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    try:
        return host.encode("idna").decode()  # tanzschule-münchen.de und die xn--Form sind dieselbe Adresse
    except UnicodeError:
        return host


def normalize_url(url: str) -> str:
    parts = urlsplit(url.strip())
    text = host_of(url.strip()) + parts.path.rstrip("/").lower()
    return f"{text}?{parts.query}" if parts.query else text


def url_identity(url: str) -> str:
    channel = re.search(r"channel_id=(UC[\w-]{22})", url)
    return f"youtube:{channel.group(1)}" if channel else normalize_url(url)


def slug_for(name: str) -> str:
    """Kennung aus einem Namen: „West Coast Swing Karlsruhe e.V.“ -> „wcs-karlsruhe“."""
    text = re.sub(r"\(.*?\)|\be\. ?v\.", " ", name.lower().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})))
    text = re.sub(r"[^a-z0-9]+", "-", fold(text)).strip("-")
    return re.sub(r"(?<![a-z0-9])west-?coast-?swing(?![a-z0-9])", "wcs", text)[:50].strip("-")


# Diese Wörter unterscheiden niemanden: „WCS Festival“ und „Westcoast Swing Festival“ sind zwei Veranstalter.
COMMON_WORDS = set("""wcs swing dance dancing tanz tanzen festival festivals event events party partys parties community club verein
    connection social socials workshop workshops weekend championship championships open international net com de the und and""".split())


def is_common(name: str) -> bool:
    """Besteht der Name nur aus Allerweltswörtern, nennt also weder Ort noch Eigennamen?"""
    return set(slug_for(name).split("-")) <= COMMON_WORDS


# --- Ein Akteur -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Address:
    key: str  # Kürzel, ändert sich nie: Beiträge und Termine verweisen darauf
    type: str  # Schlüssel aus FIELDS
    fields: dict = field(default_factory=dict)

    @property
    def url(self) -> str:
        return self.fields.get("url") or f"https://www.youtube.com/channel/{self.fields['youtube']}"

    @property
    def identity(self) -> str:
        return f"youtube:{self.fields['youtube']}" if self.type == "youtube" else url_identity(self.fields["url"])


@dataclass(frozen=True)
class Actor:
    id: str
    name: str
    listed: bool = False  # erscheint in der Sammlung
    region: str = ""
    kind: str = ""  # Schlüssel aus KIND_LABELS
    description: str = ""
    note: str = ""
    addresses: tuple[Address, ...] = ()

    @property
    def link(self) -> str:
        """Wohin die Sammlung verlinkt: die eigene Seite, sonst ein Profil."""
        return next((a.url for kind in ("page", "profile") for a in self.addresses if a.type == kind), "")

    @property
    def more_links(self) -> list[tuple[str, str]]:
        """Die übrigen Adressen für Besucher, als (Beschriftung, Adresse). Schnittstellen, die nur Programme lesen, fehlen."""
        found = [(link_label(a), a.url) for a in self.addresses if a.url != self.link]
        return [(label, url) for label, url in found if label]

    def render(self) -> str:
        """Der Inhalt der Datei."""
        rows = [("name", self.name), ("listed", self.listed), ("region", self.region), ("kind", self.kind),
                ("description", self.description), ("note", self.note)]
        blocks = ["\n".join(f"{k} = {_toml(v)}" for k, v in rows if v)]
        return "\n\n".join([*blocks, *map(render_address, self.addresses)]) + "\n"


def _toml(value) -> str:
    return json.dumps(value, ensure_ascii=False)  # für Text, Zahl, Wahrheitswert und Liste ist JSON auch TOML


def render_address(address: Address) -> str:
    order = [name for group in FIELDS[address.type] for name in group]
    rows = [("key", address.key), ("type", address.type), *((n, address.fields[n]) for n in order if n in address.fields)]
    return "[[address]]\n" + "\n".join(f"{k} = {_toml(v)}" for k, v in rows)


def link_label(address: Address) -> str:
    """Wie die Sammlung eine Adresse nennt, leer, wenn sie Besuchern nichts nützt."""
    if address.type == "calendar":
        return "Kalender (iCal)" if address.fields["format"] == "ical" else ""
    if address.type == "feed":
        if address.fields["kind"] == "podcast":
            return "Podcast (RSS)"
        return "Blog" if address.fields.get("scrape") else "Feed (RSS)"  # scrape: url ist eine lesbare Seite
    if address.type == "profile":
        return PLATFORMS.get(host_of(address.url), host_of(address.url))
    return "YouTube" if address.type == "youtube" else host_of(address.url)


def address_for(url: str) -> Address:
    """Seite oder Profil, je nach Host. Das Kürzel eines Profils nennt die Plattform, bei YouTube
    „profil“, denn „youtube“ heißt der Kanal, dessen Videos der Feed liest."""
    host = host_of(url)
    if host in SOCIAL:
        return Address("profil" if host == "youtube.com" else host.split(".")[0], "profile", {"url": url})
    return Address(KEYS["page"], "page", {"url": url})


def _is_day(text: str) -> bool:
    try:
        return bool(date.fromisoformat(text))
    except ValueError:
        return False


def _check_address(address: Address) -> None:
    if address.type not in FIELDS:
        raise ValueError(f"unbekannte Art der Adresse „{address.type}“")
    if not SLUG.fullmatch(address.key):
        raise ValueError(f"das Kürzel „{address.key}“ darf nur aus Kleinbuchstaben, Ziffern und Bindestrichen bestehen")
    required, optional = FIELDS[address.type]
    if unknown := address.fields.keys() - {*required, *optional}:
        raise ValueError(f"Adresse {address.key}: unbekannte Felder {', '.join(sorted(unknown))}")
    if missing := [n for n in required if not address.fields.get(n)]:
        raise ValueError(f"Adresse {address.key}: es fehlt {', '.join(missing)}")
    for name, value in address.fields.items():
        if name in LISTS:
            ok = isinstance(value, list) and all(isinstance(v, str) for v in value)
        else:
            ok = type(value) in ((int, float) if name in NUMBERS else (str,))
        if not ok:
            raise ValueError(f"Adresse {address.key}: {name} hat den falschen Typ")
        if name in {"url", "event_url", "episode_url", "episode_page"} and not value.startswith("https://"):
            raise ValueError(f"Nur https-Adressen sind erlaubt: {value}")
    allowed = {"youtube": YOUTUBE_ID.fullmatch, "kind": FEED_KINDS.__contains__, "role": ROLES.__contains__,
               "format": FORMATS.__contains__, "scrape": {"articles"}.__contains__, "kept": _is_day}
    for name, valid in allowed.items():
        if name in address.fields and not valid(address.fields[name]):
            raise ValueError(f"Adresse {address.key}: {name} „{address.fields[name]}“ ist ungültig")


def check_actor(actor: Actor) -> Actor:
    """Prüft einen Akteur für sich. Wirft ValueError mit einem Satz, der auch in einem Kommentar stehen kann."""
    if not SLUG.fullmatch(actor.id):
        raise ValueError(f"Die Kennung „{actor.id}“ darf nur aus Kleinbuchstaben, Ziffern und Bindestrichen bestehen")
    texts = (actor.name, actor.region, actor.kind, actor.description, actor.note)
    if not all(isinstance(t, str) for t in texts) or not isinstance(actor.listed, bool):
        raise ValueError(f"{actor.id}: ein Feld hat den falschen Typ")
    if not actor.name:
        raise ValueError(f"{actor.id}: Der Name fehlt")
    if not actor.addresses:
        raise ValueError(f"{actor.name}: Es fehlt eine Adresse")
    if actor.kind and actor.kind not in KIND_LABELS:
        raise ValueError(f"{actor.name}: Unbekannte Art „{actor.kind}“")
    keys = [a.key for a in actor.addresses]
    if len(keys) != len(set(keys)):
        raise ValueError(f"{actor.name}: Ein Kürzel kommt doppelt vor")
    for address in actor.addresses:
        try:
            _check_address(address)
        except ValueError as error:
            raise ValueError(f"{actor.name}: {error}") from error
    if any(a.fields.get("role") == "local" for a in actor.addresses) and not actor.region:
        raise ValueError(f"{actor.name}: Ein lokaler Kalender braucht einen Ort")
    if actor.listed:
        needed = {"Ort": actor.region, "Art": actor.kind, "Beschreibung": actor.description, "Seite oder Profil": actor.link}
        if missing := [name for name, value in needed.items() if not value]:
            raise ValueError(f"{actor.name}: Für die Sammlung fehlt noch: {', '.join(missing)}")
    return actor


def _parse(path: Path) -> Actor:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    raw = data.pop("address", [])
    if unknown := data.keys() - {"name", "listed", "region", "kind", "description", "note"}:
        raise ValueError(f"unbekannte Felder {', '.join(sorted(unknown))}")
    addresses = tuple(Address(a.pop("key", ""), a.pop("type", ""), a) for a in raw)
    return check_actor(Actor(path.stem, data.pop("name", ""), addresses=addresses, **data))


# --- Das Verzeichnis --------------------------------------------------------------------------


class Actors:
    def __init__(self, data: Path):
        """data: der Ordner data/. Wirft ValueError, wenn eine Datei nicht stimmt."""
        self.data = Path(data)
        self.folder = self.data / "akteure"
        self._actors: dict[str, Actor] = {}
        for path in sorted(self.folder.glob("*.toml")):
            try:
                self._actors[path.stem] = _parse(path)
            except ValueError as error:  # auch kaputtes TOML
                raise ValueError(f"{path}: {error}") from error
        self._check_unique(self._actors.values())

    @staticmethod
    def _check_unique(actors) -> None:
        names, addresses = {}, {}
        for actor in actors:
            if (other := names.setdefault(fold(actor.name), actor)) is not actor:
                raise ValueError(f"{actor.id} und {other.id} heißen beide „{actor.name}“")
            for address in actor.addresses:
                if address.identity in addresses:
                    raise ValueError(f"{address.url} steht doppelt: bei {addresses[address.identity]} und {actor.id}")
                addresses[address.identity] = actor.id

    def __iter__(self) -> Iterator[Actor]:
        return iter(self._actors.values())

    def get(self, id: str) -> Actor | None:
        return self._actors.get(id)

    def name(self, id: str, fallback: str = "") -> str:
        return self._actors[id].name if id in self._actors else fallback

    # Ausschnitte

    def collection(self) -> list[dict]:
        """Die Sammlung, nach Ort und Name."""
        found = [{"id": a.id, "name": a.name, "url": a.link, "region": a.region, "kind": a.kind, "description": a.description,
                  "links": a.more_links}
                 for a in self if a.listed]
        return sorted(found, key=lambda s: (s["region"], s["name"]))

    def _addresses(self, *types: str) -> list[dict]:
        return [{**address.fields, "name": actor.name, "actor": actor.id, "address": address.key, "type": address.type}
                for actor in self for address in actor.addresses if address.type in types]

    def pages(self) -> list[dict]:
        """Seiten und Profile, deren Erreichbarkeit sich prüfen lässt."""
        return [a for a in self._addresses("page", "profile") if host_of(a["url"]) not in LOGIN_WALL]

    def feeds(self) -> list[dict]:
        """Was der Feed liest, in der Form, die feeds.fetch_source erwartet."""
        return [{**a, "kind": "video"} if a["type"] == "youtube" else a for a in self._addresses("feed", "youtube")]

    def calendars(self) -> list[dict]:
        """Lokale vor Sammelquellen, darin nach rank. Bei doppelten Terminen gewinnt der frühere."""
        found = [{**a, "region": self._actors[a["actor"]].region if a["role"] == "local" else ""} for a in self._addresses("calendar")]
        return sorted(found, key=lambda c: (ROLES.index(c["role"]), c.get("rank", DEFAULT_RANK), c["actor"], c["address"]))

    # Wiedererkennen

    def identities(self) -> set[str]:
        """Alle bekannten Adressen, dazu die Personen, die als Tanzende in der Sammlung stehen."""
        found = {address.identity for actor in self for address in actor.addresses}
        for actor in self:
            if actor.listed and actor.kind == "dancer":
                found |= person_ids(actor.name)
        return found

    def owner(self, name: str, *urls: str, region: str = "") -> str:
        """Kennung des Akteurs, zu dem ein Fund vermutlich gehört, sonst leer: gleicher Name oder Domain seiner Seite.
        Ein Name aus Allerweltswörtern zählt nur, wenn er gleich geschrieben ist oder der Ort stimmt."""
        if (found := self.find(name)) and self._same_name(self._actors[found], name, region):
            return found
        hosts = {host_of(u) for u in urls if u}
        owners = {actor.id for actor in self for a in actor.addresses if a.type == "page" and host_of(a.url) in hosts}
        return owners.pop() if len(owners) == 1 else ""

    @staticmethod
    def _same_name(actor: Actor, name: str, region: str) -> bool:
        spelled = [re.sub(r"[^a-z0-9]", "", fold(n)) for n in (actor.name, name)]
        return not is_common(name) or spelled[0] == spelled[1] or bool(region) and fold(region) == fold(actor.region)

    def find(self, text: str) -> str:
        """Kennung zu einer Kennung oder einem Namen, sonst leer."""
        slug = slug_for(text)
        return next((a.id for a in self if slug and slug in {a.id, slug_for(a.name)}), "")

    # Ändern

    def _used_keys(self, id: str) -> set[str]:
        """Auch Kürzel entfernter Adressen: Sonst kämen mit einer neuen Adresse deren alte Beiträge zurück."""
        path = self.data / "items.json"
        items = json.loads(path.read_text(encoding="utf-8"))["items"] if path.exists() else []
        return {i.get("address", "") for i in items if i.get("actor") == id}

    def extended(self, id: str, addresses: list[Address], **fields) -> Actor:
        """Der Akteur mit weiteren Adressen und geänderten Feldern, geprüft, aber noch nicht gespeichert.
        Leere id: ein neuer Akteur, die Kennung entsteht aus dem Namen. Bekannte Adressen von ihm selbst zählen nicht."""
        if id:
            actor = self._actors.get(id)
            if actor is None:
                raise ValueError(f"Den Akteur „{id}“ gibt es nicht")
        else:
            base = slug_for(fields["name"]) or "akteur"
            place = slug_for(f"{fields['name']} {fields.get('region', '')}")  # lieber wcs-festival-muenchen als wcs-festival-2
            id = next(i for i in (base, place, *(f"{base}-{n}" for n in range(2, 99))) if i not in self._actors)
            actor = Actor(id, fields["name"])
        mine = {a.identity for a in actor.addresses}
        new = [a for a in addresses if a.identity not in mine]
        if not new and not fields:
            raise ValueError(f"{actor.name}: Alle Adressen sind schon bekannt")
        taken = {a.key for a in actor.addresses} | self._used_keys(id)
        for n, address in enumerate(new):
            key = next(k for k in (address.key, *(f"{address.key}-{i}" for i in range(2, 99))) if k not in taken)
            taken.add(key)
            new[n] = replace(address, key=key)
        actor = check_actor(replace(actor, **fields, addresses=(*actor.addresses, *new)))
        self._check_unique([*(a for a in self if a.id != id), actor])
        return actor

    def save(self, actor: Actor) -> None:
        check_actor(actor)
        self._check_unique([*(a for a in self if a.id != actor.id), actor])
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / f"{actor.id}.toml").write_text(actor.render(), encoding="utf-8")
        self._actors[actor.id] = actor

    def keep(self, id: str, key: str, day: date) -> None:
        """Vermerkt, dass der Inhaber die Adresse an diesem Tag behalten wollte, als der Aufräumer sie vorschlug."""
        actor = self._actors[id]
        self.save(replace(actor, addresses=tuple(
            replace(a, fields={**a.fields, "kept": day.isoformat()}) if a.key == key else a for a in actor.addresses)))

    def without(self, id: str, key: str) -> Actor | None:
        """Der Akteur ohne diese Adresse. Fällt die letzte Seite oder das letzte Profil weg, verlässt er die Sammlung,
        fällt die letzte Adresse weg, bleibt nichts (None)."""
        actor = self._actors[id]
        left = replace(actor, addresses=tuple(a for a in actor.addresses if a.key != key))
        if len(left.addresses) == len(actor.addresses):
            raise ValueError(f"{actor.name} hat keine Adresse „{key}“")
        if not left.addresses:
            return None
        return replace(left, listed=left.listed and bool(left.link))

    def remove_address(self, id: str, key: str) -> None:
        left = self.without(id, key)
        if left is None:
            (self.folder / f"{id}.toml").unlink()
            del self._actors[id]
        else:
            self.save(left)
