"""Deterministic unit tests for World Intelligence W0/W1 and ARTEX Dual-Graph patterns."""
from __future__ import annotations

import unittest

from scientific_center import (
    CandidateAction,
    DJEPACandidateScorer,
    DualGraphMemory,
    WorldKnowledgeStore,
    run_world_cognition_w1_benchmark,
)


class WorldIntelligenceW0W1Tests(unittest.TestCase):
    def test_w0_store_preserves_history_and_detects_contradictions(self) -> None:
        store = WorldKnowledgeStore()
        first = store.record(
            subject="gemma4_e2b",
            predicate="runtime_status",
            object_value="unverified",
            layer="technological",
            status="observed",
            confidence=0.9,
            uncertainty=0.1,
            source="audit_1",
        )
        second = store.record(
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
        active = store.query(subject="gemma4_e2b", predicate="runtime_status")
        history = store.query(subject="gemma4_e2b", predicate="runtime_status", include_retracted=True)
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0].assertion_id, second.assertion_id)
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0].status, "retracted")
        self.assertEqual(history[0].superseded_by, second.assertion_id)
        self.assertEqual(history[0].assertion_id, first.assertion_id)

        # Adding conflicting active value triggers contradiction and abstention
        store.record(
            subject="gemma4_e2b",
            predicate="runtime_status",
            object_value="failed_on_android",
            layer="technological",
            status="observed",
            confidence=0.9,
            uncertainty=0.1,
            source="audit_3",
            supersede_active=False,
        )
        self.assertEqual(len(store.detect_contradictions()), 1)
        ans = store.answer_with_abstention(subject="gemma4_e2b", predicate="runtime_status")
        self.assertTrue(ans["abstained"])
        self.assertEqual(ans["reason"], "disputed_contradictory_evidence")

    def test_w0_rejects_invalid_layer_or_status(self) -> None:
        store = WorldKnowledgeStore()
        with self.assertRaises(ValueError):
            store.record(subject="x", predicate="p", object_value="1", layer="unknown_layer")
        with self.assertRaises(ValueError):
            store.record(subject="x", predicate="p", object_value="1", status="magic_status")

    def test_dual_graph_and_djepa_penalize_repeated_failures(self) -> None:
        dual = DualGraphMemory()
        dual.upsert_asset("model_4b", "llm", {"params": "4B"})
        rec = dual.record_exploration(
            task_id="t1",
            action_repr="action_broken",
            predicted_success=0.6,
            actual_success=False,
            raw_evidence="AssertionError",
        )
        self.assertEqual(len(rec.evidence_sha256), 64)
        failed = dual.failed_action_hashes("t1")

        scorer = DJEPACandidateScorer()
        ranked = scorer.rank(
            [
                CandidateAction("bad", "action_broken", {"grounded": 0.9, "low_risk": 0.9, "reversibility": 1.0}),
                CandidateAction("good", "action_fixed", {"grounded": 0.9, "low_risk": 0.9, "reversibility": 1.0}),
            ],
            failed_hashes=failed,
        )
        self.assertEqual(ranked[0]["action_id"], "good")
        self.assertGreater(ranked[0]["score"], ranked[1]["score"])

    def test_w1_benchmark_is_deterministic_and_passes_all_domains(self) -> None:
        r1 = run_world_cognition_w1_benchmark(seed=42)
        r2 = run_world_cognition_w1_benchmark(seed=42)
        self.assertTrue(r1.passed)
        self.assertEqual(r1.report_sha256, r2.report_sha256)
        self.assertEqual(set(r1.domain_scores.keys()), {"physical", "biological", "social", "technological"})
        self.assertTrue(all(v == 1.0 for v in r1.domain_scores.values()))
        self.assertLess(r1.brier_score, 0.25)


if __name__ == "__main__":
    unittest.main()
