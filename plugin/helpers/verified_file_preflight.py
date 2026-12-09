"""Server-side file inspection and calibrated offline preflight.

The same immutable byte snapshot is inspected by both parsers.
No physical print authorization or printer access.
"""

import hashlib
import os
import stat
import tempfile
from pathlib import Path


VERSION = 1


def prepare_file(
    path,
    selection,
    spool_model,
    registry,
    material_core,
    adapter,
    policy,
    calibration_contract,
    material_preflight,
    calibrated_preflight,
    strict_inspector,
    **options,
):
    def review(reason, digest=None):
        return material_preflight.Preflight(
            "REVIEW",
            reason,
            sha256=digest,
        )

    if "strict_inspection" in options:
        return review("EXTERNAL_INSPECTION_NOT_ACCEPTED")

    try:
        path = Path(path)

        if path.is_symlink() or not path.is_file():
            return review("INVALID_GCODE_FILE")

        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())

            if not stat.S_ISREG(before.st_mode):
                return review("INVALID_GCODE_FILE")

            if not 0 < before.st_size <= material_core.MAX_BYTES:
                return review("INVALID_GCODE_SIZE")

            raw = stream.read(material_core.MAX_BYTES + 1)
            after = os.fstat(stream.fileno())

        if not raw or len(raw) > material_core.MAX_BYTES:
            return review("INVALID_GCODE_SIZE")

        if (
            before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or len(raw) != after.st_size
        ):
            return review("GCODE_CHANGED_DURING_READ")

    except (OSError, ValueError, TypeError):
        return review("GCODE_READ_FAILED")

    digest = hashlib.sha256(raw).hexdigest()

    # The strict inspector accepts a filesystem path.
    # Inspect a private temporary copy of the exact bytes
    # passed to the existing material preflight.
    try:
        with tempfile.TemporaryDirectory(
            prefix="mv-preflight-"
        ) as directory:
            snapshot = Path(directory) / "snapshot.gcode"
            snapshot.write_bytes(raw)

            inspection = strict_inspector.inspect_gcode(
                snapshot,
                policy,
            )

    except Exception:
        return review("STRICT_INSPECTION_FAILED", digest)

    if not isinstance(inspection, dict):
        return review("STRICT_INSPECTION_INVALID", digest)

    if inspection.get("sha256") != digest:
        return review("STRICT_INSPECTION_DIGEST_MISMATCH", digest)

    try:
        result = calibrated_preflight.prepare(
            raw,
            selection,
            spool_model,
            registry,
            material_core,
            adapter,
            policy,
            calibration_contract,
            material_preflight,
            strict_inspection=inspection,
            **options,
        )
    except Exception:
        return review("CALIBRATED_PREFLIGHT_FAILED", digest)

    if result.print_authorized is not False:
        return review("UNEXPECTED_AUTHORIZATION", digest)

    if result.status == "READY_OFFLINE":
        if result.sha256 != digest:
            return review("PREFLIGHT_DIGEST_MISMATCH", digest)

    return result
