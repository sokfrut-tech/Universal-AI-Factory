"""Build trusted Task Evidence v2 context from fresh GitHub Actions API data.

This adapter downloads only two named JSON members from artifacts belonging to
the selected observer run, validates their ZIP containers, recomputes content
hashes, and re-runs the independent verifier against fresh API responses.
No PR source code or artifact member is executed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import zipfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker, SchemaError

from collect_github_actions_evidence import (
    MAX_ARCHIVE_BYTES,
    MAX_JSON_BYTES,
    EvidenceCollectionError,
    GitHubActionsAPI,
    _hash_zip_members,
)
from verify_github_actions_evidence import (
    IndependentVerificationError,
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


def _artifact_by_name(api: GitHubActionsAPI, observer_run_id: int, name: str) -> dict[str, Any]:
    matches = [
        item for item in api.get_artifacts(observer_run_id)
        if item.get("name") == name
    ]
    if len(matches) != 1:
        raise TrustedContextBuildError(f"observer artifact {name!r} is missing or ambiguous")
    artifact = matches[0]
    if not _positive_id(artifact.get("id")):
        raise TrustedContextBuildError(f"observer artifact {name!r} has an invalid ID")
    if artifact.get("expired") is True:
        raise TrustedContextBuildError(f"observer artifact {name!r} has expired")
    run_ref = artifact.get("workflow_run")
    if isinstance(run_ref, dict) and run_ref.get("id") not in (None, observer_run_id):
        raise TrustedContextBuildError(f"observer artifact {name!r} belongs to another run")
    return artifact


def _read_named_json_member(
    api: GitHubActionsAPI,
    artifact: dict[str, Any],
    member_name: str,
) -> tuple[dict[str, Any], bytes, dict[str, Any]]:
    artifact_id = artifact["id"]
    try:
        raw_zip = api.download_artifact(artifact_id)
        hashes = _hash_zip_members(raw_zip)
    except EvidenceCollectionError as exc:
        raise TrustedContextBuildError(f"artifact {artifact.get('name')!r}: {exc}") from None

    reported_digest = artifact.get("digest")
    if isinstance(reported_digest, str) and reported_digest.startswith("sha256:"):
        if reported_digest[7:].lower() != hashes["zip_sha256"]:
            raise TrustedContextBuildError("artifact ZIP SHA-256 differs from GitHub metadata")

    try:
        archive = zipfile.ZipFile(BytesIO(raw_zip), "r")
    except (zipfile.BadZipFile, OSError):
        raise TrustedContextBuildError("artifact ZIP cannot be reopened") from None
    with archive:
        matches = [info for info in archive.infolist() if info.filename == member_name]
        if len(matches) != 1:
            raise TrustedContextBuildError(
                f"artifact {artifact.get('name')!r} must contain exactly one {member_name!r}"
            )
        info = matches[0]
        if info.is_dir() or info.file_size < 0 or info.file_size > MAX_RESULT_BYTES:
            raise TrustedContextBuildError("requested artifact member is not a bounded regular file")
        try:
            with archive.open(info, "r") as stream:
                raw_member = stream.read(MAX_RESULT_BYTES + 1)
        except (zipfile.BadZipFile, RuntimeError, OSError):
            raise TrustedContextBuildError("requested artifact member failed ZIP integrity checks") from None
    if len(raw_member) != info.file_size or len(raw_member) > MAX_RESULT_BYTES:
        raise TrustedContextBuildError("requested artifact member size differs from its ZIP header")
    report = _read_json_bytes(raw_member, member_name, MAX_RESULT_BYTES)
    return report, raw_member, {
        "artifact_id": artifact_id,
        "artifact_name": artifact.get("name"),
        "artifact_zip_sha256": hashes["zip_sha256"],
        "artifact_member_sha256": hashlib.sha256(raw_member).hexdigest(),
        "artifact_member_size_bytes": len(raw_member),
        "github_artifact_digest_present": isinstance(reported_digest, str),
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
    """Download and independently recheck the collector + verifier artifacts."""
    event = _object(event_payload, "workflow_run event")
    event_repository = _object(event.get("repository"), "event repository")
    if event_repository.get("full_name") != repository:
        raise TrustedContextBuildError("workflow_run event repository mismatch")
    event_run = _object(event.get("workflow_run"), "event workflow run")
    source_run_id = event_run.get("id")
    if not hasattr(api, "get_repository"):
        raise TrustedContextBuildError("GitHub API client cannot confirm authoritative repository default branch")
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
    default_branch = event_repository.get("default_branch")
    if isinstance(default_branch, str) and observer_run.get("head_branch") != default_branch:
        raise TrustedContextBuildError("observer workflow did not run from the default branch")

    collector_name = f"verifier-evidence-{source_run_id}"
    verifier_name = f"independent-verification-{source_run_id}"
    collector_artifact = _artifact_by_name(api, observer_run_id, collector_name)
    verifier_artifact = _artifact_by_name(api, observer_run_id, verifier_name)

    collector_report, collector_bytes, collector_meta = _read_named_json_member(
        api, collector_artifact, "verifier-run-evidence.json"
    )
    verifier_report, verifier_bytes, verifier_meta = _read_named_json_member(
        api, verifier_artifact, "independent-verification-result.json"
    )
    _validate_independent_result(verifier_report)

    # Re-run the independent check against fresh GitHub API data and the
    # original workflow_run event payload. The stored verifier artifact must
    # match the newly computed result except for the expected verification time.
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
            "stored verifier report differs from independently recomputed API result"
        )
    if verifier_report.get("verification_status") != "PASS":
        raise TrustedContextBuildError("stored verifier result is not PASS")
    if verifier_report.get("trust_limitations") != TRUST_LIMITATIONS:
        raise TrustedContextBuildError("stored verifier report has unexpected trust limitation metadata")
    base_sha = verifier_report.get("base_commit_sha")
    source_sha = verifier_report.get("source_commit_sha")
    checked_out_sha = verifier_report.get("checked_out_commit_sha")
    if not all(
        isinstance(value, str) and len(value) == 40
        and all(character in "0123456789abcdefABCDEF" for character in value)
        for value in (base_sha, source_sha, checked_out_sha)
    ):
        raise TrustedContextBuildError(
            "Task Evidence v2 context currently requires a pull-request run with full source/base/checkout SHAs"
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
        raise TrustedContextBuildError("verifier report has missing or invalid job/runner IDs")
    if len(set(job_ids)) != 3 or len(set(runner_ids)) != 3:
        raise TrustedContextBuildError("job IDs and runner IDs must be pairwise distinct")

    report_sha256 = hashlib.sha256(verifier_bytes).hexdigest()
    report_uri = f"https://github.com/{repository}/actions/runs/{observer_run_id}"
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
                "kind": "artifact",
                "uri": report_uri,
                "sha256": report_sha256,
            },
        },
        "collector_artifact": collector_meta,
        "verifier_artifact": verifier_meta,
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
            "Trusted Task Evidence v2 context rebuilt from fresh GitHub API data; "
            "artifact bytes and verifier report hashes were recomputed."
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
