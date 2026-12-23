"""Project-scoped read-only query API for UPKB SQLite.

The reader exposes bounded, parameterized operations only. It never accepts
arbitrary SQL and fails closed when project scope is missing or unauthorized.
"""
from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path
import sqlite3
from typing import Any


class QueryAccessError(PermissionError):
    """Raised when a caller requests data outside its explicit project scope."""


class ProjectKnowledgeReader:
    def __init__(self, database_path: str | Path, allowed_projects: set[str] | frozenset[str]):
        self.database_path = Path(database_path).resolve()
        self.allowed_projects = frozenset(
            item for item in allowed_projects if isinstance(item, str) and item.strip()
        )
        if not self.allowed_projects:
            raise QueryAccessError("allowed_projects must be non-empty")

    def _connect(self) -> sqlite3.Connection:
        if not self.database_path.is_file():
            raise FileNotFoundError(self.database_path)
        connection = sqlite3.connect(
            f"{self.database_path.as_uri()}?mode=ro",
            uri=True,
            timeout=5.0,
        )
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            connection.execute("PRAGMA foreign_keys = ON")
            if connection.execute("PRAGMA query_only").fetchone()[0] != 1:
                raise RuntimeError("SQLite query_only mode could not be enabled")
            return connection
        except BaseException:
            connection.close()
            raise

    def _authorize(self, project_id: str) -> None:
        if project_id not in self.allowed_projects:
            raise QueryAccessError(f"project access denied: {project_id}")

    @staticmethod
    def _dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    @staticmethod
    def _json(value: str | None, default: Any) -> Any:
        if value is None:
            return default
        return json.loads(value)

    @staticmethod
    def _limit(value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError("limit must be an integer between 1 and 100")
        return min(value, 100)

    def list_projects(self) -> list[dict[str, Any]]:
        ids = sorted(self.allowed_projects)
        placeholders = ",".join("?" for _ in ids)
        with closing(self._connect()) as connection:
            rows = connection.execute(
                f"SELECT project_id, name, description, lifecycle_status, confidence_status, "
                f"created_at, updated_at, metadata_json FROM projects "
                f"WHERE project_id IN ({placeholders}) ORDER BY name",
                ids,
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["metadata"] = self._json(item.pop("metadata_json"), {})
            result.append(item)
        return result

    def get_project_context(self, project_id: str, limit: int = 20) -> dict[str, Any] | None:
        self._authorize(project_id)
        limit = self._limit(limit)
        with closing(self._connect()) as connection:
            project_row = connection.execute(
                "SELECT project_id, name, description, lifecycle_status, confidence_status, "
                "created_at, updated_at, metadata_json FROM projects WHERE project_id=?",
                (project_id,),
            ).fetchone()
            if project_row is None:
                return None
            repositories = connection.execute(
                "SELECT r.repository_id, r.host, r.owner, r.name, r.default_branch, "
                "r.canonical_url, r.observed_commit, pr.relationship, pr.is_primary "
                "FROM project_repositories pr JOIN repositories r "
                "ON r.repository_id=pr.repository_id WHERE pr.project_id=? "
                "ORDER BY pr.is_primary DESC, r.owner, r.name LIMIT ?",
                (project_id, limit),
            ).fetchall()
            tasks = connection.execute(
                "SELECT task_id, parent_task_id, title, description, status, priority, "
                "assigned_agent_id, created_at, updated_at, due_at, acceptance_json "
                "FROM tasks WHERE project_id=? ORDER BY updated_at DESC, task_id LIMIT ?",
                (project_id, limit),
            ).fetchall()
            research = connection.execute(
                "SELECT research_id, title, question, lifecycle_status, confidence_status, "
                "created_at, updated_at, conclusions_json FROM research "
                "WHERE project_id=? ORDER BY updated_at DESC, research_id LIMIT ?",
                (project_id, limit),
            ).fetchall()
            claims = connection.execute(
                "SELECT c.claim_id, c.research_id, c.statement, c.status, c.confidence, c.created_at "
                "FROM claims c JOIN research r ON r.research_id=c.research_id "
                "WHERE r.project_id=? ORDER BY c.created_at DESC, c.claim_id LIMIT ?",
                (project_id, limit),
            ).fetchall()
            evidence = connection.execute(
                "SELECT e.evidence_id, e.claim_id, e.source_id, e.evidence_role, e.excerpt, "
                "e.locator, e.verifier_agent_id, e.verification_status, e.observed_at, e.artifact_sha256 "
                "FROM evidence e JOIN claims c ON c.claim_id=e.claim_id "
                "JOIN research r ON r.research_id=c.research_id "
                "WHERE r.project_id=? ORDER BY e.observed_at DESC, e.evidence_id LIMIT ?",
                (project_id, limit),
            ).fetchall()
            experiments = connection.execute(
                "SELECT experiment_id, research_id, task_id, title, status, config_json, seed, "
                "code_revision, started_at, completed_at, result_json FROM experiments "
                "WHERE project_id=? ORDER BY COALESCE(completed_at, started_at) DESC, experiment_id LIMIT ?",
                (project_id, limit),
            ).fetchall()
            checkpoints = connection.execute(
                "SELECT checkpoint_id, created_at, repository_commit, summary, next_action, "
                "confidence_status, payload_json FROM checkpoints "
                "WHERE project_id=? ORDER BY created_at DESC, checkpoint_id LIMIT ?",
                (project_id, limit),
            ).fetchall()
            sources = connection.execute(
                "SELECT source_id, project_id, source_type, canonical_uri, title, publisher, observed_at, "
                "content_sha256, provenance_json FROM sources "
                "WHERE project_id=? ORDER BY observed_at DESC, source_id LIMIT ?",
                (project_id, limit),
            ).fetchall()
            legacy = connection.execute(
                "SELECT record_type, record_id, source_index_path, source_index_sha256, "
                "record_sha256, import_batch_id, record_json, imported_at "
                "FROM legacy_records WHERE project_id=? ORDER BY record_type, record_id LIMIT ?",
                (project_id, limit),
            ).fetchall()

        project = dict(project_row)
        project["metadata"] = self._json(project.pop("metadata_json"), {})
        task_items = []
        for row in tasks:
            item = dict(row)
            item["acceptance"] = self._json(item.pop("acceptance_json"), {})
            task_items.append(item)
        research_items = []
        for row in research:
            item = dict(row)
            item["conclusions"] = self._json(item.pop("conclusions_json"), {})
            research_items.append(item)
        claim_items = [dict(row) for row in claims]
        evidence_items = [dict(row) for row in evidence]
        experiment_items = []
        for row in experiments:
            item = dict(row)
            item["config"] = self._json(item.pop("config_json"), {})
            item["result"] = self._json(item.pop("result_json"), {})
            experiment_items.append(item)
        checkpoint_items = []
        for row in checkpoints:
            item = dict(row)
            item["payload"] = self._json(item.pop("payload_json"), {})
            checkpoint_items.append(item)
        source_items = []
        for row in sources:
            item = dict(row)
            item["provenance"] = self._json(item.pop("provenance_json"), {})
            source_items.append(item)
        legacy_items = []
        for row in legacy:
            item = dict(row)
            item["record"] = self._json(item.pop("record_json"), {})
            legacy_items.append(item)
        return {
            "project": project,
            "repositories": [dict(row) for row in repositories],
            "tasks": task_items,
            "research": research_items,
            "claims": claim_items,
            "evidence": evidence_items,
            "experiments": experiment_items,
            "checkpoints": checkpoint_items,
            "sources": source_items,
            "legacy_records": legacy_items,
        }

    def search_project(self, project_id: str, query: str, limit: int = 20) -> list[dict[str, Any]]:
        self._authorize(project_id)
        limit = self._limit(limit)
        needle = query.strip()
        if not needle:
            raise ValueError("query must be non-empty")
        pattern = needle.lower()
        results: list[dict[str, Any]] = []
        statements = (
            ("task", "task_id", "title", "description", "tasks"),
            ("research", "research_id", "title", "question", "research"),
            ("checkpoint", "checkpoint_id", "summary", "next_action", "checkpoints"),
            ("source", "source_id", "title", "canonical_uri", "sources"),
            ("legacy", "record_id", "record_type", "record_json", "legacy_records"),
        )
        with closing(self._connect()) as connection:
            for kind, id_column, first_column, second_column, table in statements:
                rows = connection.execute(
                    f"SELECT {id_column} AS record_id, {first_column} AS title, "
                    f"{second_column} AS snippet FROM {table} "
                    f"WHERE project_id=? AND (instr(lower({first_column}), ?) > 0 "
                    f"OR instr(lower({second_column}), ?) > 0) LIMIT ?",
                    (project_id, pattern, pattern, limit),
                ).fetchall()
                results.extend({
                    "kind": kind,
                    "record_id": row["record_id"],
                    "title": row["title"],
                    "snippet": row["snippet"],
                } for row in rows)
                if len(results) >= limit:
                    return results[:limit]

            extra_queries = (
                (
                    "claim",
                    "SELECT c.claim_id AS record_id, c.statement AS title, c.statement AS snippet "
                    "FROM claims c JOIN research r ON r.research_id=c.research_id "
                    "WHERE r.project_id=? AND (instr(lower(c.statement), ?) > 0 OR instr(lower(c.status), ?) > 0)",
                ),
                (
                    "evidence",
                    "SELECT e.evidence_id AS record_id, s.title AS title, e.excerpt AS snippet "
                    "FROM evidence e JOIN claims c ON c.claim_id=e.claim_id "
                    "JOIN research r ON r.research_id=c.research_id "
                    "JOIN sources s ON s.source_id=e.source_id "
                    "WHERE r.project_id=? AND (instr(lower(e.excerpt), ?) > 0 OR instr(lower(s.canonical_uri), ?) > 0)",
                ),
                (
                    "experiment",
                    "SELECT experiment_id AS record_id, title AS title, result_json AS snippet "
                    "FROM experiments WHERE project_id=? AND (instr(lower(title), ?) > 0 OR instr(lower(result_json), ?) > 0)",
                ),
            )
            for kind, statement in extra_queries:
                rows = connection.execute(
                    statement + " LIMIT ?", (project_id, pattern, pattern, limit)
                ).fetchall()
                results.extend({
                    "kind": kind,
                    "record_id": row["record_id"],
                    "title": row["title"],
                    "snippet": row["snippet"],
                } for row in rows)
                if len(results) >= limit:
                    return results[:limit]
        return results[:limit]
