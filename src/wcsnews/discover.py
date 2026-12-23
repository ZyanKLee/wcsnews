"""Der Entdecker: findet neue Quellen und schlägt sie als Issue vor.

Die Wege, alle ohne Zugangsschlüssel:
  Lücke      Städte mit Terminen, aber ohne Community-Eintrag: die Seite des Veranstalters aus den Terminen
  Graph      Links auf den Seiten der bekannten Quellen (Partner, Empfehlungen, Kanäle auf YouTube)
  Verzeichnis die übrigen Veranstalter aus den Terminen (FOMO.dance, Weekenders, lokale Kalender)
  Suche      YouTube-Kanäle und Websuche
  Tanzende   Namen aus Termintiteln und von Team-Seiten der Sammlung (liest das Sprachmodell), dazu die Steckbriefe
             von sugarpush.dance und das Profil
  Medien     Podcasts (Apple-Verzeichnis), Blogs (WordPress.com, Websuche), Microblogs (Mastodon, Bluesky)
Für Tanzende, Kanäle und Medien hält der Lauf Plätze frei, damit Veranstalter sie nicht verdrängen.
Jeder Weg liefert Kandidaten einzeln und erst, wenn der Lauf nach dem nächsten verlangt. Ein Lauf sucht nur,
wenn Platz für ein neues Issue ist, und gibt auf, wenn das Prüfbudget aufgebraucht ist (siehe candidates.py).
"""

import base64
import html
import json
import re
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import parse_qs, quote, urljoin, urlsplit

import httpx

from . import candidates as cands
from .actors import COMMON_WORDS, LOGIN_WALL, Actors, host_of, slug_for
from .candidates import Candidate, Outcome, ReviewerUnavailable, fold, is_person, mentions, one_line, person_ids
from .feeds import SourceUnavailable, TemporaryFailure, fetch_source
from .geo import COUNTRIES, STATES, normalize_city
from .review import (
    ACTIVE_DAYS, CHALLENGE, COUNTRY_WORDS, EVENTS_FACT, GERMAN_SHARE, WCS, _strip, check, find_place, german_share, load_blocklist,
    load_places,
)

ICAL_LINK = re.compile(r"^webcals?://|^https://[^#]*(\.ics\b|[?&/]ical\b)", re.IGNORECASE)
PAGE_LIMIT = 400_000  # Zeichen einer Seite, mehr liest der Entdecker nicht
GENERIC_TITLES = {"home", "startseite", "willkommen", "welcome", "start", "index", "herzlich willkommen"}
YOUTUBE_CHANNEL = re.compile(r"https?://(?:www\.|m\.)?youtube\.com/(?:@[\w.-]+|channel/UC[\w-]{22})", re.IGNORECASE)
LINK = re.compile(r"<a\s[^>]*?href=[\"']([^\"'#][^\"']*)[\"'][^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL)
META = r"<meta[^>]+(?:property|name)=[\"']{key}[\"'][^>]+content=[\"']([^\"']*)[\"']"


@dataclass
class Page:
    url: str
    title: str = ""
    site_name: str = ""
    description: str = ""
    feed: str = ""
    lang: str = ""
    text: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)  # (Adresse, Linktext)
    calendars: list[str] = field(default_factory=list)  # verlinkte iCal-Adressen


def site_root(url: str) -> str:
    return f"https://{host_of(url)}/"


def is_skipped(url: str, skip_hosts: list[str]) -> bool:
    host = host_of(url)
    return any(host == h or host.endswith("." + h) for h in skip_hosts)


def _meta(markup: str, key: str) -> str:
    found = re.search(META.format(key=key), markup, re.IGNORECASE)
    return html.unescape(found.group(1)).strip() if found else ""


