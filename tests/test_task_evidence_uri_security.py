"""Adversarial URL-boundary tests for task-verification evidence v1."""
import unittest

from UPKB.tools.validate_task_evidence import validate_task_evidence

TASK = "TASK-URI-001"
REPOSITORY = "sokfrut-tech/Universal-AI-Factory"
BASE = "1" * 40
TESTED = "2" * 40
TIME = "2026-12-15T12:00:00+00:00"


def evidence_record(uri):
    return {
        "contract": "factory.task-verification",
        "contract_version": 1,
        "task_id": TASK,
        "project_id": "UNIVERSAL_AI_FACTORY",
        "repository": REPOSITORY,
        "base_commit": BASE,
        "tested_commit": TESTED,
        "profile_id": "factory-core@v1",
        "checks": [{
            "check_id": "unit-tests",
            "result": "passed",
            "exit_code": 0,
            "evidence": {
                "kind": "workflow_run",
                "uri": uri,
                "sha256": "a" * 64,
            },
        }],
        "verified_by": "independent-verifier",
        "verified_at": TIME,
    }


def validate(uri):
    return validate_task_evidence(
        evidence_record(uri),
        expected_task_id=TASK,
        expected_project_id="UNIVERSAL_AI_FACTORY",
        expected_repository=REPOSITORY,
        expected_base_commit=BASE,
        expected_tested_commit=TESTED,
        expected_profile_id="factory-core@v1",
        required_check_ids={"unit-tests"},
        allowed_evidence_hosts={"github.com"},
    )


class EvidenceUriBoundaryTests(unittest.TestCase):
    def test_canonical_https_workflow_uri_is_accepted(self):
        errors = validate(
            "https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/123"
        )
        self.assertEqual(errors, [])

    def test_uri_query_is_rejected_to_prevent_credential_bearing_evidence_links(self):
        errors = validate(
            "https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/123"
            "?access_token=synthetic-secret"
        )
        self.assertTrue(any("query" in error.lower() for error in errors), errors)

    def test_uri_fragment_is_rejected_for_canonical_evidence_identity(self):
        errors = validate(
            "https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/123#fragment"
        )
        self.assertTrue(any("fragment" in error.lower() for error in errors), errors)

    def test_encoded_dot_segment_is_rejected(self):
        errors = validate(
            "https://github.com/sokfrut-tech/Universal-AI-Factory/"
            "%2e%2e/another-repository/actions/runs/123"
        )
        self.assertTrue(errors, "encoded path traversal must not be accepted")

    def test_encoded_path_separator_is_rejected(self):
        errors = validate(
            "https://github.com/sokfrut-tech/Universal-AI-Factory%2f..%2fother/actions/runs/123"
        )
        self.assertTrue(errors, "encoded path separators must not be accepted")

    def test_double_encoded_path_traversal_is_rejected(self):
        errors = validate(
            "https://github.com/sokfrut-tech/Universal-AI-Factory/"
            "%252e%252e/another-repository/actions/runs/123"
        )
        self.assertTrue(errors, "double-encoded traversal must not be accepted")

    def test_empty_query_delimiter_is_rejected(self):
        errors = validate(
            "https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/123?"
        )
        self.assertTrue(errors, "even an empty query delimiter is non-canonical")

    def test_empty_fragment_delimiter_is_rejected(self):
        errors = validate(
            "https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/123#"
        )
        self.assertTrue(errors, "even an empty fragment delimiter is non-canonical")

    def test_userinfo_is_rejected(self):
        errors = validate(
            "https://github.com@attacker.example/sokfrut-tech/Universal-AI-Factory/run"
        )
        self.assertTrue(errors)

    def test_non_default_port_is_rejected(self):
        errors = validate(
            "https://github.com:8443/sokfrut-tech/Universal-AI-Factory/actions/runs/123"
        )
        self.assertTrue(errors)

    def test_http_is_rejected(self):
        errors = validate(
            "http://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/123"
        )
        self.assertTrue(errors)

    def test_lookalike_repository_prefix_is_rejected(self):
        errors = validate(
            "https://github.com/sokfrut-tech/Universal-AI-Factory-evil/actions/runs/123"
        )
        self.assertTrue(errors)

    def test_untrusted_subdomain_is_rejected(self):
        errors = validate(
            "https://github.com.attacker.example/sokfrut-tech/Universal-AI-Factory/run"
        )
        self.assertTrue(errors)


if __name__ == "__main__":
    unittest.main()
