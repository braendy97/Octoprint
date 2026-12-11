"""Offline permanent label and allocation tests."""

import sqlite3
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from filament_core import database
from filament_core.labels import (
    LabelError,
    LabelNotFoundError,
    LabelRegistry,
)
from filament_core.products import ProductCatalogue
from filament_core.spools import SpoolError, SpoolRegistry


class LabelTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="filament-labels-test-"
        )

        self.addCleanup(temporary.cleanup)

        self.path = Path(temporary.name) / "labels.sqlite3"

        self.assertEqual(
            database.initialize_database(self.path),
            5,
        )

        context = database.open_database(self.path)
        self.c = context.__enter__()

        self.addCleanup(
            context.__exit__,
            None,
            None,
            None,
        )

        catalogue = ProductCatalogue(self.c)

        manufacturer = catalogue.create_manufacturer(
            "Synthetic manufacturer"
        )

        self.product = catalogue.create_product(
            manufacturer,
            "Synthetic PLA",
            "PLA",
        )

        self.labels = LabelRegistry(self.c)
        self.spools = SpoolRegistry(self.c)

    def scalar(self, sql, parameters=()):
        return self.c.execute(
            sql, parameters
        ).fetchone()[0]

    def test_create_free_labels(self):
        rows = self.labels.reserve(3)

        self.assertEqual(
            [row["roll_number"] for row in rows],
            ["F0001", "F0002", "F0003"],
        )

        for row in rows:
            self.assertEqual(row["status"], "free")
            self.assertIsNone(row["spool_id"])
            self.assertEqual(
                row["qr_payload"],
                row["roll_number"],
            )

        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM spools"),
            0,
        )

    def test_allocate_free_labels_in_arbitrary_order(self):
        self.labels.reserve(4)

        fourth = self.spools.register(
            self.product,
            roll_number="F0004",
        )

        second = self.spools.register(
            self.product,
            roll_number="F0002",
        )

        self.assertEqual(fourth["roll_number"], "F0004")
        self.assertEqual(second["roll_number"], "F0002")

        self.assertEqual(
            self.labels.export_free_numbers(),
            "F0001\nF0003",
        )

        self.assertEqual(
            self.scalar(
                "SELECT last_serial FROM roll_sequence"
            ),
            4,
        )

    def test_direct_registration_creates_label(self):
        self.labels.reserve(2)

        spool = self.spools.register(self.product)

        self.assertEqual(spool["roll_number"], "F0003")

        label = self.labels.get_label("F0003")

        self.assertEqual(label["status"], "active")
        self.assertEqual(label["spool_id"], spool["id"])

    def test_allocated_label_cannot_be_reused(self):
        self.labels.reserve(1)

        self.spools.register(
            self.product,
            roll_number="F0001",
        )

        with self.assertRaises(SpoolError):
            self.spools.register(
                self.product,
                roll_number="F0001",
            )

        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM spools"),
            1,
        )

    def test_archived_label_cannot_be_reused(self):
        spool = self.spools.register(self.product)

        self.spools.archive(spool["id"])

        self.assertEqual(
            self.labels.get_label("F0001")["status"],
            "archived",
        )

        with self.assertRaises(SpoolError):
            self.spools.register(
                self.product,
                roll_number="F0001",
            )

        self.assertEqual(
            self.labels.reserve(1)[0]["roll_number"],
            "F0002",
        )

    def test_unknown_label_rejected(self):
        with self.assertRaises(LabelNotFoundError):
            self.labels.get_label("F0001")

        with self.assertRaises(SpoolError):
            self.spools.register(
                self.product,
                roll_number="F0001",
            )

        self.assertEqual(
            self.scalar(
                "SELECT last_serial FROM roll_sequence"
            ),
            0,
        )

    def test_reprint_never_changes_identity_or_sequence(self):
        self.labels.reserve(2)

        spool = self.spools.register(
            self.product,
            roll_number="F0002",
        )

        self.spools.archive(spool["id"])

        before = self.labels.list_labels()

        self.assertEqual(
            self.labels.export_numbers(
                ["F0002", "F0001", "F0002"]
            ),
            "F0002\nF0001\nF0002",
        )

        self.assertEqual(self.labels.list_labels(), before)

        self.assertEqual(
            self.scalar(
                "SELECT last_serial FROM roll_sequence"
            ),
            2,
        )

    def test_invalid_label_counts(self):
        for count in (0, -1, 1001):
            with self.assertRaises(LabelError):
                self.labels.reserve(count)

        for count in (True, 1.0, "2", None):
            with self.assertRaises(TypeError):
                self.labels.reserve(count)

        self.assertEqual(self.labels.list_labels(), [])

    def test_label_deletion_and_update_rejected(self):
        self.labels.reserve(1)

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute("DELETE FROM qr_labels")

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                "UPDATE qr_labels SET roll_serial = 2"
            )

        self.assertEqual(
            self.labels.get_label("F0001")["status"],
            "free",
        )

    def test_reservation_is_atomic(self):
        self.c.execute(
            """
            CREATE TEMP TRIGGER fail_second_label
            BEFORE INSERT ON qr_labels
            WHEN NEW.roll_serial = 2
            BEGIN
                SELECT RAISE(ABORT, 'Synthetic failure');
            END;
            """
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.labels.reserve(3)

        self.assertEqual(self.labels.list_labels(), [])

        self.assertEqual(
            self.scalar(
                "SELECT last_serial FROM roll_sequence"
            ),
            0,
        )

    def test_failed_registration_leaves_label_free(self):
        self.labels.reserve(1)

        self.c.execute(
            """
            CREATE TEMP TRIGGER fail_opening
            BEFORE INSERT ON inventory_entries
            BEGIN
                SELECT RAISE(ABORT, 'Synthetic failure');
            END;
            """
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.spools.register(
                self.product,
                roll_number="F0001",
                initial_remaining_g=1000,
            )

        self.assertEqual(
            self.labels.get_label("F0001")["status"],
            "free",
        )

        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM spools"),
            0,
        )

    def test_empty_roll_label_requires_manual_archive(self):
        self.labels.reserve(1)

        spool = self.spools.register(
            self.product,
            roll_number="F0001",
            initial_remaining_g=0,
        )

        self.assertEqual(spool["status"], "active")

        self.assertEqual(
            self.labels.get_label("F0001")["status"],
            "active",
        )

        self.assertEqual(
            self.labels.list_free_labels(),
            [],
        )

        self.spools.archive(spool["id"])

        self.assertEqual(
            self.labels.get_label("F0001")["status"],
            "archived",
        )

        self.assertEqual(
            self.labels.list_free_labels(),
            [],
        )

    def test_status_filters(self):
        self.labels.reserve(3)

        self.spools.register(
            self.product,
            roll_number="F0001",
        )

        archived = self.spools.register(
            self.product,
            roll_number="F0002",
        )

        self.spools.archive(archived["id"])

        for status, number in (
            ("active", "F0001"),
            ("archived", "F0002"),
            ("free", "F0003"),
        ):
            self.assertEqual(
                [
                    row["roll_number"]
                    for row in self.labels.list_labels(
                        status=status
                    )
                ],
                [number],
            )

        with self.assertRaises(LabelError):
            self.labels.list_labels(status="printed")

    def test_migration_from_version_two(self):
        path = self.path.parent / "version-two.sqlite3"

        migrations = database._load_migrations()

        with patch.object(
            database,
            "_load_migrations",
            return_value=migrations[:2],
        ):
            self.assertEqual(
                database.initialize_database(path),
                2,
            )

            with database.open_database(path) as old:

                catalogue = ProductCatalogue(old)

                manufacturer = catalogue.create_manufacturer(
                    "Synthetic old manufacturer"
                )

                product = catalogue.create_product(
                    manufacturer,
                    "Synthetic old PLA",
                    "PLA",
                )

                # Existing roll numbers may contain gaps.
                old.execute(
                    """
                    INSERT INTO spools(
                        roll_serial,
                        product_id
                    )
                    VALUES (5, ?)
                    """,
                    (product,),
                )

                old.execute(
                    """
                    INSERT INTO spools(
                        roll_serial,
                        product_id
                    )
                    VALUES (7, ?)
                    """,
                    (product,),
                )

                old.execute(
                    """
                    UPDATE spools
                    SET status = 'archived',
                        archive_reason = 'manual',
                        archived_at = '2026-01-01T00:00:00Z'
                    WHERE roll_serial = 5
                    """
                )

        self.assertEqual(
            database.initialize_database(path),
            5,
        )

        with database.open_database(path) as upgraded:

            labels = LabelRegistry(upgraded)
            spools = SpoolRegistry(upgraded)

            self.assertEqual(
                labels.get_label("F0005")["status"],
                "archived",
            )

            self.assertEqual(
                labels.get_label("F0007")["status"],
                "active",
            )

            # Old gaps are not silently reissued.
            with self.assertRaises(LabelNotFoundError):
                labels.get_label("F0006")

            self.assertEqual(
                labels.reserve(1)[0]["roll_number"],
                "F0008",
            )

            new = spools.register(
                product,
                roll_number="F0008",
            )

            self.assertEqual(new["roll_number"], "F0008")

            database.verify_integrity(upgraded)

    def test_numbers_persist_after_reopen(self):
        self.labels.reserve(3)

        self.spools.register(
            self.product,
            roll_number="F0002",
        )

        with database.open_database(self.path) as reopened:
            registry = LabelRegistry(reopened)

            self.assertEqual(
                registry.export_free_numbers(),
                "F0001\nF0003",
            )

            self.assertEqual(
                registry.get_label("F0002")["status"],
                "active",
            )

    def test_database_rejects_reuse_of_old_gap(self):
        self.c.execute(
            """
            INSERT INTO spools(roll_serial, product_id)
            VALUES (5, ?)
            """,
            (self.product,),
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                "INSERT INTO qr_labels(roll_serial) VALUES (4)"
            )

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                """
                INSERT INTO spools(roll_serial, product_id)
                VALUES (4, ?)
                """,
                (self.product,),
            )

        self.assertEqual(
            self.labels.reserve(1)[0]["roll_number"],
            "F0006",
        )


if __name__ == "__main__":
    unittest.main()
