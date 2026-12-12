## 0.2.0

- Separate catalog, registration, printer and label pages.
- Read-only QR reprinting by existing number range.
- Preserve permanent QR identities and existing scan flows.
- Searchable material catalog and separate read-only details.
- Explicit material edit mode and atomic validation.
- Preserve historical evidence when correcting properties.
- Require confirmation for shared manufacturer changes.
- Prefill new rolls with current catalog values.
- Separate printer list and detail pages.
- Protected printer metadata and nozzle renaming.
- Preserve nozzle configuration identity and calibration scope.
- Preserve ACE assignments and QR identity after printer renaming.
- No database migration.

## 0.1.5

- Accept manufacturer websites without URL schemes.
- Add HTTPS automatically for valid domain shorthand.
- Keep manufacturer websites optional.
- Retain URL security checks and existing data.
- No database migration.

## 0.1.4

- Field-specific research input diagnostics.
- Ignore invalid optional research inputs with visible warnings.
- Separate provider errors from product validation.
- Preserve existing registration values.
- No database migration.

## 0.1.3

- Field-specific registration validation errors.
- Multiple errors shown before database writes.
- Open collapsed sections and focus invalid fields.
- Preserve submitted registration values.
- No database migration.

## 0.1.2

- Unified material recognition and roll registration.
- Atomic creation and reuse of material catalogue entries.
- Optional weights, batch and individual print profiles.
- User-reported calibration results and scoped history.
- Simplified navigation and individual photo removal.
- No database migration or automatic printer operation.

# 0.1.1

- Permanent HA QR links for roll registration and lookup.
- Logical ACE 2 Pro and external spool assignments.
- Confirmed slot switching with preserved history.
- Existing SQLite schema retained.
- No direct printer connection or new network port.

# 0.1.0

- Eigenstaendige Filamentverwaltung auf Basis des Materialkerns.
- SQLite-Schema 5.
- HA-Ingress und Seitenleisteneintrag.
- Persistente lokale Daten und kalte HA-Datensicherung.
- Optionale Etikettenerkennung und Herstellerrecherche.
- Lokales, aus geprueftem Quellcode erzeugtes Installationspaket.