def _plain(markup: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", markup))).strip()


def read_page(client: httpx.Client, url: str) -> Page | None:
    """Liest eine Seite. Antwortet sie nicht oder ist sie kein HTML, gibt es None."""
    try:
        response = client.get(url)
        response.raise_for_status()
    except (httpx.HTTPError, TemporaryFailure):
        return None
    if "html" not in response.headers.get("content-type", "html").lower():
        return None
    markup = response.text[:PAGE_LIMIT]
    base = str(response.url)
    if CHALLENGE.search(markup):
        return Page(url=base)  # Bot-Abwehr statt Inhalt: nur die Adresse ist bekannt
    title = _plain(m.group(1)) if (m := re.search(r"<title[^>]*>(.*?)</title>", markup, re.I | re.S)) else ""
    feed = ""
    for tag in re.findall(r"<link\s[^>]*>", markup, re.IGNORECASE):
        if re.search(r"rel=[\"']alternate[\"']", tag, re.I) and re.search(r"type=[\"']application/(rss|atom)\+xml", tag, re.I):
            if href := re.search(r"href=[\"']([^\"']+)[\"']", tag, re.I):
                feed = urljoin(base, html.unescape(href.group(1)))
                break
    lang = m.group(1)[:2].lower() if (m := re.search(r"<html[^>]+lang=[\"']([A-Za-z-]+)", markup, re.I)) else ""
    links = [(urljoin(base, html.unescape(href)), _plain(label)) for href, label in LINK.findall(markup)]
    return Page(
        url=base, title=title, site_name=_meta(markup, "og:site_name"),
        description=_meta(markup, "og:description") or _meta(markup, "description"),
        feed=feed if feed.startswith("https://") else "", lang=lang, text=_strip(markup),  # ohne Skripte, sonst liest das Modell Programmcode
        links=[(u, t) for u, t in links if u.startswith("https://")],
        calendars=list(dict.fromkeys(re.sub(r"^webcal", "https", u) for u, _ in links if ICAL_LINK.search(u))),
    )


def _generic(name: str) -> bool:
    return name.lower().strip(" !.") in GENERIC_TITLES


def shown_host(url: str) -> str:
    """Host, wie Menschen ihn schreiben: tanzschule-münchen.de statt xn--…"""
    try:
        return host_of(url).encode().decode("idna")
    except UnicodeError:
        return host_of(url)


def _squeezed(text: str, umlauts: bool = False) -> str:
    """Nur Buchstaben und Ziffern, zum Vergleich mit der Domain: „West Coast Swing Linz“ und „wcs-linz“ sind gleich."""
    text = text.lower().replace("ß", "ss")
    if umlauts:
        text = text.translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"}))
    return re.sub(r"[^a-z0-9]", "", fold(text)).replace("westcoastswing", "wcs")


def without_slogan(name: str, url: str) -> str:
    """Ergeben die ersten Wörter des Namens die Domain, endet er dort: „Westie Community finde dein Event!“ heißt auf
    westiecommunity.de „Westie Community“. Ein „e.V.“ bleibt. Ein einzelnes Wort muss ein Satzzeichen vom Rest trennen,
    sonst würde aus „Swing Club Wien“ auf swing.at „Swing“."""
    host = shown_host(url)
    domains = {_squeezed(h, umlauts) for h in (host, host.rpartition(".")[0]) for umlauts in (False, True)} - {""}
    ends = []
    for count, word in enumerate(re.finditer(r"\w+", name), 1):
        start, rest = name[:word.end()], name[word.end():]
        if {_squeezed(start), _squeezed(start, umlauts=True)} & domains and (count > 1 or re.match(r"\s*[|:,!]|\s+[–—-]\s", rest)):
            ends.append(word.end())
    if not ends:
        return name
    club = re.match(r"\s*e\.\s?V\.", name[ends[-1]:])
    return name[:ends[-1] + (club.end() if club else 0)].strip()


def site_name(page: Page) -> str:
    return without_slogan(full_name(page), page.url)


def full_name(page: Page) -> str:
    """Wie sich die Seite selbst nennt, mitsamt Slogan."""
    if page.site_name and not _generic(page.site_name):
        return page.site_name
    parts = [p.strip() for p in re.split(r"\s+[|–—-]\s+|\s*[|–—]\s*", page.title) if p.strip()]
    useful = [p for p in parts if not _generic(p)]
    return (useful or [shown_host(page.url)])[0]


def is_club(page: Page, name: str) -> bool:
    """Nennt sich die Seite selbst einen eingetragenen Verein? Ein „e.V.“ allein genügt nicht, es kann ein fremder sein."""
    own = re.escape(re.sub(r"\s*\be\. ?V\..*", "", name).strip())
    return bool(own) and bool(re.search(rf"{own}\s+e\. ?V\.", f"{name} {page.title} {page.description} {page.text}"))


def working_feed(client: httpx.Client, feed: str, name: str) -> str:
    """Der Feed, wenn er für die News taugt, sonst leer: lesbar, im letzten Jahr benutzt und mindestens zur Hälfte
    über West Coast Swing. Sonst kämen die Wanderungen eines Tanzvereins in die News."""
    if not feed:
        return ""
    try:
        posts = fetch_source(client, {"name": name, "url": feed, "review": True})
    except (SourceUnavailable, TemporaryFailure, httpx.HTTPError):
        return ""
    if not posts or (datetime.now(UTC) - max(p.published_at for p in posts)).days > ACTIVE_DAYS:
        return ""
    about_wcs = sum(bool(WCS.search(f"{p.title} {p.summary}")) for p in posts)
    return feed if about_wcs * 2 >= len(posts) else ""


def site_candidate(client: httpx.Client, url: str, places: set[str], origin: str, region: str = "",
                   site_kind: str = "community", label: str = "", events: str = "") -> Candidate | None:
    """Macht aus einer Adresse einen Kandidaten. Meist zählt die Startseite des Hosts. Liegt die Gruppe aber auf
    der Unterseite eines fremden Hosts (Volkshochschule, Verein), bleibt die Unterseite die Adresse, der Linktext
    der Name, und der Feed des Hosts entfällt. Ohne Ort wird es ein Blog, sofern die Seite einen Feed hat; sonst
    fehlt zum Vorschlag der Ort, und der Fund entfällt."""
    shared = not WCS.search(host_of(url)) and urlsplit(url).path.strip("/") != "" and bool(label)
    target = url.split("#")[0].split("?")[0] if shared else site_root(url)
    page = read_page(client, target)
    if page is None:
        return None
    region = region or find_place(f"{page.title} {page.description} {page.text[:5000]}", places)
    page.feed = "" if shared else working_feed(client, page.feed, site_name(page))
    name, full = (label, label) if shared else (site_name(page), full_name(page))
    base = dict(name=name[:80], lang=page.lang or "de", description=page.description[:200],
                facts={"Fundort": origin} | ({cands.NAME_FACT: f"gekürzt aus „{full}“"} if name != full else {})
                | ({EVENTS_FACT: events} if events else {}))
    if site_kind == "community" and is_club(page, base["name"]):
        site_kind = "club"
    if region:
        return Candidate(kind="community", url=page.url, region=region, site_kind=site_kind, feed=page.feed, **base)
    if page.feed:
        return Candidate(kind="blog", url=page.feed, **base)
    return None


def youtube_candidate(client: httpx.Client, url: str, origin: str) -> Candidate | None:
    try:
        response = client.get(url)
        response.raise_for_status()
        markup = response.text  # YouTube setzt die Meta-Angaben weit hinter sehr viel Skript: nicht kürzen
    except (httpx.HTTPError, TemporaryFailure):
        return None
    channel = re.search(r"/channel/(UC[\w-]{22})", url) or re.search(r"channel_id=(UC[\w-]{22})", markup) \
        or re.search(r"/channel/(UC[\w-]{22})", markup)
    if not channel:
        return None
    name = _meta(markup, "og:title") or _meta(markup, "title")
    description = _meta(markup, "og:description")
    lang = "de" if german_share(f"{name} {description}") >= 0.15 else "en"
    if not name or name.endswith(" - Topic"):  # automatisch erzeugte Musikkanäle
        return None
    return Candidate(kind="youtube", name=name[:80], youtube=channel.group(1), lang=lang,
                     description=description[:200], facts={"Fundort": origin})


# --- Die drei Wege ----------------------------------------------------------------------------


def known_hosts(data: Path) -> set[str]:
    """Adressen, die schon in den Quellen stehen oder abgelehnt wurden (nur der Host-Teil)."""
    return {i.split("/")[0].split("?")[0] for i in cands.known_identities(data) if not i.startswith("youtube:")}


def event_hosts(events: list[dict], skip_hosts: list[str]) -> dict[str, dict]:
    """Veranstalter aus den Terminen: Host -> Anzahl, Städte, Titel, mehrtägige Events als (Titel, Stadt)."""
    found: dict[str, dict] = {}
    for e in events:
        url = e.get("url", "")
        if not url.startswith("https://") or is_skipped(url, skip_hosts):
            continue
        entry = found.setdefault(host_of(url), {"cities": Counter(), "count": 0, "festivals": [], "titles": []})
        entry["count"] += 1
        if e["title"] not in entry["titles"]:
            entry["titles"].append(e["title"])
        if e.get("type") == "festival" or e.get("end_day", "") > e["day"]:
            entry["festivals"].append((e["title"], e.get("city", "")))
        if e.get("city"):
            entry["cities"][normalize_city(e["city"])] += 1
    return found


def is_named_after(site: str, title: str, city: str) -> bool:
    """Trägt die Seite (Name und Domain) den Namen dieses Events? Allerweltswörter und die Stadt belegen nichts."""
    site = _squeezed(site)
    words = {w for w in slug_for(title).split("-") if len(w) > 3 and not w.isdigit()} - COMMON_WORDS - set(slug_for(city).split("-"))
    if not words:  # „WCS Festival“ auf wcs-festival.de
        name = re.sub(r"\d", "", _squeezed(title))
        return len(name) > 3 and name in site
    return sum(w in site for w in words) * 2 >= len(words)


def kind_by_events(entry: dict, site: str) -> str:
    """info: ein Kalender. Die Seite listet Termine aus mindestens drei Städten, und keine stellt mehr als die Hälfte, oder
    verschiedene Festivals aus mehreren Städten. event: Sie gehört zu einem Festival oder mehrtägigen Event und heißt
    wie dieses. Sonst leer."""
    cities, festivals = entry["cities"], entry["festivals"]
    mostly_festivals = len(festivals) * 2 >= entry["count"]
    if len(cities) > 2 and max(cities.values()) * 2 <= cities.total():
        return "info"
    if mostly_festivals and len({title for title, _ in festivals}) > 1 and len({city for _, city in festivals if city}) > 1:
        return "info"
    return "event" if mostly_festivals and any(is_named_after(site, title, city) for title, city in festivals) else ""


def calendar_region(name: str, description: str, places: set[str]) -> str:
    """Ein Kalender ist überregional, außer er nennt selbst genau ein Land oder eine Gegend oder trägt eine Stadt im Namen."""
    areas = {a for a in STATES | COUNTRIES | {"ruhrgebiet"} if len(a) > 3}  # ohne Kürzel, sonst zählte das „de“ aus beispiel.de
    text = re.sub(r"\bNRW\b", "Nordrhein-Westfalen", f"{name} {description}")
    named = {w.lower(): w for w in re.findall(r"[\w-]+", text) if w.lower() in areas}
    if len(named) == 1 and not named.keys() & {"deutschland", "germany"}:
        return next(iter(named.values()))
    return "" if named else find_place(name, places)


def from_events(client: httpx.Client, data: Path, places: set[str], skip_hosts: list[str], gaps: bool) -> Iterator[Candidate]:
    """Veranstalter aus den Terminen. gaps=True: nur solche in Städten ohne Community-Eintrag."""
    events = json.loads((data / "events.json").read_text(encoding="utf-8"))["events"] if (data / "events.json").exists() else []
    covered = {normalize_city(s["region"]) for s in Actors(data).collection()}
    hosts, known = event_hosts(events, skip_hosts), known_hosts(data)
    ranked = sorted(hosts.items(), key=lambda item: -item[1]["count"])
    for host, entry in ranked:
        city = entry["cities"].most_common(1)[0][0] if entry["cities"] else ""
        is_gap = bool(city) and city not in covered
        if host in known or is_gap != gaps:
            continue
        origin = f"{entry['count']} Termine in den Kalendern" + (f", in {city} noch keine Community" if is_gap else "")
        titles = sorted(entry["titles"], key=lambda t: not WCS.search(t))[:3]  # solche mit WCS im Titel zuerst
        found = site_candidate(client, f"https://{host}/", places, origin, region=city, events=" · ".join(titles))
        if found and found.kind == "community" and (kind := kind_by_events(entry, f"{found.name} {shown_host(found.url)}")):
            region = calendar_region(found.name, found.description, places) or "Überregional" if kind == "info" else found.region
            found = replace(found, site_kind=kind, region=region)
        if found:
            yield found


def from_links(client: httpx.Client, data: Path, places: set[str], skip_hosts: list[str], channels: bool) -> Iterator[Candidate]:
    """Links auf den Seiten der bekannten Quellen. channels=True: YouTube-Kanäle, sonst Seiten, die nach West Coast
    Swing aussehen."""
    known = known_hosts(data)
    pages = [s["url"] for s in Actors(data).collection()]
    seen_channels, seen_hosts = set(), set()
    for url in pages:
        page = read_page(client, url)
        if page is None:
            continue
        for href, label in page.links:
            if YOUTUBE_CHANNEL.match(href):
                if not channels or href in seen_channels:
                    continue
                seen_channels.add(href)
                if found := youtube_candidate(client, href, f"Verlinkt von {site_name(page)}"):
                    yield found
                continue
            host = host_of(href)
            if channels or host in known or host in seen_hosts or host == host_of(url) or is_skipped(href, skip_hosts):
                continue
            if not WCS.search(f"{host} {label}"):  # nicht die ganze Adresse: Verweise tragen oft den Namen der Quelle
                continue
            seen_hosts.add(host)
            if found := site_candidate(client, href, places, f"Verlinkt von {site_name(page)}", label=label):
                yield found


# --- Suche ------------------------------------------------------------------------------------

YOUTUBE_QUERIES = ["West Coast Swing Deutschland", "West Coast Swing Tutorial deutsch", "West Coast Swing Österreich",
                   "West Coast Swing Schweiz", "WCS Westie Tanzen Anfänger"]
WEB_QUERIES = ['"West Coast Swing" Verein Stammtisch', '"West Coast Swing" Community Social Deutschland',
               '"West Coast Swing" Österreich', '"West Coast Swing" Schweiz', '"West Coast Swing" Festival Workshop Deutschland']
GAP_CITIES = 4  # so viele Städte ohne Community sucht ein Lauf gezielt


def search_youtube(client: httpx.Client, query: str) -> list[str]:
    """Kanäle der YouTube-Suche (nur Kanäle, ohne Zugangsschlüssel). Antwortet die Seite nicht, bleibt die Liste leer."""
    try:
        response = client.get("https://www.youtube.com/results", headers={"Cookie": "CONSENT=YES+cb"},
                              params={"search_query": query, "sp": "EgIQAg=="})  # Filter: Kanäle
        response.raise_for_status()
    except (httpx.HTTPError, TemporaryFailure):
        return []
    ids = re.findall(r'"channelRenderer":\{"channelId":"(UC[\w-]{22})"', response.text)
    return [f"https://www.youtube.com/channel/{i}" for i in dict.fromkeys(ids)]


def _bing_target(href: str) -> str:
    """Bing verpackt die Zieladresse im Parameter u (base64, Vorsatz a1)."""
    href = html.unescape(href)
    if "bing.com/ck/a" in href:
        u = parse_qs(urlsplit(href).query).get("u", [""])[0]
        if u.startswith("a1"):
            try:
                return base64.urlsafe_b64decode(u[2:] + "=" * (-len(u[2:]) % 4)).decode()
            except ValueError:
                return ""
    return href


def search_web(client: httpx.Client, query: str) -> list[tuple[str, str]]:
    """Treffer einer Websuche als (Adresse, Titel), ohne Zugangsschlüssel über die Bing-Webseite.

    Das ist die schwächste Quelle: Die Seite kann Programmen andere Treffer zeigen als Menschen. Darum nimmt der
    Entdecker nur Treffer, deren Adresse oder Titel nach West Coast Swing aussehen. Fehler gelten als kein Treffer.
    """
    try:
        response = client.get("https://www.bing.com/search", params={"q": query, "setlang": "de", "cc": "DE"})
        response.raise_for_status()
    except (httpx.HTTPError, TemporaryFailure):
        return []
    found = re.findall(r'<h2[^>]*><a[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>', response.text, re.DOTALL)
    return [(url, _plain(title)) for href, title in found if (url := _bing_target(href)).startswith("https://")]


def from_search(client: httpx.Client, data: Path, places: set[str], skip_hosts: list[str], gap_cities: list[str],
                gaps: bool) -> Iterator[Candidate]:
    """gaps=True: Websuche nach Städten ohne Community. Sonst die allgemeine Websuche."""
    known = known_hosts(data)
    seen: set[str] = set()

    def sites(query: str, region: str, origin: str) -> Iterator[Candidate]:
        for url, title in search_web(client, query):
            host = host_of(url)
            if host in known or host in seen or is_skipped(url, skip_hosts) or not WCS.search(f"{host} {title}"):
                continue
            seen.add(host)
            if found := site_candidate(client, url, places, origin, region=region, label=title):
                yield found

    if gaps:
        for city in gap_cities[:GAP_CITIES]:
            yield from sites(f'"West Coast Swing" {city}', city, f"Websuche nach {city}, dort noch keine Community")
        return
    for query in WEB_QUERIES:
        yield from sites(query, "", f"Websuche „{query}“")


def from_youtube(client: httpx.Client, data: Path) -> Iterator[Candidate]:
    """Kanäle der YouTube-Suche."""
    ids = {i for i in cands.known_identities(data) if i.startswith("youtube:")}
    seen: set[str] = set()
    for query in YOUTUBE_QUERIES:
        for url in search_youtube(client, query):
            channel = "youtube:" + url.rsplit("/", 1)[1]
            if channel in ids or channel in seen:
                continue
            seen.add(channel)
            if found := youtube_candidate(client, url, f"YouTube-Suche „{query}“"):
                yield found


# --- Tanzende ---------------------------------------------------------------------------------

TEAM_LINK = re.compile(r"\b(team|trainer|lehrer|tanzlehrer|teachers?|staff)\b", re.IGNORECASE)
TEAM_TEXT = 6000  # so viele Zeichen einer Team-Seite liest das Modell
ROLES = {"teacher": "Unterrichtet West Coast Swing.", "dj": "Legt bei West-Coast-Swing-Events auf.",
         "judge": "Ist bei West-Coast-Swing-Wettbewerben als Judge im Einsatz."}
People = Callable[[list[str]], list[tuple[str, int, str]]]  # siehe Copilot.people


@dataclass
class Notice:
    """Eine Ankündigung, in der Namen stehen können."""
    text: str
    origin: str
    url: str
    region: str = "Überregional"  # wo jemand wohnt, verrät ein Termin nicht


def notices(client: httpx.Client, data: Path) -> list[Notice]:
    """Titel der kommenden Termine und Team-Seiten der Gruppen und Vereine in der Sammlung."""
    path, found = data / "events.json", {}
    for e in json.loads(path.read_text(encoding="utf-8"))["events"] if path.exists() else []:
        when = f"{date.fromisoformat(e['day']):%d.%m.%Y}" + (f", {e['city']}" if e.get("city") else "")
        found.setdefault(e["title"], Notice(e["title"], f"Angekündigt in „{e['title']}“ ({when})", e["url"]))
    teams = []
    for site in Actors(data).collection():
        page = read_page(client, site["url"]) if site["kind"] in {"community", "club"} else None
        if page is None:
            continue
        link = next((u for u, text in page.links if host_of(u) == host_of(page.url)
                     and TEAM_LINK.search(f"{urlsplit(u).path} {text}") and not re.search(r"\.(jpe?g|png|webp|pdf)$", u, re.I)), None)
        if link and (team := read_page(client, link)) and team.text:
            teams.append(Notice(team.text[:TEAM_TEXT], f"Auf der Team-Seite von {site['name']}", link, site["region"]))
    return [*found.values(), *teams]


SUGARPUSH = "https://sugarpush.dance"  # Community-Projekt mit Steckbriefen von Profis, robots.txt erlaubt das Lesen


@dataclass
class Pro:
    name: str
    url: str
    region: str
    tagline: str
    sites: list[str]  # Quellen des Steckbriefs, manchmal die eigene Website


def pro_profiles(client: httpx.Client) -> dict[str, dict]:
    """Steckbriefe nach Kürzel. Die Seiten selbst laden sie per JavaScript aus dieser Datei nach."""
    found = _json(client, f"{SUGARPUSH}/data/pro-profiles.json")
    profiles = found.get("profiles") if isinstance(found, dict) else None
    return {k: v for k, v in profiles.items() if isinstance(v, dict)} if isinstance(profiles, dict) else {}


def pro_text(client: httpx.Client, url: str) -> str:
    """Der Steckbrief zu einer Adresse als Text, Stoff für die Beschreibung."""
    pro = pro_profiles(client).get(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1], {})
    division = f"WSDC-Division: {pro['wsdcDivision']}" if pro.get("wsdcDivision") else ""
    return ". ".join(str(t) for t in (pro.get("homeBase"), pro.get("taglineDe"), pro.get("bioDe"), division) if t)


