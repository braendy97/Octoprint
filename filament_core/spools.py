"""Physical spool and batch management.

No printer access, network access or implicit database creation.
All write operations use the existing transactional database layer.
"""

from __future__ import annotations

import sqlite3

from decimal import Decimal

from .contracts import (
    SQLITE_INT_MAX,
    RollNumber,
    grams_to_micrograms,
)

from .database import transaction
from .database import registration_step

from .products import ProductCatalogue


class SpoolError(ValueError):
    """Invalid spool operation."""


class SpoolNotFoundError(LookupError):
    """Spool does not exist."""


def _identifier(value: int) -> int:
    if type(value) is not int:
        raise TypeError("Identifier must be an integer")

    if not 1 <= value <= SQLITE_INT_MAX:
        raise SpoolError("Identifier outside valid range")

    return value


def _text(value, field):
    if value is None:
        return None

    if not isinstance(value, str):
        raise TypeError(f"{field} must be a string or None")

    value = value.strip()

    if "\x00" in value:
        raise SpoolError(f"{field} contains a null character")

    return value or None


def _weight(value, *, positive=False):
    if value is None:
        return None

    result = grams_to_micrograms(value)

    if positive and result == 0:
        raise SpoolError("Weight must be greater than zero")

    return result


def _diameter(value):
    if value is None:
        return None

    return _identifier(value)


def _net_weight(gross, tare):
    if gross is None or tare is None:
        return None

    if gross < tare:
        raise SpoolError(
            "Gross weight must not be smaller than tare weight"
        )

    return gross - tare


