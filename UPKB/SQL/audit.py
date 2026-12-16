"""Append-only, hash-chained audit logging for project knowledge reads."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid
from typing import Any

from UPKB.SQL.query import ProjectKnowledgeReader, QueryAccessError


GENESIS_HASH = "0" * 64
ACTOR_KINDS = {"human", "agent", "service"}
ACTIONS = {"read_project_context", "search_project"}
OUTCOMES = {"allowed", "denied", "error"}


class AuditLogError(RuntimeError):
    """Raised when audit records cannot be safely appended or verified."""


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


class ProjectAccessAuditWriter:
    """Narrow writer for append-only access events; no arbitrary SQL is exposed."""

    def __init__(self, database_path: str | Path):
        original = Path(database_path)
        if original.is_symlink() or not original.is_file():
            raise AuditLogError(f"database must be a regular non-symlink file: {original}")
        self.database_path = original.resolve()

    def record(
        self,
        *,
        actor_id: str,
        actor_kind: str,
        action: str,
        project_id: str,
        outcome: str,
        request_id: str | None = None,
        query_sha256: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        if not isinstance(actor_id, str) or not actor_id.strip():
            raise ValueError("actor_id must be non-empty")
        if actor_kind not in ACTOR_KINDS:
            raise ValueError(f"unsupported actor_kind: {actor_kind!r}")
        if action not in ACTIONS:
            raise ValueError(f"unsupported audit action: {action!r}")
        if outcome not in OUTCOMES:
            raise ValueError(f"unsupported audit outcome: {outcome!r}")
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValueError("project_id must be non-empty")
        if query_sha256 is not None and (
            len(query_sha256) != 64 or any(ch not in "0123456789abcdef" for ch in query_sha256)
        ):
            raise ValueError("query_sha256 must be a lowercase SHA-256 digest")
        metadata_json = _canonical_json(metadata or {})
        occurred_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
        audit_id = str(uuid.uuid4())
        connection = sqlite3.connect(self.database_path, timeout=10.0, isolation_level=None)
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute(
                "SELECT event_hash FROM access_audit_log ORDER BY sequence_no DESC LIMIT 1"
            ).fetchone()
            previous_hash = previous[0] if previous else GENESIS_HASH
            payload = {
                "audit_id": audit_id,
                "occurred_at": occurred_at,
                "actor_id": actor_id.strip(),
                "actor_kind": actor_kind,
                "action": action,
                "project_id": project_id,
                "outcome": outcome,
                "request_id": request_id,
                "query_sha256": query_sha256,
                "metadata_json": metadata_json,
                "previous_hash": previous_hash,
            }
            event_hash = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
            connection.execute(
                "INSERT INTO access_audit_log(audit_id, occurred_at, actor_id, actor_kind, action, "
                "project_id, outcome, request_id, query_sha256, metadata_json, previous_hash, event_hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    audit_id, occurred_at, actor_id.strip(), actor_kind, action, project_id,
                    outcome, request_id, query_sha256, metadata_json, previous_hash, event_hash,
                ),
            )
            connection.execute("COMMIT")
            return audit_id
        except Exception:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()


def verify_audit_chain(database_path: str | Path) -> bool:
    connection = sqlite3.connect(f"{Path(database_path).resolve().as_uri()}?mode=ro", uri=True)
    try:
        rows = connection.execute(
            "SELECT audit_id, occurred_at, actor_id, actor_kind, action, project_id, outcome, "
            "request_id, query_sha256, metadata_json, previous_hash, event_hash "
            "FROM access_audit_log ORDER BY sequence_no"
        ).fetchall()
    finally:
        connection.close()
    previous_hash = GENESIS_HASH
    for row in rows:
        payload = {
            "audit_id": row[0],
            "occurred_at": row[1],
            "actor_id": row[2],
            "actor_kind": row[3],
            "action": row[4],
            "project_id": row[5],
            "outcome": row[6],
            "request_id": row[7],
            "query_sha256": row[8],
            "metadata_json": row[9],
            "previous_hash": row[10],
        }
        if row[10] != previous_hash:
            return False
        expected = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
        if row[11] != expected:
            return False
        previous_hash = row[11]
    return True


class AuditedProjectKnowledgeService:
    """Audits allowed and denied reads before returning data to its caller."""

    def __init__(
        self,
        reader: ProjectKnowledgeReader,
        audit_writer: ProjectAccessAuditWriter,
        *,
        actor_id: str,
        actor_kind: str,
    ):
        if not actor_id.strip():
            raise ValueError("actor_id must be non-empty")
        if actor_kind not in ACTOR_KINDS:
            raise ValueError(f"unsupported actor_kind: {actor_kind!r}")
        self.reader = reader
        self.audit_writer = audit_writer
        self.actor_id = actor_id
        self.actor_kind = actor_kind

    def _record(self, action: str, project_id: str, outcome: str, request_id: str | None,
                query: str | None = None) -> None:
        digest = hashlib.sha256(query.encode("utf-8")).hexdigest() if query is not None else None
        self.audit_writer.record(
            actor_id=self.actor_id,
            actor_kind=self.actor_kind,
            action=action,
            project_id=project_id,
            outcome=outcome,
            request_id=request_id,
            query_sha256=digest,
        )

    def get_project_context(self, project_id: str, *, limit: int = 20,
                            request_id: str | None = None) -> dict[str, Any] | None:
        try:
            result = self.reader.get_project_context(project_id, limit=limit)
        except QueryAccessError:
            self._record("read_project_context", project_id, "denied", request_id)
            raise
        except Exception:
            self._record("read_project_context", project_id, "error", request_id)
            raise
        self._record("read_project_context", project_id, "allowed", request_id)
        return result

    def search_project(self, project_id: str, query: str, *, limit: int = 20,
                       request_id: str | None = None) -> list[dict[str, Any]]:
        try:
            result = self.reader.search_project(project_id, query, limit=limit)
        except QueryAccessError:
            self._record("search_project", project_id, "denied", request_id, query)
            raise
        except Exception:
            self._record("search_project", project_id, "error", request_id, query)
            raise
        self._record("search_project", project_id, "allowed", request_id, query)
        return result
