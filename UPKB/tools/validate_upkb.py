#!/usr/bin/env python3
"""Validate UPKB JSON indexes, JSON Schemas, records, and cross-index references."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from jsonschema import Draft202012Validator, FormatChecker
from evidence_gate import evaluate_research_record

ROOT = Path(__file__).resolve().parents[1]
ERRORS: list[str] = []
FORMAT_CHECKER = FormatChecker()


def load(relative: str):
    try:
        path = (ROOT / relative).resolve()
        if ROOT.resolve() not in path.parents:
            ERRORS.append(f"{relative}: path resolves outside UPKB")
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, RuntimeError) as exc:
        ERRORS.append(f"{relative}: cannot load JSON: {exc}")
        return None


def validate_record(schema_name: str, record: object, source: str) -> None:
    schema = SCHEMAS.get(schema_name)
    if schema is None:
        ERRORS.append(f"{source}: schema {schema_name!r} unavailable")
        return
    validator = Draft202012Validator(schema, format_checker=FORMAT_CHECKER)
    for error in sorted(validator.iter_errors(record), key=lambda e: list(map(str, e.absolute_path))):
        location = ".".join(str(part) for part in error.absolute_path) or "<root>"
        ERRORS.append(f"{source}:{location}: {error.message}")


def require_array(document: dict | None, key: str, source: str) -> list:
    if not isinstance(document, dict) or not isinstance(document.get(key), list):
        ERRORS.append(f"{source}: {key!r} must be an array")
        return []
    return document[key]


SCHEMA_NAMES = (
    "document",
    "checkpoint",
    "environment",
    "task",
    "research",
    "experiment",
    "verification_report",
    "critic_report",
    "agent",
    "pull_request",
    "agent_report",
    "task_verification_evidence",
    "task_verification_evidence_v2",
    "verifier_run_manifest",
    "github_actions_evidence",
    "independent_verification_result",
    "task_evidence_v2_trusted_context",
    "w5/research_task",
    "w5/hypothesis_set",
    "w5/evidence_bundle",
    "w5/experiment_spec",
    "w5/execution_receipt",
    "w5/critic_report",
    "w5/verification_attestation",
    "w5/knowledge_write_proposal",
    "w5/promotion_request",
    "w6/cognitive_episode",
    "w6/hypothesis_graph_edge",
    "w6/preregistered_prediction",
    "w6/contradiction_record",
    "w6/experience_retrieval_result",
    "w6/experiment_priority_plan",
    "w6/candidate_lesson",
    "w7/cross_layer_lineage_envelope",
    "w7/cross_layer_audit_verdict",
    "w7/recovery_witness_bundle",
    "w7/recovery_reentry_authorization",
    "w7/recovery_receipt",
)
SCHEMAS: dict[str, dict] = {}
for name in SCHEMA_NAMES:
    schema = load(f"SCHEMA/{name}.schema.json")
    if isinstance(schema, dict):
        try:
            Draft202012Validator.check_schema(schema)
            if schema.get("$schema") != "https://json-schema.org/draft/2020-12/schema":
                ERRORS.append(f"SCHEMA/{name}.schema.json: unexpected JSON Schema dialect")
            SCHEMAS[name] = schema
        except Exception as exc:
            ERRORS.append(f"SCHEMA/{name}.schema.json: invalid schema: {exc}")

master = load("INDEX/MASTER_INDEX.json")
projects_doc = load("INDEX/PROJECT_INDEX.json")
agents_doc = load("INDEX/AGENT_INDEX.json")
indexes = {
    "DOCUMENT_INDEX": load("INDEX/DOCUMENT_INDEX.json"),
    "TASK_INDEX": load("INDEX/TASK_INDEX.json"),
    "RESEARCH_INDEX": load("INDEX/RESEARCH_INDEX.json"),
    "EXPERIMENT_INDEX": load("INDEX/EXPERIMENT_INDEX.json"),
    "ENVIRONMENT_INDEX": load("INDEX/ENVIRONMENT_INDEX.json"),
    "CHECKPOINT_INDEX": load("INDEX/CHECKPOINT_INDEX.json"),
    "PULL_REQUEST_INDEX": load("INDEX/PULL_REQUEST_INDEX.json"),
}

project_records = require_array(projects_doc, "projects", "PROJECT_INDEX")
project_ids: set[str] = set()
for i, record in enumerate(project_records):
    source = f"PROJECT_INDEX.projects[{i}]"
    if not isinstance(record, dict):
        ERRORS.append(f"{source}: record must be an object")
        continue
    for field in ("project_id", "name", "status", "next_action"):
        if not record.get(field):
            ERRORS.append(f"{source}: missing required field {field!r}")
    project_id = record.get("project_id")
    if isinstance(project_id, str):
        if project_id in project_ids:
            ERRORS.append(f"{source}: duplicate project_id {project_id!r}")
        project_ids.add(project_id)
    status = record.get("status")
    if not isinstance(status, str) or status not in {"VERIFIED", "REPORTED", "PLANNED", "UNKNOWN"}:
        ERRORS.append(f"{source}: invalid evidence status {record.get('status')!r}")

if isinstance(master, dict):
    if master.get("schema_version") != "1.0.0":
        ERRORS.append("MASTER_INDEX: schema_version must be 1.0.0")
    repositories = master.get("repositories")
    if not isinstance(repositories, dict) or not isinstance(repositories.get("observed_repositories"), list):
        ERRORS.append("MASTER_INDEX: repositories.observed_repositories must be an array")
    for key in ("projects_index", "documents_index", "tasks_index", "research_index",
                "agents_index", "environments_index", "checkpoints_index", "pull_request_index", "experiments_index"):
        path = master.get(key)
        if not isinstance(path, str):
            ERRORS.append(f"MASTER_INDEX: {key} must reference an existing INDEX file")
            continue
        relative_index_path = Path(path)
        if relative_index_path.is_absolute() or ".." in relative_index_path.parts or "\\" in path:
            ERRORS.append(f"MASTER_INDEX: {key} contains an unsafe index path")
            continue
        try:
            index_root = (ROOT / "INDEX").resolve()
            target = (index_root / relative_index_path).resolve()
            if index_root not in target.parents or not target.is_file():
                ERRORS.append(f"MASTER_INDEX: {key} must reference an existing file inside UPKB/INDEX")
        except (OSError, RuntimeError, ValueError) as exc:
            ERRORS.append(f"MASTER_INDEX: invalid path for {key}: {exc}")
else:
    ERRORS.append("MASTER_INDEX: expected a JSON object")

if isinstance(agents_doc, dict):
    agents = require_array(agents_doc, "agents", "AGENT_INDEX")
    seen_agents: set[str] = set()
    for i, agent in enumerate(agents):
        if not isinstance(agent, dict) or not isinstance(agent.get("agent_id"), str) or not agent.get("agent_id"):
            ERRORS.append(f"AGENT_INDEX.agents[{i}]: expected object with non-empty string agent_id")
            continue
        if agent["agent_id"] in seen_agents:
            ERRORS.append(f"AGENT_INDEX.agents[{i}]: duplicate agent_id {agent['agent_id']!r}")
        seen_agents.add(agent["agent_id"])
        validate_record("agent", agent, f"AGENT_INDEX.agents[{i}]")
else:
    ERRORS.append("AGENT_INDEX: expected a JSON object")

invalid_research_records: set[str] = set()
invalid_experiment_records: set[str] = set()
invalid_environment_records: set[str] = set()

for name, document in indexes.items():
    if not isinstance(document, dict):
        ERRORS.append(f"{name}: expected a JSON object")
        continue
    records = require_array(document, "records", name)
    seen: set[str] = set()
    id_field = {
        "DOCUMENT_INDEX": "document_id",
        "TASK_INDEX": "task_id",
        "RESEARCH_INDEX": "research_id",
        "EXPERIMENT_INDEX": "experiment_id",
        "ENVIRONMENT_INDEX": "environment_id",
        "CHECKPOINT_INDEX": "checkpoint_id",
        "PULL_REQUEST_INDEX": None,
    }[name]
    for i, record in enumerate(records):
        source = f"{name}.records[{i}]"
        if not isinstance(record, dict):
            ERRORS.append(f"{source}: record must be an object")
            continue
        record_errors_before = len(ERRORS)
        if id_field:
            identifier = record.get(id_field)
            if not isinstance(identifier, str) or not identifier:
                ERRORS.append(f"{source}: missing {id_field}")
            elif identifier in seen:
                ERRORS.append(f"{source}: duplicate {id_field} {identifier!r}")
            else:
                seen.add(identifier)
        elif name == "PULL_REQUEST_INDEX":
            identifier = (record.get("repository"), record.get("number"))
            if (not isinstance(identifier[0], str) or not identifier[0]
                    or not isinstance(identifier[1], int) or isinstance(identifier[1], bool)):
                ERRORS.append(f"{source}: repository and integer number are required for identity")
            elif identifier in seen:
                ERRORS.append(f"{source}: duplicate pull request {identifier!r}")
            else:
                seen.add(identifier)
        project_id = record.get("project_id")
        if isinstance(project_id, str) and project_id not in project_ids:
            ERRORS.append(f"{source}: unknown project_id {project_id!r}")
        if name == "DOCUMENT_INDEX":
            validate_record("document", record, source)
        elif name == "TASK_INDEX":
            validate_record("task", record, source)
        elif name == "RESEARCH_INDEX":
            validate_record("research", record, source)
        elif name == "EXPERIMENT_INDEX":
            validate_record("experiment", record, source)
        elif name == "PULL_REQUEST_INDEX":
            validate_record("pull_request", record, source)
        elif name == "ENVIRONMENT_INDEX":
            validate_record("environment", record, source)
        elif name == "CHECKPOINT_INDEX":
            checkpoint_path = record.get("path")
            if not isinstance(checkpoint_path, str):
                ERRORS.append(f"{source}: checkpoint path is required")
            else:
                checkpoint = load(str(Path(checkpoint_path).relative_to("UPKB")) if checkpoint_path.startswith("UPKB/") else checkpoint_path)
                if checkpoint is not None:
                    if not isinstance(checkpoint, dict):
                        ERRORS.append(f"{checkpoint_path}: checkpoint document must be an object")
                        continue
                    validate_record("checkpoint", checkpoint, checkpoint_path)
                    if checkpoint.get("checkpoint_id") != record.get("checkpoint_id"):
                        ERRORS.append(f"{source}: checkpoint_id does not match {checkpoint_path}")
                    if checkpoint.get("project_id") != project_id:
                        ERRORS.append(f"{source}: project_id does not match {checkpoint_path}")
        if len(ERRORS) > record_errors_before:
            if name == "RESEARCH_INDEX":
                invalid_research_records.add(source)
            elif name == "EXPERIMENT_INDEX":
                invalid_experiment_records.add(source)
            elif name == "ENVIRONMENT_INDEX":
                invalid_environment_records.add(source)

# Validate research claim/source links and experiment foreign keys after all indexes load.
research_records = indexes.get("RESEARCH_INDEX", {}).get("records", []) if isinstance(indexes.get("RESEARCH_INDEX"), dict) else []
experiment_records = indexes.get("EXPERIMENT_INDEX", {}).get("records", []) if isinstance(indexes.get("EXPERIMENT_INDEX"), dict) else []
environment_records = indexes.get("ENVIRONMENT_INDEX", {}).get("records", []) if isinstance(indexes.get("ENVIRONMENT_INDEX"), dict) else []
research_by_id = {
    r.get("research_id"): r
    for i, r in enumerate(research_records)
    if isinstance(r, dict)
    and isinstance(r.get("research_id"), str)
    and f"RESEARCH_INDEX.records[{i}]" not in invalid_research_records
}
environment_by_id = {
    r.get("environment_id"): r
    for i, r in enumerate(environment_records)
    if isinstance(r, dict)
    and isinstance(r.get("environment_id"), str)
    and f"ENVIRONMENT_INDEX.records[{i}]" not in invalid_environment_records
}

for i, record in enumerate(research_records):
    if not isinstance(record, dict):
        continue
    source = f"RESEARCH_INDEX.records[{i}]"
    if source in invalid_research_records:
        # Schema-invalid records are already reported; do not pass malformed
        # structures into Evidence Gate or secondary cross-reference logic.
        continue
    sources = record.get("sources", [])
    source_ids_list = [item.get("source_id") for item in sources if isinstance(item, dict)]
    source_ids = {value for value in source_ids_list if isinstance(value, str)}
    if len(source_ids_list) != len(set(value for value in source_ids_list if isinstance(value, str))):
        ERRORS.append(f"{source}: duplicate source_id")
    claims = record.get("claims", [])
    claim_ids = [item.get("claim_id") for item in claims if isinstance(item, dict)]
    if len(claim_ids) != len(set(value for value in claim_ids if isinstance(value, str))):
        ERRORS.append(f"{source}: duplicate claim_id")
    for j, claim in enumerate(claims):
        if not isinstance(claim, dict):
            continue
        claim_source = f"{source}.claims[{j}]"
        evidence_refs = claim.get("evidence_refs", [])
        if isinstance(evidence_refs, list):
            missing_refs = {value for value in evidence_refs if isinstance(value, str)} - source_ids
            if missing_refs:
                ERRORS.append(f"{claim_source}: unknown evidence_refs {sorted(missing_refs)!r}")
        if claim.get("verifier_status") == "independent_pass":
            verifier_id = claim.get("verifier_id")
            analyst_id = claim.get("analyst_id")
            if not verifier_id or (analyst_id and verifier_id == analyst_id):
                ERRORS.append(f"{claim_source}: independent_pass requires a distinct verifier_id")
            if not evidence_refs:
                ERRORS.append(f"{claim_source}: independent_pass requires at least one evidence_ref")
    if record.get("lifecycle_status") == "VERIFIED":
        if not claims:
            ERRORS.append(f"{source}: VERIFIED lifecycle requires claim-level evidence")
        for j, claim in enumerate(claims):
            if isinstance(claim, dict) and claim.get("verifier_status") != "independent_pass":
                ERRORS.append(f"{source}.claims[{j}]: VERIFIED lifecycle requires independent_pass")
    gate = evaluate_research_record(record, ROOT)
    for result in gate.get("claims", []):
        if result.get("status") != "PASS":
            claim_id = result.get("claim_id") or "<record>"
            reasons = "; ".join(result.get("reasons", []))
            ERRORS.append(f"{source}.{claim_id}: Evidence Gate {result.get('status')}: {reasons}")

for i, record in enumerate(experiment_records):
    if not isinstance(record, dict):
        continue
    source = f"EXPERIMENT_INDEX.records[{i}]"
    if source in invalid_experiment_records:
        continue
    research = research_by_id.get(record.get("research_id"))
    if research is None:
        ERRORS.append(f"{source}: unknown research_id {record.get('research_id')!r}")
    elif research.get("project_id") != record.get("project_id"):
        ERRORS.append(f"{source}: project_id does not match research record")
    environment_id = record.get("environment_id")
    if environment_id:
        environment = environment_by_id.get(environment_id)
        if environment is None:
            ERRORS.append(f"{source}: unknown environment_id {environment_id!r}")
        elif environment.get("project_id") != record.get("project_id"):
            ERRORS.append(f"{source}: project_id does not match environment record")

if ERRORS:
    print("\n".join(f"ERROR: {error}" for error in ERRORS))
    sys.exit(1)

print(
    "UPKB validation passed: "
    f"{len(project_records)} projects, "
    f"{sum(len(doc.get('records', [])) for doc in indexes.values() if isinstance(doc, dict))} indexed records, "
    f"{len(SCHEMAS)} JSON Schemas checked."
)
