# Projektstand

Stand: 2026-12-08

## Firmware

FW01-A-R1: abgeschlossen.

- OctoPrint 2.0.2 geprueft.
- Raspberry Pi 4 mit Raspberry Pi OS Bookworm, 32 Bit.
- Referenzdrucker: Anycubic Mega X.
- Anycubic-Originalquellcode 1.2.6 gesichert.
- Knutwurst 1.6.0: 12 von 12 Firmware-Kandidaten validiert.
- SHA256-Pruefungen erfolgreich.
- Intel-HEX-Strukturpruefungen erfolgreich.
- OctoPrint-Konfigurationssicherung erstellt.
- Keine Druckerbewegung.
- Keine Heizung aktiviert.
- Keine Firmware geschrieben.
- Keine EEPROM-Aenderung.

Die konkrete Hardwarekompatibilitaet ist noch unbestaetigt.

Eine flashbare Rueckfallsicherung liegt noch nicht vor.

FLASH-FREIGABE: GESPERRT.

Naechstes Firmware-Arbeitspaket:

FW01-B - Hardwareidentifikation und Sicherung der
bestehenden Firmware-Einstellungen.

## Repository

- GIT01-A: Repository-Einrichtung.
- GIT01-B: Projektinitialisierung und Dokumentation.
- GIT01-C: Bestehende Projektdateien pruefen und uebernehmen.
- GIT01-D: Vollstaendigen Projektstand dokumentieren.
- GIT01-E: Zweitrechner einrichten und Synchronisierung pruefen.

## Materialverwaltung

Die bisherige Umsetzung muss noch aus der bestehenden
Installation inventarisiert und bereinigt uebernommen werden.

## Veroeffentlichung

Die spaetere Veroeffentlichung ist verbindliches Projektziel.

PUB01 - Veroeffentlichungsfaehige Architektur
PUB02 - Funktionsumfang vervollstaendigen
PUB03 - Eigene Praxistests
PUB04 - Kompatibilitaet und Druckerunabhaengigkeit
PUB05 - Sicherheits-, Quellcode- und Lizenzpruefung
PUB06 - Deutsche und englische Dokumentation
PUB07 - Oeffentliche Beta
PUB08 - Freiwillige Unterstuetzung einrichten
PUB09 - Offizielle Plugin-Registrierung
PUB10 - Version 1.0.0 veroeffentlichen

## GIT01-C - Source import

- All twelve Python modules imported.
- Machine-specific network values externalized.
- Python syntax checks passed.
- SHA256 module dependency checks passed.
- Public configuration templates available.
- Private development data stored outside Git.
- Existing Raspberry Pi installation unchanged.
- Source snapshot only; no installable release.

Next development tasks:

- Synchronize second workstation.
- FW01-B: identify printer hardware and preserve settings.
- Verify plugin runtime dependencies and deployment.
- Prepare controlled heat tower practical testing.
- Complete public plugin packaging and licensing.
