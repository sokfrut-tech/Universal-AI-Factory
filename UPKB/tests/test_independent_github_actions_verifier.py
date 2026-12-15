"""Adversarial tests for the separate read-only verifier job."""
from __future__ import annotations

import hashlib
import io
import json
import sys
import unittest
import zipfile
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
        self.artifacts = {123: []}
        self.downloads = {}

    def get_run(self, run_id):
        return dict(self.runs[run_id])

    def get_jobs(self, run_id):
        return [dict(item) for item in self.jobs[run_id]]

    def get_artifacts(self, run_id):
        return list(self.artifacts[run_id])

    def download_artifact(self, artifact_id):
        return self.downloads[artifact_id]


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
        self.install_reports()

    @staticmethod
    def junit_xml(suite_name, count, *, failure=False, skipped=False, dtd=False):
        cases = []
        for index in range(count):
            outcome = ""
            if failure and index == 0:
                outcome = '<failure type="AssertionError" message="test failed"/>'
            elif skipped and index == 0:
                outcome = '<skipped message="test skipped"/>'
            cases.append(
                f'<testcase classname="{suite_name}.Tests" name="test_{index}">{outcome}</testcase>'
            )
        root = (
            f'<testsuite name="{suite_name}" tests="{count}" '
            f'failures="{1 if failure else 0}" errors="0" '
            f'skipped="{1 if skipped else 0}">'
            + "".join(cases)
            + "</testsuite>"
        )
        xml = f'<testsuites tests="{count}" failures="{1 if failure else 0}" errors="0" skipped="{1 if skipped else 0}">{root}</testsuites>'
        if dtd:
            xml = '<!DOCTYPE testsuites [<!ENTITY x "x">]>' + xml
        return xml.encode("utf-8")

    @staticmethod
    def make_zip(files):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, payload in files.items():
                archive.writestr(name, payload)
        return output.getvalue()

    def install_reports(
        self,
        *,
        required_source_job="validate",
        reports=None,
        omit=None,
        failure_report=None,
        skipped_report=None,
        dtd_report=None,
    ):
        if required_source_job == "validate":
            artifact_name = "upkb-semantic-test-reports"
            files = {
                "upkb-contract-tests.xml": self.junit_xml("upkb", 100),
                "worker-contract-tests.xml": self.junit_xml("worker", 5),
            }
        else:
            artifact_name = "factory-semantic-test-reports"
            files = {
                "factory-core-tests.xml": self.junit_xml("factory_core", 50),
                "event-intelligence-e0.xml": self.junit_xml("event_intelligence", 10),
                "upkb-contract-tests.xml": self.junit_xml("upkb", 100),
            }
        if reports:
            files.update(reports)
        if omit:
            files.pop(omit, None)
        if failure_report:
            minimum = 100 if failure_report == "upkb-contract-tests.xml" else 5
            files[failure_report] = self.junit_xml("failure", minimum, failure=True)
        if skipped_report:
            minimum = 100 if skipped_report == "upkb-contract-tests.xml" else 5
            files[skipped_report] = self.junit_xml("skipped", minimum, skipped=True)
        if dtd_report:
            minimum = 100 if dtd_report == "upkb-contract-tests.xml" else 5
            files[dtd_report] = self.junit_xml("dtd", minimum, dtd=True)

        raw_zip = self.make_zip(files)
        zip_sha = hashlib.sha256(raw_zip).hexdigest()
        artifact_id = 401 if required_source_job == "validate" else 402
        metadata = {
            "id": artifact_id,
            "name": artifact_name,
            "expired": False,
            "size_in_bytes": len(raw_zip),
            "digest": "sha256:" + zip_sha,
            "workflow_run": {"id": 123},
        }
        self.api.artifacts[123] = [metadata]
        self.api.downloads[artifact_id] = raw_zip

        members = [
            {
                "path": name,
                "size_bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
                "digest_origin": "COLLECTOR_COMPUTED",
            }
            for name, payload in sorted(files.items())
        ]
        self.report["verification_class"] = "PLATFORM_METADATA_PLUS_COLLECTOR_HASHES"
        self.report["artifacts"] = [{
            "id": artifact_id,
            "name": artifact_name,
            "expired": False,
            "size_in_bytes": len(raw_zip),
            "created_at": "2026-12-15T10:00:00Z",
            "updated_at": "2026-12-15T10:01:00Z",
            "expires_at": "2027-01-14T10:00:00Z",
            "api_digest": "sha256:" + zip_sha,
            "digest_status": "COLLECTOR_RECOMPUTED",
            "zip_size_bytes": len(raw_zip),
            "zip_sha256": zip_sha,
            "zip_digest_origin": "COLLECTOR_COMPUTED",
            "members": members,
        }]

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
            "PLATFORM_METADATA_RUNNER_SEPARATION_AND_JUNIT_RECHECK",
        )
        self.assertEqual(result["semantic_tests"]["status"], "PASS")
        self.assertEqual(result["semantic_tests"]["artifact_name"], "upkb-semantic-test-reports")
        self.assertEqual(result["semantic_tests"]["total_tests"], 105)
        self.assertEqual(result["semantic_tests"]["failures"], 0)
        self.assertEqual(result["semantic_tests"]["errors"], 0)
        self.assertEqual(result["semantic_tests"]["skipped"], 0)
        self.assertEqual(
            {item["path"] for item in result["semantic_tests"]["reports"]},
            {"upkb-contract-tests.xml", "worker-contract-tests.xml"},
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


    def test_rejects_missing_semantic_test_artifact(self):
        self.api.artifacts[123] = []
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_collector_and_verifier_artifact_digest_mismatch(self):
        self.report["artifacts"][0]["zip_sha256"] = "0" * 64
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_junit_report_with_failure_or_skip(self):
        self.install_reports(failure_report="upkb-contract-tests.xml")
        with self.assertRaises(IndependentVerificationError):
            self.verify()
        self.install_reports(skipped_report="upkb-contract-tests.xml")
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_missing_required_junit_report(self):
        self.install_reports(omit="worker-contract-tests.xml")
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_junit_report_below_reviewed_minimum(self):
        self.install_reports(reports={
            "upkb-contract-tests.xml": self.junit_xml("upkb", 99)
        })
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_zip_path_traversal(self):
        self.install_reports(reports={
            "../unexpected.xml": self.junit_xml("escape", 5)
        })
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_duplicate_zip_members(self):
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("upkb-contract-tests.xml", self.junit_xml("upkb", 100))
            archive.writestr("upkb-contract-tests.xml", self.junit_xml("upkb-second", 100))
            archive.writestr("worker-contract-tests.xml", self.junit_xml("worker", 5))
        duplicate_zip = raw.getvalue()
        self.api.downloads[401] = duplicate_zip
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_inconsistent_junit_root_counts(self):
        report = self.junit_xml("upkb", 100).replace(
            b'<testsuites tests="100"',
            b'<testsuites tests="99"',
            1,
        )
        self.install_reports(reports={"upkb-contract-tests.xml": report})
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_expired_or_cross_run_semantic_artifact(self):
        self.api.artifacts[123][0]["expired"] = True
        with self.assertRaises(IndependentVerificationError):
            self.verify()
        self.api.artifacts[123][0]["expired"] = False
        self.api.artifacts[123][0]["workflow_run"]["id"] = 901
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_github_artifact_digest_mismatch(self):
        self.api.artifacts[123][0]["digest"] = "sha256:" + ("0" * 64)
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rejects_source_workflow_path_or_required_job_mismatch(self):
        self.api.runs[123]["path"] = ".github/workflows/attacker.yml"
        with self.assertRaises(IndependentVerificationError):
            self.verify()
        self.api.runs[123]["path"] = ".github/workflows/upkb-validation.yml"
        with self.assertRaises(IndependentVerificationError):
            self.verify(required_source_job="core-tests")

    def test_rejects_junit_dtd_and_entity_declarations(self):
        self.install_reports(dtd_report="upkb-contract-tests.xml")
        with self.assertRaises(IndependentVerificationError):
            self.verify()

    def test_rechecks_factory_core_workflow_report_set(self):
        self.api.runs[123]["name"] = "Factory Core & Scientific Center Tests"
        self.api.runs[123]["path"] = ".github/workflows/factory-core-tests.yml"
        self.api.jobs[123] = [{
            "id": 302, "name": "core-tests", "status": "completed",
            "conclusion": "success", "runner_id": 11,
        }]
        self.report["run"]["name"] = "Factory Core & Scientific Center Tests"
        self.report["run"]["path"] = ".github/workflows/factory-core-tests.yml"
        self.report["required_jobs"] = ["core-tests"]
        self.report["jobs"] = [{
            "id": 302, "name": "core-tests", "status": "completed",
            "conclusion": "success", "started_at": None, "completed_at": None,
            "runner_id": 11, "runner_name": "ubuntu", "runner_group_name": "GitHub Actions",
            "check_run_url": None, "html_url": None, "steps": [],
        }]
        self.install_reports(required_source_job="core-tests")
        result = self.verify(required_source_job="core-tests")
        self.assertEqual(result["semantic_tests"]["artifact_name"], "factory-semantic-test-reports")
        self.assertEqual(result["semantic_tests"]["total_tests"], 160)
        self.assertEqual(
            {item["path"] for item in result["semantic_tests"]["reports"]},
            {
                "factory-core-tests.xml",
                "event-intelligence-e0.xml",
                "upkb-contract-tests.xml",
            },
        )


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
