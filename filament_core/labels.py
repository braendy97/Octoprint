"""Permanent QR label identities and unused label stock.

The canonical roll number is the QR payload.
No distinction between reserved and printed labels is stored.
No image generation, network access or printer access is performed.
"""

from __future__ import annotations

import sqlite3

from .contracts import RollNumber, SQLITE_INT_MAX
from .database import transaction
from .products import ProductCatalogue


class LabelError(ValueError):
    """Invalid QR label operation."""


class LabelNotFoundError(LookupError):
    """Unknown permanent label number."""


class LabelRegistry:

    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

        # Validate connection and foreign-key enforcement.
        ProductCatalogue(connection)

    @staticmethod
    def _select_sql():
        return """
            SELECT
                l.roll_serial,
                l.created_at,
                s.id AS spool_id,
                CASE
                    WHEN s.id IS NULL THEN 'free'
                    ELSE s.status
                END AS status
            FROM qr_labels AS l
            LEFT JOIN spools AS s
              ON s.roll_serial = l.roll_serial
        """

    @staticmethod
    def _result(row):
        result = dict(row)
        number = str(RollNumber(result["roll_serial"]))

        result["roll_number"] = number
        result["qr_payload"] = number

        return result

    def get_label(self, roll_number: str) -> dict:
        serial = RollNumber.parse(roll_number).serial

        row = self.connection.execute(
            self._select_sql()
            + " WHERE l.roll_serial = ?",
            (serial,),
        ).fetchone()

        if row is None:
            raise LabelNotFoundError("Label number not found")

        return self._result(row)

    def list_labels(
        self,
        *,
        status: str | None = None,
    ) -> list[dict]:

        sql = "SELECT * FROM (" + self._select_sql() + ")"
        parameters = []

        if status is not None:

            if status not in ("free", "active", "archived"):
                raise LabelError("Unsupported label status")

            sql += " WHERE status = ?"
            parameters.append(status)

        sql += " ORDER BY roll_serial"

        return [
            self._result(row)
            for row in self.connection.execute(sql, parameters)
        ]

    def list_free_labels(self) -> list[dict]:
        return self.list_labels(status="free")

    def reserve(self, count: int) -> list[dict]:
        """Create permanent unused label numbers atomically.

        Creating a number does not create a physical spool.
        Labels can be assigned in any order.
        """

        if type(count) is not int:
            raise TypeError("Label count must be an integer")

        if not 1 <= count <= 1000:
            raise LabelError("Create between 1 and 1000 labels")

        with transaction(self.connection):

            previous = self.connection.execute(
                """
                SELECT last_serial
                FROM roll_sequence
                WHERE singleton_id = 1
                """
            ).fetchone()[0]

            if count > SQLITE_INT_MAX - previous:
                raise LabelError("Roll number sequence exhausted")

            numbers = range(
                previous + 1,
                previous + count + 1,
            )

            self.connection.executemany(
                """
                INSERT INTO qr_labels(roll_serial)
                VALUES (?)
                """,
                ((serial,) for serial in numbers),
            )

            return [
                self.get_label(str(RollNumber(serial)))
                for serial in numbers
            ]

    def export_numbers(self, roll_numbers) -> str:
        """Return newline-separated QR payloads for label preparation.

        Existing free, active and archived labels may be reprinted.
        A reprint never creates or reassigns a number.
        """

        if isinstance(roll_numbers, (str, bytes)):
            raise TypeError("Supply a collection of roll numbers")

        numbers = [
            self.get_label(number)["qr_payload"]
            for number in roll_numbers
        ]

        return "\n".join(numbers)

    def export_free_numbers(self) -> str:
        return "\n".join(
            row["qr_payload"]
            for row in self.list_free_labels()
        )
