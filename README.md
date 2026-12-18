# wcsnews

Ein täglicher Feed rund um West Coast Swing und eine Sammlung nicht-kommerzieller
Community-Seiten in Deutschland. Aufbau nach dem Vorbild von `explore-gh`: ein täglicher
Lauf in GitHub Actions speichert eine unveränderliche Ausgabe als JSON, daraus entsteht eine
statische Seite auf GitHub Pages mit Archiv und Atom-Feed.

## Was der Feed zeigt

| Abschnitt | Quelle | Automatisch? |
|---|---|---|
| News & Blogs | RSS-/Atom-Feeds aus `data/sources.toml`, dazu die Feeds der Community-Seiten | ja |
| Videos | YouTube-Kanäle (Feed ohne API-Schlüssel) | ja |
| Shorts & Reels | YouTube Shorts (der Lauf erkennt sie selbst), Reels von Hand aus `data/manual.toml` | Shorts ja, Reels nein |

**Instagram** lässt sich nicht verlässlich automatisch lesen. Wer ein gutes Reel sieht, trägt
es in `data/manual.toml` ein. Betreibt jemand einen RSS-Bridge für Instagram, genügt ein
Block in `sources.toml` mit dessen Adresse.

**Keine Werbung:** Quellen, die mit Rabattcodes, Partnerlinks, bezahlten Mitgliedschaften
oder Online-Kursen werben, nimmt das Projekt nicht auf. Zusätzlich fällt jeder einzelne
Beitrag weg, dessen Titel oder Beschreibung so etwas enthält (`ADVERTISING` in
`src/wcsnews/feeds.py`).

Ein Beitrag erscheint genau einmal: in der ersten Ausgabe, in der er neu ist und höchstens
sieben Tage alt. Je Quelle gibt es höchstens vier Beiträge am Tag.

## Community-Sammlung

`data/community.toml` listet die Seiten. Der Lauf prüft täglich, ob sie antworten, und
vermerkt auf der Seite, seit wann eine nicht mehr erreichbar ist.

## Termine

`data/calendars.toml` listet die Kalender. `wcsnews collect-events` liest sie täglich, die
Seite „Termine“ zeigt die nächsten 120 Tage.

- **Lokale Kalender** (WCS Stuttgart, WCS Hannover) gelten immer.
- **Sammelquellen** (FOMO.dance, Weekenders) füllen nur Lücken. Ihre Termine fallen weg,
  wenn sie im Umkreis von 25 km (einstellbar mit `covers_km`) um eine Stadt liegen, für die
  ein lokaler Kalender Termine führt.
- **Doppelte Termine** (gleiche Stadt, gleiche Tage, ein gemeinsames bezeichnendes Wort im
  Titel) erscheinen einmal. Es gewinnt der Kalender, der in `calendars.toml` weiter oben
  steht.
- Antwortet ein Kalender einmal nicht, bleiben seine alten Termine stehen.

Die Seite filtert nach Zeitraum (Standard 30 Tage), Stadt mit Umkreis, Art und Freitext.
Der Zustand steht in der Adresse, gefilterte Ansichten lassen sich also teilen
(`termine/#stadt=Hamburg&km=25&typ=party`). Die Karte lädt Kacheln von OpenStreetMap erst,
wenn man sie öffnet.

- **Arten:** `data/event-types.toml` legt die einheitlichen Arten fest, mit Definition, den
  Kategorien der Quellen und Stichwörtern im Titel. Kategorien aus dem Kalender zählen vor
  dem Titel.
- **Orte:** Die Stadt kommt aus dem letzten Teil der Ortsangabe. Ihre Koordinaten holt der
  Lauf einmalig bei Nominatim (OpenStreetMap) und speichert sie in `data/geocache.json`.
  Eine falsch platzierte Stadt korrigiert man dort von Hand.

## Quellen ergänzen

- Blog oder Newsletter mit Feed: Block `[[source]]` mit `kind = "news"` und `url`.
- YouTube-Kanal: `uv run wcsnews youtube-id @kanalname`, die Ausgabe als `youtube = "UC…"`
  eintragen.
- Community-Seite: Block `[[site]]` in `community.toml`.

## Lokal ausprobieren

```
uv sync
uv run wcsnews collect          # Ausgabe des Tages
uv run wcsnews check-community
uv run wcsnews site             # baut _site/, index.html im Browser öffnen
uv run pytest
```

## Veröffentlichen

Einmalig im Repo: *Settings → Pages → Source: GitHub Actions*. Danach läuft
`.github/workflows/daily.yml` täglich um 04:17 UTC und bei Änderungen an den Quellen.
