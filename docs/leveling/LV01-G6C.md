# LV01-G6C - Read-only runtime and guarded motion legs

Date: 2026-12-09

## Existing acceptance

OctoPrint 2.0.3 is installed.
The locked Leveling tab is visible.
G6B passed 257 offline tests.

## Read-only OctoPrint runtime

The runtime uses the public printer.commands interface.
Only fixed M114 and uniquely marked M118 commands
are accepted.

No automatic diagnostic starts.
Explicit CONTROL permission is required.
The Blueprint retains authentication and CSRF protection.

Printer connection identity, exact operational state,
heater targets and cancellation are checked.

Connection and print lifecycle events invalidate
an active diagnostic.

The worker runs outside the HTTP request thread.
An already queued command cannot necessarily be withdrawn.
Only non-mutating diagnostic commands are available.

The source is tested, but not yet installed or connected
to an actual running printer.

## Candidate motion orchestration

Movement is split into individually verified legs:

1. Raise Z to safe configured travel height.
2. Travel in XY at the verified height.
3. Lower to the measurement height.

Each leg requires a fresh safety check and verified
logical start and end position.

Fine Z adjustment and exit lift are also covered.

The production profile remains physically unapproved.
The real motion coordinator is not connected to HTTP
actions or the active controller.

An injected exchange in tests simulates completed
motion. These tests are not physical motion evidence.

## Remaining work

- Live read-only diagnostic installation and verification.
- Transaction-correlated real movement exchange.
- Homing and machine-mode verification.
- Actual temperature and mesh report integration.
- EEPROM storage and recovery semantics.
- Controller and browser action integration.
- Supervised physical acceptance and Cura start code.

No changes to installed printer or firmware settings.
Existing hardware actions remain blocked.

Source commit: 52e9829acbfeef73a4de3dc4e3dec251040940a4
Python checks: 209 passed.
Browser checks: 56 passed.
Integrated browser checks: 20 passed.
Total offline checks: 285 passed.
Additional Pi tests: 28 passed.
