# FM02-D3-B – Chargen- und rollenspezifische Eigenschaften

Stand: 2026-12-11

## Fachliche Grundlage

Ein gemeinsamer Materialkatalog wird durch chargen- und
rollenspezifische Materialabweichungen ergaenzt.

Materialdaten werden nicht fuer jede physische Rolle kopiert.

Eine Charge kann eigene Angaben besitzen, die fuer alle
zugeordneten Rollen abgefragt werden koennen.

Eine physische Rolle kann eigene abweichende Angaben besitzen.

Unbekannte Werte bleiben unbekannt.

## Technische Umsetzung

Die Tabelle scoped_properties speichert Eigenschaften
entweder einer Charge oder einer einzelnen Rolle.

Genau einer der beiden Fremdschluessel muss gesetzt sein.

Die Eigenschaften besitzen einen kanonischen Schluessel,
einen numerischen oder textlichen Wert, eine optionale Einheit
und Angaben zur Herkunft.

Quellenarten:

- manufacturer
- label
- measurement
- research
- manual
- import

Mehrere Eigenschaften werden innerhalb eines Aufrufs
atomar erfasst.

Widerspruechliche Quellen bleiben getrennt.

Die allgemeinen Produktdaten werden durch diese Erfassung
nicht ueberschrieben.

## API

ScopedProperties:

- add_batch_properties
- add_spool_properties
- list_batch_properties
- list_spool_properties
- candidates_for_spool

candidates_for_spool liefert drei getrennte Gruppen:

- product
- batch
- spool

Die Reihenfolge der Gruppen definiert keine Prioritaet.

Die Daten werden nicht als fertiges Druckprofil ausgegeben.

Eine spaetere Korrektur- und Bearbeitungsoberflaeche sowie
die verbindliche Aufloesung widerspruechlicher Quellen
sind noch nicht Bestandteil dieses Pakets.

## Abgrenzung zur Kalibrierung

Eine Materialeigenschaft ist keine automatisch bestaetigte
Kalibrierung.

Die bereits festgelegte grundsaetzliche Prioritaet bleibt:

1. Bestaetigte Kalibrierungswerte
2. Herstellerangaben
3. Geeignete ASN-Standardwerte

Die genauere Behandlung widerspruechlicher Angaben zwischen
Produkt, Charge und Rolle wird nicht ohne fachliche
Festlegung vorweggenommen.

## Abgrenzung zum Bestand

Der vorhandene Mechanismus zur automatischen Archivierung
bei rechnerischem Nullbestand bleibt unveraendert.

Die bisherige Voraussetzung eines bekannten Eroeffnungsbestands
fuer Verbrauchsbuchungen bleibt ebenfalls unveraendert.

Beide Punkte muessen im Rahmen von FM02-E mit den aktuellen
Fachentscheidungen abgeglichen werden.

## Migration

Schema-Version 4 fuehrt scoped_properties ein.

Migrationen 001, 002 und 003 bleiben unveraendert.

Bestehende Materialprodukte, Chargen, Rollen, Etiketten,
Quellen und Bestandsbuchungen werden nicht umgeschrieben.

Das Schema umfasst 21 Tabellen und zwei Views.