def directory(client: httpx.Client) -> dict[str, Pro]:
    """Profis mit Heimat im DACH-Raum, nach Personenkennung."""
    pros = {}
    for slug, entry in pro_profiles(client).items():
        home = str(entry.get("homeBase", ""))
        if not COUNTRY_WORDS.search(home):
            continue
        url = f"{SUGARPUSH}/de/pros/{slug}/"
        page = read_page(client, url)  # nur hier steht der Name in richtiger Schreibung
        name = page.title.split(" – ")[0].strip() if page else ""
        if len(name.split()) > 1:
            pros[min(person_ids(name))] = Pro(name, url, home.split(",")[0].strip() if "," in home else "Überregional",
                                              str(entry.get("taglineDe", "")), [s for s in entry.get("sources") or [] if isinstance(s, str)])
    return pros


INSTAGRAM = re.compile(r"https?://(?:www\.)?instagram\.com/(?!(?:p|reels?|explore|stories|tv|accounts)\b)([\w.]+)/?(?:\?.*)?$", re.IGNORECASE)
STAFF_LINK = re.compile(r"\b(team|trainer|teachers?|staff|pros?|artists?|instructors?|line-?up|judges|dozenten)\b", re.IGNORECASE)
CONTACT_LINK = re.compile(r"\b(kontakt|contact|impressum|about|über mich|ueber mich|links)\b", re.IGNORECASE)
NEAR = 900  # so viele Zeichen vor einem Link darf der Name höchstens stehen, dazwischen liegt oft der Lebenslauf


