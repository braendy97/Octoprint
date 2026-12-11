# FM02-D1 – Physische Filamentrollen

Stand: 2026-12-11

## Rollenidentität

Eine physische Rolle erhält eine dauerhafte Rollennummer.

Die Nummer wird innerhalb derselben Schreibtransaktion vergeben,
in der die Rolle und ein gegebenenfalls bekannter Eröffnungsbestand
gespeichert werden.

Erfolgreich vergebene Nummern werden nicht wiederverwendet.
Archivierte Rollen werden nicht gelöscht.

Seit FM02-D2 können vorab erzeugte freie QR-Etiketten einer
neuen physischen Rolle zugeordnet werden.

Die Nummer kann vor der Rollenerfassung bereits dauerhaft
reserviert sein. Ohne vorhandenes Etikett erfolgt weiterhin
eine direkte Nummernvergabe innerhalb der Registrierung.

Ein Nachdruck verändert weder die Rollennummer noch die
bestehende Zuordnung. Einzelheiten stehen in LABELS.md.

## Material und Charge

Jede Rolle verweist auf ein Materialprodukt des gemeinsamen
Materialkatalogs.

Chargennummern sind optional. Mehrere Rollen desselben Produkts
können dieselbe Charge verwenden.

Identische Chargencodes verschiedener Produkte werden nicht
versehentlich zusammengeführt.

Chargen- und rollenspezifische Materialabweichungen werden
im weiteren FM02-D-Umfang ergänzt.

## Gewicht

Alle Gewichtsfelder sind optional:

- Nenngewicht des Filaments
- Gewogenes Gesamtgewicht einschließlich Spule
- Taragewicht der leeren Spule
- Eröffnungsbestand

Unbekannte Werte werden als NULL gespeichert.

Ist nur das Nenngewicht bekannt, wird daraus nicht automatisch
ein angeblich bekannter Restbestand erzeugt.

Eine bekannte Tara wird vom Gesamtgewicht abgezogen.
Ein ausdrücklich angegebener Eröffnungsbestand kann alternativ
als Schätzwert gespeichert werden.

Der Schätzcharakter wird in der Bestandsbuchung vermerkt.

Bei einer erneuten Wägung wird das zuletzt gemessene Gesamtgewicht
aktualisiert. Eine bekannte Tara bleibt erhalten, wenn keine neue
Tara angegeben wird.

Eine Wägung führt noch nicht automatisch zu einer Bestandskorrektur.
Die manuelle Bestandskorrektur ist über RollService verfügbar.

## Auswahl

Aktive Rollen sind mit positivem, unbekanntem oder exakt
null Restbestand auswählbar.

Nur archivierte Rollen sind nicht mehr für die aktive
Auswahl verfügbar.

Die Auswahl sagt nichts über eine tatsächlich ausreichende
Restmenge für einen konkreten Druck aus.

Es werden keine Druckaufträge abgefangen oder gesperrt.

## Geschäftslogik

SpoolRegistry stellt folgende Operationen bereit:

- register
- get_spool
- get_by_roll_number
- list_spools
- list_selectable_spools
- list_batches
- update_metadata
- record_weighing
- archive

update_metadata ersetzt die ausdrücklich übergebenen optionalen
Metadaten. None löscht das betreffende optionale Feld.

Die allgemeine Bearbeitung ändert weder die Rollennummer noch
die Produktidentität.

Eine manuelle Archivierung ist auch bei unbekanntem Bestand
möglich.

Archivierung erfolgt ausschließlich nach manueller Bestätigung.
Archivierte Rollen werden nicht reaktiviert.
Manuelle Bestandskorrekturen sind als Journalbuchung verfügbar.

## Technische Grenzen

- Keine Produktivdatenbank geöffnet oder migriert.
- Keine Verbindung zu einem Drucker.
- Keine Änderung am bestehenden OctoPrint-Plugin.
- Keine Änderung an Anycubic Slicer Next.
- Keine Änderung an Home Assistant.
- Keine zusätzlichen Python-Abhängigkeiten.

Schema-Version 2 verwendet die bestehende Migrationsengine.
Die veröffentlichte Migration 001 wird nicht geändert.


## FM02-D2

Schema-Version 3 ergänzt den permanenten QR-Etikettenvorrat.

SpoolRegistry.register akzeptiert eine optionale vorhandene
Rollennummer. Die Zuordnung ist nur bei freien Etiketten möglich.


## FM02-D3-B

Chargen- und rollenspezifische Materialeigenschaften
werden in scoped_properties getrennt gespeichert.

Die gemeinsame Abfrage ist ueber ScopedProperties moeglich.

Eine automatische Parameterpriorisierung wird dadurch
noch nicht festgelegt. Siehe SCOPED_PROPERTIES.md.


## FM03-FAST-B2-B

Migration 005 ersetzt die automatische Archivierung durch die
ausschließlich manuelle Archivierung.

Ein unbekannter Bestand kann erstmals gesetzt werden.
Ein bekannter Bestand wird über eine Korrekturbuchung angepasst.
Unveränderte Bestände erzeugen keine zusätzliche Buchung.

Die bestehende Rollenidentität und alle Buchungen bleiben erhalten.
