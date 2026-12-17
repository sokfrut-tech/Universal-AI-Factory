"""Deterministic unit tests for World Intelligence W0/W1 covering all 5 PR #61 review criteria."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from scientific_center import (
    CandidateAction,
    DJEPACandidateScorer,
    DualGraphMemory,
    NaiveRandomControlAgent,
    OutcomeEpisode,
    WorldKnowledgeStore,
    compute_brier_score,
    run_world_cognition_w1_benchmark,
)


class WorldIntelligenceW0W1Tests(unittest.TestCase):
    def test_1_djepa_pairwise_bradley_terry_learning_improves_heldout(self) -> None:
        # Start from zero weights (no hardcoded heuristic advantage)
        scorer = DJEPACandidateScorer()
        self.assertTrue(all(v == 0.0 for v in scorer.weights.values()))

        episodes = [
            OutcomeEpisode(
                winner=CandidateAction(f"w{i}", f"good_{i}", {"grounded": 0.9, "low_risk": 0.9, "reversibility": 0.9}),
                loser=CandidateAction(f"l{i}", f"bad_{i}", {"grounded": 0.2, "low_risk": 0.2, "reversibility": 0.2}),
                winner_passed=True,
            )
            for i in range(6)
        ]
        loss_curve = scorer.train_on_outcomes(episodes, epochs=8, lr=0.3)
        self.assertGreater(scorer.updates, 0)
        self.assertLess(loss_curve[-1], loss_curve[0])

        # Held-out test pair never seen during training
        held_good = CandidateAction("hg", "unseen_good", {"grounded": 0.95, "low_risk": 0.85, "reversibility": 0.9})
        held_bad = CandidateAction("hb", "unseen_bad", {"grounded": 0.15, "low_risk": 0.25, "reversibility": 0.2})
        ranked = scorer.rank([held_bad, held_good])
        self.assertEqual(ranked[0]["action_id"], "hg")
        self.assertGreater(ranked[0]["predicted_prob"], 0.75)
        self.assertLess(ranked[1]["predicted_prob"], 0.25)

    def test_2_w1_evaluates_external_agent_and_fails_naive_control(self) -> None:
        ref_report = run_world_cognition_w1_benchmark(seed=42, cases_per_domain=4)
        self.assertTrue(ref_report.passed)
        self.assertEqual(set(ref_report.domain_scores.keys()), {"physical", "biological", "social", "technological"})
        self.assertTrue(all(v == 1.0 for v in ref_report.domain_scores.values()))
        self.assertLess(ref_report.brier_score, 0.20)
        self.assertGreater(len(ref_report.training_loss_curve), 0)
        self.assertLess(ref_report.training_loss_curve[-1], ref_report.training_loss_curve[0])

        # Negative control agent must fail epistemic abstention and calibration
        naive_report = run_world_cognition_w1_benchmark(
            seed=42,
            agent=NaiveRandomControlAgent(seed=42),
            cases_per_domain=4,
        )
        self.assertFalse(naive_report.passed)
        self.assertEqual(naive_report.domain_scores["biological"], 0.0)
        self.assertEqual(naive_report.domain_scores["social"], 0.0)

    def test_3_brier_score_is_non_circular_and_penalizes_inverted_predictions(self) -> None:
        truth = {"act_safe": True, "act_fail": False}
        good_preds = {"act_safe": 0.9, "act_fail": 0.1}
        inverted_preds = {"act_safe": 0.1, "act_fail": 0.9}

        self.assertAlmostEqual(compute_brier_score(good_preds, truth), 0.01, places=4)
        self.assertAlmostEqual(compute_brier_score(inverted_preds, truth), 0.81, places=4)

    def test_4_sqlite_persistence_survives_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wa_db = Path(tmp) / "world_knowledge.sqlite"
            dg_db = Path(tmp) / "dual_graph.sqlite"

            # Session 1: write and supersede, then close
            store1 = WorldKnowledgeStore(db_path=wa_db)
            a1 = store1.record(
                subject="gemma4_e2b",
                predicate="runtime_status",
                object_value="unverified",
                layer="technological",
                status="observed",
                confidence=0.9,
                uncertainty=0.1,
                source="audit_1",
            )
            a2 = store1.record(
                subject="gemma4_e2b",
                predicate="runtime_status",
                object_value="desktop_verified",
                layer="technological",
                status="observed",
                confidence=0.95,
                uncertainty=0.05,
                source="audit_2",
                supersede_active=True,
            )
            snap1 = store1.snapshot_sha256()
            store1.close()

            dg1 = DualGraphMemory(db_path=dg_db)
            dg1.upsert_asset("model_4b", "llm", {"params": "4B"})
            rec = dg1.record_exploration(
                task_id="t1",
                action_repr="broken_patch",
                predicted_success=0.6,
                actual_success=False,
                raw_evidence="AssertionError",
            )
            dg1.close()

            # Session 2: reopen from disk and verify complete state recovery
            store2 = WorldKnowledgeStore(db_path=wa_db)
            self.assertEqual(store2.snapshot_sha256(), snap1)
            active = store2.query(subject="gemma4_e2b", predicate="runtime_status")
            history = store2.query(subject="gemma4_e2b", predicate="runtime_status", include_retracted=True)
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0].assertion_id, a2.assertion_id)
            self.assertEqual(len(history), 2)
            self.assertEqual(history[0].assertion_id, a1.assertion_id)
            self.assertEqual(history[0].status, "retracted")
            self.assertEqual(history[0].superseded_by, a2.assertion_id)
            store2.close()

            dg2 = DualGraphMemory(db_path=dg_db)
            self.assertEqual(dg2.get_asset("model_4b")["attributes"]["params"], "4B")
            self.assertIn(rec.action_hash, dg2.failed_action_hashes("t1"))
            dg2.close()

    def test_5_seed_genuinely_varies_scenarios_and_stays_reproducible(self) -> None:
        r42_a = run_world_cognition_w1_benchmark(seed=42, cases_per_domain=3)
        r42_b = run_world_cognition_w1_benchmark(seed=42, cases_per_domain=3)
        r99 = run_world_cognition_w1_benchmark(seed=99, cases_per_domain=3)

        # Same seed -> identical dataset & report
        self.assertEqual(r42_a.dataset_sha256, r42_b.dataset_sha256)
        self.assertEqual(r42_a.report_sha256, r42_b.report_sha256)

        # Different seed -> genuinely different generated scenarios & dataset hash
        self.assertNotEqual(r42_a.dataset_sha256, r99.dataset_sha256)
        self.assertNotEqual(r42_a.report_sha256, r99.report_sha256)


if __name__ == "__main__":
    unittest.main()
