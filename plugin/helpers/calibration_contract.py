"""Read-only interpretation of the existing MAT05 calibration records."""

from dataclasses import dataclass
from datetime import datetime
from collections.abc import Mapping
from typing import Optional
import json
import math
import re


VERSION = 1

RESULT_PREFIX = "Heat-Tower Ergebnis:"
DATE_PREFIX = "Kalibriert am:"

RESULT_PATTERN = re.compile(
    r"Heat-Tower Ergebnis: ([0-9]{3}) C"
)

PENDING_LABELS = {
    "Unkalibriert",
    "Kalibrierung spaeter",
    "Heat-Tower geplant: Schnell",
    "Heat-Tower geplant: Vollstaendig",
}


@dataclass(frozen=True)
class Calibration:
    status: str
    reason: str
    nozzle_temperature: Optional[int] = None
    calibrated_at: Optional[str] = None
    bed_calibrated: bool = False

    @property
    def confirmed(self):
        return self.status == "CONFIRMED"


def field(model, name, default=None):
    if isinstance(model, Mapping):
        return model.get(name, default)

    return getattr(model, name, default)


def parse_labels(value):
    if value is None:
        return ()

    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return None

    if not isinstance(value, (list, tuple)):
        return None

    if any(not isinstance(item, str) for item in value):
        return None

    return tuple(value)


def integer_temperature(value):
    if isinstance(value, bool):
        return None

    if not isinstance(value, (int, float, str)):
        return None

    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None

    if not math.isfinite(number):
        return None

    if not 150 <= number <= 250:
        return None

    if number != int(number):
        return None

    return int(number)


def parse_timestamp(value):
    try:
        parsed = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )
    except (ValueError, TypeError, OverflowError):
        return None

    if parsed.tzinfo is None:
        return None

    if parsed.utcoffset() is None:
        return None

    return parsed.isoformat()


def read_calibration(model):
    """Read existing records without writing to SpoolManager."""

    if model is None:
        return Calibration("BLOCK", "NO_SPOOL")

    active = field(model, "isActive")
    template = field(model, "isTemplate")

    if active is False or type(active) is int and active == 0:
        return Calibration("BLOCK", "INACTIVE_SPOOL")

    if template is True or type(template) is int and template == 1:
        return Calibration("BLOCK", "TEMPLATE_SPOOL")

    if not (
        active is True
        or type(active) is int and active == 1
    ):
        return Calibration("REVIEW", "ACTIVE_STATUS_UNKNOWN")

    if not (
        template is False
        or type(template) is int and template == 0
    ):
        return Calibration("REVIEW", "TEMPLATE_STATUS_UNKNOWN")

    labels = parse_labels(field(model, "labels"))

    if labels is None:
        return Calibration("REVIEW", "INVALID_LABELS")

    if "Leer" in labels:
        return Calibration("BLOCK", "EMPTY_SPOOL")

    remaining = field(model, "remainingWeight")

    if remaining is not None:
        if isinstance(remaining, bool):
            return Calibration("REVIEW", "INVALID_REMAINING_WEIGHT")

        try:
            remaining = float(remaining)
        except (ValueError, TypeError, OverflowError):
            return Calibration("REVIEW", "INVALID_REMAINING_WEIGHT")

        if not math.isfinite(remaining):
            return Calibration("REVIEW", "INVALID_REMAINING_WEIGHT")

        if remaining <= 0:
            return Calibration("BLOCK", "EMPTY_SPOOL")

    results = [
        item for item in labels
        if item.startswith(RESULT_PREFIX)
    ]

    dates = [
        item for item in labels
        if item.startswith(DATE_PREFIX)
    ]

    confirmed_count = labels.count("Kalibriert")

    if not confirmed_count:
        if results or dates:
            return Calibration(
                "REVIEW", "INCOMPLETE_CALIBRATION_RECORD"
            )

        return Calibration(
            "UNCALIBRATED", "NO_CONFIRMED_HEAT_TOWER"
        )

    if confirmed_count != 1:
        return Calibration("REVIEW", "DUPLICATE_CONFIRMATION")

    if any(item in PENDING_LABELS for item in labels):
        return Calibration("REVIEW", "CONFLICTING_CALIBRATION_LABELS")

    if len(results) != 1 or len(dates) != 1:
        return Calibration(
            "REVIEW", "INCOMPLETE_OR_DUPLICATE_CALIBRATION_RECORD"
        )

    match = RESULT_PATTERN.fullmatch(results[0])

    if match is None:
        return Calibration("REVIEW", "INVALID_HEAT_TOWER_RESULT")

    temperature = integer_temperature(match.group(1))
    stored_temperature = integer_temperature(
        field(model, "temperature")
    )

    if temperature is None:
        return Calibration("REVIEW", "INVALID_HEAT_TOWER_TEMPERATURE")

    if stored_temperature != temperature:
        return Calibration(
            "REVIEW", "STORED_TEMPERATURE_MISMATCH"
        )

    timestamp = parse_timestamp(
        dates[0][len(DATE_PREFIX):].strip()
    )

    if timestamp is None:
        return Calibration("REVIEW", "INVALID_CALIBRATION_TIMESTAMP")

    return Calibration(
        "CONFIRMED",
        "EXISTING_MAT05_HEAT_TOWER_RECORD",
        nozzle_temperature=temperature,
        calibrated_at=timestamp,
        bed_calibrated=False,
    )
