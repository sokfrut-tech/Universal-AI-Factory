from __future__ import annotations

import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor

from UPKB.SQL.audit import (
    AuditedProjectKnowledgeService,
    ProjectAccessAuditWriter,
    verify_audit_chain,
)
from UPKB.SQL.migrate import migrate
from UPKB.SQL.query import ProjectKnowledgeReader, QueryAccessError


class TestUpkbSqlAudit(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / "upkb.sqlite"
        migrate(self.db)
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute(
                "INSERT INTO projects(project_id, name, created_at, updated_at) "
                "VALUES ('P1', 'Project One', '2026-12-16T00:00:00Z', '2026-12-16T00:00:00Z')"
            )
        self.writer = ProjectAccessAuditWriter(self.db)
        self.reader = ProjectKnowledgeReader(self.db, {"P1"})
        self.service = AuditedProjectKnowledgeService(
            self.reader, self.writer, actor_id="agent:test", actor_kind="agent"
        )

    def test_allowed_and_denied_reads_are_audited_without_raw_query(self) -> None:
        self.assertIsNotNone(self.service.get_project_context("P1", request_id="req-1"))
        query = "do not persist this raw query"
        with self.assertRaises(QueryAccessError):
            self.service.search_project("P2", query, request_id="req-2")
        with closing(sqlite3.connect(self.db)) as connection, connection:
            rows = connection.execute(
                "SELECT action, project_id, outcome, request_id, query_sha256, metadata_json "
                "FROM access_audit_log ORDER BY sequence_no"
            ).fetchall()
        self.assertEqual(rows[0][2], "allowed")
        self.assertEqual(rows[1][2], "denied")
        self.assertEqual(rows[1][1], "P2")
        self.assertEqual(rows[1][3], "req-2")
        self.assertEqual(rows[1][4], hashlib.sha256(query.encode("utf-8")).hexdigest())
        self.assertNotIn(query, rows[1][5])
        self.assertTrue(verify_audit_chain(self.db))

    def test_audit_log_is_append_only(self) -> None:
        self.service.get_project_context("P1")
        with closing(sqlite3.connect(self.db)) as connection, connection:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute("UPDATE access_audit_log SET outcome='denied'")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute("DELETE FROM access_audit_log")
        self.assertTrue(verify_audit_chain(self.db))

    def test_concurrent_audit_writers_preserve_hash_chain(self) -> None:
        def write_batch(worker: int) -> None:
            for index in range(5):
                self.writer.record(
                    actor_id=f"agent:{worker}",
                    actor_kind="agent",
                    action="search_project",
                    project_id="P1",
                    outcome="allowed",
                    request_id=f"{worker}-{index}",
                    query_sha256=hashlib.sha256(f"{worker}:{index}".encode()).hexdigest(),
                )

        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(write_batch, range(4)))
        with closing(sqlite3.connect(self.db)) as connection, connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM access_audit_log").fetchone()[0],
                20,
            )
        self.assertTrue(verify_audit_chain(self.db))

    def test_writer_rejects_invalid_actor_and_query_digest(self) -> None:
        with self.assertRaises(ValueError):
            self.writer.record(
                actor_id="", actor_kind="agent", action="search_project",
                project_id="P1", outcome="allowed",
            )
        with self.assertRaises(ValueError):
            self.writer.record(
                actor_id="agent:test", actor_kind="agent", action="search_project",
                project_id="P1", outcome="allowed", query_sha256="not-a-hash",
            )


if __name__ == "__main__":
    unittest.main()
