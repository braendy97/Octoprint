# Projektfestlegungen

Stand: 2026-12-08

## Git und Entwicklung

- Repository: braendy97/Octoprint
- Sichtbarkeit: oeffentlich
- Hauptbranch: main
- Eigenstaendige lokale Arbeitskopie auf jedem Rechner.
- Nach jedem abgeschlossenen Aenderungspaket Commit und Push.
- Vor Rechnerwechsel aktuellen Git-Stand synchronisieren.
- Permanente rechnergebundene GitHub-Anmeldung verwenden.
- Keine Zugangsdaten im Quellcode.

## Gemeinsame Daten

- Git und OneDrive strikt trennen.
- OneDrive ausschliesslich fuer private gemeinsame Daten.
- Den individuellen OneDrive-Pfad zur Laufzeit ermitteln.
- Gemeinsame Ordner: config, secrets, backup und data.
- Rechnergebundene Anmeldedaten bleiben lokal.
- Oeffentliches Plugin darf keine OneDrive-Abhaengigkeit haben.
- Private Daten nicht in das Git-Repository kopieren.
- Gitignore ist nur eine zusaetzliche Sicherheitsmassnahme.
- Vor Veroeffentlichung Quellcode und Dateien pruefen.

## Plugin

- Material- und Rollenverwaltung.
- Eindeutige Rollennummern, keine Wiederverwendung.
- Leere Rollen sperren.
- Bei neuer Rolle optional Heat-Tower anbieten.
- Materialbezogene Kalibrierungsparameter speichern.
- Druckerunabhaengige Plugin-Architektur anstreben.
- Persoenliche Wartungswerkzeuge getrennt halten.

## Veroeffentlichung

- Kostenloses Open-Source-Plugin.
- Keine kostenpflichtigen Premiumfunktionen.
- Keine Werbung.
- Freiwillige finanzielle Unterstuetzung.
- GitHub Sponsors und weitere freiwillige Zahlungswege pruefen.
- Offizielle OctoPrint-Plugin-Registrierung vorbereiten.
- Endgueltigen Namen und Lizenz noch festlegen.
- Deutsch und Englisch als Ziel fuer die Benutzeroberflaeche.
- KI-Unterstuetzung bei der Entwicklung transparent kennzeichnen.
- Keine ungefragte Telemetrie.
