# wcsnews

Ein fortlaufender Feed rund um West Coast Swing, eine Terminübersicht und eine Sammlung
Community-Seiten aus Deutschland, Österreich und der deutschsprachigen Schweiz. Ein täglicher Lauf in GitHub Actions
hängt neue Beiträge an `data/items.json` an. Daraus entsteht eine statische Seite auf GitHub
Pages mit Atom-Feed.

## Was der Feed zeigt

| Abschnitt | Quelle | Automatisch? |
|---|---|---|
| News & Blogs | RSS-/Atom-Feeds der Akteure (`data/akteure/`) | ja |
| Videos | YouTube-Kanäle (Feed ohne API-Schlüssel) | ja |
| Shorts & Reels | YouTube Shorts (der Lauf erkennt sie selbst), Reels von Hand aus `data/manual.toml` | Shorts ja, Reels nein |

**Instagram** lässt sich nicht verlässlich automatisch lesen. Wer ein gutes Reel sieht, trägt
es in `data/manual.toml` ein. Betreibt jemand einen RSS-Bridge für Instagram, genügt ein
`[[address]]`-Block mit dessen Adresse beim Akteur.

**Keine Werbebanner:** Seiten und Kanäle, die Werbebanner zeigen oder vor allem Rabattcodes,
Partnerlinks, Mitgliedschaften und Kurse bewerben, nimmt das Projekt nicht auf. Wer nebenbei
auf eigene Angebote hinweist, aber vor allem inhaltlich etwas bietet, ist willkommen. Das gilt
bei Blogs und Kanälen auch für Tanzschulen: Es ist ein Geben und Nehmen zwischen Tanzschulen und Tanzenden. Die
Prüfung findet bei der Aufnahme einer Quelle statt. Danach fällt nur noch ein Beitrag weg,
dessen Titel selbst Werbung ist, etwa „20 % Rabatt“ (`ADVERTISING` in `src/wcsnews/feeds.py`).
Die Beschreibung prüft der Lauf nicht.

**Community-Sammlung:** Willkommen sind nicht kommerzielle Gruppen, die sich West Coast Swing widmen, und Vereine, die
ihn anbieten, auch neben anderen Tänzen (etwa ein Rock'n'Roll-Club). Kommerzielle Tanzschulen kommen nicht in die Sammlung,
auch wenn sie nur West Coast Swing unterrichten, ebenso Bildungsträger (Volkshochschulen) und kommerzielle Festivals. Ihre
WCS-Termine erscheinen weiter unter „Termine“.

Jeder Beitrag kommt genau einmal in den Feed, beim ersten Lauf, der ihn findet. Ältere
Beiträge als 365 Tage nimmt der Lauf nicht mehr auf, damit eine neue Quelle nicht ihre ganze
Geschichte mitbringt. Die Seiten zeigen alle Beiträge des letzten Jahres, nach Monaten gegliedert: Videos auf der Startseite, Blogs & News unter `blogs/`. Wird die Adresse eines Akteurs entfernt, verschwinden auch ihre Beiträge
von der Seite.

## Community-Sammlung

In der Sammlung stehen die Akteure mit `listed = true`. Der Lauf prüft bei jedem Durchgang, ob ihre Seiten antworten, und
vermerkt in `data/status.json`, welche seit wann nicht antworten, und meldet sie als Warnung im Lauf. Auf der Website erscheint davon nichts.

Unter jeder Beschreibung verlinkt die Sammlung die übrigen Adressen des Akteurs: YouTube, Blog, Feed, Podcast und
iCal-Kalender. Schnittstellen, die nur Programme lesen (`fomo`, `weekenders`), lässt sie weg.

## Termine

Kalender sind Adressen der Akteure. `wcsnews collect-events` liest sie bei jedem Durchgang, die
Seite „Termine“ zeigt die nächsten 120 Tage. Kurse zeigt sie nicht (`exclude = true` in `data/event-types.toml`).