@dataclass
class ProfileLink:
    url: str
    label: str
    before: str  # Text seit dem letzten Profil-Link: Oft ist der Link nur ein Symbol, und der Name steht davor
    page: str


def profile_url(href: str) -> str:
    """Einheitliche Adresse eines Profils bei Instagram oder YouTube, sonst leer."""
    if found := INSTAGRAM.match(href):
        return f"https://www.instagram.com/{found.group(1)}/"
    found = YOUTUBE_CHANNEL.match(href)
    return found.group(0) if found else ""


def profile_links(client: httpx.Client, url: str) -> list[ProfileLink]:
    try:
        response = client.get(url)
        response.raise_for_status()
    except (httpx.HTTPError, TemporaryFailure):
        return []
    markup, found, end, before = response.text[:PAGE_LIMIT], [], 0, ""
    for link in LINK.finditer(markup):
        if profile := profile_url(html.unescape(link.group(1))):
            text = _strip(markup[end : link.start()])
            before = text if len(text) > 25 else f"{before} {text}"  # mehrere Symbole hintereinander gehören zu einer Person
            found.append(ProfileLink(profile, _plain(link.group(2)), before[-NEAR:], str(response.url)))
            end = link.end()
    return found


def links_of_site(client: httpx.Client, url: str, wanted: re.Pattern) -> list[ProfileLink]:
    """Profil-Links der Startseite und von bis zu drei Unterseiten, deren Adresse oder Linktext passt."""
    page = read_page(client, url)
    if page is None:
        return []
    subpages = dict.fromkeys(u.split("#")[0] for u, text in page.links if host_of(u) == host_of(page.url)
                             and wanted.search(f"{urlsplit(u).path.replace('-', ' ')} {text}")
                             and not re.search(r"\.(jpe?g|png|webp|pdf)$", u, re.IGNORECASE))
    return [link for u in [page.url, *[u for u in subpages if u != page.url][:3]] for link in profile_links(client, u)]


