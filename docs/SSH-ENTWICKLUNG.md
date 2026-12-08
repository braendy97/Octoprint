# SSH-Entwicklungszugang

Home Assistant und der OctoPrint-Host werden ueber
verifizierte SSH-Verbindungen administriert.

- Lokale ED25519-Schluessel verwenden.
- Vorhandene autorisierte Schluessel nicht entfernen.
- Hostkeys anhand vertrauenswuerdiger Referenzen pruefen.
- Strikte Hostkey-Pruefung beibehalten.
- Bestehende Client-Schluessel vor Neuerstellung pruefen.
- HA Public Keys dauerhaft im SSH-Add-on hinterlegen.
- OctoPrint Public Keys in authorized_keys hinterlegen.
- Den funktionierenden Client-Schluessel lokal dokumentieren.
- Beide Verbindungen mit BatchMode und Public-Key testen.
- Private Schluessel und Zugangsdaten nicht synchronisieren.
- Persoenliche Netzwerkparameter ausserhalb von Git speichern.

Die SSH-Abnahme beinhaltet keine Druckerbefehle,
Firmwareaktualisierungen oder Aenderungen am Druckbetrieb.
