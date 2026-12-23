from __future__ import annotations

import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor

from UPKB.SQL.migrate import MigrationError, migrate


ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "SQL" / "migrations"


class TestUpkbSqlMigrations(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / "upkb.sqlite"

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db)
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def test_initial_migration_creates_expected_schema_and_is_idempotent(self) -> None:
        self.assertEqual(
            migrate(self.db, MIGRATIONS),
            [
                "0001_initial_core",
                "0002_legacy_record_archive",
                "0003_project_repository_links",
                "0004_legacy_records_append_only",
                "0005_access_audit_log",
                "0006_world_intelligence_tables",
            ],
        )
        self.assertEqual(migrate(self.db, MIGRATIONS), [])
        with closing(self.connect()) as connection, connection:
            names = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            expected = {
                "schema_migrations", "projects", "repositories", "project_repositories", "legacy_records",
                "tasks", "task_events", "decisions", "research", "sources", "claims",
                "evidence", "experiments", "artifacts", "checkpoints", "entity_links",
            }
            self.assertTrue(expected.issubset(names))
            self.assertEqual(
                connection.execute("PRAGMA foreign_keys").fetchone()[0], 1
            )
            version, checksum = connection.execute(
                "SELECT version, checksum_sha256 FROM schema_migrations ORDER BY version LIMIT 1"
            ).fetchone()
            self.assertEqual(version, "0001_initial_core")
            migration_hash = hashlib.sha256(
                (MIGRATIONS / "0001_initial_core.sql").read_bytes()
            ).hexdigest()
            self.assertEqual(checksum, migration_hash)

    def test_concurrent_migration_bootstraps_are_idempotent(self) -> None:
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(lambda _: migrate(self.db, MIGRATIONS), range(4)))
        with closing(self.connect()) as connection, connection:
            versions = [
                row[0] for row in connection.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                )
            ]
            self.assertEqual(len(versions), 6)
            self.assertEqual(len(set(versions)), 6)
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(sum(len(items) for items in results), 6)

    def test_foreign_keys_and_append_only_task_events_are_enforced(self) -> None:
        migrate(self.db, MIGRATIONS)
        with closing(self.connect()) as connection, connection:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO tasks(task_id, project_id, title, created_at, updated_at) "
                    "VALUES ('T-1', 'MISSING', 'orphan', '2026-12-16T00:00:00Z', "
                    "'2026-12-16T00:00:00Z')"
                )
            connection.execute(
                "INSERT INTO projects(project_id, name, created_at, updated_at) "
                "VALUES ('P-1', 'Project', '2026-12-16T00:00:00Z', '2026-12-16T00:00:00Z')"
            )
            connection.execute(
                "INSERT INTO tasks(task_id, project_id, title, created_at, updated_at) "
                "VALUES ('T-1', 'P-1', 'Task', '2026-12-16T00:00:00Z', "
                "'2026-12-16T00:00:00Z')"
            )
            connection.execute(
                "INSERT INTO task_events(event_id, task_id, sequence_no, event_type, "
                "occurred_at, payload_json, previous_hash, event_hash) "
                "VALUES ('E-1', 'T-1', 1, 'task.created', '2026-12-16T00:00:00Z', "
                "'{}', '" + "0" * 64 + "', '" + "1" * 64 + "')"
            )
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute("UPDATE task_events SET event_type='tampered' WHERE event_id='E-1'")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute("DELETE FROM task_events WHERE event_id='E-1'")

    def test_failed_migration_rolls_back_ddl_and_migration_record(self) -> None:
        migrations = self.root / "migrations"
        migrations.mkdir()
        (migrations / "0001_broken.sql").write_text(
            "CREATE TABLE transient_table (id INTEGER PRIMARY KEY);\n"
            "THIS IS NOT VALID SQL;\n",
            encoding="utf-8",
        )
        with self.assertRaises(MigrationError):
            migrate(self.db, migrations)
        with closing(sqlite3.connect(self.db)) as connection, connection:
            table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='transient_table'"
            ).fetchone()
            self.assertIsNone(table)
            journal = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
            ).fetchone()
            self.assertIsNone(journal)

    def test_applied_migration_checksum_change_fails_closed(self) -> None:
        migrate(self.db, MIGRATIONS)
        altered = self.root / "migrations"
        altered.mkdir()
        for migration in MIGRATIONS.glob("*.sql"):
            source = migration.read_text(encoding="utf-8")
            if migration.name == "0001_initial_core.sql":
                source += "\n-- modified\n"
            (altered / migration.name).write_text(source, encoding="utf-8")
        with self.assertRaisesRegex(MigrationError, "checksum mismatch"):
            migrate(self.db, altered)

    def test_missing_historical_migration_fails_closed(self) -> None:
        migrate(self.db, MIGRATIONS)
        empty = self.root / "empty_migrations"
        empty.mkdir()
        with self.assertRaisesRegex(MigrationError, "missing from this source tree"):
            migrate(self.db, empty)


if __name__ == "__main__":
    unittest.main()
