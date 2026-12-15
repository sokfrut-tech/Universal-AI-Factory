"""Independent, read-only recheck of collected GitHub Actions evidence.

This runs in a separate workflow job from both the source CI and collector.
It re-fetches source/observer run metadata and checks platform-reported runner
IDs. It independently rechecks bounded JUnit reports but does not claim
cryptographic runner attestation or prove the adequacy/truth of test code.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker, SchemaError

API_ROOT = "https://api.github.com"
USER_AGENT = "Universal-AI-Factory-Independent-Verifier/1"
API_VERSION = "2022-11-28"
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
MAX_REPORT_BYTES = 1024 * 1024
MAX_JOB_LOG_BYTES = 16 * 1024 * 1024
MAX_JUNIT_CHUNKS = 128
MAX_JUNIT_CHUNK_CHARS = 5000
MAX_TOTAL_REPORT_BYTES = 16 * 1024 * 1024
JUNIT_LOG_MARKER = "UAI_JUNIT_LOG_V1"
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "SCHEMA" / "github_actions_evidence.schema.json"


class IndependentVerificationError(ValueError):
    """Fail-closed independent verification error."""


def _safe_artifact_redirect(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or parsed.username is not None or parsed.password is not None:
        return False
    return (
        host == "api.github.com"
        or host.endswith(".blob.core.windows.net")
        or host.endswith(".githubusercontent.com")
        or host.endswith(".actions.githubusercontent.com")
    )


class _SafeArtifactRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Allow known HTTPS artifact storage and strip bearer credentials on redirect."""

    max_redirections = 2
    max_repeats = 1

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _safe_artifact_redirect(newurl):
            raise urllib.error.URLError("artifact redirect host is not allowlisted")
        return urllib.request.Request(
            newurl, headers={"User-Agent": USER_AGENT}, method="GET"
        )


