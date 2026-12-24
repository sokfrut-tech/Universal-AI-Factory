"""Pure, stateless W5-S0 contract validation layer (schema + cross-field semantic invariants).

Scope strictly limited to W5-S0 Contract Freeze validation:
- NO W5 runtime execution (no planner, hypothesis engine, router, scheduler, executor,
  critic, verifier, publisher, or learning gate runtime).
- NO database reads/writes, NO network calls, NO filesystem mutations.
- Validates Draft 2020-12 JSON Schemas under `UPKB/SCHEMA/w5/` plus fail-closed cross-field
  semantic invariants that JSON Schema alone cannot express (referential integrity,
  project-scope containment, competing-hypothesis falsifier targets, bidirectional source
  independence groups, protected-domain non-regression, calibration non-regression, and
  canonical SHA-256 content addressing).
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from jsonschema import Draft202012Validator, FormatChecker

W5_SCHEMA_DIR = Path(__file__).resolve().parents[1] / "SCHEMA" / "w5"

CONTRACT_TO_SCHEMA_FILE: dict[str, str] = {
    "factory.w5.research-task": "research_task.schema.json",
    "factory.w5.hypothesis-set": "hypothesis_set.schema.json",
    "factory.w5.evidence-bundle": "evidence_bundle.schema.json",
    "factory.w5.experiment-spec": "experiment_spec.schema.json",
    "factory.w5.execution-receipt": "execution_receipt.schema.json",
    "factory.w5.critic-report": "critic_report.schema.json",
    "factory.w5.verification-attestation": "verification_attestation.schema.json",
    "factory.w5.knowledge-write-proposal": "knowledge_write_proposal.schema.json",
    "factory.w5.promotion-request": "promotion_request.schema.json",
}


class W5ContractValidationError(ValueError):
    """Raised when a W5 contract violates its schema or cross-field semantic invariants."""


def canonical_contract_digest(payload: Mapping[str, Any]) -> str:
    """Compute canonical SHA-256 over a JSON-serializable W5 contract object."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _parse_iso_utc(value: Any, field: str, errors: list[str]) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{field}: must be a timezone-aware ISO-8601 timestamp")
        return None
    raw = value.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        errors.append(f"{field}: invalid ISO-8601 timestamp {value!r}")
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        errors.append(f"{field}: timestamp must include an explicit timezone offset")
        return None
    return dt.astimezone(timezone.utc)


def _check_unique_ids(items: list[dict[str, Any]], key: str, label: str, errors: list[str]) -> set[str]:
    seen: set[str] = set()
    for idx, item in enumerate(items):
        val = item.get(key)
        if isinstance(val, str):
            if val in seen:
                errors.append(f"{label}[{idx}].{key}: duplicate identifier {val!r}")
            seen.add(val)
    return seen


def _validate_research_task_semantics(doc: Mapping[str, Any], errors: list[str]) -> None:
    project_id = doc["project_id"]
    allowed = doc["scope"]["allowed_projects"]
    if project_id not in allowed:
        errors.append(
            f"project_id: {project_id!r} must be included in scope.allowed_projects"
        )
    _check_unique_ids(doc["success_criteria"], "criterion_id", "success_criteria", errors)
    _parse_iso_utc(doc["created_at"], "created_at", errors)


def _validate_hypothesis_set_semantics(doc: Mapping[str, Any], errors: list[str]) -> None:
    hyp_ids = _check_unique_ids(doc["hypotheses"], "hypothesis_id", "hypotheses", errors)
    if len(hyp_ids) < 2:
        errors.append("hypotheses: must contain at least 2 distinct competing hypotheses")
    null_ids = _check_unique_ids(doc["null_hypotheses"], "null_hypothesis_id", "null_hypotheses", errors)
    overlap = hyp_ids & null_ids
    if overlap:
        errors.append(f"null_hypotheses: IDs collide with hypotheses: {sorted(overlap)}")
    _check_unique_ids(doc["falsifiers"], "falsifier_id", "falsifiers", errors)
    for idx, falsifier in enumerate(doc["falsifiers"]):
        target_id = falsifier["target_hypothesis_id"]
        if target_id not in hyp_ids:
            errors.append(
                f"falsifiers[{idx}].target_hypothesis_id: dangling reference {target_id!r} not in hypotheses"
            )
    _parse_iso_utc(doc["created_at"], "created_at", errors)


def _validate_evidence_bundle_semantics(doc: Mapping[str, Any], errors: list[str]) -> None:
    sources = doc["sources"]
    evidence_items = doc["evidence_items"]
    groups = doc["independence_groups"]

    source_ids = _check_unique_ids(sources, "source_id", "sources", errors)
    _check_unique_ids(evidence_items, "evidence_id", "evidence_items", errors)
    group_ids = _check_unique_ids(groups, "group_id", "independence_groups", errors)

    source_to_declared_group: dict[str, str] = {}
    for idx, src in enumerate(sources):
        sid = src["source_id"]
        gid = src["independence_group_id"]
        source_to_declared_group[sid] = gid
        if gid not in group_ids:
            errors.append(
                f"sources[{idx}].independence_group_id: dangling group reference {gid!r} not in independence_groups"
            )
        _parse_iso_utc(src["observed_at"], f"sources[{idx}].observed_at", errors)

    for idx, item in enumerate(evidence_items):
        sid = item["source_id"]
        if sid not in source_ids:
            errors.append(
                f"evidence_items[{idx}].source_id: dangling source reference {sid!r} not in sources"
            )

    source_membership: dict[str, list[str]] = {}
    for idx, grp in enumerate(groups):
        gid = grp["group_id"]
        for sid in grp["source_ids"]:
            if sid not in source_ids:
                errors.append(
                    f"independence_groups[{idx}].source_ids: dangling source reference {sid!r} not in sources"
                )
            else:
                source_membership.setdefault(sid, []).append(gid)

    for sid, declared_gid in source_to_declared_group.items():
        assigned_groups = source_membership.get(sid, [])
        if len(assigned_groups) != 1:
            errors.append(
                f"independence_groups: source {sid!r} must belong to exactly one group, found {assigned_groups!r}"
            )
        elif assigned_groups[0] != declared_gid:
            errors.append(
                f"independence_groups: source {sid!r} declares group {declared_gid!r} "
                f"but is listed in group {assigned_groups[0]!r}"
            )

    _parse_iso_utc(doc["assembled_at"], "assembled_at", errors)


