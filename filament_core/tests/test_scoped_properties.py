"""Offline material property scope tests."""

import sqlite3
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from filament_core import database
from filament_core.labels import LabelRegistry
from filament_core.products import ProductCatalogue, Property
from filament_core.spools import SpoolRegistry

from filament_core.scoped_properties import (
    ScopedProperties,
    ScopedPropertyError,
    ScopeNotFoundError,
)


class ScopedPropertyTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="filament-scoped-properties-"
        )

        self.addCleanup(temporary.cleanup)

        self.path = Path(temporary.name) / "test.sqlite3"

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

        self.catalogue = ProductCatalogue(self.c)

        maker = self.catalogue.create_manufacturer(
            "Synthetic manufacturer"
        )

        self.product = self.catalogue.create_product(
            maker,
            "Synthetic PLA",
            "PLA",
        )

        self.other_product = self.catalogue.create_product(
            maker,
            "Other synthetic material",
            "PLA",
        )

        self.spools = SpoolRegistry(self.c)
        self.properties = ScopedProperties(self.c)

        self.first = self.spools.register(
            self.product,
            batch_code="A",
        )

        self.second = self.spools.register(
            self.product,
            batch_code="A",
        )

        self.third = self.spools.register(
            self.product,
            batch_code="B",
        )

    def add_batch(self, value=1.25):
        return self.properties.add_batch_properties(
            self.first["batch_id"],
            [Property("density_g_cm3", value)],
            source_kind="measurement",
            evidence="Synthetic batch evidence",
        )

    def add_spool(self, value=1.26):
        return self.properties.add_spool_properties(
            self.first["id"],
            [Property("density_g_cm3", value)],
            source_kind="measurement",
        )

    def candidates(self, spool):
        return self.properties.candidates_for_spool(
            spool["id"],
            key="density_g_cm3",
        )

    def test_batch_is_shared_within_batch(self):
        self.add_batch()

        for spool in (self.first, self.second):
            rows = self.candidates(spool)["batch"]

            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["number_value"], 1.25)
            self.assertEqual(
                rows[0]["source_kind"],
                "measurement",
            )

    def test_spool_property_is_individual(self):
        self.add_spool()

        self.assertEqual(
            self.candidates(self.first)["spool"][0]["number_value"],
            1.26,
        )

        self.assertEqual(
            self.candidates(self.second)["spool"],
            [],
        )

    def test_product_batch_and_spool_stay_separate(self):
        self.catalogue.add_source(
            self.product,
            "manufacturer",
            properties=[
                Property("density_g_cm3", 1.24),
            ],
        )

        self.add_batch()
        self.add_spool()

        result = self.candidates(self.first)

        self.assertEqual(
            result["product"][0]["number_value"],
            1.24,
        )

        self.assertEqual(
            result["batch"][0]["number_value"],
            1.25,
        )

        self.assertEqual(
            result["spool"][0]["number_value"],
            1.26,
        )

        self.assertEqual(
            self.catalogue.manufacturer_property(
                self.product,
                "density_g_cm3",
            ).value,
            1.24,
        )

        self.assertNotIn("effective_value", result)

    def test_other_batch_and_product_are_isolated(self):
        self.add_batch()
        self.add_spool()

        other = self.spools.register(
            self.other_product,
            batch_code="A",
        )

        for spool in (self.third, other):
            result = self.candidates(spool)

            self.assertEqual(result["batch"], [])
            self.assertEqual(result["spool"], [])

    def test_unknown_properties_remain_absent(self):
        spool = self.spools.register(self.product)
        result = self.candidates(spool)

        self.assertIsNone(result["batch_id"])
        self.assertEqual(result["product"], [])
        self.assertEqual(result["batch"], [])
        self.assertEqual(result["spool"], [])

    def test_invalid_inputs_are_rejected(self):
        for kind in ("asn_default", "calibrated", ""):
            with self.assertRaises(ScopedPropertyError):
                self.properties.add_spool_properties(
                    self.first["id"],
                    [Property("density_g_cm3", 1.24)],
                    source_kind=kind,
                )

        with self.assertRaises(ScopedPropertyError):
            self.properties.add_spool_properties(
                self.first["id"],
                [],
                source_kind="manual",
            )

        with self.assertRaises(TypeError):
            self.properties.list_spool_properties(True)

        with self.assertRaises(ScopedPropertyError):
            self.properties.add_spool_properties(
                self.first["id"],
                [
                    Property("density_g_cm3", 1.24),
                    Property("density_g_cm3", 1.25),
                ],
                source_kind="manual",
            )

        self.assertEqual(
            self.candidates(self.first)["spool"],
            [],
        )

    def test_unknown_scope_is_rejected(self):
        with self.assertRaises(ScopeNotFoundError):
            self.properties.list_batch_properties(999)

        with self.assertRaises(ScopeNotFoundError):
            self.properties.list_spool_properties(999)

        with self.assertRaises(ScopeNotFoundError):
            self.properties.add_spool_properties(
                999,
                [Property("density_g_cm3", 1.24)],
                source_kind="manual",
            )

    def test_conflicting_values_are_not_silently_resolved(self):
        self.add_batch(1.24)
        self.add_batch(1.30)

        rows = self.candidates(self.first)["batch"]

        self.assertEqual(
            [row["number_value"] for row in rows],
            [1.24, 1.30],
        )

        self.assertEqual(
            self.catalogue.list_properties(self.product),
            [],
        )

    def test_multiple_properties_are_atomic(self):
        self.c.execute(
            """
            CREATE TEMP TRIGGER fail_synthetic_property
            BEFORE INSERT ON scoped_properties
            WHEN NEW.property_key = 'force_failure'
            BEGIN
                SELECT RAISE(ABORT, 'Synthetic failure');
            END;
            """
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.properties.add_spool_properties(
                self.first["id"],
                [
                    Property("density_g_cm3", 1.24),
                    Property("force_failure", 1),
                ],
                source_kind="measurement",
            )

        self.assertEqual(
            self.properties.list_spool_properties(
                self.first["id"]
            ),
            [],
        )

        self.assertFalse(self.c.in_transaction)

    def test_database_enforces_scope_and_value_constraints(self):
        sql = """
            INSERT INTO scoped_properties(
                batch_id,
                spool_id,
                property_key,
                number_value,
                source_kind
            )
            VALUES (?, ?, ?, ?, ?)
        """

        invalid = (
            (None, None, "density_g_cm3", 1.2, "manual"),
            (
                self.first["batch_id"],
                self.first["id"],
                "density_g_cm3",
                1.2,
                "manual",
            ),
            (None, 999, "density_g_cm3", 1.2, "manual"),
            (
                None,
                self.first["id"],
                "density_g_cm3",
                0,
                "manual",
            ),
            (
                None,
                self.first["id"],
                "bad key",
                1,
                "manual",
            ),
            (
                None,
                self.first["id"],
                "temperature_c",
                float("inf"),
                "manual",
            ),
            (
                None,
                self.first["id"],
                "temperature_c",
                200,
                "asn_default",
            ),
        )

        for parameters in invalid:
            with self.subTest(parameters=parameters):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.c.execute(sql, parameters)

    def test_persistence_and_text_properties(self):
        self.add_spool()

        self.properties.add_spool_properties(
            self.first["id"],
            [
                Property(
                    "material_description",
                    "Synthetic description",
                )
            ],
            source_kind="label",
            locator="photos/synthetic.jpg",
        )

        with database.open_database(self.path) as reopened:
            registry = ScopedProperties(reopened)

            rows = registry.list_spool_properties(
                self.first["id"]
            )

            self.assertEqual(len(rows), 2)

            self.assertEqual(
                rows[1]["text_value"],
                "Synthetic description",
            )

            self.assertEqual(
                rows[1]["locator"],
                "photos/synthetic.jpg",
            )

            database.verify_integrity(reopened)

    def test_migration_from_version_three_preserves_data(self):
        path = self.path.parent / "version-three.sqlite3"
        migrations = database._load_migrations()

        self.assertEqual(len(migrations), 5)

        with patch.object(
            database,
            "_load_migrations",
            return_value=migrations[:3],
        ):
            self.assertEqual(
                database.initialize_database(path),
                3,
            )

            with database.open_database(path) as old:
                catalogue = ProductCatalogue(old)

                maker = catalogue.create_manufacturer(
                    "Synthetic old manufacturer"
                )

                product = catalogue.create_product(
                    maker,
                    "Synthetic old PLA",
                    "PLA",
                )

                catalogue.add_source(
                    product,
                    "manufacturer",
                    properties=[
                        Property("density_g_cm3", 1.24),
                    ],
                )

                labels = LabelRegistry(old)
                labels.reserve(3)

                spool = SpoolRegistry(old).register(
                    product,
                    roll_number="F0002",
                    batch_code="OLD",
                    initial_remaining_g=500,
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

            properties = ScopedProperties(upgraded)

            result = properties.candidates_for_spool(
                spool["id"]
            )

            self.assertEqual(
                result["product"][0]["number_value"],
                1.24,
            )

            self.assertEqual(result["batch"], [])
            self.assertEqual(result["spool"], [])

            self.assertEqual(
                LabelRegistry(upgraded).export_free_numbers(),
                "F0001\nF0003",
            )

            self.assertEqual(
                SpoolRegistry(upgraded).get_spool(
                    spool["id"]
                )["remaining_weight_ug"],
                500_000_000,
            )


if __name__ == "__main__":
    unittest.main()
