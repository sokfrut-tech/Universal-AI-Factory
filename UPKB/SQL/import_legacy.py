"""Dry-run-first importer for the existing JSON-backed UPKB indexes.

The first import slice normalizes project/repository/agent/source registries and
archives every index record verbatim with file-level and record-level SHA-256.
It deliberately does not synthesize task history or claim verification.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any


class ImportError(RuntimeError):
    """Raised when source indexes are invalid or conflict with existing SQL data."""


INDEX_SPECS = {
    "PROJECT_INDEX.json": ("project", "projects", "project_id"),
    "AGENT_INDEX.json": ("agent", "agents", "agent_id"),
    "DOCUMENT_INDEX.json": ("document", "records", "document_id"),
    "TASK_INDEX.json": ("task", "records", "task_id"),
    "RESEARCH_INDEX.json": ("research", "records", "research_id"),
    "EXPERIMENT_INDEX.json": ("experiment", "records", "experiment_id"),
    "ENVIRONMENT_INDEX.json": ("environment", "records", "environment_id"),
    "CHECKPOINT_INDEX.json": ("checkpoint", "records", "checkpoint_id"),
    "PULL_REQUEST_INDEX.json": ("pull_request", "records", None),
}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _timestamp(value: str | None, fallback: str) -> str:
    candidate = value or fallback
    if len(candidate) == 10:
        candidate += "T00:00:00Z"
    try:
        parsed = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ImportError(f"invalid index timestamp: {candidate!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ImportError(f"index timestamp must include timezone: {candidate!r}")
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _record_id(record: dict[str, Any], id_field: str | None) -> str:
    if id_field:
        value = record.get(id_field)
        if not isinstance(value, str) or not value:
            raise ImportError(f"record missing required {id_field}")
        return value
    repository, number = record.get("repository"), record.get("number")
    if not isinstance(repository, str) or not repository or not isinstance(number, int) or isinstance(number, bool):
        raise ImportError("pull request record requires repository and integer number")
    return f"{repository}#{number}"


def build_import_plan(repository_root: str | Path) -> dict[str, Any]:
    root = Path(repository_root).resolve()
    index_dir = root / "UPKB" / "INDEX"
    if not index_dir.is_dir():
        raise ImportError(f"UPKB index directory not found: {index_dir}")

    indexes: dict[str, dict[str, Any]] = {}
    raw_records: list[dict[str, Any]] = []
    index_hashes: dict[str, str] = {}
    for filename, (record_type, array_key, id_field) in INDEX_SPECS.items():
        path = index_dir / filename
        if path.is_symlink() or not path.is_file():
            raise ImportError(f"required index is missing or unsafe: {path}")
        raw = path.read_bytes()
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ImportError(f"invalid JSON in {filename}: {exc}") from exc
        if not isinstance(document, dict) or not isinstance(document.get(array_key), list):
            raise ImportError(f"{filename}: {array_key} must be an array")
        index_hash = _sha256(raw)
        index_hashes[filename] = index_hash
        indexes[filename] = document
        seen: set[str] = set()
        for record in document[array_key]:
            if not isinstance(record, dict):
                raise ImportError(f"{filename}: every record must be an object")
            identifier = _record_id(record, id_field)
            if identifier in seen:
                raise ImportError(f"{filename}: duplicate record id {identifier!r}")
            seen.add(identifier)
            raw_records.append({
                "record_type": record_type,
                "record_id": identifier,
                "project_id": record.get("project_id"),
                "source_index_path": f"UPKB/INDEX/{filename}",
                "source_index_sha256": index_hash,
                "record_sha256": _sha256(_canonical_json(record).encode("utf-8")),
                "record_json": _canonical_json(record),
            })

    project_ids = {
        record["record_id"] for record in raw_records if record["record_type"] == "project"
    }
    for item in raw_records:
        project_id = item["project_id"]
        if project_id is not None and project_id not in project_ids:
            raise ImportError(
                f"{item['source_index_path']}:{item['record_id']} references unknown project {project_id!r}"
            )

    batch_material = "".join(f"{name}:{index_hashes[name]}\n" for name in sorted(index_hashes))
    batch_id = _sha256(batch_material.encode("utf-8"))
    project_document = indexes["PROJECT_INDEX.json"]
    projects = project_document["projects"]
    agents = indexes["AGENT_INDEX.json"]["agents"]
    documents = indexes["DOCUMENT_INDEX.json"]["records"]

    repository_rows = []
    for project in projects:
        repository = project.get("repository")
        if repository is None:
            continue
        if not isinstance(repository, str) or repository.count("/") != 1:
            raise ImportError(f"{project['project_id']}: repository must be owner/name or null")
        owner, name = repository.split("/", 1)
        if not owner or not name:
            raise ImportError(f"{project['project_id']}: invalid repository {repository!r}")
        repository_rows.append({
            "project_id": project["project_id"],
            "owner": owner,
            "name": name,
            "canonical_url": f"https://github.com/{owner}/{name}",
        })

    source_rows: dict[str, dict[str, Any]] = {}

    def add_source(project_id: str | None, uri: str, title: str, observed_at: str,
                   publisher: str | None, provenance: dict[str, Any]) -> None:
        source_key = f"{project_id or ''}\n{uri}"
        source_id = "SRC-" + _sha256(source_key.encode("utf-8"))[:32]
        if uri.startswith("https://github.com/"):
            source_type = "repository"
        elif uri.startswith(("https://", "http://")):
            source_type = "webpage"
        else:
            source_type = "file"
        source_rows[source_id] = {
            "source_id": source_id,
            "project_id": project_id,
            "source_type": source_type,
            "canonical_uri": uri,
            "title": title,
            "publisher": publisher,
            "observed_at": observed_at,
            "provenance_json": _canonical_json(provenance),
        }

    project_index_hash = index_hashes["PROJECT_INDEX.json"]
    project_observed_at = _timestamp(
        project_document.get("updated_at"), "1970-01-01T00:00:00Z"
    )
    for project in projects:
        for source in project.get("primary_sources", []):
            if isinstance(source, str) and source:
                uri = source if source.startswith(("https://", "http://")) else f"repo-file://{source}"
                add_source(
                    project["project_id"], uri, source, project_observed_at,
                    project.get("repository"),
                    {"index_path": "UPKB/INDEX/PROJECT_INDEX.json",
                     "index_sha256": project_index_hash,
                     "project_status": project.get("status", "UNKNOWN")},
                )

    document_index_hash = index_hashes["DOCUMENT_INDEX.json"]
    document_fallback = _timestamp(
        indexes["DOCUMENT_INDEX.json"].get("updated_at"), project_observed_at
    )
    for document in documents:
        uri = document.get("document_url")
        if not isinstance(uri, str) or not uri:
            uri = f"repo-file://{document['document_id']}"
        add_source(
            document.get("project_id"), uri, document.get("title", ""),
            _timestamp(document.get("updated_at"), document_fallback),
            document.get("repository"),
            {"index_path": "UPKB/INDEX/DOCUMENT_INDEX.json",
             "index_sha256": document_index_hash,
             "document_id": document["document_id"],
             "verification_status": document.get("verification_status", "UNKNOWN"),
             "commit_hash": document.get("commit_hash")},
        )

    counts = {}
    for item in raw_records:
        counts[item["record_type"]] = counts.get(item["record_type"], 0) + 1
    return {
        "import_batch_id": batch_id,
        "index_sha256": index_hashes,
        "counts": counts,
        "normalized": {
            "projects": len(projects),
            "repositories": len({(row["owner"], row["name"]) for row in repository_rows}),
            "project_repository_links": len(repository_rows),
            "agents": len(agents),
            "sources": len(source_rows),
        },
        "records": raw_records,
        "projects_data": projects,
        "repositories_data": repository_rows,
        "agents_data": agents,
        "sources_data": list(source_rows.values()),
    }


def import_legacy(
    repository_root: str | Path,
    database_path: str | Path,
    *,
    apply: bool = False,
) -> dict[str, Any]:
    """Build a deterministic import plan; write only when apply=True."""
    plan = build_import_plan(repository_root)
    report = {
        "mode": "apply" if apply else "dry-run",
        "import_batch_id": plan["import_batch_id"],
        "index_sha256": plan["index_sha256"],
        "counts": plan["counts"],
        "normalized": plan["normalized"],
        "written": False,
    }
    if not apply:
        return report

    from UPKB.SQL.migrate import migrate
    db_path = Path(database_path)
    migrate(db_path)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    connection = sqlite3.connect(db_path, timeout=10.0, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise ImportError("SQLite foreign key enforcement could not be enabled")
        connection.execute("BEGIN IMMEDIATE")
        try:
            for project in plan["projects_data"]:
                timestamp = now
                metadata = _canonical_json({
                    "status_note": project.get("status_note", ""),
                    "next_action": project.get("next_action", ""),
                    "primary_sources": project.get("primary_sources", []),
                    "legacy_import_batch_id": plan["import_batch_id"],
                })
                existing = connection.execute(
                    "SELECT name, confidence_status FROM projects WHERE project_id=?",
                    (project["project_id"],),
                ).fetchone()
                expected = (project["name"], project.get("status", "UNKNOWN"))
                if existing and existing != expected:
                    raise ImportError(f"project conflict requires manual reconciliation: {project['project_id']}")
                connection.execute(
                    "INSERT OR IGNORE INTO projects(project_id, name, lifecycle_status, "
                    "confidence_status, created_at, updated_at, metadata_json) "
                    "VALUES (?, ?, 'active', ?, ?, ?, ?)",
                    (project["project_id"], project["name"], expected[1], timestamp, timestamp, metadata),
                )

            for repository in plan["repositories_data"]:
                connection.execute(
                    "INSERT OR IGNORE INTO repositories(project_id, owner, name, canonical_url, is_primary) "
                    "VALUES (?, ?, ?, ?, 1)",
                    (repository["project_id"], repository["owner"], repository["name"], repository["canonical_url"]),
                )
                existing = connection.execute(
                    "SELECT repository_id FROM repositories WHERE host='github.com' AND owner=? AND name=?",
                    (repository["owner"], repository["name"]),
                ).fetchone()
                if not existing:
                    raise ImportError(f"repository insert failed: {repository['owner']}/{repository['name']}")
                repository_id = existing[0]
                relationship = "primary" if existing[0] == repository["project_id"] else "shared"
                has_primary = connection.execute(
                    "SELECT 1 FROM project_repositories WHERE project_id=? AND is_primary=1",
                    (repository["project_id"],),
                ).fetchone()
                connection.execute(
                    "INSERT OR IGNORE INTO project_repositories(project_id, repository_id, relationship, "
                    "is_primary, provenance_json) VALUES (?, ?, ?, ?, ?)",
                    (repository["project_id"], repository_id, relationship,
                     0 if has_primary else 1,
                     _canonical_json({"source": "PROJECT_INDEX.json",
                                      "project_id": repository["project_id"]})),
                )

            for agent in plan["agents_data"]:
                verification = agent.get("verification_status", "UNKNOWN")
                trust = {"VERIFIED": "verified", "REPORTED": "reported"}.get(verification, "unverified")
                provider = agent.get("agent_type", "unknown")
                existing = connection.execute(
                    "SELECT provider, trust_level FROM agents WHERE agent_id=?",
                    (agent["agent_id"],),
                ).fetchone()
                expected = (provider, trust)
                if existing and existing != expected:
                    raise ImportError(f"agent conflict requires manual reconciliation: {agent['agent_id']}")
                connection.execute(
                    "INSERT OR IGNORE INTO agents(agent_id, display_name, provider, agent_kind, trust_level, metadata_json) "
                    "VALUES (?, ?, ?, 'assistant', ?, ?)",
                    (agent["agent_id"], agent["agent_id"], provider, trust, _canonical_json(agent)),
                )

            for source in plan["sources_data"]:
                connection.execute(
                    "INSERT OR IGNORE INTO sources(source_id, project_id, source_type, canonical_uri, "
                    "title, publisher, observed_at, provenance_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (source["source_id"], source["project_id"], source["source_type"],
                     source["canonical_uri"], source["title"], source["publisher"],
                     source["observed_at"], source["provenance_json"]),
                )

            for item in plan["records"]:
                connection.execute(
                    "INSERT OR IGNORE INTO legacy_records(record_type, record_id, project_id, "
                    "source_index_path, source_index_sha256, record_sha256, import_batch_id, "
                    "record_json, imported_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (item["record_type"], item["record_id"], item["project_id"],
                     item["source_index_path"], item["source_index_sha256"], item["record_sha256"],
                     plan["import_batch_id"], item["record_json"], now),
                )
            violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise ImportError(f"foreign key check failed: {violations[:3]}")
            connection.execute("COMMIT")
        except Exception:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
    finally:
        connection.close()
    report["written"] = True
    report["database_path"] = str(db_path)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Dry-run or apply a provenance-preserving UPKB JSON index import.")
    parser.add_argument("--root", default=".", help="Repository root containing UPKB/INDEX")
    parser.add_argument("--db", required=True, help="SQLite database file path")
    parser.add_argument("--apply", action="store_true", help="Apply the import; default is dry-run only")
    args = parser.parse_args()
    report = import_legacy(args.root, args.db, apply=args.apply)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
