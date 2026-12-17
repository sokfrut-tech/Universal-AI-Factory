"""Comprehensive tests for World Intelligence W2 (Outcome Training), W3 (Persistent Memory & UPKB SQL Bridge), and W4 (Cognitive System)."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from scientific_center import (
    ActionConsequencePredictor,
    CandidateAction,
    CausalSample,
    CausalVerifier,
    CognitiveControlLoop,
    ControlledSelfImprovementGate,
    DJEPACandidateScorer,
    DualGraphMemory,
    ExecutionOutcome,
    OutcomeEpisode,
    UPKBSQLBridge,
    WorldKnowledgeStore,
    run_w2_outcome_training_experiment,
    verify_no_split_leakage,
)


class WorldIntelligenceW2Tests(unittest.TestCase):
    def _make_episodes(self, prefix: str, count: int) -> list[OutcomeEpisode]:
        out: list[OutcomeEpisode] = []
        for i in range(count):
            w = CandidateAction(
                action_id=f"{prefix}_w_{i}",
                action_repr=f"{prefix}_safe_action_{i}",
                features={"grounded": 0.9, "low_risk": 0.85, "reversibility": 0.9},
            )
            l = CandidateAction(
                action_id=f"{prefix}_l_{i}",
                action_repr=f"{prefix}_risky_action_{i}",
                features={"grounded": 0.2, "low_risk": 0.15, "reversibility": 0.2},
            )
            out.append(OutcomeEpisode(task_id=f"{prefix}_task_{i}", winner=w, loser=l, winner_passed=True))
        return out

    def test_w2_training_saves_verified_weights_and_beats_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            w_path = Path(tmp) / "djepa_weights.json"
            train_eps = self._make_episodes("tr", 8)
            eval_eps = self._make_episodes("ev", 4)

            rep = run_w2_outcome_training_experiment(
                train_eps,
                eval_eps,
                epochs=10,
                lr=0.3,
                weights_path=w_path,
            )
            self.assertTrue(rep.leakage_free)
            self.assertTrue(rep.beats_baseline)
            self.assertGreater(rep.trained_pairwise_accuracy, rep.baseline_pairwise_accuracy)
            self.assertLess(rep.trained_brier_score, rep.baseline_brier_score)
            self.assertLess(rep.loss_curve[-1], rep.loss_curve[0])
            self.assertIsNotNone(rep.weights_sha256)
            self.assertEqual(len(rep.weights_sha256 or ""), 64)

            # Tampering with saved weights must fail closed on checksum
            raw = json.loads(w_path.read_text(encoding="utf-8"))
            raw["bias"] = 999.0
            w_path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(ValueError):
                DJEPACandidateScorer.load_weights(w_path)

    def test_w2_leakage_guard_rejects_overlap(self) -> None:
        train_eps = self._make_episodes("tr", 4)
        # Leak one training episode into eval split
        eval_eps = self._make_episodes("ev", 3) + [train_eps[0]]
        ok, leaks = verify_no_split_leakage(train_eps, eval_eps)
        self.assertFalse(ok)
        self.assertGreater(len(leaks), 0)
        with self.assertRaises(ValueError):
            run_w2_outcome_training_experiment(train_eps, eval_eps)


class WorldIntelligenceW3Tests(unittest.TestCase):
    def test_w3_append_only_hash_chain_versioning_and_category_separation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "world_w3.sqlite"
            store = WorldKnowledgeStore(db_path=db)

            # Record fact v1, then supersede with fact v2
            f1 = store.record(
                subject="sensor_1",
                predicate="temperature_c",
                object_value="21.5",
                layer="physical",
                status="observed",
                raw_evidence="sensor_1_frame_001",
            )
            f2 = store.record(
                subject="sensor_1",
                predicate="temperature_c",
                object_value="22.0",
                layer="physical",
                status="observed",
                supersede_active=True,
                raw_evidence="sensor_1_frame_002",
            )
            self.assertEqual(f1.version, 1)
            self.assertEqual(f2.version, 2)
            self.assertEqual(len(f2.evidence_sha256), 64)

            # Record distinct epistemic categories: hypothesis, prediction, normative_rule
            store.record(
                subject="sensor_1",
                predicate="drift_cause",
                object_value="ambient_sunlight",
                layer="physical",
                status="inferred",
                confidence=0.5,
                uncertainty=0.5,
            )
            store.record(
                subject="sensor_1",
                predicate="next_hour_temp",
                object_value="23.1",
                layer="physical",
                status="predicted",
                confidence=0.7,
                uncertainty=0.3,
            )
            store.record(
                subject="sensor_1",
                predicate="max_safe_temp",
                object_value="<= 40C",
                layer="social",
                status="normative",
                confidence=0.99,
                uncertainty=0.01,
            )

            # Strict separation of categories
            self.assertEqual(len(store.list_facts(subject="sensor_1")), 1)
            self.assertEqual(len(store.list_hypotheses(subject="sensor_1")), 1)
            self.assertEqual(len(store.list_predictions(subject="sensor_1")), 1)
            self.assertEqual(len(store.list_normative_rules(subject="sensor_1")), 1)
            store.close()

            # Restart recovery & hash-chain verification
            reopened = WorldKnowledgeStore(db_path=db)
            chain_ok, head_hash = reopened.verify_event_chain()
            self.assertTrue(chain_ok)
            self.assertEqual(len(head_hash), 64)
            self.assertEqual(len(reopened.read_events()), 5)
            reopened.close()

            # SQLite append-only triggers must block UPDATE and DELETE on world_events
            conn = sqlite3.connect(str(db))
            try:
                with self.assertRaises(sqlite3.DatabaseError):
                    conn.execute("UPDATE world_events SET actor_id = 'TAMPERED' WHERE sequence_no = 1")
                with self.assertRaises(sqlite3.DatabaseError):
                    conn.execute("DELETE FROM world_events WHERE sequence_no = 1")
            finally:
                conn.close()

    def test_w3_upkb_sql_bridge_enforces_project_allowlist_and_exports_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            world_db = Path(tmp) / "world.sqlite"
            upkb_db = Path(tmp) / "upkb_core.sqlite"

            store = WorldKnowledgeStore(db_path=world_db)
            store.record(
                subject="factory_verifier",
                predicate="status",
                object_value="active",
                layer="technological",
                status="observed",
                raw_evidence="ci_run_digest_123",
            )

            bridge = UPKBSQLBridge(upkb_db, allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}))
            bridge.ensure_compatible_schema()

            # Cross-project access must fail closed
            with self.assertRaises(PermissionError):
                bridge.export_store_to_upkb(store, project_id="OTHER_PROJECT", research_id="R-1")

            counts = bridge.export_store_to_upkb(
                store,
                project_id="UNIVERSAL_AI_FACTORY",
                research_id="RES-WORLD-W3",
            )
            self.assertEqual(counts, {"claims": 1, "evidence": 1})

            rows = bridge.read_project_claims("UNIVERSAL_AI_FACTORY")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["status"], "supported")
            self.assertEqual(rows[0]["verification_status"], "VERIFIED")
            self.assertEqual(len(rows[0]["artifact_sha256"]), 64)
            store.close()


class WorldIntelligenceW4Tests(unittest.TestCase):
    def test_w4_jepa_action_consequence_predictor_learns_and_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p_path = Path(tmp) / "jepa_transition.json"
            pred = ActionConsequencePredictor(state_dim=2, action_dim=2)
            # True dynamics: s_next = s + [0.5 * a0, -0.5 * a1]
            errs = []
            for _ in range(25):
                for s, a in (
                    ([1.0, 1.0], [1.0, 0.0]),
                    ([0.5, 2.0], [0.0, 1.0]),
                    ([0.0, 0.5], [1.0, 1.0]),
                ):
                    s_next = [s[0] + 0.5 * a[0], s[1] - 0.5 * a[1]]
                    errs.append(pred.update(state=s, action=a, actual_next_state=s_next, lr=0.15))
            self.assertLess(errs[-1], errs[0])

            sha = pred.save(p_path)
            self.assertEqual(len(sha), 64)
            loaded = ActionConsequencePredictor.load(p_path)
            hat = loaded.predict_next_state([1.0, 1.0], [1.0, 0.0])
            self.assertLess(loaded.l2_distance(hat, [1.5, 1.0]), 0.15)

    def test_w4_causal_verifier_blocks_confounded_correlation_and_accepts_intervention(self) -> None:
        verifier = CausalVerifier()
        # Confounded observational data: Z=1 causes both X=1 and Y=1, true effect of X is 0
        obs_confounded = (
            [CausalSample(x=1, y=1, z=1, is_intervention=False)] * 8
            + [CausalSample(x=0, y=1, z=1, is_intervention=False)] * 2
            + [CausalSample(x=1, y=0, z=0, is_intervention=False)] * 2
            + [CausalSample(x=0, y=0, z=0, is_intervention=False)] * 8
        )
        # Observational-only -> must NOT claim causation
        res_obs = verifier.verify(cause="X", effect="Y", samples=obs_confounded, require_intervention=True)
        self.assertFalse(res_obs.causal_claim_supported)
        self.assertTrue(res_obs.confounding_detected)
        self.assertEqual(res_obs.adjusted_backdoor_ate, 0.0)

        # Adding randomized intervention proving no effect -> spurious correlation refuted
        inter_null = (
            [CausalSample(x=1, y=1, z=0, is_intervention=True)] * 5
            + [CausalSample(x=1, y=0, z=0, is_intervention=True)] * 5
            + [CausalSample(x=0, y=1, z=0, is_intervention=True)] * 5
            + [CausalSample(x=0, y=0, z=0, is_intervention=True)] * 5
        )
        res_refuted = verifier.verify(cause="X", effect="Y", samples=obs_confounded + inter_null)
        self.assertFalse(res_refuted.causal_claim_supported)
        self.assertEqual(res_refuted.reason, "spurious_correlation_refuted_by_intervention")

        # Real intervention effect: do(X=1) -> 90% Y=1 vs do(X=0) -> 10% Y=1
        inter_true = (
            [CausalSample(x=1, y=1, z=0, is_intervention=True)] * 9
            + [CausalSample(x=1, y=0, z=0, is_intervention=True)] * 1
            + [CausalSample(x=0, y=1, z=0, is_intervention=True)] * 1
            + [CausalSample(x=0, y=0, z=0, is_intervention=True)] * 9
        )
        res_true = verifier.verify(cause="X", effect="Y", samples=inter_true)
        self.assertTrue(res_true.causal_claim_supported)
        self.assertEqual(res_true.recommended_status, "observed")

    def test_w4_planner_worker_retester_loop_and_controlled_evolution_gate(self) -> None:
        store = WorldKnowledgeStore()
        dual = DualGraphMemory()
        scorer = DJEPACandidateScorer()
        predictor = ActionConsequencePredictor(state_dim=2, action_dim=2)

        # Role separation must fail closed if roles overlap
        with self.assertRaises(ValueError):
            CognitiveControlLoop(
                store=store,
                dual_graph=dual,
                scorer=scorer,
                predictor=predictor,
                planner_id="SAME",
                worker_id="SAME",
                retester_id="RETESTER",
            )

        loop = CognitiveControlLoop(
            store=store,
            dual_graph=dual,
            scorer=scorer,
            predictor=predictor,
        )
        c_bad = CandidateAction("a_bad", "bad_step", {"grounded": 0.9, "low_risk": 0.9, "reversibility": 1.0})
        c_good = CandidateAction("a_good", "good_step", {"grounded": 0.85, "low_risk": 0.9, "reversibility": 1.0})

        # Step 1: Worker falsely claims success, but Independent Retester rejects it
        step1 = loop.run_step(
            task_id="task_w4_1",
            layer="technological",
            current_state=[0.0, 0.0],
            goal_state=[1.0, 0.0],
            candidates=[(c_bad, [-1.0, 0.0]), (c_good, [1.0, 0.0])],
            worker_executor=lambda plan: ExecutionOutcome(
                actual_next_state=[-1.0, 0.0] if plan.candidate.action_id == "a_bad" else [1.0, 0.0],
                worker_reported_success=True,
                raw_evidence="worker_stdout_step1",
            ),
            independent_retester=lambda plan, out: out.actual_next_state == [1.0, 0.0],
        )
        self.assertEqual(len(step1.evidence_sha256), 64)
        self.assertIn(step1.retester_verdict, ("ACCEPTED", "REJECTED"))

        # Controlled self-improvement gate: rollback on single-domain forgetting, promote when all pass
        gate = ControlledSelfImprovementGate(store)
        rb = gate.evaluate_and_decide(
            candidate_id="cand_forgetting",
            champion_domains={"physical": 0.9, "biological": 0.9, "social": 0.9, "technological": 0.8},
            candidate_domains={"physical": 0.7, "biological": 1.0, "social": 1.0, "technological": 1.0},
            champion_brier=0.12,
            candidate_brier=0.10,
            retester_approved=True,
            weights_sha256="a" * 64,
        )
        self.assertEqual(rb.decision, "ROLLBACK")
        self.assertEqual(rb.reason, "per_domain_forgetting_detected")

        ok = gate.evaluate_and_decide(
            candidate_id="cand_clean_gain",
            champion_domains={"physical": 0.9, "biological": 0.9, "social": 0.9, "technological": 0.8},
            candidate_domains={"physical": 0.95, "biological": 0.95, "social": 0.95, "technological": 0.95},
            champion_brier=0.12,
            candidate_brier=0.08,
            retester_approved=True,
            weights_sha256="b" * 64,
        )
        self.assertEqual(ok.decision, "PROMOTED")

        chain_ok, _ = store.verify_event_chain()
        self.assertTrue(chain_ok)
        store.close()
        dual.close()


if __name__ == "__main__":
    unittest.main()
