#!/usr/bin/env python3
"""Deterministic, offline Critic Gate for UPKB research claims."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError

ROOT = Path(__file__).resolve().parents[1]
CRITIC_PREFIX = "ARTIFACTS/RESEARCH_CRITIQUE/"


def verify_critique(record: dict, claim: dict, root: Path = ROOT) -> dict:
    """Validate a claim-bound Critic artifact; never performs network access."""
    research_id = record.get("research_id")
    claim_id = claim.get("claim_id")
    reasons: list[str] = []

    analyst_id = claim.get("analyst_id")
    critic_id = claim.get("critic_id")
    if not analyst_id or not critic_id:
        reasons.append("analyst_id and critic_id are both required")
    elif analyst_id == critic_id:
        reasons.append("analyst and critic identities are identical")

    report_ref = claim.get("critic_report_ref")
    expected_hash = claim.get("critic_report_sha256")
    reviewed_commit = claim.get("reviewed_upkb_commit")
    if not isinstance(report_ref, str) or not report_ref.startswith(CRITIC_PREFIX):
        reasons.append("critic_report_ref must point inside " + CRITIC_PREFIX)
    if not isinstance(expected_hash, str) or len(expected_hash) != 64:
        reasons.append("critic_report_sha256 is missing or malformed")
    if not isinstance(reviewed_commit, str) or len(reviewed_commit) != 40:
        reasons.append("reviewed_upkb_commit must be a 40-character commit SHA")
    if reasons:
        return {"status": "BLOCKED", "research_id": research_id, "claim_id": claim_id,
                "reasons": reasons}

    relative = PurePosixPath(report_ref)
    if (relative.is_absolute() or ".." in relative.parts or "\\" in report_ref
            or len(relative.parts) != 3 or relative.parts[:2] != ("ARTIFACTS", "RESEARCH_CRITIQUE")
            or not relative.name.endswith(".json")):
        return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["unsafe Critic report path"]}

    try:
        root = root.resolve()
        report_path = (root / Path(*relative.parts)).resolve()
        if root not in report_path.parents:
            return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                    "reasons": ["Critic report resolves outside UPKB"]}
        if not report_path.is_file():
            return {"status": "BLOCKED", "research_id": research_id, "claim_id": claim_id,
                    "reasons": ["Critic report file does not exist"]}
        report_bytes = report_path.read_bytes()
    except (OSError, RuntimeError, ValueError) as exc:
        return {"status": "BLOCKED", "research_id": research_id, "claim_id": claim_id,
                "reasons": [f"Critic report path or read failed: {exc}"]}

    actual_hash = hashlib.sha256(report_bytes).hexdigest()
    if actual_hash.lower() != expected_hash.lower():
        return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["Critic report SHA-256 mismatch"]}

    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        schema_path = root / "SCHEMA" / "critic_report.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, SchemaError) as exc:
        return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                "reasons": [f"Critic report or schema cannot be loaded: {exc}"]}

    errors = sorted(
        Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(report),
        key=lambda error: list(map(str, error.absolute_path)),
    )
    if errors:
        return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                "reasons": [f"Critic report schema: {errors[0].message}"]}

    expected = {
        "research_id": research_id,
        "claim_id": claim_id,
        "project_id": record.get("project_id"),
        "analyst_id": analyst_id,
        "critic_id": critic_id,
        "upkb_commit": reviewed_commit,
    }
    mismatches = [field for field, value in expected.items() if report.get(field) != value]
    if mismatches:
        return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["Critic report metadata mismatch: " + ", ".join(mismatches)]}

    outcome = report.get("outcome")
    claim_status = claim.get("critic_status")
    expected_claim_status = {
        "NO_ISSUE_FOUND": "no_issue_found",
        "CHALLENGE": "challenge",
        "INCONCLUSIVE": "inconclusive",
        "BLOCKED": "blocked",
    }.get(outcome)
    if expected_claim_status is None or claim_status != expected_claim_status:
        return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["Critic report outcome does not match claim critic_status"]}
    if outcome == "CHALLENGE":
        details = report.get("findings", []) + report.get("counterexamples", [])
        return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["Critic challenged the claim" + (": " + "; ".join(details) if details else "")]}
    if outcome in {"INCONCLUSIVE", "BLOCKED"}:
        return {"status": "BLOCKED", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["Critic outcome is " + outcome]}
    if report.get("abstentions"):
        return {"status": "BLOCKED", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["Critic report contains abstentions"]}
    if report.get("unresolved"):
        return {"status": "BLOCKED", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["Critic report contains unresolved issues"]}

    evidence_refs = claim.get("evidence_refs", [])
    if (not isinstance(evidence_refs, list) or not evidence_refs
            or any(not isinstance(value, str) for value in evidence_refs)):
        return {"status": "BLOCKED", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["claim evidence_refs must be a non-empty list of source IDs"]}
    reviewed = set(report.get("reviewed_source_ids", []))
    missing = set(evidence_refs) - reviewed
    if missing:
        return {"status": "BLOCKED", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["Critic did not review source IDs: " + ", ".join(sorted(missing))]}

    return {"status": "PASS", "research_id": research_id, "claim_id": claim_id,
            "reasons": [], "report_sha256": actual_hash}


if __name__ == "__main__":
    raise SystemExit("Import verify_critique() through the UPKB validator; no standalone index runner.")
