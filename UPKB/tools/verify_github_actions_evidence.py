"""Independent, read-only recheck of collected GitHub Actions evidence.

This runs in a separate workflow job from both the source CI and collector.
It re-fetches source/observer run metadata and checks platform-reported runner
IDs. It does not claim cryptographic runner attestation or semantic test proof.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker, SchemaError

API_ROOT = "https://api.github.com"
USER_AGENT = "Universal-AI-Factory-Independent-Verifier/1"
API_VERSION = "2022-11-28"
MAX_JSON_BYTES = 2 * 1024 * 1024
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "SCHEMA" / "independent_verification_result.schema.json"


class IndependentVerificationError(ValueError):
    """Fail-closed independent verification error."""


class GitHubReadOnlyAPI:
    """Small GET-only GitHub REST client. Redirects are rejected."""

    def __init__(self, repository: str, token: str, timeout: int = 20):
        if not REPOSITORY_RE.fullmatch(repository):
            raise IndependentVerificationError("repository must be owner/name")
        if not token or "\n" in token or "\r" in token:
            raise IndependentVerificationError("a GitHub token is required via environment")
        self.repository = repository
        self.timeout = timeout
        self.headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": USER_AGENT,
        }

    def get_json(self, path: str) -> dict[str, Any]:
        if not path.startswith("/repos/" + self.repository + "/"):
            raise IndependentVerificationError("API path is outside the configured repository")
        request = urllib.request.Request(
            API_ROOT + path, headers=self.headers, method="GET"
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                if response.geturl().rstrip("/") != (API_ROOT + path).rstrip("/"):
                    raise IndependentVerificationError("GitHub API redirected unexpectedly")
                payload = response.read(MAX_JSON_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise IndependentVerificationError(f"GitHub API returned HTTP {exc.code}") from None
        except urllib.error.URLError:
            raise IndependentVerificationError("GitHub API transport failed") from None
        except TimeoutError:
            raise IndependentVerificationError("GitHub API request timed out") from None
        if len(payload) > MAX_JSON_BYTES:
            raise IndependentVerificationError("GitHub API response exceeds size limit")
        try:
            value = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise IndependentVerificationError("GitHub API returned invalid UTF-8 JSON") from None
        if not isinstance(value, dict):
            raise IndependentVerificationError("GitHub API response must be an object")
        return value

    def get_run(self, run_id: int) -> dict[str, Any]:
        return self.get_json(f"/repos/{self.repository}/actions/runs/{run_id}")

    def get_jobs(self, run_id: int) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for page in range(1, 21):
            payload = self.get_json(
                f"/repos/{self.repository}/actions/runs/{run_id}/jobs?per_page=100&page={page}"
            )
            jobs = payload.get("jobs")
            if not isinstance(jobs, list) or any(not isinstance(job, dict) for job in jobs):
                raise IndependentVerificationError("GitHub API returned an invalid jobs collection")
            result.extend(jobs)
            if len(jobs) < 100:
                return result
        raise IndependentVerificationError("GitHub jobs pagination exceeds limit")


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise IndependentVerificationError(f"{label} must be an object")
    return value


def _positive_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _source_binding(event_run: dict[str, Any], api_run: dict[str, Any]) -> tuple[str, str | None, int | None]:
    event_type = api_run.get("event")
    if not isinstance(event_type, str) or event_type != event_run.get("event"):
        raise IndependentVerificationError("source workflow event type differs from event/API payload")
    checked_out_sha = api_run.get("head_sha")
    if not isinstance(checked_out_sha, str) or not SHA_RE.fullmatch(checked_out_sha):
        raise IndependentVerificationError("source workflow checkout SHA is invalid")
    if event_run.get("head_sha") != checked_out_sha:
        raise IndependentVerificationError("source workflow checkout SHA differs from triggering event")

    if event_type != "pull_request":
        return checked_out_sha, None, None

    event_prs = event_run.get("pull_requests")
    api_prs = api_run.get("pull_requests")
    if not isinstance(event_prs, list) or len(event_prs) != 1:
        raise IndependentVerificationError("source event must identify exactly one pull request")
    if not isinstance(api_prs, list) or len(api_prs) != 1:
        raise IndependentVerificationError("GitHub API must identify exactly one pull request")
    event_pr = _object(event_prs[0], "event pull request")
    api_pr = _object(api_prs[0], "API pull request")
    event_head = _object(event_pr.get("head"), "event pull request head")
    api_head = _object(api_pr.get("head"), "API pull request head")
    event_base = _object(event_pr.get("base"), "event pull request base")
    api_base = _object(api_pr.get("base"), "API pull request base")
    source_sha = api_head.get("sha")
    base_sha = api_base.get("sha")
    if not isinstance(source_sha, str) or not SHA_RE.fullmatch(source_sha):
        raise IndependentVerificationError("PR source SHA is invalid")
    if not isinstance(base_sha, str) or not SHA_RE.fullmatch(base_sha):
        raise IndependentVerificationError("PR base SHA is invalid")
    if event_head.get("sha") != source_sha or event_base.get("sha") != base_sha:
        raise IndependentVerificationError("PR source/base SHAs differ between event and API")
    number = api_pr.get("number")
    if not _positive_id(number):
        raise IndependentVerificationError("PR number is invalid")
    if _object(event_run.get("head_repository"), "event head repository").get("full_name") is None:
        raise IndependentVerificationError("PR source repository is missing")
    if _object(api_run.get("head_repository"), "API head repository").get("full_name") is None:
        raise IndependentVerificationError("PR source repository is missing")
    if event_run["head_repository"]["full_name"] != api_run["head_repository"]["full_name"]:
        raise IndependentVerificationError("PR source repository differs between event and API")
    return source_sha, base_sha, number


def _validate_report_schema(report: object, schema_path: Path) -> None:
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, SchemaError) as exc:
        raise IndependentVerificationError(f"independent verification schema unavailable: {exc}") from None
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = list(validator.iter_errors(report))
    if errors:
        details = "; ".join(
            f"{'.'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}"
            for error in errors[:5]
        )
        raise IndependentVerificationError(
            "collector report does not match the evidence schema: " + details
        )


def verify_collected_evidence(
    api: Any,
    event_payload: object,
    report: object,
    *,
    repository: str,
    observer_run_id: int,
    required_source_job: str,
    collector_job_name: str = "collect",
    verifier_job_name: str = "verify",
    schema_path: Path = SCHEMA_PATH,
) -> dict[str, Any]:
    """Independently re-fetch and compare source metadata and runner separation."""
    if not REPOSITORY_RE.fullmatch(repository):
        raise IndependentVerificationError("repository must be owner/name")
    event = _object(event_payload, "workflow_run event")
    if _object(event.get("repository"), "event repository").get("full_name") != repository:
        raise IndependentVerificationError("event repository does not match configured repository")
    event_run = _object(event.get("workflow_run"), "event workflow run")
    source_run_id = event_run.get("id")
    if not _positive_id(source_run_id) or not _positive_id(observer_run_id):
        raise IndependentVerificationError("source and observer run IDs must be positive integers")
    if source_run_id == observer_run_id:
        raise IndependentVerificationError("source and observer run IDs must be distinct")
    evidence = _object(report, "collector evidence report")
    _validate_report_schema(evidence, schema_path)
    if evidence.get("collection_status") != "COLLECTED":
        raise IndependentVerificationError("collector report is not marked COLLECTED")
    if evidence.get("repository") != repository:
        raise IndependentVerificationError("collector report repository mismatch")

    source_run = _object(api.get_run(source_run_id), "source workflow run")
    if source_run.get("id") != source_run_id:
        raise IndependentVerificationError("source API returned a different run ID")
    if _object(source_run.get("repository"), "source run repository").get("full_name") != repository:
        raise IndependentVerificationError("source run API repository mismatch")
    if source_run.get("status") != "completed" or source_run.get("conclusion") != "success":
        raise IndependentVerificationError("source run is not completed successfully")
    if source_run.get("head_branch") != event_run.get("head_branch"):
        raise IndependentVerificationError("source branch differs between event and API")
    source_sha, base_sha, pr_number = _source_binding(event_run, source_run)

    run_report = _object(evidence.get("run"), "collector run report")
    expected_report_values = {
        "id": source_run_id,
        "event": source_run.get("event"),
        "status": "completed",
        "conclusion": "success",
        "run_attempt": source_run.get("run_attempt", 1),
        "head_branch": source_run.get("head_branch"),
        "checked_out_commit_sha": source_run.get("head_sha"),
        "source_commit_sha": source_sha,
        "base_commit_sha": base_sha,
        "pull_request_number": pr_number,
    }
    for field, expected in expected_report_values.items():
        if run_report.get(field) != expected:
            raise IndependentVerificationError(f"collector report run.{field} differs from fresh GitHub API")

    source_jobs = api.get_jobs(source_run_id)
    if not isinstance(source_jobs, list) or not source_jobs:
        raise IndependentVerificationError("source run jobs are missing")
    source_by_id: dict[int, dict[str, Any]] = {}
    source_by_name: dict[str, list[dict[str, Any]]] = {}
    for job in source_jobs:
        item = _object(job, "source workflow job")
        jid, name = item.get("id"), item.get("name")
        if not _positive_id(jid) or jid in source_by_id or not isinstance(name, str) or not name:
            raise IndependentVerificationError("source workflow job identity is invalid or duplicated")
        if item.get("status") != "completed" or item.get("conclusion") not in {"success", "skipped"}:
            raise IndependentVerificationError(f"source workflow job {name!r} did not complete successfully")
        source_by_id[jid] = item
        source_by_name.setdefault(name, []).append(item)
    required_matches = source_by_name.get(required_source_job, [])
    if len(required_matches) != 1 or required_matches[0].get("conclusion") != "success":
        raise IndependentVerificationError("required source workflow job is missing, ambiguous or unsuccessful")

    report_jobs = evidence.get("jobs")
    if not isinstance(report_jobs, list) or len(report_jobs) != len(source_by_id):
        raise IndependentVerificationError("collector report job inventory is incomplete")
    report_by_id: dict[int, dict[str, Any]] = {}
    for job in report_jobs:
        item = _object(job, "collector job record")
        jid = item.get("id")
        if not _positive_id(jid) or jid in report_by_id:
            raise IndependentVerificationError("collector report has invalid or duplicate job ID")
        report_by_id[jid] = item
    if set(report_by_id) != set(source_by_id):
        raise IndependentVerificationError("collector report job IDs differ from fresh GitHub API")
    for jid, source_job in source_by_id.items():
        item = report_by_id[jid]
        for field in ("name", "status", "conclusion", "runner_id"):
            if item.get(field) != source_job.get(field):
                raise IndependentVerificationError(f"collector report job {jid}.{field} differs from fresh GitHub API")

    observer_run = _object(api.get_run(observer_run_id), "observer workflow run")
    if observer_run.get("id") != observer_run_id:
        raise IndependentVerificationError("observer API returned a different run ID")
    if _object(observer_run.get("repository"), "observer repository").get("full_name") != repository:
        raise IndependentVerificationError("observer run belongs to a different repository")
    if observer_run.get("event") != "workflow_run":
        raise IndependentVerificationError("observer workflow was not triggered by workflow_run")
    observer_jobs = api.get_jobs(observer_run_id)
    if not isinstance(observer_jobs, list) or not observer_jobs:
        raise IndependentVerificationError("observer workflow jobs are missing")
    observer_by_name: dict[str, list[dict[str, Any]]] = {}
    for job in observer_jobs:
        item = _object(job, "observer workflow job")
        name = item.get("name")
        if not isinstance(name, str) or not name:
            raise IndependentVerificationError("observer workflow job name is invalid")
        observer_by_name.setdefault(name, []).append(item)

    collector_matches = observer_by_name.get(collector_job_name, [])
    verifier_matches = observer_by_name.get(verifier_job_name, [])
    if len(collector_matches) != 1 or len(verifier_matches) != 1:
        raise IndependentVerificationError("collector/verifier jobs are missing or ambiguous")
    collector_job, verifier_job = collector_matches[0], verifier_matches[0]
    if collector_job.get("status") != "completed" or collector_job.get("conclusion") != "success":
        raise IndependentVerificationError("collector job has not completed successfully")
    if verifier_job.get("status") not in {"in_progress", "completed"}:
        raise IndependentVerificationError("verifier job is not actively running")
    if verifier_job.get("status") == "completed" and verifier_job.get("conclusion") != "success":
        raise IndependentVerificationError("verifier job completed unsuccessfully")

    source_runner_id = required_matches[0].get("runner_id")
    collector_runner_id = collector_job.get("runner_id")
    verifier_runner_id = verifier_job.get("runner_id")
    runner_ids = (source_runner_id, collector_runner_id, verifier_runner_id)
    if any(not _positive_id(value) for value in runner_ids):
        raise IndependentVerificationError("platform runner IDs are unavailable; separation cannot be verified")
    if len(set(runner_ids)) != 3:
        raise IndependentVerificationError("source executor, collector and verifier share a platform runner ID")

    return {
        "contract": "factory.independent-verification-result",
        "contract_version": 1,
        "verification_status": "PASS",
        "verification_class": "PLATFORM_METADATA_RECHECK_AND_RUNNER_SEPARATION",
        "verified_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "repository": repository,
        "source_run_id": source_run_id,
        "observer_run_id": observer_run_id,
        "source_commit_sha": source_sha,
        "checked_out_commit_sha": source_run.get("head_sha"),
        "base_commit_sha": base_sha,
        "required_source_job": required_source_job,
        "runner_separation": {
            "source_job_id": required_matches[0].get("id"),
            "source_runner_id": source_runner_id,
            "collector_job_id": collector_job.get("id"),
            "collector_runner_id": collector_runner_id,
            "verifier_job_id": verifier_job.get("id"),
            "verifier_runner_id": verifier_runner_id,
            "distinct_platform_runner_ids": True,
        },
        "rechecked": {
            "source_run_metadata": True,
            "source_job_inventory": True,
            "collector_report_against_fresh_api": True,
            "observer_job_metadata": True,
        },
        "trust_limitations": {
            "runner_identity": "GITHUB_PLATFORM_REPORTED; NOT_CRYPTOGRAPHICALLY_ATTESTED",
            "process_separation": "DISTINCT_RUNNER_IDS_REPORTED_BY_GITHUB",
            "test_semantics": "NOT_PROVEN_BY_JOB_CONCLUSION_ALONE",
            "api_source": "GITHUB_ACTIONS_REST_API_OVER_HTTPS",
            "artifact_content_truth": "NOT_PROVEN_BY_SHA256",
        },
    }


def _read_json(path: str) -> dict[str, Any]:
    try:
        with open(path, "rb") as stream:
            raw = stream.read(MAX_JSON_BYTES + 1)
    except OSError:
        raise IndependentVerificationError("input JSON file cannot be read") from None
    if len(raw) > MAX_JSON_BYTES:
        raise IndependentVerificationError("input JSON exceeds size limit")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise IndependentVerificationError("input file is not valid UTF-8 JSON") from None
    return _object(value, path)


def _write_json(path: str, value: dict[str, Any]) -> None:
    temporary = path + ".tmp"
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(temporary, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
    os.replace(temporary, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event-file", required=True)
    parser.add_argument("--evidence-file", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--observer-run-id", required=True, type=int)
    parser.add_argument("--required-source-job", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    try:
        event = _read_json(args.event_file)
        report = _read_json(args.evidence_file)
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        api = GitHubReadOnlyAPI(args.repository, token or "")
        result = verify_collected_evidence(
            api, event, report, repository=args.repository,
            observer_run_id=args.observer_run_id,
            required_source_job=args.required_source_job,
        )
        _write_json(args.output, result)
        print(
            "Independent read-only verification passed using distinct "
            f"GitHub-reported runner IDs for source, collector and verifier."
        )
        return 0
    except IndependentVerificationError as exc:
        rejection = {
            "contract": "factory.independent-verification-result",
            "contract_version": 1,
            "verification_status": "REJECTED",
            "verification_class": "NONE",
            "error": str(exc),
            "trust_limitations": {
                "runner_identity": "GITHUB_PLATFORM_REPORTED; NOT_CRYPTOGRAPHICALLY_ATTESTED",
                "process_separation": "DISTINCT_RUNNER_IDS_REPORTED_BY_GITHUB",
                "test_semantics": "NOT_PROVEN_BY_JOB_CONCLUSION_ALONE",
                "api_source": "GITHUB_ACTIONS_REST_API_OVER_HTTPS",
                "artifact_content_truth": "NOT_PROVEN_BY_SHA256",
            },
        }
        try:
            _write_json(args.output, rejection)
        except OSError:
            pass
        print(f"Independent verification rejected: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