- **Lokale Kalender** (WCS Stuttgart, WCS Hannover) gelten immer.
- **Sammelquellen** (FOMO.dance, Weekenders) füllen nur Lücken. Ihre Termine fallen weg,
  wenn sie im Umkreis von 25 km (einstellbar mit `covers_km`) um eine Stadt liegen, für die
  ein lokaler Kalender Termine führt.
  Sie gelten für Deutschland, Österreich und die deutschsprachige Schweiz (`countries` und
  `exclude_cities` am Kalender; französisch- und italienischsprachige Orte sind ausgenommen).
- **Doppelte Termine** (gleiche Stadt, gleiche Tage, ein gemeinsames bezeichnendes Wort im
  Titel) erscheinen einmal. Lokale Kalender gewinnen gegen Sammelquellen, sonst der mit
  dem kleineren `rank`.
- Antwortet ein Kalender einmal nicht, bleiben seine alten Termine stehen.
- **Von Hand:** Steht ein Termin in keinem Kalender, kommt er in `data/termine.ics`, ein `VEVENT` je Termin, vor
  `END:VCALENDAR`. Er erscheint immer, gewinnt gegen Doppelte und verdrängt keine anderen Termine der Gegend.
  Einträge aus heruntergeladenen `.ics`-Dateien lassen sich hineinkopieren.

  ```
  BEGIN:VEVENT
  SUMMARY:Beispiel-Weekender
  DTSTART;VALUE=DATE:20270122
  DTEND;VALUE=DATE:20270125
  LOCATION:Tanzsaal\, Beispielstraße 1\, 01156 Dresden
  URL:https://www.example.org/
  CATEGORIES:festival
  END:VEVENT
  ```

  Bei ganztägigen Terminen ist `DTEND` der Tag danach. Mit Uhrzeit: `DTSTART:20270122T200000` (deutsche Zeit).
  `CATEGORIES` (party, workshop, festival, stammtisch) und `DTEND` sind freiwillig. `uv run wcsnews check-data`
  prüft die Datei. Vergangene Termine stören nicht und dürfen stehen bleiben.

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

## Akteure

Wer etwas veröffentlicht, ob Person, Paar oder Gruppe, hat eine Datei in `data/akteure/`. Darin stehen alle seine
Adressen. Der Dateiname ist die Kennung. `uv run wcsnews actors` listet alle auf, `uv run wcsnews actors wcs-linz` zeigt
alles über einen: Adressen, seit wann sie stumm sind, was abgelehnt und was behalten wurde. `uv run wcsnews check-data` prüft sie.

```toml
name = "WCS Linz"
listed = true                # erscheint in der Sammlung; ohne dieses Feld liefert er nur Beiträge oder Termine
region = "Linz"
kind = "community"           # community, club, dancer, event, info
description = "Stammtisch an jedem Mittwoch."
note = "Interne Bemerkung"   # freiwillig

[[address]]
key = "seite"
type = "page"
url = "https://wcs-linz.example/"

[[address]]
key = "youtube"
type = "youtube"
youtube = "UC…"
lang = "de"
```

**Kennung und `key` nie ändern:** Beiträge und Termine verweisen darauf. Name und Adresse dürfen sich ändern. Bemerkungen
gehören in `note`, denn der Automat schreibt die Datei bei Änderungen neu und verwirft Kommentare.

Pflicht sind der Name und eine Adresse. Mit `listed = true` kommen Ort, Art, Beschreibung und eine Seite oder ein Profil
dazu, ein lokaler Kalender braucht ebenfalls einen Ort.

| `type` | Pflicht | Freiwillig |
|---|---|---|
| `page`, `profile` | `url`; die Sammlung verlinkt die erste Seite, sonst das erste Profil | |
| `feed` | `url`, `kind` (`news`, `podcast`, `video`, `reel`) | `lang`, Filter, `scrape`, `episode_page`, `episode_url` |
| `youtube` | `youtube`: die Kanal-ID, `uv run wcsnews youtube-id @kanalname` findet sie | `lang`, Filter |
| `calendar` | `url`, `role` (`local`, `fallback`), `format` (`ical`, `fomo`, `weekenders`) | `rank`, `event_url`, `covers_km`, `countries`, `exclude_cities` |

