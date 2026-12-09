# CURA01-M - Calibrated preflight integration

Connect the existing calibration reader and spool registry
to the existing unified material preflight.

The selected spool and the fresh model must agree.
The registered roll identity must match the database ID.
The strict inspection must match the same G-code digest.

A confirmed MAT05 nozzle temperature may be used for
offline temperature offset planning.

The Cura bed temperature remains unchanged.
No bed calibration is inferred from a nozzle Heat-Tower.

Native serial offset syntax is checked conservatively.
Unusual heating commands require review.

No database writes, physical authorization, printer commands,
runtime installation or offset changes are performed.

The strict inspection is an input contract in this package.
The runtime must generate it itself from the actual file.
It must never trust an inspection supplied by a browser.

Remaining work includes runtime spool lookup, start-path
interception, offset ownership, reset and recovery handling,
trusted Heat-Tower identity and physical acceptance.

Dependency verification uses the exact Git blobs verified
in CURA01-M-R2. No dependency content was changed to resolve
the incorrect SHA256 reference in the original script.
