"""Printer-independent product catalogue and evidence handling.

All database access uses an explicitly supplied connection.
No printer access, network access or implicit database creation.
"""

from __future__ import annotations

import math
import re
import sqlite3

from dataclasses import dataclass
from typing import Iterable
from urllib.parse import urlsplit

from .contracts import SQLITE_INT_MAX
from .database import transaction
from .database import registration_step


SOURCE_KINDS = frozenset({
    "manufacturer",
    "label",
    "measurement",
    "research",
    "manual",
    "import",
})


class CatalogueError(ValueError):
    """Invalid or inconsistent catalogue operation."""


class CatalogueNotFoundError(LookupError):
    """Requested catalogue entity does not exist."""


class AmbiguousPropertyError(CatalogueError):
    """Conflicting manufacturer values require explicit resolution."""


def _identifier(value: int) -> int:
    if type(value) is not int:
        raise TypeError("Identifier must be an integer")

    if not 1 <= value <= SQLITE_INT_MAX:
        raise CatalogueError("Identifier outside valid range")

    return value


def _required_text(value: str, field: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field} must be a string")

    value = value.strip()

    if not value:
        raise CatalogueError(f"{field} must not be empty")

    if "\x00" in value:
        raise CatalogueError(f"{field} contains a null character")

    return value


def _optional_text(value, field: str) -> str | None:
    if value is None:
        return None

    if not isinstance(value, str):
        raise TypeError(f"{field} must be a string or None")

    value = value.strip()

    if not value:
        return None

    if "\x00" in value:
        raise CatalogueError(f"{field} contains a null character")

    return value


def _website(value: str | None) -> str | None:
    value = _optional_text(value, "website")

    if value is None:
        return None

    if any(character.isspace() for character in value):
        raise CatalogueError("Website contains whitespace")

    try:
        parts = urlsplit(value)

        if (
            parts.scheme.lower() not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
        ):
            raise CatalogueError("Invalid manufacturer website")

        # Accessing port also validates its syntax.
        _ = parts.port

    except ValueError as exc:
        raise CatalogueError("Invalid manufacturer website") from exc

    return value


def _rgb(value: str | None) -> str | None:
    value = _optional_text(value, "rgb_hex")

    if value is None:
        return None

    if re.fullmatch(r"#[0-9a-fA-F]{6}", value) is None:
        raise CatalogueError("Colour must have the format #RRGGBB")

    return value.upper()


def _property_key(value: str) -> str:
    value = _required_text(value, "property_key")

    if re.fullmatch(r"[a-z][a-z0-9_]*", value) is None:
        raise CatalogueError(
            "Property keys must use canonical lower-case identifiers"
        )

    return value


@dataclass(frozen=True, slots=True)
class Property:
    """One explicitly supplied material property.

    Unknown properties are represented by absence.
    None is not a fabricated property value.
    """

    key: str
    value: int | float | str
    unit: str | None = None

    def __post_init__(self):
        key = _property_key(self.key)
        unit = _optional_text(self.unit, "unit")

        value = self.value

        if type(value) in (int, float):
            try:
                value = float(value)
            except OverflowError as exc:
                raise CatalogueError("Numeric value is too large") from exc

            if not math.isfinite(value):
                raise CatalogueError("Numeric value must be finite")

        elif isinstance(value, str):
            value = _required_text(value, "property value")

        else:
            raise TypeError(
                "Property value must be numeric or text"
            )

        if key == "density_g_cm3":
            if type(value) is not float or value <= 0:
                raise CatalogueError(
                    "Density must be a positive numeric value"
                )

        object.__setattr__(self, "key", key)
        object.__setattr__(self, "value", value)
        object.__setattr__(self, "unit", unit)


