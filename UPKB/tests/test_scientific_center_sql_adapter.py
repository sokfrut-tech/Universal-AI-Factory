"""Feature-flagged SQL retrieval tests for Scientific Center."""
from __future__ import annotations

import importlib.util
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

_MODULE_PATH = Path(__file__).resolve().parents[2] / "scientific_center" / "federated_query.py"
_SPEC = importlib.util.spec_from_file_location("scientific_center_federated_query_test", _MODULE_PATH)
if _SPEC is None or _SPEC.loader is None:
    raise RuntimeError("Scientific Center federated query module is unavailable")
_MODULE = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MODULE
_SPEC.loader.exec_module(_MODULE)
FederatedQueryEngine = _MODULE.FederatedQueryEngine
QueryRequest = _MODULE.QueryRequest


class ScientificCenterSqlAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "INDEX").mkdir()
        for name, payload in (
            ("PROJECT_INDEX.json", '{"projects": []}'),
            ("DOCUMENT_INDEX.json", '{"records": []}'),
            ("TASK_INDEX.json", '{"records": [{"task_id": "TASK-A", "project_id": "PROJECT-A", "title": "SQL isolation target", "description": "alpha-only evidence"}]}'),
            ("RESEARCH_INDEX.json", '{"records": []}'),
            ("CHECKPOINT_INDEX.json", '{"records": []}'),
        ):
            (self.root / "INDEX" / name).write_text(payload, encoding="utf-8")
        self.db = self.root / "upkb.sqlite"
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.executescript("""
                CREATE TABLE tasks(task_id TEXT, title TEXT, description TEXT, project_id TEXT);
                CREATE TABLE research(research_id TEXT, title TEXT, question TEXT, project_id TEXT);
                CREATE TABLE claims(claim_id TEXT, research_id TEXT, statement TEXT, status TEXT);
                CREATE TABLE evidence(evidence_id TEXT, claim_id TEXT, source_id TEXT, excerpt TEXT);
                CREATE TABLE experiments(experiment_id TEXT, project_id TEXT, title TEXT, result_json TEXT);
                CREATE TABLE checkpoints(checkpoint_id TEXT, summary TEXT, next_action TEXT, project_id TEXT);
                CREATE TABLE sources(source_id TEXT, project_id TEXT, source_type TEXT, canonical_uri TEXT, title TEXT, publisher TEXT, observed_at TEXT, content_sha256 TEXT, provenance_json TEXT);
                CREATE TABLE legacy_records(record_id TEXT, record_type TEXT, record_json TEXT, project_id TEXT);
                INSERT INTO tasks VALUES ('TASK-A', 'SQL isolation target', 'alpha-only evidence', 'PROJECT-A');
                INSERT INTO tasks VALUES ('TASK-B', 'SQL isolation target', 'beta-only evidence', 'PROJECT-B');
            """)
            connection.commit()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_sql_adapter_is_disabled_by_default(self) -> None:
        engine = FederatedQueryEngine(self.root)
        response = engine.search(QueryRequest("alpha-only", frozenset({"PROJECT-A"})))
        self.assertNotIn("upkb_sql", response.adapters_used)
        self.assertTrue(any(hit.record_id == "TASK-A" for hit in response.hits))

    def test_opt_in_sql_adapter_returns_scoped_hit(self) -> None:
        engine = FederatedQueryEngine(self.root, sql_database_path=self.db)
        response = engine.search(QueryRequest("alpha-only", frozenset({"PROJECT-A"})))
        self.assertIn("upkb_sql", response.adapters_used)
        self.assertTrue(any(hit.record_id == "TASK-A" for hit in response.hits))
        self.assertTrue(all(hit.project_id == "PROJECT-A" for hit in response.hits))

    def test_sql_adapter_does_not_leak_other_project(self) -> None:
        engine = FederatedQueryEngine(self.root, sql_database_path=self.db)
        response = engine.search(QueryRequest("SQL isolation target", frozenset({"PROJECT-A"})))
        self.assertTrue(all(hit.project_id == "PROJECT-A" for hit in response.hits))
        self.assertFalse(any(hit.record_id == "TASK-B" for hit in response.hits))

    def test_json_and_sql_parity_deduplicates_same_project_record(self) -> None:
        engine = FederatedQueryEngine(self.root, sql_database_path=self.db)
        response = engine.search(QueryRequest("SQL isolation target", frozenset({"PROJECT-A"})))
        matches = [hit for hit in response.hits if hit.record_id == "TASK-A"]
        self.assertEqual(1, len(matches))
        self.assertIn("upkb_sql", matches[0].matched_adapters)

    def test_missing_database_degrades_without_breaking_json_search(self) -> None:
        engine = FederatedQueryEngine(self.root, sql_database_path=self.root / "missing.sqlite")
        response = engine.search(QueryRequest("alpha-only", frozenset({"PROJECT-A"})))
        self.assertTrue(response.degraded)
        self.assertIn(("upkb_sql", "FileNotFoundError"), response.degraded_adapters)
        self.assertTrue(any(hit.record_id == "TASK-A" for hit in response.hits))
        self.assertNotIn("upkb_sql", response.adapters_used)


if __name__ == "__main__":
    unittest.main()
