"""Feeds lesen (RSS 2.0 und Atom) und YouTube-Kurzvideos erkennen."""

import html
import re
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx
from defusedxml import ElementTree as ET

from .model import Item

NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "media": "http://search.yahoo.com/mrss/",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "content": "http://purl.org/rss/1.0/modules/content/",
}
USER_AGENT = "wcsnews/0.1 (+https://github.com/ZyanKLee/wcsnews)"
SUMMARY_LENGTH = 280
# Werbung im Titel eines Beitrags: Rabattcodes, Partnerlinks, bezahlte Mitgliedschaften und Kurse.
# Solche Beiträge erscheinen nicht, egal aus welcher Quelle.
ADVERTISING = re.compile(
    r"rabatt|gutschein|discount|promo ?code|use code|\bcode:? ?(?-i:[A-Z0-9]{5,})\b|coupon"
    r"|affiliate|amzn\.to|refersion|utm_medium=affiliate|\d+ ?% (off|rabatt)"
    r"|sponsored|sponsor(ed)? by|werbung|anzeige"
    r"|patreon|ko-fi|buymeacoffee|membership|mitgliedschaft"
    r"|online[- ]?(course|kurs|class|program)|skool\.com|teachable|kajabi|thinkific"
    r"|private lessons?|privatstunden?",
    re.IGNORECASE,
)


class SourceUnavailable(Exception):
    """Eine Quelle antwortet nicht oder liefert kein lesbares Feed."""


RETRY_STATUS = {429, 502, 503, 504}
RETRY_DELAYS = (5, 15)  # Sekunden Wartezeit vor dem zweiten und dritten Versuch
MAX_RETRY_AFTER = 30


class RetryClient(httpx.Client):
    """Wiederholt eine Anfrage nach kurzer Wartezeit, wenn die Seite mit 429 (zu viele Anfragen)
    oder einem vorübergehenden Serverfehler antwortet oder nicht erreichbar ist. Nennt die Seite
    im Kopf Retry-After eine Wartezeit, gilt sie (höchstens 30 Sekunden)."""

    sleep = staticmethod(time.sleep)

    def send(self, request, **kwargs):
        for attempt, delay in enumerate((*RETRY_DELAYS, None)):
            try:
                response = super().send(request, **kwargs)
            except httpx.TransportError:
                if delay is None:
                    raise
            else:
                if response.status_code not in RETRY_STATUS or delay is None:
                    return response
                retry_after = response.headers.get("Retry-After", "")
                if retry_after.isdigit():
                    delay = min(int(retry_after), MAX_RETRY_AFTER)
                response.close()
            self.sleep(delay)


def make_client() -> httpx.Client:
    return RetryClient(
        timeout=20, follow_redirects=True, headers={"User-Agent": USER_AGENT}
    )


def feed_url(source: dict) -> str:
    if "youtube" in source:
        return f"https://www.youtube.com/feeds/videos.xml?channel_id={source['youtube']}"
    return source["url"]


def plain_text(markup: str) -> str:
    text = re.sub(r"<[^>]+>", " ", markup or "")
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    if len(text) > SUMMARY_LENGTH:
        text = text[:SUMMARY_LENGTH].rsplit(" ", 1)[0] + " …"
    return text


def parse_date(text: str | None) -> datetime | None:
    if not text:
        return None
    text = text.strip()
    try:
        parsed = parsedate_to_datetime(text)  # RSS: "Thu, 24 Sep 2026 18:13:53 +0000"
    except (TypeError, ValueError):
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))  # Atom
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _text(node, path: str) -> str:
    found = node.find(path, NS)
    return (found.text or "").strip() if found is not None and found.text else ""


def slugify(title: str) -> str:
    """Adress-Kürzel eines Titels, wie Podcast-Verzeichnisse es bilden: "4. Episode - Was?" -> "4-episode-was"."""
    umlauts = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
    return re.sub(r"[^a-z0-9]+", "-", title.lower().translate(umlauts)).strip("-")


def episode_links(page: str) -> dict[str, str]:
    """Liest von einer Archivseite die Folgenadressen (…/episode/ID/kuerzel) und ordnet sie dem Kürzel zu."""
    links = {}
    for url in re.findall(r'href="(https://[^"]+/episode/\d+/([a-z0-9-]+))"', page):
        links[url[1]] = url[0]
    return links


MONTHS = {m: i for i, m in enumerate(
    ["januar", "februar", "märz", "april", "mai", "juni", "juli", "august", "september", "oktober", "november", "dezember"], 1)}


def parse_articles(page: str, source: dict) -> list[Item]:
    """Liest Beiträge direkt aus einer Blog-Seite ohne Feed: je <article> ein Beitrag mit
    Monat und Jahr ("Mai 2026") im ersten <span>, Titel in <h2> und Anreißer im ersten <p>.
    Die Seite hat keine Einzelseiten, darum bekommt jeder Beitrag einen Anker (#kuerzel) auf der Blog-Seite."""
    items = []
    for block in re.findall(r"<article\b.*?</article>", page, re.S):
        span = re.search(r"<span[^>]*>\s*([A-Za-zäÄ]+)\s+(\d{4})\s*</span>", block)
        title = re.search(r"<h2[^>]*>(.*?)</h2>", block, re.S)
        teaser = re.search(r"<p(?:\s[^>]*)?>(.*?)</p>", block, re.S)
        if not (span and title and span.group(1).lower() in MONTHS):
            continue
        name = plain_text(title.group(1))
        items.append(
            Item(
                url=f"{source['url']}#{slugify(name)}",
                title=name,
                source=source["name"],
                kind=source.get("kind", "news"),
                published=datetime(int(span.group(2)), MONTHS[span.group(1).lower()], 1, tzinfo=UTC).isoformat(),
                lang=source.get("lang", ""),
                summary=plain_text(teaser.group(1)) if teaser else "",
            )
        )
    return items