class ProductCatalogue:
    """Transactional operations using a caller-owned connection."""

    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

        if self.connection.row_factory is not sqlite3.Row:
            raise CatalogueError(
                "Use a connection from filament_core.database"
            )

        enabled = self.connection.execute(
            "PRAGMA foreign_keys"
        ).fetchone()[0]

        if enabled != 1:
            raise CatalogueError("Foreign keys must be enabled")

    def get_manufacturer(self, manufacturer_id: int) -> dict:
        row = self.connection.execute(
            """
            SELECT id, name, website
            FROM manufacturers
            WHERE id = ?
            """,
            (_identifier(manufacturer_id),),
        ).fetchone()

        if row is None:
            raise CatalogueNotFoundError("Manufacturer not found")

        return dict(row)

    def list_manufacturers(self) -> list[dict]:
        return [
            dict(row)
            for row in self.connection.execute(
                """
                SELECT id, name, website
                FROM manufacturers
                ORDER BY name COLLATE NOCASE, id
                """
            )
        ]

    def create_manufacturer(
        self,
        name: str,
        website: str | None = None,
    ) -> int:
        name = _required_text(name, "manufacturer name")
        website = _website(website)

        with registration_step(self.connection):
            result = self.connection.execute(
                """
                INSERT INTO manufacturers(name, website)
                VALUES (?, ?)
                """,
                (name, website),
            )

            return result.lastrowid

    def update_manufacturer(
        self,
        manufacturer_id: int,
        *,
        name: str,
        website: str | None = None,
    ) -> dict:
        manufacturer_id = _identifier(manufacturer_id)
        name = _required_text(name, "manufacturer name")
        website = _website(website)

        with registration_step(self.connection):
            self.get_manufacturer(manufacturer_id)

            self.connection.execute(
                """
                UPDATE manufacturers
                SET name = ?, website = ?
                WHERE id = ?
                """,
                (name, website, manufacturer_id),
            )

            return self.get_manufacturer(manufacturer_id)

    def get_product(self, product_id: int) -> dict:
        row = self.connection.execute(
            """
            SELECT p.*, m.name AS manufacturer_name,
                   m.website AS manufacturer_website
            FROM material_products AS p
            JOIN manufacturers AS m
              ON m.id = p.manufacturer_id
            WHERE p.id = ?
            """,
            (_identifier(product_id),),
        ).fetchone()

        if row is None:
            raise CatalogueNotFoundError("Material product not found")

        return dict(row)

    def list_products(
        self,
        *,
        manufacturer_id: int | None = None,
        material_family: str | None = None,
    ) -> list[dict]:
        sql = """
            SELECT p.*, m.name AS manufacturer_name,
                   m.website AS manufacturer_website
            FROM material_products AS p
            JOIN manufacturers AS m
              ON m.id = p.manufacturer_id
            WHERE 1 = 1
        """

        parameters = []

        if manufacturer_id is not None:
            sql += " AND p.manufacturer_id = ?"
            parameters.append(_identifier(manufacturer_id))

        if material_family is not None:
            sql += " AND p.material_family = ? COLLATE NOCASE"
            parameters.append(
                _required_text(material_family, "material_family")
            )

        sql += """
            ORDER BY m.name COLLATE NOCASE,
                     p.material_family COLLATE NOCASE,
                     p.name COLLATE NOCASE,
                     p.color_name COLLATE NOCASE,
                     p.id
        """

        return [
            dict(row)
            for row in self.connection.execute(sql, parameters)
        ]

    @staticmethod
    def _product_values(
        name,
        material_family,
        article_number,
        color_name,
        rgb_hex,
    ):
        return (
            _required_text(name, "product name"),
            _required_text(material_family, "material_family"),
            _optional_text(article_number, "article_number"),
            _optional_text(color_name, "color_name"),
            _rgb(rgb_hex),
        )

    def create_product(
        self,
        manufacturer_id: int,
        name: str,
        material_family: str,
        *,
        article_number: str | None = None,
        color_name: str | None = None,
        rgb_hex: str | None = None,
    ) -> int:
        manufacturer_id = _identifier(manufacturer_id)

        values = self._product_values(
            name,
            material_family,
            article_number,
            color_name,
            rgb_hex,
        )

        with registration_step(self.connection):
            self.get_manufacturer(manufacturer_id)

            result = self.connection.execute(
                """
                INSERT INTO material_products(
                    manufacturer_id,
                    name,
                    material_family,
                    article_number,
                    color_name,
                    rgb_hex
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (manufacturer_id, *values),
            )

            return result.lastrowid

    def update_product(
        self,
        product_id: int,
        *,
        name: str,
        material_family: str,
        article_number: str | None = None,
        color_name: str | None = None,
        rgb_hex: str | None = None,
    ) -> dict:
        """Replace editable product metadata.

        Identity and manufacturer assignment are preserved.
        Optional fields supplied as None are cleared.
        Existing evidence remains attached to the product.
        """

        product_id = _identifier(product_id)

        values = self._product_values(
            name,
            material_family,
            article_number,
            color_name,
            rgb_hex,
        )

        with registration_step(self.connection):
            self.get_product(product_id)

            self.connection.execute(
                """
                UPDATE material_products
                SET name = ?,
                    material_family = ?,
                    article_number = ?,
                    color_name = ?,
                    rgb_hex = ?
                WHERE id = ?
                """,
                (*values, product_id),
            )

            return self.get_product(product_id)

    def add_source(
        self,
        product_id: int,
        source_kind: str,
        *,
        locator: str | None = None,
        evidence: str | None = None,
        properties: Iterable[Property] = (),
    ) -> int:
        """Store a source and its properties atomically.

        A locator may refer to a manufacturer page,
        document or externally stored label photograph.
        No external resource is fetched or copied here.
        """

        product_id = _identifier(product_id)

        source_kind = _required_text(
            source_kind,
            "source_kind",
        )

        if source_kind not in SOURCE_KINDS:
            raise CatalogueError("Unsupported source kind")

        locator = _optional_text(locator, "locator")
        evidence = _optional_text(evidence, "evidence")

        properties = tuple(properties)

        if any(not isinstance(p, Property) for p in properties):
            raise TypeError("Expected Property instances")

        keys = [p.key for p in properties]

        if len(set(keys)) != len(keys):
            raise CatalogueError(
                "A source cannot contain the same property twice"
            )

        if not properties and locator is None and evidence is None:
            raise CatalogueError("Empty source is not meaningful")

        with registration_step(self.connection):
            self.get_product(product_id)

            result = self.connection.execute(
                """
                INSERT INTO product_sources(
                    product_id, source_kind, locator, evidence
                )
                VALUES (?, ?, ?, ?)
                """,
                (product_id, source_kind, locator, evidence),
            )

            source_id = result.lastrowid

            for prop in properties:
                number_value = None
                text_value = None

                if isinstance(prop.value, str):
                    text_value = prop.value
                else:
                    number_value = prop.value

                self.connection.execute(
                    """
                    INSERT INTO product_properties(
                        product_id,
                        property_key,
                        number_value,
                        text_value,
                        unit,
                        source_id
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        product_id,
                        prop.key,
                        number_value,
                        text_value,
                        prop.unit,
                        source_id,
                    ),
                )

            return source_id

    def list_sources(self, product_id: int) -> list[dict]:
        self.get_product(product_id)

        return [
            dict(row)
            for row in self.connection.execute(
                """
                SELECT *
                FROM product_sources
                WHERE product_id = ?
                ORDER BY id
                """,
                (product_id,),
            )
        ]

    def list_properties(
        self,
        product_id: int,
        *,
        key: str | None = None,
    ) -> list[dict]:
        self.get_product(product_id)

        sql = """
            SELECT p.*,
                   s.source_kind,
                   s.locator,
                   s.evidence,
                   s.captured_at
            FROM product_properties AS p
            JOIN product_sources AS s
              ON s.id = p.source_id
             AND s.product_id = p.product_id
            WHERE p.product_id = ?
        """

        parameters = [product_id]

        if key is not None:
            sql += " AND p.property_key = ?"
            parameters.append(_property_key(key))

        sql += " ORDER BY p.property_key, p.source_id, p.id"

        return [
            dict(row)
            for row in self.connection.execute(
                sql,
                parameters,
            )
        ]

    def manufacturer_property(
        self,
        product_id: int,
        key: str,
    ) -> Property | None:
        """Return an unambiguous explicit manufacturer value.

        Research, manual and imported values are not silently
        promoted to manufacturer values.

        Missing values return None. Conflicting manufacturer
        sources are not resolved by guessing or newest-date wins.
        """

        key = _property_key(key)

        rows = [
            row
            for row in self.list_properties(
                product_id,
                key=key,
            )
            if row["source_kind"] == "manufacturer"
        ]

        if not rows:
            return None

        def unpack(row):
            value = row["number_value"]

            if value is None:
                value = row["text_value"]

            return Property(
                row["property_key"],
                value,
                row["unit"],
            )

        first = unpack(rows[0])

        if any(unpack(row) != first for row in rows[1:]):
            raise AmbiguousPropertyError(
                f"Conflicting manufacturer values for {key}"
            )

        return first