def staff_links(client: httpx.Client, data: Path) -> list[ProfileLink]:
    """Profil-Links auf den Seiten der Festivals: aus den Terminen und aus den Quellen der Steckbriefe."""
    path, skip = data / "events.json", load_blocklist(data / "blocklist.toml", "skip_hosts")
    events = json.loads(path.read_text(encoding="utf-8"))["events"] if path.exists() else []
    urls = [e["url"] for e in events if e.get("type") == "festival"]
    urls += [u for pro in pro_profiles(client).values() for u in pro.get("sources") or [] if isinstance(u, str)]
    roots = {host_of(u): site_root(u) for u in urls if u.startswith("https://") and not is_skipped(u, skip)}
    with ThreadPoolExecutor(12) as pool:  # verschiedene Server, jeder bekommt nur wenige Anfragen
        return [link for links in pool.map(lambda root: links_of_site(client, root, STAFF_LINK), roots.values()) for link in links]


def personal(links: list[ProfileLink], names: list[str]) -> list[ProfileLink]:
    """Folgt ein Link auf eine Aufzählung von drei und mehr Personen, gehört er dem Festival, nicht einer von ihnen."""
    return [replace(link, before="") if sum(mentions(link.before, n) for n in set(names)) > 2 else link for link in links]


def find_profile(client: httpx.Client, name: str, pages: list[str], sites: list[str], staff: list[ProfileLink]) -> tuple[str, list[str]]:
    """(Profil, mögliche weitere). Als Profil gilt nur, was den Namen trägt: die eigene Website (aus sites), ein Link
    auf Seiten mit Ankündigungen oder von Festivals, sonst ein YouTube-Kanal genau dieses Namens zu West Coast Swing.
    Möglich ist, was auf der eigenen Website steht oder bei Festivals gleich nach dem Namen."""
    words = re.findall(r"[a-z0-9]+", fold(name))

    def named(link: ProfileLink) -> bool:
        return all(w in re.sub(r"[^a-z0-9]", "", fold(link.url + link.label)) for w in words)

    own = next((u for u in sites if u.startswith("https://") and all(w in host_of(u) for w in words)), "")
    for url in [] if own else pages:
        page = read_page(client, url)
        for href, text in page.links if page else []:
            link = ProfileLink(profile_url(href) or href.split("?")[0], text, "", url)
            if host_of(href) != host_of(url) and (profile_url(href) or words[-1] in fold(host_of(href))) and named(link):
                own = own or link.url
    on_own_site = links_of_site(client, own, CONTACT_LINK) if own and not profile_url(own) else []
    sure = [link for link in staff if named(link)]
    on_pages = Counter((host_of(page), url) for page, url in {(link.page, link.url) for link in staff})
    near = [link for link in staff if mentions(link.before, name)
            and on_pages[host_of(link.page), link.url] == 1]  # auf mehreren Seiten verlinkt: das Konto des Festivals
    profile = own or (sure[0].url if sure else "") or _own_channel(client, name, words)
    maybe = {link.url: f"{link.url} (von {host_of(link.page)})" for link in reversed([*on_own_site, *sure, *near]) if link.url != profile}
    return profile, list(reversed(maybe.values()))[:3]


def _own_channel(client: httpx.Client, name: str, words: list[str]) -> str:
    for url in search_youtube(client, f"{name} West Coast Swing")[:5]:
        channel = youtube_candidate(client, url, "")
        if channel is None or not set(words) <= set(re.findall(r"[a-z0-9]+", fold(channel.name))):
            continue
        try:
            posts = fetch_source(client, {"name": name, "youtube": channel.youtube, "review": True})
        except (SourceUnavailable, TemporaryFailure, httpx.HTTPError):
            posts = []
        if WCS.search(" ".join([channel.name, channel.description, *(p.title for p in posts)])):  # sonst ein Namensvetter
            return url
    return ""


