"""Beschreibungen für Funde der Community-Sammlung.

Der Werbetext einer Website („Entdecke unsere Events!“) taugt nicht als Beschreibung. Darum sammelt dieses Modul Belege:
  Seiten     Startseite und „Über uns“
  Tanzende   die Stellen um den Namen in den Ankündigungen, der Steckbrief auf sugarpush.dance, die eigene Website
Das Sprachmodell schreibt daraus ein bis zwei Sätze und zitiert die Belege wörtlich. Der Code prüft die Zitate.
Gelingt das nicht, bleibt die alte Beschreibung, und die Karte sagt es.
"""

import re
from collections.abc import Callable
from dataclasses import replace

import httpx

from .candidates import Candidate, ReviewerUnavailable, is_person
from .discover import SUGARPUSH, host_of, pro_text, read_page

ABOUT = re.compile(r"über[ -]?uns|ueber[-_]?uns|\babout\b|der verein|\bverein\b|wer wir sind", re.IGNORECASE)
HOME_TEXT, ABOUT_TEXT, AROUND_NAME = 5000, 3000, 700  # Zeichen
MIN_LENGTH, MAX_LENGTH = 40, 260
SALES = re.compile(r"!|https?://|\b(entdecke|erlebe|tauche ein|komm vorbei|sei dabei|jetzt anmelden)\b", re.IGNORECASE)
Writer = Callable[[Candidate, list[str]], tuple[str, list[str]]]  # (Beschreibung, wörtliche Belege), siehe Copilot.describe


def material(client: httpx.Client, c: Candidate) -> list[str]:
    """Texte, aus denen sich der Fund beschreiben lässt."""
    texts = []
    if is_person(c):
        for url in c.sources[:5]:
            if url.startswith(f"{SUGARPUSH}/"):
                texts.append(pro_text(client, url))
                continue
            page = read_page(client, url)
            spots = [m.start() for m in re.finditer(re.escape(c.name), page.text)] if page else []
            end = 0
            for spot in spots:  # überlappende Stellen nur einmal
                if spot >= end and len(texts) < 8:
                    start, end = max(end, spot - AROUND_NAME), spot + AROUND_NAME
                    texts.append(page.text[start:end])
    if c.url and host_of(c.url) not in {"instagram.com", "youtube.com"} and (page := read_page(client, c.url)):
        texts.append(page.text[:HOME_TEXT])
        about = next((u for u, label in page.links if host_of(u) == host_of(page.url) and u.rstrip("/") != page.url.rstrip("/")
                      and ABOUT.search(f"{label} {u}")), None)
        if about and (more := read_page(client, about)):
            texts.append(more.text[:ABOUT_TEXT])
    return [t for t in texts if t.strip()]


def usable(text: str, quotes: list[str], texts: list[str]) -> bool:
    """Länge und Ton stimmen, und jeder Beleg steht wörtlich in den Texten."""
    def flat(value: str) -> str:
        return re.sub(r"\W+", " ", value).strip().lower()

    source = f" {flat(' '.join(texts))} "
    proofs = [flat(q) for q in quotes]
    return MIN_LENGTH <= len(text) <= MAX_LENGTH and not SALES.search(text) and bool(proofs) and all(p and p in source for p in proofs)


def describe(client: httpx.Client, writer: Writer, c: Candidate) -> Candidate:
    """Der Fund mit neuer Beschreibung, oder mit der alten und einem Hinweis auf der Karte."""
    if c.kind != "community":  # Kanäle, Blogs und Kalender zeigt die Website ohne Beschreibung
        return c
    texts, problem = material(client, c), "keine lesbaren Texte gefunden"
    if texts:
        try:
            text, quotes = writer(c, texts)
            if usable(text, quotes, texts):
                return replace(c, description=text)
            problem = "der Vorschlag des Sprachmodells war nicht belegt oder klang nach Werbung"
        except ReviewerUnavailable:
            problem = "das Sprachmodell antwortete nicht"
    return replace(c, facts={**c.facts, "Beschreibung": f"bitte prüfen, {problem}"})
