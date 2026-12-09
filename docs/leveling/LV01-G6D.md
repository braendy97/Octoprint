# LV01-G6D - Real read-only firmware communication

Date: 2026-12-09

## Deployment

- OctoPrint 2.0.3.
- Leveling plugin 0.2.2.
- All 22 deployed package files verified.
- Previous Leveling installation preserved when replaced.
- Authenticated restart verified.
- Material plugin unchanged.
- No sudoers changes.
- No automatic diagnostic start.

## Real printer diagnostic

The user explicitly approved the read-only diagnostic
after connecting the printer.

The printer was operational and idle, with zero heater
targets.

The staged M118/M114/M118 transaction completed via
the actual OctoPrint serial hooks and printer firmware.

No movement, heating, mesh write or EEPROM write was
requested by the diagnostic.

Hardware movement actions remain locked.

Reported positions are logical firmware coordinates.
They are not proof of physical position or homing.

## Remaining work

- Live movement exchange and machine-mode verification.
- Integration of real mesh report collection.
- Mesh write/readback and persistent recovery.
- Real controller and browser action integration.
- Supervised physical acceptance.
- Cura start code and project completion.

Browser-session CSRF acceptance remains open.

Source commit: 075d278652fed4eed415021272e5c2b1d95a5f91
- RESTART_VERIFIED=PASS
- FIRMWARE_LOGICAL_X=0.0
- FIRMWARE_LOGICAL_Y=0.0
- FIRMWARE_LOGICAL_Z=0.0
- REAL_PROBE_RESULT=COMPLETE
- PROBE_SECONDS=0.373
- REAL_SERIAL_HOOK_ROUNDTRIP=PASS
- POSITION_RESPONSE_CORRELATION=PASS
