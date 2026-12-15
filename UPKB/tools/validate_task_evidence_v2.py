"""Pure Task Evidence v2 validation with trusted independent-verifier binding.

No network, artifact downloads, command execution, provider calls or ledger
writes occur here. Expected external-verification fields must be supplied by
a trusted coordinator from fresh API evidence and a separately computed hash.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator, FormatChecker, SchemaError
import importlib.util

ROOT = Path(__file__).resolve().parents[1]
_V1_VALIDATOR_PATH = ROOT / "tools" / "validate_task_evidence.py"
_V1_SPEC = importlib.util.spec_from_file_location(
    "upkb_validate_task_evidence_v1_for_v2", _V1_VALIDATOR_PATH
)
if _V1_SPEC is None or _V1_SPEC.loader is None:
    raise RuntimeError("Task Evidence v1 validator module is unavailable")
_V1_MODULE = importlib.util.module_from_spec(_V1_SPEC)
_V1_SPEC.loader.exec_module(_V1_MODULE)
validate_task_evidence = getattr(_V1_MODULE, "validate_task_evidence", None)
if not callable(validate_task_evidence):
    raise RuntimeError("Task Evidence v1 validator entry point is unavailable")
SCHEMA_PATH = ROOT / "SCHEMA" / "task_verification_evidence_v2.schema.json"
HEX40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
EXPECTED_EXTERNAL_FIELDS = {
    "source_run_id",
    "observer_run_id",
    "source_job_id",
    "collector_job_id",
    "verifier_job_id",
    "source_commit_sha",
    "checked_out_commit_sha",
    "base_commit_sha",
    "required_source_job",
    "source_runner_id",
    "collector_runner_id",
    "verifier_runner_id",
    "report_sha256",
    "report_uri",
}


def _positive_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _load_schema(schema_path: Path = SCHEMA_PATH) -> dict[str, Any]:
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return schema


def validate_task_evidence_v2(
    record: object,
    *,
    expected_task_id: str,
    expected_project_id: str,
    expected_repository: str,
    expected_base_commit: str,
    expected_tested_commit: str,
    expected_profile_id: str,
    required_check_ids: set[str],
    allowed_evidence_hosts: set[str],
    expected_independent_verification: Mapping[str, Any] | None,
    schema_path: Path = SCHEMA_PATH,
) -> list[str]:
    """Validate v2 payload against schema, task context and trusted API context.

    expected_independent_verification must be built by the coordinator from
    fresh GitHub API responses and a SHA-256 computed over downloaded verifier
    report bytes. Values must never be copied from record.
    """
    try:
        schema = _load_schema(schema_path)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, SchemaError) as exc:
        return [f"verification v2 schema unavailable or invalid: {exc}"]

    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = [
        f"schema:{'.'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}"
        for error in sorted(
            validator.iter_errors(record),
            key=lambda item: tuple(str(part) for part in item.absolute_path),
        )
    ]
    if errors:
        return errors
    if not isinstance(record, dict):
        return ["record must be an object"]
    if expected_independent_verification is None:
        return ["trusted independent-verification context is required"]
    if not isinstance(expected_independent_verification, Mapping):
        return ["trusted independent-verification context must be a mapping"]
    missing_context = EXPECTED_EXTERNAL_FIELDS - set(expected_independent_verification)
    extra_context = set(expected_independent_verification) - EXPECTED_EXTERNAL_FIELDS
    if missing_context or extra_context:
        parts = []
        if missing_context:
            parts.append("missing fields: " + ", ".join(sorted(missing_context)))
        if extra_context:
            parts.append("unexpected fields: " + ", ".join(sorted(extra_context)))
        return ["trusted independent-verification context " + "; ".join(parts)]

    context = dict(expected_independent_verification)
    for field in ("source_run_id", "observer_run_id", "source_job_id",
                  "collector_job_id", "verifier_job_id", "source_runner_id",
                  "collector_runner_id", "verifier_runner_id"):
        if not _positive_id(context[field]):
            return [f"trusted independent-verification context has invalid {field}"]
    if context["source_run_id"] == context["observer_run_id"]:
        return ["source and observer run IDs must be distinct"]
    job_ids = (
        context["source_job_id"],
        context["collector_job_id"],
        context["verifier_job_id"],
    )
    if len(set(job_ids)) != 3:
        return ["source, collector and verifier job IDs must be pairwise distinct"]
    runner_ids = (
        context["source_runner_id"],
        context["collector_runner_id"],
        context["verifier_runner_id"],
    )
    if len(set(runner_ids)) != 3:
        return ["trusted source, collector and verifier runner IDs must be pairwise distinct"]
    for field in ("source_commit_sha", "checked_out_commit_sha", "base_commit_sha"):
        if not isinstance(context[field], str) or not HEX40_RE.fullmatch(context[field]):
            return [f"trusted independent-verification context has invalid {field}"]
    if context["checked_out_commit_sha"].lower() != expected_tested_commit.lower():
        return ["trusted verifier checkout SHA does not match expected tested commit"]
    if context["base_commit_sha"].lower() != expected_base_commit.lower():
        return ["trusted verifier base SHA does not match expected base commit"]
    if not isinstance(context["required_source_job"], str) or not context["required_source_job"]:
        return ["trusted independent-verification required_source_job is invalid"]
    if not isinstance(context["report_sha256"], str) or not HEX64_RE.fullmatch(context["report_sha256"]):
        return ["trusted verifier report SHA-256 is missing or malformed"]
    if not isinstance(context["report_uri"], str):
        return ["trusted verifier report URI is missing"]
    try:
        parsed_uri = urlsplit(context["report_uri"])
        uri_port = parsed_uri.port
    except ValueError:
        return ["trusted verifier report URI is malformed"]
    expected_uri = (
        f"https://github.com/{expected_repository}/actions/runs/"
        f"{context['observer_run_id']}"
    )
    if (
        context["report_uri"] != expected_uri
        or parsed_uri.scheme != "https"
        or parsed_uri.hostname != "github.com"
        or uri_port not in (None, 443)
        or parsed_uri.username is not None
        or parsed_uri.password is not None
        or parsed_uri.query
        or parsed_uri.fragment
    ):
        return ["trusted verifier report URI is not the canonical repository run URL"]

    # Reuse v1 common task/repository/commit/profile/check semantics without
    # weakening its schema: validate a copy projected to the v1 common shape.
    v1_projection = {
        key: value for key, value in record.items()
        if key != "independent_verification"
    }
    v1_projection["contract_version"] = 1
    common_errors = validate_task_evidence(
        v1_projection,
        expected_task_id=expected_task_id,
        expected_project_id=expected_project_id,
        expected_repository=expected_repository,
        expected_base_commit=expected_base_commit,
        expected_tested_commit=expected_tested_commit,
        expected_profile_id=expected_profile_id,
        required_check_ids=required_check_ids,
        allowed_evidence_hosts=allowed_evidence_hosts,
    )
    if common_errors:
        return common_errors

    independent = record["independent_verification"]
    result = independent["result"]
    result_expected = {
        "repository": expected_repository,
        "source_run_id": context["source_run_id"],
        "observer_run_id": context["observer_run_id"],
        "source_commit_sha": context["source_commit_sha"],
        "checked_out_commit_sha": context["checked_out_commit_sha"],
        "base_commit_sha": context["base_commit_sha"],
        "required_source_job": context["required_source_job"],
    }
    for field, expected in result_expected.items():
        if result.get(field) != expected:
            errors.append(f"independent_verification.result.{field} does not match trusted context")

    separation = result["runner_separation"]
    runner_expected = {
        "source_job_id": context["source_job_id"],
        "collector_job_id": context["collector_job_id"],
        "verifier_job_id": context["verifier_job_id"],
        "source_runner_id": context["source_runner_id"],
        "collector_runner_id": context["collector_runner_id"],
        "verifier_runner_id": context["verifier_runner_id"],
        "distinct_platform_runner_ids": True,
    }
    for field, expected in runner_expected.items():
        if separation.get(field) != expected:
            errors.append(f"independent_verification.result.runner_separation.{field} does not match trusted context")

    evidence = independent["evidence"]
    if evidence.get("uri") != context["report_uri"]:
        errors.append("independent verifier report URI does not match trusted context")
    if evidence.get("sha256") != context["report_sha256"]:
        errors.append("independent verifier report SHA-256 does not match trusted digest")
    if errors:
        return errors
    return []
