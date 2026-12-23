"""Positive and adversarial tests for the GitHub Actions evidence collector."""
from __future__ import annotations

import hashlib
import io
import sys
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

from collect_github_actions_evidence import (  # noqa: E402
    EvidenceCollectionError,
    USER_AGENT,
    _SafeGitHubRedirectHandler,
    _hash_zip_members,
    _safe_redirect_host,
    collect_run_evidence,
)

REPO = "sokfrut-tech/Universal-AI-Factory"
MERGE_SHA = "a" * 40
SOURCE_SHA = "b" * 40
BASE_SHA = "c" * 40


def make_zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return buffer.getvalue()


class FakeAPI:
    def __init__(self):
        self.run = {
            "id": 123,
            "name": "UPKB validation",
            "workflow_id": 77,
            "path": ".github/workflows/upkb-validation.yml",
            "event": "pull_request",
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
            "head_branch": "feature/test",
            "head_sha": MERGE_SHA,
            "head_commit": {"id": MERGE_SHA},
            "repository": {"full_name": REPO},
            "head_repository": {"full_name": REPO},
            "pull_requests": [{
                "number": 9,
                "head": {"sha": SOURCE_SHA},
                "base": {"sha": BASE_SHA},
            }],
            "created_at": "2026-12-15T10:00:00Z",
            "run_started_at": "2026-12-15T10:01:00Z",
            "updated_at": "2026-12-15T10:03:00Z",
            "html_url": "https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/123",
        }
        self.jobs = [{
            "id": 321,
            "name": "validate",
            "status": "completed",
            "conclusion": "success",
            "runner_id": 9,
            "runner_name": "GitHub Actions 1",
            "check_run_url": "https://api.github.com/repos/example/check-runs/1",
            "steps": [{
                "name": "Run tests", "number": 3,
                "status": "completed", "conclusion": "success",
            }],
        }]
        self.artifacts = []
        self.downloads: dict[int, bytes] = {}

    def get_run(self, run_id):
        return dict(self.run)

    def get_jobs(self, run_id):
        return list(self.jobs)

    def get_artifacts(self, run_id):
        return list(self.artifacts)

    def download_artifact(self, artifact_id):
        return self.downloads[artifact_id]


def make_event() -> dict:
    return {
        "repository": {"full_name": REPO},
        "workflow_run": {
            "id": 123,
            "name": "UPKB validation",
            "event": "pull_request",
            "status": "completed",
            "conclusion": "success",
            "head_branch": "feature/test",
            "head_sha": MERGE_SHA,
            "head_repository": {"full_name": REPO},
            "pull_requests": [{
                "number": 9,
                "head": {"sha": SOURCE_SHA},
                "base": {"sha": BASE_SHA},
            }],
        },
    }