class SpoolRegistry:
    """Transactional operations on physical filament spools."""

    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

        # Reuse the catalogue's connection validation.
        self.catalogue = ProductCatalogue(connection)

    @staticmethod
    def _select_sql():
        return """
            SELECT s.*,
                   b.remaining_weight_ug,
                   p.name AS product_name,
                   p.material_family,
                   p.color_name,
                   p.rgb_hex,
                   m.name AS manufacturer_name,
                   batch.batch_code,
                   CASE
                       WHEN s.gross_weight_ug IS NOT NULL
                        AND s.tare_weight_ug IS NOT NULL
                       THEN s.gross_weight_ug - s.tare_weight_ug
                       ELSE NULL
                   END AS measured_net_weight_ug
            FROM spools AS s
            JOIN spool_balances AS b
              ON b.spool_id = s.id
            JOIN material_products AS p
              ON p.id = s.product_id
            JOIN manufacturers AS m
              ON m.id = p.manufacturer_id
            LEFT JOIN batches AS batch
              ON batch.id = s.batch_id
             AND batch.product_id = s.product_id
        """

    def get_spool(self, spool_id: int) -> dict:
        row = self.connection.execute(
            self._select_sql() + " WHERE s.id = ?",
            (_identifier(spool_id),),
        ).fetchone()

        if row is None:
            raise SpoolNotFoundError("Spool not found")

        return dict(row)

    def get_by_roll_number(self, roll_number: str) -> dict:
        serial = RollNumber.parse(roll_number).serial

        row = self.connection.execute(
            self._select_sql() + " WHERE s.roll_serial = ?",
            (serial,),
        ).fetchone()

        if row is None:
            raise SpoolNotFoundError("Roll number not found")

        return dict(row)

    def list_spools(
        self,
        *,
        include_archived: bool = False,
    ) -> list[dict]:
        if type(include_archived) is not bool:
            raise TypeError("include_archived must be boolean")

        sql = self._select_sql()

        if not include_archived:
            sql += " WHERE s.status = 'active'"

        sql += " ORDER BY s.roll_serial"

        return [
            dict(row)
            for row in self.connection.execute(sql)
        ]

    def list_selectable_spools(self) -> list[dict]:
        sql = (
            self._select_sql()
            + """
            WHERE EXISTS (
                SELECT 1 FROM selectable_spools AS selected
                WHERE selected.id = s.id
            )
            ORDER BY s.roll_serial
            """
        )

        return [
            dict(row)
            for row in self.connection.execute(sql)
        ]

    def _batch_id(self, product_id, batch_code):
        """Must be called inside a write transaction."""

        batch_code = _text(batch_code, "batch_code")

        if batch_code is None:
            return None

        self.connection.execute(
            """
            INSERT INTO batches(product_id, batch_code)
            VALUES (?, ?)
            ON CONFLICT(product_id, batch_code) DO NOTHING
            """,
            (product_id, batch_code),
        )

        return self.connection.execute(
            """
            SELECT id FROM batches
            WHERE product_id = ? AND batch_code = ?
            """,
            (product_id, batch_code),
        ).fetchone()[0]

    def list_batches(self, product_id: int) -> list[dict]:
        self.catalogue.get_product(product_id)

        return [
            dict(row)
            for row in self.connection.execute(
                """
                SELECT id, product_id, batch_code
                FROM batches
                WHERE product_id = ?
                ORDER BY batch_code, id
                """,
                (product_id,),
            )
        ]

    def _active_spool(self, spool_id):
        row = self.get_spool(spool_id)

        if row["status"] != "active":
            raise SpoolError("Archived spool is locked")

        return row

    def register(
        self,
        product_id: int,
        *,
        roll_number: str | None = None,
        batch_code: str | None = None,
        nominal_net_weight_g: str | int | Decimal | None = None,
        gross_weight_g: str | int | Decimal | None = None,
        tare_weight_g: str | int | Decimal | None = None,
        initial_remaining_g: str | int | Decimal | None = None,
        remaining_is_estimate: bool = False,
        diameter_um: int | None = None,
        notes: str | None = None,
    ) -> dict:
        """Register a new physical spool atomically.

        No weight is required. Nominal net weight alone is not
        silently interpreted as the actual remaining quantity.

        A known gross weight and tare may establish the opening
        balance if no explicit remaining quantity was supplied.
        """

        product_id = _identifier(product_id)

        nominal = _weight(
            nominal_net_weight_g,
            positive=True,
        )

        gross = _weight(gross_weight_g)
        tare = _weight(tare_weight_g)
        opening = _weight(initial_remaining_g)
        measured = _net_weight(gross, tare)

        diameter_um = _diameter(diameter_um)
        notes = _text(notes, "notes")

        if type(remaining_is_estimate) is not bool:
            raise TypeError("remaining_is_estimate must be boolean")

        if remaining_is_estimate and opening is None:
            raise SpoolError(
                "An estimated balance requires an explicit value"
            )

        if opening is None:
            opening = measured

            opening_note = (
                "Opening balance from gross weight minus tare"
            )
        elif remaining_is_estimate:
            opening_note = "Estimated opening balance"
        else:
            opening_note = "Reported opening balance"

        with registration_step(self.connection):
            self.catalogue.get_product(product_id)

            batch_id = self._batch_id(
                product_id,
                batch_code,
            )

            previous = self.connection.execute(
                """
                SELECT last_serial FROM roll_sequence
                WHERE singleton_id = 1
                """
            ).fetchone()[0]

            if roll_number is None:
                if previous >= SQLITE_INT_MAX:
                    raise SpoolError(
                        "Roll number sequence exhausted"
                    )

                serial = previous + 1

            else:
                serial = RollNumber.parse(roll_number).serial

                label = self.connection.execute(
                    """
                    SELECT
                        l.roll_serial,
                        s.id AS spool_id
                    FROM qr_labels AS l
                    LEFT JOIN spools AS s
                      ON s.roll_serial = l.roll_serial
                    WHERE l.roll_serial = ?
                    """,
                    (serial,),
                ).fetchone()

                if label is None:
                    raise SpoolError(
                        "Unknown QR label number"
                    )

                if label["spool_id"] is not None:
                    raise SpoolError(
                        "QR label already belongs to a spool"
                    )

            result = self.connection.execute(
                """
                INSERT INTO spools(
                    roll_serial,
                    product_id,
                    batch_id,
                    nominal_net_weight_ug,
                    gross_weight_ug,
                    tare_weight_ug,
                    diameter_um,
                    notes
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    serial,
                    product_id,
                    batch_id,
                    nominal,
                    gross,
                    tare,
                    diameter_um,
                    notes,
                ),
            )

            spool_id = result.lastrowid

            if opening is not None:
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
                    VALUES (
                        ?, 'opening', ?,
                        'filament_core', ?, ?
                    )
                    """,
                    (
                        spool_id,
                        opening,
                        f"opening-{spool_id}",
                        opening_note,
                    ),
                )

            return self.get_spool(spool_id)

    def update_metadata(
        self,
        spool_id: int,
        *,
        batch_code: str | None = None,
        nominal_net_weight_g: str | int | Decimal | None = None,
        diameter_um: int | None = None,
        notes: str | None = None,
    ) -> dict:
        """Replace editable metadata, preserving spool identity.

        None explicitly clears an optional metadata field.
        Weighing and inventory corrections are separate operations.
        """

        spool_id = _identifier(spool_id)

        nominal = _weight(
            nominal_net_weight_g,
            positive=True,
        )

        diameter_um = _diameter(diameter_um)
        notes = _text(notes, "notes")

        with transaction(self.connection):

            row = self._active_spool(spool_id)

            batch_id = self._batch_id(
                row["product_id"],
                batch_code,
            )

            self.connection.execute(
                """
                UPDATE spools
                SET batch_id = ?,
                    nominal_net_weight_ug = ?,
                    diameter_um = ?,
                    notes = ?
                WHERE id = ?
                """,
                (
                    batch_id,
                    nominal,
                    diameter_um,
                    notes,
                    spool_id,
                ),
            )

            return self.get_spool(spool_id)

    def record_weighing(
        self,
        spool_id: int,
        gross_weight_g: str | int | Decimal,
        *,
        tare_weight_g: str | int | Decimal | None = None,
    ) -> dict:
        """Store the latest gross weight and optional tare.

        None for tare preserves an existing known tare.
        The inventory ledger is deliberately not modified.
        """

        spool_id = _identifier(spool_id)

        gross = _weight(gross_weight_g)
        supplied_tare = _weight(tare_weight_g)

        if gross is None:
            raise SpoolError("Gross weight is required for weighing")

        with transaction(self.connection):

            row = self._active_spool(spool_id)

            tare = (
                row["tare_weight_ug"]
                if supplied_tare is None
                else supplied_tare
            )

            _net_weight(gross, tare)

            self.connection.execute(
                """
                UPDATE spools
                SET gross_weight_ug = ?,
                    tare_weight_ug = ?
                WHERE id = ?
                """,
                (gross, tare, spool_id),
            )

            return self.get_spool(spool_id)

    def archive(
        self,
        spool_id: int,
        *,
        reason: str = "manual",
    ) -> dict:
        """Archive without deleting identity or historical data.

        A zero balance never archives a spool automatically.
        Archived spools cannot be reactivated.
        """

        spool_id = _identifier(spool_id)

        if reason not in ("manual", "disposed"):
            raise SpoolError("Unsupported manual archive reason")

        with transaction(self.connection):

            self._active_spool(spool_id)

            self.connection.execute(
                """
                UPDATE slot_assignments
                SET released_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE spool_id = ? AND released_at IS NULL
                """,
                (spool_id,),
            )

            self.connection.execute(
                """
                UPDATE spools
                SET status = 'archived',
                    archive_reason = ?,
                    archived_at = strftime(
                        '%Y-%m-%dT%H:%M:%fZ', 'now'
                    )
                WHERE id = ?
                """,
                (reason, spool_id),
            )

            return self.get_spool(spool_id)
