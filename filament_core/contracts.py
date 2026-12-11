"""Dependency-free foundational domain contracts.

This module deliberately performs no database, network or file access.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum


SQLITE_INT_MAX = 2**63 - 1
MICROGRAMS_PER_GRAM = 1_000_000
MAX_GRAMS = Decimal("9223372036854.775807")


def _positive_id(value: int, field: str) -> None:
    if type(value) is not int:
        raise TypeError(f"{field} must be an integer")

    if not 1 <= value <= SQLITE_INT_MAX:
        raise ValueError(f"{field} is outside the valid range")


def grams_to_micrograms(value: str | int | Decimal) -> int:
    """Convert nonnegative grams to exact integer micrograms.

    Reject binary floats, unknown values, negative weights,
    sub-microgram precision and SQLite integer overflow.
    """

    if type(value) not in (str, int, Decimal):
        raise TypeError(
            "Weight must be supplied as str, int or Decimal"
        )

    try:
        grams = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Invalid weight") from exc

    if not grams.is_finite():
        raise ValueError("Weight must be finite")

    if grams < 0:
        raise ValueError("Weight must not be negative")

    if grams > MAX_GRAMS:
        raise OverflowError("Weight exceeds SQLite integer range")

    if grams == 0:
        return 0

    if grams.adjusted() < -6:
        raise ValueError("Weight has sub-microgram precision")

    numerator, denominator = grams.as_integer_ratio()

    micrograms, remainder = divmod(
        numerator * MICROGRAMS_PER_GRAM,
        denominator,
    )

    if remainder:
        raise ValueError("Weight has sub-microgram precision")

    if micrograms > SQLITE_INT_MAX:
        raise OverflowError("Weight exceeds SQLite integer range")

    return micrograms


def micrograms_to_grams(value: int) -> Decimal:
    """Convert integer micrograms to Decimal grams without rounding."""

    if type(value) is not int:
        raise TypeError("Micrograms must be an integer")

    if not 0 <= value <= SQLITE_INT_MAX:
        raise ValueError("Micrograms are outside the valid range")

    whole, fractional = divmod(value, MICROGRAMS_PER_GRAM)

    return Decimal(f"{whole}.{fractional:06d}")


@dataclass(frozen=True, slots=True)
class RollNumber:
    """Permanent human-readable roll number.

    Actual allocation and uniqueness enforcement belong to the database.
    """

    serial: int

    def __post_init__(self) -> None:
        _positive_id(self.serial, "roll serial")

    def __str__(self) -> str:
        return f"F{self.serial:04d}"

    @classmethod
    def parse(cls, value: str) -> RollNumber:
        if not isinstance(value, str):
            raise TypeError("Roll number must be a string")

        if not re.fullmatch(r"F[0-9]{4,19}", value):
            raise ValueError("Invalid roll number format")

        result = cls(int(value[1:]))

        if str(result) != value:
            raise ValueError("Roll number is not canonical")

        return result


class ValueOrigin(StrEnum):
    """Origin of a value, independent of calibration confirmation."""

    MANUFACTURER = "manufacturer"
    MEASURED = "measured"
    MANUAL = "manual"
    IMPORTED = "imported"


class CalibrationStatus(StrEnum):
    """Explicit calibration lifecycle state."""

    DRAFT = "draft"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


@dataclass(frozen=True, slots=True)
class CalibrationScope:
    """Identity of a roll-specific calibration target."""

    spool_id: int
    printer_id: int
    nozzle_config_id: int

    def __post_init__(self) -> None:
        _positive_id(self.spool_id, "spool_id")
        _positive_id(self.printer_id, "printer_id")
        _positive_id(self.nozzle_config_id, "nozzle_config_id")
