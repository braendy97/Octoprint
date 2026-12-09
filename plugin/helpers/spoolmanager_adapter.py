"""Read-only adapter for SpoolManager 1.7.8.

No printer commands, database writes or offset changes.
"""

from dataclasses import dataclass
from collections.abc import Mapping
from typing import Optional
import math

VERSION = 1


@dataclass(frozen=True)
class SpoolSnapshot:
    database_id: Optional[int] = None
    display_name: str = ""
    vendor: str = ""
    material: str = ""
    active: Optional[bool] = None
    template: Optional[bool] = None
    diameter_mm: Optional[float] = None
    density_g_cm3: Optional[float] = None
    total_weight_g: Optional[float] = None
    used_weight_g: Optional[float] = None
    remaining_weight_g: Optional[float] = None
    total_length_mm: Optional[float] = None
    used_length_mm: Optional[float] = None
    remaining_length_mm: Optional[float] = None
    nozzle_temperature: Optional[float] = None
    bed_temperature: Optional[float] = None
    existing_nozzle_offset: Optional[float] = None
    existing_bed_offset: Optional[float] = None
    existing_chamber_offset: Optional[float] = None
    calibration_confirmed: bool = False
    empty: bool = False
    issues: tuple = ()


@dataclass(frozen=True)
class Selection:
    status: str
    reason: str
    spool: Optional[SpoolSnapshot] = None


@dataclass(frozen=True)
class QuantityResult:
    status: str
    reason: str
    required_g: Optional[float] = None
    remaining_g: Optional[float] = None
    required_mm: Optional[float] = None
    remaining_mm: Optional[float] = None


def field(model, key, default=None):
    if isinstance(model, Mapping):
        return model.get(key, default)
    return getattr(model, key, default)


def numeric(value):
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float, str)):
        return None
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def nonnegative(value):
    result = numeric(value)
    return result if result is not None and result >= 0 else None


def positive(value):
    result = numeric(value)
    return result if result is not None and result > 0 else None


def boolean(value):
    if type(value) is bool:
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    return None


def database_id(value):
    return value if type(value) is int and value > 0 else None


def text(value):
    return value.strip() if isinstance(value, str) else ""


def snapshot(model):
    if model is None:
        raise ValueError("Missing spool model")

    issues = []

    spool_id = database_id(field(model, "databaseId"))
    active = boolean(field(model, "isActive"))
    template = boolean(field(model, "isTemplate"))

    if spool_id is None:
        issues.append("INVALID_SPOOL_ID")
    if active is None:
        issues.append("ACTIVE_STATUS_UNKNOWN")
    if template is None:
        issues.append("TEMPLATE_STATUS_UNKNOWN")

    material = text(field(model, "material"))

    if not material:
        issues.append("MATERIAL_UNKNOWN")

    diameter = positive(field(model, "diameter"))

    if diameter is None or not 1.0 <= diameter <= 3.0:
        diameter = None
        issues.append("DIAMETER_UNKNOWN_OR_INVALID")

    density = positive(field(model, "density"))

    if density is None:
        issues.append("DENSITY_UNKNOWN")

    weights = {}

    for name in ("totalWeight", "usedWeight", "remainingWeight"):
        raw = field(model, name)
        weights[name] = nonnegative(raw)

        if raw is not None and weights[name] is None:
            issues.append("INVALID_WEIGHT_FIELD")

    total = weights["totalWeight"]
    used = weights["usedWeight"]
    stored = weights["remainingWeight"]

    calculated = None

    if total is not None and used is not None:
        if used > total:
            issues.append("WEIGHT_INCONSISTENT")
            calculated = 0.0
        else:
            calculated = total - used

    if stored is not None and calculated is not None:
        remaining = min(stored, calculated)

        if abs(stored - calculated) > 0.1:
            issues.append("REMAINING_WEIGHT_CONFLICT")

    elif stored is not None:
        remaining = stored
    else:
        remaining = calculated

    if remaining is None:
        issues.append("REMAINING_WEIGHT_UNKNOWN")

    total_length = nonnegative(field(model, "totalLength"))
    used_length = nonnegative(field(model, "usedLength"))

    remaining_length = None

    if total_length is not None and used_length is not None:
        if used_length > total_length:
            issues.append("LENGTH_INCONSISTENT")
        else:
            remaining_length = total_length - used_length

    offsets = {}

    for name in (
        "offsetTemperature",
        "offsetBedTemperature",
        "offsetEnclosureTemperature",
    ):
        raw = field(model, name)
        offsets[name] = numeric(raw)

        if raw is not None and offsets[name] is None:
            issues.append("INVALID_EXISTING_OFFSET_" + name)

    return SpoolSnapshot(
        database_id=spool_id,
        display_name=text(field(model, "displayName")),
        vendor=text(field(model, "vendor")),
        material=material,
        active=active,
        template=template,
        diameter_mm=diameter,
        density_g_cm3=density,
        total_weight_g=total,
        used_weight_g=used,
        remaining_weight_g=remaining,
        total_length_mm=total_length,
        used_length_mm=used_length,
        remaining_length_mm=remaining_length,
        nozzle_temperature=positive(field(model, "temperature")),
        bed_temperature=nonnegative(field(model, "bedTemperature")),
        existing_nozzle_offset=offsets["offsetTemperature"],
        existing_bed_offset=offsets["offsetBedTemperature"],
        existing_chamber_offset=offsets["offsetEnclosureTemperature"],
        calibration_confirmed=False,
        empty=remaining is not None and remaining <= 0,
        issues=tuple(sorted(set(issues))),
    )


