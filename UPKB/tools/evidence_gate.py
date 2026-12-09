#!/usr/bin/env python3
"""Deterministic, offline Evidence Gate for UPKB research records.

The gate checks structure, cross-references, report bytes and report-to-claim
consistency. It cannot cryptographically authenticate an agent's identity.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError
from critic_gate import verify_critique

ROOT = Path(__file__).resolve().parents[1]
REPORT_SCHEMA_PATH = ROOT / "SCHEMA" / "verification_report.schema.json"
REPORT_PREFIX = "ARTIFACTS/RESEARCH_VERIFICATION/"


def _load_report_schema(root: Path = ROOT):
    schema_path = root / "SCHEMA" / "verification_report.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return schema


def verify_claim(record: dict, claim: dict, root: Path = ROOT) -> dict:
    """Return PASS/BLOCKED/FAIL with reasons; never performs network access."""
    reasons: list[str] = []
    research_id = record.get("research_id")
    claim_id = claim.get("claim_id")
    evidence_refs = claim.get("evidence_refs", [])
    sources = record.get("sources", [])
    source_ids = {
        item.get("source_id") for item in sources
        if isinstance(item, dict) and isinstance(item.get("source_id"), str)
    }

    critique = verify_critique(record, claim, root)
    if critique.get("status") != "PASS":
        return {"status": critique.get("status", "BLOCKED"), "research_id": research_id,
                "claim_id": claim_id,
                "reasons": ["Critic Gate " + critique.get("status", "BLOCKED") + ": "
                            + "; ".join(critique.get("reasons", []))]}
    verifier_status = claim.get("verifier_status")
    if verifier_status not in {"independent_pass", "failed"}:
        return {"status": "BLOCKED", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["claim has no completed independent verifier result"]}
    if not isinstance(evidence_refs, list) or not evidence_refs:
        reasons.append("claim has no evidence_refs")
    elif set(evidence_refs) - source_ids:
        reasons.append("claim references unknown source IDs")
    analyst_id = claim.get("analyst_id")
    verifier_id = claim.get("verifier_id")
    critic_id = claim.get("critic_id")
    if not analyst_id or not verifier_id or not critic_id:
        reasons.append("analyst_id, critic_id and verifier_id are all required to assess separation")
    elif (analyst_id == critic_id or analyst_id == verifier_id or critic_id == verifier_id):
        reasons.append("analyst, critic and verifier identities must all be distinct")

    report_ref = claim.get("verification_report_ref")
    expected_hash = claim.get("verification_report_sha256")
    if not isinstance(report_ref, str) or not report_ref.startswith(REPORT_PREFIX):
        reasons.append("verification_report_ref must point inside " + REPORT_PREFIX)
    if not isinstance(expected_hash, str) or len(expected_hash) != 64:
        reasons.append("verification_report_sha256 is missing or malformed")

    if reasons:
        return {"status": "BLOCKED", "research_id": research_id, "claim_id": claim_id, "reasons": reasons}

    relative = PurePosixPath(report_ref)
    if (relative.is_absolute() or ".." in relative.parts or "\\" in report_ref
            or len(relative.parts) != 3
            or relative.parts[:2] != ("ARTIFACTS", "RESEARCH_VERIFICATION")
            or not relative.name.endswith(".json")):
        return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["unsafe verification report path"]}
    try:
        root = root.resolve()
        report_path = (root / Path(*relative.parts)).resolve()
        if root not in report_path.parents:
            return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                    "reasons": ["verification report resolves outside UPKB"]}
        if not report_path.is_file():
            return {"status": "BLOCKED", "research_id": research_id, "claim_id": claim_id,
                    "reasons": ["verification report file does not exist"]}
        report_bytes = report_path.read_bytes()
    except (OSError, RuntimeError, ValueError) as exc:
        return {"status": "BLOCKED", "research_id": research_id, "claim_id": claim_id,
                "reasons": [f"verification report path or read failed: {exc}"]}

    actual_hash = hashlib.sha256(report_bytes).hexdigest()
    if actual_hash.lower() != expected_hash.lower():
        return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["verification report SHA-256 mismatch"]}
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        schema = _load_report_schema(root)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, SchemaError) as exc:
        return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                "reasons": [f"verification report cannot be loaded: {exc}"]}

    errors = sorted(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(report),
                    key=lambda error: list(map(str, error.absolute_path)))
    if errors:
        return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                "reasons": [f"verification report schema: {errors[0].message}"]}

    expected = {
        "research_id": research_id,
        "claim_id": claim_id,
        "project_id": record.get("project_id"),
        "analyst_id": analyst_id,
        "verifier_id": verifier_id,
        "upkb_commit": claim.get("reviewed_upkb_commit"),
    }
    mismatches = [field for field, value in expected.items() if report.get(field) != value]
    if mismatches:
        return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["verification report metadata mismatch: " + ", ".join(mismatches)]}
    outcome = report.get("outcome")
    execution_status = report.get("execution_status")
    reviewed = set(report.get("reviewed_source_ids", []))
    missing = set(evidence_refs) - reviewed
    if missing:
        return {"status": "BLOCKED", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["verification report did not review source IDs: " + ", ".join(sorted(missing))]}
    if execution_status != "completed" or outcome not in {"PASS", "FAIL"}:
        return {"status": "BLOCKED", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["verification report is blocked or did not complete successfully"]}

    expected_outcome = "FAIL" if verifier_status == "failed" else "PASS"
    if outcome != expected_outcome:
        return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["claim verifier_status does not match the completed verifier report outcome"]}
    if outcome == "FAIL":
        return {"status": "FAIL", "research_id": research_id, "claim_id": claim_id,
                "reasons": ["independent verifier completed and rejected the claim"]}

    return {"status": "PASS", "research_id": research_id, "claim_id": claim_id,
            "reasons": [], "report_sha256": actual_hash}


def aggregate_status(statuses: list[str]) -> str:
    """Aggregate required gate results without allowing a block to hide a failure."""
    required = [status for status in statuses if status != "NOT_REQUESTED"]
    if not required:
        return "NOT_REQUESTED"
    if "FAIL" in required:
        return "FAIL"
    if "BLOCKED" in required:
        return "BLOCKED"
    if all(status == "PASS" for status in required):
        return "PASS"
    return "BLOCKED"


def evaluate_research_record(record: dict, root: Path = ROOT) -> dict:
    claims = record.get("claims", [])
    lifecycle_verified = record.get("lifecycle_status") == "VERIFIED"
    terminal_critic = {"challenge", "inconclusive", "blocked"}
    requested = [
        claim for claim in claims if isinstance(claim, dict) and (
            claim.get("verifier_status") in {"independent_pass", "failed", "blocked"}
            or claim.get("critic_status") in terminal_critic
            or lifecycle_verified
        )
    ]
    if not requested and not lifecycle_verified:
        return {"status": "NOT_REQUESTED", "research_id": record.get("research_id"), "claims": []}
    results = [verify_claim(record, claim, root) for claim in requested]
    if lifecycle_verified and record.get("verification_status") != "VERIFIED":
        results.append({"status": "BLOCKED", "claim_id": None,
                        "reasons": ["VERIFIED lifecycle requires top-level verification_status VERIFIED"]})
    if lifecycle_verified and not claims:
        results.append({"status": "BLOCKED", "claim_id": None,
                        "reasons": ["VERIFIED lifecycle requires at least one claim"]})
    status = aggregate_status([item["status"] for item in results])
    return {"status": status, "research_id": record.get("research_id"), "claims": results}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="UPKB root directory")
    args = parser.parse_args()
    index_path = args.root / "INDEX" / "RESEARCH_INDEX.json"
    try:
        document = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        print(json.dumps({"status": "ERROR", "error": str(exc)}, ensure_ascii=False))
        return 2

    if not isinstance(document, dict) or not isinstance(document.get("records"), list):
        print(json.dumps({
            "status": "ERROR",
            "error": "RESEARCH_INDEX must be an object with a records array",
        }, ensure_ascii=False))
        return 2

    records = document["records"]
    malformed = [i for i, record in enumerate(records) if not isinstance(record, dict)]
    if malformed:
        print(json.dumps({
            "status": "ERROR",
            "error": "RESEARCH_INDEX.records entries must be objects",
            "invalid_record_indices": malformed,
        }, ensure_ascii=False))
        return 2

    try:
        research_schema_path = args.root / "SCHEMA" / "research.schema.json"
        research_schema = json.loads(research_schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(research_schema)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, SchemaError) as exc:
        print(json.dumps({"status": "ERROR", "error": f"research schema cannot be loaded: {exc}"}, ensure_ascii=False))
        return 2

    research_validator = Draft202012Validator(research_schema, format_checker=FormatChecker())
    for i, record in enumerate(records):
        errors = sorted(
            research_validator.iter_errors(record),
            key=lambda error: list(map(str, error.absolute_path)),
        )
        if errors:
            print(json.dumps({
                "status": "ERROR",
                "error": f"RESEARCH_INDEX.records[{i}] failed research schema validation: {errors[0].message}",
            }, ensure_ascii=False))
            return 2

    results = [evaluate_research_record(record, args.root) for record in records]
    failed = [item for item in results if item["status"] == "FAIL"]
    blocked = [item for item in results if item["status"] == "BLOCKED"]
    status = aggregate_status([item["status"] for item in results])
    print(json.dumps({"status": status,
                      "records_checked": len(records),
                      "gated_records": sum(item["status"] != "NOT_REQUESTED" for item in results),
                      "failed_records": failed, "blocked_records": blocked},
                     ensure_ascii=False, indent=2))
    if status == "FAIL":
        return 1
    if status == "BLOCKED":
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
