"""Offline safety rules. Not a physical printer approval."""

from decimal import Decimal
import math

from .core import motor_steps


class Rejected(ValueError):
    """Invalid or currently unavailable user action."""


class SafetyError(RuntimeError):
    """Unsafe or uncertain printer state."""


def require(condition, message):
    if not condition:
        raise SafetyError(message)


def validate_temperature(tool, bed):
    # Provisional simulation limits, not live hardware limits.
    for value, maximum in ((tool, 250), (bed, 100)):
        if type(value) is not int:
            raise Rejected("Integer temperature required")

        if not 0 <= value <= maximum:
            raise Rejected("Temperature outside simulation limits")

    return tool, bed


def step_to_centi(value, steps_per_mm):
    try:
        motor_steps(value, steps_per_mm)
        return int(Decimal(str(value)) * 100)
    except (ValueError, ArithmeticError) as exc:
        raise Rejected("Unsupported Z step") from exc


def validate_measurement(value):
    if type(value) not in (int, float):
        raise Rejected("Numeric measurement required")

    if not math.isfinite(value):
        raise Rejected("Non-finite measurement")

    # Simulation-only measurement envelope.
    if not 0 <= value <= 2:
        raise Rejected("Measurement outside simulation range")

    return float(value)


def validate_snapshot(snapshot, size=25):
    if not isinstance(snapshot, dict):
        raise SafetyError("Invalid mesh snapshot")

    if set(snapshot) != {"values", "offset"}:
        raise SafetyError("Unexpected mesh snapshot fields")

    values = snapshot["values"]

    if not isinstance(values, list) or len(values) != size:
        raise SafetyError("Unexpected mesh dimensions")

    for value in values + [snapshot["offset"]]:
        if type(value) not in (int, float):
            raise SafetyError("Invalid mesh value type")

        if not math.isfinite(value):
            raise SafetyError("Non-finite mesh value")

    return snapshot


def temperature_stable(actual, targets, tolerance=2):
    return all(
        target == 0 or abs(value - target) <= tolerance
        for value, target in zip(actual, targets)
    )
