"""Local SQLite database and transactional schema migrations.

No printer, network or Home Assistant dependencies.
No database is opened implicitly during import.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


APPLICATION_ID = 0x46494C4D
MIN_SQLITE_VERSION = (3, 37, 0)
MIGRATION_DIR = Path(__file__).parent / "migrations"


class DatabaseError(RuntimeError):
    """Database identification, integrity or migration error."""


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    sql: str
    checksum: str


def _load_migrations() -> tuple[Migration, ...]:
    migrations = []

    for path in sorted(MIGRATION_DIR.glob("*.sql")):
        match = re.fullmatch(
            r"([0-9]{3})_([a-z0-9_]+)\.sql",
            path.name,
        )

        if match is None:
            raise DatabaseError(
                f"Invalid migration filename: {path.name}"
            )

        version = int(match.group(1))
        sql = path.read_text(encoding="utf-8")
        checksum = hashlib.sha256(
            sql.encode("utf-8")
        ).hexdigest()

        migrations.append(
            Migration(version, path.name, sql, checksum)
        )

    versions = [m.version for m in migrations]

    if not versions or versions != list(
        range(1, len(versions) + 1)
    ):
        raise DatabaseError(
            "Migration versions must be consecutive"
        )

    return tuple(migrations)


def _connect(
    path: str | Path,
    *,
    create: bool,
) -> sqlite3.Connection:
    if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
        raise DatabaseError("SQLite 3.37 or newer is required")

    if str(path) == ":memory:":
        raise ValueError("An explicit filesystem path is required")

    path = Path(path).resolve()
    mode = "rwc" if create else "rw"

    connection = sqlite3.connect(
        f"{path.as_uri()}?mode={mode}",
        uri=True,
        isolation_level=None,
        timeout=10.0,
    )

    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA recursive_triggers = ON")
        connection.execute("PRAGMA busy_timeout = 10000")

        if connection.execute(
            "PRAGMA foreign_keys"
        ).fetchone()[0] != 1:
            raise DatabaseError("Foreign keys are disabled")

        return connection

    except BaseException:
        connection.close()
        raise


@contextmanager
def transaction(
    connection: sqlite3.Connection,
) -> Iterator[sqlite3.Connection]:
    """One explicit, serialized write transaction."""

    if connection.in_transaction:
        raise DatabaseError("Nested transactions are not supported")

    connection.execute("BEGIN IMMEDIATE")

    try:
        yield connection
        connection.commit()

    except BaseException:
        connection.rollback()
        raise



# Only explicitly selected registration operations may join
# the outer composite registration transaction. Ordinary
# nested transaction() calls remain forbidden.
_registration_connection = ContextVar(
    "registration_connection", default=None
)


@contextmanager
def registration_transaction(connection):
    if _registration_connection.get() is not None:
        raise DatabaseError("Nested registration is forbidden")

    with transaction(connection):
        token = _registration_connection.set(connection)
        try:
            yield connection
        finally:
            _registration_connection.reset(token)


@contextmanager
def registration_step(connection):
    if _registration_connection.get() is connection:
        if not connection.in_transaction:
            raise DatabaseError("Registration transaction missing")
        yield connection
    else:
        with transaction(connection):
            yield connection


def _pragma_int(
    connection: sqlite3.Connection,
    name: str,
) -> int:
    if name not in ("application_id", "user_version"):
        raise ValueError("Unsupported PRAGMA")

    return int(
        connection.execute(f"PRAGMA {name}").fetchone()[0]
    )


def _execute_migration(
    connection: sqlite3.Connection,
    migration: Migration,
) -> None:
    """Execute SQL without executescript's implicit commit.

    complete_statement also supports multiline CREATE TRIGGER
    statements containing internal semicolons.
    """

    pending = ""

    for line in migration.sql.splitlines(keepends=True):
        pending += line

        if sqlite3.complete_statement(pending):
            connection.execute(pending)
            pending = ""

    if pending.strip():
        raise DatabaseError(
            f"Incomplete SQL in {migration.name}"
        )


def _bootstrap(connection: sqlite3.Connection) -> None:
    application_id = _pragma_int(connection, "application_id")
    user_version = _pragma_int(connection, "user_version")

    if application_id == APPLICATION_ID:
        return

    if application_id != 0 or user_version != 0:
        raise DatabaseError("Foreign database application ID")

    objects = connection.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE name NOT LIKE 'sqlite_%'
        """
    ).fetchall()

    if objects:
        raise DatabaseError(
            "Refusing to initialize a nonempty foreign database"
        )

    connection.execute(
        f"PRAGMA application_id = {APPLICATION_ID}"
    )

    connection.execute(
        """
        CREATE TABLE schema_migrations (
            version INTEGER PRIMARY KEY CHECK (version > 0),
            name TEXT NOT NULL UNIQUE,
            checksum TEXT NOT NULL CHECK (length(checksum) = 64),
            applied_at TEXT NOT NULL DEFAULT (
                strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            )
        ) STRICT
        """
    )


