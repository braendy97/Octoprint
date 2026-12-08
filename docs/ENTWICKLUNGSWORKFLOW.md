# Entwicklungsworkflow

## Mehrere Entwicklungsrechner

- Jeder Rechner verwendet eine eigenstaendige lokale Git-Arbeitskopie.
- GitHub ist die gemeinsame Quelle fuer den oeffentlichen Projektstand.
- Private gemeinsame Daten werden ausserhalb von Git gespeichert.
- Rechnergebundene Zugangsdaten bleiben lokal.
- Das oeffentliche Plugin darf keine OneDrive-Abhaengigkeit voraussetzen.

## PowerShell-Arbeitspakete

- Moeglichst zusammenhaengende Arbeitspakete verwenden.
- GitHub-Konto, Repository, Branch und Arbeitsbaum pruefen.
- Vor Aenderungen den aktuellen Repository-Stand synchronisieren.
- Permanente lokale GitHub-Anmeldung verwenden.
- Nur ausdruecklich vorgesehene Dateien in Git aufnehmen.
- Sensible Inhalte vor Commit und Push pruefen.
- Nach erfolgreicher Umsetzung und Tests Commit und Push durchfuehren.
- Den GitHub-Commit abschliessend verifizieren.
- Bei fehlenden Aenderungen keinen kuenstlichen Leercommit erzeugen.
- Bei fehlgeschlagenen Sicherheitspruefungen keinen Push durchfuehren.
- Ergebnisprotokoll einschliesslich bereinigter Fehler bereitstellen.
- Keine Zugangsdaten oder privaten Konfigurationswerte protokollieren.

## Veroeffentlichung

Das Plugin soll kostenlos und Open Source angeboten werden.
Freiwillige finanzielle Unterstuetzung ist vorgesehen.
Kostenpflichtige Premiumfunktionen sind nicht geplant.
