# FM02-B – SQLite-Datenmodell

## Technische Anforderungen

Python ab 3.11, SQLite ab 3.37.
SQLite STRICT-Tabellen, Fremdschlüssel und atomare Transaktionen.

Der Materialkern besitzt keinen fest eingebauten Produktivdatenbankpfad.
Eine Datenbank wird nur über einen ausdrücklich angegebenen Pfad geöffnet.

`initialize_database(path)` erstellt oder migriert eine Datenbank.
`open_database(path)` öffnet ausschließlich vorhandene Datenbanken
mit aktuellem, geprüftem Migrationsstand.

Fremde SQLite-Datenbanken werden nicht übernommen.

## Entitäten

| Tabelle | Verantwortung |
|---|---|
| schema_migrations | Versionen und SHA256-Prüfsummen |
| manufacturers | Hersteller |
| material_products | Materialprodukte |
| product_sources | Quellen und Herkunftsnachweise |
| product_properties | Eigenschaften mit Herkunft |
| batches | Materialchargen |
| roll_sequence | Permanenter Nummernzähler |
| spools | Physische Filamentrollen |
| printers | Drucker |
| nozzle_configs | Konkrete Düsenkonfigurationen |
| print_jobs | Druckaufträge |
| print_job_materials | Rollenzuordnung zum Druckauftrag |
| inventory_entries | Bestands- und Verbrauchshistorie |
| calibrations | Kalibrierungsstand je Rolle, Drucker und Düse |
| calibration_values | Kalibrierungsparameter und Herkunft |
| feeder_units | ACE oder andere Filamentzuführung |
| feeder_slots | Filamentslots |
| slot_assignments | Historische Slotbelegung |
| asn_profile_mappings | Profilzuordnung und Synchronisationsstatus |

## Bestandsberechnung

Massen werden als ganzzahlige Mikrogramm gespeichert.

`inventory_entries` enthält Eröffnungsbestand, Verbrauch
und Bestandskorrekturen. Die Buchungen sind unveränderlich.

`spool_balances` berechnet den aktuellen Bestand.
Ohne Eröffnungsbestand bleibt der Bestand NULL.

Seit Migration 005 enthält `selectable_spools` alle aktiven Rollen.

Ein unbekannter Bestand bleibt NULL und darf die manuelle
Rollenauswahl, ASN-Profilauswahl oder Slotzuordnung nicht verhindern.
Auch ein bekannter Nullbestand verhindert die aktive Auswahl nicht.

Gesamtgewicht, Taragewicht und Nenngewicht sind optional.
Das gemessene Nettogewicht ist nur bei bekanntem Gesamtgewicht
und bekannter Tara berechenbar. Eine neue Wägung ändert den
gebuchten Bestand nicht automatisch.

Eine Rolle wird ausschließlich manuell archiviert.
Ein rechnerischer Nullbestand löst keine Archivierung aus.
Die bestehende physische Slotzuordnung bleibt erhalten,
bis sie ausdrücklich beendet wird.

Archivierte Rollen können nicht reaktiviert werden.
Historisch bereits archivierte Rollen bleiben archiviert.

## Permanente Rollennummern

roll_serial ist unveränderlich.
roll_number wird daraus als F0001, F0002 usw. erzeugt.

Der Nummernzähler speichert die höchste reservierte Nummer.
Kleinere und bereits verwendete Nummern dürfen nicht erneut
vergeben werden.

Für die spätere Produktivmigration sind Nummernlücken möglich.
Nummernvergabe und Rollenerstellung müssen gemeinsam innerhalb
einer Schreibtransaktion durchgeführt werden.

Unbestätigte, zurückgerollte Transaktionen gelten noch nicht
als veröffentlichte Rollennummern.

## Materialeigenschaften

Herstellerangaben, Messungen und Recherchewerte werden über
Quellennachweise voneinander unterschieden.

Fehlende Dichte wird durch das Fehlen einer entsprechenden
Eigenschaft dargestellt, nicht durch einen erfundenen Wert.

Die Auswahl zwischen mehreren Quellen und die fachliche
Validierung der Materialparameter entstehen in FM02-C.

## Kalibrierungen

Eine Kalibrierung gehört genau einer physischen Rolle,
einem Drucker und einer Düsenkonfiguration.

Düsenkonfigurationen dürfen nicht nachträglich auf einen anderen
Drucker oder einen anderen Durchmesser umgestellt werden.

Neue Hardwarekonfigurationen erhalten neue Identitäten.

Es gibt höchstens eine aktuell bestätigte Kalibrierung je Scope.

