# Verwendung

Nach Installation und Start die Weboberflaeche oeffnen.
Bei Bedarf den Seitenleisteneintrag in Home Assistant aktivieren.

## Daten

Persistente Daten:
`/data/filamentverwaltung/filament.sqlite3`

Alle Daten bleiben bei einem regulaeren Container-Neustart erhalten.
Die kalte Add-on-Sicherung stoppt die Anwendung waehrend des Backups.

Das Add-on muss in der Home-Assistant-Sicherung enthalten sein.
Die tatsaechliche Wiederherstellung ist vor Produktivfreigabe zu pruefen.

## Optionale KI-Funktionen

Die manuelle Rollenerfassung funktioniert ohne KI-Konfiguration.

Fuer Etikettenerkennung werden photo_enabled, gemini_api_key
und gemini_model benoetigt.

Fuer Herstellerrecherche werden research_enabled,
Gemini-Konfiguration sowie tavily_api_key benoetigt.

Die Modellbezeichnung muss mit models/gemini- beginnen.
Das konkret verfuegbare Modell ist bei der Einrichtung zu bestaetigen.

API-Schluessel werden in HA-Optionen eingetragen.
Der Supervisor liefert die aufgeloesten Werte in options.json.
Die App schreibt ihre benoetigten Provider-Konfigurationen
in geschuetzte Dateien mit POSIX-Dateimodus 0600.

Schluessel werden nicht im Git-Repository gespeichert.
HA-Optionen und App-Backups koennen die Schluessel enthalten.
Deshalb Backups und administrative Zugaenge schuetzen.

Aenderungen an Optionen werden beim Neustart uebernommen.
Eine nicht konfigurierte optionale KI-Funktion bleibt deaktiviert.

Die Recherche verwendet zunaechst ein separates lokales Kontingent.
Bei gemeinsamer Nutzung eines Provider-Kontos mit OctoPrint
muessen die gesamten Kontingente beruecksichtigt werden.

## Zugriff

Ausschliesslich der HA-Supervisor darf die WebApp erreichen.
Eine vorhandene HA-Benutzeridentitaet ist erforderlich.

panel_admin beschraenkt die Anzeige des Seitenleisteneintrags.
Die App besitzt keine eigene Rollen- oder Rechteverwaltung.
Die tatsaechliche HA-Zugriffskontrolle ist bei der Installation
mit einem Administrator und gegebenenfalls einem Testbenutzer
zu verifizieren.

## Nicht Bestandteil dieser Version

- Automatische Druckerkommunikation.
- ASN-Profilsynchronisation.
- Automatischer Filamentverbrauch.
- Produktivmigration bestehender OctoPrint-Daten.
