# Quellen nach Akteur speichern, je Akteur eine Datei

Bis Dezember 2026 lagen die Quellen in drei Listen, getrennt nach Verwendung: Feeds, Community-Seiten, Kalender. Wer
mehrfach vorkam, stand mehrfach da, und nur der gleich geschriebene Name hielt die Einträge zusammen. Jetzt hat jeder
Akteur eine Datei in `data/akteure/` mit allen seinen Adressen; ihr Name ist die Kennung, auf die Beiträge und Termine
verweisen.

## Erwogene Alternativen

- **Drei Listen mit gemeinsamer Kennung:** löst das Umbenennen, aber Name und Ort bleiben mehrfach gepflegt.
- **Eine Datei für alle Akteure:** gut zu überblicken. Der Automat müsste aber weiter Blöcke in fremden Text einfügen
  und herausschneiden, und gleichzeitige Pull Requests gerieten in Konflikt.

## Folgen

- Den Überblick gibt `wcsnews actors`, nicht mehr eine einzelne Datei.
- Der Automat schreibt eine Datei immer ganz neu. Bemerkungen gehören deshalb ins Feld `note`; Kommentare gehen verloren.
- Kennung und Kürzel einer Adresse ändern sich nie, auch wenn sie nicht mehr zum Namen passen.
