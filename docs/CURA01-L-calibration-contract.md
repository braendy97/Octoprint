# CURA01-L - Existing calibration contract

## Existing implementation

MAT05 already stores confirmed Heat-Tower results in SpoolManager.

The existing writer stores:

- Kalibriert
- Heat-Tower Ergebnis: INTEGER C
- Kalibriert am: timezone-aware ISO timestamp
- temperature: matching integer temperature

No second calibration database is introduced.

## Interpretation

The read-only contract accepts both JSON labels and label lists.

A manufacturer temperature alone is not a confirmed calibration.
Missing, malformed or contradictory records require review.
Inactive, template and empty spools are blocked.

Density remains optional.

A confirmed nozzle calibration does not establish a confirmed
bed calibration. The stored MAT05 range of 150 to 250 degrees
is a record validation range, not a material-specific safety limit.

## Native OctoPrint findings

Verified against installed OctoPrint 2.0.3 in CURA01-K-R2:

- Native offsets are updated, not replaced.
- An empty offset dictionary does not clear old offsets.
- Explicit zero offsets are required for reset.
- Zero temperature targets remain unchanged.
- The serial implementation supports S and R temperature parameters.
- Compact temperature commands are not necessarily covered by
  the native regular expression.
- SpoolManager can also set offsets before print start.
- Native print start and print-after-select are separate entry paths.

These findings must be accounted for before runtime activation.

## Scope

This package implements calibration record interpretation only.

It does not authorize printing, apply offsets, modify the database,
replace the existing MAT05 writer or alter Heat-Tower G-code.

Runtime integration, offset ownership, start-path coverage and
physical acceptance remain pending.
