# ORCA01-B - Material Core

## Status

Offline core only. Not connected to OctoPrint print start.
No deployment, printer commands or G-code modifications.

## Material identification

Supported candidate metadata:

- Cura MATERIAL and MATERIAL_TYPE comments.
- OrcaSlicer filament_type comments.
- Shared MV_MATERIAL_TYPE marker.
- Diameter metadata from either slicer.

Actual generated slicer files must still be verified.
Temperatures are never used to infer material identity.

## Compatibility

Exact canonical material match is necessary.
PLA+, Silk PLA, high-speed PLA and fiber-filled materials
are not silently treated as ordinary PLA.

Unknown materials require review.
Conflicting material declarations are blocked.
Manual assignment cannot override known or conflicting metadata.
Persistent manual assignments must later be bound to the file hash.

Missing density is supported. Weight estimates remain unknown
if required input data is missing.

## Temperature safety

Temperature commands are inspected, not rewritten.
Shutdown commands are excluded from positive temperature lists.
Multiple temperature stages and ambiguous commands require review.
The inspection is not a complete G-code parser or safety validator.

Special-job comments are hints only.
They never authorize bypass of print-start validation.

## Pending integration

- Verified Cura and Orca generated sample files.
- Reliable native print-start interception.
- Active spool snapshot and calibrated parameter provenance.
- Printer-specific limits and supported G-code syntax.
- First-layer and normal-layer temperature transformation.
- Original file preservation and derived job lifecycle.
- Heat-Tower verification using trusted preparation records.
- UI messages and persistent material assignments.
- Rest amount policy and consumption verification.
- Integration tests and physical acceptance.

A COMPATIBLE decision is not authorization to start a print.