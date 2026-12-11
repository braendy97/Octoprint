"""Offline product catalogue tests with artificial data."""

import sqlite3
import tempfile
import unittest

from pathlib import Path

from filament_core import database
from filament_core.products import (
    AmbiguousPropertyError,
    CatalogueError,
    CatalogueNotFoundError,
    ProductCatalogue,
    Property,
)


class ProductCatalogueTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="filament-products-test-"
        )

        self.addCleanup(temporary.cleanup)

        self.path = Path(temporary.name) / "catalogue.sqlite3"

        database.initialize_database(self.path)

        context = database.open_database(self.path)

        self.connection = context.__enter__()

        self.addCleanup(
            context.__exit__,
            None,
            None,
            None,
        )

        self.catalogue = ProductCatalogue(self.connection)

        self.manufacturer = self.catalogue.create_manufacturer(
            "Synthetic manufacturer",
            "https://example.invalid",
        )

    def product(self, **kwargs):
        return self.catalogue.create_product(
            self.manufacturer,
            "Synthetic PLA",
            "PLA",
            **kwargs,
        )

    def scalar(self, sql, parameters=()):
        return self.connection.execute(
            sql,
            parameters,
        ).fetchone()[0]

    def test_create_and_list_manufacturers(self):
        other = self.catalogue.create_manufacturer(
            "Another manufacturer"
        )

        rows = self.catalogue.list_manufacturers()

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["id"], other)
        self.assertIsNone(rows[0]["website"])

    def test_manufacturer_name_is_trimmed(self):
        manufacturer = self.catalogue.create_manufacturer(
            "  Trimmed manufacturer  "
        )

        self.assertEqual(
            self.catalogue.get_manufacturer(manufacturer)["name"],
            "Trimmed manufacturer",
        )

    def test_duplicate_manufacturer_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.catalogue.create_manufacturer(
                "synthetic manufacturer"
            )

        self.assertEqual(
            len(self.catalogue.list_manufacturers()),
            1,
        )

        self.assertFalse(self.connection.in_transaction)

    def test_invalid_manufacturers(self):
        for name in ("", " ", "\x00"):
            with self.subTest(name=name):
                with self.assertRaises(CatalogueError):
                    self.catalogue.create_manufacturer(name)

        for website in (
            "file:///test",
            "javascript:alert(1)",
            "https://",
            "https://user:pass@example.invalid",
            "https://example.invalid:abc",
            "https://example.invalid/a b",
        ):
            with self.subTest(website=website):
                with self.assertRaises(CatalogueError):
                    self.catalogue.create_manufacturer(
                        "Invalid",
                        website,
                    )

    def test_update_manufacturer(self):
        row = self.catalogue.update_manufacturer(
            self.manufacturer,
            name="Renamed manufacturer",
            website=None,
        )

        self.assertEqual(row["id"], self.manufacturer)
        self.assertEqual(row["name"], "Renamed manufacturer")
        self.assertIsNone(row["website"])

    def test_optional_product_metadata(self):
        product_id = self.product()

        row = self.catalogue.get_product(product_id)

        self.assertIsNone(row["article_number"])
        self.assertIsNone(row["color_name"])
        self.assertIsNone(row["rgb_hex"])

        self.assertEqual(
            self.catalogue.list_properties(product_id),
            [],
        )

        self.assertIsNone(
            self.catalogue.manufacturer_property(
                product_id,
                "density_g_cm3",
            )
        )

    def test_product_metadata_and_colour(self):
        product_id = self.product(
            article_number="  TEST-001  ",
            color_name="Synthetic orange",
            rgb_hex="#aabbcc",
        )

        row = self.catalogue.get_product(product_id)

        self.assertEqual(row["article_number"], "TEST-001")
        self.assertEqual(row["rgb_hex"], "#AABBCC")
        self.assertEqual(
            row["manufacturer_name"],
            "Synthetic manufacturer",
        )

    def test_invalid_product(self):
        for colour in (
            "orange",
            "#XYZ123",
            "#123",
            "#12345678",
        ):
            with self.subTest(colour=colour):
                with self.assertRaises(CatalogueError):
                    self.product(rgb_hex=colour)

        with self.assertRaises(CatalogueNotFoundError):
            self.catalogue.create_product(
                999,
                "Unknown product",
                "PLA",
            )

        self.assertEqual(self.catalogue.list_products(), [])

    def test_product_list_filters(self):
        first = self.product(color_name="Synthetic orange")

        second = self.catalogue.create_product(
            self.manufacturer,
            "Synthetic PETG",
            "PETG",
        )

        other = self.catalogue.create_manufacturer(
            "Other manufacturer"
        )

        third = self.catalogue.create_product(
            other,
            "Other PLA",
            "PLA",
        )

        self.assertEqual(
            {
                row["id"]
                for row in self.catalogue.list_products(
                    manufacturer_id=self.manufacturer
                )
            },
            {first, second},
        )

        self.assertEqual(
            {
                row["id"]
                for row in self.catalogue.list_products(
                    material_family="pla"
                )
            },
            {first, third},
        )

    def test_edit_preserves_product_identity_and_evidence(self):
        product_id = self.product()

        source_id = self.catalogue.add_source(
            product_id,
            "manufacturer",
            properties=(
                Property("density_g_cm3", 1.24),
            ),
        )

        row = self.catalogue.update_product(
            product_id,
            name="Corrected product name",
            material_family="PLA",
            color_name="Synthetic orange",
        )

        self.assertEqual(row["id"], product_id)

        self.assertEqual(
            row["manufacturer_id"],
            self.manufacturer,
        )

        self.assertEqual(
            self.catalogue.list_sources(product_id)[0]["id"],
            source_id,
        )

        self.assertEqual(
            self.catalogue.manufacturer_property(
                product_id,
                "density_g_cm3",
            ).value,
            1.24,
        )

    def test_source_with_numeric_and_text_properties(self):
        product_id = self.product()

        source_id = self.catalogue.add_source(
            product_id,
            "manufacturer",
            locator="https://example.invalid/product",
            evidence="Synthetic technical data",
            properties=(
                Property("density_g_cm3", 1.24, "g/cm3"),
                Property("nozzle_temperature_min_c", 190, "C"),
                Property("material_description", "Synthetic material"),
            ),
        )

        rows = self.catalogue.list_properties(product_id)

        self.assertEqual(len(rows), 3)

        self.assertTrue(
            all(row["source_id"] == source_id for row in rows)
        )

        density = self.catalogue.manufacturer_property(
            product_id,
            "density_g_cm3",
        )

        self.assertEqual(density.value, 1.24)
        self.assertEqual(density.unit, "g/cm3")

    def test_multiple_label_references(self):
        product_id = self.product()

        for locator in (
            "photos/synthetic-front.jpg",
            "photos/synthetic-back.jpg",
        ):
            self.catalogue.add_source(
                product_id,
                "label",
                locator=locator,
            )

        self.assertEqual(
            len(self.catalogue.list_sources(product_id)),
            2,
        )

        self.assertEqual(
            self.catalogue.list_properties(product_id),
            [],
        )

    def test_research_not_promoted_to_manufacturer(self):
        product_id = self.product()

        for kind in (
            "research",
            "manual",
            "measurement",
            "import",
            "label",
        ):
            self.catalogue.add_source(
                product_id,
                kind,
                properties=(
                    Property("density_g_cm3", 1.25),
                ),
            )

        self.assertIsNone(
            self.catalogue.manufacturer_property(
                product_id,
                "density_g_cm3",
            )
        )

        self.assertEqual(
            len(self.catalogue.list_properties(product_id)),
            5,
        )

    def test_manufacturer_preferred_over_research(self):
        product_id = self.product()

        self.catalogue.add_source(
            product_id,
            "manufacturer",
            properties=(
                Property("density_g_cm3", 1.24),
            ),
        )

        self.catalogue.add_source(
            product_id,
            "research",
            properties=(
                Property("density_g_cm3", 1.31),
            ),
        )

        result = self.catalogue.manufacturer_property(
            product_id,
            "density_g_cm3",
        )

        self.assertEqual(result.value, 1.24)

    def test_equal_manufacturer_values_are_unambiguous(self):
        product_id = self.product()

        for number in range(2):
            self.catalogue.add_source(
                product_id,
                "manufacturer",
                locator=f"document-{number}",
                properties=(
                    Property("density_g_cm3", 1.24, "g/cm3"),
                ),
            )

        self.assertEqual(
            self.catalogue.manufacturer_property(
                product_id,
                "density_g_cm3",
            ).value,
            1.24,
        )

    def test_conflicting_manufacturer_values(self):
        product_id = self.product()

        for density in (1.24, 1.31):
            self.catalogue.add_source(
                product_id,
                "manufacturer",
                properties=(
                    Property("density_g_cm3", density),
                ),
            )

        with self.assertRaises(AmbiguousPropertyError):
            self.catalogue.manufacturer_property(
                product_id,
                "density_g_cm3",
            )

    def test_invalid_property_values(self):
        for value in (0, -1, "unknown", float("nan")):
            with self.subTest(value=value):
                with self.assertRaises(CatalogueError):
                    Property("density_g_cm3", value)

        for value in (None, True, [], {}):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    Property("density_g_cm3", value)

        for value in (
            float("inf"),
            float("-inf"),
            float("nan"),
        ):
            with self.assertRaises(CatalogueError):
                Property("temperature_c", value)

        with self.assertRaises(CatalogueError):
            Property("INVALID KEY", 1)

    def test_duplicate_property_rejected_without_partial_source(self):
        product_id = self.product()

        with self.assertRaises(CatalogueError):
            self.catalogue.add_source(
                product_id,
                "manufacturer",
                properties=(
                    Property("density_g_cm3", 1.24),
                    Property("density_g_cm3", 1.25),
                ),
            )

        self.assertEqual(
            self.catalogue.list_sources(product_id),
            [],
        )

    def test_database_failure_rolls_back_source_and_properties(self):
        product_id = self.product()

        self.connection.execute(
            """
            CREATE TEMP TRIGGER synthetic_source_failure
            BEFORE INSERT ON product_properties
            WHEN NEW.property_key = 'force_failure'
            BEGIN
                SELECT RAISE(ABORT, 'Synthetic test failure');
            END;
            """
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.catalogue.add_source(
                product_id,
                "manufacturer",
                properties=(
                    Property("density_g_cm3", 1.24),
                    Property("force_failure", 1),
                ),
            )

        self.assertEqual(
            self.catalogue.list_sources(product_id),
            [],
        )

        self.assertEqual(
            self.catalogue.list_properties(product_id),
            [],
        )

        self.assertFalse(self.connection.in_transaction)

    def test_default_values_are_not_stored(self):
        product_id = self.product()

        for key in (
            "density_g_cm3",
            "nozzle_temperature_c",
            "bed_temperature_c",
        ):
            self.assertIsNone(
                self.catalogue.manufacturer_property(
                    product_id,
                    key,
                )
            )

        self.assertEqual(
            self.scalar("SELECT COUNT(*) FROM product_properties"),
            0,
        )

    def test_unsupported_source_kind(self):
        product_id = self.product()

        with self.assertRaises(CatalogueError):
            self.catalogue.add_source(
                product_id,
                "asn_default",
                properties=(
                    Property("nozzle_temperature_c", 210),
                ),
            )

        self.assertEqual(
            self.catalogue.list_sources(product_id),
            [],
        )

    def test_empty_source_rejected(self):
        product_id = self.product()

        with self.assertRaises(CatalogueError):
            self.catalogue.add_source(
                product_id,
                "manufacturer",
            )

    def test_missing_entities(self):
        for operation in (
            lambda: self.catalogue.get_manufacturer(999),
            lambda: self.catalogue.get_product(999),
            lambda: self.catalogue.list_sources(999),
            lambda: self.catalogue.list_properties(999),
            lambda: self.catalogue.add_source(
                999,
                "manufacturer",
                locator="synthetic-document",
            ),
        ):
            with self.assertRaises(CatalogueNotFoundError):
                operation()

    def test_reopen_persists_catalogue(self):
        product_id = self.product()

        self.catalogue.add_source(
            product_id,
            "manufacturer",
            properties=(
                Property("density_g_cm3", 1.24),
            ),
        )

        with database.open_database(self.path) as connection:
            reopened = ProductCatalogue(connection)

            self.assertEqual(
                reopened.manufacturer_property(
                    product_id,
                    "density_g_cm3",
                ).value,
                1.24,
            )

            database.verify_integrity(connection)


if __name__ == "__main__":
    unittest.main()
