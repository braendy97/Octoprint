# LV01-G6B - Probe worker and firmware report parsing

Date: 2026-12-09

## Existing acceptance

G5 installed locked Leveling plugin on OctoPrint 2.0.3.
The user confirmed that the Leveling tab is visible.
G6A passed 225 offline tests and real library hook checks.

## Read-only worker

The worker executes an individually staged probe through
injected sender and readiness dependencies.

Only M114 and uniquely marked M118 probe commands
are allowed.

Connection generation, readiness and cancellation
are checked before each dispatch and before returning
a result.

No automatic retry, reconnect or resume.

This is an offline-tested worker, not a registered
production command sender.

A live implementation must still close races between
readiness checks and actual queued command transmission.
Cancellation cannot retract commands already transmitted.

## Firmware reports

Reference firmware source commit:
9dfdc192aa5254b892cafffd3d29ebae25069df3

Relevant files:
- Marlin/src/gcode/bedlevel/mbl/G29.cpp
- Marlin/src/feature/bedlevel/mbl/mesh_bed_leveling.cpp
- Marlin/src/feature/bedlevel/bedlevel.cpp

The parser verifies a 5x5 table with five decimal places,
explicit column and row indices, signed measurements,
Z offset and activation state.

Values are stored in row-major order.

An absent mesh is represented explicitly, not fabricated
as 25 measured zero values.

Incomplete, duplicate, inconsistent and malformed
reports are rejected.

Readback verification checks all 25 values and the
offset with a strict numerical tolerance.

These are source-derived test fixtures. Actual firmware
responses have not yet been captured by this worker.

G29 reports RAM data, not independent EEPROM evidence.

## Remaining work

- Connect worker to guarded OctoPrint command scheduling.
- Validate live read-only protocol and response formats.
- Implement motion transactions and abort handling.
- Implement real controller integration and UI transport.
- Validate real mesh writes and storage recovery.
- Physical acceptance and Cura start code.

No changes to installed OctoPrint or printer settings.
No hardware control enabled.

Source commit: 6acfe3ea8ea7f2881668e5b118fb4f35047a5ba8
Python tests: 181 passed.
Browser tests: 56 passed.
Integrated browser tests: 20 passed.
Total offline checks: 257 passed.
