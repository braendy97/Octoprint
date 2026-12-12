
"""Application service for manual filament roll registration.

No OctoPrint, SpoolManager, printer, network or HA dependencies.
The caller supplies an already opened filament database connection.

Confirmed parameters reuse the calibration schema without requiring
a physical calibration print or calibration evidence.
"""

from __future__ import annotations

import math
import sqlite3

from collections.abc import Mapping
from decimal import Decimal
from uuid import uuid4

from .contracts import grams_to_micrograms
from .database import transaction
from .database import registration_step
from .labels import LabelRegistry
from .products import ProductCatalogue
from .spools import SpoolRegistry, SpoolError


class RollServiceError(ValueError):
    """Invalid manual roll service operation."""


# Units for the first supported manual print parameters.
# These are validation limits, not recommended print settings.
PARAMETER_RULES = {
    "nozzle_temperature_c": ("C", 0, 500, False),
    "bed_temperature_c": ("C", 0, 200, True),
    "cooling_fan_percent": ("%", 0, 100, True),
    "max_print_speed_mm_s": ("mm/s", 0, 2000, False),
    "flow_percent": ("%", 0, 200, False),
    "retraction_mm": ("mm", 0, 30, True),
    "pressure_advance": ("s", 0, 10, True),
    "max_volumetric_flow_mm3_s": ("mm3/s", 0, 500, False),
}


def positive_id(value, name):
    if type(value) is not int or value < 1:
        raise RollServiceError(
            f"{name} must be a positive integer"
        )
    return value


def required_text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise RollServiceError(f"{name} is required")
    value = value.strip()
    if len(value) > 500:
        raise RollServiceError(f"{name} is too long")
    return value


def optional_text(value, name):
    if value is None:
        return None
    return required_text(value, name)


def validated_parameters(parameters):
    if not isinstance(parameters, Mapping):
        raise RollServiceError(
            "Print parameters must be a mapping"
        )

    result = {}

    for name, value in parameters.items():
        if name not in PARAMETER_RULES:
            raise RollServiceError(
                "Unsupported print parameter"
            )

        if value is None or value == "":
            continue

        if isinstance(value, bool):
            raise RollServiceError(
                "Invalid print parameter value"
            )

        if not isinstance(value, (str, int, float, Decimal)):
            raise RollServiceError(
                "Invalid print parameter type"
            )

        try:
            number = float(value)
        except (ValueError, TypeError, OverflowError):
            raise RollServiceError(
                "Invalid print parameter value"
            ) from None

        unit, low, high, allow_low = PARAMETER_RULES[name]

        if not math.isfinite(number):
            raise RollServiceError(
                "Print parameter must be finite"
            )

        if number < low or number > high:
            raise RollServiceError(
                "Print parameter outside validation range"
            )

        if number == low and not allow_low:
            raise RollServiceError(
                "Print parameter must be positive"
            )

        result[name] = (number, unit)

    if not result:
        raise RollServiceError(
            "At least one confirmed value is required"
        )

    return result


