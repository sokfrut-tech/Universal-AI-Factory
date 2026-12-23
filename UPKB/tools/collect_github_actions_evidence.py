"""Read-only GitHub Actions evidence collector.

The trusted evidence flow reads run/job metadata and plain-text job logs from
GitHub REST. It never checks out or executes source-workflow code. Artifact
metadata may be recorded, but no Actions artifact is required or downloaded by
the current collector workflow.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import PurePosixPath
from typing import Any, Iterable

API_ROOT = "https://api.github.com"
USER_AGENT = "Universal-AI-Factory-Evidence-Collector/1"
API_VERSION = "2022-11-28"
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
MAX_JOB_LOG_BYTES = 16 * 1024 * 1024
MAX_MEMBER_BYTES = 32 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_ZIP_ENTRIES = 256
MAX_API_PAGES = 20
SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class EvidenceCollectionError(ValueError):
    """Fail-closed collection error safe to display in CI logs."""


def _is_sha(value: Any) -> bool:
    return isinstance(value, str) and SHA_RE.fullmatch(value) is not None


def _safe_redirect_host(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return False
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
    ):
        return False
    return (
        host == "api.github.com"
        or host.endswith(".blob.core.windows.net")
        or host.endswith(".githubusercontent.com")
        or host.endswith(".actions.githubusercontent.com")
    )


class _SafeGitHubRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Allow reviewed HTTPS GitHub log/artifact storage hosts without forwarding credentials."""

    max_redirections = 2
    max_repeats = 1

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _safe_redirect_host(newurl):
            raise urllib.error.URLError("artifact redirect host is not allowlisted")
        return urllib.request.Request(
            newurl, headers={"User-Agent": USER_AGENT}, method="GET"
        )


