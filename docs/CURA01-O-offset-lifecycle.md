# CURA01-O - Job-scoped offset lifecycle

Offline state machine for the ownership of a normal print's
temperature correction.

## State transitions

IDLE -> APPLY_PENDING -> ARMED -> START_PENDING -> ACTIVE

ACTIVE -> PAUSED -> ACTIVE

Terminal events request RESET_PENDING or return to IDLE
when zero offsets have already been verified.

Uncertain application, reset, ownership or connection state
requires RECOVERY.

The state machine binds an offset plan to a job identity,
G-code SHA256 and spool database ID.

The Cura bed temperature remains unchanged.

Pause retains the correction. Terminal events may propose
a reset only when the printer is idle and the observed
offset matches the owned value.

Unknown or foreign offsets must not be overwritten.

Heat-Tower baseline checking does not authorize or modify
the existing Heat-Tower workflow.

## Runtime requirements

This module contains no printer access, persistence,
physical authorization or OctoPrint event registration.

Before productive use, the runtime must implement:

- Serialized and exclusive start/offset operations.
- Verified native offset application and readback.
- Trusted job and file identity.
- Revalidation of selected spool and file at start.
- Persistent ownership and restart recovery.
- Reliable handling of terminal events before idle state.
- Resume validation before the printer resumes.
- Protection against concurrent external offset changes.
- Trusted Heat-Tower identity and unchanged calibration flow.
- User-facing recovery and conflict messages.

Matching numeric offset values alone do not prove exclusive
ownership. The runtime must establish ownership separately.

A READY_OFFLINE transition never authorizes physical printing.
