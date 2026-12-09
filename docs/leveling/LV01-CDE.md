# LV01-CDE - Leveling-Controller, Mesh und Sicherheit

Datum: 2026-12-09

## LV01-C

Serverseitiger Python-Sitzungscontroller mit gemeinsamer
Sitzungs-ID, Zustandsrevision und gegenseitigem Ausschluss
konkurrierender Anforderungen.

Vierpunkt-Leveling mit A-D, Mittelpunkt, vorherigem und
naechstem Punkt, direkter Auswahl und Wiederholung.

Die simulierte Bewegungsplanung hebt Z vor XY an.
Eine bereits hoehere sichere Position wird nicht vor
der XY-Fahrt abgesenkt.

Bewegungsbarrieren und Positionsabfrage sind als
Knutwurst-Befehlsplanung enthalten.

## LV01-D

25 Mesh-Punkte in der verifizierten Zickzack-Reihenfolge.

Schrittweiten 0.01, 0.02 und 0.10 mm.
Die Schrittweite bleibt beim Punktwechsel erhalten.

Messwerte werden zunaechst getrennt gesammelt.
Unvollstaendige Messungen koennen nicht gespeichert werden.

Ein vollstaendiger ungespeicherter Entwurf verhindert
den Start einer neuen Sitzung. Bewusster Abbruch erlaubt.

Vor Mesh-Uebertragung wird die bisherige Hoehenkarte
in einem lokalen Wiederherstellungsjournal gesichert.

Die simulierte Uebertragung erfolgt ueber 25 Einzelwerte,
globalen Offset, Ruecklesen und Vergleich.

EEPROM-Speicherung wird nur explizit ausgeloest.
Speichern aktiviert das Mesh nicht automatisch.

Ein Null-Mesh kann nicht aktiviert werden.
Keine kuenstlichen Messwerte.

Nach mechanischem Vierpunkt-Leveling ist das vorherige
Mesh nicht mehr als geometrisch vertrauenswuerdig eingestuft.

Abbruch eines neuen Messentwurfs erhaelt das alte Mesh.

Bei unterbrochenem RAM-Transfer ist eine ausdrueckliche
Wiederherstellung moeglich. Danach bleibt das Mesh aus.

Bei unklarem EEPROM-Schreibzustand wird eine automatische
Wiederherstellung verweigert und das Journal erhalten.

## LV01-E

Keine Bewegungen bei:

- fehlender Verbindung;
- laufendem oder pausiertem Druck;
- deaktivierten Software-Endschaltern;
- ungeeignetem Koordinaten- oder Einheitenmodus;
- unbestaetigten Offsets;
- konkurrierenden oder veralteten Anforderungen.

Verbindungsverlust oder externe Zustandsaenderung
beendet die Freigabe der laufenden Sitzung.

Keine automatische Wiederaufnahme.

PLA-Voreinstellung 190/60 Grad.
Individuelle Temperaturanforderungen.
Pruefung simulierter Temperaturstabilitaet.

Temperaturaenderungen waehrend einer laufenden
Messung werden verweigert. Bewusstes Ausschalten
der Heizung beendet die Messung.

Der normale Abbruch schaltet die Heizung nicht
automatisch ab. Heizung aus ist eine eigene Aktion.

## Abgrenzung

Der Controller akzeptiert ausschliesslich SimPrinter.

Die Firmware-Befehle sind Planungsdaten und werden
nicht ueber eine serielle Schnittstelle gesendet.

Die bisherigen Browser- und UI-Simulationen bleiben
unveraendert. Sie sind noch nicht mit dem neuen
Python-Controller verbunden.

Der neue Controller ist noch keine authentifizierte
OctoPrint-API. Rechte, CSRF, HTTP-Anbindung und
G-Code-Hooks folgen bei der Integration.

Simulierte Temperaturgrenzen:
Duese 0-250 Grad, Bett 0-100 Grad.

Simulierter Z-Messbereich: 0-2 mm.

Diese Grenzen sowie Vorschuebe, Temperaturtoleranzen
und Verfahrhoehen sind keine Live-Hardwarefreigabe.

Die Messreferenz fuer reale Fuehlerlehren, die exakten
mechanischen Koordinaten und Laufzeitgrenzen muessen
noch praktisch validiert werden.

Die Simulation speichert Z-Werte direkt als Mesh-Werte.
Vor Live-Uebertragung muss die reale Messreferenz
einschliesslich notwendiger Korrektur fuer die
verwendete Messlehre festgelegt werden.

Die 0.01-mm-Verstellung ist direkt simuliert.
Die Notwendigkeit der zweiteiligen Knutwurst-Bewegung
wird erst am realen Drucker entschieden.

Simuliertes Ruecklesen und EEPROM-Verifikation sind
keine Bestaetigung, dass diese Informationen in
gleicher Genauigkeit ueber die Firmware-API
ausgelesen werden koennen.

Insbesondere Null-Mesh, globaler Offset, EEPROM-
Schreibfehler und unterbrochene Uebertragungen
brauchen eine validierte Live-Strategie.

Die komplette Kontrolle direkter Eingaben am
Druckerdisplay kann nicht garantiert werden.

Keine Installation und keine Hardwarefreigabe.

## Naechster Schritt

LV01-F: integrierte Offline-Abnahme und Verbindung
der Oberflaeche mit dem serverseitigen Controller.

Danach OctoPrint-Registrierung, Rechte, API,
Firmware-Transport und beaufsichtigte Live-Abnahme.

## Automatisierte Abnahme

- Python-Tests: 94 bestanden.
- Browser-Pruefungen: 56 bestanden.
- Gesamt: 150 bestandene Einzelpruefungen.
- JavaScript-Syntax: PASS.
- Python-3.11-Syntax: PASS.
