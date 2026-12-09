# CURA01-P2-D2-B1 - Read-only job identity

## Scope

ReadOnlyJobSource extends verified_file_preflight.py.

It reads a native local job descriptor, resolves its
canonical path through a file manager, reads the actual
G-code file and observes the selected SpoolManager roll.

The job identity includes:

- Local canonical G-code path.
- SHA256 of the actual file.
- Selected roll ID and roll code.
- Material and inventory snapshot.
- Calibration status, temperature and timestamp.
- The corresponding registry entry.

Fresh preflight checks identity before and after the
existing verified file inspection.

No physical print authorization is returned.

## Restrictions

Only canonical local .gcode files are supported.
External storage and linked paths are rejected.

The selected spool API and registry reader are injected.
The production plugin is not modified or connected.

The tests use real temporary G-code files, the existing
parsers, and simulated native printer entry points.

The complete pre-start fingerprint includes inventory.
It must not be used unchanged to identify a running
job after normal filament consumption.

## Remaining work

- Actual production provider registration.
- Verified native connection dispatch and rejection.
- Immutable execution boundary.
- Separate active-job identity and resume semantics.
- Event ordering and cleanup.
- External offset writer coordination.
- Heat-Tower trusted workflow routing.
- Controlled live acceptance.

Repeated reads reduce stale-data risks but do not
eliminate the final check-to-execution race.

No production printer.factory hook is registered.


## R2 - Cross-platform file metadata verification

Path metadata is compared only with subsequent path
metadata. Descriptor metadata is compared with subsequent
descriptor metadata, including a second handle opened
while the original handle remains open.

Different representations of file identifiers between
Windows path and descriptor APIs do not themselves
indicate a file replacement.

File size, SHA256, regular-file checks, link rejection
and independent identity revalidation remain required.

A missing or unreadable file during the final preflight
identity check returns REVIEW with a specific reason.

Three additional regression cases cover:

- Stable file identity with different API representations.
- Changed identity on the second descriptor.
- Removal of the file during preflight.

This does not eliminate the check-to-execution race.
Production integration remains disabled.