def selected_spool(plugin, tool_index=0):
    if type(tool_index) is not int or tool_index != 0:
        return Selection("BLOCK", "UNSUPPORTED_TOOL")

    if plugin is None:
        return Selection("REVIEW", "SPOOLMANAGER_UNAVAILABLE")

    loader = getattr(plugin, "loadSelectedSpools", None)

    if not callable(loader):
        return Selection("REVIEW", "SPOOL_API_UNAVAILABLE")

    try:
        models = loader()

        if not isinstance(models, (tuple, list)):
            return Selection("REVIEW", "INVALID_SELECTION_RESPONSE")

        if len(models) == 0 or models[0] is None:
            return Selection("BLOCK", "NO_SELECTED_SPOOL")

        if any(model is not None for model in models[1:]):
            return Selection("BLOCK", "MULTIPLE_TOOLS_SELECTED")

        spool = snapshot(models[0])

    except Exception:
        return Selection("REVIEW", "SPOOL_READ_FAILED")

    if spool.active is False:
        return Selection("BLOCK", "SPOOL_INACTIVE", spool)

    if spool.template is True:
        return Selection("BLOCK", "SPOOL_IS_TEMPLATE", spool)

    if spool.empty:
        return Selection("BLOCK", "SPOOL_EMPTY", spool)

    if (
        spool.database_id is None
        or spool.active is not True
        or spool.template is not False
    ):
        return Selection("REVIEW", "SPOOL_STATUS_UNKNOWN", spool)

    if not spool.material or spool.diameter_mm is None:
        return Selection("REVIEW", "SPOOL_MATERIAL_INCOMPLETE", spool)

    return Selection("AVAILABLE", "SPOOL_SELECTED", spool)


def evaluate_quantity(
    spool,
    required_length_mm,
    material_core,
    *,
    reserve_length_mm=0,
    length_inventory_verified=False,
):
    if spool is None:
        return QuantityResult("BLOCK", "NO_SPOOL")

    if spool.empty or spool.active is False or spool.template is True:
        return QuantityResult("BLOCK", "SPOOL_UNAVAILABLE")

    if (
        spool.active is not True
        or spool.template is not False
        or spool.database_id is None
    ):
        return QuantityResult("REVIEW", "SPOOL_STATUS_UNKNOWN")

    required = positive(required_length_mm)
    reserve = nonnegative(reserve_length_mm)

    if required is None or reserve is None:
        return QuantityResult("REVIEW", "REQUIRED_LENGTH_UNKNOWN")

    required += reserve

    if not math.isfinite(required):
        return QuantityResult("REVIEW", "REQUIRED_LENGTH_INVALID")

    if any(
        issue in spool.issues
        for issue in (
            "WEIGHT_INCONSISTENT",
            "REMAINING_WEIGHT_CONFLICT",
            "INVALID_WEIGHT_FIELD",
        )
    ):
        return QuantityResult(
            "REVIEW",
            "WEIGHT_INVENTORY_CONFLICT",
            required_mm=required,
        )

    if (
        spool.density_g_cm3 is not None
        and spool.diameter_mm is not None
        and spool.remaining_weight_g is not None
    ):
        weight = material_core.estimate_weight_g(
            required,
            spool.diameter_mm,
            spool.density_g_cm3,
        )

        if weight is not None:
            weight = float(weight)

            if math.isfinite(weight) and weight > 0:
                enough = weight <= spool.remaining_weight_g

                return QuantityResult(
                    "SUFFICIENT" if enough else "INSUFFICIENT",
                    "WEIGHT_COMPARISON",
                    required_g=weight,
                    remaining_g=spool.remaining_weight_g,
                    required_mm=required,
                )

    if (
        length_inventory_verified is True
        and spool.remaining_length_mm is not None
        and "LENGTH_INCONSISTENT" not in spool.issues
    ):
        enough = required <= spool.remaining_length_mm

        return QuantityResult(
            "SUFFICIENT" if enough else "INSUFFICIENT",
            "VERIFIED_LENGTH_COMPARISON",
            required_mm=required,
            remaining_mm=spool.remaining_length_mm,
        )

    return QuantityResult(
        "REVIEW",
        "QUANTITY_NOT_VERIFIABLE",
        remaining_g=spool.remaining_weight_g,
        required_mm=required,
    )


def inspect_offset_conflict(
    spool,
    *,
    spoolmanager_offsets_enabled,
    current_offsets,
):
    if spool is None:
        return "REVIEW", "NO_SPOOL"

    if spoolmanager_offsets_enabled is not False:
        return "REVIEW", "SPOOLMANAGER_OFFSET_OWNERSHIP_UNRESOLVED"

    if not isinstance(current_offsets, Mapping):
        return "REVIEW", "CURRENT_OFFSETS_UNKNOWN"

    for key in ("tool0", "bed"):
        if key not in current_offsets:
            return "REVIEW", "CURRENT_OFFSETS_INCOMPLETE"

    for key, raw in current_offsets.items():
        value = numeric(raw)

        if value is None:
            return "REVIEW", "CURRENT_OFFSET_INVALID"

        if value != 0:
            return "REVIEW", "EXISTING_PRINTER_OFFSET"

    if any(
        issue.startswith("INVALID_EXISTING_OFFSET_")
        for issue in spool.issues
    ):
        return "REVIEW", "INVALID_SPOOL_OFFSET"

    return "CLEAR", "NO_ACTIVE_OFFSET_CONFLICT"
