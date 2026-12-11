"""Offline spool and migration tests with artificial data."""

import sqlite3
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from filament_core import database
from filament_core.products import ProductCatalogue
from filament_core.spools import (
    SpoolError,
    SpoolNotFoundError,
    SpoolRegistry,
)


class SpoolTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="filament-spools-test-"
        )

        self.addCleanup(temporary.cleanup)

        self.path = Path(temporary.name) / "spools.sqlite3"

        self.assertEqual(
            database.initialize_database(self.path),
            5,
        )

        context = database.open_database(self.path)

        self.connection = context.__enter__()

        self.addCleanup(
            context.__exit__,
            None,
            None,
            None,
        )

        self.catalogue = ProductCatalogue(self.connection)

        manufacturer = self.catalogue.create_manufacturer(
            "Synthetic manufacturer"
        )

        self.product = self.catalogue.create_product(
            manufacturer,
            "Synthetic PLA",
            "PLA",
            color_name="Synthetic green",
        )

        self.other_product = self.catalogue.create_product(
            manufacturer,
            "Other synthetic PLA",
            "PLA",
        )

        self.registry = SpoolRegistry(self.connection)

    def register(self, **kwargs):
        return self.registry.register(
            self.product,
            **kwargs,
        )

    def scalar(self, sql, parameters=()):
        return self.connection.execute(
            sql, parameters
        ).fetchone()[0]

    def test_registration_without_any_weight(self):
        spool = self.register()

        self.assertEqual(spool["roll_number"], "F0001")
        self.assertEqual(spool["status"], "active")

        for key in (
            "nominal_net_weight_ug",
            "gross_weight_ug",
            "tare_weight_ug",
            "remaining_weight_ug",
            "measured_net_weight_ug",
        ):
            self.assertIsNone(spool[key])

        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM inventory_entries"),
            0,
        )

    def test_unknown_balance_is_selectable(self):
        spool = self.register()

        rows = self.registry.list_selectable_spools()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], spool["id"])
        self.assertIsNone(rows[0]["remaining_weight_ug"])

    def test_nominal_weight_does_not_invent_balance(self):
        spool = self.register(
            nominal_net_weight_g=1000,
        )

        self.assertEqual(
            spool["nominal_net_weight_ug"],
            1_000_000_000,
        )

        self.assertIsNone(spool["remaining_weight_ug"])

    def test_estimated_opening_balance(self):
        spool = self.register(
            initial_remaining_g="420.5",
            remaining_is_estimate=True,
        )

        self.assertEqual(
            spool["remaining_weight_ug"],
            420_500_000,
        )

        self.assertEqual(
            self.scalar("SELECT note FROM inventory_entries"),
            "Estimated opening balance",
        )

    def test_gross_weight_without_tare(self):
        spool = self.register(
            gross_weight_g=850,
        )

        self.assertEqual(
            spool["gross_weight_ug"],
            850_000_000,
        )

        self.assertIsNone(spool["tare_weight_ug"])
        self.assertIsNone(spool["remaining_weight_ug"])

    def test_gross_and_tare_calculate_opening(self):
        spool = self.register(
            gross_weight_g="850.25",
            tare_weight_g=200,
        )

        self.assertEqual(
            spool["remaining_weight_ug"],
            650_250_000,
        )

        self.assertEqual(
            spool["measured_net_weight_ug"],
            650_250_000,
        )

    def test_explicit_estimate_is_preserved(self):
        spool = self.register(
            gross_weight_g=850,
            tare_weight_g=200,
            initial_remaining_g=600,
            remaining_is_estimate=True,
        )

        self.assertEqual(
            spool["remaining_weight_ug"],
            600_000_000,
        )

        self.assertEqual(
            spool["measured_net_weight_ug"],
            650_000_000,
        )

    def test_invalid_gross_and_tare_rejected(self):
        with self.assertRaises(SpoolError):
            self.register(
                gross_weight_g=100,
                tare_weight_g=200,
            )

        self.assertEqual(self.registry.list_spools(), [])

        self.assertEqual(
            self.scalar("SELECT last_serial FROM roll_sequence"),
            0,
        )

    def test_invalid_weight_inputs(self):
        for value in (-1, True, 0.1, "NaN"):
            with self.subTest(value=value):
                with self.assertRaises((ValueError, TypeError)):
                    self.register(
                        initial_remaining_g=value,
                    )

        with self.assertRaises(SpoolError):
            self.register(nominal_net_weight_g=0)

        with self.assertRaises(SpoolError):
            self.register(remaining_is_estimate=True)

    def test_roll_numbers_are_permanent(self):
        first = self.register()
        second = self.register()

        self.registry.archive(first["id"])

        third = self.register()

        self.assertEqual(first["roll_number"], "F0001")
        self.assertEqual(second["roll_number"], "F0002")
        self.assertEqual(third["roll_number"], "F0003")

        row = self.registry.get_by_roll_number("F0001")

        self.assertEqual(row["id"], first["id"])
        self.assertEqual(row["status"], "archived")

    def test_shared_batch_for_same_product(self):
        first = self.register(batch_code="BATCH-TEST")
        second = self.register(batch_code=" BATCH-TEST ")

        self.assertEqual(first["batch_id"], second["batch_id"])

        self.assertEqual(
            len(self.registry.list_batches(self.product)),
            1,
        )

    def test_same_batch_code_for_different_products(self):
        first = self.register(batch_code="TEST")

        second = self.registry.register(
            self.other_product,
            batch_code="TEST",
        )

        self.assertNotEqual(first["batch_id"], second["batch_id"])

    def test_update_metadata_preserves_identity(self):
        spool = self.register(
            initial_remaining_g=600,
        )

        updated = self.registry.update_metadata(
            spool["id"],
            batch_code="CORRECTED",
            nominal_net_weight_g=1000,
            diameter_um=1750,
            notes="Synthetic notes",
        )

        self.assertEqual(updated["id"], spool["id"])
        self.assertEqual(updated["roll_number"], "F0001")
        self.assertEqual(updated["product_id"], self.product)
        self.assertEqual(updated["batch_code"], "CORRECTED")
        self.assertEqual(updated["diameter_um"], 1750)

        self.assertEqual(
            updated["remaining_weight_ug"],
            600_000_000,
        )

    def test_weighing_does_not_change_ledger(self):
        spool = self.register(
            gross_weight_g=1000,
            tare_weight_g=200,
        )

        updated = self.registry.record_weighing(
            spool["id"],
            900,
        )

        self.assertEqual(
            updated["gross_weight_ug"],
            900_000_000,
        )

        self.assertEqual(
            updated["measured_net_weight_ug"],
            700_000_000,
        )

        self.assertEqual(
            updated["remaining_weight_ug"],
            800_000_000,
        )

        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM inventory_entries"),
            1,
        )

    def test_tare_can_be_added_later(self):
        spool = self.register(
            gross_weight_g=850,
        )

        updated = self.registry.record_weighing(
            spool["id"],
            800,
            tare_weight_g=200,
        )

        self.assertEqual(
            updated["measured_net_weight_ug"],
            600_000_000,
        )

        self.assertIsNone(updated["remaining_weight_ug"])

    def test_invalid_weighing_preserves_previous_values(self):
        spool = self.register(
            gross_weight_g=850,
            tare_weight_g=200,
        )

        with self.assertRaises(SpoolError):
            self.registry.record_weighing(
                spool["id"],
                100,
            )

        self.assertEqual(
            self.registry.get_spool(spool["id"]),
            spool,
        )

    def test_archive_unknown_balance(self):
        spool = self.register()

        archived = self.registry.archive(
            spool["id"],
            reason="disposed",
        )

        self.assertEqual(archived["status"], "archived")
        self.assertEqual(archived["archive_reason"], "disposed")
        self.assertIsNone(archived["remaining_weight_ug"])
        self.assertEqual(self.registry.list_selectable_spools(), [])
        self.assertEqual(self.registry.list_spools(), [])

        self.assertEqual(
            len(self.registry.list_spools(include_archived=True)),
            1,
        )

    def test_known_empty_spool_remains_selectable(self):
        spool = self.register(
            initial_remaining_g=0,
        )

        self.assertEqual(spool["status"], "active")
        self.assertIsNone(spool["archive_reason"])
        self.assertEqual(spool["remaining_weight_ug"], 0)

        rows = self.registry.list_selectable_spools()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], spool["id"])

        self.registry.archive(spool["id"])

        self.assertEqual(
            self.registry.list_selectable_spools(),
            [],
        )

    def test_archived_spool_is_locked(self):
        spool = self.register()

        self.registry.archive(spool["id"])

        with self.assertRaises(SpoolError):
            self.registry.record_weighing(
                spool["id"],
                500,
            )

        with self.assertRaises(SpoolError):
            self.registry.update_metadata(
                spool["id"],
                notes="Not allowed",
            )

    def test_registration_rolls_back_everything(self):
        self.connection.execute(
            """
            CREATE TEMP TRIGGER fail_synthetic_opening
            BEFORE INSERT ON inventory_entries
            BEGIN
                SELECT RAISE(ABORT, 'Synthetic failure');
            END;
            """
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.register(
                batch_code="ROLLBACK",
                initial_remaining_g=1000,
            )

        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM spools"),
            0,
        )

        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM batches"),
            0,
        )

        self.assertEqual(
            self.scalar("SELECT last_serial FROM roll_sequence"),
            0,
        )

        self.assertFalse(self.connection.in_transaction)

        self.connection.execute(
            "DROP TRIGGER fail_synthetic_opening"
        )

        self.assertEqual(
            self.register()["roll_number"],
            "F0001",
        )

    def test_unknown_spool_can_be_used_in_job(self):
        spool = self.register()

        printer = self.connection.execute(
            "INSERT INTO printers(name) VALUES ('Test printer')"
        ).lastrowid

        nozzle = self.connection.execute(
            """
            INSERT INTO nozzle_configs(
                printer_id, name, diameter_um
            )
            VALUES (?, 'Synthetic nozzle', 400)
            """,
            (printer,),
        ).lastrowid

        job = self.connection.execute(
            """
            INSERT INTO print_jobs(
                printer_id, nozzle_config_id,
                source_system, external_job_id
            )
            VALUES (?, ?, 'test', 'unknown-balance-job')
            """,
            (printer, nozzle),
        ).lastrowid

        self.connection.execute(
            """
            INSERT INTO print_job_materials(job_id, spool_id)
            VALUES (?, ?)
            """,
            (job, spool["id"]),
        )

        self.connection.execute(
            """
            UPDATE print_jobs SET status = 'printing'
            WHERE id = ?
            """,
            (job,),
        )

        self.assertEqual(
            self.scalar(
                "SELECT status FROM print_jobs WHERE id = ?",
                (job,),
            ),
            "printing",
        )

    def test_unknown_spool_can_be_assigned_to_slot(self):
        spool = self.register()

        printer = self.connection.execute(
            "INSERT INTO printers(name) VALUES ('Test printer')"
        ).lastrowid

        feeder = self.connection.execute(
            """
            INSERT INTO feeder_units(printer_id, name)
            VALUES (?, 'Synthetic feeder')
            """,
            (printer,),
        ).lastrowid

        slot = self.connection.execute(
            """
            INSERT INTO feeder_slots(feeder_id, slot_number)
            VALUES (?, 1)
            """,
            (feeder,),
        ).lastrowid

        self.connection.execute(
            """
            INSERT INTO slot_assignments(slot_id, spool_id)
            VALUES (?, ?)
            """,
            (slot, spool["id"]),
        )

        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM slot_assignments"),
            1,
        )

    def test_database_rejects_impossible_weight(self):
        spool = self.register(
            gross_weight_g=850,
            tare_weight_g=200,
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.connection.execute(
                """
                UPDATE spools SET gross_weight_ug = 1
                WHERE id = ?
                """,
                (spool["id"],),
            )

    def test_missing_spools(self):
        with self.assertRaises(SpoolNotFoundError):
            self.registry.get_spool(999)

        with self.assertRaises(SpoolNotFoundError):
            self.registry.get_by_roll_number("F9999")

    def test_migration_from_version_one_preserves_data(self):
        path = self.path.parent / "version-one.sqlite3"

        migrations = database._load_migrations()

        self.assertEqual(len(migrations), 5)

        with patch.object(
            database,
            "_load_migrations",
            return_value=migrations[:1],
        ):
            self.assertEqual(
                database.initialize_database(path),
                1,
            )

            with database.open_database(path) as old:
                manufacturer = old.execute(
                    """
                    INSERT INTO manufacturers(name)
                    VALUES ('Synthetic old manufacturer')
                    """
                ).lastrowid

                product = old.execute(
                    """
                    INSERT INTO material_products(
                        manufacturer_id,
                        name,
                        material_family
                    )
                    VALUES (?, 'Synthetic old PLA', 'PLA')
                    """,
                    (manufacturer,),
                ).lastrowid

                old.execute(
                    """
                    INSERT INTO spools(roll_serial, product_id)
                    VALUES (1, ?)
                    """,
                    (product,),
                )

                self.assertEqual(
                    old.execute(
                        "SELECT COUNT(*) FROM selectable_spools"
                    ).fetchone()[0],
                    0,
                )

        self.assertEqual(
            database.initialize_database(path),
            5,
        )

        self.assertEqual(
            database.initialize_database(path),
            5,
        )

        with database.open_database(path) as upgraded:
            database.verify_integrity(upgraded)

            registry = SpoolRegistry(upgraded)

            row = registry.get_by_roll_number("F0001")

            self.assertEqual(row["status"], "active")
            self.assertIsNone(row["gross_weight_ug"])
            self.assertIsNone(row["remaining_weight_ug"])

            self.assertEqual(
                len(registry.list_selectable_spools()),
                1,
            )

            new = registry.register(product)

            self.assertEqual(new["roll_number"], "F0002")

            applied = upgraded.execute(
                """
                SELECT version, checksum
                FROM schema_migrations
                ORDER BY version
                """
            ).fetchall()

            self.assertEqual(len(applied), 5)

            self.assertEqual(
                applied[0]["checksum"],
                migrations[0].checksum,
            )


if __name__ == "__main__":
    unittest.main()
