"""Consume trusted Task Evidence v2 context and append through Task Ledger.

The coordinator does not trust a context JSON merely because it was uploaded.
It fetches the exact artifact from one completed observer run, recomputes its
hash, validates its schema, then rebuilds the context again from the embedded
workflow_run event plus fresh GitHub API data and the original CI artifacts.
Only that recomputed context is passed to the Task Ledger v2 gate.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any, Mapping

from jsonschema import Draft202012Validator, FormatChecker, SchemaError

from .task_ledger import (
    LedgerError,
    LedgerSnapshot,
    VerificationContext,
    VerificationContextV2,
    append_event,
)

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "UPKB" / "tools"
CONTEXT_SCHEMA = ROOT / "UPKB" / "SCHEMA" / "task_evidence_v2_trusted_context.schema.json"
MAX_CONTEXT_BYTES = 2 * 1024 * 1024
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
CONTEXT_JSON_MARKER = "UAI_JSON_LOG_V1"
CONTEXT_JSON_KIND = "context"


class TaskEvidenceV2CoordinatorError(ValueError):
    """Fail-closed error while consuming trusted Task Evidence v2 context."""


@dataclass(frozen=True)
class TrustedTaskEvidenceV2:
    """Verified coordinator output safe to pass to the opt-in Task Ledger gate."""

    verification_context: VerificationContextV2
    independent_verification: Mapping[str, Any]
    observer_run_id: int
    source_run_id: int
    context_job_id: int
    context_job_logs_sha256: str
    context_payload_sha256: str


def _load_repo_tool_module(name: str, filename: str):
    """Load a repository-owned UPKB tool by absolute path, rejecting path aliasing."""
    path = (TOOLS / filename).resolve()
    existing = sys.modules.get(name)
    if existing is not None:
        existing_path = getattr(existing, "__file__", None)
        if existing_path and Path(existing_path).resolve() == path:
            return existing
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise TaskEvidenceV2CoordinatorError(f"trusted tool module {filename!r} is unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        sys.modules.pop(name, None)
        raise TaskEvidenceV2CoordinatorError(
            f"trusted tool module {filename!r} failed to load: {exc}"
        ) from exc
    if Path(getattr(module, "__file__", "")).resolve() != path:
        raise TaskEvidenceV2CoordinatorError(f"trusted tool module {filename!r} path mismatch")
    return module


def _load_context_builder():
    # Load the shared plain-text marker transport before modules that import it.
    _load_repo_tool_module("job_log_transport", "job_log_transport.py")
    _load_repo_tool_module("collect_github_actions_evidence", "collect_github_actions_evidence.py")
    _load_repo_tool_module("verify_github_actions_evidence", "verify_github_actions_evidence.py")
    return _load_repo_tool_module(
        "build_task_evidence_v2_context", "build_task_evidence_v2_context.py"
    )


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TaskEvidenceV2CoordinatorError(f"{label} must be a JSON object")
    return value


def _positive_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _read_bounded_json(raw: bytes, label: str) -> dict[str, Any]:
    if not isinstance(raw, bytes) or len(raw) > MAX_CONTEXT_BYTES:
        raise TaskEvidenceV2CoordinatorError(f"{label} is missing or exceeds size limit")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise TaskEvidenceV2CoordinatorError(f"{label} is not valid UTF-8 JSON") from None
    return _object(value, label)


def _validate_context_schema(report: dict[str, Any]) -> None:
    try:
        schema = json.loads(CONTEXT_SCHEMA.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, SchemaError):
        raise TaskEvidenceV2CoordinatorError(
            "trusted Task Evidence v2 context schema is unavailable or invalid"
        ) from None
    errors = list(
        Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(report)
    )
    if errors:
        details = "; ".join(
            f"{'.'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}"
            for error in errors[:5]
        )
        raise TaskEvidenceV2CoordinatorError("trusted context artifact schema mismatch: " + details)


def _read_context_job_log(
    api: Any,
    job: dict[str, Any],
) -> tuple[dict[str, Any], bytes, str, str]:
    job_id = job.get("id")
    if not _positive_id(job_id):
        raise TaskEvidenceV2CoordinatorError("context job ID is invalid")
    if job.get("status") != "completed" or job.get("conclusion") != "success":
        raise TaskEvidenceV2CoordinatorError("context job has not completed successfully")
    if not hasattr(api, "download_job_logs"):
        raise TaskEvidenceV2CoordinatorError("GitHub API client cannot download Actions job logs")
    transport = _load_repo_tool_module("job_log_transport", "job_log_transport.py")
    try:
        raw_logs = api.download_job_logs(job_id)
        payload, payload_sha, job_logs_sha = transport.extract_payload_from_job_logs(
            raw_logs,
            marker=CONTEXT_JSON_MARKER,
            key=CONTEXT_JSON_KIND,
            max_raw_bytes=MAX_CONTEXT_BYTES,
        )
    except Exception as exc:
        raise TaskEvidenceV2CoordinatorError(
            f"context job log receipt is invalid: {type(exc).__name__}"
        ) from None
    report = _read_bounded_json(payload, "Task Evidence v2 context job-log receipt")
    return report, payload, job_logs_sha, payload_sha


def _stable_context_projection(report: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "contract",
        "contract_version",
        "collection_status",
        "repository",
        "source_run_id",
        "observer_run_id",
        "source_event_payload",
        "trusted_context",
        "independent_verification",
        "collector_job_log",
        "verifier_job_log",
        "collector_report_sha256",
        "event_payload_sha256",
        "trust_limitations",
    )
    return {key: report.get(key) for key in keys}


def _parse_iso_utc(value: Any, label: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise TaskEvidenceV2CoordinatorError(f"{label} must be a timezone-aware ISO-8601 timestamp")
    raw = value.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        raise TaskEvidenceV2CoordinatorError(f"{label} is not a valid ISO-8601 timestamp") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise TaskEvidenceV2CoordinatorError(f"{label} must include an explicit timezone offset")
    return parsed.astimezone(timezone.utc)


def consume_trusted_task_evidence_v2_context(
    api: Any,
    *,
    repository: str,
    observer_run_id: int,
    task_context: VerificationContext,
    required_source_job: str | None = None,
    max_context_age_seconds: float | None = None,
    reference_time: str | None = None,
) -> TrustedTaskEvidenceV2:
    """Rebuild and consume the context receipt emitted into the context job log.

    The stored trusted_context is never trusted directly. It must equal the
    independently rebuilt context derived from its embedded workflow_run event
    plus fresh GitHub API and job-log data.
    """
    if not isinstance(task_context, VerificationContext):
        raise TaskEvidenceV2CoordinatorError("task_context must be a trusted VerificationContext")
    if not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository):
        raise TaskEvidenceV2CoordinatorError("repository must be owner/name")
    if task_context.repository != repository:
        raise TaskEvidenceV2CoordinatorError("task context repository does not match selected repository")
    if not _positive_id(observer_run_id):
        raise TaskEvidenceV2CoordinatorError("observer_run_id must be a positive integer")
    if not hasattr(api, "get_repository"):
        raise TaskEvidenceV2CoordinatorError("GitHub API client cannot confirm default branch")

    repository_metadata = _object(api.get_repository(), "GitHub repository metadata")
    if repository_metadata.get("full_name") != repository:
        raise TaskEvidenceV2CoordinatorError("GitHub repository API returned another repository")
    default_branch = repository_metadata.get("default_branch")
    if not isinstance(default_branch, str) or not default_branch:
        raise TaskEvidenceV2CoordinatorError("GitHub default branch is unavailable")

    observer_run = _object(api.get_run(observer_run_id), "observer workflow run")
    if observer_run.get("id") != observer_run_id:
        raise TaskEvidenceV2CoordinatorError("GitHub API returned another observer run ID")
    if _object(observer_run.get("repository"), "observer repository").get("full_name") != repository:
        raise TaskEvidenceV2CoordinatorError("observer run belongs to another repository")
    if observer_run.get("event") != "workflow_run":
        raise TaskEvidenceV2CoordinatorError("selected observer run is not a workflow_run event")
    if observer_run.get("status") != "completed" or observer_run.get("conclusion") != "success":
        raise TaskEvidenceV2CoordinatorError("observer workflow has not completed successfully")
    if observer_run.get("path") != ".github/workflows/trusted-evidence-collector.yml":
        raise TaskEvidenceV2CoordinatorError("observer run did not use the trusted evidence workflow")
    if observer_run.get("head_branch") != default_branch:
        raise TaskEvidenceV2CoordinatorError("observer workflow did not run from the authoritative default branch")

    if not hasattr(api, "get_jobs") or not hasattr(api, "download_job_logs"):
        raise TaskEvidenceV2CoordinatorError("GitHub API client cannot inspect observer job logs")
    jobs = api.get_jobs(observer_run_id)
    matches = [
        item for item in jobs
        if isinstance(item, dict) and item.get("name") == "context"
    ]
    if len(matches) != 1:
        raise TaskEvidenceV2CoordinatorError("observer run must contain exactly one context job")
    context_job = matches[0]
    report, context_bytes, context_logs_sha256, context_payload_sha256 = _read_context_job_log(
        api, context_job
    )
    _validate_context_schema(report)

    if report.get("repository") != repository:
        raise TaskEvidenceV2CoordinatorError("context job-log receipt repository mismatch")
    if report.get("observer_run_id") != observer_run_id:
        raise TaskEvidenceV2CoordinatorError("context job-log receipt observer run mismatch")
    source_run_id = report.get("source_run_id")
    if not _positive_id(source_run_id) or source_run_id == observer_run_id:
        raise TaskEvidenceV2CoordinatorError("context job-log receipt source run ID is invalid")

    event = _object(report.get("source_event_payload"), "context source event payload")
    event_run = _object(event.get("workflow_run"), "context source workflow run")
    if event_run.get("id") != source_run_id:
        raise TaskEvidenceV2CoordinatorError("embedded event source run ID mismatch")
    if _object(event.get("repository"), "embedded event repository").get("full_name") != repository:
        raise TaskEvidenceV2CoordinatorError("embedded event repository mismatch")
    source_run = _object(api.get_run(source_run_id), "source workflow run")
    if source_run.get("id") != source_run_id:
        raise TaskEvidenceV2CoordinatorError("GitHub API returned another source run ID")
    if _object(source_run.get("repository"), "source run repository").get("full_name") != repository:
        raise TaskEvidenceV2CoordinatorError("source workflow run belongs to another repository")
    workflow_to_required_job = {
        "UPKB validation": "validate",
        "Factory Core & Scientific Center Tests": "core-tests",
    }
    source_workflow_name = source_run.get("name")
    mapped_required_job = workflow_to_required_job.get(source_workflow_name)
    if mapped_required_job is None:
        raise TaskEvidenceV2CoordinatorError("source workflow is not in the reviewed verifier allowlist")
    if required_source_job is not None and required_source_job != mapped_required_job:
        raise TaskEvidenceV2CoordinatorError(
            "requested required source job does not match the authoritative source workflow"
        )
    required_source_job = mapped_required_job

    event_digest = hashlib.sha256(
        json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    if event_digest != report.get("event_payload_sha256"):
        raise TaskEvidenceV2CoordinatorError("embedded event payload digest mismatch")

    builder = _load_context_builder()
    receipt_required_job = report.get("trusted_context", {}).get("required_source_job")
    if receipt_required_job != required_source_job:
        raise TaskEvidenceV2CoordinatorError(
            "context receipt required source job does not match the authoritative workflow/job mapping"
        )
    try:
        recomputed = builder.build_trusted_task_evidence_context(
            api,
            event,
            repository=repository,
            observer_run_id=observer_run_id,
            required_source_job=required_source_job,
        )
    except Exception as exc:
        raise TaskEvidenceV2CoordinatorError(
            f"fresh trusted-context reconstruction failed: {type(exc).__name__}: {exc}"
        ) from None
    if _stable_context_projection(report) != _stable_context_projection(recomputed):
        raise TaskEvidenceV2CoordinatorError(
            "stored context job-log receipt differs from the independently reconstructed GitHub context"
        )

    if max_context_age_seconds is not None:
        if (
            isinstance(max_context_age_seconds, bool)
            or not isinstance(max_context_age_seconds, (int, float))
            or not math.isfinite(max_context_age_seconds)
            or max_context_age_seconds <= 0
        ):
            raise TaskEvidenceV2CoordinatorError("max_context_age_seconds must be a positive finite number")
        ref_dt = (
            _parse_iso_utc(reference_time, "reference_time")
            if reference_time is not None
            else datetime.now(timezone.utc)
        )
        verified_dt = _parse_iso_utc(report.get("verified_at"), "context receipt verified_at")
        age_seconds = (ref_dt - verified_dt).total_seconds()
        if age_seconds > float(max_context_age_seconds):
            raise TaskEvidenceV2CoordinatorError(
                f"trusted context receipt is stale: age {age_seconds:.1f}s exceeds max {float(max_context_age_seconds):.1f}s"
            )
        if -age_seconds > 300.0:
            raise TaskEvidenceV2CoordinatorError(
                "trusted context receipt verified_at is unexpectedly in the future"
            )

    trusted = _object(recomputed.get("trusted_context"), "recomputed trusted context")
    base_sha = trusted.get("base_commit_sha")
    tested_sha = trusted.get("checked_out_commit_sha")
    if task_context.base_commit.lower() != str(base_sha).lower():
        raise TaskEvidenceV2CoordinatorError("task context base commit does not match the live GitHub evidence")
    if task_context.tested_commit.lower() != str(tested_sha).lower():
        raise TaskEvidenceV2CoordinatorError("task context tested commit does not match the live GitHub checkout")

    independent = _object(recomputed.get("independent_verification"), "recomputed independent verification")
    verification_context_v2 = VerificationContextV2(
        task_context=task_context,
        expected_independent_verification=dict(trusted),
    )
    return TrustedTaskEvidenceV2(
        verification_context=verification_context_v2,
        independent_verification=independent,
        observer_run_id=observer_run_id,
        source_run_id=source_run_id,
        context_job_id=context_job["id"],
        context_job_logs_sha256=context_logs_sha256,
        context_payload_sha256=context_payload_sha256,
    )


def append_verified_task_evidence_v2(
    api: Any,
    *,
    repository: str,
    observer_run_id: int,
    task_context: VerificationContext,
    ledger_path: str | Path,
    required_source_job: str | None = None,
    task_id: str,
    actor: str,
    event_type: str,
    payload: Mapping[str, Any],
    expected_head: str,
    event_id: str,
    timestamp: str | None = None,
    max_context_age_seconds: float | None = None,
    reference_time: str | None = None,
) -> LedgerSnapshot:
    """Consume fresh GitHub context, then append through the existing ledger CAS gate."""
    if event_type not in {"task.verification_passed", "task.completed"}:
        raise TaskEvidenceV2CoordinatorError(
            "v2 coordinator adapter only supports verification_passed and completed events"
        )
    trusted = consume_trusted_task_evidence_v2_context(
        api,
        repository=repository,
        observer_run_id=observer_run_id,
        task_context=task_context,
        required_source_job=required_source_job,
        max_context_age_seconds=max_context_age_seconds,
        reference_time=reference_time,
    )
    if event_type == "task.verification_passed":
        supplied = payload.get("independent_verification") if isinstance(payload, Mapping) else None
        if supplied != trusted.independent_verification:
            raise TaskEvidenceV2CoordinatorError(
                "task payload independent_verification does not match the fresh trusted observer result"
            )
    try:
        return append_event(
            ledger_path,
            task_id=task_id,
            actor=actor,
            event_type=event_type,
            payload=payload,
            expected_head=expected_head,
            event_id=event_id,
            timestamp=timestamp,
            verification_context_v2=trusted.verification_context,
            require_v2_evidence=True,
        )
    except LedgerError as exc:
        raise TaskEvidenceV2CoordinatorError(f"Task Ledger v2 gate rejected append: {exc}") from None
