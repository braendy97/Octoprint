"""Unified offline material preflight.

The material_core module is authoritative for material identity.
The spoolmanager_adapter supplies inventory information.

This module does not authorize or start a physical print.
"""

from dataclasses import dataclass
from typing import Optional
import hashlib
import math
import re

VERSION = 1

MARKER_KEYS = (
    "MV_PROFILE_VERSION",
    "MV_MATERIAL_TYPE",
    "MV_FILAMENT_DIAMETER",
    "MV_NOZZLE_TEMP",
    "MV_BED_TEMP",
    "MV_FIRST_LAYER_NOZZLE_TEMP",
    "MV_FIRST_LAYER_BED_TEMP",
)

MARKER_PATTERN = re.compile(
    r"^\s*;\s*(MV_[A-Z0-9_]+)\s*=\s*(.*?)\s*$"
)


@dataclass(frozen=True)
class Preflight:
    status: str
    reason: str
    sha256: Optional[str] = None
    spool_id: Optional[int] = None
    material: Optional[str] = None
    required_g: Optional[float] = None
    remaining_g: Optional[float] = None
    tool_offset: Optional[float] = None
    bed_offset: Optional[float] = None
    print_authorized: bool = False


def finite(value):
    if value is None or isinstance(value, bool):
        return None

    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None

    return result if math.isfinite(result) else None


def read_markers(raw):
    values = {}
    issues = []

    for line in raw.splitlines():
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError:
            issues.append("INVALID_ENCODING")
            continue

        match = MARKER_PATTERN.match(text)

        if not match:
            continue

        key, value = match.groups()

        if key not in MARKER_KEYS:
            continue

        if key in values:
            issues.append("DUPLICATE_" + key)

        values[key] = value

        if not value or "{" in value or "}" in value:
            issues.append("INVALID_" + key)

    for key in MARKER_KEYS:
        if key not in values:
            issues.append("MISSING_" + key)

    if values.get("MV_PROFILE_VERSION") != "1":
        issues.append("UNSUPPORTED_PROFILE_VERSION")

    temperatures = {}

    for key in MARKER_KEYS[3:]:
        value = finite(values.get(key))

        if value is None or value < 0:
            issues.append("INVALID_" + key)
        else:
            temperatures[key] = value

    return values, temperatures, tuple(sorted(set(issues)))


