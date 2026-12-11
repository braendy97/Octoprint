
"""Manual inventory and confirmed parameter integration tests."""

import sqlite3
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from filament_core import database
from filament_core.roll_service import (
    RollService,
    RollServiceError,
)
from filament_core.spools import SpoolError


class RollServiceTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="filament-roll-service-"
        )

        self.addCleanup(self.temp.cleanup)

        self.path = (
            Path(self.temp.name) / "rolls.sqlite3"
        )

        self.assertEqual(
            database.initialize_database(self.path),
            5,
        )

        self.context = database.open_database(
            self.path
        )

        self.c = self.context.__enter__()

        self.addCleanup(
            self.context.__exit__,
            None, None, None,
        )

        self.service = RollService(self.c)

        maker = self.service.catalogue.create_manufacturer(
            "Synthetic manufacturer"
        )

        self.product = (
            self.service.catalogue.create_product(
                maker,
                "Synthetic PLA",
                "PLA",
            )
        )

        self.printer = self.service.create_printer(
            "Synthetic printer"
        )

        self.nozzle = self.service.create_nozzle(
            self.printer,
            "Synthetic 0.4 mm nozzle",
            400,
        )

    def register(self, **kwargs):
        return self.service.register(
            self.product,
            **kwargs,
        )

    def count_entries(self):
        return self.c.execute(
            "SELECT COUNT(*) FROM inventory_entries"
        ).fetchone()[0]

    def confirm(self, number, values, nozzle=None):
        return self.service.confirm_parameters(
            number,
            self.printer,
            self.nozzle if nozzle is None else nozzle,
            values,
            confirmed_by="synthetic-user",
            confirmed=True,
        )

    def test_unknown_weight_and_density_allowed(self):
        row = self.register()

        self.assertIsNone(
            row["remaining_weight_ug"]
        )

        self.assertEqual(
            row["status"],
            "active",
        )

        self.assertEqual(
            self.count_entries(), 0
        )

        self.assertEqual(
            len(self.service.list_selectable_rolls()),
            1,
        )

    def test_zero_opening_is_not_archived(self):
        row = self.register(
            initial_remaining_g=0,
        )

        self.assertEqual(
            row["status"], "active"
        )

        self.assertEqual(
            len(self.service.list_selectable_rolls()),
            1,
        )

    def test_unknown_to_estimated_remaining(self):
        row = self.register()
        number = row["roll_number"]

        corrected = self.service.correct_remaining(
            number,
            "450.125",
            estimated=True,
        )

        self.assertEqual(
            corrected["remaining_weight_ug"],
            450_125_000,
        )

        entry = self.c.execute(
            "SELECT * FROM inventory_entries"
        ).fetchone()

        self.assertEqual(
            entry["entry_kind"], "opening"
        )

        self.assertIn(
            "estimated", entry["note"]
        )

    def test_manual_correction_exact_delta(self):
        row = self.register(
            initial_remaining_g=500,
        )

        corrected = self.service.correct_remaining(
            row["roll_number"],
            "123.456789",
        )

        self.assertEqual(
            corrected["remaining_weight_ug"],
            123_456_789,
        )

        entry = self.c.execute(
            """
            SELECT * FROM inventory_entries
            WHERE entry_kind = 'correction'
            """
        ).fetchone()

        self.assertEqual(
            entry["delta_ug"],
            -376_543_211,
        )

    def test_correction_to_zero_remains_active(self):
        row = self.register(
            initial_remaining_g=100,
        )

        corrected = self.service.correct_remaining(
            row["roll_number"], 0
        )

        self.assertEqual(
            corrected["status"], "active"
        )

        self.assertEqual(
            corrected["remaining_weight_ug"], 0
        )

        self.assertEqual(
            len(self.service.list_selectable_rolls()),
            1,
        )

    def test_correction_from_zero_is_allowed(self):
        row = self.register(
            initial_remaining_g=0,
        )

        corrected = self.service.correct_remaining(
            row["roll_number"], 200
        )

        self.assertEqual(
            corrected["remaining_weight_ug"],
            200_000_000,
        )

    def test_noop_correction_does_not_book(self):
        row = self.register(
            initial_remaining_g=100,
        )

        self.service.correct_remaining(
            row["roll_number"], 100
        )

        self.assertEqual(
            self.count_entries(), 1
        )

    def test_negative_correction_target_rejected(self):
        row = self.register(
            initial_remaining_g=100,
        )

        with self.assertRaises(
            (ValueError, TypeError)
        ):
            self.service.correct_remaining(
                row["roll_number"], -1
            )

        self.assertEqual(
            self.service.get_roll(
                row["roll_number"]
            )["remaining_weight_ug"],
            100_000_000,
        )

        self.assertEqual(
            self.count_entries(), 1
        )

    def test_archive_requires_confirmation(self):
        row = self.register()

        with self.assertRaises(RollServiceError):
            self.service.archive(
                row["roll_number"]
            )

        self.assertEqual(
            self.service.get_roll(
                row["roll_number"]
            )["status"],
            "active",
        )

    def test_archive_positive_balance(self):
        row = self.register(
            initial_remaining_g=300,
        )

        archived = self.service.archive(
            row["roll_number"],
            confirmed=True,
        )

        self.assertEqual(
            archived["status"], "archived"
        )

        self.assertEqual(
            archived["archive_reason"],
            "manual",
        )

        self.assertEqual(
            archived["remaining_weight_ug"],
            300_000_000,
        )

        self.assertEqual(
            self.service.list_selectable_rolls(),
            [],
        )

    def test_archived_roll_cannot_be_reactivated(self):
        row = self.register()

        self.service.archive(
            row["roll_number"],
            confirmed=True,
        )

        with self.assertRaises(
            sqlite3.IntegrityError
        ):
            self.c.execute(
                """
                UPDATE spools
                SET status = 'active',
                    archive_reason = NULL,
                    archived_at = NULL
                WHERE id = ?
                """,
                (row["id"],),
            )

    def test_archived_remaining_is_locked(self):
        row = self.register()

        self.service.archive(
            row["roll_number"],
            confirmed=True,
        )

        with self.assertRaises(SpoolError):
            self.service.correct_remaining(
                row["roll_number"], 500
            )

    def test_free_label_and_manual_archive(self):
        self.service.labels.reserve(3)

        row = self.register(
            roll_number="F0003",
            initial_remaining_g=0,
        )

        self.assertEqual(
            row["roll_number"],
            "F0003",
        )

        self.assertEqual(
            self.service.labels.get_label(
                "F0003"
            )["status"],
            "active",
        )

        self.service.archive(
            "F0003", confirmed=True
        )

        self.assertEqual(
            self.service.labels.get_label(
                "F0003"
            )["status"],
            "archived",
        )

        self.assertEqual(
            self.service.labels.export_free_numbers(),
            "F0001\nF0002",
        )

        with self.assertRaises(SpoolError):
            self.register(
                roll_number="F0003"
            )

    def test_weighing_remains_optional_and_separate(self):
        row = self.register(
            initial_remaining_g=200,
        )

        weighed = self.service.record_weighing(
            row["roll_number"],
            600,
            tare_weight_g=100,
        )

        self.assertEqual(
            weighed["measured_net_weight_ug"],
            500_000_000,
        )

        self.assertEqual(
            weighed["remaining_weight_ug"],
            200_000_000,
        )

    def test_parameters_are_optional(self):
        row = self.register()

        self.assertIsNone(
            self.service.get_confirmed_parameters(
                row["roll_number"],
                self.printer,
                self.nozzle,
            )
        )

    def test_manual_parameters_without_heat_tower(self):
        row = self.register()

        result = self.confirm(
            row["roll_number"],
            {
                "nozzle_temperature_c": 210,
                "bed_temperature_c": 60,
            },
        )

        self.assertEqual(
            result["status"], "confirmed"
        )

        self.assertIsNone(
            result["calibration_date"]
        )

        self.assertEqual(
            result["parameters"][
                "nozzle_temperature_c"
            ]["value"],
            210,
        )

        self.assertEqual(
            result["parameters"][
                "nozzle_temperature_c"
            ]["origin"],
            "manual",
        )

    def test_no_parameter_confirmation_without_consent(self):
        row = self.register()

        with self.assertRaises(RollServiceError):
            self.service.confirm_parameters(
                row["roll_number"],
                self.printer,
                self.nozzle,
                {"nozzle_temperature_c": 205},
                confirmed_by="synthetic-user",
            )

        self.assertIsNone(
            self.service.get_confirmed_parameters(
                row["roll_number"],
                self.printer,
                self.nozzle,
            )
        )

    def test_nozzle_profiles_are_isolated(self):
        row = self.register()

        second = self.service.create_nozzle(
            self.printer,
            "Synthetic 0.25 mm nozzle",
            250,
        )

        self.confirm(
            row["roll_number"],
            {"nozzle_temperature_c": 205},
        )

        self.confirm(
            row["roll_number"],
            {"nozzle_temperature_c": 215},
            nozzle=second,
        )

        first_result = (
            self.service.get_confirmed_parameters(
                row["roll_number"],
                self.printer,
                self.nozzle,
            )
        )

        second_result = (
            self.service.get_confirmed_parameters(
                row["roll_number"],
                self.printer,
                second,
            )
        )

        self.assertEqual(
            first_result["parameters"][
                "nozzle_temperature_c"
            ]["value"],
            205,
        )

        self.assertEqual(
            second_result["parameters"][
                "nozzle_temperature_c"
            ]["value"],
            215,
        )

    def test_profiles_are_roll_specific(self):
        first = self.register()
        second = self.register()

        self.confirm(
            first["roll_number"],
            {"nozzle_temperature_c": 210},
        )

        self.assertIsNone(
            self.service.get_confirmed_parameters(
                second["roll_number"],
                self.printer,
                self.nozzle,
            )
        )

    def test_parameter_revision_preserves_history(self):
        row = self.register()

        first = self.confirm(
            row["roll_number"],
            {"nozzle_temperature_c": 205},
        )

        second = self.confirm(
            row["roll_number"],
            {"nozzle_temperature_c": 210},
        )

        self.assertNotEqual(
            first["id"], second["id"]
        )

        previous = self.c.execute(
            """
            SELECT status
            FROM calibrations WHERE id = ?
            """,
            (first["id"],),
        ).fetchone()[0]

        self.assertEqual(
            previous, "superseded"
        )

        self.assertEqual(
            second["parameters"][
                "nozzle_temperature_c"
            ]["value"],
            210,
        )

    def test_invalid_revision_keeps_previous_profile(self):
        row = self.register()

        first = self.confirm(
            row["roll_number"],
            {"nozzle_temperature_c": 205},
        )

        with self.assertRaises(RollServiceError):
            self.confirm(
                row["roll_number"],
                {"nozzle_temperature_c": "nan"},
            )

        current = (
            self.service.get_confirmed_parameters(
                row["roll_number"],
                self.printer,
                self.nozzle,
            )
        )

        self.assertEqual(
            current["id"], first["id"]
        )

    def test_wrong_printer_nozzle_rejected(self):
        row = self.register()

        other_printer = self.service.create_printer(
            "Synthetic other printer"
        )

        with self.assertRaises(RollServiceError):
            self.service.confirm_parameters(
                row["roll_number"],
                other_printer,
                self.nozzle,
                {"nozzle_temperature_c": 210},
                confirmed=True,
                confirmed_by="synthetic-user",
            )

    def test_archived_profile_cannot_be_changed(self):
        row = self.register()

        self.service.archive(
            row["roll_number"],
            confirmed=True,
        )

        with self.assertRaises(SpoolError):
            self.confirm(
                row["roll_number"],
                {"nozzle_temperature_c": 210},
            )

    def test_zero_balance_can_join_new_job(self):
        row = self.register(
            initial_remaining_g=0,
        )

        job = self.c.execute(
            """
            INSERT INTO print_jobs(
                printer_id,
                nozzle_config_id,
                source_system,
                external_job_id
            )
            VALUES (?, ?, 'test', 'zero-balance-job')
            """,
            (self.printer, self.nozzle),
        ).lastrowid

        self.c.execute(
            """
            INSERT INTO print_job_materials(
                job_id, spool_id
            )
            VALUES (?, ?)
            """,
            (job, row["id"]),
        )

    def test_upgrade_v4_does_not_reactivate_old_rolls(self):
        path = (
            Path(self.temp.name)
            / "historical-v4.sqlite3"
        )

        migrations = database._load_migrations()

        with patch.object(
            database,
            "_load_migrations",
            return_value=migrations[:4],
        ):
            self.assertEqual(
                database.initialize_database(path),
                4,
            )

            with database.open_database(path) as old:
                service = RollService(old)

                maker = (
                    service.catalogue.create_manufacturer(
                        "Historical manufacturer"
                    )
                )

                product = service.catalogue.create_product(
                    maker,
                    "Historical PLA",
                    "PLA",
                )

                historical = service.register(
                    product,
                    initial_remaining_g=0,
                )

                self.assertEqual(
                    historical["status"],
                    "archived",
                )

                active = service.register(product)

                self.assertEqual(
                    active["status"], "active"
                )

        self.assertEqual(
            database.initialize_database(path),
            5,
        )

        with database.open_database(path) as upgraded:
            service = RollService(upgraded)

            self.assertEqual(
                service.get_roll(
                    "F0001"
                )["status"],
                "archived",
            )

            self.assertEqual(
                service.get_roll(
                    "F0002"
                )["status"],
                "active",
            )

            self.assertEqual(
                len(service.list_selectable_rolls()),
                1,
            )

            with self.assertRaises(
                sqlite3.IntegrityError
            ):
                upgraded.execute(
                    """
                    UPDATE spools
                    SET status = 'active',
                        archive_reason = NULL,
                        archived_at = NULL
                    WHERE roll_serial = 1
                    """
                )

            database.verify_integrity(upgraded)


if __name__ == "__main__":
    unittest.main()