def parse_feed(xml: bytes, source: dict, links: dict[str, str] | None = None) -> list[Item]:
    """Übersetzt ein Feed in Beiträge. Beiträge ohne Adresse, Titel oder Datum fallen weg.
    links: Folgenadressen nach Titel-Kürzel, für Podcasts, deren Feed keine Folgenlinks hat."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as error:
        raise SourceUnavailable(f"kein lesbares Feed: {error}") from error

    entries = root.findall("atom:entry", NS) or root.findall(".//item")
    kind = "video" if "youtube" in source else source.get("kind", "news")
    keywords = [k.lower() for k in source.get("keywords", [])]
    skipped = {c.lower() for c in source.get("skip_categories", [])}
    skipped_urls = source.get("skip_urls", [])
    items = []
    for entry in entries:
        atom = entry.tag.endswith("}entry")
        if atom:
            link = entry.find("atom:link[@rel='alternate']", NS)
            if link is None:
                link = entry.find("atom:link", NS)
            url = link.get("href", "") if link is not None else ""
            title = _text(entry, "atom:title")
            published = parse_date(_text(entry, "atom:published") or _text(entry, "atom:updated"))
            body = _text(entry, "media:group/media:description") or _text(entry, "atom:summary")
            thumb_node = entry.find("media:group/media:thumbnail", NS)
            thumbnail = thumb_node.get("url", "") if thumb_node is not None else ""
            categories = [c.get("term", "") for c in entry.findall("atom:category", NS)]
        else:
            url = (entry.findtext("link") or "").strip()
            guid = (entry.findtext("guid") or "").strip()
            title = (entry.findtext("title") or "").strip()
            if not url and links:
                url = links.get(slugify(title), "")
            if not url and guid and source.get("episode_url"):
                # Podcasts ohne Folgenlink: die Folge verweist auf die Sendungsseite, die Kennung macht die Adresse eindeutig
                url = source["episode_url"].replace("{guid}", guid)
            published = parse_date(entry.findtext("pubDate"))
            body = entry.findtext("description") or ""
            thumb_node = entry.find("media:thumbnail", NS)
            thumbnail = thumb_node.get("url", "") if thumb_node is not None else ""
            categories = [(c.text or "").strip() for c in entry.findall("category")]
        if not (url.startswith("https://") or url.startswith("http://")):
            continue
        if not title or published is None:
            continue
        if any(part in url for part in skipped_urls):
            continue
        if skipped & {c.lower() for c in categories}:
            continue
        if ADVERTISING.search(title):  # nur der Titel: aufgenommene Quellen gelten als geprüft
            continue
        summary = plain_text(body)
        if keywords and not any(k in f"{title} {summary}".lower() for k in keywords):
            continue
        items.append(
            Item(
                url=url,
                title=html.unescape(title),
                source=source["name"],
                kind=kind,
                published=published.isoformat(),
                lang=source.get("lang", ""),
                summary="" if kind == "video" else summary,
                thumbnail=thumbnail if thumbnail.startswith("https://") else "",
            )
        )
    return items


def fetch_source(client: httpx.Client, source: dict) -> list[Item]:
    try:
        response = client.get(feed_url(source))
        response.raise_for_status()
    except httpx.HTTPError as error:
        raise SourceUnavailable(f"{source['name']}: {error}") from error
    if source.get("scrape") == "articles":
        return parse_articles(response.text, source)
    links = None
    if source.get("episode_page"):
        try:
            page = client.get(source["episode_page"])
            page.raise_for_status()
            links = episode_links(page.text)
        except httpx.HTTPError:
            links = None  # ohne Archivseite greift die Vorlage episode_url
    return parse_feed(response.content, source, links)


def video_id(url: str) -> str | None:
    match = re.search(r"[?&]v=([\w-]{11})", url)
    return match.group(1) if match else None


def is_youtube_short(client: httpx.Client, url: str) -> bool:
    """Der Feed verlinkt Shorts meist schon als /shorts/ID. Sonst fragt die Funktion nach:
    YouTube antwortet auf /shorts/ID mit 200, wenn es ein Short ist, sonst mit 303."""
    if "/shorts/" in url:
        return True
    vid = video_id(url)
    if vid is None:
        return False
    try:
        response = client.get(f"https://www.youtube.com/shorts/{vid}", follow_redirects=False)
    except httpx.HTTPError:
        return False
    return response.status_code == 200


def is_reachable(client: httpx.Client, url: str) -> bool:
    try:
        response = client.get(url)
    except httpx.HTTPError:
        return False
    return response.status_code < 400
