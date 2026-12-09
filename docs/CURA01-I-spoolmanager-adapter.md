# CURA01-I - SpoolManager adapter

## Installed interfaces

OctoPrint 2.0.3
SpoolManager 1.7.8

## Architecture

Read the selected spool through loadSelectedSpools().
Do not create another spool database.

Handle missing, inactive, empty and template spools.
Keep density optional.
Detect invalid and conflicting inventory values.
Reuse material_core for weight calculations.
Require independently verified length inventory for fallback.
Detect existing temperature offset conflicts.

Stored temperatures alone do not prove completed calibration.

MAT05-E2-A introduced confirmed Heat-Tower results.
Those changes are preserved. Their actual persistence
and validation contract must be inspected before integration.

## Limitations

The adapter is tested with simulated SpoolManager objects.

loadSelectedSpools() emits selection events.
Runtime event consequences still require verification.

No print authorization or printer commands are implemented here.
No temperature offsets are applied.

Pending:
- Runtime plugin lookup.
- Confirmed calibration result integration.
- Material decision module consolidation.
- Native offset ownership and lifecycle.
- Central print-start interception.
- Trusted Heat-Tower exception.
- Automated local Cura sample acceptance.
- Runtime and hardware acceptance.

The Windows regression excludes the Linux-only tower print test.