def _applied_count(
    connection: sqlite3.Connection,
    migrations: tuple[Migration, ...],
) -> int:
    if _pragma_int(
        connection, "application_id"
    ) != APPLICATION_ID:
        raise DatabaseError("Not a filament database")

    rows = connection.execute(
        """
        SELECT version, name, checksum
        FROM schema_migrations
        ORDER BY version
        """
    ).fetchall()

    if len(rows) > len(migrations):
        raise DatabaseError("Database schema is newer than software")

    for row, migration in zip(rows, migrations):
        actual = (
            row["version"],
            row["name"],
            row["checksum"],
        )

        expected = (
            migration.version,
            migration.name,
            migration.checksum,
        )

        if actual != expected:
            raise DatabaseError(
                "Migration history or checksum mismatch"
            )

    if _pragma_int(
        connection, "user_version"
    ) != len(rows):
        raise DatabaseError("Schema version mismatch")

    return len(rows)


def verify_integrity(
    connection: sqlite3.Connection,
) -> None:
    results = [
        row[0]
        for row in connection.execute("PRAGMA integrity_check")
    ]

    if results != ["ok"]:
        raise DatabaseError(
            f"SQLite integrity check failed: {results!r}"
        )

    if connection.execute(
        "PRAGMA foreign_key_check"
    ).fetchone() is not None:
        raise DatabaseError("Foreign key integrity check failed")


def initialize_database(path: str | Path) -> int:
    """Explicitly create or migrate a filament database.

    All pending migrations are applied atomically.
    Existing foreign databases are refused.
    Returns the resulting schema version.
    """

    migrations = _load_migrations()
    connection = _connect(path, create=True)

    try:
        with transaction(connection):
            _bootstrap(connection)

            count = _applied_count(connection, migrations)

            for migration in migrations[count:]:
                _execute_migration(connection, migration)

                connection.execute(
                    """
                    INSERT INTO schema_migrations(
                        version, name, checksum
                    )
                    VALUES (?, ?, ?)
                    """,
                    (
                        migration.version,
                        migration.name,
                        migration.checksum,
                    ),
                )

                connection.execute(
                    f"PRAGMA user_version = {migration.version}"
                )

            verify_integrity(connection)

        return len(migrations)

    finally:
        connection.close()


@contextmanager
def open_database(
    path: str | Path,
) -> Iterator[sqlite3.Connection]:
    """Open an existing, current filament database.

    Does not create a database or apply migrations implicitly.
    """

    migrations = _load_migrations()
    connection = _connect(path, create=False)

    try:
        if _applied_count(
            connection, migrations
        ) != len(migrations):
            raise DatabaseError(
                "Explicit database migration is required"
            )

        yield connection

    finally:
        connection.close()
