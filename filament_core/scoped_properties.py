"""Explicit properties belonging to batches and physical spools.

Records are returned separately by scope and provenance.
No automatic precedence or print profile is derived.
"""

from __future__ import annotations

import sqlite3

from .contracts import SQLITE_INT_MAX
from .database import transaction
from .products import Property, ProductCatalogue


_ALLOWED_SOURCE_KINDS = frozenset({
    "manufacturer",
    "label",
    "measurement",
    "research",
    "manual",
    "import",
})


class ScopedPropertyError(ValueError):
    """Invalid scoped property operation."""


class ScopeNotFoundError(LookupError):
    """The referenced batch or spool does not exist."""


def _identifier(value):
    if type(value) is not int:
        raise TypeError("Identifier must be an integer")

    if not 1 <= value <= SQLITE_INT_MAX:
        raise ScopedPropertyError("Identifier out of range")

    return value


def _optional_text(value):
    if value is None:
        return None

    if not isinstance(value, str):
        raise TypeError("Expected text or None")

    value = value.strip()

    if "\x00" in value:
        raise ScopedPropertyError("Null character in text")

    return value or None


def _key(value):
    # The canonical Property contract validates property keys.
    # A temporary positive numeric value is sufficient for
    # validation and is never written to the database.
    return Property(value, 1).key


class ScopedProperties:
    """Store explicit properties on a caller-owned connection."""

    _SCOPES = {
        "batch": ("batches", "batch_id"),
        "spool": ("spools", "spool_id"),
    }

    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection
        self.catalogue = ProductCatalogue(connection)

    def _owner(self, scope, owner_id):
        owner_id = _identifier(owner_id)

        table, _ = self._SCOPES[scope]

        row = self.connection.execute(
            f"SELECT * FROM {table} WHERE id = ?",
            (owner_id,),
        ).fetchone()

        if row is None:
            raise ScopeNotFoundError(
                f"Unknown {scope}: {owner_id}"
            )

        return dict(row)

    def _add(
        self,
        scope,
        owner_id,
        properties,
        *,
        source_kind,
        locator=None,
        evidence=None,
    ):
        owner_id = _identifier(owner_id)

        if not isinstance(source_kind, str):
            raise TypeError("Source kind must be text")

        if source_kind not in _ALLOWED_SOURCE_KINDS:
            raise ScopedPropertyError("Unsupported source kind")

        locator = _optional_text(locator)
        evidence = _optional_text(evidence)

        properties = tuple(properties)

        if not properties:
            raise ScopedPropertyError("No properties supplied")

        if any(not isinstance(p, Property) for p in properties):
            raise TypeError("Expected Property instances")

        keys = [p.key for p in properties]

        if len(set(keys)) != len(keys):
            raise ScopedPropertyError(
                "Duplicate property in one operation"
            )

        _, column = self._SCOPES[scope]

        ids = []

        with transaction(self.connection):
            self._owner(scope, owner_id)

            for prop in properties:
                number = None
                text = None

                if isinstance(prop.value, str):
                    text = prop.value
                else:
                    number = prop.value

                result = self.connection.execute(
                    f"""
                    INSERT INTO scoped_properties(
                        {column},
                        property_key,
                        number_value,
                        text_value,
                        unit,
                        source_kind,
                        locator,
                        evidence
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        owner_id,
                        prop.key,
                        number,
                        text,
                        prop.unit,
                        source_kind,
                        locator,
                        evidence,
                    ),
                )

                ids.append(result.lastrowid)

            return ids

    def add_batch_properties(
        self,
        batch_id,
        properties,
        *,
        source_kind,
        locator=None,
        evidence=None,
    ):
        return self._add(
            "batch",
            batch_id,
            properties,
            source_kind=source_kind,
            locator=locator,
            evidence=evidence,
        )

    def add_spool_properties(
        self,
        spool_id,
        properties,
        *,
        source_kind,
        locator=None,
        evidence=None,
    ):
        return self._add(
            "spool",
            spool_id,
            properties,
            source_kind=source_kind,
            locator=locator,
            evidence=evidence,
        )

    def _list(self, scope, owner_id, key=None):
        self._owner(scope, owner_id)

        _, column = self._SCOPES[scope]

        sql = (
            "SELECT * FROM scoped_properties "
            f"WHERE {column} = ?"
        )

        parameters = [owner_id]

        if key is not None:
            sql += " AND property_key = ?"
            parameters.append(_key(key))

        sql += " ORDER BY property_key, id"

        return [
            dict(row)
            for row in self.connection.execute(
                sql,
                parameters,
            )
        ]

    def list_batch_properties(self, batch_id, *, key=None):
        return self._list("batch", batch_id, key)

    def list_spool_properties(self, spool_id, *, key=None):
        return self._list("spool", spool_id, key)

    def candidates_for_spool(self, spool_id, *, key=None):
        """Return separate candidate groups without precedence."""

        spool = self._owner("spool", spool_id)
        batch_id = spool["batch_id"]

        return {
            "spool_id": spool_id,
            "product_id": spool["product_id"],
            "batch_id": batch_id,
            "product": self.catalogue.list_properties(
                spool["product_id"],
                key=key,
            ),
            "batch": (
                []
                if batch_id is None
                else self.list_batch_properties(
                    batch_id,
                    key=key,
                )
            ),
            "spool": self.list_spool_properties(
                spool_id,
                key=key,
            ),
        }