- **Filter:** `keywords` behält nur Beiträge mit einem dieser Wörter in Titel oder Text. `skip_categories` und `skip_urls`
  lassen Beiträge dieser Kategorien oder mit diesen Stücken in der Adresse weg.
- **`scrape = "articles"`:** Die Seite hat keinen Feed; der Lauf liest die `<article>`-Blöcke unter `url`.
- **`episode_page`, `episode_url`:** für Podcasts, deren Folgen keinen Link haben: die Archivseite eines Verzeichnisses und
  eine Vorlage mit `{guid}`.
- **`event_url`:** wohin ein Termin ohne eigene Adresse verlinkt, mit `{uid}`.

Warum wir so speichern, steht in [ADR 1](docs/adr/0001-quellen-nach-akteur-speichern.md), die Begriffe in [CONTEXT.md](CONTEXT.md).

## Neue Quellen vorschlagen und aufnehmen

Neue Quellen laufen über Issues, nicht über Handarbeit in den TOML-Dateien. Passt ein Fund nach Name oder Domain zu einem
bekannten Akteur, nennt ihn die Karte unter „Gehört zu“ (ein Allerweltsname wie „WCS Festival“ zählt nur bei gleicher Schreibweise oder gleichem Ort), und `ok` ergänzt nur dessen Adresse. Was Sie bei ihm früher abgelehnt haben, steht unter „Schon abgelehnt“. Stimmt die Zuordnung nicht,
genügt ein Kommentar („gehört zu WCS Linz“, „eigener Eintrag“). Der Ablauf:

1. **Vorschlag:** Ein Fund wird als Issue mit Etikett `kandidat` angelegt, mit Karte (Art, Adresse, Ort,
   Beispieltitel) und dem fertigen Eintrag. Von Hand geht das unter *Actions → Kandidaten → Run workflow*
   oder mit `uv run wcsnews propose …`. Höchstens 5 Funde warten gleichzeitig (offene Issues zuerst gezählt, dann offene PRs; `uv run wcsnews slots` nennt die freien Plätze). Ist kein Platz frei, sucht der Automat gar nicht erst nach neuen Quellen; Schon-Bekanntes
   und Abgelehntes schlägt der Lauf nicht vor.
2. **Antwort im Issue** (nur vom Inhaber des Repos):
   - `ok` legt einen Pull Request mit dem Eintrag an. Gemergt wird von Hand; das Merge schließt das Issue.
   - `nein` oder `nein, weil …` trägt den Fund in `data/rejected.toml` ein und schließt das Issue.
   - Das Issue ohne Kommentar schließen wirkt wie `nein` ohne Grund.
   - Ein Slogan gehört nicht in den Namen. Ergeben dessen erste Wörter die Domain, kürzt der Entdecker ihn dort und nennt
     auf der Karte den vollen Wortlaut. Andere Namen über 40 Zeichen lässt er stehen und bittet um Prüfung. Korrigieren
     Sie den Namen vor dem `ok`, denn aus ihm entsteht die Kennung.
   - Mehrere Profile oder eine Website dazu nennen Sie einfach alle im Kommentar; jede wird eine eigene Adresse. Übersieht
     der Automat eine, sagt er es in der Antwort.
   - Anderer Text ist ein Änderungswunsch („Ort ist Linz“, „nimm den Feed“). Copilot übersetzt ihn in
     Feldänderungen, der Code prüft sie (https, gültige Werte, nicht schon bekannt) und schreibt die Karte um.
     Neue Adressen ruft er vorher ab: Ein Kalender muss iCal sein, ein Feed lesbar. Auf Fragen antwortet er mit dem,
     was er weiß: welche Termine schon erscheinen und ob die Startseite Kalender, Feed oder YouTube verlinkt. Ist Copilot nicht erreichbar,
     bittet er, es später noch einmal zu versuchen.
