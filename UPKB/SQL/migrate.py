"""Transactional SQLite migration runner for UPKB.

Only numbered SQL migrations are applied. Each migration and its checksum record
are committed atomically. No application data is imported or modified here.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
import sqlite3
from typing import Iterable

_MIGRATION_RE = re.compile(r"^(?P<version>\d{4}_[a-z0-9_]+)\.sql$")


class MigrationError(RuntimeError):
    """Raised when a migration is unsafe, inconsistent, or cannot be applied."""


def _migration_files(directory: Path) -> list[tuple[str, Path]]:
    if not directory.is_dir():
        raise MigrationError(f"migration directory does not exist: {directory}")
    found: list[tuple[str, Path]] = []
    for path in sorted(directory.iterdir(), key=lambda item: item.name):
        if path.suffix != ".sql":
            continue
        match = _MIGRATION_RE.fullmatch(path.name)
        if not match:
            raise MigrationError(f"invalid migration filename: {path.name}")
        if path.is_symlink() or not path.is_file():
            raise MigrationError(f"migration must be a regular non-symlink file: {path.name}")
        found.append((match.group("version"), path))
    versions = [version for version, _ in found]
    if len(versions) != len(set(versions)):
        raise MigrationError("duplicate migration versions")
    return found


def _statements(sql: str) -> Iterable[str]:
    """Split SQL using sqlite's parser, preserving trigger bodies and comments."""
    buffer = ""
    for line in sql.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            statement = buffer.strip()
            if statement:
                yield statement
            buffer = ""
    if buffer.strip():
        raise MigrationError("migration ends with an incomplete SQL statement")


def _has_table(connection: sqlite3.Connection, name: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _applied(connection: sqlite3.Connection) -> dict[str, str]:
    if not _has_table(connection, "schema_migrations"):
        return {}
    rows = connection.execute(
        "SELECT version, checksum_sha256 FROM schema_migrations ORDER BY version"
    ).fetchall()
    return {str(version): str(checksum) for version, checksum in rows}


def migrate(
    database_path: str | Path,
    migrations_dir: str | Path | None = None,
) -> list[str]:
    """Apply pending migrations and return their versions.

    A migration and its checksum record are committed in the same transaction.
    Already-applied migrations must match their original checksum exactly.
    """
    db_path = Path(database_path)
    if db_path.exists() and db_path.is_dir():
        raise MigrationError("database path points to a directory")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    directory = Path(migrations_dir) if migrations_dir else Path(__file__).parent / "migrations"
    files = _migration_files(directory)
    known_versions = {version for version, _ in files}
    connection = sqlite3.connect(db_path, timeout=10.0, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise MigrationError("SQLite foreign key enforcement could not be enabled")
        try:
            connection.execute("SELECT json_valid('{}')").fetchone()
        except sqlite3.DatabaseError as exc:
            raise MigrationError("SQLite JSON1/json_valid support is required") from exc

        # Validate the full historical journal even when this source tree
        # has no migration files, while serializing the check with writers.
        try:
            connection.execute("BEGIN IMMEDIATE")
            applied = _applied(connection)
            unknown = set(applied) - known_versions
            if unknown:
                raise MigrationError(
                    "database contains migrations missing from this source tree: "
                    + ", ".join(sorted(unknown))
                )
            connection.execute("COMMIT")
        except Exception:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise

        pending: list[str] = []
        for version, path in files:
            raw = path.read_bytes()
            checksum = hashlib.sha256(raw).hexdigest()
            sql = raw.decode("utf-8")
            try:
                # Read the migration journal only after acquiring the write
                # reservation. This prevents two simultaneous bootstraps from
                # both observing a missing version and racing to create it.
                connection.execute("BEGIN IMMEDIATE")
                applied = _applied(connection)
                unknown = set(applied) - known_versions
                if unknown:
                    raise MigrationError(
                        "database contains migrations missing from this source tree: "
                        + ", ".join(sorted(unknown))
                    )
                if version in applied:
                    if applied[version] != checksum:
                        raise MigrationError(f"checksum mismatch for applied migration {version}")
                    connection.execute("COMMIT")
                    continue

                for statement in _statements(sql):
                    # The runner enables foreign_keys before BEGIN; SQLite ignores
                    # attempts to toggle this setting from inside a transaction.
                    connection.execute(statement)
                if not _has_table(connection, "schema_migrations"):
                    raise MigrationError("migration did not create schema_migrations")
                connection.execute(
                    "INSERT INTO schema_migrations(version, applied_at, checksum_sha256) "
                    "VALUES (?, ?, ?)",
                    (
                        version,
                        datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        checksum,
                    ),
                )
                connection.execute("COMMIT")
            except Exception:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
            pending.append(version)
        return pending
    except (sqlite3.DatabaseError, OSError, UnicodeDecodeError) as exc:
        if isinstance(exc, MigrationError):
            raise
        raise MigrationError(str(exc)) from exc
    finally:
        connection.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply UPKB SQLite migrations safely.")
    parser.add_argument("--db", required=True, help="SQLite database file path")
    parser.add_argument(
        "--migrations",
        default=str(Path(__file__).parent / "migrations"),
        help="Directory containing numbered SQL migrations",
    )
    args = parser.parse_args()
    applied = migrate(args.db, args.migrations)
    print("Applied: " + (", ".join(applied) if applied else "none; database is current"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
