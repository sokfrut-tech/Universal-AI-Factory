"""Offline security and contract tests for the GitHub Actions evidence collector."""
import io
import json
import sys
import unittest
from urllib.request import Request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from collect_github_actions_evidence import (
    EvidenceCollectionError,
    collect_run_evidence,
    _StripCrossHostAuthorization,
)


REPO = "sokfrut-tech/Universal-AI-Factory"
SHA = "a" * 40


class FakeResponse:
    def __init__(self, value):
        self.data = value if isinstance(value, bytes) else json.dumps(value).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit=-1):
        return self.data if limit < 0 else self.data[:limit]


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.run = {
            "id": 123,
            "repository": {"full_name": REPO},
            "head_sha": SHA,
            "status": "completed",
            "conclusion": "success",
            "event": "pull_request",
            "name": "UPKB validation",
            "path": ".github/workflows/upkb-validation.yml",
            "run_attempt": 1,
        }
        self.jobs = {"jobs": [
            {"id": 10, "name": "validate", "status": "completed",
             "conclusion": "success", "head_sha": SHA},
            {"id": 11, "name": "tests", "status": "completed",
             "conclusion": "success", "head_sha": SHA},
        ]}
        self.responses = [self.run, self.jobs]

    def opener(self, request, timeout=30):
        if not self.responses:
            raise AssertionError("unexpected network request")
        return FakeResponse(self.responses.pop(0))

    def collect(self):
        return collect_run_evidence(
            REPO, 123, SHA, {"validate", "tests"}, "test-token",
            opener=self.opener,
        )

    def test_collects_exact_run_and_required_jobs(self):
        result = self.collect()
        self.assertEqual(result["head_sha"], SHA)
        self.assertEqual(result["run_conclusion"], "success")
        self.assertEqual(
            [job["name"] for job in result["required_jobs"]],
            ["tests", "validate"],
        )
        self.assertEqual(result["verification_class"], "OBSERVED_CI_METADATA_ONLY")
        self.assertEqual(result["evidence_class"], "GITHUB_API_OBSERVED")

    def test_rejects_wrong_repository(self):
        self.run["repository"]["full_name"] = "attacker/other"
        with self.assertRaisesRegex(EvidenceCollectionError, "repository mismatch"):
            self.collect()

    def test_rejects_wrong_commit(self):
        self.run["head_sha"] = "b" * 40
        with self.assertRaisesRegex(EvidenceCollectionError, "head SHA mismatch"):
            self.collect()

    def test_rejects_incomplete_or_failed_run(self):
        self.run["conclusion"] = "failure"
        with self.assertRaisesRegex(EvidenceCollectionError, "not completed successfully"):
            self.collect()

    def test_rejects_unexpected_event(self):
        self.run["event"] = "issue_comment"
        with self.assertRaisesRegex(EvidenceCollectionError, "event is not allowed"):
            self.collect()

    def test_rejects_missing_required_job(self):
        self.jobs["jobs"].pop()
        with self.assertRaisesRegex(EvidenceCollectionError, "missing required jobs"):
            self.collect()

    def test_rejects_failed_required_job(self):
        self.jobs["jobs"][0]["conclusion"] = "failure"
        with self.assertRaisesRegex(EvidenceCollectionError, "did not succeed"):
            self.collect()

    def test_rejects_job_commit_mismatch(self):
        self.jobs["jobs"][0]["head_sha"] = "b" * 40
        with self.assertRaisesRegex(EvidenceCollectionError, "job SHA mismatch"):
            self.collect()

    def test_rejects_duplicate_job_names(self):
        self.jobs["jobs"].append(dict(self.jobs["jobs"][0]))
        with self.assertRaisesRegex(EvidenceCollectionError, "duplicate workflow job"):
            self.collect()

    def test_rejects_missing_token_and_invalid_context(self):
        with self.assertRaisesRegex(EvidenceCollectionError, "token are required"):
            collect_run_evidence(REPO, 123, SHA, {"tests"}, "", opener=self.opener)
        with self.assertRaisesRegex(EvidenceCollectionError, "full 40-character"):
            collect_run_evidence(REPO, 123, "short", {"tests"}, "token", opener=self.opener)

    def test_artifact_digest_is_computed_from_downloaded_bytes(self):
        archive = b"PK\\x03\\x04synthetic-zip-bytes"
        artifact = {
            "id": 77, "name": "test-report", "expired": False,
            "workflow_run": {"id": 123},
        }
        self.responses = [
            self.run, self.jobs, {"artifacts": [artifact]}, archive,
        ]
        result = collect_run_evidence(
            REPO, 123, SHA, {"validate"}, "test-token",
            artifact_names={"test-report"}, opener=self.opener,
        )
        import hashlib
        self.assertEqual(result["artifacts"][0]["sha256"], hashlib.sha256(archive).hexdigest())
        self.assertEqual(result["artifacts"][0]["digest_origin"], "COLLECTOR_COMPUTED")

    def test_rejects_artifact_from_another_run(self):
        artifact = {
            "id": 77, "name": "test-report", "expired": False,
            "workflow_run": {"id": 999},
        }
        self.responses = [self.run, self.jobs, {"artifacts": [artifact]}]
        with self.assertRaisesRegex(EvidenceCollectionError, "run binding mismatch"):
            collect_run_evidence(
                REPO, 123, SHA, {"validate"}, "test-token",
                artifact_names={"test-report"}, opener=self.opener,
            )


    def test_cross_host_artifact_redirect_drops_bearer_token(self):
        handler = _StripCrossHostAuthorization()
        request = Request("https://api.github.com/repos/example/repo/artifact")
        request.add_header("Authorization", "Bearer secret-token")
        redirected = handler.redirect_request(
            request, None, 302, "Found", {}, "https://objects.example-cdn.test/archive.zip"
        )
        self.assertIsNotNone(redirected)
        self.assertIsNone(redirected.get_header("Authorization"))

    def test_same_host_redirect_preserves_authorization(self):
        handler = _StripCrossHostAuthorization()
        request = Request("https://api.github.com/repos/example/repo/artifact")
        request.add_header("Authorization", "Bearer secret-token")
        redirected = handler.redirect_request(
            request, None, 302, "Found", {}, "https://api.github.com/repos/example/repo/archive"
        )
        self.assertEqual(redirected.get_header("Authorization"), "Bearer secret-token")

    def test_rejects_expired_artifact(self):
        artifact = {
            "id": 77, "name": "test-report", "expired": True,
            "workflow_run": {"id": 123},
        }
        self.responses = [self.run, self.jobs, {"artifacts": [artifact]}]
        with self.assertRaisesRegex(EvidenceCollectionError, "expired"):
            collect_run_evidence(
                REPO, 123, SHA, {"validate"}, "test-token",
                artifact_names={"test-report"}, opener=self.opener,
            )


if __name__ == "__main__":
    unittest.main()
