"""Build trusted Task Evidence v2 context from observer job logs and live GitHub API."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker, SchemaError

from collect_github_actions_evidence import (
    MAX_JSON_BYTES,
    EvidenceCollectionError,
    GitHubActionsAPI,
)
from job_log_transport import (
    JobLogTransportError,
    extract_payload_from_job_log_zip,
)
from verify_github_actions_evidence import (
    IndependentVerificationError,
    JSON_LOG_MARKER,
    verify_collected_evidence,
)

ROOT = Path(__file__).resolve().parents[1]
RESULT_SCHEMA = ROOT / "SCHEMA" / "independent_verification_result.schema.json"
MAX_RESULT_BYTES = 2 * 1024 * 1024
TRUST_LIMITATIONS = {
    "runner_identity": "GITHUB_PLATFORM_REPORTED; NOT_CRYPTOGRAPHICALLY_ATTESTED",
    "process_separation": "DISTINCT_RUNNER_IDS_REPORTED_BY_GITHUB",
    "test_semantics": "NOT_PROVEN_BY_JOB_CONCLUSION_ALONE",
    "api_source": "GITHUB_ACTIONS_REST_API_OVER_HTTPS",
    "artifact_content_truth": "NOT_PROVEN_BY_SHA256",
}


class TrustedContextBuildError(ValueError):
    """Fail-closed error while reconstructing trusted Task Evidence context."""


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TrustedContextBuildError(f"{label} must be a JSON object")
    return value


def _positive_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _read_json_bytes(raw: bytes, label: str, max_bytes: int = MAX_JSON_BYTES) -> dict[str, Any]:
    if not isinstance(raw, bytes) or len(raw) > max_bytes:
        raise TrustedContextBuildError(f"{label} is missing or exceeds the size limit")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise TrustedContextBuildError(f"{label} is not valid UTF-8 JSON") from None
    return _object(value, label)


def _read_json_file(path: str) -> dict[str, Any]:
    try:
        with open(path, "rb") as stream:
            raw = stream.read(MAX_JSON_BYTES + 1)
    except OSError:
        raise TrustedContextBuildError("GitHub event payload cannot be read") from None
    return _read_json_bytes(raw, "GitHub workflow_run event")


def _load_job_payload(
    api: GitHubActionsAPI,
    job: dict[str, Any],
    *,
    kind: str,
) -> tuple[dict[str, Any], bytes, dict[str, Any]]:
    job_id = job.get("id")
    if not _positive_id(job_id):
        raise TrustedContextBuildError(f"{kind} job ID is invalid")
    if job.get("status") != "completed" or job.get("conclusion") != "success":
        raise TrustedContextBuildError(f"{kind} job has not completed successfully")
    try:
        raw_zip = api.download_job_logs(job_id)
        payload, payload_sha, archive_sha = extract_payload_from_job_log_zip(
            raw_zip,
            marker=JSON_LOG_MARKER,
            key=kind,
            max_raw_bytes=MAX_RESULT_BYTES,
        )
    except (EvidenceCollectionError, JobLogTransportError) as exc:
        raise TrustedContextBuildError(f"{kind} job log payload rejected: {exc}") from None
    report = _read_json_bytes(payload, f"{kind} job log payload", MAX_RESULT_BYTES)
    return report, payload, {
        "job_id": job_id,
        "job_name": kind,
        "log_archive_sha256": archive_sha,
        "payload_sha256": payload_sha,
        "payload_size_bytes": len(payload),
        "transport": "GITHUB_ACTIONS_JOB_LOGS_API",
    }


def _validate_independent_result(result: dict[str, Any]) -> None:
    try:
        schema = json.loads(RESULT_SCHEMA.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, SchemaError):
        raise TrustedContextBuildError("independent verification result schema is unavailable or invalid") from None
    errors = list(
        Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(result)
    )
    if errors:
        details = "; ".join(
            f"{'.'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}"
            for error in errors[:5]
        )
        raise TrustedContextBuildError("independent verification result schema mismatch: " + details)


def _without_verified_at(result: dict[str, Any]) -> dict[str, Any]:
    normalized = json.loads(json.dumps(result, ensure_ascii=False))
    normalized.pop("verified_at", None)
    return normalized


def build_trusted_task_evidence_context(
    api: GitHubActionsAPI,
    event_payload: object,
    *,
    repository: str,
    observer_run_id: int,
    required_source_job: str,
) -> dict[str, Any]:
    """Read collector/verifier receipts from their job logs and recheck all evidence."""
    event = _object(event_payload, "workflow_run event")
    event_repository = _object(event.get("repository"), "event repository")
    if event_repository.get("full_name") != repository:
        raise TrustedContextBuildError("workflow_run event repository mismatch")
    event_run = _object(event.get("workflow_run"), "event workflow run")
    source_run_id = event_run.get("id")
    if not hasattr(api, "get_repository"):
        raise TrustedContextBuildError("GitHub API client cannot confirm authoritative default branch")
    repository_metadata = _object(api.get_repository(), "GitHub repository metadata")
    if repository_metadata.get("full_name") != repository:
        raise TrustedContextBuildError("GitHub repository API returned a different repository")
    authoritative_default_branch = repository_metadata.get("default_branch")
    event_default_branch = event_repository.get("default_branch")
    if (
        not isinstance(authoritative_default_branch, str)
        or not authoritative_default_branch
        or event_default_branch != authoritative_default_branch
    ):
        raise TrustedContextBuildError("event default branch differs from authoritative GitHub repository metadata")
    if not _positive_id(source_run_id) or not _positive_id(observer_run_id):
        raise TrustedContextBuildError("source and observer run IDs must be positive integers")
    if source_run_id == observer_run_id:
        raise TrustedContextBuildError("source and observer run IDs must be distinct")

    observer_run = api.get_run(observer_run_id)
    if observer_run.get("id") != observer_run_id:
        raise TrustedContextBuildError("GitHub API returned a different observer run ID")
    if _object(observer_run.get("repository"), "observer repository").get("full_name") != repository:
        raise TrustedContextBuildError("observer workflow belongs to another repository")
    if observer_run.get("event") != "workflow_run":
        raise TrustedContextBuildError("selected observer run is not a workflow_run event")
    if observer_run.get("path") != ".github/workflows/trusted-evidence-collector.yml":
        raise TrustedContextBuildError("selected observer run did not use the trusted evidence workflow")
    if observer_run.get("status") not in {"in_progress", "completed"}:
        raise TrustedContextBuildError("observer run has an invalid lifecycle state")
    if observer_run.get("head_branch") != authoritative_default_branch:
        raise TrustedContextBuildError("observer workflow did not run from the authoritative default branch")

    observer_jobs = api.get_jobs(observer_run_id)
    by_name: dict[str, list[dict[str, Any]]] = {}
    for item in observer_jobs:
        if not isinstance(item, dict):
            raise TrustedContextBuildError("observer job inventory contains a malformed record")
        name = item.get("name")
        if not isinstance(name, str) or not name:
            raise TrustedContextBuildError("observer job name is invalid")
        by_name.setdefault(name, []).append(item)

    collector_matches = by_name.get("collect", [])
    verifier_matches = by_name.get("verify", [])
    if len(collector_matches) != 1 or len(verifier_matches) != 1:
        raise TrustedContextBuildError("collector/verifier job inventory is missing or ambiguous")
    collector_job = collector_matches[0]
    verifier_job = verifier_matches[0]
    if collector_job.get("status") != "completed" or collector_job.get("conclusion") != "success":
        raise TrustedContextBuildError("collector job has not completed successfully")
    if verifier_job.get("status") != "completed" or verifier_job.get("conclusion") != "success":
        raise TrustedContextBuildError("verifier job has not completed successfully")

    collector_report, collector_bytes, collector_log = _load_job_payload(
        api, collector_job, kind="collect"
    )
    verifier_report, verifier_bytes, verifier_log = _load_job_payload(
        api, verifier_job, kind="verify"
    )
    _validate_independent_result(verifier_report)

    try:
        recomputed = verify_collected_evidence(
            api,
            event,
            collector_report,
            repository=repository,
            observer_run_id=observer_run_id,
            required_source_job=required_source_job,
        )
    except IndependentVerificationError as exc:
        raise TrustedContextBuildError(f"fresh API recheck failed: {exc}") from None

    if _without_verified_at(verifier_report) != _without_verified_at(recomputed):
        raise TrustedContextBuildError(
            "verifier job-log result differs from independently recomputed API evidence"
        )
    if verifier_report.get("verification_status") != "PASS":
        raise TrustedContextBuildError("verifier job-log result is not PASS")
    if verifier_report.get("trust_limitations") != TRUST_LIMITATIONS:
        raise TrustedContextBuildError("verifier result has unexpected trust limitation metadata")

    base_sha = verifier_report.get("base_commit_sha")
    source_sha = verifier_report.get("source_commit_sha")
    checked_out_sha = verifier_report.get("checked_out_commit_sha")
    if not all(
        isinstance(value, str) and len(value) == 40
        and all(character in "0123456789abcdefABCDEF" for character in value)
        for value in (base_sha, source_sha, checked_out_sha)
    ):
        raise TrustedContextBuildError(
            "Task Evidence v2 context requires a pull-request run with source/base/checkout SHAs"
        )

    separation = verifier_report["runner_separation"]
    job_ids = (
        separation.get("source_job_id"),
        separation.get("collector_job_id"),
        separation.get("verifier_job_id"),
    )
    runner_ids = (
        separation.get("source_runner_id"),
        separation.get("collector_runner_id"),
        separation.get("verifier_runner_id"),
    )
    if any(not _positive_id(value) for value in job_ids + runner_ids):
        raise TrustedContextBuildError("verifier result has missing or invalid job/runner IDs")
    if len(set(job_ids)) != 3 or len(set(runner_ids)) != 3:
        raise TrustedContextBuildError("source/collector/verifier job and runner IDs must be pairwise distinct")
    if separation.get("collector_job_id") != collector_job.get("id"):
        raise TrustedContextBuildError("verifier result collector job ID differs from live observer job inventory")
    if separation.get("verifier_job_id") != verifier_job.get("id"):
        raise TrustedContextBuildError("verifier result verifier job ID differs from live observer job inventory")

    report_sha256 = hashlib.sha256(verifier_bytes).hexdigest()
    report_uri = f"https://github.com/{repository}/actions/runs/{observer_run_id}/job/{verifier_job['id']}"
    context = {
        "source_run_id": source_run_id,
        "observer_run_id": observer_run_id,
        "source_job_id": separation["source_job_id"],
        "collector_job_id": separation["collector_job_id"],
        "verifier_job_id": separation["verifier_job_id"],
        "source_commit_sha": verifier_report["source_commit_sha"],
        "checked_out_commit_sha": verifier_report["checked_out_commit_sha"],
        "base_commit_sha": verifier_report["base_commit_sha"],
        "required_source_job": verifier_report["required_source_job"],
        "source_runner_id": separation["source_runner_id"],
        "collector_runner_id": separation["collector_runner_id"],
        "verifier_runner_id": separation["verifier_runner_id"],
        "report_sha256": report_sha256,
        "report_uri": report_uri,
    }
    return {
        "contract": "factory.task-evidence-v2-trusted-context",
        "contract_version": 1,
        "collection_status": "TRUSTED_CONTEXT_BUILT",
        "repository": repository,
        "source_run_id": source_run_id,
        "observer_run_id": observer_run_id,
        "verified_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "source_event_payload": event,
        "trusted_context": context,
        "independent_verification": {
            "result": verifier_report,
            "evidence": {
                "kind": "job_log",
                "uri": report_uri,
                "sha256": report_sha256,
            },
        },
        "collector_job_log": collector_log,
        "verifier_job_log": verifier_log,
        "collector_report_sha256": hashlib.sha256(collector_bytes).hexdigest(),
        "event_payload_sha256": hashlib.sha256(
            json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        ).hexdigest(),
        "trust_limitations": TRUST_LIMITATIONS,
    }


def _write_json(path: str, value: dict[str, Any]) -> None:
    target = os.path.abspath(path)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    temporary = target + ".tmp"
    with open(temporary, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
    os.replace(temporary, target)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event-file", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--observer-run-id", required=True, type=int)
    parser.add_argument("--required-source-job", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    try:
        event = _read_json_file(args.event_file)
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        api = GitHubActionsAPI(args.repository, token or "")
        report = build_trusted_task_evidence_context(
            api,
            event,
            repository=args.repository,
            observer_run_id=args.observer_run_id,
            required_source_job=args.required_source_job,
        )
        _write_json(args.output, report)
        print(
            "Trusted Task Evidence v2 context rebuilt from live observer job logs "
            "and fresh GitHub Actions API data."
        )
        return 0
    except (TrustedContextBuildError, EvidenceCollectionError) as exc:
        rejection = {
            "contract": "factory.task-evidence-v2-trusted-context",
            "contract_version": 1,
            "collection_status": "REJECTED",
            "repository": args.repository,
            "error": str(exc),
            "trust_limitations": TRUST_LIMITATIONS,
        }
        try:
            _write_json(args.output, rejection)
        except OSError:
            pass
        print(f"Trusted Task Evidence context rejected: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
