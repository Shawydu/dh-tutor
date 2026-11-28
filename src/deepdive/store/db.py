"""SQLite connection and the migration runner. Imports nothing else from deepdive."""

import re
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Self

_MIGRATION_NAME = re.compile(r"(\d{4})_[a-z0-9_]+\.sql")

_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

_SCHEMA_MIGRATIONS = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    applied_at TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
               CHECK (applied_at IS strftime('%Y-%m-%dT%H:%M:%SZ', applied_at))
)
"""


def _adapt_datetime(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("naive datetime: the database stores aware UTC instants")
    return value.astimezone(UTC).strftime(_TIMESTAMP_FORMAT)


def _convert_timestamp(value: bytes) -> datetime:
    return datetime.strptime(value.decode(), _TIMESTAMP_FORMAT).replace(tzinfo=UTC)


# The schema declares UUID and TIMESTAMP columns; PARSE_DECLTYPES returns them as native types.
# Registering our own "timestamp" converter replaces the stdlib default (deprecated since 3.12).
sqlite3.register_adapter(uuid.UUID, str)
sqlite3.register_adapter(datetime, _adapt_datetime)
sqlite3.register_converter("UUID", lambda value: uuid.UUID(value.decode()))
sqlite3.register_converter("TIMESTAMP", _convert_timestamp)


class Database:
    """One SQLite connection plus the migration runner.

    Opens with foreign keys on, WAL journaling and a 5 s busy timeout. Columns declared UUID and
    TIMESTAMP come back as `uuid.UUID` and aware UTC `datetime`.
    """

    def __init__(self, path: Path | str) -> None:
        # autocommit=True: sqlite3 never opens a transaction by itself, so `transaction()` owns
        # every BEGIN/COMMIT and executescript() cannot commit half a migration behind our back.
        self.conn = sqlite3.connect(path, autocommit=True, detect_types=sqlite3.PARSE_DECLTYPES)
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """One write transaction: takes the write lock up front, commits on success, else rolls
        back. Inside an open transaction it joins it: the outermost block commits or rolls back."""
        if self.conn.in_transaction:
            yield self.conn
            return
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    def migrate(self, source: Traversable | None = None) -> list[str]:
        """Apply every pending `NNNN_name.sql` in order, each in its own transaction.

        Returns the names applied (empty when up to date). `source` defaults to the packaged
        `deepdive.store.migrations`; tests pass a folder.
        """
        source = source or resources.files("deepdive.store.migrations")
        files: dict[int, Traversable] = {}
        for entry in source.iterdir():
            if match := _MIGRATION_NAME.fullmatch(entry.name):
                version = int(match.group(1))
                if version in files:
                    raise ValueError(f"two migrations share version {version:04d}")
                files[version] = entry
        self.conn.execute(_SCHEMA_MIGRATIONS)
        applied: list[str] = []
        # Foreign keys off so a migration can rebuild a referenced table (SQLite's 12-step
        # ALTER); the PRAGMA is a no-op inside a transaction, and foreign_key_check runs before
        # each commit instead.
        self.conn.execute("PRAGMA foreign_keys=OFF")
        try:
            for version, entry in sorted(files.items()):
                if self._apply(version, entry):
                    applied.append(entry.name.removesuffix(".sql"))
        finally:
            self.conn.execute("PRAGMA foreign_keys=ON")
        return applied

    def _apply(self, version: int, entry: Traversable) -> bool:
        """Apply one migration in its own transaction; False when it was already applied."""
        with self.transaction():
            # checked inside the write lock, so two processes migrating at once apply it once
            if self.conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version=?", (version,)
            ).fetchone():
                return False
            self.conn.executescript(entry.read_text("utf-8"))
            if broken := self.conn.execute("PRAGMA foreign_key_check").fetchall():
                raise sqlite3.IntegrityError(f"{entry.name} breaks foreign keys: {broken[:3]}")
            name = entry.name.removesuffix(".sql")
            self.conn.execute(
                "INSERT INTO schema_migrations (version, name) VALUES (?, ?)", (version, name)
            )
            return True

    def applied_migrations(self) -> list[tuple[str, datetime]]:
        """(name, applied_at) of every applied migration, oldest first.

        Raises sqlite3.OperationalError when the database was never migrated.
        """
        rows = self.conn.execute("SELECT name, applied_at FROM schema_migrations ORDER BY version")
        return [(name, applied_at) for name, applied_at in rows]

    def table_counts(self) -> dict[str, int]:
        """Row count per user table, by name; FTS shadow tables are left out."""
        names = [
            row[0]
            for row in self.conn.execute(
                "SELECT name FROM pragma_table_list WHERE schema='main' "
                "AND type IN ('table', 'virtual') "
                "AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name"
            )
        ]
        return {
            name: self.conn.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
            for name in names
        }
