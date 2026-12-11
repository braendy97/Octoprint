"""SQLite schema and migration tests with temporary test databases."""

import hashlib
import sqlite3
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from filament_core import database as db


class DatabaseTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="filament-core-test-"
        )

        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "test.sqlite3"

        self.assertEqual(db.initialize_database(self.path), 5)

        self.connection_context = db.open_database(self.path)
        self.c = self.connection_context.__enter__()

        self.addCleanup(
            self.connection_context.__exit__,
            None, None, None,
        )

    def scalar(self, sql, parameters=()):
        return self.c.execute(
            sql, parameters
        ).fetchone()[0]

    def product(self, name="Test PLA"):
        self.c.execute(
            "INSERT OR IGNORE INTO manufacturers(name) VALUES (?)",
            ("Synthetic manufacturer",),
        )

        manufacturer_id = self.scalar(
            "SELECT id FROM manufacturers"
        )

        return self.c.execute(
            """
            INSERT INTO material_products(
                manufacturer_id, name, material_family
            )
            VALUES (?, ?, 'PLA')
            """,
            (manufacturer_id, name),
        ).lastrowid

    def spool(self, serial=1, initial=1000, product=None):
        if product is None:
            product = self.product()

        spool_id = self.c.execute(
            """
            INSERT INTO spools(roll_serial, product_id)
            VALUES (?, ?)
            """,
            (serial, product),
        ).lastrowid

        if initial is not None:
            self.booking(
                spool_id,
                "opening",
                initial,
                f"opening-{serial}",
            )

        return spool_id

    def booking(
        self,
        spool,
        kind,
        delta,
        event,
        material=None,
    ):
        return self.c.execute(
            """
            INSERT INTO inventory_entries(
                spool_id, entry_kind, delta_ug,
                source_system, source_event_id, job_material_id
            )
            VALUES (?, ?, ?, 'test', ?, ?)
            """,
            (spool, kind, delta, event, material),
        ).lastrowid

    def balance(self, spool):
        return self.scalar(
            """
            SELECT remaining_weight_ug
            FROM spool_balances
            WHERE spool_id = ?
            """,
            (spool,),
        )

    def printer(self, name):
        return self.c.execute(
            "INSERT INTO printers(name) VALUES (?)",
            (name,),
        ).lastrowid

    def nozzle(self, printer, diameter=400):
        return self.c.execute(
            """
            INSERT INTO nozzle_configs(
                printer_id, name, diameter_um
            )
            VALUES (?, ?, ?)
            """,
            (printer, f"Test nozzle {diameter}", diameter),
        ).lastrowid

    def job(self, printer, nozzle, external_id="job-1"):
        return self.c.execute(
            """
            INSERT INTO print_jobs(
                printer_id, nozzle_config_id,
                source_system, external_job_id
            )
            VALUES (?, ?, 'test', ?)
            """,
            (printer, nozzle, external_id),
        ).lastrowid

    def job_material(self, job, spool):
        return self.c.execute(
            """
            INSERT INTO print_job_materials(job_id, spool_id)
            VALUES (?, ?)
            """,
            (job, spool),
        ).lastrowid

    def calibration(self, spool, printer, nozzle):
        return self.c.execute(
            """
            INSERT INTO calibrations(
                spool_id, printer_id, nozzle_config_id
            )
            VALUES (?, ?, ?)
            """,
            (spool, printer, nozzle),
        ).lastrowid

    def confirm(self, calibration):
        self.c.execute(
            """
            UPDATE calibrations
            SET status = 'confirmed',
                confirmed_at = '2026-01-01T12:00:00Z',
                confirmed_by = 'test'
            WHERE id = ?
            """,
            (calibration,),
        )

    def test_schema_version_and_identity(self):
        self.assertEqual(
            self.scalar("PRAGMA application_id"),
            db.APPLICATION_ID,
        )
        self.assertEqual(self.scalar("PRAGMA user_version"), 5)
        self.assertEqual(self.scalar("PRAGMA foreign_keys"), 1)

    def test_idempotent_initialization(self):
        self.assertEqual(db.initialize_database(self.path), 5)
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM schema_migrations"),
            5,
        )

    def test_integrity(self):
        db.verify_integrity(self.c)

    def test_expected_schema_objects(self):
        expected_tables = {
            "schema_migrations",
            "manufacturers",
            "material_products",
            "product_sources",
            "product_properties",
            "batches",
            "roll_sequence",
            "qr_labels",
            "scoped_properties",
            "spools",
            "printers",
            "nozzle_configs",
            "print_jobs",
            "print_job_materials",
            "inventory_entries",
            "calibrations",
            "calibration_values",
            "feeder_units",
            "feeder_slots",
            "slot_assignments",
            "asn_profile_mappings",
        }

        actual = {
            row[0] for row in self.c.execute(
                """
                SELECT name FROM sqlite_master
                WHERE type = 'table'
                    AND name NOT LIKE 'sqlite_%'
                """
            )
        }

        self.assertEqual(actual, expected_tables)

    def test_foreign_database_is_not_modified(self):
        path = Path(self.temp.name) / "foreign.sqlite3"

        with sqlite3.connect(path) as connection:
            connection.execute(
                "CREATE TABLE unrelated(id INTEGER PRIMARY KEY)"
            )

        connection.close()

        before = path.read_bytes()

        with self.assertRaises(db.DatabaseError):
            db.initialize_database(path)

        self.assertEqual(path.read_bytes(), before)

    def test_missing_database_is_not_created_by_open(self):
        path = Path(self.temp.name) / "missing.sqlite3"

        with self.assertRaises(sqlite3.OperationalError):
            with db.open_database(path):
                pass

        self.assertFalse(path.exists())

    def test_checksum_mismatch(self):
        self.c.execute(
            "UPDATE schema_migrations SET checksum = ?",
            ("0" * 64,),
        )

        with self.assertRaises(db.DatabaseError):
            db.initialize_database(self.path)

    def test_version_mismatch(self):
        self.c.execute("PRAGMA user_version = 99")

        with self.assertRaises(db.DatabaseError):
            with db.open_database(self.path):
                pass

    def test_failed_migration_rolls_back(self):
        original = db._load_migrations()

        sql = (
            "CREATE TABLE rollback_probe(id INTEGER PRIMARY KEY);\n"
            "INSERT INTO nonexistent_table VALUES (1);\n"
        )

        invalid = db.Migration(
            6,
            "006_invalid.sql",
            sql,
            hashlib.sha256(sql.encode()).hexdigest(),
        )

        with patch.object(
            db,
            "_load_migrations",
            return_value=original + (invalid,),
        ):
            with self.assertRaises(sqlite3.Error):
                db.initialize_database(self.path)

        self.assertEqual(
            self.scalar(
                """
                SELECT COUNT(*) FROM sqlite_master
                WHERE name = 'rollback_probe'
                """
            ),
            0,
        )

        self.assertEqual(self.scalar("PRAGMA user_version"), 5)
        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM schema_migrations"),
            5,
        )

    def test_valid_sixth_migration(self):
        original = db._load_migrations()
        sql = "CREATE TABLE migration_probe(id INTEGER PRIMARY KEY);\n"

        migration = db.Migration(
            6,
            "006_probe.sql",
            sql,
            hashlib.sha256(sql.encode()).hexdigest(),
        )

        with patch.object(
            db,
            "_load_migrations",
            return_value=original + (migration,),
        ):
            self.assertEqual(
                db.initialize_database(self.path), 6
            )

            self.assertEqual(
                db.initialize_database(self.path), 6
            )

            with db.open_database(self.path) as connection:
                self.assertEqual(
                    connection.execute(
                        "PRAGMA user_version"
                    ).fetchone()[0],
                    6,
                )

        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM schema_migrations"),
            6,
        )

        with self.assertRaises(db.DatabaseError):
            with db.open_database(self.path):
                pass

    def test_transaction_rollback(self):
        with self.assertRaises(RuntimeError):
            with db.transaction(self.c):
                self.product()
                raise RuntimeError("Deliberate rollback")

        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM material_products"),
            0,
        )

    def test_nested_transactions_rejected(self):
        with db.transaction(self.c):
            with self.assertRaises(db.DatabaseError):
                with db.transaction(self.c):
                    pass

    def test_invalid_foreign_key(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                """
                INSERT INTO material_products(
                    manufacturer_id, name, material_family
                )
                VALUES (999, 'Invalid', 'PLA')
                """
            )

    def test_missing_density_allowed(self):
        product = self.product()

        self.assertEqual(
            self.scalar(
                """
                SELECT COUNT(*) FROM product_properties
                WHERE product_id = ?
                """,
                (product,),
            ),
            0,
        )

    def test_product_source_scope(self):
        first = self.product("First test product")
        second = self.product("Second test product")

        source = self.c.execute(
            """
            INSERT INTO product_sources(product_id, source_kind)
            VALUES (?, 'manufacturer')
            """,
            (first,),
        ).lastrowid

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                """
                INSERT INTO product_properties(
                    product_id, property_key, number_value,
                    source_id
                )
                VALUES (?, 'density_g_cm3', 1.24, ?)
                """,
                (second, source),
            )

        self.c.execute(
            """
            INSERT INTO product_properties(
                product_id, property_key, number_value,
                source_id
            )
            VALUES (?, 'density_g_cm3', 1.24, ?)
            """,
            (first, source),
        )

        self.assertEqual(
            self.scalar(
                "SELECT number_value FROM product_properties"
            ),
            1.24,
        )

    def test_batch_product_scope(self):
        first = self.product("First test product")
        second = self.product("Second test product")

        batch = self.c.execute(
            """
            INSERT INTO batches(product_id, batch_code)
            VALUES (?, 'TEST-BATCH')
            """,
            (first,),
        ).lastrowid

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                """
                INSERT INTO spools(
                    roll_serial, product_id, batch_id
                )
                VALUES (1, ?, ?)
                """,
                (second, batch),
            )

    def test_permanent_roll_identity(self):
        spool = self.spool()

        self.assertEqual(
            self.scalar(
                "SELECT roll_number FROM spools WHERE id = ?",
                (spool,),
            ),
            "F0001",
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                "UPDATE spools SET roll_serial = 2 WHERE id = ?",
                (spool,),
            )

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                "DELETE FROM spools WHERE id = ?",
                (spool,),
            )

    def test_sequence_and_large_roll_numbers(self):
        self.spool(serial=9999)
        self.spool(serial=10000)

        self.assertEqual(
            self.scalar(
                "SELECT last_serial FROM roll_sequence"
            ),
            10000,
        )

        self.assertEqual(
            self.scalar(
                """
                SELECT roll_number FROM spools
                WHERE roll_serial = 10000
                """
            ),
            "F10000",
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.spool(serial=9998)

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                "UPDATE roll_sequence SET last_serial = 1"
            )

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute("DELETE FROM roll_sequence")

    def test_roll_sequence_rollback(self):
        with self.assertRaises(RuntimeError):
            with db.transaction(self.c):
                self.spool(serial=1)
                raise RuntimeError("Test rollback")

        self.assertEqual(
            self.scalar("SELECT last_serial FROM roll_sequence"),
            0,
        )

        self.spool(serial=1)

    def test_exact_balance_arithmetic(self):
        spool = self.spool(initial=1_000_000_000)

        self.booking(
            spool, "consumption", -123_456_700, "consume-1"
        )

        self.booking(
            spool, "correction", 500_000, "correct-1"
        )

        self.assertEqual(self.balance(spool), 877_043_300)

    def test_unknown_balance(self):
        spool = self.spool(initial=None)

        self.assertIsNone(self.balance(spool))

        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM selectable_spools"),
            1,
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.booking(
                spool, "consumption", -1, "invalid"
            )

    def test_duplicate_opening_rejected(self):
        spool = self.spool()

        with self.assertRaises(sqlite3.IntegrityError):
            self.booking(
                spool, "opening", 100, "second-opening"
            )

    def test_duplicate_consumption_rejected(self):
        spool = self.spool()

        self.booking(
            spool, "consumption", -100, "same-event"
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.booking(
                spool, "consumption", -100, "same-event"
            )

        self.assertEqual(self.balance(spool), 900)

    def test_negative_balance_rejected(self):
        spool = self.spool(initial=1000)

        with self.assertRaises(sqlite3.IntegrityError):
            self.booking(
                spool, "consumption", -1001, "too-much"
            )

        self.assertEqual(self.balance(spool), 1000)

    def test_inventory_overflow_rejected(self):
        spool = self.spool(initial=2**63 - 1)

        with self.assertRaises(sqlite3.IntegrityError):
            self.booking(
                spool, "correction", 1, "overflow"
            )

        self.assertEqual(self.balance(spool), 2**63 - 1)

    def test_history_is_immutable(self):
        self.spool()

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                "UPDATE inventory_entries SET delta_ug = 2"
            )

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute("DELETE FROM inventory_entries")

    def test_replace_cannot_overwrite_history(self):
        spool = self.spool()

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                """
                INSERT OR REPLACE INTO inventory_entries(
                    spool_id, entry_kind, delta_ug,
                    source_system, source_event_id
                )
                VALUES (?, 'opening', 5, 'test', 'opening-1')
                """,
                (spool,),
            )

        self.assertEqual(self.balance(spool), 1000)

    def test_zero_balance_requires_manual_archive(self):
        spool = self.spool(initial=1000)

        self.booking(
            spool, "consumption", -1000, "empty"
        )

        self.assertEqual(self.balance(spool), 0)

        row = self.c.execute(
            "SELECT * FROM spools WHERE id = ?",
            (spool,),
        ).fetchone()

        self.assertEqual(row["status"], "active")
        self.assertIsNone(row["archive_reason"])
        self.assertIsNone(row["archived_at"])

        self.assertEqual(
            self.scalar(
                "SELECT COUNT(*) FROM selectable_spools"
            ),
            1,
        )

        self.booking(
            spool, "correction", 100, "corrected"
        )

        self.assertEqual(self.balance(spool), 100)

        self.c.execute(
            """
            UPDATE spools
            SET status = 'archived',
                archive_reason = 'manual',
                archived_at = '2026-01-01T00:00:00Z'
            WHERE id = ?
            """,
            (spool,),
        )

        self.assertEqual(
            self.scalar(
                "SELECT COUNT(*) FROM selectable_spools"
            ),
            0,
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.booking(
                spool, "correction", 100, "locked"
            )

    def test_false_empty_archive_rejected(self):
        spool = self.spool()

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                """
                UPDATE spools
                SET status = 'archived',
                    archive_reason = 'empty',
                    archived_at = '2026-01-01T00:00:00Z'
                WHERE id = ?
                """,
                (spool,),
            )

    def test_wrong_printer_nozzle_rejected(self):
        first = self.printer("Test printer A")
        second = self.printer("Test printer B")
        nozzle = self.nozzle(first)

        with self.assertRaises(sqlite3.IntegrityError):
            self.job(second, nozzle)

        with self.assertRaises(sqlite3.IntegrityError):
            self.calibration(self.spool(), second, nozzle)

    def test_nozzle_configuration_identity(self):
        printer = self.printer("Test printer")
        nozzle = self.nozzle(printer)

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                """
                UPDATE nozzle_configs
                SET diameter_um = 250 WHERE id = ?
                """,
                (nozzle,),
            )

    def test_duplicate_job_rejected(self):
        printer = self.printer("Test printer")
        nozzle = self.nozzle(printer)
        self.job(printer, nozzle)

        with self.assertRaises(sqlite3.IntegrityError):
            self.job(printer, nozzle)

    def test_archived_spool_cannot_join_new_job(self):
        spool = self.spool(initial=0)

        self.c.execute(
            """
            UPDATE spools
            SET status = 'archived',
                archive_reason = 'manual',
                archived_at = '2026-01-01T00:00:00Z'
            WHERE id = ?
            """,
            (spool,),
        )
        printer = self.printer("Test printer")
        job = self.job(printer, self.nozzle(printer))

        with self.assertRaises(sqlite3.IntegrityError):
            self.job_material(job, spool)

    def test_job_activation_rechecks_spool(self):
        spool = self.spool()
        printer = self.printer("Test printer")
        job = self.job(printer, self.nozzle(printer))

        self.job_material(job, spool)
        self.booking(spool, "consumption", -1000, "empty")

        self.c.execute(
            """
            UPDATE spools
            SET status = 'archived',
                archive_reason = 'manual',
                archived_at = '2026-01-01T00:00:00Z'
            WHERE id = ?
            """,
            (spool,),
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                """
                UPDATE print_jobs SET status = 'printing'
                WHERE id = ?
                """,
                (job,),
            )

    def test_consumption_job_spool_must_match(self):
        first = self.spool(serial=1)
        second = self.spool(serial=2)
        printer = self.printer("Test printer")
        job = self.job(printer, self.nozzle(printer))
        material = self.job_material(job, first)

        with self.assertRaises(sqlite3.IntegrityError):
            self.booking(
                second,
                "consumption",
                -100,
                "wrong-spool",
                material,
            )

        self.booking(
            first,
            "consumption",
            -100,
            "correct-spool",
            material,
        )

        self.assertEqual(self.balance(first), 900)

    def test_calibration_scope_and_uniqueness(self):
        spool = self.spool()
        printer = self.printer("Test printer")

        first_nozzle = self.nozzle(printer, 400)
        second_nozzle = self.nozzle(printer, 250)

        first = self.calibration(
            spool, printer, first_nozzle
        )
        second = self.calibration(
            spool, printer, second_nozzle
        )
        duplicate = self.calibration(
            spool, printer, first_nozzle
        )

        self.confirm(first)
        self.confirm(second)

        with self.assertRaises(sqlite3.IntegrityError):
            self.confirm(duplicate)

        self.assertEqual(
            self.scalar(
                """
                SELECT COUNT(*) FROM calibrations
                WHERE status = 'confirmed'
                """
            ),
            2,
        )

    def test_calibration_confirmation_requires_identity(self):
        spool = self.spool()
        printer = self.printer("Test printer")
        nozzle = self.nozzle(printer)

        calibration = self.calibration(
            spool, printer, nozzle
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                """
                UPDATE calibrations SET status = 'confirmed'
                WHERE id = ?
                """,
                (calibration,),
            )

    def test_slot_assignment_and_history(self):
        printer = self.printer("Test printer")

        feeder = self.c.execute(
            """
            INSERT INTO feeder_units(printer_id, name)
            VALUES (?, 'Test feeder')
            """,
            (printer,),
        ).lastrowid

        slots = [
            self.c.execute(
                """
                INSERT INTO feeder_slots(feeder_id, slot_number)
                VALUES (?, ?)
                """,
                (feeder, number),
            ).lastrowid
            for number in range(1, 5)
        ]

        spool = self.spool(serial=1)
        other = self.spool(serial=2)

        assignment = self.c.execute(
            """
            INSERT INTO slot_assignments(slot_id, spool_id)
            VALUES (?, ?)
            """,
            (slots[0], spool),
        ).lastrowid

        for slot, selected in (
            (slots[0], other),
            (slots[1], spool),
        ):
            with self.assertRaises(sqlite3.IntegrityError):
                self.c.execute(
                    """
                    INSERT INTO slot_assignments(slot_id, spool_id)
                    VALUES (?, ?)
                    """,
                    (slot, selected),
                )

        self.c.execute(
            """
            UPDATE slot_assignments
            SET released_at = assigned_at
            WHERE id = ?
            """,
            (assignment,),
        )

        self.c.execute(
            """
            INSERT INTO slot_assignments(slot_id, spool_id)
            VALUES (?, ?)
            """,
            (slots[1], spool),
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                """
                UPDATE slot_assignments SET released_at = NULL
                WHERE id = ?
                """,
                (assignment,),
            )

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                "DELETE FROM slot_assignments WHERE id = ?",
                (assignment,),
            )

        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM slot_assignments"),
            2,
        )

    def test_asn_calibration_scope_must_match(self):
        first = self.spool(serial=1)
        second = self.spool(serial=2)
        printer = self.printer("Test printer")
        nozzle = self.nozzle(printer)

        calibration = self.calibration(
            first, printer, nozzle
        )

        sql = """
            INSERT INTO asn_profile_mappings(
                spool_id, printer_id, nozzle_config_id,
                calibration_id, profile_namespace, profile_name
            )
            VALUES (?, ?, ?, ?, 'test', 'Test profile')
        """

        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                sql,
                (second, printer, nozzle, calibration),
            )

        self.c.execute(
            sql,
            (first, printer, nozzle, calibration),
        )

        self.assertEqual(
            self.scalar(
                "SELECT sync_status FROM asn_profile_mappings"
            ),
            "pending",
        )


if __name__ == "__main__":
    unittest.main()
