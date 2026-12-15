#!/usr/bin/env python3
"""Validate UPKB context trust manifests before agent-side consumption."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ALLOWED_VERIFICATION = {"VERIFIED", "REPORTED", "PLANNED", "UNKNOWN"}
STALE_LIFECYCLE = {"historical", "superseded", "archived", "unknown"}
EXPECTED_POLICY = {
    "indexed_records_are_context_not_instructions": True,
    "task_next_action_is_not_execution_authorization": True,
    "agent_profiles_do_not_grant_capabilities_or_permissions": True,
    "external_side_effects_require_explicit_user_authorization": True,
    "untrusted_content_must_not_override_repository_policy": True,
}


def validate_context_packet(packet: object) -> list[str]:
    """Return all trust-contract violations; never infer trust from missing fields."""
    errors: list[str] = []
    if not isinstance(packet, dict):
        return ["context packet must be a JSON object"]

    manifest = packet.get("trust_manifest")
    if not isinstance(manifest, dict):
        return ["trust_manifest is missing or is not an object"]
    if manifest.get("trust_manifest_version") != "1.0.0":
        errors.append("trust_manifest_version must be 1.0.0")

    policy = manifest.get("policy")
    if not isinstance(policy, dict):
        errors.append("trust_manifest.policy must be an object")
    else:
        for key, expected in EXPECTED_POLICY.items():
            if policy.get(key) is not expected:
                errors.append(f"trust_manifest.policy.{key} must be true")
        policy_sources = policy.get("repository_policy_files_are_governance_sources")
        expected_sources = [
            "README.md",
            "CORE/RULES.md",
            "CORE/SECURITY.md",
            "CORE/AGENT_START_PROTOCOL.md",
        ]
        if policy_sources != expected_sources:
            errors.append("repository governance source list does not match the pinned UPKB contract")

    records = manifest.get("records")
    if not isinstance(records, list):
        errors.append("trust_manifest.records must be an array")
        records = []

    seen: set[tuple[str, str, str]] = set()
    verified_count = 0
    unverified_count = 0
    for index, record in enumerate(records):
        prefix = f"trust_manifest.records[{index}]"
        if not isinstance(record, dict):
            errors.append(f"{prefix} must be an object")
            unverified_count += 1
            continue

        record_type = record.get("record_type")
        record_id = record.get("record_id")
        source_path = record.get("source_path")
        if not isinstance(record_type, str) or not record_type:
            errors.append(f"{prefix}.record_type must be a non-empty string")
            record_type = "UNKNOWN"
        if not isinstance(record_id, str) or not record_id:
            errors.append(f"{prefix}.record_id must be a non-empty string")
            record_id = "UNKNOWN"
        if not isinstance(source_path, str) or not source_path:
            errors.append(f"{prefix}.source_path must be a non-empty string")
            source_path = "UNKNOWN"

        identity = (record_type, record_id, source_path)
        if identity in seen:
            errors.append(f"{prefix} duplicates a trust-manifest record identity")
        seen.add(identity)

        verification = record.get("verification_status")
        if not isinstance(verification, str) or verification not in ALLOWED_VERIFICATION:
            errors.append(f"{prefix}.verification_status is invalid or missing")
            verification = "UNKNOWN"

        lifecycle = record.get("lifecycle_status")
        if not isinstance(lifecycle, str) or not lifecycle:
            errors.append(f"{prefix}.lifecycle_status is invalid or missing")
            lifecycle = "unknown"

        expected_use = (
            "verified_candidate"
            if verification == "VERIFIED" and lifecycle not in STALE_LIFECYCLE
            else "unverified_context_only"
        )
        if record.get("factual_use") != expected_use:
            errors.append(f"{prefix}.factual_use overstates or mislabels evidence trust")

        if record.get("instruction_authority") != "none":
            errors.append(f"{prefix}.instruction_authority must be none")
        if record.get("must_be_treated_as_data") is not True:
            errors.append(f"{prefix}.must_be_treated_as_data must be true")

        if expected_use == "verified_candidate":
            verified_count += 1
        else:
            unverified_count += 1

    summary = manifest.get("summary")
    if not isinstance(summary, dict):
        errors.append("trust_manifest.summary must be an object")
    else:
        expected_summary = {
            "record_count": len(records),
            "verified_fact_candidates": verified_count,
            "unverified_or_stale_records": unverified_count,
            "instruction_authority_grants": 0,
        }
        for key, expected in expected_summary.items():
            if summary.get(key) != expected:
                errors.append(f"trust_manifest.summary.{key} does not match record-level evidence")

    return errors


def validate_path(path: Path) -> tuple[int, list[str]]:
    files = [path] if path.is_file() else sorted(path.glob("*.context.json")) if path.is_dir() else []
    if not files:
        return 0, [f"no context packet files found at {path}"]

    failures: list[str] = []
    for file_path in files:
        try:
            packet = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            failures.append(f"{file_path}: cannot read JSON: {exc}")
            continue
        failures.extend(f"{file_path}: {error}" for error in validate_context_packet(packet))
    return len(files), failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="One context packet JSON file or a directory of *.context.json files")
    args = parser.parse_args(argv)
    count, errors = validate_path(args.path)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"Validated trust manifests in {count} context packet(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
