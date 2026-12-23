"""Static regression tests for the trusted workflow_run observer policy."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "UPKB" / "tools"
sys.path.insert(0, str(TOOLS))

from validate_trusted_evidence_workflow import (  # noqa: E402
    validate_trusted_evidence_workflow,
)

WORKFLOW = ROOT / ".github" / "workflows" / "trusted-evidence-collector.yml"


class TrustedEvidenceWorkflowPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")

    def test_current_observer_workflow_satisfies_policy(self):
        self.assertEqual([], validate_trusted_evidence_workflow(self.text))

    def test_rejects_writable_global_permissions(self):
        bad = self.text.replace("  contents: read", "  contents: write", 1)
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_additional_privileged_permission(self):
        bad = self.text.replace(
            "  contents: read",
            "  contents: read\n  id-token: write",
            1,
        )
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_pull_request_target_trigger(self):
        bad = self.text.replace("on:\n", "on:\n  pull_request_target:\n", 1)
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_unreviewed_source_workflow(self):
        bad = self.text.replace(
            '"UPKB validation"',
            '"Unreviewed workflow"',
            1,
        )
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_checkout_of_source_commit(self):
        bad = self.text.replace(
            "ref: ${{ github.event.repository.default_branch }}",
            "ref: ${{ github.event.workflow_run.head_sha }}",
            1,
        )
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_persisted_checkout_credentials(self):
        bad = self.text.replace("persist-credentials: false", "persist-credentials: true", 1)
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_missing_job_dependency(self):
        bad = self.text.replace("    needs: collect", "    needs: context", 1)
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_context_stage_for_push_events(self):
        bad = self.text.replace(
            " && github.event.workflow_run.event == 'pull_request'",
            "",
            1,
        )
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_non_repository_token(self):
        bad = self.text.replace(
            "secrets.GITHUB_TOKEN",
            "secrets.PRODUCTION_TOKEN",
            1,
        )
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_missing_timeout(self):
        bad = self.text.replace("    timeout-minutes: 5\n", "", 1)
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_floating_major_action_tag(self):
        pinned = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
        bad = self.text.replace(pinned, "actions/checkout@v7", 1)
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_wrong_immutable_action_commit(self):
        pinned = "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0"
        bad = self.text.replace(
            pinned,
            "actions/setup-python@" + ("0" * 40),
            1,
        )
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_unreviewed_third_party_action(self):
        bad = self.text.replace(
            "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0",
            "attacker/action@" + ("1" * 40),
            1,
        )
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_collector_without_required_source_job_binding(self):
        bad = self.text.replace('--require-job "$REQUIRED_JOB"', "", 1)
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_missing_core_tests_source_job_mapping(self):
        bad = self.text.replace('REQUIRED_JOB="core-tests"', 'REQUIRED_JOB="validate"', 1)
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_artifact_based_semantic_report_retrieval(self):
        bad = self.text.replace(
            '--output "$RUNNER_TEMP/verifier-run-evidence.json"',
            '--artifact-name "$REPORT_ARTIFACT_NAME" --output "$RUNNER_TEMP/verifier-run-evidence.json"',
            1,
        )
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_reintroduction_of_artifact_uploads(self):
        bad = self.text.replace(
            "python UPKB/tools/emit_json_logs.py",
            "uses: actions/upload-artifact@v4\n          python UPKB/tools/emit_json_logs.py",
            1,
        )
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_reintroduction_of_artifact_downloads(self):
        bad = self.text.replace(
            "python UPKB/tools/verify_github_actions_evidence.py",
            "uses: actions/download-artifact@v4\n          python UPKB/tools/verify_github_actions_evidence.py",
            1,
        )
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_missing_receipt_emitter_per_job(self):
        bad = self.text.replace(
            "python UPKB/tools/emit_json_logs.py \\\n            --kind verify",
            "python UPKB/tools/emit_json_logs.py \\\n            --kind collect",
            1,
        )
        self.assertTrue(validate_trusted_evidence_workflow(bad))

    def test_rejects_dynamic_execution(self):
        bad = self.text.replace(
            "set -euo pipefail",
            "set -euo pipefail\neval \"$UNTRUSTED\"",
            1,
        )
        self.assertTrue(validate_trusted_evidence_workflow(bad))


if __name__ == "__main__":
    unittest.main()