def from_people(client: httpx.Client, data: Path, people: People | None) -> Iterator[Candidate]:
    """Tanzende, die öffentlich angekündigt sind, die mit den meisten Ankündigungen zuerst. Danach die übrigen Profis
    aus dem Verzeichnis. Wer kein Profil hat, kommt ganz am Ende: Diese Karten machen dem Inhaber Arbeit."""
    texts = notices(client, data)
    try:
        found = people([n.text for n in texts]) if texts and people else []
    except ReviewerUnavailable as error:
        print(f"::warning::Tanzende aus Ankündigungen warten auf den nächsten Lauf: {error}")
        found = []
    pros = directory(client)
    known, by_name = cands.known_identities(data), {}
    for name, source, role in found:
        by_name.setdefault(min(person_ids(name)), (name, role, []))[2].append(texts[source])
    for ident, pro in pros.items():
        where = by_name.setdefault(ident, (pro.name, "", []))[2]  # Namen aus dem Verzeichnis findet der Code selbst in den Texten
        where += [n for n in texts if mentions(n.text, pro.name) and n not in where]
    staff: list[ProfileLink] | None = None
    without_profile = []
    for ident, (name, role, where) in sorted(by_name.items(), key=lambda item: -len(item[1][2])):
        if ident in known:
            continue
        pro = pros.get(ident)
        if staff is None:  # einmal je Lauf, erst wenn jemand zu suchen ist
            staff = personal(staff_links(client, data), [other for other, _, _ in by_name.values()])
        profile, maybe = find_profile(client, name, list(dict.fromkeys(n.url for n in where))[:3], pro.sites if pro else [], staff)
        origin = [n.origin for n in where[:3]] + (["Steckbrief auf sugarpush.dance"] if pro else [])
        region = next((n.region for n in where if n.region != "Überregional"), "Überregional")
        search = "https://www.google.com/search?q=" + quote(f'"{name}" "West Coast Swing" instagram')
        person = Candidate(
            kind="community", site_kind="dancer", name=name, url=profile,
            description=pro.tagline if pro and pro.tagline else ROLES.get(role, ""),
            region=pro.region if pro and pro.region != "Überregional" else region,
            facts={"Fundort": " · ".join(origin), **({"Steckbrief": pro.url} if pro else {}),
                   **({"Mögliche Profile": " · ".join(maybe)} if maybe else {}), "Zum Nachsehen": search},
            sources=([pro.url] if pro else []) + list(dict.fromkeys(n.url for n in where))[:4],
            note="" if profile else ("Profil nicht sicher, mögliche stehen unten." if maybe else "Profil nicht gefunden.")
            + " Nennen Sie das richtige im Kommentar: „Profil ist https://…“")
        if profile:
            yield person
        else:
            without_profile.append(person)
    yield from without_profile


# --- Medien -----------------------------------------------------------------------------------

DANCE = re.compile(r"west[ -]?coast[ -]?swing|westie|\bwcs|wcs\b", re.IGNORECASE)  # enger als WCS: nicht jeder „Swing“
PODCAST_QUERIES = ["west coast swing", "wcs community", "westie west coast swing"]
BLOG_QUERIES = ['"West Coast Swing" Blog deutsch', '"West Coast Swing" Tanzblog Erfahrungen']
BLOG_TAGS = ["west-coast-swing", "westcoastswing"]
MASTODON, HASHTAGS = "https://mastodon.social", ["westcoastswing", "wcs"]


def _json(client: httpx.Client, url: str, **params) -> dict | list:
    """Antwort einer offenen Schnittstelle. Fehler gelten als kein Treffer."""
    try:
        response = client.get(url, params=params)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, TemporaryFailure, ValueError):
        return {}


def _medium(client: httpx.Client, kind: str, name: str, feed: str, origin: str, description: str = "",
            **facts: str) -> Candidate | None:
    """Kandidat, sofern der Feed Beiträge liefert, die sich verlinken lassen."""
    try:
        posts = fetch_source(client, {"name": name, "url": feed, "kind": "podcast" if kind == "podcast" else "news", "review": True})
    except (SourceUnavailable, TemporaryFailure, httpx.HTTPError):
        return None
    if not posts:
        print(f"Übergangen, kein Beitrag mit Adresse: {name} ({feed})")
        return None
    text = " ".join(f"{p.title} {p.summary}" for p in posts) + f" {description}"
    return Candidate(kind=kind, name=name[:80], url=feed, lang="de" if german_share(text) >= GERMAN_SHARE else "en",
                     description=description[:200], facts={"Fundort": origin, **facts})


def from_podcasts(client: httpx.Client, known: set[str]) -> Iterator[Candidate]:
    """Podcasts aus dem Apple-Verzeichnis, die den Tanz im Namen tragen."""
    for query in PODCAST_QUERIES:
        found = _json(client, "https://itunes.apple.com/search", media="podcast", term=query, country="DE", limit=25)
        for show in found.get("results", []) if isinstance(found, dict) else []:
            name, feed = show.get("collectionName", ""), show.get("feedUrl", "")
            if feed.startswith("https://") and DANCE.search(name) and cands.normalize_url(feed) not in known:
                if c := _medium(client, "podcast", name, feed, f"Apple-Podcasts-Suche „{query}“", Sendung=show.get("collectionViewUrl", "")):
                    yield c


def from_blogs(client: httpx.Client, data: Path) -> Iterator[Candidate]:
    """Blogs, deren Beiträge mindestens zur Hälfte vom Tanz handeln (siehe working_feed)."""
    known, skip = known_hosts(data), load_blocklist(data / "blocklist.toml", "skip_hosts")
    hits: list[tuple[str, str]] = []
    for tag in BLOG_TAGS:
        found = _json(client, f"https://public-api.wordpress.com/rest/v1.1/read/tags/{tag}/posts", number=40)
        hits += [(p.get("site_URL", ""), f"WordPress.com, Schlagwort „{tag}“") for p in (found.get("posts", []) if isinstance(found, dict) else [])]
    for query in BLOG_QUERIES:
        hits += [(url, f"Websuche „{query}“") for url, title in search_web(client, query) if DANCE.search(f"{host_of(url)} {title}")]
    seen: set[str] = set()
    for url, origin in hits:
        host = host_of(url)
        if not host or host in known or host in seen or is_skipped(url, skip):
            continue
        seen.add(host)
        page = read_page(client, site_root(url.replace("http://", "https://", 1)))
        if page and (feed := working_feed(client, page.feed, site_name(page))):
            name, full = site_name(page), full_name(page)
            cut = {cands.NAME_FACT: f"gekürzt aus „{full}“"} if name != full else {}
            if c := _medium(client, "blog", name, feed, origin, page.description, **cut):
                yield c