class RollService:

    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection
        self.catalogue = ProductCatalogue(connection)
        self.spools = SpoolRegistry(connection)
        self.labels = LabelRegistry(connection)

    def register(self, product_id, **metadata):
        """Register with the existing atomic spool registry."""
        return self.spools.register(
            product_id,
            **metadata,
        )

    def get_roll(self, roll_number):
        return self.spools.get_by_roll_number(
            roll_number
        )

    def list_rolls(self, *, include_archived=False):
        return self.spools.list_spools(
            include_archived=include_archived
        )

    def list_selectable_rolls(self):
        return self.spools.list_selectable_spools()

    def update_metadata(self, roll_number, **metadata):
        row = self.get_roll(roll_number)
        return self.spools.update_metadata(
            row["id"],
            **metadata,
        )

    def record_weighing(
        self,
        roll_number,
        gross_weight_g,
        *,
        tare_weight_g=None,
    ):
        row = self.get_roll(roll_number)

        return self.spools.record_weighing(
            row["id"],
            gross_weight_g,
            tare_weight_g=tare_weight_g,
        )

    def archive(self, roll_number, *, confirmed=False):
        """Only an explicit user confirmation permits archiving."""

        if confirmed is not True:
            raise RollServiceError(
                "Explicit archive confirmation is required"
            )

        row = self.get_roll(roll_number)

        return self.spools.archive(
            row["id"],
            reason="manual",
        )

    def correct_remaining(
        self,
        roll_number,
        remaining_g,
        *,
        estimated=False,
    ):
        """Set a known remaining quantity with immutable history.

        An unknown previous balance receives its first opening entry.
        A known balance receives the exact correction delta.
        A repeated unchanged quantity creates no additional entry.
        """

        if type(estimated) is not bool:
            raise RollServiceError(
                "estimated must be boolean"
            )

        target = grams_to_micrograms(remaining_g)

        with transaction(self.connection):
            row = self.get_roll(roll_number)

            if row["status"] != "active":
                raise SpoolError(
                    "Archived spool is locked"
                )

            previous = row["remaining_weight_ug"]

            if previous == target:
                return row

            if previous is None:
                kind = "opening"
                delta = target
            else:
                kind = "correction"
                delta = target - previous

            note = (
                "Manual estimated remaining quantity"
                if estimated
                else "Manual reported remaining quantity"
            )

            self.connection.execute(
                """
                INSERT INTO inventory_entries(
                    spool_id,
                    entry_kind,
                    delta_ug,
                    source_system,
                    source_event_id,
                    note
                )
                VALUES (?, ?, ?, 'manual_inventory', ?, ?)
                """,
                (
                    row["id"],
                    kind,
                    delta,
                    str(uuid4()),
                    note,
                ),
            )

            return self.spools.get_spool(row["id"])

    def list_printers(self):
        return [
            dict(row)
            for row in self.connection.execute(
                "SELECT * FROM printers ORDER BY name"
            )
        ]


    def get_printer(self, printer_id):
        printer_id = positive_id(
            printer_id, "printer_id"
        )
        row = self.connection.execute(
            "SELECT * FROM printers WHERE id = ?",
            (printer_id,),
        ).fetchone()

        if row is None:
            raise LookupError("Printer not found")

        return dict(row)

    def update_printer(
        self, printer_id, name, *,
        manufacturer=None, model=None,
    ):
        name = required_text(name, "printer name")
        manufacturer = optional_text(
            manufacturer, "manufacturer"
        )
        model = optional_text(model, "model")

        if any(
            "\x00" in value
            for value in (name, manufacturer, model)
            if value is not None
        ):
            raise RollServiceError("Invalid printer text")

        with registration_step(self.connection):
            self.get_printer(printer_id)

            if any(
                other["id"] != printer_id
                and other["name"].casefold() == name.casefold()
                for other in self.list_printers()
            ):
                raise RollServiceError(
                    "Printer name already exists"
                )

            self.connection.execute(
                """
                UPDATE printers
                SET name = ?, manufacturer = ?, model = ?
                WHERE id = ?
                """,
                (name, manufacturer, model, printer_id),
            )

            return self.get_printer(printer_id)

    def rename_nozzle(
        self, printer_id, nozzle_id, name
    ):
        name = required_text(name, "nozzle name")

        if "\x00" in name:
            raise RollServiceError("Invalid nozzle name")

        with registration_step(self.connection):
            self._validate_scope(printer_id, nozzle_id)

            if any(
                other["id"] != nozzle_id
                and other["name"].casefold() == name.casefold()
                for other in self.list_nozzles(printer_id)
            ):
                raise RollServiceError(
                    "Nozzle name already exists"
                )

            self.connection.execute(
                """
                UPDATE nozzle_configs
                SET name = ?
                WHERE id = ? AND printer_id = ?
                """,
                (name, nozzle_id, printer_id),
            )

            return next(
                row for row in self.list_nozzles(printer_id)
                if row["id"] == nozzle_id
            )

    def list_nozzles(self, printer_id):
        printer_id = positive_id(
            printer_id,
            "printer_id",
        )

        return [
            dict(row)
            for row in self.connection.execute(
                """
                SELECT * FROM nozzle_configs
                WHERE printer_id = ?
                ORDER BY diameter_um, name
                """,
                (printer_id,),
            )
        ]

    def create_printer(
        self,
        name,
        *,
        manufacturer=None,
        model=None,
    ):
        name = required_text(name, "printer name")
        manufacturer = optional_text(
            manufacturer, "manufacturer"
        )
        model = optional_text(model, "model")

        with transaction(self.connection):
            result = self.connection.execute(
                """
                INSERT INTO printers(
                    name, manufacturer, model
                )
                VALUES (?, ?, ?)
                """,
                (name, manufacturer, model),
            )

            return result.lastrowid

    def create_nozzle(
        self,
        printer_id,
        name,
        diameter_um,
        *,
        nozzle_material=None,
    ):
        printer_id = positive_id(
            printer_id, "printer_id"
        )

        diameter_um = positive_id(
            diameter_um, "diameter_um"
        )

        name = required_text(name, "nozzle name")

        nozzle_material = optional_text(
            nozzle_material, "nozzle_material"
        )

        with transaction(self.connection):
            result = self.connection.execute(
                """
                INSERT INTO nozzle_configs(
                    printer_id,
                    name,
                    diameter_um,
                    nozzle_material
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    printer_id,
                    name,
                    diameter_um,
                    nozzle_material,
                ),
            )

            return result.lastrowid

    def _validate_scope(self, printer_id, nozzle_config_id):
        printer_id = positive_id(
            printer_id, "printer_id"
        )

        nozzle_config_id = positive_id(
            nozzle_config_id, "nozzle_config_id"
        )

        row = self.connection.execute(
            """
            SELECT id FROM nozzle_configs
            WHERE id = ? AND printer_id = ?
            """,
            (nozzle_config_id, printer_id),
        ).fetchone()

        if row is None:
            raise RollServiceError(
                "Nozzle does not belong to printer"
            )

    def confirm_parameters(
        self,
        roll_number,
        printer_id,
        nozzle_config_id,
        parameters,
        *,
        confirmed_by,
        confirmed=False,
    ):
        """Store an explicitly confirmed parameter snapshot.

        A new confirmation supersedes the previous snapshot
        for this exact spool/printer/nozzle scope only.

        No calibration date or measured evidence is invented.
        """

        if confirmed is not True:
            raise RollServiceError(
                "Explicit parameter confirmation is required"
            )

        actor = required_text(
            confirmed_by, "confirmed_by"
        )

        values = validated_parameters(parameters)

        with registration_step(self.connection):
            row = self.get_roll(roll_number)

            if row["status"] != "active":
                raise SpoolError(
                    "Archived spool is locked"
                )

            self._validate_scope(
                printer_id,
                nozzle_config_id,
            )

            scope = (
                row["id"],
                printer_id,
                nozzle_config_id,
            )

            self.connection.execute(
                """
                UPDATE calibrations
                SET status = 'superseded'
                WHERE spool_id = ?
                    AND printer_id = ?
                    AND nozzle_config_id = ?
                    AND status = 'confirmed'
                """,
                scope,
            )

            calibration_id = self.connection.execute(
                """
                INSERT INTO calibrations(
                    spool_id,
                    printer_id,
                    nozzle_config_id,
                    status,
                    confirmed_at,
                    confirmed_by,
                    notes
                )
                VALUES (
                    ?, ?, ?,
                    'confirmed',
                    strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                    ?,
                    'User-confirmed print parameters'
                )
                """,
                (*scope, actor),
            ).lastrowid

            self.connection.executemany(
                """
                INSERT INTO calibration_values(
                    calibration_id,
                    parameter_key,
                    number_value,
                    unit,
                    value_origin
                )
                VALUES (?, ?, ?, ?, 'manual')
                """,
                (
                    (
                        calibration_id,
                        name,
                        number,
                        unit,
                    )
                    for name, (number, unit)
                    in values.items()
                ),
            )

            return self.get_confirmed_parameters(
                roll_number,
                printer_id,
                nozzle_config_id,
            )

    def get_confirmed_parameters(
        self,
        roll_number,
        printer_id,
        nozzle_config_id,
    ):
        self._validate_scope(
            printer_id,
            nozzle_config_id,
        )

        row = self.get_roll(roll_number)

        calibration = self.connection.execute(
            """
            SELECT * FROM calibrations
            WHERE spool_id = ?
                AND printer_id = ?
                AND nozzle_config_id = ?
                AND status = 'confirmed'
            """,
            (
                row["id"],
                printer_id,
                nozzle_config_id,
            ),
        ).fetchone()

        if calibration is None:
            return None

        result = dict(calibration)

        result["parameters"] = {
            item["parameter_key"]: {
                "value": item["number_value"],
                "unit": item["unit"],
                "origin": item["value_origin"],
            }
            for item in self.connection.execute(
                """
                SELECT *
                FROM calibration_values
                WHERE calibration_id = ?
                ORDER BY parameter_key
                """,
                (calibration["id"],),
            )
        }

        return result
