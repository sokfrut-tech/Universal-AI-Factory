from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing

from UPKB.SQL.import_legacy import import_legacy
from UPKB.SQL.query import ProjectKnowledgeReader, QueryAccessError


class TestUpkbSqlReader(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.index = self.root / "UPKB" / "INDEX"
        self.index.mkdir(parents=True)
        self.db = self.root / "data" / "upkb.sqlite"
        self._write_indexes()
        import_legacy(self.root, self.db, apply=True)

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
            {"project_id": "P1", "name": "Project One", "repository": None,
             "status": "VERIFIED", "status_note": "first", "primary_sources": [],
             "next_action": "continue"},
            {"project_id": "P2", "name": "Project Two", "repository": None,
             "status": "REPORTED", "status_note": "second", "primary_sources": [],
             "next_action": "review"},
        ])
        self.write_index("AGENT_INDEX.json", "agents", [
            {"agent_id": "GPT", "agent_type": "GPT", "verification_status": "VERIFIED"}
        ])
        self.write_index("DOCUMENT_INDEX.json", "records", [
            {"document_id": "DOC-P1", "project_id": "P1", "title": "Alpha document",
             "document_url": "https://example.com/alpha", "updated_at": "2026-12-16T10:00:00Z",
             "verification_status": "VERIFIED"},
            {"document_id": "DOC-P2", "project_id": "P2", "title": "Secret beta document",
             "document_url": "https://example.com/beta", "updated_at": "2026-12-16T10:00:00Z",
             "verification_status": "REPORTED"},
        ])
        self.write_index("TASK_INDEX.json", "records", [
            {"task_id": "TASK-P1", "project_id": "P1", "title": "Alpha task",
             "status": "active", "priority": "high", "owner": "GPT",
             "next_action": "alpha next", "evidence": [], "verification_status": "REPORTED"},
            {"task_id": "TASK-P2", "project_id": "P2", "title": "Secret beta task",
             "status": "pending", "priority": "low", "owner": "unassigned",
             "next_action": "beta next", "evidence": [], "verification_status": "UNKNOWN"},
        ])
        self.write_index("RESEARCH_INDEX.json", "records", [
            {"research_id": "RESEARCH-P1", "project_id": "P1", "title": "Alpha research",
             "source": "docs/alpha.md", "source_date": "2026-12-16",
             "project_scope": ["alpha"], "summary": "Alpha findings",
             "adoption_status": "under-review", "verification_status": "REPORTED",
             "claims": [{
                 "claim_id": "CLAIM-P1", "statement": "A testable alpha claim",
                 "status": "unverified",
                 "evidence": [{
                     "uri": "https://example.com/alpha-proof",
                     "role": "context", "verification_status": "REPORTED",
                     "excerpt": "unique-evidence-needle", "locator": "section 4"
                 }]
             }]},
            {"research_id": "RESEARCH-P2", "project_id": "P2", "title": "Secret beta research",
             "source": "docs/beta.md", "source_date": "2026-12-16",
             "project_scope": ["beta"], "summary": "Beta findings",
             "adoption_status": "planned", "verification_status": "PLANNED"},
        ])
        self.write_index("EXPERIMENT_INDEX.json", "records", [
            {"experiment_id": "EXP-P1", "project_id": "P1", "research_id": "RESEARCH-P1",
             "title": "Alpha experiment needle", "status": "planned", "config": {"seed": 11},
             "seed": 11, "result": {}}
        ])
        self.write_index("ENVIRONMENT_INDEX.json", "records", [])
        self.write_index("CHECKPOINT_INDEX.json", "records", [])
        self.write_index("PULL_REQUEST_INDEX.json", "records", [])

    def test_project_context_is_scoped_and_contains_normalized_records(self) -> None:
        reader = ProjectKnowledgeReader(self.db, {"P1"})
        context = reader.get_project_context("P1")
        self.assertIsNotNone(context)
        self.assertEqual(context["project"]["name"], "Project One")
        self.assertEqual([task["task_id"] for task in context["tasks"]], ["TASK-P1"])
        self.assertEqual([item["research_id"] for item in context["research"]], ["RESEARCH-P1"])
        self.assertTrue(all(source["project_id"] == "P1" for source in context["sources"]))

    def test_reader_fails_closed_for_unauthorized_project_and_empty_scope(self) -> None:
        with self.assertRaises(QueryAccessError):
            ProjectKnowledgeReader(self.db, set())
        reader = ProjectKnowledgeReader(self.db, {"P1"})
        with self.assertRaisesRegex(QueryAccessError, "access denied"):
            reader.get_project_context("P2")
        with self.assertRaisesRegex(QueryAccessError, "access denied"):
            reader.search_project("P2", "beta")

    def test_search_does_not_leak_other_project_records(self) -> None:
        reader = ProjectKnowledgeReader(self.db, {"P1"})
        results = reader.search_project("P1", "alpha")
        self.assertTrue(results)
        self.assertTrue(all("beta" not in (item["title"] or "").lower()
                            and "beta" not in (item["snippet"] or "").lower()
                            for item in results))
        self.assertEqual(reader.search_project("P1", "Secret beta"), [])

    def test_context_and_search_include_claims_evidence_and_experiments(self) -> None:
        reader = ProjectKnowledgeReader(self.db, {"P1"})
        context = reader.get_project_context("P1")
        self.assertEqual([item["claim_id"] for item in context["claims"]], ["CLAIM-P1"])
        self.assertEqual(len(context["evidence"]), 1)
        self.assertEqual(context["evidence"][0]["verification_status"], "REPORTED")
        self.assertEqual([item["experiment_id"] for item in context["experiments"]], ["EXP-P1"])
        evidence_hits = reader.search_project("P1", "unique-evidence-needle")
        self.assertTrue(any(item["kind"] == "evidence" for item in evidence_hits))
        experiment_hits = reader.search_project("P1", "experiment needle")
        self.assertTrue(any(item["kind"] == "experiment" for item in experiment_hits))

    def test_connection_is_sqlite_read_only(self) -> None:
        reader = ProjectKnowledgeReader(self.db, {"P1"})
        with closing(reader._connect()) as connection:
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute(
                    "INSERT INTO projects(project_id, name, created_at, updated_at) "
                    "VALUES ('P3', 'Injected', '2026-12-16T00:00:00Z', '2026-12-16T00:00:00Z')"
                )

    def test_reader_releases_database_file_handles_after_queries(self) -> None:
        reader = ProjectKnowledgeReader(self.db, {"P1"})
        reader.list_projects()
        reader.get_project_context("P1")
        reader.search_project("P1", "alpha")

        # Windows refuses to delete a database file while a SQLite handle is open.
        self.db.unlink()
        self.assertFalse(self.db.exists())

    def test_limit_and_empty_query_validation(self) -> None:
        reader = ProjectKnowledgeReader(self.db, {"P1"})
        with self.assertRaises(ValueError):
            reader.search_project("P1", " ")
        with self.assertRaises(ValueError):
            reader.get_project_context("P1", 0)


if __name__ == "__main__":
    unittest.main()