class GitHubActionsAPI:
    """Bounded, read-only client for GitHub Actions API resources."""

    def __init__(self, repository: str, token: str, timeout: int = 20):
        if not REPOSITORY_RE.fullmatch(repository):
            raise EvidenceCollectionError("repository must be owner/name")
        if not token or "\n" in token or "\r" in token:
            raise EvidenceCollectionError("a GitHub token is required via environment")
        self.repository = repository
        self.timeout = timeout
        self._opener = urllib.request.build_opener(_SafeGitHubRedirectHandler())
        self._headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": USER_AGENT,
        }

    def _open(self, url: str, limit: int) -> bytes:
        request = urllib.request.Request(url, headers=self._headers, method="GET")
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                if not _safe_redirect_host(response.geturl()):
                    raise EvidenceCollectionError("response URL is outside the HTTPS allowlist")
                payload = response.read(limit + 1)
        except urllib.error.HTTPError as exc:
            raise EvidenceCollectionError(f"GitHub request failed with HTTP {exc.code}") from None
        except urllib.error.URLError:
            raise EvidenceCollectionError("GitHub request failed at the HTTPS transport layer") from None
        except TimeoutError:
            raise EvidenceCollectionError("GitHub request timed out") from None
        if len(payload) > limit:
            raise EvidenceCollectionError("GitHub response exceeds the configured size limit")
        return payload

    def _json(self, url: str) -> dict[str, Any]:
        try:
            value = json.loads(self._open(url, MAX_JSON_BYTES).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise EvidenceCollectionError("GitHub API returned invalid UTF-8 JSON") from None
        if not isinstance(value, dict):
            raise EvidenceCollectionError("GitHub API response must be a JSON object")
        return value

    def get_repository(self) -> dict[str, Any]:
        """Return authoritative repository metadata, including default_branch."""
        return self._json(f"{API_ROOT}/repos/{self.repository}")

    def get_run(self, run_id: int) -> dict[str, Any]:
        return self._json(f"{API_ROOT}/repos/{self.repository}/actions/runs/{run_id}")

    def _list_pages(self, endpoint: str, key: str) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for page in range(1, MAX_API_PAGES + 1):
            response = self._json(f"{API_ROOT}{endpoint}?per_page=100&page={page}")
            items = response.get(key)
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                raise EvidenceCollectionError(f"GitHub API returned an invalid {key} collection")
            result.extend(items)
            if len(items) < 100:
                return result
        raise EvidenceCollectionError("GitHub API pagination exceeded the configured page limit")

    def get_jobs(self, run_id: int) -> list[dict[str, Any]]:
        return self._list_pages(
            f"/repos/{self.repository}/actions/runs/{run_id}/jobs", "jobs"
        )

    def get_artifacts(self, run_id: int) -> list[dict[str, Any]]:
        return self._list_pages(
            f"/repos/{self.repository}/actions/runs/{run_id}/artifacts", "artifacts"
        )

    def download_artifact(self, artifact_id: int) -> bytes:
        return self._open(
            f"{API_ROOT}/repos/{self.repository}/actions/artifacts/{artifact_id}/zip",
            MAX_ARCHIVE_BYTES,
        )

    def download_job_logs(self, job_id: int) -> bytes:
        """Download the bounded plain-text log file for one GitHub Actions job."""
        if not isinstance(job_id, int) or isinstance(job_id, bool) or job_id <= 0:
            raise EvidenceCollectionError("job ID must be a positive integer")
        return self._open(
            f"{API_ROOT}/repos/{self.repository}/actions/jobs/{job_id}/logs",
            MAX_JOB_LOG_BYTES,
        )


def _hash_zip_members(raw: bytes) -> dict[str, Any]:
    """Hash ZIP and regular-file contents; do not extract or execute members."""
    if not isinstance(raw, bytes) or len(raw) > MAX_ARCHIVE_BYTES:
        raise EvidenceCollectionError("artifact ZIP is missing or exceeds the size limit")
    archive_digest = hashlib.sha256(raw).hexdigest()
    members: list[dict[str, Any]] = []
    seen: set[str] = set()
    total = 0
    try:
        archive = zipfile.ZipFile(BytesIO(raw), "r")
    except (zipfile.BadZipFile, OSError):
        raise EvidenceCollectionError("artifact is not a valid ZIP archive") from None
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise EvidenceCollectionError("artifact ZIP has too many entries")
        for info in infos:
            name = info.filename
            if not name or "\\" in name or name.startswith("/"):
                raise EvidenceCollectionError("artifact ZIP contains an unsafe member path")
            parts = name.rstrip("/").split("/")
            if any(part in {"", ".", ".."} for part in parts) or (parts and ":" in parts[0]):
                raise EvidenceCollectionError("artifact ZIP contains path traversal")
            path = PurePosixPath(name).as_posix()
            if path in seen:
                raise EvidenceCollectionError("artifact ZIP contains duplicate member paths")
            seen.add(path)
            mode = (info.external_attr >> 16) & 0o170000
            if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise EvidenceCollectionError("artifact ZIP contains a special or symbolic-link entry")
            if info.flag_bits & 0x1:
                raise EvidenceCollectionError("encrypted ZIP members are not accepted")
            if info.is_dir():
                continue
            if info.file_size < 0 or info.file_size > MAX_MEMBER_BYTES:
                raise EvidenceCollectionError("artifact ZIP member exceeds the size limit")
            total += info.file_size
            if total > MAX_TOTAL_UNCOMPRESSED_BYTES:
                raise EvidenceCollectionError("artifact ZIP expands beyond the total size limit")
            digest = hashlib.sha256()
            actual = 0
            try:
                with archive.open(info, "r") as member:
                    while True:
                        chunk = member.read(65536)
                        if not chunk:
                            break
                        actual += len(chunk)
                        if actual > info.file_size or actual > MAX_MEMBER_BYTES:
                            raise EvidenceCollectionError("artifact member exceeds its declared size")
                        digest.update(chunk)
            except (zipfile.BadZipFile, RuntimeError, OSError):
                raise EvidenceCollectionError("artifact ZIP member failed integrity checks") from None
            if actual != info.file_size:
                raise EvidenceCollectionError("artifact member size does not match its header")
            members.append({
                "path": path, "size_bytes": actual, "sha256": digest.hexdigest(),
                "digest_origin": "COLLECTOR_COMPUTED",
            })
    members.sort(key=lambda item: item["path"])
    return {
        "zip_size_bytes": len(raw), "zip_sha256": archive_digest,
        "zip_digest_origin": "COLLECTOR_COMPUTED", "members": members,
    }


def _obj(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise EvidenceCollectionError(f"{label} must be an object")
    return value


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def collect_run_evidence(
    api: Any,
    event_payload: object,
    *,
    expected_repository: str,
    required_job_names: Iterable[str] = (),
    download_artifact_names: Iterable[str] = (),
) -> dict[str, Any]:
    """Cross-check event and API evidence; reject ambiguous or unsuccessful runs."""
    if not REPOSITORY_RE.fullmatch(expected_repository):
        raise EvidenceCollectionError("expected repository must be owner/name")
    event = _obj(event_payload, "event payload")
    if _obj(event.get("repository"), "event.repository").get("full_name") != expected_repository:
        raise EvidenceCollectionError("event repository does not match configured repository")
    event_run = _obj(event.get("workflow_run"), "event.workflow_run")
    run_id = event_run.get("id")
    if not isinstance(run_id, int) or isinstance(run_id, bool) or run_id <= 0:
        raise EvidenceCollectionError("event workflow_run.id must be a positive integer")

    run = _obj(api.get_run(run_id), "GitHub workflow run")
    if run.get("id") != run_id:
        raise EvidenceCollectionError("GitHub API returned a different workflow run ID")
    if _obj(run.get("repository"), "workflow_run.repository").get("full_name") != expected_repository:
        raise EvidenceCollectionError("workflow run repository does not match configured repository")
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        raise EvidenceCollectionError("source workflow run is not completed successfully")
    event_name = run.get("event")
    if not isinstance(event_name, str) or event_name != event_run.get("event"):
        raise EvidenceCollectionError("workflow event type differs between event and API")
    checked_out_sha = run.get("head_sha")
    if not _is_sha(checked_out_sha):
        raise EvidenceCollectionError("workflow checked-out commit SHA is invalid")
    if isinstance(run.get("head_commit"), dict):
        commit_id = run["head_commit"].get("id")
        if commit_id not in (None, checked_out_sha):
            raise EvidenceCollectionError("workflow head_commit does not match run head SHA")
    if run.get("head_branch") != event_run.get("head_branch"):
        raise EvidenceCollectionError("workflow branch differs between event and API")
    attempt = run.get("run_attempt", 1)
    if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt < 1:
        raise EvidenceCollectionError("workflow run attempt is invalid")
    if event_run.get("id") != run_id or event_run.get("head_sha") != checked_out_sha:
        raise EvidenceCollectionError("workflow run ID or checked-out SHA differs between event and API")

    source_sha = checked_out_sha
    base_sha = None
    pr_number = None
    if event_name == "pull_request":
        event_prs = event_run.get("pull_requests")
        api_prs = run.get("pull_requests")
        if not isinstance(event_prs, list) or len(event_prs) != 1:
            raise EvidenceCollectionError("pull_request event must identify exactly one PR")
        if not isinstance(api_prs, list) or len(api_prs) != 1:
            raise EvidenceCollectionError("GitHub API must identify exactly one PR for this run")
        ep = _obj(event_prs[0], "event pull request")
        ap = _obj(api_prs[0], "API pull request")
        eh = _obj(ep.get("head"), "event PR head")
        ah = _obj(ap.get("head"), "API PR head")
        eb = _obj(ep.get("base"), "event PR base")
        ab = _obj(ap.get("base"), "API PR base")
        source_sha, base_sha = ah.get("sha"), ab.get("sha")
        if not _is_sha(source_sha) or not _is_sha(base_sha):
            raise EvidenceCollectionError("PR source/base commit SHA is invalid")
        if eh.get("sha") != source_sha or eb.get("sha") != base_sha:
            raise EvidenceCollectionError("PR source/base SHA differs between event and API")
        pr_number = ap.get("number")
        if not isinstance(pr_number, int) or isinstance(pr_number, bool) or pr_number <= 0:
            raise EvidenceCollectionError("GitHub API PR number is invalid")
        if _obj(event_run.get("head_repository"), "event head_repository").get("full_name") != expected_repository:
            raise EvidenceCollectionError("fork-origin runs are not accepted")
        if _obj(run.get("head_repository"), "API head_repository").get("full_name") != expected_repository:
            raise EvidenceCollectionError("fork-origin runs are not accepted")

    jobs = api.get_jobs(run_id)
    if not isinstance(jobs, list) or not jobs or any(not isinstance(job, dict) for job in jobs):
        raise EvidenceCollectionError("GitHub API jobs collection is invalid or empty")
    ids: set[int] = set()
    by_name: dict[str, list[dict[str, Any]]] = {}
    job_records = []
    for job in jobs:
        jid, name = job.get("id"), job.get("name")
        if not isinstance(jid, int) or isinstance(jid, bool) or jid <= 0 or jid in ids:
            raise EvidenceCollectionError("workflow jobs contain an invalid or duplicate ID")
        if not isinstance(name, str) or not name:
            raise EvidenceCollectionError("workflow job has no name")
        job_sha = job.get("head_sha")
        if job_sha is not None and (not _is_sha(job_sha) or job_sha.lower() != checked_out_sha.lower()):
            raise EvidenceCollectionError(f"workflow job {name!r} head_sha does not match run head SHA")
        ids.add(jid)
        by_name.setdefault(name, []).append(job)
        steps = job.get("steps", [])
        if not isinstance(steps, list) or any(not isinstance(step, dict) for step in steps):
            raise EvidenceCollectionError(f"workflow job {name!r} has invalid steps")
        if job.get("status") != "completed" or job.get("conclusion") not in {"success", "skipped"}:
            raise EvidenceCollectionError(f"workflow job {name!r} did not complete successfully")
        job_records.append({
            "id": jid, "name": name, "status": job["status"], "conclusion": job["conclusion"],
            "started_at": job.get("started_at"), "completed_at": job.get("completed_at"),
            "runner_id": job.get("runner_id"), "runner_name": job.get("runner_name"),
            "runner_group_name": job.get("runner_group_name"), "check_run_url": job.get("check_run_url"),
            "html_url": job.get("html_url"),
            "steps": [{
                "name": step.get("name"), "number": step.get("number"),
                "status": step.get("status"), "conclusion": step.get("conclusion"),
            } for step in steps],
        })

    required = sorted(set(required_job_names))
    if any(not isinstance(name, str) or not name for name in required):
        raise EvidenceCollectionError("required job names must be non-empty strings")
    for name in required:
        matches = by_name.get(name, [])
        if len(matches) != 1 or matches[0].get("status") != "completed" or matches[0].get("conclusion") != "success":
            raise EvidenceCollectionError(f"required job {name!r} is missing, ambiguous or unsuccessful")

    artifacts = api.get_artifacts(run_id)
    if not isinstance(artifacts, list) or any(not isinstance(item, dict) for item in artifacts):
        raise EvidenceCollectionError("GitHub API artifacts collection is invalid")
    artifact_records = []
    by_artifact_name: dict[str, list[dict[str, Any]]] = {}
    artifact_ids: set[int] = set()
    for artifact in artifacts:
        aid, name = artifact.get("id"), artifact.get("name")
        if not isinstance(aid, int) or isinstance(aid, bool) or aid <= 0 or aid in artifact_ids or not isinstance(name, str) or not name:
            raise EvidenceCollectionError("artifact metadata is invalid or contains duplicate IDs")
        artifact_ids.add(aid)
        if not isinstance(artifact.get("expired", False), bool):
            raise EvidenceCollectionError("artifact expiry status is invalid")
        ref = artifact.get("workflow_run")
        if isinstance(ref, dict) and ref.get("id") not in (None, run_id):
            raise EvidenceCollectionError("artifact belongs to a different workflow run")
        by_artifact_name.setdefault(name, []).append(artifact)
        artifact_records.append({
            "id": aid, "name": name, "expired": artifact.get("expired", False),
            "size_in_bytes": artifact.get("size_in_bytes"), "created_at": artifact.get("created_at"),
            "updated_at": artifact.get("updated_at"), "expires_at": artifact.get("expires_at"),
            "api_digest": artifact.get("digest"), "digest_status": "NOT_DOWNLOADED",
        })

    records_by_id = {record["id"]: record for record in artifact_records}
    for name in sorted(set(download_artifact_names)):
        matches = by_artifact_name.get(name, [])
        if len(matches) != 1:
            raise EvidenceCollectionError(f"requested artifact {name!r} is missing or ambiguous")
        artifact = matches[0]
        if artifact.get("expired") is True:
            raise EvidenceCollectionError(f"requested artifact {name!r} has expired")
        aid = artifact["id"]
        hashes = _hash_zip_members(api.download_artifact(aid))
        reported = artifact.get("digest")
        if isinstance(reported, str) and reported.startswith("sha256:") and reported[7:].lower() != hashes["zip_sha256"]:
            raise EvidenceCollectionError(f"requested artifact {name!r} digest differs from GitHub metadata")
        records_by_id[aid].update(hashes)
        records_by_id[aid]["digest_status"] = "COLLECTOR_RECOMPUTED"

    job_records.sort(key=lambda item: (item["name"], item["id"]))
    artifact_records.sort(key=lambda item: (item["name"], item["id"]))
    hashed = any(item["digest_status"] == "COLLECTOR_RECOMPUTED" for item in artifact_records)
    return {
        "contract": "factory.github-actions-evidence",
        "contract_version": 1,
        "collection_status": "COLLECTED",
        "verification_class": "PLATFORM_METADATA_PLUS_COLLECTOR_HASHES" if hashed else "PLATFORM_METADATA_ONLY",
        "collected_at": _now(),
        "repository": expected_repository,
        "run": {
            "id": run_id, "name": run.get("name"), "workflow_id": run.get("workflow_id"),
            "path": run.get("path"), "event": event_name, "status": run.get("status"),
            "conclusion": run.get("conclusion"), "run_attempt": attempt,
            "head_branch": run.get("head_branch"), "checked_out_commit_sha": checked_out_sha,
            "source_commit_sha": source_sha, "base_commit_sha": base_sha,
            "pull_request_number": pr_number, "created_at": run.get("created_at"),
            "run_started_at": run.get("run_started_at"), "updated_at": run.get("updated_at"),
            "html_url": run.get("html_url"),
        },
        "required_jobs": required,
        "jobs": job_records,
        "artifacts": artifact_records,
        "trust_limitations": {
            "api_metadata_source": "GitHub Actions REST API over HTTPS using a read-only token",
            "runner_identity": "NOT_AUTHENTICATED_BY_THIS_CONTRACT",
            "process_independence": "NOT_PROVEN",
            "test_semantics": "NOT_PROVEN_BY_JOB_CONCLUSION_ALONE",
            "artifact_execution": "NO_ARTIFACTS_REQUIRED; this evidence flow reads plain-text job logs and does not download or execute Actions artifacts",
            "scope": "read-only run/job/artifact metadata; semantic JUnit summaries are rechecked from bounded source job logs",
        },
    }


def _write_json(path: str, value: dict[str, Any]) -> None:
    target = os.path.abspath(path)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    temporary = target + ".tmp"
    with open(temporary, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
    os.replace(temporary, target)


def _load_event(path: str) -> dict[str, Any]:
    try:
        with open(path, "rb") as stream:
            raw = stream.read(MAX_JSON_BYTES + 1)
    except OSError:
        raise EvidenceCollectionError("GitHub event payload file cannot be read") from None
    if len(raw) > MAX_JSON_BYTES:
        raise EvidenceCollectionError("GitHub event payload exceeds the configured size limit")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise EvidenceCollectionError("GitHub event payload is invalid UTF-8 JSON") from None
    return _obj(value, "event payload")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event-file", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--require-job", action="append", default=[])
    parser.add_argument("--artifact-name", action="append", default=[])
    args = parser.parse_args(argv)
    try:
        event = _load_event(args.event_file)
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        api = GitHubActionsAPI(args.repository, token or "")
        report = collect_run_evidence(
            api, event, expected_repository=args.repository,
            required_job_names=args.require_job,
            download_artifact_names=args.artifact_name,
        )
        _write_json(args.output, report)
        print(f"Evidence collected for workflow run {report['run']['id']} ({report['verification_class']}).")
        return 0
    except EvidenceCollectionError as exc:
        run_id = None
        try:
            payload = _load_event(args.event_file)
            run_obj = payload.get("workflow_run", {})
            if isinstance(run_obj, dict):
                run_id = run_obj.get("id")
        except EvidenceCollectionError:
            pass
        rejection = {
            "contract": "factory.github-actions-evidence",
            "contract_version": 1,
            "collection_status": "REJECTED",
            "verification_class": "NONE",
            "collected_at": _now(),
            "repository": args.repository,
            "run_id": run_id,
            "error": str(exc),
            "trust_limitations": {
                "runner_identity": "NOT_AUTHENTICATED_BY_THIS_CONTRACT",
                "process_independence": "NOT_PROVEN",
            },
        }
        try:
            _write_json(args.output, rejection)
        except OSError:
            print("Evidence collection rejected; output report could not be written.", file=sys.stderr)
        print(f"Evidence collection rejected: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