def preflight(
    raw,
    selection,
    material_core,
    adapter,
    policy,
    *,
    calibration=None,
    spoolmanager_offsets_enabled=None,
    current_offsets=None,
    tool_limits=None,
    bed_limits=None,
    reserve_length_mm=0,
    length_inventory_verified=False,
):
    if not isinstance(raw, bytes):
        return Preflight("REVIEW", "INVALID_GCODE_INPUT")

    if not raw or len(raw) > material_core.MAX_BYTES:
        return Preflight("REVIEW", "INVALID_GCODE_SIZE")

    sha = hashlib.sha256(raw).hexdigest()

    def result(status, reason, **kwargs):
        return Preflight(
            status,
            reason,
            sha256=sha,
            **kwargs,
        )

    if selection is None:
        return result("REVIEW", "SPOOL_SELECTION_UNKNOWN")

    if selection.status != "AVAILABLE":
        return result(
            selection.status,
            selection.reason,
        )

    spool = selection.spool

    if spool is None:
        return result("REVIEW", "SPOOL_SNAPSHOT_MISSING")

    common = {"spool_id": spool.database_id}

    try:
        inspection = material_core.inspect_gcode(raw)
    except Exception:
        return result(
            "REVIEW", "GCODE_INSPECTION_FAILED", **common
        )

    if inspection.sha256 != sha:
        return result(
            "REVIEW", "GCODE_DIGEST_MISMATCH", **common
        )

    if inspection.special_job_hint:
        return result(
            "REVIEW", "SPECIAL_JOB_REQUIRES_TRUSTED_WORKFLOW",
            **common,
        )

    decision = material_core.evaluate(
        inspection,
        spool.material,
        spool.diameter_mm,
        roll_active=spool.active is True,
        roll_archived=spool.template is True or spool.empty,
    )

    if decision.status != "COMPATIBLE":
        return result(
            decision.status,
            decision.reason,
            **common,
        )

    common["material"] = inspection.material

    markers, temperatures, issues = read_markers(raw)

    if issues:
        return result(
            "REVIEW", "CURA_METADATA_INCOMPLETE_OR_INVALID",
            **common,
        )

    marker_material = material_core.normalize_material(
        markers["MV_MATERIAL_TYPE"]
    )

    if marker_material != inspection.material:
        return result(
            "BLOCK", "MATERIAL_METADATA_CONFLICT", **common
        )

    marker_diameter = material_core.parse_diameter(
        markers["MV_FILAMENT_DIAMETER"]
    )

    if (
        marker_diameter is None
        or marker_diameter != inspection.diameter
    ):
        return result(
            "BLOCK", "DIAMETER_METADATA_CONFLICT", **common
        )

    quantity = adapter.evaluate_quantity(
        spool,
        finite(inspection.filament_mm),
        material_core,
        reserve_length_mm=reserve_length_mm,
        length_inventory_verified=length_inventory_verified,
    )

    common["required_g"] = quantity.required_g
    common["remaining_g"] = quantity.remaining_g

    if quantity.status == "INSUFFICIENT":
        return result(
            "BLOCK", "INSUFFICIENT_FILAMENT", **common
        )

    if quantity.status != "SUFFICIENT":
        return result(
            "REVIEW", quantity.reason, **common
        )

    tool_targets = [
        finite(value)
        for value in inspection.nozzle_temperatures
    ]

    bed_targets = [
        finite(value)
        for value in inspection.bed_temperatures
    ]

    if (
        not tool_targets
        or not bed_targets
        or None in tool_targets
        or None in bed_targets
    ):
        return result(
            "REVIEW", "HEATING_TARGETS_UNKNOWN", **common
        )

    tool_normal = temperatures["MV_NOZZLE_TEMP"]
    bed_normal = temperatures["MV_BED_TEMP"]
    tool_first = temperatures["MV_FIRST_LAYER_NOZZLE_TEMP"]
    bed_first = temperatures["MV_FIRST_LAYER_BED_TEMP"]

    if tool_normal <= 0 or tool_first <= 0:
        return result(
            "REVIEW", "INVALID_NOZZLE_REFERENCE", **common
        )

    if (
        tool_normal not in tool_targets
        or tool_first not in tool_targets
        or bed_normal not in bed_targets
        or bed_first not in bed_targets
    ):
        return result(
            "REVIEW", "TEMPERATURE_REFERENCE_MISMATCH",
            **common,
        )

    # Only ordinary single-material temperature schedules
    # are eligible for automatic offset planning.

    if (
        set(tool_targets) - {0, tool_normal, tool_first}
        or set(bed_targets) - {0, bed_normal, bed_first}
    ):
        return result(
            "REVIEW", "NONSTANDARD_TEMPERATURE_SCHEDULE",
            **common,
        )

    offset_status, offset_reason = adapter.inspect_offset_conflict(
        spool,
        spoolmanager_offsets_enabled=spoolmanager_offsets_enabled,
        current_offsets=current_offsets,
    )

    if offset_status != "CLEAR":
        return result(
            "REVIEW", offset_reason, **common
        )

    if calibration is None:
        return result(
            "REVIEW", "CALIBRATION_NOT_VERIFIED", **common
        )

    if not isinstance(calibration, dict):
        return result(
            "REVIEW", "INVALID_CALIBRATION", **common
        )

    if (
        calibration.get("confirmed") is not True
        or type(calibration.get("spool_id")) is not int
        or calibration.get("spool_id") != spool.database_id
        or material_core.normalize_material(
            calibration.get("material")
        ) != inspection.material
    ):
        return result(
            "REVIEW", "CALIBRATION_IDENTITY_MISMATCH",
            **common,
        )

    if tool_limits is None or bed_limits is None:
        return result(
            "REVIEW", "TEMPERATURE_LIMITS_UNVERIFIED",
            **common,
        )

    # Identity and quantity have already been checked
    # by the authoritative core and spool adapter.
    # Do not normalize the material a second time.

    try:
        plan = policy.plan_temperature_offsets(
            material_decision=policy.Decision(
                "ALLOW", "UNIFIED_PREFLIGHT"
            ),
            sliced_tool=tool_normal,
            sliced_bed=bed_normal,
            calibrated_tool=finite(
                calibration.get("nozzle_temperature")
            ),
            calibrated_bed=finite(
                calibration.get("bed_temperature")
            ),
            calibration_confirmed=True,
            tool_targets=tool_targets,
            bed_targets=bed_targets,
            tool_limits=tool_limits,
            bed_limits=bed_limits,
        )
    except Exception:
        return result(
            "REVIEW", "TEMPERATURE_PLANNING_FAILED",
            **common,
        )

    if plan.status != "ALLOW":
        return result(
            plan.status, plan.reason, **common
        )

    return result(
        "READY_OFFLINE",
        "MATERIAL_AND_TEMPERATURE_PLAN_READY",
        tool_offset=plan.tool_offset,
        bed_offset=plan.bed_offset,
        **common,
    )
