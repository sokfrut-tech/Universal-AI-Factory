"""Pure, offline validation for Factory Verifier Run Manifest v1.

A successful result means only DECLARED_ONLY context consistency. This module
cannot authenticate a runner, prove process isolation, fetch remote evidence,
or attest that a declared digest matches remote bytes.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Mapping
from urllib.parse import unquote, urlsplit

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "SCHEMA" / "verifier_run_manifest.schema.json"


def _load_schema(root: Path) -> dict:
    schema_path = root / "SCHEMA" / "verifier_run_manifest.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return schema


def _validate_evidence_uri(uri_value: str, repository: str,
                           allowed_hosts: set[str], label: str) -> list[str]:
    errors: list[str] = []
    try:
        uri = urlsplit(uri_value)
        host = (uri.hostname or "").lower()
        port = uri.port
    except ValueError:
        return [f"{label}: malformed evidence URI"]

    if (uri.scheme != "https" or not host or host not in allowed_hosts
            or port not in (None, 443) or uri.username is not None
            or uri.password is not None):
        return [f"{label}: evidence URI host, scheme, port or credentials are not trusted"]
    # Query/fragment values can carry credentials or mutable/signed identities.
    # Reject even empty delimiters for canonical evidence references.
    if "?" in uri_value or "#" in uri_value:
        errors.append(f"{label}: evidence URI query strings and fragments are forbidden")

    decoded_path = uri.path
    for _ in range(4):
        next_path = unquote(decoded_path)
        if next_path == decoded_path:
            break
        decoded_path = next_path
    if "%" in decoded_path or "\\" in decoded_path:
        errors.append(f"{label}: evidence URI contains residual encoding or backslashes")
    if any(segment in {".", ".."} for segment in decoded_path.split("/")):
        errors.append(f"{label}: evidence URI contains dot path segments")
    if host == "github.com":
        expected_prefix = "/" + repository + "/"
        if not decoded_path.startswith(expected_prefix):
            errors.append(f"{label}: GitHub evidence path does not match expected repository")
    return errors


def _parse_aware_datetime(value: str, label: str, errors: list[str]):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        errors.append(f"{label}: invalid date-time")
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        errors.append(f"{label}: date-time must include a timezone")
        return None
    return parsed


def validate_verifier_run_manifest(
    manifest: object,
    *,
    expected_task_id: str,
    expected_project_id: str,
    expected_repository: str,
    expected_base_commit: str,
    expected_tested_commit: str,
    expected_source_tree_sha256: str,
    expected_profile_id: str,
    expected_executor_principal_id: str,
    expected_executor_trust_domain_id: str,
    expected_verifier_principal_id: str,
    expected_verifier_trust_domain_id: str,
    expected_artifact_digests: Mapping[str, str],
    required_check_ids: set[str],
    allowed_evidence_hosts: set[str],
    seen_run_ids: set[str] | None = None,
    seen_nonces: set[str] | None = None,
    root: Path = ROOT,
) -> list[str]:
    """Return contract/context errors; [] means DECLARED_ONLY, never authenticated.

    All expected values and replay sets must come from trusted coordinator state,
    not from the manifest being checked. No network access or side effects occur.
    """
    try:
        schema = _load_schema(root)
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, SchemaError) as exc:
        return [f"verifier run manifest schema unavailable or invalid: {exc}"]

    errors = [
        f"schema:{'.'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}"
        for error in sorted(
            validator.iter_errors(manifest),
            key=lambda item: tuple(str(part) for part in item.absolute_path),
        )
    ]
    if errors:
        return errors
    if not isinstance(manifest, dict):
        return ["manifest must be an object"]

    expected_values = {
        "task_id": expected_task_id,
        "project_id": expected_project_id,
        "repository": expected_repository,
        "base_commit": expected_base_commit,
        "tested_commit": expected_tested_commit,
        "source_tree_sha256": expected_source_tree_sha256,
        "profile_id": expected_profile_id,
    }
    for field, expected in expected_values.items():
        if manifest.get(field) != expected:
            errors.append(f"{field} does not match trusted coordinator context")

    executor = manifest["executor"]
    verifier = manifest["verifier"]
    declared_identities = {
        "executor.principal_id": (executor["principal_id"], expected_executor_principal_id),
        "executor.trust_domain_id": (executor["trust_domain_id"], expected_executor_trust_domain_id),
        "verifier.principal_id": (verifier["principal_id"], expected_verifier_principal_id),
        "verifier.trust_domain_id": (verifier["trust_domain_id"], expected_verifier_trust_domain_id),
    }
    for field, (declared, expected) in declared_identities.items():
        if declared != expected:
            errors.append(f"{field} does not match trusted coordinator context")
    if executor["principal_id"] == verifier["principal_id"]:
        errors.append("executor and verifier principal IDs must be distinct")
    if executor["trust_domain_id"] == verifier["trust_domain_id"]:
        errors.append("executor and verifier trust-domain IDs must be distinct")

    run_id = manifest["run_id"]
    nonce = manifest["nonce"]
    if seen_run_ids is not None and run_id in seen_run_ids:
        errors.append("run_id has already been used")
    if seen_nonces is not None and nonce in seen_nonces:
        errors.append("nonce has already been used")

    checks = manifest["checks"]
    check_ids = [item["check_id"] for item in checks]
    if len(check_ids) != len(set(check_ids)):
        errors.append("checks contain duplicate check_id values")
    actual_checks = set(check_ids)
    missing_checks = required_check_ids - actual_checks
    unexpected_checks = actual_checks - required_check_ids
    if missing_checks:
        errors.append("missing required check IDs: " + ", ".join(sorted(missing_checks)))
    if unexpected_checks:
        errors.append("unexpected check IDs: " + ", ".join(sorted(unexpected_checks)))

    allowed_hosts = {host.lower() for host in allowed_evidence_hosts}
    for check_index, check in enumerate(checks):
        started = _parse_aware_datetime(
            check["started_at"], f"checks[{check_index}].started_at", errors
        )
        completed = _parse_aware_datetime(
            check["completed_at"], f"checks[{check_index}].completed_at", errors
        )
        if started is not None and completed is not None and completed < started:
            errors.append(f"checks[{check_index}]: completed_at precedes started_at")
        for evidence_index, evidence in enumerate(check["evidence"]):
            label = f"checks[{check_index}].evidence[{evidence_index}]"
            errors.extend(_validate_evidence_uri(
                evidence["uri"], expected_repository, allowed_hosts, label
            ))

    artifacts = manifest["artifacts"]
    artifact_ids = [item["artifact_id"] for item in artifacts]
    if len(artifact_ids) != len(set(artifact_ids)):
        errors.append("artifacts contain duplicate artifact_id values")
    expected_artifacts = dict(expected_artifact_digests)
    actual_artifacts = {item["artifact_id"]: item["sha256"].lower() for item in artifacts}
    if set(actual_artifacts) != set(expected_artifacts):
        errors.append("artifact IDs do not match trusted coordinator context")
    for artifact_id, expected_digest in expected_artifacts.items():
        actual_digest = actual_artifacts.get(artifact_id)
        if actual_digest is not None and actual_digest != expected_digest.lower():
            errors.append(f"artifact {artifact_id!r} SHA-256 does not match trusted coordinator context")

    return errors