def _validate_experiment_spec_semantics(doc: Mapping[str, Any], errors: list[str]) -> None:
    _check_unique_ids(doc["controls"], "control_id", "controls", errors)
    _check_unique_ids(doc["metrics"], "metric_id", "metrics", errors)
    if not any(bool(m.get("primary")) for m in doc["metrics"]):
        errors.append("metrics: at least one metric must have primary=true")


def _validate_execution_receipt_semantics(doc: Mapping[str, Any], errors: list[str]) -> None:
    started = _parse_iso_utc(doc["started_at"], "started_at", errors)
    finished = _parse_iso_utc(doc["finished_at"], "finished_at", errors)
    if started is not None and finished is not None and finished < started:
        errors.append("finished_at: must be greater than or equal to started_at")


def _validate_critic_report_semantics(doc: Mapping[str, Any], errors: list[str]) -> None:
    _parse_iso_utc(doc["reviewed_at"], "reviewed_at", errors)


def _validate_verification_attestation_semantics(doc: Mapping[str, Any], errors: list[str]) -> None:
    _parse_iso_utc(doc["verified_at"], "verified_at", errors)
    _parse_iso_utc(doc["revocation_check"]["checked_at"], "revocation_check.checked_at", errors)


def _validate_knowledge_write_proposal_semantics(doc: Mapping[str, Any], errors: list[str]) -> None:
    cand = doc["assertion_candidate"]
    _parse_iso_utc(cand["valid_time"], "assertion_candidate.valid_time", errors)
    _parse_iso_utc(cand["observed_time"], "assertion_candidate.observed_time", errors)
    _parse_iso_utc(doc["created_at"], "created_at", errors)


def _validate_promotion_request_semantics(doc: Mapping[str, Any], errors: list[str]) -> None:
    if doc["candidate_digest"] == doc["champion_digest"]:
        errors.append("candidate_digest: must differ from champion_digest (no-op promotion forbidden)")
    if doc["rollback_plan"]["champion_backup_sha256"] != doc["champion_digest"]:
        errors.append(
            "rollback_plan.champion_backup_sha256: must match champion_digest exactly"
        )
    ev = doc["evaluation_manifest"]
    if ev["candidate_brier"] > ev["champion_brier"]:
        errors.append(
            f"evaluation_manifest.candidate_brier: {ev['candidate_brier']} regresses worse than "
            f"champion_brier {ev['champion_brier']}"
        )
    for domain_name, metrics in sorted(doc["domain_metrics"].items()):
        if metrics["protected"] and metrics["candidate_score"] < metrics["champion_score"]:
            errors.append(
                f"domain_metrics.{domain_name}: protected domain regression "
                f"({metrics['candidate_score']} < {metrics['champion_score']})"
            )
    _parse_iso_utc(doc["independent_approval"]["approved_at"], "independent_approval.approved_at", errors)
    _parse_iso_utc(doc["requested_at"], "requested_at", errors)


_SEMANTIC_VALIDATORS = {
    "factory.w5.research-task": _validate_research_task_semantics,
    "factory.w5.hypothesis-set": _validate_hypothesis_set_semantics,
    "factory.w5.evidence-bundle": _validate_evidence_bundle_semantics,
    "factory.w5.experiment-spec": _validate_experiment_spec_semantics,
    "factory.w5.execution-receipt": _validate_execution_receipt_semantics,
    "factory.w5.critic-report": _validate_critic_report_semantics,
    "factory.w5.verification-attestation": _validate_verification_attestation_semantics,
    "factory.w5.knowledge-write-proposal": _validate_knowledge_write_proposal_semantics,
    "factory.w5.promotion-request": _validate_promotion_request_semantics,
}


def validate_w5_contract(document: object) -> list[str]:
    """Validate a W5 contract against its Draft 2020-12 JSON Schema and semantic invariants.

    Returns a list of error strings (empty list means valid). Fail-closed on unknown
    contract names, invalid types, schema errors, and cross-field invariant violations.
    """
    if not isinstance(document, Mapping):
        return ["<root>: W5 contract must be a JSON object"]
    contract_name = document.get("contract")
    if not isinstance(contract_name, str) or contract_name not in CONTRACT_TO_SCHEMA_FILE:
        return [f"contract: unknown or missing W5 contract identifier {contract_name!r}"]

    schema_path = W5_SCHEMA_DIR / CONTRACT_TO_SCHEMA_FILE[contract_name]
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = [
        f"{'.'.join(str(part) for part in err.absolute_path) or '<root>'}: {err.message}"
        for err in sorted(validator.iter_errors(dict(document)), key=lambda e: list(map(str, e.absolute_path)))
    ]
    if errors:
        return errors

    _SEMANTIC_VALIDATORS[contract_name](document, errors)
    return errors


def require_valid_w5_contract(document: object) -> str:
    """Fail-closed helper returning canonical SHA-256 digest if valid or raising W5ContractValidationError."""
    errors = validate_w5_contract(document)
    if errors:
        raise W5ContractValidationError("; ".join(errors))
    assert isinstance(document, Mapping)
    return canonical_contract_digest(document)
