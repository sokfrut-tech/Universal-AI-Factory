from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing

from UPKB.SQL.bootstrap import bootstrap
from UPKB.SQL.import_legacy import ImportError, import_legacy


class TestUpkbSqlImport(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.index = self.root / "UPKB" / "INDEX"
        self.index.mkdir(parents=True)
        self.db = self.root / "data" / "upkb.sqlite"
        self._write_indexes()

    def write_index(self, filename: str, array_key: str, records: list[dict]) -> None:
        (self.index / filename).write_text(
            json.dumps(
                {"schema_version": "1.0.0", "updated_at": "2026-12-16", array_key: records},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def _write_indexes(self) -> None:
        self.write_index("PROJECT_INDEX.json", "projects", [
            {
                "project_id": "PROJECT_A", "name": "Project A", "repository": "owner/shared",
                "status": "VERIFIED", "status_note": "source-backed",
                "primary_sources": ["docs/a.md"],
                "next_action": "continue",
            },
            {
                "project_id": "PROJECT_B", "name": "Project B", "repository": "owner/shared",
                "status": "REPORTED", "status_note": "reported",
                "primary_sources": ["https://example.com/spec"],
                "next_action": "verify",
            },
        ])
        self.write_index("AGENT_INDEX.json", "agents", [
            {"agent_id": "GPT", "agent_type": "GPT", "verification_status": "VERIFIED"}
        ])
        self.write_index("DOCUMENT_INDEX.json", "records", [
            {
                "document_id": "DOC-A", "project_id": "PROJECT_A", "title": "Design",
                "document_url": "https://example.com/design", "updated_at": "2026-12-16T10:00:00Z",
                "verification_status": "REPORTED",
            }
        ])
        self.write_index("TASK_INDEX.json", "records", [
            {"task_id": "TASK-A", "project_id": "PROJECT_A", "title": "Task",
             "status": "active", "priority": "high", "owner": "GPT",
             "next_action": "implement", "evidence": [], "verification_status": "PLANNED"}
        ])
        self.write_index("RESEARCH_INDEX.json", "records", [
            {"research_id": "RESEARCH-A", "project_id": "PROJECT_B", "title": "Research",
             "source": "docs/research.md", "source_date": "2026-12-16",
             "project_scope": ["core"], "summary": "Summary",
             "adoption_status": "under-review", "verification_status": "REPORTED",
             "claims": [{
                 "claim_id": "CLAIM-A", "statement": "Explicit testable claim",
                 "status": "unverified",
                 "evidence": [{
                     "uri": "https://example.com/claim-proof",
                     "role": "supports", "verification_status": "REPORTED",
                     "excerpt": "A bounded evidence excerpt", "locator": "section 2"
                 }]
             }]}
        ])
        self.write_index("EXPERIMENT_INDEX.json", "records", [{
            "experiment_id": "EXPERIMENT-A", "project_id": "PROJECT_B",
            "research_id": "RESEARCH-A", "title": "Planned baseline",
            "status": "planned", "config": {"seed": 7}, "seed": 7,
            "code_revision": "abc123", "result": {}
        }])
        self.write_index("ENVIRONMENT_INDEX.json", "records", [])
        checkpoint_dir = self.root / "UPKB" / "PROJECTS" / "PROJECT_A"
        checkpoint_dir.mkdir(parents=True)
        checkpoint = {
            "checkpoint_id": "CHECKPOINT-A", "project_id": "PROJECT_A",
            "last_successful_step": "Fixture checkpoint", "last_commit": None,
            "next_action": "continue", "verification_status": "REPORTED",
            "updated_at": "2026-12-16T10:00:00Z", "updated_by": "GPT",
        }
        (checkpoint_dir / "CHECKPOINT.json").write_text(json.dumps(checkpoint), encoding="utf-8")
        self.write_index("CHECKPOINT_INDEX.json", "records", [
            {"checkpoint_id": "CHECKPOINT-A", "project_id": "PROJECT_A",
             "path": "UPKB/PROJECTS/PROJECT_A/CHECKPOINT.json",
             "updated_at": "2026-12-16T10:00:00Z", "verification_status": "REPORTED"}
        ])
        self.write_index("PULL_REQUEST_INDEX.json", "records", [
            {"repository": "owner/shared", "number": 7, "title": "Draft"}
        ])

    def test_dry_run_reports_plan_without_creating_database(self) -> None:
        report = import_legacy(self.root, self.db)
        self.assertEqual(report["mode"], "dry-run")
        self.assertFalse(report["written"])
        self.assertFalse(self.db.exists())
        self.assertEqual(report["normalized"]["projects"], 2)
        self.assertEqual(report["normalized"]["repositories"], 1)
        self.assertEqual(report["normalized"]["project_repository_links"], 2)
        self.assertEqual(report["normalized"]["agents"], 1)
        self.assertGreaterEqual(report["normalized"]["sources"], 3)
        self.assertEqual(sum(report["counts"].values()), 9)
        self.assertEqual(report["normalized"]["tasks"], 1)
        self.assertEqual(report["normalized"]["research"], 1)
        self.assertEqual(report["normalized"]["checkpoints"], 1)
        self.assertEqual(report["normalized"]["claims"], 1)
        self.assertEqual(report["normalized"]["evidence"], 1)
        self.assertEqual(report["normalized"]["experiments"], 1)
        self.assertEqual(report["normalized"]["entity_links"], 5)

    def test_apply_preserves_all_records_and_shared_repository_links(self) -> None:
        first = import_legacy(self.root, self.db, apply=True)
        self.assertTrue(first["written"])
        second = import_legacy(self.root, self.db, apply=True)
        self.assertEqual(first["import_batch_id"], second["import_batch_id"])
        with closing(sqlite3.connect(self.db)) as connection, connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM repositories").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM project_repositories").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM agents").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM legacy_records").fetchone()[0], 9)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM research").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM claims").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT status FROM claims WHERE claim_id='CLAIM-A'").fetchone()[0], "unverified")
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM evidence").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT verification_status FROM evidence WHERE evidence_id=(SELECT evidence_id FROM evidence)").fetchone()[0], "REPORTED")
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM experiments").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT status FROM experiments WHERE experiment_id='EXPERIMENT-A'").fetchone()[0], "planned")
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM entity_links").fetchone()[0], 5)
            self.assertEqual(connection.execute("SELECT status FROM tasks WHERE task_id='TASK-A'").fetchone()[0], "running")
            self.assertEqual(connection.execute("SELECT lifecycle_status FROM research WHERE research_id='RESEARCH-A'").fetchone()[0], "analyzing")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute("UPDATE legacy_records SET record_json='{}' WHERE record_id='TASK-A'")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute("DELETE FROM legacy_records WHERE record_id='TASK-A'")
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sources").fetchone()[0], first["normalized"]["sources"])
            links = connection.execute(
                "SELECT p.project_id, pr.relationship FROM project_repositories pr "
                "JOIN projects p ON p.project_id=pr.project_id ORDER BY p.project_id"
            ).fetchall()
            self.assertEqual([row[0] for row in links], ["PROJECT_A", "PROJECT_B"])
            archived = connection.execute(
                "SELECT record_json FROM legacy_records WHERE record_type='task' AND record_id='TASK-A'"
            ).fetchone()[0]
            self.assertEqual(json.loads(archived)["next_action"], "implement")

    def test_bootstrap_dry_run_does_not_create_database(self) -> None:
        report = bootstrap(self.root, self.db)
        self.assertEqual(report["mode"], "dry-run")
        self.assertFalse(self.db.exists())

    def test_bootstrap_apply_creates_database_and_backs_up_existing_database(self) -> None:
        first = bootstrap(self.root, self.db, apply=True)
        self.assertEqual(first["mode"], "apply")
        self.assertTrue(self.db.is_file())
        with self.assertRaisesRegex(ValueError, "requires backup_before_apply"):
            bootstrap(self.root, self.db, apply=True)
        backup = self.root / "backups" / "before.sqlite"
        second = bootstrap(
            self.root, self.db, apply=True, backup_before_apply=backup
        )
        self.assertEqual(second["backup_path"], str(backup))
        self.assertTrue(backup.is_file())

    def test_unknown_project_reference_fails_before_database_write(self) -> None:
        task_path = self.index / "TASK_INDEX.json"
        task_doc = json.loads(task_path.read_text(encoding="utf-8"))
        task_doc["records"][0]["project_id"] = "DOES_NOT_EXIST"
        task_path.write_text(json.dumps(task_doc), encoding="utf-8")
        with self.assertRaisesRegex(ImportError, "unknown project"):
            import_legacy(self.root, self.db, apply=True)
        self.assertFalse(self.db.exists())


if __name__ == "__main__":
    unittest.main()
