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
    tasks = indexes["TASK_INDEX.json"]["records"]
    research_records = indexes["RESEARCH_INDEX.json"]["records"]
    experiment_records = indexes["EXPERIMENT_INDEX.json"]["records"]
    checkpoint_index = indexes["CHECKPOINT_INDEX.json"]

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
        elif uri.startswith(("https://", "http://", "repo-file://")):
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
        for source in (project.get("primary_sources") or []):
            if isinstance(source, str) and source:
                uri = source if source.startswith(("https://", "http://", "repo-file://")) else f"repo-file://{source}"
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

    research_index_hash = index_hashes["RESEARCH_INDEX.json"]
    research_fallback = _timestamp(
        indexes["RESEARCH_INDEX.json"].get("updated_at"), project_observed_at
    )
    for research_record in research_records:
        source_candidates: list[str] = []
        if isinstance(research_record.get("source"), str):
            source_candidates.append(research_record["source"])
        source_candidates.extend(
            item for item in research_record.get("evidence", [])
            if isinstance(item, str)
        )
        for nested_source in research_record.get("sources", []):
            if isinstance(nested_source, dict) and isinstance(nested_source.get("uri"), str):
                source_candidates.append(nested_source["uri"])
        claims = research_record.get("claims", [])
        if not isinstance(claims, list):
            raise ImportError(f"research {research_record['research_id']}: claims must be an array")
        for claim in claims:
            if not isinstance(claim, dict):
                raise ImportError(f"research {research_record['research_id']}: every claim must be an object")
            claim_evidence = claim.get("evidence", [])
            if not isinstance(claim_evidence, list):
                raise ImportError(f"claim evidence must be an array: {claim.get('claim_id', '<generated>')}")
            for evidence_item in claim_evidence:
                if isinstance(evidence_item, dict) and isinstance(evidence_item.get("uri"), str):
                    source_candidates.append(evidence_item["uri"])
        for source in source_candidates:
            uri = source if source.startswith(("https://", "http://", "repo-file://")) else f"repo-file://{source}"
            add_source(
                research_record.get("project_id"), uri, research_record.get("title", ""),
                _timestamp(research_record.get("source_date"), research_fallback),
                None,
                {"index_path": "UPKB/INDEX/RESEARCH_INDEX.json",
                 "index_sha256": research_index_hash,
                 "research_id": research_record["research_id"],
                 "verification_status": research_record.get("verification_status", "UNKNOWN")},
            )

    task_index_fallback = _timestamp(
        indexes["TASK_INDEX.json"].get("updated_at"), project_observed_at
    )
    priority_map = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    status_map = {"active": "running", "pending": "pending", "completed": "completed", "blocked": "blocked"}
    tasks_data = []
    for task in tasks:
        status = task.get("status")
        priority = task.get("priority")
        if status not in status_map:
            raise ImportError(f"task {task['task_id']}: unsupported status {status!r}")
        if priority not in priority_map:
            raise ImportError(f"task {task['task_id']}: unsupported priority {priority!r}")
        owner = task.get("owner") or task.get("assignee")
        tasks_data.append({
            "task_id": task["task_id"],
            "project_id": task["project_id"],
            "title": task["title"],
            "description": task.get("next_action", ""),
            "status": status_map[status],
            "priority": priority_map[priority],
            "assigned_agent_id": owner if owner in {a["agent_id"] for a in agents} else None,
            "created_at": _timestamp(task.get("created_at"), task_index_fallback),
            "updated_at": _timestamp(task.get("updated_at"), task_index_fallback),
            "acceptance_json": _canonical_json({
                "owner": owner,
                "next_action": task.get("next_action", ""),
                "evidence": task.get("evidence", []),
                "dependencies": task.get("dependencies", []),
                "verification_status": task.get("verification_status", "UNKNOWN"),
                "branch": task.get("branch"),
                "checkpoint_id": task.get("checkpoint_id"),
            }),
        })

    research_data = []
    valid_research_lifecycle = {
        "planned", "collecting", "analyzing", "challenged", "verified", "rejected", "archived"
    }
    adoption_lifecycle = {
        "planned": "planned", "under-review": "analyzing",
        "adopted": "verified", "rejected": "rejected", "deferred": "planned",
        "unknown": "planned",
    }
    for research_record in research_records:
        lifecycle = research_record.get("lifecycle_status")
        if lifecycle not in valid_research_lifecycle:
            lifecycle = adoption_lifecycle.get(research_record.get("adoption_status"), "planned")
        if lifecycle == "verified" and research_record.get("verification_status") != "VERIFIED":
            lifecycle = "analyzing"
        research_data.append({
            "research_id": research_record["research_id"],
            "project_id": research_record["project_id"],
            "title": research_record["title"],
            "question": research_record.get("summary") or research_record.get("source") or research_record["title"],
            "lifecycle_status": lifecycle,
            "confidence_status": research_record.get("verification_status", "UNKNOWN"),
            "created_at": research_fallback,
            "updated_at": research_fallback,
            "conclusions_json": _canonical_json({
                "summary": research_record.get("summary", ""),
                "source": research_record.get("source"),
                "project_scope": research_record.get("project_scope", []),
                "adoption_status": research_record.get("adoption_status", "unknown"),
                "evidence": research_record.get("evidence", []),
            }),
        })

    # Normalize only explicitly structured claim/evidence records. Legacy
    # free-text research.evidence remains a source list and is not promoted into
    # claim-level evidence or a verification decision.
    claims_data = []
    evidence_data = []
    valid_claim_status = {"unverified", "supported", "challenged", "refuted", "inconclusive"}
    valid_evidence_roles = {"supports", "contradicts", "context"}
    valid_evidence_status = {"VERIFIED", "REPORTED", "UNVERIFIED", "REJECTED"}
    known_agent_ids = {agent["agent_id"] for agent in agents}
    for research_record in research_records:
        for claim_index, claim in enumerate(research_record.get("claims", [])):
            statement = claim.get("statement")
            if not isinstance(statement, str) or not statement.strip():
                raise ImportError(f"research {research_record['research_id']}: claim statement is required")
            claim_id = claim.get("claim_id")
            if claim_id is None:
                claim_id = "CLM-" + _sha256(
                    f"{research_record['research_id']}\n{claim_index}\n{statement}".encode("utf-8")
                )[:32]
            if not isinstance(claim_id, str) or not claim_id:
                raise ImportError("claim_id must be a non-empty string")
            status = claim.get("status", "unverified")
            if status not in valid_claim_status:
                raise ImportError(f"claim {claim_id}: unsupported status {status!r}")
            confidence = claim.get("confidence")
            if confidence is not None and (
                isinstance(confidence, bool) or not isinstance(confidence, (int, float))
                or not 0.0 <= confidence <= 1.0
            ):
                raise ImportError(f"claim {claim_id}: confidence must be between 0 and 1")
            claims_data.append({
                "claim_id": claim_id,
                "research_id": research_record["research_id"],
                "statement": statement.strip(),
                "status": status,
                "confidence": confidence,
                "created_at": _timestamp(claim.get("created_at"), research_fallback),
            })
            for evidence_index, evidence_item in enumerate(claim.get("evidence", [])):
                if not isinstance(evidence_item, dict):
                    raise ImportError(f"claim {claim_id}: evidence entries must be objects")
                uri = evidence_item.get("uri")
                source_id = evidence_item.get("source_id")
                if isinstance(uri, str) and uri:
                    canonical_uri = uri if uri.startswith(("https://", "http://", "repo-file://")) else f"repo-file://{uri}"
                    source_key = f"{research_record['project_id']}\n{canonical_uri}"
                    resolved_source_id = "SRC-" + _sha256(source_key.encode("utf-8"))[:32]
                elif isinstance(source_id, str) and source_id:
                    resolved_source_id = source_id
                else:
                    raise ImportError(f"claim {claim_id}: evidence requires uri or source_id")
                if resolved_source_id not in source_rows:
                    raise ImportError(f"claim {claim_id}: evidence source is not registered: {resolved_source_id}")
                role = evidence_item.get("role", "context")
                verification = evidence_item.get("verification_status", "UNVERIFIED")
                verifier = evidence_item.get("verifier_agent_id")
                if role not in valid_evidence_roles:
                    raise ImportError(f"claim {claim_id}: unsupported evidence role {role!r}")
                if verification not in valid_evidence_status:
                    raise ImportError(f"claim {claim_id}: unsupported evidence verification status {verification!r}")
                if verifier is not None and verifier not in known_agent_ids:
                    raise ImportError(f"claim {claim_id}: unknown verifier agent {verifier!r}")
                artifact_hash = evidence_item.get("artifact_sha256")
                if artifact_hash is not None and (
                    not isinstance(artifact_hash, str) or len(artifact_hash) != 64
                    or any(ch not in "0123456789abcdefABCDEF" for ch in artifact_hash)
                ):
                    raise ImportError(f"claim {claim_id}: artifact_sha256 must be 64 hex characters")
                evidence_id = evidence_item.get("evidence_id")
                if evidence_id is None:
                    evidence_id = "EVD-" + _sha256(
                        f"{claim_id}\n{resolved_source_id}\n{evidence_index}".encode("utf-8")
                    )[:32]
                evidence_data.append({
                    "evidence_id": evidence_id,
                    "claim_id": claim_id,
                    "source_id": resolved_source_id,
                    "evidence_role": role,
                    "excerpt": evidence_item.get("excerpt", ""),
                    "locator": evidence_item.get("locator", ""),
                    "verifier_agent_id": verifier,
                    "verification_status": verification,
                    "observed_at": _timestamp(evidence_item.get("observed_at"), research_fallback),
                    "artifact_sha256": artifact_hash,
                })

    experiment_data = []
    valid_experiment_status = {"planned", "running", "passed", "failed", "blocked", "cancelled"}
    known_project_ids = {project["project_id"] for project in projects}
    known_research_ids = {item["research_id"] for item in research_records}
    known_task_ids = {item["task_id"] for item in tasks}
    experiment_fallback = _timestamp(
        indexes["EXPERIMENT_INDEX.json"].get("updated_at"), project_observed_at
    )
    for experiment in experiment_records:
        project_id = experiment.get("project_id")
        if project_id not in known_project_ids:
            raise ImportError(f"experiment {experiment['experiment_id']}: unknown project {project_id!r}")
        research_id = experiment.get("research_id")
        task_id = experiment.get("task_id")
        if research_id is not None and research_id not in known_research_ids:
            raise ImportError(f"experiment {experiment['experiment_id']}: unknown research {research_id!r}")
        if task_id is not None and task_id not in known_task_ids:
            raise ImportError(f"experiment {experiment['experiment_id']}: unknown task {task_id!r}")
        status = experiment.get("status", "planned")
        if status not in valid_experiment_status:
            raise ImportError(f"experiment {experiment['experiment_id']}: unsupported status {status!r}")
        config = experiment.get("config", {})
        result = experiment.get("result", {})
        if not isinstance(config, dict) or not isinstance(result, dict):
            raise ImportError(f"experiment {experiment['experiment_id']}: config and result must be objects")
        seed = experiment.get("seed")
        if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
            raise ImportError(f"experiment {experiment['experiment_id']}: seed must be an integer")
        experiment_data.append({
            "experiment_id": experiment["experiment_id"],
            "project_id": project_id,
            "research_id": research_id,
            "task_id": task_id,
            "title": experiment.get("title") or experiment["experiment_id"],
            "status": status,
            "config_json": _canonical_json(config),
            "seed": seed,
            "code_revision": experiment.get("code_revision"),
            "started_at": _timestamp(experiment.get("started_at"), experiment_fallback) if experiment.get("started_at") else None,
            "completed_at": _timestamp(experiment.get("completed_at"), experiment_fallback) if experiment.get("completed_at") else None,
            "result_json": _canonical_json(result),
        })

    checkpoints_data = []
    checkpoint_fallback = _timestamp(
        checkpoint_index.get("updated_at"), project_observed_at
    )
    for checkpoint_ref in checkpoint_index["records"]:
        relative = checkpoint_ref.get("path")
        if not isinstance(relative, str) or not relative:
            raise ImportError(f"checkpoint {checkpoint_ref.get('checkpoint_id')}: missing path")
        candidate = Path(relative)
        if candidate.is_absolute() or ".." in candidate.parts or "\\" in relative:
            raise ImportError(f"checkpoint path is unsafe: {relative!r}")
        checkpoint_candidate = root / candidate
        if checkpoint_candidate.is_symlink():
            raise ImportError(f"checkpoint symlinks are forbidden: {relative}")
        checkpoint_path = checkpoint_candidate.resolve()
        if root not in checkpoint_path.parents or not checkpoint_path.is_file():
            raise ImportError(f"checkpoint file is missing or unsafe: {relative}")
        try:
            checkpoint_payload = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ImportError(f"cannot read checkpoint {relative}: {exc}") from exc
        if (checkpoint_payload.get("checkpoint_id") != checkpoint_ref.get("checkpoint_id")
                or checkpoint_payload.get("project_id") != checkpoint_ref.get("project_id")):
            raise ImportError(f"checkpoint identity mismatch: {relative}")
        checkpoints_data.append({
            "checkpoint_id": checkpoint_ref["checkpoint_id"],
            "project_id": checkpoint_ref["project_id"],
            "created_at": _timestamp(checkpoint_ref.get("updated_at"), checkpoint_fallback),
            "repository_commit": checkpoint_payload.get("last_commit"),
            "summary": checkpoint_payload.get("last_successful_step") or checkpoint_payload.get("next_action") or checkpoint_ref["checkpoint_id"],
            "next_action": checkpoint_payload.get("next_action", ""),
            "confidence_status": checkpoint_ref.get("verification_status", "UNKNOWN"),
            "payload_json": _canonical_json(checkpoint_payload),
        })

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
            "tasks": len(tasks_data),
            "research": len(research_data),
            "checkpoints": len(checkpoints_data),
            "claims": len(claims_data),
            "evidence": len(evidence_data),
            "experiments": len(experiment_data),
            "entity_links": len(tasks_data) + len(research_data) + len(checkpoints_data) + len(claims_data) + len(experiment_data),
        },
        "records": raw_records,
        "projects_data": projects,
        "repositories_data": repository_rows,
        "agents_data": agents,
        "sources_data": list(source_rows.values()),
        "tasks_data": tasks_data,
        "research_data": research_data,
        "checkpoints_data": checkpoints_data,
        "claims_data": claims_data,
        "evidence_data": evidence_data,
        "experiments_data": experiment_data,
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

            for task in plan["tasks_data"]:
                existing = connection.execute(
                    "SELECT project_id, title FROM tasks WHERE task_id=?", (task["task_id"],)
                ).fetchone()
                if existing and existing != (task["project_id"], task["title"]):
                    raise ImportError(f"task conflict requires manual reconciliation: {task['task_id']}")
                connection.execute(
                    "INSERT OR IGNORE INTO tasks(task_id, project_id, title, description, status, priority, "
                    "assigned_agent_id, created_at, updated_at, acceptance_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (task["task_id"], task["project_id"], task["title"], task["description"],
                     task["status"], task["priority"], task["assigned_agent_id"],
                     task["created_at"], task["updated_at"], task["acceptance_json"]),
                )

            for research in plan["research_data"]:
                existing = connection.execute(
                    "SELECT project_id, title FROM research WHERE research_id=?",
                    (research["research_id"],),
                ).fetchone()
                if existing and existing != (research["project_id"], research["title"]):
                    raise ImportError(f"research conflict requires manual reconciliation: {research['research_id']}")
                connection.execute(
                    "INSERT OR IGNORE INTO research(research_id, project_id, title, question, lifecycle_status, "
                    "confidence_status, created_at, updated_at, conclusions_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (research["research_id"], research["project_id"], research["title"], research["question"],
                     research["lifecycle_status"], research["confidence_status"], research["created_at"],
                     research["updated_at"], research["conclusions_json"]),
                )

            for claim in plan["claims_data"]:
                existing = connection.execute(
                    "SELECT research_id, statement FROM claims WHERE claim_id=?",
                    (claim["claim_id"],),
                ).fetchone()
                if existing and existing != (claim["research_id"], claim["statement"]):
                    raise ImportError(f"claim conflict requires manual reconciliation: {claim['claim_id']}")
                connection.execute(
                    "INSERT OR IGNORE INTO claims(claim_id, research_id, statement, status, confidence, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (claim["claim_id"], claim["research_id"], claim["statement"],
                     claim["status"], claim["confidence"], claim["created_at"]),
                )

            for experiment in plan["experiments_data"]:
                existing = connection.execute(
                    "SELECT project_id, title FROM experiments WHERE experiment_id=?",
                    (experiment["experiment_id"],),
                ).fetchone()
                if existing and existing != (experiment["project_id"], experiment["title"]):
                    raise ImportError(f"experiment conflict requires manual reconciliation: {experiment['experiment_id']}")
                connection.execute(
                    "INSERT OR IGNORE INTO experiments(experiment_id, project_id, research_id, task_id, "
                    "title, status, config_json, seed, code_revision, started_at, completed_at, result_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (experiment["experiment_id"], experiment["project_id"], experiment["research_id"],
                     experiment["task_id"], experiment["title"], experiment["status"],
                     experiment["config_json"], experiment["seed"], experiment["code_revision"],
                     experiment["started_at"], experiment["completed_at"], experiment["result_json"]),
                )

            for evidence in plan["evidence_data"]:
                existing = connection.execute(
                    "SELECT claim_id, source_id FROM evidence WHERE evidence_id=?",
                    (evidence["evidence_id"],),
                ).fetchone()
                if existing and existing != (evidence["claim_id"], evidence["source_id"]):
                    raise ImportError(f"evidence conflict requires manual reconciliation: {evidence['evidence_id']}")
                connection.execute(
                    "INSERT OR IGNORE INTO evidence(evidence_id, claim_id, source_id, evidence_role, "
                    "excerpt, locator, verifier_agent_id, verification_status, observed_at, artifact_sha256) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (evidence["evidence_id"], evidence["claim_id"], evidence["source_id"],
                     evidence["evidence_role"], evidence["excerpt"], evidence["locator"],
                     evidence["verifier_agent_id"], evidence["verification_status"],
                     evidence["observed_at"], evidence["artifact_sha256"]),
                )

            for checkpoint in plan["checkpoints_data"]:
                existing = connection.execute(
                    "SELECT project_id FROM checkpoints WHERE checkpoint_id=?",
                    (checkpoint["checkpoint_id"],),
                ).fetchone()
                if existing and existing[0] != checkpoint["project_id"]:
                    raise ImportError(f"checkpoint project conflict: {checkpoint['checkpoint_id']}")
                connection.execute(
                    "INSERT OR IGNORE INTO checkpoints(checkpoint_id, project_id, created_at, repository_commit, "
                    "summary, next_action, confidence_status, payload_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (checkpoint["checkpoint_id"], checkpoint["project_id"], checkpoint["created_at"],
                     checkpoint["repository_commit"], checkpoint["summary"], checkpoint["next_action"],
                     checkpoint["confidence_status"], checkpoint["payload_json"]),
                )

            for task in plan["tasks_data"]:
                connection.execute(
                    "INSERT OR IGNORE INTO entity_links(project_id, from_kind, from_id, relation, "
                    "to_kind, to_id, created_at, provenance_json) VALUES (?, 'project', ?, 'has_task', "
                    "'task', ?, ?, ?)",
                    (task["project_id"], task["project_id"], task["task_id"], now,
                     _canonical_json({"source_index": "TASK_INDEX.json", "import_batch_id": plan["import_batch_id"]})),
                )
            for research in plan["research_data"]:
                connection.execute(
                    "INSERT OR IGNORE INTO entity_links(project_id, from_kind, from_id, relation, "
                    "to_kind, to_id, created_at, provenance_json) VALUES (?, 'project', ?, 'has_research', "
                    "'research', ?, ?, ?)",
                    (research["project_id"], research["project_id"], research["research_id"], now,
                     _canonical_json({"source_index": "RESEARCH_INDEX.json", "import_batch_id": plan["import_batch_id"]})),
                )
            for checkpoint in plan["checkpoints_data"]:
                connection.execute(
                    "INSERT OR IGNORE INTO entity_links(project_id, from_kind, from_id, relation, "
                    "to_kind, to_id, created_at, provenance_json) VALUES (?, 'project', ?, 'has_checkpoint', "
                    "'checkpoint', ?, ?, ?)",
                    (checkpoint["project_id"], checkpoint["project_id"], checkpoint["checkpoint_id"], now,
                     _canonical_json({"source_index": "CHECKPOINT_INDEX.json", "import_batch_id": plan["import_batch_id"]})),
                )

            for claim in plan["claims_data"]:
                project_id = connection.execute(
                    "SELECT project_id FROM research WHERE research_id=?",
                    (claim["research_id"],),
                ).fetchone()[0]
                connection.execute(
                    "INSERT OR IGNORE INTO entity_links(project_id, from_kind, from_id, relation, "
                    "to_kind, to_id, created_at, provenance_json) VALUES (?, 'research', ?, 'has_claim', "
                    "'claim', ?, ?, ?)",
                    (project_id, claim["research_id"], claim["claim_id"], now,
                     _canonical_json({"source_index": "RESEARCH_INDEX.json", "import_batch_id": plan["import_batch_id"]})),
                )
            for experiment in plan["experiments_data"]:
                connection.execute(
                    "INSERT OR IGNORE INTO entity_links(project_id, from_kind, from_id, relation, "
                    "to_kind, to_id, created_at, provenance_json) VALUES (?, 'project', ?, 'has_experiment', "
                    "'experiment', ?, ?, ?)",
                    (experiment["project_id"], experiment["project_id"], experiment["experiment_id"], now,
                     _canonical_json({"source_index": "EXPERIMENT_INDEX.json", "import_batch_id": plan["import_batch_id"]})),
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
