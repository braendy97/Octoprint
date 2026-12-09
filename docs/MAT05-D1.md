# MAT05-D1 - Supervised mobile PLA heat tower printing

Date: 2026-12-09

Materialverwaltung 0.5.1.

## Mobile workflow

1. Scan roll QR code.
2. Register and select the physical roll.
3. Choose quick or full heat tower.
4. Prepare using the existing validated generator.
5. Explicitly confirm a supervised print.

Registration and preparation do not start a print.

## G-code release

The original inert preparation is retained.
The existing independent validator is rerun before release.
Only the exact validated start sequence is changed.

Mesh compensation is disabled before and after homing.
The remaining validated toolpath and temperature
transitions are preserved.

Only the existing supported PLA temperature range
is available.

No general firmware or physical approval is claimed.

## Native OctoPrint job

CONTROL, PRINT, FILES_UPLOAD and FILES_SELECT permissions
are required, together with the existing CSRF protection.

Roll identity, remaining filament, current spool selection,
idle state, heater targets and locked Leveling state are checked.

The uploaded G-code is verified against the released bytes.
A native local job is created and explicitly started.

Persistent request records prevent duplicate starts.
An uncertain dispatch requires manual review.
No automatic retry.

No direct serial writes.

## Acceptance

Both tower variants generated and checked using the
actual Pi CuraEngine installation.

Eleven tests use temporary storage and simulated
file manager/printer dependencies.

No production spool created or print started
during deployment.

The first print requires physical supervision,
particularly the purge line and first layer.

Actual browser-session and physical print acceptance
remain pending.

The original Source-Manifest.json is retained as
historical source-import provenance.

The existing Leveling plugin remains unchanged and locked.
Its newer development code is not deployed by MAT05-D1.

Source commit: e055683b6222203ce25eabe8f7bc7b5e33496108
- REAL_CURA_QUICK_PREPARATION=PASS
- REAL_CURA_FULL_PREPARATION=PASS
- REAL_CURA_BOTH_VARIANTS=PASS
- TOWER_PRINT_TESTS_PASSED=11
- MATERIAL_PLUGIN_SHA256=45f83f5c41106ac1266add6fe7029132e5b0ffe0246a9b1c6e77e808d87f39bd
- PRINT_HELPER_SHA256=b95532e98fb5a5da142de0c47a1f609323b3fcf03f1ea2ce1015ed3790f4d4e8
- MAT05_D1_DEPLOYMENT=PASS
