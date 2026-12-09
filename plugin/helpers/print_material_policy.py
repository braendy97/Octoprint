"""Offline material compatibility and temperature planning.

This module does not communicate with a printer, modify G-code,
select spools, or start jobs.
"""

import math
import re
from dataclasses import dataclass
from typing import Optional


KNOWN_MATERIALS = {
    "PLA",
    "PLA+",
    "PLA SILK",
    "PLA MATTE",
    "PETG",
    "ABS",
    "ASA",
    "TPU",
    "TPE",
    "PA",
    "PC",
    "PVA",
    "HIPS",
    "PP",
}

ALIASES = {
    "PLA PLUS": "PLA+",
    "PLA+": "PLA+",
    "SILK PLA": "PLA SILK",
    "MATTE PLA": "PLA MATTE",
    "PET-G": "PETG",
    "NYLON": "PA",
}

MATERIAL_MARKER = re.compile(
    r"^\s*;\s*MV_MATERIAL_TYPE\s*=\s*(.*?)\s*$",
    re.IGNORECASE,
)

DIAMETER_MARKER = re.compile(
    r"^\s*;\s*MV_FILAMENT_DIAMETER\s*=\s*(.*?)\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Decision:
    status: str
    reason: str


@dataclass(frozen=True)
class TemperaturePlan:
    status: str
    reason: str
    tool_offset: Optional[float] = None
    bed_offset: Optional[float] = None


def number(value):
    if isinstance(value, bool):
        return None

    if not isinstance(value, (int, float)):
        return None

    try:
        value = float(value)
    except (ValueError, OverflowError):
        return None

    if not math.isfinite(value):
        return None

    return value


def normalize_material(value):
    if not isinstance(value, str):
        return None

    value = " ".join(value.strip().upper().split())
    value = ALIASES.get(value, value)

    if value not in KNOWN_MATERIALS:
        return None

    return value


def parse_material_markers(lines):
    materials = set()
    diameters = set()
    invalid = False

    for line in lines:
        if not isinstance(line, str):
            invalid = True
            continue

        material_match = MATERIAL_MARKER.fullmatch(line)

        if material_match:
            material = normalize_material(
                material_match.group(1)
            )

            if material is None:
                invalid = True
            else:
                materials.add(material)

        diameter_match = DIAMETER_MARKER.fullmatch(line)

        if diameter_match:
            try:
                diameter = number(
                    float(diameter_match.group(1))
                )
            except (ValueError, OverflowError):
                diameter = None

            if diameter is None or diameter <= 0:
                invalid = True
            else:
                diameters.add(diameter)

    if invalid or len(materials) > 1 or len(diameters) > 1:
        return {
            "status": "REVIEW",
            "reason": "INVALID_OR_CONFLICTING_METADATA",
            "material": None,
            "diameter": None,
        }

    return {
        "status": "KNOWN" if materials else "UNKNOWN",
        "reason": (
            "EXPLICIT_MATERIAL_MARKER"
            if materials
            else "MATERIAL_MARKER_MISSING"
        ),
        "material": next(iter(materials), None),
        "diameter": next(iter(diameters), None),
    }


def evaluate_material(
    *,
    sliced_material,
    spool_material,
    spool_selected,
    sliced_diameter=None,
    spool_diameter=None,
    required_g=None,
    remaining_g=None,
    reserve_g=0,
    spool_empty=False,
):
    if spool_selected is not True:
        return Decision("BLOCK", "NO_SELECTED_SPOOL")

    if spool_empty is True:
        return Decision("BLOCK", "SPOOL_EMPTY")

    if spool_empty is not False:
        return Decision("REVIEW", "INVALID_SPOOL_STATE")

    sliced = normalize_material(sliced_material)
    spool = normalize_material(spool_material)

    if sliced is None:
        return Decision("REVIEW", "SLICED_MATERIAL_UNKNOWN")

    if spool is None:
        return Decision("REVIEW", "SPOOL_MATERIAL_UNKNOWN")

    if sliced != spool:
        return Decision("BLOCK", "MATERIAL_MISMATCH")

    sliced_d = number(sliced_diameter)
    spool_d = number(spool_diameter)

    if (
        sliced_d is None
        or spool_d is None
        or sliced_d <= 0
        or spool_d <= 0
    ):
        return Decision("REVIEW", "DIAMETER_UNKNOWN")

    if abs(sliced_d - spool_d) > 0.000001:
        return Decision("BLOCK", "DIAMETER_MISMATCH")

    required = number(required_g)
    remaining = number(remaining_g)
    reserve = number(reserve_g)

    if (
        required is None
        or remaining is None
        or reserve is None
        or required <= 0
        or remaining < 0
        or reserve < 0
    ):
        return Decision("REVIEW", "FILAMENT_AMOUNT_UNKNOWN")

    if remaining < required + reserve:
        return Decision("BLOCK", "INSUFFICIENT_FILAMENT")

    return Decision("ALLOW", "MATERIAL_COMPATIBLE")


def plan_temperature_offsets(
    *,
    material_decision,
    sliced_tool,
    sliced_bed,
    calibrated_tool,
    calibrated_bed,
    calibration_confirmed,
    tool_targets,
    bed_targets,
    tool_limits,
    bed_limits,
):
    if not isinstance(material_decision, Decision):
        return TemperaturePlan("BLOCK", "INVALID_DECISION")

    if material_decision.status != "ALLOW":
        return TemperaturePlan(
            material_decision.status,
            material_decision.reason,
        )

    if calibration_confirmed is not True:
        return TemperaturePlan(
            "REVIEW", "CALIBRATION_NOT_CONFIRMED"
        )

    values = [
        number(sliced_tool),
        number(sliced_bed),
        number(calibrated_tool),
        number(calibrated_bed),
    ]

    if any(value is None for value in values):
        return TemperaturePlan(
            "REVIEW", "TEMPERATURE_UNKNOWN"
        )

    st, sb, ct, cb = values

    if st <= 0 or ct <= 0 or sb < 0 or cb < 0:
        return TemperaturePlan(
            "BLOCK", "INVALID_TEMPERATURE"
        )

    if (sb == 0) != (cb == 0):
        return TemperaturePlan(
            "REVIEW", "BED_HEATING_MODE_CHANGED"
        )

    tool_offset = ct - st
    bed_offset = cb - sb

    for name, targets, limits, offset, reference in (
        (
            "TOOL", tool_targets,
            tool_limits, tool_offset, st
        ),
        (
            "BED", bed_targets,
            bed_limits, bed_offset, sb
        ),
    ):
        if not isinstance(limits, (tuple, list)):
            return TemperaturePlan(
                "REVIEW", name + "_LIMITS_UNKNOWN"
            )

        if len(limits) != 2:
            return TemperaturePlan(
                "REVIEW", name + "_LIMITS_UNKNOWN"
            )

        lower, upper = map(number, limits)

        if (
            lower is None
            or upper is None
            or lower < 0
            or upper < lower
        ):
            return TemperaturePlan(
                "REVIEW", name + "_LIMITS_INVALID"
            )

        if not isinstance(targets, (tuple, list)):
            return TemperaturePlan(
                "REVIEW", name + "_TARGETS_UNKNOWN"
            )

        if not targets:
            return TemperaturePlan(
                "REVIEW", name + "_TARGETS_UNKNOWN"
            )

        validated = [number(target) for target in targets]

        if any(target is None for target in validated):
            return TemperaturePlan(
                "REVIEW", name + "_TARGETS_INVALID"
            )

        if reference not in validated:
            return TemperaturePlan(
                "REVIEW", name + "_REFERENCE_NOT_FOUND"
            )

        for target in validated:
            if target == 0:
                continue

            if target < 0:
                return TemperaturePlan(
                    "BLOCK", name + "_TARGET_INVALID"
                )

            corrected = target + offset

            if (
                corrected <= 0
                or corrected < lower
                or corrected > upper
            ):
                return TemperaturePlan(
                    "BLOCK", name + "_LIMIT_EXCEEDED"
                )

    return TemperaturePlan(
        "ALLOW",
        "OFFSETS_VALIDATED",
        tool_offset,
        bed_offset,
    )


def project_target(target, offset):
    """Calculate expected target without sending any command."""

    target = number(target)
    offset = number(offset)

    if target is None or offset is None or target < 0:
        raise ValueError("Invalid temperature")

    if target == 0:
        return 0.0

    result = target + offset

    if not math.isfinite(result) or result <= 0:
        raise ValueError("Invalid corrected temperature")

    return result