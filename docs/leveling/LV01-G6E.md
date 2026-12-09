# LV01-G6E - Shared marked command transport

Date: 2026-12-09

## Confirmed hardware baseline

G6D successfully completed the real read-only
M118/M114/M118 transaction.

OctoPrint 2.0.3 and Leveling 0.2.2 remain deployed.
Reported position was X0 Y0 Z0.
The roundtrip took 0.373 seconds.

No physical homing was established by that report.

## New transport

Each command has its own uniquely identified
begin and end markers.

Commands are validated as an entire batch before
transmission.

Commands are submitted individually through
an injected sender.

Sending, sent and received observations are
correlated with connection identity and unique tags.

Early responses are supported.
Missing, duplicate or wrong markers invalidate
the transaction.

Firmware errors and external commands invalidate
the transaction.

Unrelated M105 traffic is tolerated.

Expired own commands can be suppressed by the
OctoPrint sending hook.

External commands are not suppressed.

Already transmitted commands cannot be withdrawn.
The hook cannot guarantee exclusive control over
all firmware or touchscreen operations.

## Machine operations

Typed access for firmware identity, logical position,
mesh reports, leveling status, candidate motion legs,
mesh-point writes, mesh offsets and temperatures.

Motion legs are connected to the marked transport
in the offline test environment.

The actual printer profile remains unapproved.

Write commands require explicit mutation permission
and an approved profile.

M500 has a separate permission gate.
No EEPROM save operation is exposed by MachineIO.

## Remaining integration

The transport is not yet registered in the live plugin.

The production controller still needs a real adapter,
machine-mode verification, operation ownership,
mesh transaction journal integration and browser
action integration.

An absent mesh must not be silently reconstructed
as a valid previously measured mesh.

EEPROM persistence requires separate acceptance.

Physical testing and Cura start code remain pending.

No commands were sent to the actual printer.
No deployed plugin files were changed.

Source commit: 7cf29f52aae102ee1e5d151f795d10cc1dd6ac56
Python checks: 236 passed.
Browser checks: 56 passed.
Integrated browser checks: 20 passed.
Total offline checks: 312 passed.