class CollectorRedirectSecurityTests(unittest.TestCase):
    def test_rejects_untrusted_and_non_default_port_redirects(self):
        self.assertFalse(_safe_redirect_host("http://productionresultssa1.blob.core.windows.net/logs"))
        self.assertFalse(_safe_redirect_host("https://evil.example/logs"))
        self.assertFalse(_safe_redirect_host("https://productionresultssa1.blob.core.windows.net:9443/logs"))
        self.assertFalse(_safe_redirect_host("https://productionresultssa1.blob.core.windows.net:not-a-port/logs"))
        self.assertFalse(_safe_redirect_host("https://user:pass@productionresultssa1.blob.core.windows.net/logs"))

    def test_redirect_does_not_forward_bearer_authorization(self):
        source = urllib.request.Request(
            "https://api.github.com/repos/example/repo/actions/jobs/123/logs",
            headers={"Authorization": "Bearer SECRET_GITHUB_TOKEN"},
            method="GET",
        )
        target = "https://productionresultssa1.blob.core.windows.net/actions/logs/signed"
        redirected = _SafeGitHubRedirectHandler().redirect_request(
            source, None, 302, "Found", {}, target
        )
        headers = {key.lower(): value for key, value in redirected.header_items()}
        self.assertNotIn("authorization", headers)
        self.assertEqual(headers.get("user-agent"), USER_AGENT)

    def test_redirect_handler_rejects_untrusted_target(self):
        handler = _SafeGitHubRedirectHandler()
        source = urllib.request.Request("https://api.github.com/actions/jobs/123/logs")
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(
                source, None, 302, "Found", {}, "https://evil.example/logs"
            )

    def test_cross_host_artifact_redirect_strips_credentials(self):
        source = urllib.request.Request(
            "https://api.github.com/repos/example/repo/actions/artifacts/77/zip",
            headers={
                "Authorization": "Bearer SECRET_GITHUB_TOKEN",
                "Cookie": "session=secret",
                "Proxy-Authorization": "Basic secret",
            },
            method="GET",
        )
        for target in (
            "https://pipelinesghubeus1.actions.githubusercontent.com/artifact.zip",
            "https://objects.githubusercontent.com/artifact.zip",
        ):
            redirected = _SafeGitHubRedirectHandler().redirect_request(
                source, None, 302, "Found", {}, target
            )
            headers = {key.lower(): value for key, value in redirected.header_items()}
            self.assertNotIn("authorization", headers)
            self.assertNotIn("cookie", headers)
            self.assertNotIn("proxy-authorization", headers)
            self.assertEqual(headers.get("user-agent"), USER_AGENT)
        with self.assertRaises(urllib.error.URLError):
            _SafeGitHubRedirectHandler().redirect_request(
                source, None, 302, "Found", {}, "https://objects.example-cdn.test/archive.zip"
            )

    def test_same_host_redirect_fails_closed_without_forwarding_credentials(self):
        source = urllib.request.Request(
            "https://api.github.com/repos/example/repo/actions/artifacts/77/zip",
            headers={"Authorization": "Bearer SECRET_GITHUB_TOKEN"},
            method="GET",
        )
        redirected = _SafeGitHubRedirectHandler().redirect_request(
            source, None, 302, "Found", {}, "https://api.github.com/repos/example/repo/archive"
        )
        headers = {key.lower(): value for key, value in redirected.header_items()}
        self.assertNotIn("authorization", headers)
        self.assertEqual(headers.get("user-agent"), USER_AGENT)


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeAPI()
        self.event = make_event()

    def collect(self, **kwargs):
        return collect_run_evidence(
            self.api, self.event, expected_repository=REPO,
            required_job_names=["validate"], **kwargs,
        )

    def assert_report_schema(self, report):
        import json
        schema_path = Path(__file__).resolve().parents[1] / "SCHEMA" / "github_actions_evidence.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        errors = list(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(report))
        self.assertEqual([], errors)

    def test_collects_api_metadata_and_distinguishes_pr_and_checkout_sha(self):
        report = self.collect()
        self.assertEqual(report["collection_status"], "COLLECTED")
        self.assertEqual(report["run"]["checked_out_commit_sha"], MERGE_SHA)
        self.assertEqual(report["run"]["source_commit_sha"], SOURCE_SHA)
        self.assertEqual(report["run"]["base_commit_sha"], BASE_SHA)
        self.assertEqual(report["verification_class"], "PLATFORM_METADATA_ONLY")
        self.assertEqual(report["jobs"][0]["conclusion"], "success")
        self.assertEqual(report["trust_limitations"]["process_independence"], "NOT_PROVEN")
        self.assert_report_schema(report)

    def test_rejects_mismatched_event_repository(self):
        self.event["repository"]["full_name"] = "attacker/fork"
        with self.assertRaises(EvidenceCollectionError):
            self.collect()

    def test_rejects_wrong_api_run_id(self):
        self.api.run["id"] = 999
        with self.assertRaises(EvidenceCollectionError):
            self.collect()

    def test_rejects_non_successful_source_run(self):
        self.api.run["conclusion"] = "failure"
        with self.assertRaises(EvidenceCollectionError):
            self.collect()

    def test_rejects_in_progress_job_even_when_run_claims_success(self):
        self.api.jobs[0]["status"] = "in_progress"
        self.api.jobs[0]["conclusion"] = None
        with self.assertRaises(EvidenceCollectionError):
            self.collect()

    def test_rejects_missing_required_job(self):
        with self.assertRaises(EvidenceCollectionError):
            collect_run_evidence(
                self.api, self.event, expected_repository=REPO,
                required_job_names=["nonexistent"],
            )

    def test_rejects_failed_job(self):
        self.api.jobs[0]["conclusion"] = "failure"
        with self.assertRaises(EvidenceCollectionError):
            self.collect()

    def test_rejects_pr_source_sha_disagreement(self):
        self.api.run["pull_requests"][0]["head"]["sha"] = "d" * 40
        with self.assertRaises(EvidenceCollectionError):
            self.collect()

    def test_rejects_ambiguous_multiple_prs(self):
        self.event["workflow_run"]["pull_requests"].append(self.event["workflow_run"]["pull_requests"][0])
        with self.assertRaises(EvidenceCollectionError):
            self.collect()

    def test_rejects_fork_origin_run(self):
        self.api.run["head_repository"]["full_name"] = "someone/fork"
        with self.assertRaises(EvidenceCollectionError):
            self.collect()

    def test_hashes_artifact_zip_and_members_from_downloaded_bytes(self):
        payload = make_zip({"reports/test.txt": b"verified bytes", "summary.json": b"{}"})
        self.api.artifacts = [{
            "id": 777, "name": "evidence", "expired": False,
            "size_in_bytes": len(payload), "workflow_run": {"id": 123},
        }]
        self.api.downloads[777] = payload
        report = self.collect(download_artifact_names=["evidence"])
        artifact = report["artifacts"][0]
        self.assertEqual(artifact["digest_status"], "COLLECTOR_RECOMPUTED")
        self.assertEqual(artifact["zip_sha256"], hashlib.sha256(payload).hexdigest())
        member = next(item for item in artifact["members"] if item["path"] == "reports/test.txt")
        self.assertEqual(member["sha256"], hashlib.sha256(b"verified bytes").hexdigest())
        self.assertEqual(report["verification_class"], "PLATFORM_METADATA_PLUS_COLLECTOR_HASHES")
        self.assert_report_schema(report)

    def test_rejects_missing_requested_artifact(self):
        with self.assertRaises(EvidenceCollectionError):
            self.collect(download_artifact_names=["missing"])

    def test_rejects_expired_requested_artifact(self):
        self.api.artifacts = [{
            "id": 778, "name": "evidence", "expired": True,
            "workflow_run": {"id": 123},
        }]
        with self.assertRaises(EvidenceCollectionError):
            self.collect(download_artifact_names=["evidence"])

    def test_rejects_zip_path_traversal(self):
        with self.assertRaises(EvidenceCollectionError):
            _hash_zip_members(make_zip({"../escape.txt": b"no"}))

    def test_rejects_corrupted_zip(self):
        with self.assertRaises(EvidenceCollectionError):
            _hash_zip_members(b"not a zip")

    def test_rejects_artifact_digest_mismatch(self):
        payload = make_zip({"ok.txt": b"bytes"})
        self.api.artifacts = [{
            "id": 779, "name": "evidence", "expired": False,
            "digest": "sha256:" + ("0" * 64), "workflow_run": {"id": 123},
        }]
        self.api.downloads[779] = payload
        with self.assertRaises(EvidenceCollectionError):
            self.collect(download_artifact_names=["evidence"])

    def test_rejects_job_head_sha_mismatch(self):
        self.api.jobs[0]["head_sha"] = "f" * 40
        with self.assertRaisesRegex(EvidenceCollectionError, "head_sha"):
            self.collect()

    def test_rejects_duplicate_required_job_names(self):
        dup = dict(self.api.jobs[0], id=9999)
        self.api.jobs.append(dup)
        with self.assertRaisesRegex(EvidenceCollectionError, "ambiguous"):
            self.collect()

    def test_rejects_artifact_from_another_workflow_run(self):
        self.api.artifacts = [{
            "id": 780, "name": "evidence", "expired": False,
            "workflow_run": {"id": 999},
        }]
        with self.assertRaisesRegex(EvidenceCollectionError, "different workflow run"):
            self.collect()


if __name__ == "__main__":
    unittest.main()