3. **Prüfer** (`wcsnews propose --review`, im Workflow „review“): Stufe 1 liest die letzten 20 Beiträge und rechnet den
   Anteil mit Werbung aus (dieselbe Erkennung wie im Feed, auch in Beschreibungen), prüft die Blocklist
   (`data/blocklist.toml`), Aktivität (ein Beitrag im letzten Jahr) und einen Beleg für den DACH-Raum (Ort,
   Landesname, deutsche Sprache). Unter 10 % Werbung mit DACH-Beleg: Issue. Über 40 %, Blocklist oder inaktiv:
   gleich in `rejected.toml`, ohne Issue. Dazwischen und bei fehlendem Beleg entscheidet Copilot (Stufe 2) mit
   der Werberegel dieses Projekts; das Issue trägt dann den Hinweis „Grenzfall: …“. Ist Copilot nicht erreichbar,
   wartet der Fund bis zum nächsten Lauf, er kommt nie ungeprüft durch. Bietet eine Community-Seite Kurse,
   Preise oder Tickets an, entscheidet immer Copilot; es liest dafür den Anfang der Startseite und die Rechtsform im Impressum.
   Blieb ein Kommentar unbeantwortet, etwa nach einem gescheiterten Lauf, holt ihn der nächste Lauf von *Kandidaten*
   oder *Entdecker* nach.
   Besteht ein Community-Fund, schreibt Copilot die Beschreibung, aus Startseite, „Über uns“ und bei Tanzenden aus den
   Ankündigungen (`src/wcsnews/describing.py`, Stilregeln in `DESCRIPTION_STYLE`). Es muss jede Aussage wörtlich belegen; fehlt
   der Beleg oder klingt der Text nach Werbung, bleibt die alte Beschreibung, und die Karte bittet um Prüfung.
4. **Zurückholen:** Wer einen abgelehnten Fund doch will, löscht seinen Block in `data/rejected.toml`.

Einmalig nötig: *Settings → Actions → General → Workflow permissions → Allow GitHub Actions to create and
approve pull requests*. `uv run wcsnews check-data` prüft alle Quelldateien.

### Der Entdecker

`.github/workflows/discover.yml` läuft dienstags und freitags früh, oft mit Verspätung (und auf Knopfdruck), und sucht neue Quellen, ohne Zugangsschlüssel:

1. **Lücken:** Veranstalter aus den Terminen in Städten ohne Community-Eintrag, dann eine Websuche („West Coast Swing“ + Stadt).
2. **Graph:** Links auf den Seiten der Community-Sammlung, vor allem YouTube-Kanäle und Seiten, die nach West Coast Swing aussehen.
3. **Verzeichnisse:** die übrigen Veranstalter aus den Terminen (FOMO.dance, Weekenders, lokale Kalender).
   Heißt eine Seite wie ihr eigenes Festival oder mehrtägiges Event, gilt sie als Festival. Listet sie verschiedene Festivals aus
   mehreren Städten oder Termine aus mindestens drei Städten, von denen keine überwiegt, gilt sie als Kalender. Ein Kalender ist
   überregional, außer er nennt selbst genau eine Gegend oder trägt eine Stadt im Namen.
