# Filamentverwaltung – druckerunabhängiger Materialkern

## Projektstatus

FM02-A: Architektur und grundlegende Datenverträge.

Der Materialkern wird im bestehenden Repository braendy97/Octoprint
entwickelt. Die vorhandene OctoPrint-Software bleibt unverändert.

Keine Produktivinstallation und keine Produktivmigration in FM02.

## Architektur

Zielplattform ist eine eigenständige Home-Assistant-App.
Der Materialkern selbst ist von Home Assistant, OctoPrint, Cura,
Anycubic Slicer Next und konkreter Druckerhardware unabhängig.

Python: mindestens 3.11.
Der Materialkern benötigt zunächst ausschließlich die Standardbibliothek.
SQLite ist die vorgesehene persistente Datenbank.
Tests werden lokal mit unittest und temporären Testdaten ausgeführt.

## Modulgrenzen

| Modul | Verantwortung | Arbeitspaket |
|---|---|---|
| contracts.py | Gemeinsame fachliche Werttypen | FM02-A |
| database.py | SQLite-Verbindungen und Transaktionen | FM02-B |
| migrations/ | Versionierte Datenbankschema-Änderungen | FM02-B |
| products.py | Hersteller, Produkte und Herkunftsnachweise | FM02-C |
| spools.py | Rollen, Chargen, Nummern und Archivierung | FM02-D |
| inventory.py | Verbrauch und Bestandskorrekturen | FM02-E |
| print_jobs.py | Druckaufträge und Materialzuordnung | FM02-E |
| printers.py | Drucker und Düsenkonfigurationen | FM02-F |
| calibrations.py | Drucker- und düsenspezifische Kalibrierung | FM02-F |
| interfaces/ | Anwendungs- und Integrationsverträge | FM02-G |
| adapters/ | Entkopplung vorhandener Funktionen | FM02-H |
| tests/ | Automatisierte Offline-Tests | FM02-A bis FM02-I |

Die Module werden in ihren Arbeitspaketen implementiert.
Leere Platzhaltermodule werden nicht benötigt.

## Verbindliche Datenregeln

- Jede physische Filamentrolle hat eine eigene Identität.
- Rollennummern sind permanent und werden niemals neu vergeben.
- Die Vergabe erfolgt später über einen transaktionsgesicherten Zähler.
- F0001 ist die erste gültige Rollennummer.
- Nach F9999 folgt F10000.
- Materialprodukte und physische Rollen sind unterschiedliche Entitäten.
- Chargen können mehreren physischen Rollen zugeordnet sein.
- Unbekannte Werte bleiben unbekannt.
- Dichte ist optional.
- Herstellerangaben sind keine bestätigten Kalibrierungen.
- Kalibrierungen gelten für eine konkrete Rolle, einen Drucker und
  eine konkrete Düsenkonfiguration.
- Ein Druckerwechsel überträgt keinen bestätigten Kalibrierungsstatus.
- Historische Verbrauchsdaten bleiben erhalten.
- Alle aktiven Rollen bleiben unabhängig vom Restbestand auswählbar.
- Rollen werden ausschließlich nach manueller Bestätigung archiviert.
- Archivierte Rollen werden nicht reaktiviert.
- Referenzierte historische Datensätze dürfen nicht gelöscht werden.
- Gewichte werden intern in ganzzahligen Mikrogramm gespeichert.
- Die Anzeige erfolgt in geeigneten Gramm- oder Kilogrammeinheiten.
- Binäre Gleitkommazahlen werden für exakte Gewichtsbuchungen vermieden.
- Die Datenbank muss ungültige Referenzen verhindern.
- Schemaänderungen erfolgen über versionierte Migrationen.
- Verbrauchsereignisse benötigen einen eindeutigen Quellereignisschlüssel.
- Wiederholte Übertragungen dürfen nicht doppelt gebucht werden.
- Eine Bestandskorrektur ist als eigenes Ereignis nachvollziehbar.
- Bestandsänderung und Verbrauchsbuchung erfolgen atomar.

## Vorgesehene Datenbereiche

Hersteller, Materialprodukte, Materialeigenschaften, Herkunftsnachweise,
Chargen, Rollen, permanente Nummern, Bestandsbuchungen, Drucker,
Düsenkonfigurationen, Kalibrierungen, Druckaufträge, Materialverbrauch,
ACE-Slot-Zuordnungen, ASN-Profilzuordnungen und Schema-Migrationen.

Das konkrete relationale Schema wird in FM02-B implementiert.

## Wiederverwendung

Die bestehende Fachlogik soll möglichst vollständig erhalten bleiben.
Bestehende Module werden vor ihrer Übernahme auf externe Abhängigkeiten,
Datenzugriffe, Konfigurationspfade und Seiteneffekte untersucht.

Insbesondere werden material_core, catalog, research, calibration_contract,
material_preflight, calibrated_preflight und die Tower-Module geprüft.
Die KI-Etikettenerkennung und Mehrfoto-Erfassung sind aus dem
bisherigen Hauptplugin herauszulösen.

Die bestehende Druckersteuerung, Temperatur-Offset-Steuerung und
Levelling-Funktionen des Mega X verbleiben in OctoPrint.

Bekannte Unterschiede zwischen installiertem Quellcode und Repository,
einschließlich der abweichenden Zuweisung in MaterialverwaltungPlugin.roll,
müssen vor Übernahme des betreffenden Funktionsbereichs geklärt werden.

## Schnittstellen

Home Assistant wird nach der späteren Produktivmigration die verbindliche
Datenquelle. Der Materialkern definiert die fachlichen Verträge.

OctoPrint wird über einen Adapter angebunden.
ASN sendet Druckaufträge weiterhin direkt an den Kobra S1.
Die praktische ASN- und Kobra-Schnittstellenfähigkeit bleibt Gegenstand
der vorgesehenen Folgepakete.

## Sicherheit

Keine API-Schlüssel, Zugangsdaten, Produktivdatenbanken oder
privaten Konfigurationen im öffentlichen Repository.

Keine automatische Wiederholung alter Druckanforderungen,
Druckfreigaben oder Offset-Journale.

Keine parallele unkontrollierte Bestandsführung.

## Lokaler Test

Vom Repository-Hauptverzeichnis aus:

    python -E -B -S -m unittest discover -s filament_core/tests -v

Alle Tests arbeiten ausschließlich mit künstlichen Testdaten.


## FM03-FAST-B2-B

`roll_service.py` verbindet den bestehenden Produktkatalog,
die Rollenverwaltung und den QR-Etikettenvorrat.

Die manuelle Bestandskorrektur verwendet das unveränderliche
Bestandsjournal. Unbekannte Bestände können erstmals angegeben
werden. Eine Wägung bucht nicht automatisch Bestand.

Bestätigte Druckparameter werden pro Rolle, Drucker und
Düsenkonfiguration gespeichert. Eine Bestätigung benötigt keinen
Heat Tower und keinen Kalibrierungsnachweis.

Die Oberfläche, HA-Ingress und externe Schnittstellen folgen
in den weiteren FM03-FAST-Arbeitspaketen.