def from_microblogs(client: httpx.Client, data: Path) -> Iterator[Candidate]:
    """Konten auf Mastodon und Bluesky, die sich nach dem Tanz benennen und erkennbar aus dem DACH-Raum schreiben.
    Privatleute, die den Tanz nur erwähnen, gehören in kein öffentliches Issue."""
    places = load_places(data / "geocache.json")

    def ours(names: str, text: str) -> bool:
        return bool(DANCE.search(names)) and bool(german_share(text) >= GERMAN_SHARE or COUNTRY_WORDS.search(text) or find_place(text, places))

    for tag in HASHTAGS:
        posts = _json(client, f"{MASTODON}/api/v1/timelines/tag/{tag}", limit=40)
        by_account: dict[str, tuple[dict, list[str]]] = {}
        for post in posts if isinstance(posts, list) else []:
            by_account.setdefault(post["account"]["url"], (post["account"], []))[1].append(_plain(post.get("content", "")))
        for url, (account, texts) in by_account.items():
            name, bio = account.get("display_name") or account["acct"], _plain(account.get("note", ""))
            if account.get("noindex") or not url.startswith("https://") or not ours(f"{name} {account['acct']}", " ".join([name, bio, *texts])):
                continue
            hint = {} if account.get("discoverable") is not False else {"Bitte beachten": "Das Konto hat Empfehlungen auf Mastodon nicht freigegeben"}
            if c := _medium(client, "blog", name, f"{url}.rss", f"Mastodon, #{tag}", bio, **({"Plattform": "Mastodon", "Profil": url} | hint)):
                yield c
    found = _json(client, "https://api.bsky.app/xrpc/app.bsky.actor.searchActors", q="west coast swing", limit=100)
    for actor in found.get("actors", []) if isinstance(found, dict) else []:
        name, bio = actor.get("displayName") or actor["handle"], one_line(actor.get("description", ""))
        if any(label.get("val") == "!no-unauthenticated" for label in actor.get("labels", [])) or not ours(f"{name} {actor['handle']}", f"{name} {bio}"):
            continue
        url = f"https://bsky.app/profile/{actor['handle']}"
        if c := _medium(client, "blog", name, f"{url}/rss", "Bluesky-Suche", bio, Plattform="Bluesky", Profil=url):
            yield c


def media(client: httpx.Client, data: Path) -> Iterator[Candidate]:
    """Podcasts, Microblogs und Blogs, reihum."""
    known = cands.known_identities(data)
    ways = _in_turn(from_podcasts(client, known), from_microblogs(client, data), from_blogs(client, data))
    yield from _once(ways, by_host=False)  # viele Konten teilen sich einen Host


def gap_cities(data: Path, skip_hosts: list[str]) -> list[str]:
    """Städte mit Terminen, aber ohne Community-Eintrag, die mit den meisten Terminen zuerst."""
    path = data / "events.json"
    events = json.loads(path.read_text(encoding="utf-8"))["events"] if path.exists() else []
    covered = {normalize_city(s["region"]) for s in Actors(data).collection()}
    counts = Counter(normalize_city(e["city"]) for e in events if e.get("city"))
    return [city for city, _ in counts.most_common() if city not in covered]


def _in_turn(*ways: Iterator[Candidate]) -> Iterator[Candidate]:
    """Reihum aus jedem Weg ein Fund, damit der erste die anderen nicht verdrängt."""
    waiting = list(ways)
    while waiting:
        for way in list(waiting):
            if (found := next(way, None)) is None:
                waiting.remove(way)
            else:
                yield found


def persons(client: httpx.Client, data: Path, people: People | None) -> Iterator[Candidate]:
    """Tanzende und YouTube-Kanäle, abwechselnd."""
    skip = load_blocklist(data / "blocklist.toml", "skip_hosts")

    def channels() -> Iterator[Candidate]:
        yield from from_links(client, data, set(), skip, channels=True)
        yield from from_youtube(client, data)

    yield from _once(_in_turn(from_people(client, data, people), channels()), by_host=False)


def candidates(client: httpx.Client, data: Path) -> Iterator[Candidate]:
    """Alle Wege zu Seiten in der Reihenfolge ihres Nutzens."""
    yield from _once(_all_ways(client, data))


def _once(ways: Iterator[Candidate], by_host: bool = True) -> Iterator[Candidate]:
    """Jeder Fund nur einmal, auch wenn mehrere Wege ihn kennen."""
    seen: set[str] = set()
    for found in ways:
        ids = cands.identities(found)
        if by_host:
            ids = ids | {host_of(u) for u in (found.url, found.feed) if u}
        if ids & seen:
            continue
        seen |= ids
        yield found


def _all_ways(client: httpx.Client, data: Path) -> Iterator[Candidate]:
    """Lücken schließen (Termine, dann Suche), dann Graph, dann der Rest der Veranstalter, zuletzt die offene Suche."""
    places = load_places(data / "geocache.json")
    skip = load_blocklist(data / "blocklist.toml", "skip_hosts")
    cities = gap_cities(data, skip)
    yield from from_events(client, data, places, skip, gaps=True)
    yield from from_search(client, data, places, skip, cities, gaps=True)
    yield from from_links(client, data, places, skip, channels=False)
    yield from from_events(client, data, places, skip, gaps=False)
    yield from from_search(client, data, places, skip, cities, gaps=False)


# --- Der Lauf ---------------------------------------------------------------------------------


# So viele der MAX_OPEN Plätze bleiben Tanzenden und YouTube-Kanälen, so viele den Medien. Der Rest gehört den Seiten.
# Tanzende ohne Profil warten oft lange auf Antwort. Sie belegen keinen reservierten Platz, dafür entsteht eine neue
# solche Karte nur, wenn keine mehr offen ist. Sonst füllten sie nach und nach alle Plätze.
PERSON_SLOTS, MEDIA_SLOTS, WITHOUT_PROFILE = 2, 1, 1


def _lacks_profile(c: Candidate) -> bool:
    return is_person(c) and not c.url


