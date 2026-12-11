# FM02-C – Materialkatalog

Stand: 2026-12-11

## Implementierter Umfang

`products.py` implementiert den gemeinsamen Materialkatalog auf
dem bereits in FM02-B eingeführten SQLite-Schema.

Der Aufrufer übergibt eine ausdrücklich geöffnete Datenbankverbindung.
Alle Schreiboperationen werden als eigene atomare Transaktionen
ausgeführt. Der Materialkatalog öffnet keine Produktivdatenbank,
verbindet sich nicht mit Druckern und führt keine Netzwerkzugriffe aus.

## Hersteller und Produkte

- Hersteller anlegen, bearbeiten und auflisten.
- Materialprodukte anlegen, bearbeiten und auflisten.
- Hersteller und Materialfamilie als Filter verwenden.
- Artikelnummer, Farbname und RGB-Farbwert sind optional.
- Unbekannte Eigenschaften werden nicht durch erfundene Werte ersetzt.
- Dichte ist kein Pflichtfeld.
- Herstellerlinks sind optional.
- Die Produktidentität bleibt beim Bearbeiten erhalten.

Die Herstellerzuordnung eines bestehenden Produkts wird durch die
allgemeine Bearbeitungsfunktion nicht geändert. Eine spätere
kontrollierte Produktbereinigung ist davon getrennt.

Es wird keine automatische Zusammenführung vermeintlich gleicher
Produkte vorgenommen. Die endgültige Dublettenbehandlung bleibt
einer gesonderten fachlich bestätigten Umsetzung vorbehalten.

## Herkunftsnachweise

Unterstützte Quellenarten:

- manufacturer
- label
- measurement
- research
- manual
- import

Quellen können URLs, Dokumentverweise oder Referenzen auf
extern gespeicherte Etikettenfotos enthalten.

Mehrere Quellen je Produkt sind möglich. Eine Quelle und die
zugehörigen Materialeigenschaften werden atomar gespeichert.

Die tatsächliche Speicherung von Bilddateien sowie KI-gestützte
Datenerfassung gehören zur späteren WebApp- und Adapterintegration.

KI- oder Recherchewerte werden nicht automatisch als bestätigte
Herstellerwerte oder Kalibrierungen behandelt.

## Materialeigenschaften

Eigenschaften besitzen einen eindeutigen technischen Schlüssel
innerhalb ihrer Quelle und einen numerischen oder textlichen Wert.

Numerische Werte müssen endlich sein. Dichte muss, falls vorhanden,
positiv und numerisch sein.

Ein fehlender Wert bleibt unbekannt.

Die Methode `manufacturer_property()` liefert nur eindeutige,
explizit als Herstellerangabe erfasste Eigenschaften.

Bei widersprüchlichen Herstellerangaben wird ein Konflikt gemeldet.
Es wird nicht automatisch der zuletzt erfasste Wert ausgewählt.

ASN-Ersatzwerte werden nicht im Materialkatalog gespeichert.
Die vollständige Parameterauflösung nach Kalibrierung,
Herstellerangabe und ASN-Standard erfolgt in einem späteren Paket.

Die endgültige Liste drucktechnischer Parameter, Einheiten,
Bereiche und Importzuordnungen wird mit den vorhandenen
Material- und Kalibrierungsverträgen abgeglichen.

## Abgleich mit den Fachentscheidungen vom 11.12.2026

Folgende verbindliche Entscheidungen erfordern Anpassungen in
nachfolgenden Arbeitspaketen:

### FM02-D: Rollen und Etiketten

- Permanente Rollennummern.
- Vorrat an freien, bereits gedruckten QR-Etiketten.
- Bedarfsgerechte Erstellung neuer QR-Etiketten.
- Druckvorlagen anhand des Etikettentyps und der verfügbaren Etiketten.
- Zuordnung eines freien Etiketts zu einer physischen Rolle.
- Chargen- und rollenspezifische Materialabweichungen.
- Unbekannte Gewichte sind erlaubt.
- Aktive Rollen bleiben auch bei unbekanntem Bestand auswählbar.
- Gesamtgewicht und optionales Taragewicht erfassen.
- Geschätzte Bestände sind zulässig.

Die bestehende Migration 001 verhindert derzeit die Auswahl
aktiver Rollen mit unbekanntem Bestand. Diese Abweichung wird
mit einer neuen Migration und angepassten Tests behoben.

Die noch nicht vollständig wiederhergestellte nummerierte
Fachentscheidungsfolge 03 bis 10 wird nicht durch Annahmen ergänzt.

### FM02-E: Bestand und Verbrauch

- Einfache Verbrauchserfassung.
- Druckerdaten bevorzugen, alternativ Slicer-Daten.
- Manuelle Bestandskorrektur.
- Keine zusätzlichen Verbrauchssensoren.
- Unbekannten Bestand nicht mit null gleichsetzen.

### FM02-F: Kalibrierung

- Aktuelle Werte je Rolle, Drucker und Düse.
- Keine Kalibrierungshistorie.
- Erneute Kalibrierung überschreibt die bisherigen Werte.
- Keine altersabhängigen Kalibrierungserinnerungen.
- Dauerhafte Änderungen erfolgen über die WebApp.

Das vorhandene Schema enthält noch historische Kalibrierungszustände.
Diese werden in FM02-F an die neuere Fachentscheidung angepasst.

### Spätere ASN-Integration

- Sämtliche aktiven Rollen bereitstellen.
- Archivierte Rollen nicht als aktive Profile bereitstellen.
- Bestätigte Kalibrierungen vor Herstellerwerten priorisieren.
- ASN-Standardwerte nur als Ersatzwerte verwenden.
- Keine automatische G-Code-Manipulation am Kobra S1.
- Keine automatische Temperaturkorrektur während des Drucks.
- Keine automatische Archivierung von Druckdateien.

## Nicht Bestandteil von FM02-C

- Produktivinstallation oder Produktivmigration.
- Änderungen an der vorhandenen OctoPrint-Installation.
- Hardware- oder Firmwarezugriffe.
- ASN-Profilsynchronisation.
- QR-Code-Erzeugung.
- Verbrauchs- und Kalibrierungslogik.

Die veröffentlichte Migration 001_initial.sql bleibt unverändert.
