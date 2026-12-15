"""Positive and adversarial tests for Task Evidence v2."""
from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from validate_task_evidence_v2 import validate_task_evidence_v2  # noqa: E402

REPO = "sokfrut-tech/Universal-AI-Factory"
BASE_SHA = "1" * 40
TESTED_SHA = "a" * 40
SOURCE_SHA = "b" * 40
REPORT_SHA = "d" * 64
SOURCE_RUN_ID = 123
OBSERVER_RUN_ID = 900
REPORT_URI = f"https://github.com/{REPO}/actions/runs/{OBSERVER_RUN_ID}"


def expected_external() -> dict:
    return {
        "source_run_id": SOURCE_RUN_ID,
        "observer_run_id": OBSERVER_RUN_ID,
        "source_job_id": 1001,
        "collector_job_id": 2001,
        "verifier_job_id": 2002,
        "source_commit_sha": SOURCE_SHA,
        "checked_out_commit_sha": TESTED_SHA,
        "base_commit_sha": BASE_SHA,
        "required_source_job": "validate",
        "source_runner_id": 110,
        "collector_runner_id": 220,
        "verifier_runner_id": 330,
        "report_sha256": REPORT_SHA,
        "report_uri": REPORT_URI,
    }


def independent_result() -> dict:
    return {
        "contract": "factory.independent-verification-result",
        "contract_version": 1,
        "verification_status": "PASS",
        "verification_class": "PLATFORM_METADATA_RUNNER_SEPARATION_AND_JUNIT_RECHECK",
        "verified_at": "2026-12-15T17:00:00Z",
        "repository": REPO,
        "source_run_id": SOURCE_RUN_ID,
        "observer_run_id": OBSERVER_RUN_ID,
        "source_commit_sha": SOURCE_SHA,
        "checked_out_commit_sha": TESTED_SHA,
        "base_commit_sha": BASE_SHA,
        "required_source_job": "validate",
        "runner_separation": {
            "source_job_id": 1001,
            "source_runner_id": 110,
            "collector_job_id": 2001,
            "collector_runner_id": 220,
            "verifier_job_id": 2002,
            "verifier_runner_id": 330,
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
        "semantic_tests": {
            "artifact_id": 401,
            "artifact_name": "upkb-semantic-test-reports",
            "artifact_zip_sha256": "e" * 64,
            "github_digest_present": True,
            "reports": [
                {
                    "path": "upkb-contract-tests.xml",
                    "sha256": "f" * 64,
                    "size_bytes": 4096,
                    "tests": 100,
                    "failures": 0,
                    "errors": 0,
                    "skipped": 0,
                },
                {
                    "path": "worker-contract-tests.xml",
                    "sha256": "a" * 64,
                    "size_bytes": 1024,
                    "tests": 5,
                    "failures": 0,
                    "errors": 0,
                    "skipped": 0,
                },
            ],
            "total_tests": 105,
            "failures": 0,
            "errors": 0,
            "skipped": 0,
            "status": "PASS",
            "interpretation": "JUNIT_SUMMARIES_RECHECKED; TEST_CODE_SEMANTICS_NOT_ATTESTED",
        },
        "trust_limitations": {
            "runner_identity": "GITHUB_PLATFORM_REPORTED; NOT_CRYPTOGRAPHICALLY_ATTESTED",
            "process_separation": "DISTINCT_RUNNER_IDS_REPORTED_BY_GITHUB",
            "test_semantics": "NOT_PROVEN_BY_JOB_CONCLUSION_ALONE",
            "api_source": "GITHUB_ACTIONS_REST_API_OVER_HTTPS",
            "artifact_content_truth": "NOT_PROVEN_BY_SHA256",
        },
    }


def evidence_payload() -> dict:
    return {
        "contract": "factory.task-verification",
        "contract_version": 2,
        "task_id": "TASK-123",
        "project_id": "UNIVERSAL_AI_FACTORY",
        "repository": REPO,
        "base_commit": BASE_SHA,
        "tested_commit": TESTED_SHA,
        "profile_id": "factory-core@v1",
        "checks": [{
            "check_id": "unit-tests",
            "result": "passed",
            "exit_code": 0,
            "evidence": {
                "kind": "workflow_run",
                "uri": f"https://github.com/{REPO}/actions/runs/{SOURCE_RUN_ID}",
                "sha256": "c" * 64,
            },
        }],
        "verified_by": "independent-coordinator",
        "verified_at": "2026-12-15T17:00:00Z",
        "independent_verification": {
            "result": independent_result(),
            "evidence": {
                "kind": "artifact",
                "uri": REPORT_URI,
                "sha256": REPORT_SHA,
            },
        },
    }


class TaskEvidenceV2Tests(unittest.TestCase):
    def setUp(self):
        self.payload = evidence_payload()
        self.external = expected_external()
        self.args = {
            "expected_task_id": "TASK-123",
            "expected_project_id": "UNIVERSAL_AI_FACTORY",
            "expected_repository": REPO,
            "expected_base_commit": BASE_SHA,
            "expected_tested_commit": TESTED_SHA,
            "expected_profile_id": "factory-core@v1",
            "required_check_ids": {"unit-tests"},
            "allowed_evidence_hosts": {"github.com"},
            "expected_independent_verification": self.external,
        }

    def validate(self, payload=None, external=None, **overrides):
        args = dict(self.args)
        if external is not None:
            args["expected_independent_verification"] = external
        args.update(overrides)
        return validate_task_evidence_v2(
            self.payload if payload is None else payload, **args
        )

    def test_valid_v2_payload_passes_all_bindings(self):
        self.assertEqual([], self.validate())

    def test_missing_independent_result_is_rejected_by_schema(self):
        payload = copy.deepcopy(self.payload)
        payload.pop("independent_verification")
        errors = self.validate(payload)
        self.assertTrue(any("independent_verification" in item for item in errors))

    def test_rejected_external_verification_cannot_pass(self):
        payload = copy.deepcopy(self.payload)
        payload["independent_verification"]["result"]["verification_status"] = "REJECTED"
        self.assertTrue(self.validate(payload))

    def test_self_asserted_authenticated_class_is_rejected(self):
        payload = copy.deepcopy(self.payload)
        payload["independent_verification"]["result"]["verification_class"] = "AUTHENTICATED"
        self.assertTrue(self.validate(payload))

    def test_requires_trusted_external_context(self):
        args = dict(self.args)
        args["expected_independent_verification"] = None
        self.assertTrue(validate_task_evidence_v2(self.payload, **args))

    def test_rejects_missing_trusted_external_context_fields(self):
        external = dict(self.external)
        external.pop("report_sha256")
        errors = self.validate(external=external)
        self.assertTrue(any("missing fields" in item for item in errors))

    def test_rejects_extra_untrusted_context_fields(self):
        external = dict(self.external, note="unapproved")
        errors = self.validate(external=external)
        self.assertTrue(any("unexpected fields" in item for item in errors))

    def test_rejects_source_run_id_mismatch(self):
        payload = copy.deepcopy(self.payload)
        payload["independent_verification"]["result"]["source_run_id"] = 124
        self.assertTrue(self.validate(payload))

    def test_rejects_observer_run_id_mismatch(self):
        payload = copy.deepcopy(self.payload)
        payload["independent_verification"]["result"]["observer_run_id"] = 901
        self.assertTrue(self.validate(payload))

    def test_rejects_source_commit_mismatch(self):
        payload = copy.deepcopy(self.payload)
        payload["independent_verification"]["result"]["source_commit_sha"] = "e" * 40
        self.assertTrue(self.validate(payload))

    def test_rejects_checked_out_commit_mismatch(self):
        payload = copy.deepcopy(self.payload)
        payload["independent_verification"]["result"]["checked_out_commit_sha"] = "e" * 40
        self.assertTrue(self.validate(payload))

    def test_rejects_base_commit_mismatch(self):
        payload = copy.deepcopy(self.payload)
        payload["independent_verification"]["result"]["base_commit_sha"] = "e" * 40
        self.assertTrue(self.validate(payload))

    def test_rejects_job_id_mismatch(self):
        payload = copy.deepcopy(self.payload)
        payload["independent_verification"]["result"]["runner_separation"]["verifier_job_id"] = 2003
        self.assertTrue(self.validate(payload))

    def test_rejects_repeated_job_ids_in_trusted_context(self):
        external = dict(self.external, verifier_job_id=2001)
        errors = self.validate(external=external)
        self.assertTrue(any("job IDs must be pairwise distinct" in item for item in errors))

    def test_rejects_runner_id_mismatch(self):
        payload = copy.deepcopy(self.payload)
        payload["independent_verification"]["result"]["runner_separation"]["verifier_runner_id"] = 331
        self.assertTrue(self.validate(payload))

    def test_rejects_repeated_runner_ids_in_trusted_context(self):
        external = dict(self.external, verifier_runner_id=220)
        errors = self.validate(external=external)
        self.assertTrue(any("pairwise distinct" in item for item in errors))

    def test_rejects_missing_runner_id_in_trusted_context(self):
        external = dict(self.external, verifier_runner_id=None)
        errors = self.validate(external=external)
        self.assertTrue(any("invalid verifier_runner_id" in item for item in errors))

    def test_rejects_report_digest_mismatch(self):
        payload = copy.deepcopy(self.payload)
        payload["independent_verification"]["evidence"]["sha256"] = "f" * 64
        self.assertTrue(self.validate(payload))

    def test_rejects_report_uri_mismatch(self):
        payload = copy.deepcopy(self.payload)
        payload["independent_verification"]["evidence"]["uri"] = "https://github.com/other/repo/actions/runs/900"
        self.assertTrue(self.validate(payload))

    def test_rejects_noncanonical_trusted_report_uri(self):
        external = dict(self.external, report_uri=REPORT_URI + "?token=secret")
        errors = self.validate(external=external)
        self.assertTrue(any("canonical repository run URL" in item for item in errors))

    def test_rejects_v1_contract_disguised_as_v2(self):
        payload = copy.deepcopy(self.payload)
        payload["contract_version"] = 1
        self.assertTrue(self.validate(payload))

    def test_rejects_omitted_required_check(self):
        self.assertTrue(self.validate(required_check_ids={"unit-tests", "core-tests"}))

    def test_rejects_duplicate_check_ids(self):
        payload = copy.deepcopy(self.payload)
        duplicate = copy.deepcopy(payload["checks"][0])
        duplicate["evidence"]["sha256"] = "e" * 64
        payload["checks"].append(duplicate)
        errors = self.validate(payload)
        self.assertTrue(any("duplicate check_id" in item for item in errors))

    def test_schema_file_is_valid_draft_2020_12(self):
        from jsonschema import Draft202012Validator
        import json
        schema = json.loads(
            (ROOT / "SCHEMA" / "task_verification_evidence_v2.schema.json").read_text(encoding="utf-8")
        )
        Draft202012Validator.check_schema(schema)


if __name__ == "__main__":
    unittest.main()