4. **Suche:** YouTube-Kanäle und allgemeine Websuche. Die Websuche ist die schwächste Quelle (Bing-Webseite, ohne Schlüssel); nur Treffer, die nach West Coast Swing aussehen, kommen weiter.
5. **Tanzende:** Copilot liest Namen aus den Titeln der Termine und von den Team-Seiten der Gruppen und Vereine in der
   Sammlung, nur von Personen, die dort öffentlich als Lehrkraft, DJ oder Judge angekündigt sind. Dazu kommen die Profis mit Heimat im DACH-Raum
   aus dem Verzeichnis von [sugarpush.dance](https://sugarpush.dance/de/pros/), einem Community-Projekt ohne Werbung. Das Profil sucht der Lauf
   in den Links dieser Seiten, in den Quellen des Steckbriefs, auf den Staff-Seiten der Festivals und auf YouTube (genau dieser Name, Videos zu West Coast Swing). Steht der Name dort nur
   neben dem Link, nennt die Karte das Profil als „möglich“. Findet er keines sicher, legt
   er das Issue trotzdem an, mit einem Suchlink; Sie nennen das Profil im Kommentar („Profil ist https://…“). Ob es
   die richtige Person ist und ob sie im DACH-Raum tanzt, sehen Sie selbst nach. Wer schon in der Sammlung steht oder abgelehnt ist, kommt nicht wieder.

6. **Medien:** Podcasts aus dem Apple-Verzeichnis; Blogs mit dem Schlagwort West Coast Swing auf WordPress.com und aus der
   Websuche, sofern mindestens die Hälfte der Beiträge davon handelt; Microblogs auf Mastodon und Bluesky. Dort zählen
   nur Konten, die sich selbst nach dem Tanz benennen („Westiefeld“) und erkennbar aus dem DACH-Raum schreiben, keine Privatleute, die ihn nebenbei
   erwähnen. Wer sein Konto für Suchmaschinen oder Unangemeldete sperrt, bleibt draußen.

Von den fünf Plätzen sind zwei für Tanzende und YouTube-Kanäle reserviert, einer für Medien und zwei für Seiten.
Tanzende ohne Profil kommen zuletzt. Ihre Karten zählen zu den fünf, belegen aber keinen der zwei reservierten Plätze; eine
neue entsteht erst, wenn keine mehr offen ist. Der Platz für sie geht von den Seiten ab.

Jeder Fund geht durch den Prüfer und wird, wenn er besteht, ein Issue. Schickt ein Server statt der Seite seine Bot-Abwehr
(„One moment, please…“), umgeht der Lauf sie nicht: Die Karte sagt dann, dass die Seite nicht lesbar war, und nennt Termine
aus den Kalendern. Einen Feed schlägt er nur vor, wenn er im letzten Jahr benutzt wurde und mindestens zur Hälfte von
West Coast Swing handelt. Der Lauf sucht nur, wenn Platz ist
(`uv run wcsnews slots`), und prüft höchstens 5 Funde je freiem Platz, insgesamt höchstens 30. Das Protokoll
nennt am Ende, wie viele er geprüft, vorgeschlagen, abgelehnt und zurückgestellt hat; nach den ersten Läufen lassen
sich `CHECKS_PER_SLOT` und `MAX_CHECKS` in `candidates.py` danach einstellen. Soziale Netze und Ticketdienste
(`skip_hosts` in `data/blocklist.toml`) schlägt er nie vor. `uv run wcsnews discover --dry-run` zeigt ohne Folgen,
was er fände.

### Der Aufräumer

`.github/workflows/cleanup.yml` läuft mittwochs früh (und auf Knopfdruck) und schlägt Adressen zum Entfernen vor, je
Adresse ein Pull Request, höchstens 3 gleichzeitig und je Akteur nur einer. Gründe: seit 30 Tagen nicht erreichbar, seit einem Jahr kein
Beitrag, über 40 % Werbung in den letzten 20 Beiträgen, Kalender ohne kommende Termine.

- **Merge** entfernt die Adresse und ihre Beiträge, die übrigen bleiben. Ohne Seite und Profil verlässt der Akteur die
  Sammlung, ohne jede Adresse wird er gelöscht. Der Pull Request nennt die Folge.
- **Schließen ohne Merge** behält die Adresse. Der Automat vermerkt den Tag als `kept` an der Adresse und fragt frühestens
  nach 180 Tagen wieder. Wer früher gefragt werden will, löscht das Feld.

Antwortet eine Quelle nur vorübergehend nicht, geschieht nichts. Seit wann sie stumm ist, vermerkt der tägliche Lauf
in `data/status.json`. `uv run wcsnews cleanup --dry-run` zeigt ohne Folgen, was auffällt.

## Lokal ausprobieren

```
uv sync
uv run wcsnews collect          # neue Beiträge an den Feed anhängen
uv run wcsnews check-community
uv run wcsnews site             # baut _site/, index.html im Browser öffnen
uv run wcsnews actors           # alle Akteure auf einen Blick
uv run pytest
```

## Veröffentlichen

Einmalig im Repo: *Settings → Pages → Source: GitHub Actions*. Danach läuft
`.github/workflows/daily.yml` viermal täglich (01:17, 07:17, 13:17 und 19:17 UTC, im Winter 2, 8, 14
und 20 Uhr deutscher Zeit) und bei Änderungen an den Quellen.
