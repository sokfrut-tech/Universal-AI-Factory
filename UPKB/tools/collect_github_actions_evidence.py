"""Read-only GitHub Actions evidence collector.

This collector observes GitHub's REST API. It does not authenticate runner
hardware/process identity, prove verifier isolation, or certify test semantics.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
from urllib.parse import urlsplit


API_ROOT = "https://api.github.com"
MAX_ARTIFACT_BYTES = 50 * 1024 * 1024


class _StripCrossHostAuthorization(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected and urlsplit(req.full_url).netloc.lower() != urlsplit(newurl).netloc.lower():
            redirected.remove_header("Authorization")
            redirected.remove_header("authorization")
        return redirected


def _safe_urlopen(request, timeout=30):
    return build_opener(_StripCrossHostAuthorization()).open(request, timeout=timeout)


class EvidenceCollectionError(RuntimeError):
    pass


def _canonical_sha256(value: object) -> str:
    payload = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _request_json(url: str, token: str, opener=_safe_urlopen) -> dict:
    request = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Universal-AI-Factory-evidence-collector/1",
    })
    try:
        with opener(request, timeout=30) as response:
            raw = response.read(2 * 1024 * 1024 + 1)
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise EvidenceCollectionError(f"GitHub API request failed: {exc}") from exc
    if len(raw) > 2 * 1024 * 1024:
        raise EvidenceCollectionError("GitHub API response exceeds 2 MiB limit")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceCollectionError("GitHub API returned invalid JSON") from exc
    if not isinstance(value, dict):
        raise EvidenceCollectionError("GitHub API response must be an object")
    return value


def _request_bytes(url: str, token: str, opener=_safe_urlopen) -> bytes:
    request = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Universal-AI-Factory-evidence-collector/1",
    })
    try:
        with opener(request, timeout=60) as response:
            data = response.read(MAX_ARTIFACT_BYTES + 1)
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise EvidenceCollectionError(f"Artifact download failed: {exc}") from exc
    if len(data) > MAX_ARTIFACT_BYTES:
        raise EvidenceCollectionError("Artifact exceeds 50 MiB collection limit")
    return data


def collect_run_evidence(
    repository: str,
    run_id: int,
    expected_sha: str,
    required_jobs: set[str],
    token: str,
    *,
    artifact_names: set[str] | None = None,
    opener=_safe_urlopen,
) -> dict:
    if (not repository or repository.count("/") != 1
            or any(not part or not all(c.isalnum() or c in "_.-" for c in part)
                   for part in repository.split("/"))):
        raise EvidenceCollectionError("repository must be owner/name")
    if len(expected_sha) != 40 or any(c not in "0123456789abcdefABCDEF" for c in expected_sha):
        raise EvidenceCollectionError("expected_sha must be a full 40-character commit")
    if run_id <= 0 or not token:
        raise EvidenceCollectionError("positive run_id and token are required")
    if not required_jobs:
        raise EvidenceCollectionError("at least one required job must be specified")

    base = f"{API_ROOT}/repos/{repository}"
    run = _request_json(f"{base}/actions/runs/{run_id}", token, opener)
    if run.get("id") != run_id:
        raise EvidenceCollectionError("workflow run ID mismatch")
    if (run.get("repository") or {}).get("full_name", "").lower() != repository.lower():
        raise EvidenceCollectionError("workflow run repository mismatch")
    if (run.get("head_sha") or "").lower() != expected_sha.lower():
        raise EvidenceCollectionError("workflow run head SHA mismatch")
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        raise EvidenceCollectionError("workflow run is not completed successfully")
    if run.get("event") not in {"pull_request", "push", "workflow_dispatch", "workflow_run"}:
        raise EvidenceCollectionError("workflow run event is not allowed")

    jobs_payload = _request_json(
        f"{base}/actions/runs/{run_id}/jobs?per_page=100", token, opener
    )
    jobs = jobs_payload.get("jobs")
    if not isinstance(jobs, list):
        raise EvidenceCollectionError("workflow jobs response is malformed")
    observed = {}
    for job in jobs:
        if not isinstance(job, dict) or not isinstance(job.get("name"), str):
            raise EvidenceCollectionError("workflow job entry is malformed")
        name = job["name"]
        if name in observed:
            raise EvidenceCollectionError(f"duplicate workflow job name: {name}")
        observed[name] = job
    missing = required_jobs - set(observed)
    if missing:
        raise EvidenceCollectionError("missing required jobs: " + ", ".join(sorted(missing)))
    for name in sorted(required_jobs):
        job = observed[name]
        if job.get("status") != "completed" or job.get("conclusion") != "success":
            raise EvidenceCollectionError(f"required job did not succeed: {name}")
        if job.get("head_sha") and job["head_sha"].lower() != expected_sha.lower():
            raise EvidenceCollectionError(f"required job SHA mismatch: {name}")

    artifacts_result = []
    if artifact_names:
        artifacts_payload = _request_json(
            f"{base}/actions/runs/{run_id}/artifacts?per_page=100", token, opener
        )
        artifacts = artifacts_payload.get("artifacts")
        if not isinstance(artifacts, list):
            raise EvidenceCollectionError("workflow artifacts response is malformed")
        by_name = {}
        for artifact in artifacts:
            if not isinstance(artifact, dict) or not isinstance(artifact.get("name"), str):
                raise EvidenceCollectionError("workflow artifact entry is malformed")
            if artifact["name"] in by_name:
                raise EvidenceCollectionError(f"duplicate artifact name: {artifact['name']}")
            by_name[artifact["name"]] = artifact
        for name in sorted(artifact_names):
            artifact = by_name.get(name)
            if artifact is None:
                raise EvidenceCollectionError(f"required artifact is missing: {name}")
            if artifact.get("expired") is not False:
                raise EvidenceCollectionError(f"artifact is expired or expiry is unknown: {name}")
            if (artifact.get("workflow_run") or {}).get("id") != run_id:
                raise EvidenceCollectionError(f"artifact run binding mismatch: {name}")
            artifact_id = artifact.get("id")
            if not isinstance(artifact_id, int) or artifact_id <= 0:
                raise EvidenceCollectionError(f"artifact ID is invalid: {name}")
            archive = _request_bytes(
                f"{base}/actions/artifacts/{artifact_id}/zip", token, opener
            )
            if not archive:
                raise EvidenceCollectionError(f"artifact archive is empty: {name}")
            artifacts_result.append({
                "name": name,
                "artifact_id": artifact_id,
                "size_bytes": len(archive),
                "sha256": hashlib.sha256(archive).hexdigest(),
                "digest_origin": "COLLECTOR_COMPUTED",
            })

    api_observation = {"run": run, "jobs": jobs_payload}
    return {
        "contract": "factory.github-actions-evidence",
        "contract_version": 1,
        "repository": repository,
        "run_id": run_id,
        "head_sha": expected_sha.lower(),
        "event": run["event"],
        "workflow_name": run.get("name"),
        "workflow_path": run.get("path"),
        "run_attempt": run.get("run_attempt"),
        "run_status": run["status"],
        "run_conclusion": run["conclusion"],
        "required_jobs": [
            {
                "name": name,
                "id": observed[name].get("id"),
                "status": observed[name].get("status"),
                "conclusion": observed[name].get("conclusion"),
            }
            for name in sorted(required_jobs)
        ],
        "api_observation_sha256": _canonical_sha256(api_observation),
        "artifacts": artifacts_result,
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "evidence_class": "GITHUB_API_OBSERVED",
        "verification_class": "OBSERVED_CI_METADATA_ONLY",
        "limitations": [
            "GitHub API observations do not authenticate runner hardware or process identity.",
            "A successful job conclusion does not independently prove test quality or semantics.",
            "Artifact digests cover downloaded ZIP bytes, not extracted file contents.",
            "This output does not upgrade Verifier Run Manifest v1 from DECLARED_ONLY.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--required-job", action="append", default=[])
    parser.add_argument("--artifact-name", action="append", default=[])
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    try:
        result = collect_run_evidence(
            args.repository, args.run_id, args.expected_sha,
            set(args.required_job), token or "",
            artifact_names=set(args.artifact_name) or None,
        )
        with open(args.output, "w", encoding="utf-8") as handle:
            json.dump(result, handle, indent=2, sort_keys=True)
            handle.write("\n")
    except (EvidenceCollectionError, OSError) as exc:
        print(f"evidence collection blocked: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