def _pool(c: Candidate) -> str:
    if _lacks_profile(c):
        return "without_profile"
    if is_person(c) or c.kind == "youtube":
        return "persons"
    return "media" if c.kind in {"blog", "podcast"} else "sites"


def run(gh, git, data: Path, client: httpx.Client, judge, today: date, people: People | None = None,
        describe: Callable[[Candidate], Candidate] | None = None) -> list[str]:
    """Sucht, prüft und schlägt vor, solange Platz und Budget reichen. Gibt Zeilen für das Protokoll zurück."""
    slots = cands.free_slots(gh)
    if slots == 0:
        return [f"Kein Platz für neue Funde ({cands.MAX_OPEN} warten schon), die Suche entfällt."]
    taken = Counter(_pool(cands.read_marker(i["body"])) for i in gh.open_candidates() if cands.MARKER.search(i["body"] or ""))
    for_persons = min(slots, max(0, PERSON_SLOTS - taken["persons"]))
    for_media = min(slots - for_persons, max(0, MEDIA_SLOTS - taken["media"]))
    for_sites = slots - for_persons - for_media
    places, hosts = load_places(data / "geocache.json"), load_blocklist(data / "blocklist.toml")
    review = lambda c: check(c, client, judge, places, hosts, today)  # noqa: E731
    counts: Counter = Counter()
    log, checked = [], 0

    def fill(found_ones: Iterator[Candidate], places_left: int) -> None:
        nonlocal checked
        budget, issues = cands.check_budget(places_left), 0
        while issues < places_left and budget > 0 and (found := next(found_ones, None)) is not None:
            outcome = attempt(found)
            counts[outcome.status] += 1
            log.append(outcome.message)
            checked += outcome.status != "skipped"
            budget -= outcome.status != "skipped"
            issues += outcome.status == "issue"

    def attempt(found: Candidate) -> Outcome:
        if _lacks_profile(found) and taken["without_profile"] >= WITHOUT_PROFILE:
            return Outcome("skipped", f"Zurückgestellt, kein Profil gefunden und noch eine solche Karte offen: {found.name}")
        try:
            outcome = cands.propose(gh, data, found, review=review, today=today, describe=describe)
            taken["without_profile"] += outcome.status == "issue" and _lacks_profile(found)
            return outcome
        except ValueError as error:  # etwa eine Seite, die auf http umleitet: Ein Fund darf den Lauf nicht abbrechen
            return Outcome("skipped", f"Übersprungen, unbrauchbar ({error}): {found.name}")

    fill(persons(client, data, people), for_persons)
    fill(media(client, data), for_media)
    fill(candidates(client, data), for_sites)
    if counts["rejected"]:
        git.publish_main(f"Abgelehnt: {counts['rejected']} neue Funde", gh.default_branch())
    log.append(
        f"Geprüft {checked}: {counts['issue']} Issues, {counts['rejected']} abgelehnt, "
        f"{counts['waiting']} wartend, {counts['skipped']} übersprungen (Platz für {slots}, davon {for_persons} für Tanzende und Kanäle, {for_media} für Medien)."
    )
    return log


class Probe:
    """Sieht für die Antworten im Issue nach: Stimmt eine geänderte Adresse, und was ist über den Fund bekannt?"""

    def __init__(self, client: httpx.Client, data: Path):
        self.client, self.data = client, data

    def verify(self, c: Candidate, changed) -> None:
        """Wirft ValueError, wenn die Adresse nicht hält, was die Art des Funds verspricht."""
        changed = set(changed)
        for url in c.more if "more" in changed else []:
            self._readable(url)
        if is_person(c) and host_of(c.url) in LOGIN_WALL:
            self._readable(c.url)
            return
        try:
            if c.kind == "calendar" and changed & {"kind", "url"}:
                response = self.client.get(c.url)
                response.raise_for_status()
                if "BEGIN:VCALENDAR" not in response.text:
                    raise ValueError(f"Unter {c.url} liegt kein Kalender (iCal)")
            elif c.kind in {"blog", "podcast", "youtube"} and changed & {"kind", "url", "youtube"}:
                fetch_source(self.client, {"name": c.name, "youtube": c.youtube} if c.kind == "youtube"
                             else {"name": c.name, "url": c.url, "kind": "news"})
            elif c.kind == "community":
                if changed & {"kind", "url"}:
                    self.client.get(c.url).raise_for_status()
                if "feed" in changed and c.feed:
                    fetch_source(self.client, {"name": c.name, "url": c.feed, "kind": "news"})
        except (httpx.HTTPError, SourceUnavailable, TemporaryFailure) as error:
            raise ValueError(f"Die Adresse lässt sich nicht lesen ({error})") from error

    def _readable(self, url: str) -> None:
        if host_of(url) in LOGIN_WALL:  # zeigen Programmen nur die Anmeldeseite
            if not urlsplit(url).path.strip("/"):
                raise ValueError(f"Die Adresse nennt kein Profil: {url}")
            return
        try:
            self.client.get(url).raise_for_status()
        except (httpx.HTTPError, TemporaryFailure) as error:
            raise ValueError(f"Die Adresse {url} lässt sich nicht lesen ({error})") from error

    def facts(self, c: Candidate) -> list[str]:
        if not c.url or is_person(c):
            return []
        path = self.data / "events.json"
        events = json.loads(path.read_text(encoding="utf-8"))["events"] if path.exists() else []
        mine = [e for e in events if host_of(e["url"]) == host_of(c.url)]
        if mine:
            actors = Actors(self.data)
            shown = " · ".join(f"{e['title']} ({date.fromisoformat(e['day']):%d.%m.%Y}, über {actors.name(e.get('actor', ''), e.get('source', ''))})" for e in mine[:3])
            lines = [f"Unter „Termine“ {'steht 1 Termin' if len(mine) == 1 else f'stehen {len(mine)} Termine'} mit Link auf diese Seite: {shown}"]
        else:
            lines = ["Unter „Termine“ steht in den nächsten Monaten kein Termin mit Link auf diese Seite. "
                     "Von Hand eintragen lässt er sich in `data/termine.ics`"]
        page = read_page(self.client, site_root(c.url))
        if page is None or not page.text:
            return [*lines, "Die Startseite konnte ich nicht lesen"]
        videos = [u for u, _ in page.links if host_of(u) in {"youtube.com", "youtu.be"}]
        for label, found in (("iCal-Kalender", page.calendars), ("Feed", [page.feed] if page.feed else []), ("YouTube", videos)):
            lines.append(f"{label}: " + (" · ".join(dict.fromkeys(found[:3])) if found else "auf der Startseite nicht verlinkt"))
        return lines
