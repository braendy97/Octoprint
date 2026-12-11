# FM02-D2 – Permanente QR-Etiketten

Stand: 2026-12-11

## Verbindliche Fachregeln

Der QR-Code enthält die permanente Rollennummer, zum Beispiel
F0001. Eine zweite, separate QR-Identität wird nicht benötigt.

Bereits erzeugte Nummern werden als freie Etiketten verwaltet,
solange noch keine physische Rolle zugeordnet ist.

Es gibt keine separate Unterscheidung zwischen reservierten
und gedruckten Etiketten.

Ein bestehendes Etikett kann jederzeit nachgedruckt werden.
Beim Nachdruck wird keine neue Rollennummer vergeben.

Archivierte Nummern bleiben permanent vergeben.

## Ablauf

1. Gewünschte Etikettenanzahl angeben.
2. Permanente freie Nummern in einer Transaktion erzeugen.
3. Nummernliste für die Druckvorlage exportieren.
4. Ein Etikett auf eine physische Rolle kleben.
5. Rollennummer scannen und vorhandene Rolle aufrufen oder
   eine neue Rolle dieser freien Nummer zuordnen.

Freie Nummern können in beliebiger Reihenfolge verwendet werden.

## Geschäftslogik

LabelRegistry:

- reserve(count): freie permanente Nummern erzeugen
- get_label(number): Nummer und aktuellen Zuordnungsstatus lesen
- list_labels(status=None): alle oder gefilterte Etiketten anzeigen
- list_free_labels(): freie Nummern anzeigen
- export_numbers(numbers): bestehende Nummern zum Druck exportieren
- export_free_numbers(): freien Vorrat zum Druck exportieren

SpoolRegistry.register(..., roll_number="F0001") verbindet eine
neue physische Rolle mit einem bereits vorhandenen freien Etikett.

Ohne ausdrücklich angegebene Rollennummer wird eine neue
permanente Nummer vergeben und zugleich als Etikett registriert.

Die Statuswerte free, active und archived werden aus der
tatsächlichen Zuordnung abgeleitet. Es gibt keinen zusätzlichen
Druckstatus.

Eine neue Etikettenserie ist technisch auf 1000 Nummern pro
Aufruf begrenzt. Weitere Serien können unmittelbar folgen.

## Migration

003_qr_labels.sql übernimmt bestehende Rollenidentitäten.
Alte Lücken werden nicht erneut vergeben.

Die höchste vergebene oder reservierte Nummer wird weiterhin
über roll_sequence verwaltet.

Die Migrationen 001 und 002 bleiben unverändert.

## Nicht Bestandteil dieses Moduls

- QR-Bildgenerierung
- Druckvorlagen und Etikettenformate
- Kamerazugriff und QR-Scanner-Oberfläche
- Hardware- oder Druckerzugriffe

Die erzeugten Nummern können direkt in einen Chat kopiert und
dort mit Etikettentyp und verfügbaren Positionen für die
Erstellung einer Druckvorlage verwendet werden.
