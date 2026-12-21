from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import Mock, patch

from UPKB.SQL.backup import BackupError, _online_copy, backup_database, restore_database
from UPKB.SQL.migrate import migrate


class TestUpkbSqlBackup(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / "source.sqlite"
        migrate(self.db)
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute(
                "INSERT INTO projects(project_id, name, created_at, updated_at) "
                "VALUES ('P1', 'Project One', '2026-12-16T00:00:00Z', '2026-12-16T00:00:00Z')"
            )

    def test_online_copy_closes_source_when_destination_open_fails(self) -> None:
        source_connection = Mock()
        destination_error = sqlite3.OperationalError("cannot open target")

        with patch(
            "UPKB.SQL.backup.sqlite3.connect",
            side_effect=[source_connection, destination_error],
        ):
            with self.assertRaisesRegex(sqlite3.OperationalError, "cannot open target"):
                _online_copy(Path("source.sqlite"), Path("destination.sqlite"))

        source_connection.close.assert_called_once_with()

    def test_backup_restore_round_trip_preserves_data_and_schema(self) -> None:
        backup = self.root / "backups" / "upkb.sqlite"
        restored = self.root / "restore" / "upkb.sqlite"
        backup_database(self.db, backup)
        restore_database(backup, restored)
        with closing(sqlite3.connect(restored)) as connection, connection:
            self.assertEqual(
                connection.execute("SELECT name FROM projects WHERE project_id='P1'").fetchone()[0],
                "Project One",
            )
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0], 5)
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_backup_includes_committed_wal_content(self) -> None:
        connection = sqlite3.connect(self.db)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                "INSERT INTO projects(project_id, name, created_at, updated_at) "
                "VALUES ('P2', 'WAL Project', '2026-12-16T00:00:00Z', '2026-12-16T00:00:00Z')"
            )
            connection.commit()
            backup = self.root / "wal-backup.sqlite"
            restored = self.root / "wal-restored.sqlite"
            backup_database(self.db, backup)
        finally:
            connection.close()
        restore_database(backup, restored)
        with closing(sqlite3.connect(restored)) as restored_connection, restored_connection:
            self.assertEqual(
                restored_connection.execute("SELECT name FROM projects WHERE project_id='P2'").fetchone()[0],
                "WAL Project",
            )

    def test_existing_destination_requires_explicit_overwrite(self) -> None:
        backup = self.root / "backup.sqlite"
        destination = self.root / "restore.sqlite"
        backup_database(self.db, backup)
        with closing(sqlite3.connect(destination)) as connection, connection:
            connection.execute("CREATE TABLE sentinel(value TEXT)")
        with self.assertRaises(BackupError):
            restore_database(backup, destination)
        restore_database(backup, destination, overwrite=True)
        with closing(sqlite3.connect(destination)) as connection, connection:
            self.assertEqual(connection.execute("SELECT name FROM projects WHERE project_id='P1'").fetchone()[0], "Project One")

    def test_corrupt_backup_is_rejected_without_creating_destination(self) -> None:
        corrupt = self.root / "corrupt.sqlite"
        corrupt.write_bytes(b"not a sqlite database")
        destination = self.root / "restore.sqlite"
        with self.assertRaises(BackupError):
            restore_database(corrupt, destination)
        self.assertFalse(destination.exists())

    def test_source_and_destination_must_be_distinct(self) -> None:
        with self.assertRaises(BackupError):
            backup_database(self.db, self.db)


if __name__ == "__main__":
    unittest.main()
