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

from factory_runner.task_ledger import audit_verification_status, read_ledger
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
        res = run_scientific_center_mvp(cfg)
        self.assertEqual(res.status, "completed")
        self.assertEqual(res.verification_audit, "v1_verified")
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
        self.assertIsNone(res.holdout_f1)
        report = json.loads(res.report_json_path.read_text(encoding="utf-8"))
        self.assertIsNone(report["experiment_result"]["holdout_metrics"]["f1"])
        self.assertIn(" / `n/a` / `n/a`", res.report_md_path.read_text(encoding="utf-8"))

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
        self.assertTrue((cli_out / "task_ledger.jsonl").is_file())


if __name__ == "__main__":
    unittest.main()
