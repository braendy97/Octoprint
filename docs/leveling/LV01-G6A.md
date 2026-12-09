# LV01-G6A - Serial hook bridge and read-only probe protocol

Date: 2026-12-09

## OctoPrint 2.0.3

The exact installed serial connector source hash was
verified before integration testing.

The sending, sent and received hook signatures were
checked against the installed implementation.

Outgoing hooks return None to preserve commands.
Received hooks always return the original message.

## Staged probe

Candidate read-only probe:
- Unique M118 begin marker.
- M114 logical position report.
- Unique M118 end marker.

Each stage requires both the sent observation
and the matching firmware response.

A response arriving before the sent hook is supported.
Generic ok and busy messages never complete a stage.
Periodic M105 polling is tolerated.

Unexpected commands, tags, connection changes, duplicate
responses, timeouts and firmware errors invalidate the probe.

The bridge does not send, suppress or replace commands.

No probe is armed at plugin startup.
No HTTP endpoint can arm a probe.
Existing hardware actions remain blocked.

## Testing

Twenty new protocol and hook tests.
Real installed OctoPrint 2.0.3 library checks.
Temporary test package removed after completion.

The currently installed Leveling version remains unchanged.
No service restart and no firmware commands sent.

## Remaining work

- Actual read-only probe execution worker and lifecycle.
- Command cancellation and safe motion scheduling.
- Hardware state verification and event handling.
- Real controller adapter and UI transport.
- Mesh readback, storage and recovery semantics.
- Physical firmware protocol acceptance.
- Browser session CSRF and visual acceptance.

Hook compatibility alone does not establish safe
live printer control.

Reported positions are logical firmware coordinates,
not independent physical position measurements.

Source commit: a864b79719ab6ff116cd97a6f3da2e30edfacb70
Python checks: 149 passed.
Browser checks: 56 passed.
Integrated browser checks: 20 passed.
Offline total: 225 passed.
OctoPrint 2.0.3 library checks: PASS.