class GitHubReadOnlyAPI:
    """GET-only GitHub REST client with bounded, host-allowlisted artifact reads."""

    def __init__(self, repository: str, token: str, timeout: int = 20):
        if not REPOSITORY_RE.fullmatch(repository):
            raise IndependentVerificationError("repository must be owner/name")
        if not token or "\n" in token or "\r" in token:
            raise IndependentVerificationError("a GitHub token is required via environment")
        self.repository = repository
        self.timeout = timeout
        self._artifact_opener = urllib.request.build_opener(_SafeArtifactRedirectHandler())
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

    def get_artifacts(self, run_id: int) -> list[dict[str, Any]]:
        if not _positive_id(run_id):
            raise IndependentVerificationError("artifact run ID must be positive")
        result: list[dict[str, Any]] = []
        for page in range(1, 21):
            payload = self.get_json(
                f"/repos/{self.repository}/actions/runs/{run_id}/artifacts?per_page=100&page={page}"
            )
            artifacts = payload.get("artifacts")
            if not isinstance(artifacts, list) or any(not isinstance(item, dict) for item in artifacts):
                raise IndependentVerificationError("GitHub API returned an invalid artifacts collection")
            result.extend(artifacts)
            if len(artifacts) < 100:
                return result
        raise IndependentVerificationError("GitHub artifact pagination exceeds limit")

    def download_artifact(self, artifact_id: int) -> bytes:
        if not _positive_id(artifact_id):
            raise IndependentVerificationError("artifact ID must be positive")
        url = f"{API_ROOT}/repos/{self.repository}/actions/artifacts/{artifact_id}/zip"
        request = urllib.request.Request(url, headers=self.headers, method="GET")
        try:
            with self._artifact_opener.open(request, timeout=self.timeout) as response:
                if not _safe_artifact_redirect(response.geturl()):
                    raise IndependentVerificationError("artifact download redirected outside the HTTPS allowlist")
                payload = response.read(MAX_ARCHIVE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise IndependentVerificationError(f"GitHub artifact download returned HTTP {exc.code}") from None
        except urllib.error.URLError:
            raise IndependentVerificationError("GitHub artifact download transport failed") from None
        except TimeoutError:
            raise IndependentVerificationError("GitHub artifact download timed out") from None
        if len(payload) > MAX_ARCHIVE_BYTES:
            raise IndependentVerificationError("semantic test artifact exceeds size limit")
        return payload

    def download_job_logs(self, job_id: int) -> bytes:
        """Download plain-text logs for one job through the Actions read-only API."""
        if not _positive_id(job_id):
            raise IndependentVerificationError("job ID must be positive")
        url = f"{API_ROOT}/repos/{self.repository}/actions/jobs/{job_id}/logs"
        request = urllib.request.Request(url, headers=self.headers, method="GET")
        try:
            with self._artifact_opener.open(request, timeout=self.timeout) as response:
                if not _safe_artifact_redirect(response.geturl()):
                    raise IndependentVerificationError("job log download redirected outside the HTTPS allowlist")
                payload = response.read(MAX_JOB_LOG_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise IndependentVerificationError(f"GitHub job log download returned HTTP {exc.code}") from None
        except urllib.error.URLError:
            raise IndependentVerificationError("GitHub job log download transport failed") from None
        except TimeoutError:
            raise IndependentVerificationError("GitHub job log download timed out") from None
        if len(payload) > MAX_JOB_LOG_BYTES:
            raise IndependentVerificationError("source job logs exceed size limit")
        return payload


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


SEMANTIC_REPORT_CONTRACTS = {
    "validate": {
        "artifact_name": "upkb-semantic-test-reports",
        "reports": {
            "upkb-contract-tests.xml": 100,
            "worker-contract-tests.xml": 5,
        },
    },
    "core-tests": {
        "artifact_name": "factory-semantic-test-reports",
        "reports": {
            "factory-core-tests.xml": 50,
            "event-intelligence-e0.xml": 10,
            "upkb-contract-tests.xml": 100,
        },
    },
}


def _parse_junit_report(name: str, raw: bytes, minimum_tests: int) -> dict[str, Any]:
    """Validate a bounded JUnit report without exposing its contents in logs."""
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_REPORT_BYTES:
        raise IndependentVerificationError(f"JUnit report {name!r} is missing or exceeds size limit")
    if re.search(br"<!\s*(?:DOCTYPE|ENTITY)\b", raw, flags=re.IGNORECASE):
        raise IndependentVerificationError(f"JUnit report {name!r} contains a DTD or entity declaration")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise IndependentVerificationError(f"JUnit report {name!r} is malformed XML") from None
    if root.tag == "testsuite":
        suites = [root]
    elif root.tag == "testsuites":
        suites = [child for child in list(root) if child.tag == "testsuite"]
        if not suites:
            raise IndependentVerificationError(f"JUnit report {name!r} contains no testsuite")
        if any(child.tag != "testsuite" for child in list(root)):
            raise IndependentVerificationError(f"JUnit report {name!r} contains an unexpected root child")
    else:
        raise IndependentVerificationError(f"JUnit report {name!r} has an unexpected XML root")

    test_cases: list[ET.Element] = []
    declared_tests = 0
    declared_failures = 0
    declared_errors = 0
    declared_skipped = 0
    for suite in suites:
        try:
            tests = int(suite.attrib.get("tests", "-1"))
            failures = int(suite.attrib.get("failures", "0"))
            errors = int(suite.attrib.get("errors", "0"))
            skipped = int(suite.attrib.get("skipped", "0"))
        except (TypeError, ValueError):
            raise IndependentVerificationError(f"JUnit report {name!r} has invalid suite counts") from None
        if min(tests, failures, errors, skipped) < 0:
            raise IndependentVerificationError(f"JUnit report {name!r} has negative suite counts")
        declared_tests += tests
        declared_failures += failures
        declared_errors += errors
        declared_skipped += skipped
        test_cases.extend(suite.findall("testcase"))

    if declared_tests != len(test_cases):
        raise IndependentVerificationError(f"JUnit report {name!r} test count does not match testcase entries")
    if root.tag == "testsuites":
        for field, expected in (
            ("tests", declared_tests),
            ("failures", declared_failures),
            ("errors", declared_errors),
            ("skipped", declared_skipped),
        ):
            if field in root.attrib:
                try:
                    actual = int(root.attrib[field])
                except ValueError:
                    raise IndependentVerificationError(
                        f"JUnit report {name!r} root {field} count is invalid"
                    ) from None
                if actual != expected:
                    raise IndependentVerificationError(
                        f"JUnit report {name!r} root {field} count is inconsistent"
                    )

    actual_failures = 0
    actual_errors = 0
    actual_skipped = 0
    identities: set[tuple[str, str]] = set()
    for testcase in test_cases:
        classname = testcase.attrib.get("classname")
        test_name = testcase.attrib.get("name")
        if not isinstance(classname, str) or not classname or not isinstance(test_name, str) or not test_name:
            raise IndependentVerificationError(f"JUnit report {name!r} contains a testcase without identity")
        identity = (classname, test_name)
        if identity in identities:
            raise IndependentVerificationError(f"JUnit report {name!r} contains duplicate testcase identities")
        identities.add(identity)
        status_children = [
            child for child in list(testcase)
            if child.tag in {"failure", "error", "skipped"}
        ]
        if len(status_children) > 1:
            raise IndependentVerificationError(f"JUnit report {name!r} contains ambiguous testcase status")
        for child in status_children:
            if child.tag == "failure":
                actual_failures += 1
            elif child.tag == "error":
                actual_errors += 1
            else:
                actual_skipped += 1

    if (
        actual_failures != declared_failures
        or actual_errors != declared_errors
        or actual_skipped != declared_skipped
    ):
        raise IndependentVerificationError(f"JUnit report {name!r} outcome counters are inconsistent")
    if actual_failures or actual_errors or actual_skipped:
        raise IndependentVerificationError(
            f"JUnit report {name!r} contains failure, error or skipped tests"
        )
    if declared_tests < minimum_tests:
        raise IndependentVerificationError(
            f"JUnit report {name!r} has fewer tests than the reviewed minimum ({minimum_tests})"
        )

    return {
        "path": name,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size_bytes": len(raw),
        "tests": declared_tests,
        "failures": actual_failures,
        "errors": actual_errors,
        "skipped": actual_skipped,
    }


def _read_semantic_test_zip(
    raw_zip: bytes,
    *,
    expected_reports: dict[str, int],
) -> tuple[str, list[dict[str, Any]]]:
    """Hash and inspect the source-run report ZIP in memory; never extract or execute it."""
    if not isinstance(raw_zip, bytes) or len(raw_zip) > MAX_ARCHIVE_BYTES:
        raise IndependentVerificationError("semantic test artifact is missing or exceeds size limit")
    zip_sha256 = hashlib.sha256(raw_zip).hexdigest()
    try:
        archive = zipfile.ZipFile(BytesIO(raw_zip), "r")
    except (zipfile.BadZipFile, OSError):
        raise IndependentVerificationError("semantic test artifact is not a valid ZIP") from None

    members: dict[str, bytes] = {}
    seen: set[str] = set()
    total_uncompressed = 0
    with archive:
        infos = archive.infolist()
        if not infos or len(infos) > MAX_ZIP_ENTRIES:
            raise IndependentVerificationError("semantic test artifact has an invalid number of ZIP entries")
        for info in infos:
            name = info.filename
            if (
                not name
                or "\\" in name
                or name.startswith("/")
                or "/" in name
                or name in {".", ".."}
                or ":" in name
            ):
                raise IndependentVerificationError("semantic test artifact contains an unsafe member path")
            if name in seen:
                raise IndependentVerificationError("semantic test artifact contains duplicate member paths")
            seen.add(name)
            mode = (info.external_attr >> 16) & 0o170000
            if mode not in (0, stat.S_IFREG):
                raise IndependentVerificationError("semantic test artifact contains a special or symbolic-link entry")
            if info.is_dir() or info.flag_bits & 0x1:
                raise IndependentVerificationError("semantic test artifact contains a directory or encrypted member")
            if name not in expected_reports:
                raise IndependentVerificationError(f"semantic test artifact contains unexpected file {name!r}")
            if info.file_size < 0 or info.file_size > MAX_REPORT_BYTES:
                raise IndependentVerificationError("semantic test report member exceeds size limit")
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_TOTAL_REPORT_BYTES:
                raise IndependentVerificationError("semantic test artifact expands beyond total size limit")
            try:
                with archive.open(info, "r") as stream:
                    payload = stream.read(MAX_REPORT_BYTES + 1)
            except (zipfile.BadZipFile, RuntimeError, OSError):
                raise IndependentVerificationError("semantic test artifact member failed integrity checks") from None
            if len(payload) != info.file_size or len(payload) > MAX_REPORT_BYTES:
                raise IndependentVerificationError("semantic test artifact member size differs from ZIP header")
            members[name] = payload

    if set(members) != set(expected_reports):
        missing = sorted(set(expected_reports) - set(members))
        raise IndependentVerificationError(
            "semantic test artifact is missing required reports: " + ", ".join(missing)
        )
    reports = [
        _parse_junit_report(name, members[name], expected_reports[name])
        for name in sorted(expected_reports)
    ]
    return zip_sha256, reports


def _verify_semantic_test_artifacts(
    api: Any,
    source_run_id: int,
    collector_report: dict[str, Any],
    required_source_job: str,
) -> dict[str, Any]:
    contract = SEMANTIC_REPORT_CONTRACTS.get(required_source_job)
    if contract is None:
        raise IndependentVerificationError("required source job has no reviewed semantic report contract")
    artifact_name = contract["artifact_name"]
    expected_reports = contract["reports"]

    artifacts = api.get_artifacts(source_run_id)
    matches = [
        item for item in artifacts
        if isinstance(item, dict) and item.get("name") == artifact_name
    ]
    if len(matches) != 1:
        raise IndependentVerificationError(
            f"expected exactly one source semantic test artifact {artifact_name!r}"
        )
    artifact = matches[0]
    artifact_id = artifact.get("id")
    if not _positive_id(artifact_id) or artifact.get("expired") is True:
        raise IndependentVerificationError("source semantic test artifact ID is invalid or expired")
    run_ref = artifact.get("workflow_run")
    if isinstance(run_ref, dict) and run_ref.get("id") not in (None, source_run_id):
        raise IndependentVerificationError("source semantic test artifact belongs to another run")

    collector_artifacts = collector_report.get("artifacts")
    if not isinstance(collector_artifacts, list):
        raise IndependentVerificationError("collector report has no artifact inventory")
    collector_matches = [
        item for item in collector_artifacts
        if isinstance(item, dict) and item.get("id") == artifact_id
    ]
    if len(collector_matches) != 1:
        raise IndependentVerificationError("collector report is missing or duplicates the semantic artifact")
    collector_artifact = collector_matches[0]
    if (
        collector_artifact.get("name") != artifact_name
        or collector_artifact.get("expired") is True
        or collector_artifact.get("digest_status") != "COLLECTOR_RECOMPUTED"
        or not isinstance(collector_artifact.get("zip_sha256"), str)
    ):
        raise IndependentVerificationError("collector did not hash the expected semantic test artifact")

    raw_zip = api.download_artifact(artifact_id)
    zip_sha256, reports = _read_semantic_test_zip(
        raw_zip,
        expected_reports=expected_reports,
    )
    if collector_artifact["zip_sha256"] != zip_sha256:
        raise IndependentVerificationError("semantic test ZIP differs from collector's independently recorded digest")
    api_digest = artifact.get("digest")
    if isinstance(api_digest, str) and api_digest.startswith("sha256:"):
        if api_digest[7:].lower() != zip_sha256:
            raise IndependentVerificationError("semantic test ZIP digest differs from GitHub artifact metadata")

    total_tests = sum(item["tests"] for item in reports)
    return {
        "artifact_id": artifact_id,
        "artifact_name": artifact_name,
        "artifact_zip_sha256": zip_sha256,
        "github_digest_present": isinstance(api_digest, str) and api_digest.startswith("sha256:"),
        "reports": reports,
        "total_tests": total_tests,
        "failures": sum(item["failures"] for item in reports),
        "errors": sum(item["errors"] for item in reports),
        "skipped": sum(item["skipped"] for item in reports),
        "status": "PASS",
        "interpretation": "JUNIT_SUMMARIES_RECHECKED; TEST_CODE_SEMANTICS_NOT_ATTESTED",
    }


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
    source_workflows = {
        "UPKB validation": {
            "path": ".github/workflows/upkb-validation.yml",
            "required_job": "validate",
        },
        "Factory Core & Scientific Center Tests": {
            "path": ".github/workflows/factory-core-tests.yml",
            "required_job": "core-tests",
        },
    }
    source_contract = source_workflows.get(source_run.get("name"))
    if source_contract is None:
        raise IndependentVerificationError("source workflow is not in the reviewed allowlist")
    if source_run.get("path") != source_contract["path"]:
        raise IndependentVerificationError("source workflow path differs from the reviewed allowlist")
    if required_source_job != source_contract["required_job"]:
        raise IndependentVerificationError("required source job does not match the authoritative source workflow")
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

    semantic_tests = _verify_semantic_test_artifacts(
        api,
        source_run_id,
        evidence,
        required_source_job,
    )

    return {
        "contract": "factory.independent-verification-result",
        "contract_version": 1,
        "verification_status": "PASS",
        "verification_class": "PLATFORM_METADATA_RUNNER_SEPARATION_AND_JUNIT_RECHECK",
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
            "semantic_test_artifact_integrity": True,
            "junit_report_summaries": True,
        },
        "semantic_tests": semantic_tests,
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
