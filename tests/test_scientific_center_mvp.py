"""Unit and end-to-end contract tests for the Scientific Center MVP."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from factory_runner.task_ledger import (
    GENESIS_HASH,
    VerificationContext,
    VerificationContextV2,
    append_event,
    audit_verification_status,
    read_ledger,
)
from factory_runner.task_evidence_v2_coordinator import TrustedTaskEvidenceV2
from scientific_center import (
    FederatedQueryEngine,
    PipelineConfig,
    QueryRequest,
    run_scientific_center_mvp,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
UPKB_ROOT = REPO_ROOT / "UPKB"


class FederatedQueryTests(unittest.TestCase):
    def setUp(self):
        self.engine = FederatedQueryEngine(UPKB_ROOT)

    def test_federated_rrf_returns_provenance_and_hits(self):
        resp = self.engine.search(
            QueryRequest(
                query="task ledger evidence research",
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                top_k=5,
            )
        )
        self.assertFalse(resp.degraded)
        self.assertEqual(resp.degraded_adapters, ())
        self.assertEqual(set(resp.adapters_used), {"sql_fts", "vector_tfidf", "graph_links"})
        self.assertGreater(len(resp.hits), 0)
        scores = [h.rrf_score for h in resp.hits]
        self.assertEqual(scores, sorted(scores, reverse=True))
        for hit in resp.hits:
            self.assertEqual(hit.project_id, "UNIVERSAL_AI_FACTORY")
            self.assertEqual(len(hit.source_sha256), 64)
            self.assertIn(hit.source_path, resp.provenance_files)

    def test_project_access_control_isolates_records(self):
        resp = self.engine.search(
            QueryRequest(
                query="Jarvis OPPO Breeno ColorOS",
                allowed_projects=frozenset({"AVTOY_KOREA"}),
                top_k=10,
            )
        )
        for hit in resp.hits:
            self.assertEqual(hit.project_id, "AVTOY_KOREA")

    def test_empty_allowed_projects_fails_closed(self):
        resp = self.engine.search(
            QueryRequest(
                query="task ledger",
                allowed_projects=frozenset(),
                top_k=5,
            )
        )
        self.assertEqual(resp.hits, ())
        self.assertEqual(resp.adapters_used, ())
        self.assertIsNotNone(resp.policy_notice)
        self.assertIn("access_denied", resp.policy_notice)

    def test_graceful_degradation_when_adapter_fails(self):
        resp = self.engine.search(
            QueryRequest(
                query="task ledger evidence",
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                top_k=5,
                fail_adapters=frozenset({"vector_tfidf"}),
            )
        )
        self.assertTrue(resp.degraded)
        self.assertEqual(resp.degraded_adapters, (("vector_tfidf", "RuntimeError"),))
        self.assertEqual(set(resp.adapters_used), {"sql_fts", "graph_links"})
        self.assertGreater(len(resp.hits), 0)
        for hit in resp.hits:
            self.assertNotIn("vector_tfidf", hit.matched_adapters)


class ScientificCenterPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.out_dir = Path(self.temp.name) / "run_out"

    def test_end_to_end_pipeline_creates_verified_reports_and_ledger(self):
        cfg = PipelineConfig(
            query="task ledger evidence gate",
            project_id="UNIVERSAL_AI_FACTORY",
            upkb_root=UPKB_ROOT,
            output_dir=self.out_dir,
            base_commit="1" * 40,
            tested_commit="2" * 40,
            seed=77,
        )
        with mock.patch(
            "scientific_center.pipeline._load_github_actions_api",
            side_effect=AssertionError("v1 must remain offline"),
        ) as api_loader:
            res = run_scientific_center_mvp(cfg)
        api_loader.assert_not_called()
        self.assertEqual(res.status, "completed")
        self.assertEqual(res.verification_audit, "v1_verified")
        self.assertEqual(res.evidence_contract, "factory.task-verification@1")
        self.assertFalse(res.degraded)
        self.assertGreater(res.hits_count, 0)
        self.assertEqual(sum(res.split_counts), sum(json.loads(res.report_json_path.read_text(encoding="utf-8"))["experiment_result"]["split_counts"]))

        snap = read_ledger(res.ledger_path, res.task_id)
        self.assertEqual(len(snap.events), 5)
        self.assertEqual(snap.status, "completed")
        self.assertEqual(audit_verification_status(snap), "v1_verified")
        self.assertEqual(snap.head_hash, res.ledger_head_hash)

        # Verify ground truth file stayed separated, holdout metrics populated, and digests match report
        report = json.loads(res.report_json_path.read_text(encoding="utf-8"))
        truth_path = self.out_dir / "e0_experiment" / "evaluator_only" / "ground_truth.json"
        self.assertTrue(truth_path.is_file())
        actual_truth_sha = hashlib.sha256(truth_path.read_bytes()).hexdigest()
        self.assertEqual(
            report["experiment_result"]["artifact_digests"]["ground_truth"],
            actual_truth_sha,
        )
        holdout = report["experiment_result"]["holdout_metrics"]
        self.assertEqual(res.holdout_f1, 1.0)
        self.assertEqual(holdout["f1"], 1.0)
        self.assertGreater(res.brier_skill_score, 0.2)
        self.assertEqual(res.negative_control_false_discoveries, 0)
        self.assertEqual(holdout["negative_control_false_discoveries"], 0)
        self.assertEqual(res.causal_overclaim_count, 0)
        self.assertTrue(res.report_md_path.is_file())
        self.assertIn("## Held-Out E0 Metrics", res.report_md_path.read_text(encoding="utf-8"))

    def test_pipeline_handles_latent_common_cause_without_causal_overclaim(self):
        cfg = PipelineConfig(
            query="latent confounding event intelligence",
            project_id="UNIVERSAL_AI_FACTORY",
            upkb_root=UPKB_ROOT,
            output_dir=self.out_dir,
            base_commit="1" * 40,
            tested_commit="2" * 40,
            scenario_name="latent_common_cause",
            seed=19,
        )
        res = run_scientific_center_mvp(cfg)
        self.assertEqual(res.status, "completed")
        self.assertEqual(res.verification_audit, "v1_verified")
        self.assertEqual(res.causal_overclaim_count, 0)
        self.assertEqual(res.negative_control_false_discoveries, 0)

    def test_pipeline_fails_closed_on_causal_overclaim(self):
        from scientific_center import pipeline as sc_pipeline

        real_ei = sc_pipeline._load_event_intelligence()

        class _OverclaimingEI:
            def __getattr__(self, name):
                return getattr(real_ei, name)

            def evaluate_scenario_holdout(self, bundle):
                metrics = real_ei.evaluate_scenario_holdout(bundle)
                if metrics.scenario == "delayed_direct_effect":
                    return replace(metrics, causal_overclaim_count=1)
                return metrics

        cfg = PipelineConfig(
            query="task ledger evidence gate",
            project_id="UNIVERSAL_AI_FACTORY",
            upkb_root=UPKB_ROOT,
            output_dir=self.out_dir,
            base_commit="1" * 40,
            tested_commit="2" * 40,
            seed=11,
        )
        with mock.patch("scientific_center.pipeline._load_event_intelligence", return_value=_OverclaimingEI()):
            with self.assertRaisesRegex(AssertionError, "causal_overclaim_count"):
                run_scientific_center_mvp(cfg)
        self.assertFalse((self.out_dir / "task_ledger.jsonl").exists())

    def test_pipeline_fails_closed_on_negative_control_false_discovery(self):
        from scientific_center import pipeline as sc_pipeline

        real_ei = sc_pipeline._load_event_intelligence()

        class _LeakyNegControlEI:
            def __getattr__(self, name):
                return getattr(real_ei, name)

            def evaluate_scenario_holdout(self, bundle):
                metrics = real_ei.evaluate_scenario_holdout(bundle)
                if metrics.scenario == "negative_control":
                    return replace(metrics, false_discoveries=1)
                return metrics

        cfg = PipelineConfig(
            query="task ledger evidence gate",
            project_id="UNIVERSAL_AI_FACTORY",
            upkb_root=UPKB_ROOT,
            output_dir=self.out_dir,
            base_commit="1" * 40,
            tested_commit="2" * 40,
            seed=11,
        )
        with mock.patch("scientific_center.pipeline._load_event_intelligence", return_value=_LeakyNegControlEI()):
            with self.assertRaisesRegex(AssertionError, "negative_control"):
                run_scientific_center_mvp(cfg)
        self.assertFalse((self.out_dir / "task_ledger.jsonl").exists())

    def test_duplicate_reviewer_roles_fail_closed(self):
        cfg = PipelineConfig(
            query="task ledger",
            project_id="UNIVERSAL_AI_FACTORY",
            upkb_root=UPKB_ROOT,
            output_dir=self.out_dir,
            analyst_id="SAME-AGENT",
            critic_id="SAME-AGENT",
            verifier_id="VERIFIER-B",
        )
        with self.assertRaises(ValueError):
            run_scientific_center_mvp(cfg)
        self.assertFalse((self.out_dir / "task_ledger.jsonl").exists())

    def test_project_outside_allowed_scope_fails_closed(self):
        cfg = PipelineConfig(
            query="task ledger",
            project_id="UNIVERSAL_AI_FACTORY",
            upkb_root=UPKB_ROOT,
            output_dir=self.out_dir,
            allowed_projects=frozenset({"JARVIS_PRIMARY"}),
        )
        with self.assertRaises(PermissionError):
            run_scientific_center_mvp(cfg)

    def test_pipeline_succeeds_under_single_adapter_degradation(self):
        cfg = PipelineConfig(
            query="research evidence gate",
            project_id="UNIVERSAL_AI_FACTORY",
            upkb_root=UPKB_ROOT,
            output_dir=self.out_dir,
            base_commit="1" * 40,
            tested_commit="2" * 40,
            fail_adapters=frozenset({"sql_fts"}),
        )
        res = run_scientific_center_mvp(cfg)
        self.assertTrue(res.degraded)
        self.assertEqual(res.degraded_adapters, (("sql_fts", "RuntimeError"),))
        self.assertEqual(res.status, "completed")
        self.assertEqual(res.verification_audit, "v1_verified")

    def test_cli_invocation_outputs_valid_summary(self):
        cli_out = Path(self.temp.name) / "cli_out"
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "scientific_center.cli",
                "--query",
                "task ledger evidence gate",
                "--project",
                "UNIVERSAL_AI_FACTORY",
                "--upkb-root",
                str(UPKB_ROOT),
                "--output-dir",
                str(cli_out),
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["verification_audit"], "v1_verified")
        self.assertEqual(summary["evidence_contract"], "factory.task-verification@1")
        self.assertTrue((cli_out / "task_ledger.jsonl").is_file())


    def _v2_trusted_fixture(self):
        base_sha = "1" * 40
        tested_sha = "2" * 40
        source_sha = "3" * 40
        report_sha = "d" * 64
        report_uri = "https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/900"
        task_context = VerificationContext(
            project_id="UNIVERSAL_AI_FACTORY",
            repository="sokfrut-tech/Universal-AI-Factory",
            base_commit=base_sha,
            tested_commit=tested_sha,
            profile_id="scientific-center-mvp@v1",
            required_check_ids=frozenset({
                "federated-query", "e0-experiment", "critic-and-verifier-gates"
            }),
            allowed_evidence_hosts=frozenset({"github.com"}),
        )
        expected = {
            "source_run_id": 123,
            "observer_run_id": 900,
            "source_job_id": 301,
            "collector_job_id": 401,
            "verifier_job_id": 402,
            "source_commit_sha": source_sha,
            "checked_out_commit_sha": tested_sha,
            "base_commit_sha": base_sha,
            "required_source_job": "core-tests",
            "source_runner_id": 11,
            "collector_runner_id": 22,
            "verifier_runner_id": 33,
            "report_sha256": report_sha,
            "report_uri": report_uri,
        }
        result = {
            "contract": "factory.independent-verification-result",
            "contract_version": 1,
            "verification_status": "PASS",
            "verification_class": "PLATFORM_METADATA_RUNNER_SEPARATION_AND_JUNIT_RECHECK",
            "verified_at": "2026-12-15T18:00:00Z",
            "repository": task_context.repository,
            "source_run_id": 123,
            "observer_run_id": 900,
            "source_commit_sha": source_sha,
            "checked_out_commit_sha": tested_sha,
            "base_commit_sha": base_sha,
            "required_source_job": "core-tests",
            "runner_separation": {
                "source_job_id": 301,
                "source_runner_id": 11,
                "collector_job_id": 401,
                "collector_runner_id": 22,
                "verifier_job_id": 402,
                "verifier_runner_id": 33,
                "distinct_platform_runner_ids": True,
            },
            "rechecked": {
                "source_run_metadata": True,
                "source_job_inventory": True,
                "collector_report_against_fresh_api": True,
                "observer_job_metadata": True,
                "source_job_log_integrity": True,
                "junit_report_summaries": True,
            },
            "semantic_tests": {
                "source_job_id": 301,
                "source_job_runner_id": 11,
                "source_job_logs_sha256": "e" * 64,
                "transport": "GITHUB_ACTIONS_JOB_LOGS_API",
                "reports": [
                    {
                        "path": "factory-core-tests.xml",
                        "sha256": "f" * 64,
                        "size_bytes": 4096,
                        "tests": 96,
                        "failures": 0,
                        "errors": 0,
                        "skipped": 0,
                    },
                    {
                        "path": "event-intelligence-e0.xml",
                        "sha256": "a" * 64,
                        "size_bytes": 2048,
                        "tests": 15,
                        "failures": 0,
                        "errors": 0,
                        "skipped": 0,
                    },
                    {
                        "path": "upkb-contract-tests.xml",
                        "sha256": "b" * 64,
                        "size_bytes": 8192,
                        "tests": 207,
                        "failures": 0,
                        "errors": 0,
                        "skipped": 0,
                    },
                ],
                "total_tests": 318,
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
        independent = {
            "result": result,
            "evidence": {
                "kind": "job_log",
                "uri": report_uri,
                "sha256": report_sha,
            },
        }
        context_v2 = VerificationContextV2(
            task_context=task_context,
            expected_independent_verification=expected,
        )
        trusted = TrustedTaskEvidenceV2(
            verification_context=context_v2,
            independent_verification=independent,
            observer_run_id=900,
            source_run_id=123,
            context_job_id=403,
            context_job_logs_sha256="e" * 64,
            context_payload_sha256=report_sha,
        )
        return task_context, trusted

    def test_scientific_center_v2_mode_routes_verification_and_completion_through_context_gate(self):
        task_context, trusted = self._v2_trusted_fixture()
        api_sentinel = object()
        cfg = PipelineConfig(
            query="task ledger evidence gate",
            project_id="UNIVERSAL_AI_FACTORY",
            upkb_root=UPKB_ROOT,
            output_dir=self.out_dir,
            base_commit="1" * 40,
            tested_commit="2" * 40,
            seed=77,
            evidence_mode="v2",
            observer_run_id=900,
            github_actions_api=api_sentinel,
        )
        calls = []

        def fake_append(api, **kwargs):
            calls.append(kwargs["event_type"])
            self.assertIs(api, api_sentinel)
            self.assertEqual(kwargs["task_context"], task_context)
            self.assertEqual(kwargs["required_source_job"], "core-tests")
            return append_event(
                kwargs["ledger_path"],
                task_id=kwargs["task_id"],
                actor=kwargs["actor"],
                event_type=kwargs["event_type"],
                payload=kwargs["payload"],
                expected_head=kwargs["expected_head"],
                event_id=kwargs["event_id"],
                timestamp=kwargs["timestamp"],
                verification_context_v2=trusted.verification_context,
                require_v2_evidence=True,
            )

        with (
            mock.patch(
                "scientific_center.pipeline.consume_trusted_task_evidence_v2_context",
                return_value=trusted,
            ) as consume,
            mock.patch(
                "scientific_center.pipeline.append_verified_task_evidence_v2",
                side_effect=fake_append,
            ),
        ):
            result = run_scientific_center_mvp(cfg)

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.verification_audit, "v2_verified")
        self.assertEqual(result.evidence_contract, "factory.task-verification@2")
        self.assertEqual(calls, ["task.verification_passed", "task.completed"])
        consume.assert_called_once_with(
            api_sentinel,
            repository="sokfrut-tech/Universal-AI-Factory",
            observer_run_id=900,
            task_context=task_context,
            required_source_job="core-tests",
            max_context_age_seconds=86400.0,
            reference_time=None,
        )
        snap = read_ledger(result.ledger_path, result.task_id)
        self.assertEqual(snap.status, "completed")
        self.assertEqual(audit_verification_status(snap), "verification_unproven")
        self.assertEqual(
            audit_verification_status(snap, trusted.verification_context),
            "v2_verified",
        )
        report = json.loads(result.report_json_path.read_text(encoding="utf-8"))
        self.assertEqual(
            report["verification"]["evidence_contract"],
            "factory.task-verification@2",
        )

    def test_scientific_center_v2_mode_requires_read_only_api_credentials_when_not_injected(self):
        cfg = PipelineConfig(
            query="task ledger evidence gate",
            project_id="UNIVERSAL_AI_FACTORY",
            upkb_root=UPKB_ROOT,
            output_dir=self.out_dir,
            base_commit="1" * 40,
            tested_commit="2" * 40,
            evidence_mode="v2",
            observer_run_id=900,
            github_actions_api=None,
        )
        with mock.patch(
            "scientific_center.pipeline._load_github_actions_api",
            side_effect=ValueError("Task Evidence v2 mode requires GH_TOKEN or GITHUB_TOKEN"),
        ) as api_loader:
            with self.assertRaisesRegex(ValueError, "requires GH_TOKEN"):
                run_scientific_center_mvp(cfg)
        api_loader.assert_called_once_with(cfg.repository)
        self.assertFalse((self.out_dir / "task_ledger.jsonl").exists())

    def test_scientific_center_v2_mode_requires_observer_run_and_explicit_commits(self):
        common = dict(
            query="task ledger",
            project_id="UNIVERSAL_AI_FACTORY",
            upkb_root=UPKB_ROOT,
            output_dir=self.out_dir,
            evidence_mode="v2",
            github_actions_api=object(),
        )
        with self.assertRaisesRegex(ValueError, "observer_run_id"):
            run_scientific_center_mvp(PipelineConfig(**common))
        with self.assertRaisesRegex(ValueError, "explicit base_commit and tested_commit"):
            run_scientific_center_mvp(
                PipelineConfig(**common, observer_run_id=900)
            )
        self.assertFalse((self.out_dir / "task_ledger.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