Bestätigung, zulässige Parameterbereiche, Pflichtparameter,
Versionshistorie, Schutz bestätigter Parameter und die
Übernahme in Druckprofile werden in FM02-F implementiert.

Eine Schema-Referenz allein bedeutet noch keine Druckfreigabe.

## Druckaufträge und Verbrauch

Quellsystem und externe Auftrags-ID identifizieren einen
Druckauftrag eindeutig.

Quellsystem und Ereignis-ID identifizieren eine Buchung eindeutig.
Wiederholte Ereignisse lösen derzeit einen Constraint-Fehler aus.
Die fachliche idempotente Behandlung identischer Wiederholungen
entsteht in FM02-E.

Eine auftragsbezogene Verbrauchsbuchung muss dieselbe Rolle
referenzieren wie die zugehörige Materialzuordnung.

## ACE und ASN

Die Datenbank unterstützt mehrere Filamentzuführungen je Drucker
und mehrere Slots je Zuführung.

Ein Slot und eine physische Rolle können jeweils höchstens eine
offene Slotzuordnung besitzen.

Eine ASN-Profilzuordnung darf keine Kalibrierung eines anderen
Scopes referenzieren.

Die tatsächliche Schnittstellenkommunikation ist nicht Bestandteil
dieser Migration.

## Migrationen

001_initial.sql ist die erste versionierte Schema-Migration.

Die Migrationsdateien werden nach Veröffentlichung nicht verändert.
Korrekturen erfolgen über neue nummerierte SQL-Dateien.

Prüfsummen, SQLite application_id und user_version werden geprüft.
Ausstehende Migrationen laufen in einer gemeinsamen Transaktion.

SQL-Migrationen enthalten keine eigenen BEGIN-, COMMIT-,
ROLLBACK- oder externen Datenzugriffsbefehle.

## Noch nicht implementierte Geschäftslogik

FM02-B definiert das Schema und grundlegende Datenbankinvarianten.
Die Datenbank ist noch keine vollständige Anwendungs-API.

Die Lebenszyklen von Druckaufträgen, Produktbereinigung,
Parameterprüfung, Buchungsidempotenz,
Kalibrierungsfreigabe und Profilaktualisierung werden in den
nachfolgenden Arbeitspaketen ergänzt und getestet.

Keine Produktivdaten, keine Installation, keine Hardwarezugriffe.


## FM02-D1: Schema-Version 2

002_spool_weights.sql ergänzt das optionale Gesamtgewicht
gross_weight_ug und aktualisiert selectable_spools.

Migration 001 bleibt unverändert. Die Migration von einer
bestehenden Version-1-Datenbank wird automatisch getestet.

Die aktuelle Rollenverwaltung befindet sich in spools.py.
Weitere fachliche Einzelheiten sind in SPOOLS.md beschrieben.


## FM02-D2: Schema-Version 3

003_qr_labels.sql ergänzt die Tabelle qr_labels.

Damit können permanente Rollennummern vor der physischen
Rollenerfassung erzeugt werden.

Die Rollennummer ist zugleich der QR-Inhalt.

Eine Nummer ist frei, solange keine physische Rolle dieselbe
roll_serial besitzt. Die Rollenzuordnung bleibt eindeutig
und permanent.

Der Nummernzähler wird sowohl bei neuer direkter Rollenerfassung
als auch bei vorab erzeugten Etiketten erhöht.

Eine bereits reservierte freie Nummer kann auch dann zugeordnet
werden, wenn inzwischen höhere Nummern vergeben wurden.

Die Schema-Migrationen 001 und 002 bleiben unverändert.
Das aktuelle Schema umfasst 20 Tabellen und zwei Views.


## FM02-D3-B: Schema-Version 4

004_scoped_properties.sql ergaenzt die Tabelle
scoped_properties fuer chargen- und rollenspezifische
Materialeigenschaften mit Quellenangaben.

Genau ein Bezug zu Charge oder Rolle ist erforderlich.

Die bisherigen Produktdaten bleiben unveraendert.

Das Schema umfasst 21 Tabellen und zwei Views.
Die Migrationen 001 bis 003 bleiben unveraendert.

Die automatische Auswahl konkurrierender Parameter
wird in dieser Migration nicht festgelegt.


## FM03-FAST-B2-B: Schema-Version 5

005_manual_inventory.sql entfernt die automatische Archivierung,
erweitert die Auswahl auf sämtliche aktiven Rollen und verbietet
die Reaktivierung archivierter Rollen.

Die Migrationen 001 bis 004 bleiben unverändert.
Das Schema umfasst weiterhin 21 Tabellen und zwei Views.
