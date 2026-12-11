# FM03-FAST-B3

Dieses Verzeichnis enthaelt die HA-App-Vorlage und den Paketgenerator.

Der verbindliche Quellcode bleibt in filament_core und filament_web.

Der Paketgenerator uebernimmt ausschliesslich explizit erlaubte
Runtime-Dateien. Es werden keine Produktivdatenbanken, Zugangsdaten,
Entwicklungsumgebungen oder Git-Metadaten uebernommen.

Beispiel vom Repository-Hauptverzeichnis:

    python -B ha_package/build_bundle.py --source-root . --output PATH --commit COMMIT

PATH muss ein noch nicht vorhandenes Ausgabeverzeichnis sein.
COMMIT muss dem ueberprueften Quellcode entsprechen.

Das erzeugte Verzeichnis filamentverwaltung ist die lokale HA-App.
Der Supervisor baut die App auf dem Zielgeraet aus dem Dockerfile.

Die Git-Quellcodeablage ist nicht als direkt installierbares
HA-App-Repository konfiguriert. Dadurch bleibt die zentrale
Quellcodebasis frei von duplizierten Runtime-Dateien.

Produktivinstallation, Ingress-Test, Linux-Laufzeittest der Recherche
und Datensicherungspruefung erfolgen separat in FM03-FAST-B4.
