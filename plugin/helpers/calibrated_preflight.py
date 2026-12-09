"""Connect existing MAT05 calibration records to offline preflight.

No printer calls, database writes or physical print authorization.
"""

from collections.abc import Mapping
from dataclasses import replace
import hashlib
import re


VERSION = 1

HEATING = re.compile(
    rb"^\s*M(?:104|109|140|190)\b", re.I
)

POSSIBLE_HEATING = re.compile(
    rb"^\s*(?:N\d+\s*)?M(?:104|109|140|190)"
    rb"(?=\s|[A-Z]|$)", re.I
)

SUPPORTED_HEATING = re.compile(
    rb"^M(?:104|109|140|190)"
    rb"(?:\s+T0)?"
    rb"\s+[SR][+-]?(?:\d+(?:\.\d*)?|\.\d+)"
    rb"(?:\s+T0)?\s*$"
)


def field(model, key, default=None):
    if isinstance(model, Mapping):
        return model.get(key, default)

    return getattr(model, key, default)


def prepare(
    raw,
    selection,
    spool_model,
    registry,
    material_core,
    adapter,
    policy,
    calibration_contract,
    material_preflight,
    *,
    strict_inspection=None,
    spoolmanager_offsets_enabled=None,
    current_offsets=None,
    tool_limits=None,
    bed_limits=None,
    reserve_length_mm=0,
    length_inventory_verified=False,
):
    def result(status, reason):
        return material_preflight.Preflight(
            status,
            reason,
            sha256=(
                hashlib.sha256(raw).hexdigest()
                if isinstance(raw, bytes)
                else None
            ),
        )

    if (
        not isinstance(raw, bytes)
        or not raw
        or len(raw) > material_core.MAX_BYTES
    ):
        return result("REVIEW", "INVALID_GCODE_INPUT")

    if selection is None:
        return result("REVIEW", "SPOOL_SELECTION_UNKNOWN")

    if selection.status != "AVAILABLE":
        return result(selection.status, selection.reason)

    spool = selection.spool

    if spool is None or spool_model is None:
        return result("REVIEW", "SPOOL_SNAPSHOT_MISSING")

    try:
        fresh_snapshot = adapter.snapshot(spool_model)
    except Exception:
        return result("REVIEW", "SPOOL_SNAPSHOT_FAILED")

    if fresh_snapshot != spool:
        return result("REVIEW", "SPOOL_SNAPSHOT_CHANGED")

    calibration = calibration_contract.read_calibration(
        spool_model
    )

    if calibration.status == "BLOCK":
        return result("BLOCK", calibration.reason)

    code = field(spool_model, "code")

    if not isinstance(code, str) or not code.strip():
        return result("REVIEW", "ROLL_CODE_MISSING")

    if not isinstance(registry, Mapping):
        return result("REVIEW", "ROLL_REGISTRY_UNKNOWN")

    entry = registry.get(code)

    if not isinstance(entry, Mapping):
        return result("REVIEW", "ROLL_REGISTRY_ENTRY_MISSING")

    if (
        entry.get("state") != "registered"
        or str(entry.get("databaseId"))
        != str(spool.database_id)
    ):
        return result("REVIEW", "ROLL_REGISTRY_IDENTITY_MISMATCH")

    if not isinstance(strict_inspection, Mapping):
        return result("REVIEW", "STRICT_INSPECTION_REQUIRED")

    if strict_inspection.get("sha256") != hashlib.sha256(
        raw
    ).hexdigest():
        return result("REVIEW", "STRICT_INSPECTION_DIGEST_MISMATCH")

    if (
        strict_inspection.get("status") != "INSPECTED"
        or strict_inspection.get("issues") != []
        or strict_inspection.get("print_authorized") is not False
    ):
        return result("REVIEW", "STRICT_INSPECTION_NOT_CLEAR")

    for line in raw.splitlines():
        command = line.split(b";", 1)[0].strip()

        if POSSIBLE_HEATING.match(command):
            if (
                not HEATING.match(command)
                or not SUPPORTED_HEATING.fullmatch(command)
            ):
                return result(
                    "REVIEW", "NATIVE_OFFSET_SYNTAX_UNVERIFIED"
                )

    markers, temperatures, issues = (
        material_preflight.read_markers(raw)
    )

    if issues:
        return result("REVIEW", "CURA_METADATA_INVALID")

    if not calibration.confirmed:
        payload = None
    else:
        if "MV_BED_TEMP" not in temperatures:
            return result("REVIEW", "CURA_BED_REFERENCE_MISSING")

        payload = {
            "confirmed": True,
            "spool_id": spool.database_id,
            "material": spool.material,
            "nozzle_temperature": calibration.nozzle_temperature,

            # Preserve the Cura bed reference.
            # This is not a calibrated bed temperature.
            "bed_temperature": temperatures["MV_BED_TEMP"],
        }

    plan = material_preflight.preflight(
        raw,
        selection,
        material_core,
        adapter,
        policy,
        calibration=payload,
        spoolmanager_offsets_enabled=spoolmanager_offsets_enabled,
        current_offsets=current_offsets,
        tool_limits=tool_limits,
        bed_limits=bed_limits,
        reserve_length_mm=reserve_length_mm,
        length_inventory_verified=length_inventory_verified,
    )

    if (
        plan.status == "READY_OFFLINE"
        and plan.bed_offset != 0
    ):
        return replace(
            plan,
            status="REVIEW",
            reason="UNEXPECTED_BED_OFFSET",
            tool_offset=None,
            bed_offset=None,
            print_authorized=False,
        )

    if plan.print_authorized is not False:
        return result("REVIEW", "UNEXPECTED_AUTHORIZATION")

    return plan
