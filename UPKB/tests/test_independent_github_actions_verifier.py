"""Adversarial tests for the separate read-only verifier job."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from verify_github_actions_evidence import (  # noqa: E402
    IndependentVerificationError,
    verify_collected_evidence,
)

REPO = "sokfrut-tech/Universal-AI-Factory"
MERGE_SHA = "a" * 40
SOURCE_SHA = "b" * 40
BASE_SHA = "c" * 40


class FakeAPI:
    def __init__(self):
        self.runs = {
            123: {
                "id": 123, "name": "UPKB validation", "workflow_id": 77,
                "path": ".github/workflows/upkb-validation.yml",
                "event": "pull_request", "status": "completed", "conclusion": "success",
                "run_attempt": 1, "head_branch": "feature/test", "head_sha": MERGE_SHA,
                "head_commit": {"id": MERGE_SHA}, "repository": {"full_name": REPO},
                "head_repository": {"full_name": REPO},
                "pull_requests": [{
                    "number": 9, "head": {"sha": SOURCE_SHA}, "base": {"sha": BASE_SHA},
                }],
            },
            900: {
                "id": 900, "name": "Trusted GitHub Actions Evidence Collector",
                "event": "workflow_run", "status": "in_progress", "conclusion": None,
                "repository": {"full_name": REPO},
            },
        }
        self.jobs = {
            123: [{
                "id": 301, "name": "validate", "status": "completed",
                "conclusion": "success", "runner_id": 11,
            }],
            900: [
                {"id": 901, "name": "collect", "status": "completed",
                 "conclusion": "success", "runner_id": 22},
                {"id": 902, "name": "verify", "status": "in_progress",
                 "conclusion": None, "runner_id": 33},
            ],
        }

    def get_run(self, run_id):
        return dict(self.runs[run_id])

    def get_jobs(self, run_id):
        return [dict(item) for item in self.jobs[run_id]]


def event_payload() -> dict:
    return {
        "repository": {"full_name": REPO},
        "workflow_run": {
            "id": 123, "event": "pull_request", "head_branch": "feature/test",
            "head_sha": MERGE_SHA, "head_repository": {"full_name": REPO},
            "pull_requests": [{
                "number": 9, "head": {"sha": SOURCE_SHA}, "base": {"sha": BASE_SHA},
            }],
        },
    }


def evidence_report() -> dict:
    return {
        "contract": "factory.github-actions-evidence",
        "contract_version": 1,
        "collection_status": "COLLECTED",
        "verification_class": "PLATFORM_METADATA_ONLY",
        "collected_at": "2026-12-15T10:03:00Z",
        "repository": REPO,
        "run_id": 123,
        "run": {
            "id": 123, "name": "UPKB validation", "workflow_id": 77,
            "path": ".github/workflows/upkb-validation.yml",
            "event": "pull_request", "status": "completed", "conclusion": "success",
            "run_attempt": 1, "head_branch": "feature/test",
            "checked_out_commit_sha": MERGE_SHA, "source_commit_sha": SOURCE_SHA,
            "base_commit_sha": BASE_SHA, "pull_request_number": 9,
            "created_at": None, "run_started_at": None, "updated_at": None,
            "html_url": None,
        },
        "required_jobs": ["validate"],
        "jobs": [{
            "id": 301, "name": "validate", "status": "completed",
            "conclusion": "success", "started_at": None, "completed_at": None,
            "runner_id": 11, "runner_name": "ubuntu", "runner_group_name": "GitHub Actions",
            "check_run_url": None, "html_url": None, "steps": [],
        }],
        "artifacts": [],
        "trust_limitations": {
            "api_metadata_source": "GitHub Actions REST API over HTTPS using a read-only token",
            "runner_identity": "NOT_AUTHENTICATED_BY_THIS_CONTRACT",
            "process_independence": "NOT_PROVEN",
            "test_semantics": "NOT_PROVEN_BY_JOB_CONCLUSION_ALONE",
            "artifact_execution": "NEVER_EXECUTED; downloaded ZIP members are hashed in memory only",
            "scope": "read-only run/job/artifact metadata and optional bounded artifact hashing",
        },
    }


class IndependentVerifierTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeAPI()
        self.event = event_payload()
        self.report = evidence_report()

    def verify(self, **overrides):
        args = {
            "repository": REPO,
            "observer_run_id": 900,
            "required_source_job": "validate",
        }
        args.update(overrides)
        return verify_collected_evidence(self.api, self.event, self.report, **args)

    def test_passes_only_after_fresh_api_recheck_and_three_runner_ids(self):
        result = self.verify()
        self.assertEqual(result["verification_status"], "PASS")
        self.assertEqual(
            result["verification_class"],
            "PLATFORM_METADATA_RECHECK_AND_RUNNER_SEPARATION",
        )
        self.assertTrue(result["runner_separation"]["distinct_platform_runner_ids"])
        self.assertEqual(
            [11, 22, 33],
            [
                result["runner_separation"]["source_runner_id"],
                result["runner_separation"]["collector_runner_id"],
                result["runner_separation"]["verifier_runner_id"],
            ],
        )
        schema = json.loads(
            (ROOT / "SCHEMA" / "independent_verification_result.schema.json").read_text(encoding="utf-8")
        )
        errors = list(Draft202012Validator(
            schema, format_checker=FormatChecker()
        ).iter_errors(result))
        self.assertEqual([], errors)

    def test_rejects_collector_report_commit_tampering(self):
        self.report["run"]["checked_out_commit_sha"] = "d" * 40
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_collector_report_source_sha_tampering(self):
        self.report["run"]["source_commit_sha"] = "e" * 40
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_event_api_pr_source_disagreement(self):
        self.api.runs[123]["pull_requests"][0]["head"]["sha"] = "f" * 40
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_missing_source_job_inventory_entry(self):
        self.report["jobs"] = []
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_source_job_failure(self):
        self.api.jobs[123][0]["conclusion"] = "failure"
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_missing_or_ambiguous_required_job(self):
        self.api.jobs[123][0]["name"] = "other"
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_reused_runner_id_between_executor_and_collector(self):
        self.api.jobs[900][0]["runner_id"] = 11
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_reused_runner_id_between_collector_and_verifier(self):
        self.api.jobs[900][1]["runner_id"] = 22
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_missing_platform_runner_id(self):
        self.api.jobs[123][0]["runner_id"] = None
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_unfinished_or_unsuccessful_collector_job(self):
        self.api.jobs[900][0]["conclusion"] = "failure"
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_verifier_not_actively_running(self):
        self.api.jobs[900][1]["status"] = "queued"
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_wrong_observer_repository_or_event(self):
        self.api.runs[900]["repository"] = {"full_name": "attacker/repo"}
        with self.assertRaises(IndependentVerificationError):
            self.verify()
        self.api = FakeAPI()
        self.api.runs[900]["event"] = "push"
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_non_collected_report(self):
        self.report["collection_status"] = "REJECTED"
        self.report["verification_class"] = "NONE"
        self.report["error"] = "collector failed"
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_source_and_observer_run_id_alias(self):
        with self.assertRaises(IndependentVerificationError):
            self.verify(observer_run_id=123)


if __name__ == "__main__":
    unittest.main()
