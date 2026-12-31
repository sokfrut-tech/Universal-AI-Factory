"""W6-C Conformance Tests: Calibration, Prioritizer, LearningReviewGate & W5-S5 Handoff (W6-13..W6-18).

Verifies all 6 canonical Stage C criteria specified in `docs/W6_0_COGNITIVE_EXPERIENCE_AND_LEARNING_CORE_SPEC_2026-12-30.md`
under `W6-ADR-01` (single-store `W6ExperienceStore.w6_episode_events` persistence + replay) and the Issue #16 Stage 3
Verdict/Abort decision table:
- `W6-13`: Strictly segregated `UncertaintyCalibrator` (Mode A binary vs Mode B continuous stratified per-nominal
  coverage over `{0.80, 0.90}`, mixed-kind fail-closed rejection, `CLOSED_OPERATIONAL_FAILURE` exclusion,
  `W6ExperienceStore` event-replay persistence, and full unkeyed hash-chain rewrite defense via Ed25519 verification).
- `W6-14`: Honest `INSUFFICIENT_EVIDENCE` abstention (`< min_calibration_samples`, `< 2` independence groups,
  OOD/split-leakage, under-sampled continuous nominal stratum, unresolved `HIGH` contradiction -> `status =
  "INSUFFICIENT_EVIDENCE"`, `abstain = True`, ALL numeric metrics `None`) + `validate_upkb.py` 33/33 JSON Schemas
  PASS + strict schema negative tests (`review_verdict` enum parity & `unresolved_high_contradiction_count > 0`).
- `W6-15`: Deterministic `ExperimentPrioritizer` (`VoI` Bayesian binary entropy, verified `+0.25` unresolved-`HIGH`-
  contradiction bonus vs fake contradiction ID `0.0` bonus, `max_budget_usd == 0.0` zero-budget normalization,
  over-budget exclusion, `abstain_recommended = True` when zero executable candidates remain, deterministic tie-
  breaking, and verified `calibration_snapshot_digest` binding).
- `W6-16`: Anti-repeat guard (`W6-I05`) — blocks re-proposing a `CLOSED_REFUTED` approach without grounded
  `new_rationale`/`rationale_change_refs` (`BLOCKED_REFUTED_NO_NEW_RATIONALE`), allows grounded `new_rationale`
  (`ALLOWED_WITH_NEW_RATIONALE`), and proves `CLOSED_OPERATIONAL_FAILURE` is NEVER misclassified as scientific
  refutation (`CLEAR`).
- `W6-17`: `LearningReviewGate` 4-role cryptographic separation (`W6-I09`), 3-stage append-only event lifecycle in
  `W6ExperienceStore.w6_episode_events`, exact 5-row Stage 3 Verdict/Abort decision table (Priority 0 abort emits
  ZERO `CandidateLesson`; Priority 1 `REJECT` -> `REJECTED`; Priority 2 `ABSTAIN` -> `ABSTAIN`; Priority 3
  `APPROVE_CANDIDATE` with failed scientific admission -> `ABSTAIN`; Priority 4 all passing -> `APPROVED_CANDIDATE_ONLY`),
  crash-recovery inspection via `get_lesson_review_status()` / `list_pending_reviews()`, cross-project isolation, and
  unkeyed hash-chain rewrite defense.
- `W6-18`: Zero direct authority (`authoritative_upkb_committed = False`, `active_weights_mutated = False`) +
  `build_w5_s5_proposal_inputs_from_candidate_lesson` read-only Section 5.3 adapter enforcing all 6 preconditions +
  real end-to-end invocation of frozen `KnowledgeProposalEngine.create_proposal(**kwargs)` producing a valid
  `PROPOSAL_READY` with `authoritative_upkb_written = False` and zero bytes modified in a migrated `0001–0006` UPKB DB.
"""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "UPKB" / "tools"
TESTS_DIR = ROOT / "tests"
for _p in (str(TOOLS_DIR), str(TESTS_DIR), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scientific_center import (  # noqa: E402
    CognitiveEpisodeManager,
    ContradictionEngine,
    EvidenceMemoryIndex,
    ExperimentCandidate,
    ExperimentPrioritizer,
    HypothesisGraphEngine,
    KnowledgeProposalEngine,
    LearningReviewGate,
    ProposalPolicy,
    UncertaintyCalibrator,
    W5S5PublicationStagingStore,
    W6ExperienceStore,
    W6MemoryStore,
    W6PrimaryVerifiedW5Bundle,
    build_w5_s5_proposal_inputs_from_candidate_lesson,
    compute_expected_information_gain,
    compute_expected_stage3_verdict,
    create_signed_w6_trust_bundle,
    protocol_delta_ref_from_revision,
    sign_preregistered_prediction,
    validate_w6c_contract,
    verify_candidate_lesson,
    verify_protocol_revision,
)
from scientific_center.w6_episode_graph import GENESIS_EVENT_HASH, _compute_event_hash  # noqa: E402
from test_w5_s4a_independent_critic import CRITIC_CODE_REV, SAMPLE_DATASET_FILES, _sha  # noqa: E402
from test_w5_s5a_knowledge_proposal import APPROVAL_POLICY_SHA, _create_migrated_upkb_db  # noqa: E402
from test_w5_s5c_promotion_gate import _clean_tempdir  # noqa: E402
from test_w6_a_episode_graph import (  # noqa: E402
    _make_episode_manager,
    _make_w6_test_env,
    _record_outcome_from_bundle,
)
from test_w6_b_memory_contradictions import (  # noqa: E402
    _build_custom_w5_s4_bundle,
    _make_memory_index,
)

HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None
DEFAULT_FSIG = _sha(b"5-col-csv-v2")


def _make_w6c_stack(
    work_dir: Path,
    *,
    allowed_projects: frozenset[str] = frozenset({"UNIVERSAL_AI_FACTORY"}),
    env: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a complete W6-A + W6-B + W6-C stack sharing ONE `W6ExperienceStore` (`W6-ADR-01`)."""
    e = env or _make_w6_test_env()
    exp_store = W6ExperienceStore(work_dir / "w6_exp.sqlite3")
    mem_store = W6MemoryStore(work_dir / "w6_mem.sqlite3")
    ep_mgr = _make_episode_manager(store=exp_store, env=e, allowed_projects=allowed_projects)
    graph = HypothesisGraphEngine(
        store=exp_store,
        w6_trust_bundle=e["w6_tb"],
        allowed_projects=allowed_projects,
        clock=lambda: e["ts"]["now_iso"],
    )
    mem_idx = _make_memory_index(
        mem_store=mem_store,
        exp_store=exp_store,
        env=e,
        allowed_projects=allowed_projects,
    )
    contra = ContradictionEngine(
        memory_index=mem_idx,
        allowed_projects=allowed_projects,
        clock=lambda: e["ts"]["now_iso"],
    )
    calibrator = UncertaintyCalibrator(
        memory_index=mem_idx,
        contradiction_engine=contra,
        allowed_projects=allowed_projects,
        synthesizer_id="W6-SYNTH-1",
        synthesizer_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
        clock=lambda: e["ts"]["now_iso"],
    )
    prioritizer = ExperimentPrioritizer(
        memory_index=mem_idx,
        contradiction_engine=contra,
        allowed_projects=allowed_projects,
        clock=lambda: e["ts"]["now_iso"],
    )
    review_gate = LearningReviewGate(
        memory_index=mem_idx,
        contradiction_engine=contra,
        allowed_projects=allowed_projects,
        clock=lambda: e["ts"]["now_iso"],
    )
    return {
        "env": e,
        "exp_store": exp_store,
        "mem_store": mem_store,
        "ep_mgr": ep_mgr,
        "graph": graph,
        "mem_idx": mem_idx,
        "contra": contra,
        "calibrator": calibrator,
        "prioritizer": prioritizer,
        "review_gate": review_gate,
        "registered_nodes": set(),
    }


def _seed_w6_episode(
    stack: dict[str, Any],
    work_dir: Path,
    *,
    episode_id: str,
    prediction_id: str,
    execution_id: str,
    node_id: str,
    project_id: str = "UNIVERSAL_AI_FACTORY",
    prediction_kind: str = "binary_event_probability",
    target_observable: str = "criterion_met",
    predicted_probability: float | None = 0.85,
    predicted_point: float | None = None,
    predicted_lower: float | None = None,
    predicted_upper: float | None = None,
    nominal_coverage: float | None = None,
    domains: tuple[str, ...] = ("technological",),
    constraints: tuple[str, ...] = ("no_authoritative_upkb_writes", "budget_zero_usd"),
    seed: int = 101,
    holdout_f1: float = 0.92,
    neg_ctrl_f1: float = 0.45,
    holdout_count: int = 8,
    split_leakage_detected: bool = False,
    out_of_distribution: bool = False,
    close_refuted_category: str | None = None,
    operational_failure: bool = False,
    feature_schema_signature: str = DEFAULT_FSIG,
) -> dict[str, Any]:
    """End-to-end helper: register node -> open episode -> pre-register prediction -> bind/run W5 -> index in W6MemoryStore."""
    e = stack["env"]
    ep_mgr: CognitiveEpisodeManager = stack["ep_mgr"]
    graph: HypothesisGraphEngine = stack["graph"]
    mem_idx: EvidenceMemoryIndex = stack["mem_idx"]

    node_key = (project_id, node_id)
    if node_key not in stack["registered_nodes"]:
        graph.register_node(
            project_id=project_id,
            node_id=node_id,
            statement=f"Hypothesis node {node_id} for {project_id}",
        )
        stack["registered_nodes"].add(node_key)

    pred_kwargs: dict[str, Any] = {
        "prediction_id": prediction_id,
        "episode_id": episode_id,
        "project_id": project_id,
        "hypothesis_id": node_id,
        "prediction_kind": prediction_kind,
        "target_observable": target_observable,
        "uncertainty_note": f"Pre-registered forecast for {episode_id}.",
        "committed_at": e["ts"]["pred_ts"],
        "episode_author_id": "W6-EP-AUTHOR-1",
        "episode_author_private_key_seed_hex": e["w6_keys"]["episode_author"]["priv"],
    }
    if prediction_kind == "binary_event_probability":
        pred_kwargs["predicted_probability"] = predicted_probability if predicted_probability is not None else 0.85
    else:
        pred_kwargs["predicted_point"] = predicted_point if predicted_point is not None else 0.85
        pred_kwargs["predicted_lower"] = predicted_lower if predicted_lower is not None else 0.75
        pred_kwargs["predicted_upper"] = predicted_upper if predicted_upper is not None else 0.95
        pred_kwargs["nominal_coverage"] = nominal_coverage if nominal_coverage is not None else 0.80

    signed_pred = sign_preregistered_prediction(**pred_kwargs)

    w5 = _build_custom_w5_s4_bundle(
        env=e,
        work_dir=work_dir,
        signed_prediction_digest=signed_pred["signed_prediction_digest"],
        execution_id=execution_id,
        project_id=project_id,
        domains=domains,
        seed=seed,
        holdout_f1=holdout_f1,
        neg_ctrl_f1=neg_ctrl_f1,
        holdout_count=holdout_count,
        split_leakage_detected=split_leakage_detected,
        out_of_distribution=out_of_distribution,
        execution_succeeded=not operational_failure,
        run_s4=not operational_failure,
    )

    ep_mgr.open_episode(
        episode_id=episode_id,
        project_id=project_id,
        research_task=w5["task"],
        hypothesis_set=w5["hset"],
        domains=domains,
        constraints=constraints,
        tool_id="scientific_center.chronological_holdout_eval",
        tool_version="1.0.0",
        feature_schema_signature=feature_schema_signature,
    )
    ep_mgr.record_context_retrieved(
        project_id=project_id,
        episode_id=episode_id,
        retrieval_digest=_sha(f"ret:{episode_id}".encode("utf-8")),
    )
    if out_of_distribution:
        ep = ep_mgr.record_epistemic_abstention(
            project_id=project_id,
            episode_id=episode_id,
            failure_category="OOD",
        )
        indexed = mem_idx.index_episode(
            project_id=project_id,
            episode_id=episode_id,
            target_hypothesis_id=node_id,
        )
        return {"prediction": signed_pred, "bundle": w5, "episode": ep, "indexed": indexed}

    ep_mgr.preregister_prediction(
        project_id=project_id,
        episode_id=episode_id,
        prediction=signed_pred,
    )

    if operational_failure:
        ep = ep_mgr.record_operational_failure(
            project_id=project_id,
            episode_id=episode_id,
            failure_category="PRE_SPEC_OPERATIONAL_ERROR",
            error_code="SANDBOX_PREP_IO_ERROR",
        )
        indexed = mem_idx.index_episode(
            project_id=project_id,
            episode_id=episode_id,
            target_hypothesis_id=node_id,
        )
        return {"prediction": signed_pred, "bundle": w5, "episode": ep, "indexed": indexed}

    ep_mgr.bind_experiment(
        project_id=project_id,
        episode_id=episode_id,
        experiment_spec=w5["spec"],
        execution_authorization=w5["auth"],
    )
    ep = _record_outcome_from_bundle(ep_mgr, project_id=project_id, episode_id=episode_id, w5=w5)
    if close_refuted_category is not None:
        ep = ep_mgr.record_scientific_refutation(
            project_id=project_id,
            episode_id=episode_id,
            failure_category=close_refuted_category,
        )
    indexed = mem_idx.index_episode(
        project_id=project_id,
        episode_id=episode_id,
        target_hypothesis_id=node_id,
        execution_receipt=w5["receipt"],
        telemetry_envelope=w5["telemetry"],
        verification_decision_envelope=w5["gate_res"].decision_envelope,
        verification_attestation=w5["gate_res"].verification_attestation,
        evidence_bundle=w5["evidence_bundle"],
        critic_report=w5["critic_res"].critic_report,
        critic_review_envelope=w5["critic_res"].critic_review_envelope,
        raw_provenance_receipt=w5["raw_provenance_receipt"],
        metrics_output_bytes=w5["metrics_bytes"],
        handler_v2_input_artifacts=w5["input_artifacts"],
        handler_v2_output_artifacts=w5["output_artifacts"],
        expected_input_digest=w5["expected_input_digest"],
    )
    return {"prediction": signed_pred, "bundle": w5, "episode": ep, "indexed": indexed}


def _rewrite_w6_experience_event_payload_and_rehash(
    db_path: Path,
    *,
    project_id: str,
    transition_id: str,
    mutate_fn: Any,
) -> None:
    """Adversarial test helper: directly mutate a `w6_episode_events` payload in SQLite and rewrite the unkeyed hash-chain."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("BEGIN IMMEDIATE")
        saved_triggers = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'w6_episode_events'"
        ).fetchall()
        for tname, _ in saved_triggers:
            conn.execute(f'DROP TRIGGER IF EXISTS "{tname}"')
        rows = conn.execute(
            """
            SELECT sequence_no, event_id, project_id, episode_id, transition_id, idempotency_key,
                   actor_id, actor_role, occurred_at, payload_json
            FROM w6_episode_events
            WHERE project_id = ?
            ORDER BY sequence_no ASC
            """,
            (project_id,),
        ).fetchall()
        prev_hash = GENESIS_EVENT_HASH
        mutated_any = False
        for row in rows:
            seq_no, ev_id, proj, ep_id, trans_id, idem_key, actor_id, actor_role, occ_at, pjson = row
            payload = json.loads(pjson)
            if trans_id == transition_id and not mutated_any:
                mutate_fn(payload)
                mutated_any = True
            new_pjson = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
            new_hash = _compute_event_hash(
                event_id=str(ev_id),
                project_id=str(proj),
                episode_id=str(ep_id),
                transition_id=str(trans_id),
                idempotency_key=str(idem_key),
                actor_id=str(actor_id),
                actor_role=str(actor_role),
                occurred_at=str(occ_at),
                payload_json=new_pjson,
                previous_hash=prev_hash,
            )
            conn.execute(
                "UPDATE w6_episode_events SET payload_json = ?, previous_hash = ?, event_hash = ? WHERE sequence_no = ?",
                (new_pjson, prev_hash, new_hash, int(seq_no)),
            )
            prev_hash = new_hash
        assert mutated_any, f"expected at least one event with transition_id={transition_id!r}"
        for _, tsql in saved_triggers:
            if tsql:
                conn.execute(tsql)
        conn.execute("COMMIT")
    finally:
        conn.close()


@unittest.skipUnless(HAS_JSONSCHEMA, "jsonschema required for W6-C contract validation tests")
class TestW6CCalibrationPrioritizerReviewGate(unittest.TestCase):
    """Canonical W6-C test suite covering W6-13 through W6-18."""

    def test_w6_13_segregated_binary_and_continuous_calibration_and_tamper_defense(self) -> None:
        """W6-13: Strictly segregated Mode A binary & Mode B continuous calibration + operational failure exclusion + tamper defense."""
        with _clean_tempdir("w6_13_") as td:
            work_dir = Path(td)
            stack = _make_w6c_stack(work_dir)
            cal: UncertaintyCalibrator = stack["calibrator"]

            # 1. Seed 5 verified binary episodes across 3 distinct independence groups (3 positive + 2 scientifically refuted)
            bin_specs = [
                ("W6E-BIN-1", "W6P-BIN-1", "EXEC-BIN-1", "W6N-H-BIN-A", ("technological",), 11, 0.90, 0.92, 0.45, None),
                ("W6E-BIN-2", "W6P-BIN-2", "EXEC-BIN-2", "W6N-H-BIN-A", ("technological",), 12, 0.80, 0.90, 0.45, None),
                ("W6E-BIN-3", "W6P-BIN-3", "EXEC-BIN-3", "W6N-H-BIN-B", ("cognitive",), 13, 0.85, 0.88, 0.45, None),
                ("W6E-BIN-4", "W6P-BIN-4", "EXEC-BIN-4", "W6N-H-BIN-B", ("cognitive",), 14, 0.25, 0.46, 0.45, "NEGATIVE_CONTROL_FAIL"),
                ("W6E-BIN-5", "W6P-BIN-5", "EXEC-BIN-5", "W6N-H-BIN-C", ("biological",), 15, 0.20, 0.44, 0.45, "NEGATIVE_CONTROL_FAIL"),
            ]
            bin_ids: list[str] = []
            for eid, pid, xid, nid, doms, seed, p_prob, f1, neg, ref_cat in bin_specs:
                res = _seed_w6_episode(
                    stack,
                    work_dir,
                    episode_id=eid,
                    prediction_id=pid,
                    execution_id=xid,
                    node_id=nid,
                    prediction_kind="binary_event_probability",
                    target_observable="criterion_met",
                    predicted_probability=p_prob,
                    domains=doms,
                    seed=seed,
                    holdout_f1=f1,
                    neg_ctrl_f1=neg,
                    close_refuted_category=ref_cat,
                )
                bin_ids.append(eid)
                self.assertEqual(res["episode"]["state"], "CLOSED_REFUTED" if ref_cat else "OUTCOME_RECORDED")

            # Seed an operational failure episode WITH pre-registered binary prediction -> MUST be excluded (never y=0!)
            op_res = _seed_w6_episode(
                stack,
                work_dir,
                episode_id="W6E-OP-CRASH-1",
                prediction_id="W6P-OP-CRASH-1",
                execution_id="EXEC-OP-CRASH-1",
                node_id="W6N-H-BIN-A",
                prediction_kind="binary_event_probability",
                target_observable="criterion_met",
                predicted_probability=0.99,
                domains=("technological",),
                seed=99,
                operational_failure=True,
            )
            self.assertEqual(op_res["episode"]["state"], "CLOSED_OPERATIONAL_FAILURE")

            # Mode A binary snapshot (passing bin_ids + operational crash proves operational failure is excluded!)
            bin_snap = cal.compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-BIN-001",
                episode_ids=[*bin_ids, "W6E-OP-CRASH-1"],
                min_calibration_samples=5,
            )
            self.assertEqual(bin_snap.status, "CALIBRATED")
            self.assertFalse(bin_snap.abstain)
            self.assertEqual(bin_snap.prediction_kind, "binary_event_probability")
            self.assertEqual(bin_snap.sample_count, 5)
            self.assertEqual(bin_snap.independence_group_count, 5)
            # Exact hand-checked binary metrics: pairs = [(0.90,1),(0.80,1),(0.85,1),(0.25,0),(0.20,0)]
            # Brier = (0.01 + 0.04 + 0.0225 + 0.0625 + 0.04) / 5 = 0.035; overconfidence_gap = 0.60 - 0.60 = 0.0
            self.assertAlmostEqual(bin_snap.brier_score, 0.035, places=6)
            self.assertIsNotNone(bin_snap.ece)
            self.assertGreaterEqual(bin_snap.ece, 0.0)
            self.assertAlmostEqual(bin_snap.overconfidence_gap, 0.0, places=6)
            # Strict Mode A segregation: ALL continuous fields MUST be None!
            self.assertIsNone(bin_snap.mae)
            self.assertIsNone(bin_snap.rmse)
            self.assertIsNone(bin_snap.empirical_coverage)
            self.assertIsNone(bin_snap.per_nominal_coverage_stats)
            self.assertIsNone(bin_snap.aggregate_interval_calibration_error)
            self.assertIsNone(bin_snap.max_group_interval_error)
            self.assertNotIn(op_res["episode"]["episode_digest"], bin_snap.matched_episode_digests)

            # 2. Seed 10 verified continuous episodes stratified across TWO nominal coverages ({0.80: 5, 0.90: 5})
            cont_ids: list[str] = []
            s80_cases = [
                (0.80, 0.72, 0.88, 0.82, "W6N-H-CONT-A", ("technological",), 21),
                (0.82, 0.74, 0.90, 0.84, "W6N-H-CONT-A", ("technological",), 22),
                (0.84, 0.76, 0.92, 0.86, "W6N-H-CONT-B", ("cognitive",), 23),
                (0.86, 0.78, 0.94, 0.88, "W6N-H-CONT-B", ("cognitive",), 24),
                (0.75, 0.70, 0.80, 0.90, "W6N-H-CONT-C", ("biological",), 25),  # outside [0.70, 0.80]
            ]
            for idx, (pt, lo, hi, obs, nid, doms, seed) in enumerate(s80_cases, start=1):
                eid = f"W6E-C80-{idx}"
                _seed_w6_episode(
                    stack, work_dir, episode_id=eid, prediction_id=f"W6P-C80-{idx}", execution_id=f"EXEC-C80-{idx}",
                    node_id=nid, prediction_kind="continuous_metric_interval", target_observable="holdout_f1",
                    predicted_point=pt, predicted_lower=lo, predicted_upper=hi, nominal_coverage=0.80,
                    domains=doms, seed=seed, holdout_f1=obs, neg_ctrl_f1=0.45,
                )
                cont_ids.append(eid)

            s90_cases = [
                (0.85, 0.75, 0.95, 0.87, "W6N-H-CONT-A", ("technological",), 31),
                (0.86, 0.76, 0.96, 0.88, "W6N-H-CONT-A", ("technological",), 32),
                (0.87, 0.77, 0.97, 0.89, "W6N-H-CONT-B", ("cognitive",), 33),
                (0.88, 0.78, 0.98, 0.90, "W6N-H-CONT-B", ("cognitive",), 34),
                (0.89, 0.79, 0.99, 0.91, "W6N-H-CONT-C", ("biological",), 35),
            ]
            for idx, (pt, lo, hi, obs, nid, doms, seed) in enumerate(s90_cases, start=1):
                eid = f"W6E-C90-{idx}"
                _seed_w6_episode(
                    stack, work_dir, episode_id=eid, prediction_id=f"W6P-C90-{idx}", execution_id=f"EXEC-C90-{idx}",
                    node_id=nid, prediction_kind="continuous_metric_interval", target_observable="holdout_f1",
                    predicted_point=pt, predicted_lower=lo, predicted_upper=hi, nominal_coverage=0.90,
                    domains=doms, seed=seed, holdout_f1=obs, neg_ctrl_f1=0.45,
                )
                cont_ids.append(eid)

            cont_snap = cal.compute_continuous_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-CONT-001",
                episode_ids=cont_ids,
                min_calibration_samples=5,
                min_group_samples=5,
            )
            self.assertEqual(cont_snap.status, "CALIBRATED")
            self.assertFalse(cont_snap.abstain)
            self.assertEqual(cont_snap.prediction_kind, "continuous_metric_interval")
            self.assertEqual(cont_snap.sample_count, 10)
            self.assertEqual(cont_snap.independence_group_count, 10)
            self.assertIsNone(cont_snap.brier_score)
            self.assertIsNone(cont_snap.ece)
            self.assertIsNone(cont_snap.overconfidence_gap)
            # 0.80 stratum: 4/5 = 0.80 (err 0.00); 0.90 stratum: 5/5 = 1.00 (err 0.10)
            # weighted aggregate_interval_calibration_error = 0.05; max = 0.10; empirical_coverage = 9/10 = 0.90
            self.assertAlmostEqual(cont_snap.empirical_coverage, 0.90, places=6)
            self.assertAlmostEqual(cont_snap.aggregate_interval_calibration_error, 0.05, places=6)
            self.assertAlmostEqual(cont_snap.max_group_interval_error, 0.10, places=6)
            self.assertIsNotNone(cont_snap.mae)
            self.assertIsNotNone(cont_snap.rmse)
            assert cont_snap.per_nominal_coverage_stats is not None
            self.assertEqual(len(cont_snap.per_nominal_coverage_stats), 2)

            # 3. Fail-closed mixed-kind rejection (NEVER mix binary & continuous episodes!)
            with self.assertRaisesRegex(PermissionError, "w6_calibration_mixed_prediction_kind"):
                cal.compute_binary_snapshot(
                    project_id="UNIVERSAL_AI_FACTORY",
                    snapshot_id="W6CAL-MIX-FAIL",
                    episode_ids=[bin_ids[0], cont_ids[0]],
                )
            with self.assertRaisesRegex(PermissionError, "w6_calibration_mixed_prediction_kind"):
                cal.compute_continuous_snapshot(
                    project_id="UNIVERSAL_AI_FACTORY",
                    snapshot_id="W6CAL-MIX-FAIL-2",
                    episode_ids=[cont_ids[0], bin_ids[0]],
                )

            # 4. W6-ADR-01: Single-store W6ExperienceStore integrity + honest persistence reporting + replay verification
            integrity = stack["exp_store"].verify_integrity()
            self.assertTrue(integrity.ok)
            self.assertFalse(integrity.full_store_rollback_protected)
            self.assertFalse(integrity.external_anti_rollback)
            replayed = cal.get_verified_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                calibration_snapshot_digest=bin_snap.calibration_snapshot_digest,
                expected_prediction_kind="binary_event_probability",
                require_calibrated=True,
            )
            self.assertEqual(replayed.calibration_snapshot_digest, bin_snap.calibration_snapshot_digest)

            # 5. Adversarial full unkeyed hash-chain rewrite defense (Ed25519 verification MUST still catch forgery!)
            _rewrite_w6_experience_event_payload_and_rehash(
                work_dir / "w6_exp.sqlite3",
                project_id="UNIVERSAL_AI_FACTORY",
                transition_id="W6_CALIBRATION_SNAPSHOT_RECORDED",
                mutate_fn=lambda p: p["calibration_snapshot"].__setitem__("brier_score", 0.0),
            )
            with self.assertRaisesRegex(PermissionError, "w6_calibration_snapshot_digest_mismatch|signature"):
                cal.get_verified_snapshot(
                    project_id="UNIVERSAL_AI_FACTORY",
                    calibration_snapshot_digest=bin_snap.calibration_snapshot_digest,
                )

    def test_w6_14_insufficient_evidence_abstention_and_33_schema_validation(self) -> None:
        """W6-14: Honest INSUFFICIENT_EVIDENCE abstention across all 5 triggers + 33/33 UPKB schemas + negative schema tests."""
        # 1. Verify validate_upkb.py passes with 33 JSON Schemas checked
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "UPKB" / "tools" / "validate_upkb.py")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"validate_upkb.py failed:\n{proc.stdout}\n{proc.stderr}")
        self.assertGreaterEqual(int((__import__("re").search(r"(\d+) JSON Schemas checked", proc.stdout) or self.fail(f"missing schema count in {proc.stdout!r}")).group(1)), 33)

        # 2. Schema negative tests: forbidden review_verdict values & unresolved_high_contradiction_count > 0 with APPROVED
        dummy_hex = "a" * 64
        dummy_sig = "b" * 128
        base_lesson = {
            "contract": "factory.w6.candidate-lesson",
            "contract_version": 1,
            "lesson_id": "W6L-NEG-1",
            "project_id": "UNIVERSAL_AI_FACTORY",
            "epistemic_class": "candidate_lesson",
            "target_subject": "model:x",
            "target_predicate": "improves_f1",
            "target_layer": "cognitive",
            "statement": "Test statement",
            "applicability_scope": {
                "domains": ["technological"],
                "constraints": ["budget_zero_usd"],
                "out_of_scope": ["production_writes"],
            },
            "supporting_episode_digests": [dummy_hex],
            "primary_verified_episode_id": "W6E-1",
            "refuting_or_caveat_episode_digests": [],
            "unresolved_contradiction_ids": [],
            "unresolved_high_contradiction_count": 0,
            "primary_calibration_kind": "binary_event_probability",
            "binary_calibration_snapshot_digest": dummy_hex,
            "continuous_calibration_snapshot_digest": None,
            "episode_author_id": "W6-EP-AUTHOR-1",
            "experience_synthesizer_id": "W6-SYNTH-1",
            "learning_critic_id": "W6-CRITIC-1",
            "learning_verifier_id": "W6-VERIFIER-1",
            "review_verdict": "APPROVED_CANDIDATE_ONLY",
            "review_signatures": {
                "synthesizer_key_id": dummy_hex,
                "synthesizer_sig": dummy_sig,
                "critic_key_id": dummy_hex,
                "critic_sig": dummy_sig,
                "verifier_key_id": dummy_hex,
                "verifier_sig": dummy_sig,
            },
            "authoritative_upkb_committed": False,
            "active_weights_mutated": False,
            "w6_trust_bundle_digest": dummy_hex,
            "reviewed_at": "2026-12-30T12:00:00Z",
            "lesson_digest": dummy_hex,
        }
        validate_w6c_contract(base_lesson, schema_key="factory.w6.candidate-lesson")

        for bad_verdict in ("PENDING_REVIEW", "ABSTAINED", "APPROVED", "PUBLISHED"):
            bad = copy.deepcopy(base_lesson)
            bad["review_verdict"] = bad_verdict
            with self.assertRaises(ValueError):
                validate_w6c_contract(bad, schema_key="factory.w6.candidate-lesson")

        bad_high = copy.deepcopy(base_lesson)
        bad_high["unresolved_contradiction_ids"] = ["W6C-HIGH-1"]
        bad_high["unresolved_high_contradiction_count"] = 1
        bad_high["review_verdict"] = "APPROVED_CANDIDATE_ONLY"
        with self.assertRaises(ValueError):
            validate_w6c_contract(bad_high, schema_key="factory.w6.candidate-lesson")

        for flag in ("authoritative_upkb_committed", "active_weights_mutated"):
            bad_flag = copy.deepcopy(base_lesson)
            bad_flag[flag] = True
            with self.assertRaises(ValueError):
                validate_w6c_contract(bad_flag, schema_key="factory.w6.candidate-lesson")

        # 3. Test ALL 5 honest INSUFFICIENT_EVIDENCE abstention triggers in UncertaintyCalibrator
        with _clean_tempdir("w6_14_") as td:
            work_dir = Path(td)
            stack = _make_w6c_stack(work_dir)
            cal: UncertaintyCalibrator = stack["calibrator"]
            contra: ContradictionEngine = stack["contra"]

            # Trigger A: insufficient sample count (< min_calibration_samples)
            _seed_w6_episode(
                stack, work_dir, episode_id="W6E-AB-1", prediction_id="W6P-AB-1", execution_id="EXEC-AB-1",
                node_id="W6N-AB-1", seed=41, predicted_probability=0.80,
            )
            snap_low_n = cal.compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-LOW-N",
                episode_ids=["W6E-AB-1"],
                min_calibration_samples=5,
            )
            self.assertEqual(snap_low_n.status, "INSUFFICIENT_EVIDENCE")
            self.assertTrue(snap_low_n.abstain)
            self.assertIsNone(snap_low_n.brier_score)
            self.assertIsNone(snap_low_n.ece)
            self.assertIsNone(snap_low_n.overconfidence_gap)
            self.assertTrue(any("insufficient_samples" in r for r in snap_low_n.insufficiency_reasons))

            # Trigger B: single independence group (< 2 distinct source origin_fingerprints!)
            same_grp_ids: list[str] = []
            for i in range(1, 6):
                sub_dir = work_dir / f"shared_grp_{i}"
                sub_dir.mkdir(parents=True, exist_ok=True)
                eid = f"W6E-1GRP-{i}"
                _seed_w6_episode(
                    stack, sub_dir, episode_id=eid, prediction_id=f"W6P-1GRP-{i}", execution_id="EXEC-SHARED-ORIGIN",
                    node_id="W6N-AB-1", domains=("technological",), seed=40 + i, predicted_probability=0.80,
                )
                same_grp_ids.append(eid)
            snap_1grp = cal.compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-ONE-GRP",
                episode_ids=same_grp_ids,
                min_calibration_samples=5,
            )
            self.assertEqual(snap_1grp.status, "INSUFFICIENT_EVIDENCE")
            self.assertTrue(snap_1grp.abstain)
            self.assertEqual(snap_1grp.independence_group_count, 1)
            self.assertIsNone(snap_1grp.brier_score)
            self.assertTrue(any("insufficient_independence_groups" in r for r in snap_1grp.insufficiency_reasons))

            # Trigger C: OOD episode contaminates calibration cohort -> honest INSUFFICIENT_EVIDENCE!
            _seed_w6_episode(
                stack, work_dir, episode_id="W6E-OOD-1", prediction_id="W6P-OOD-1", execution_id="EXEC-OOD-1",
                node_id="W6N-AB-2", domains=("cognitive",), seed=51, predicted_probability=0.80,
                out_of_distribution=True,
            )
            snap_ood = cal.compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-OOD",
                episode_ids=[*same_grp_ids, "W6E-OOD-1"],
                min_calibration_samples=5,
            )
            self.assertEqual(snap_ood.status, "INSUFFICIENT_EVIDENCE")
            self.assertTrue(snap_ood.abstain)
            self.assertIsNone(snap_ood.brier_score)
            self.assertTrue(any("ood_or_abstained_episode" in r for r in snap_ood.insufficiency_reasons))

            # Trigger D: Under-sampled continuous nominal stratum (0.80 has 5, 0.90 has 2 < min_group_samples=5)
            cont_u_ids: list[str] = []
            for idx in range(1, 6):
                eid = f"W6E-CU80-{idx}"
                _seed_w6_episode(
                    stack, work_dir, episode_id=eid, prediction_id=f"W6P-CU80-{idx}", execution_id=f"EXEC-CU80-{idx}",
                    node_id="W6N-CU-1" if idx <= 3 else "W6N-CU-2",
                    domains=("technological",) if idx <= 3 else ("cognitive",),
                    prediction_kind="continuous_metric_interval", target_observable="holdout_f1",
                    predicted_point=0.85, predicted_lower=0.75, predicted_upper=0.95, nominal_coverage=0.80,
                    seed=60 + idx, holdout_f1=0.86,
                )
                cont_u_ids.append(eid)
            for idx in range(1, 3):
                eid = f"W6E-CU90-{idx}"
                _seed_w6_episode(
                    stack, work_dir, episode_id=eid, prediction_id=f"W6P-CU90-{idx}", execution_id=f"EXEC-CU90-{idx}",
                    node_id="W6N-CU-2", domains=("cognitive",),
                    prediction_kind="continuous_metric_interval", target_observable="holdout_f1",
                    predicted_point=0.85, predicted_lower=0.75, predicted_upper=0.95, nominal_coverage=0.90,
                    seed=70 + idx, holdout_f1=0.86,
                )
                cont_u_ids.append(eid)
            snap_under = cal.compute_continuous_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-UNDER-STRATUM",
                episode_ids=cont_u_ids,
                min_calibration_samples=5,
                min_group_samples=5,
            )
            self.assertEqual(snap_under.status, "INSUFFICIENT_EVIDENCE")
            self.assertTrue(snap_under.abstain)
            self.assertIsNone(snap_under.empirical_coverage)
            self.assertIsNone(snap_under.per_nominal_coverage_stats)
            self.assertTrue(any("undersampled_nominal_stratum:0.90" in r for r in snap_under.insufficiency_reasons))

            # Trigger E: Unresolved HIGH contradiction on target_hypothesis_id -> honest INSUFFICIENT_EVIDENCE!
            _seed_w6_episode(
                stack, work_dir, episode_id="W6E-CON-REF", prediction_id="W6P-CON-REF", execution_id="EXEC-CON-REF",
                node_id="W6N-AB-1", domains=("technological",), seed=81, predicted_probability=0.80,
                holdout_f1=0.45, neg_ctrl_f1=0.45, close_refuted_category="NEGATIVE_CONTROL_FAIL",
            )
            detected = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY", episode_a_id="W6E-AB-1", episode_b_id="W6E-CON-REF"
            )
            self.assertTrue(any(c["severity"] == "HIGH" for c in detected))

            _seed_w6_episode(
                stack, work_dir, episode_id="W6E-AB-CLEAN2", prediction_id="W6P-AB-CLEAN2", execution_id="EXEC-AB-CLEAN2",
                node_id="W6N-AB-CLEAN2", domains=("biological",), seed=82, predicted_probability=0.85,
            )
            snap_high_con = cal.compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-HIGH-CONTRA",
                episode_ids=[*same_grp_ids, "W6E-AB-CLEAN2"],
                target_hypothesis_id="W6N-AB-1",
                min_calibration_samples=5,
            )
            self.assertEqual(snap_high_con.status, "INSUFFICIENT_EVIDENCE")
            self.assertTrue(snap_high_con.abstain)
            self.assertIsNone(snap_high_con.brier_score)
            self.assertTrue(any("unresolved_high_contradictions" in r for r in snap_high_con.insufficiency_reasons))

    def test_w6_15_experiment_prioritizer_voi_contradiction_bonus_budget_and_binding(self) -> None:
        """W6-15: Deterministic VoI ranking, verified HIGH contradiction bonus, zero-budget & over-budget handling, snapshot binding."""
        with _clean_tempdir("w6_15_") as td:
            work_dir = Path(td)
            stack = _make_w6c_stack(work_dir)
            cal: UncertaintyCalibrator = stack["calibrator"]
            contra: ContradictionEngine = stack["contra"]
            prio: ExperimentPrioritizer = stack["prioritizer"]

            ep_ids: list[str] = []
            for idx in range(1, 6):
                eid = f"W6E-PR-{idx}"
                _seed_w6_episode(
                    stack, work_dir, episode_id=eid, prediction_id=f"W6P-PR-{idx}", execution_id=f"EXEC-PR-{idx}",
                    node_id="W6N-PRIO-1" if idx <= 3 else "W6N-PRIO-2",
                    domains=("technological",) if idx <= 3 else ("cognitive",),
                    seed=100 + idx, predicted_probability=0.80,
                )
                ep_ids.append(eid)
            snap = cal.compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-PRIO-1",
                episode_ids=ep_ids,
                min_calibration_samples=5,
            )
            self.assertEqual(snap.status, "CALIBRATED")

            # Create a real unresolved HIGH contradiction on W6N-PRIO-1
            _seed_w6_episode(
                stack, work_dir, episode_id="W6E-PR-REF", prediction_id="W6P-PR-REF", execution_id="EXEC-PR-REF",
                node_id="W6N-PRIO-1", domains=("technological",), seed=199,
                predicted_probability=0.80, holdout_f1=0.44, neg_ctrl_f1=0.45,
                close_refuted_category="NEGATIVE_CONTROL_FAIL",
            )
            contras = contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY", episode_a_id="W6E-PR-1", episode_b_id="W6E-PR-REF"
            )
            high_cid = next(c["contradiction_id"] for c in contras if c["severity"] == "HIGH")

            fsig = _sha(b"feature-schema-prio-v1")
            cand_high = ExperimentCandidate(
                candidate_id="CAND-HIGH-CONTRA",
                target_hypothesis_ids=("W6N-PRIO-1",),
                domains=("technological",),
                constraints=("budget_zero_usd",),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=fsig,
                protocol_sig="proto-a",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.10,
                resolves_contradiction_ids=(high_cid,),
            )
            cand_fake_contra = ExperimentCandidate(
                candidate_id="CAND-FAKE-CONTRA",
                target_hypothesis_ids=("W6N-PRIO-1",),
                domains=("technological",),
                constraints=("budget_zero_usd",),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=fsig,
                protocol_sig="proto-b",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.10,
                resolves_contradiction_ids=("W6C-DOES-NOT-EXIST",),
            )
            cand_over_budget = ExperimentCandidate(
                candidate_id="CAND-OVER-BUDGET",
                target_hypothesis_ids=("W6N-PRIO-2",),
                domains=("cognitive",),
                constraints=("budget_zero_usd",),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=fsig,
                protocol_sig="proto-c",
                p_prior=0.50,
                estimated_cost_usd=1.50,
                risk_score=0.0,
            )

            plan = prio.prioritize(
                project_id="UNIVERSAL_AI_FACTORY",
                plan_id="W6PLAN-001",
                calibration_snapshot_digest=snap.calibration_snapshot_digest,
                candidates=[cand_over_budget, cand_fake_contra, cand_high],
                max_budget_usd=0.0,
            )
            self.assertFalse(plan["abstain_recommended"])
            ranked = plan["ranked_candidates"]
            self.assertEqual([r["candidate_id"] for r in ranked], ["CAND-HIGH-CONTRA", "CAND-FAKE-CONTRA", "CAND-OVER-BUDGET"])
            self.assertAlmostEqual(ranked[0]["priority_score"] - ranked[1]["priority_score"], 0.25, places=6)
            expected_voi = compute_expected_information_gain(p_prior=0.50, sensitivity=0.85, specificity=0.85)
            self.assertAlmostEqual(ranked[0]["expected_info_gain"], expected_voi, places=6)

            plan_abstain = prio.prioritize(
                project_id="UNIVERSAL_AI_FACTORY",
                plan_id="W6PLAN-OVER-BUDGET-ONLY",
                calibration_snapshot_digest=snap.calibration_snapshot_digest,
                candidates=[cand_over_budget],
                max_budget_usd=0.0,
            )
            self.assertTrue(plan_abstain["abstain_recommended"])
            self.assertTrue(any("max_budget_usd" in r for r in plan_abstain["abstain_reasons"]))

            with self.assertRaisesRegex(PermissionError, "w6_prioritizer_missing_or_unverified_calibration_snapshot"):
                prio.prioritize(
                    project_id="UNIVERSAL_AI_FACTORY",
                    plan_id="W6PLAN-FORGED-SNAP",
                    calibration_snapshot_digest="f" * 64,
                    candidates=[cand_high],
                    max_budget_usd=0.0,
                )

    def test_w6_16_anti_repeat_guard_blocks_refuted_allows_grounded_and_exempts_operational_failure(self) -> None:
        """W6-16: Anti-repeat guard blocks CLOSED_REFUTED without rationale, allows grounded rationale, exempts operational failure."""
        with _clean_tempdir("w6_16_") as td:
            work_dir = Path(td)
            stack = _make_w6c_stack(work_dir)
            cal: UncertaintyCalibrator = stack["calibrator"]
            prio: ExperimentPrioritizer = stack["prioritizer"]

            ep_ids: list[str] = []
            for idx in range(1, 6):
                eid = f"W6E-AR-BASE-{idx}"
                _seed_w6_episode(
                    stack, work_dir, episode_id=eid, prediction_id=f"W6P-AR-BASE-{idx}", execution_id=f"EXEC-AR-BASE-{idx}",
                    node_id="W6N-AR-BASE-1" if idx <= 3 else "W6N-AR-BASE-2",
                    domains=("technological",) if idx <= 3 else ("cognitive",),
                    seed=200 + idx, predicted_probability=0.80,
                )
                ep_ids.append(eid)
            snap = cal.compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-AR-1",
                episode_ids=ep_ids,
                min_calibration_samples=5,
            )

            ref_res = _seed_w6_episode(
                stack, work_dir, episode_id="W6E-AR-REFUTED", prediction_id="W6P-AR-REFUTED", execution_id="EXEC-AR-REFUTED",
                node_id="W6N-AR-REF", domains=("technological",), seed=250,
                predicted_probability=0.80, holdout_f1=0.45, neg_ctrl_f1=0.45,
                close_refuted_category="NEGATIVE_CONTROL_FAIL",
            )
            self.assertEqual(ref_res["episode"]["state"], "CLOSED_REFUTED")
            ref_fsig = str(ref_res["episode"]["context_profile"]["feature_schema_signature"])

            op_res = _seed_w6_episode(
                stack, work_dir, episode_id="W6E-AR-OPFAIL", prediction_id="W6P-AR-OPFAIL", execution_id="EXEC-AR-OPFAIL",
                node_id="W6N-AR-OP", domains=("technological",), seed=251,
                predicted_probability=0.80, operational_failure=True,
            )
            self.assertEqual(op_res["episode"]["state"], "CLOSED_OPERATIONAL_FAILURE")
            op_fsig = str(op_res["episode"]["context_profile"]["feature_schema_signature"])

            cand_no_rat = ExperimentCandidate(
                candidate_id="CAND-REF-BLOCKED-NONE",
                target_hypothesis_ids=("W6N-AR-REF",),
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=ref_fsig,
                protocol_sig="proto-repeat",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.05,
            )
            cand_placeholder_rat = ExperimentCandidate(
                candidate_id="CAND-REF-BLOCKED-PLACEHOLDER",
                target_hypothesis_ids=("W6N-AR-REF",),
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=ref_fsig,
                protocol_sig="proto-repeat-2",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.05,
                new_rationale="retry",
                rationale_change_refs=(),
            )
            # P1-2 (Round 3 hardened):
            # 1) Unpersisted/self-computed protocol_delta for arbitrary protocol_sig MUST fail closed!
            # 2) Existing verified CalibrationSnapshot from unrelated hypotheses MUST fail closed!
            # 3) Existing registered hypothesis_node with NO graph edge to W6N-AR-REF MUST fail closed!
            # 4) Free-form strings, nonexistent episode, unrelated refuted episode, and mismatched protocol_sig MUST fail closed!
            other_ref_res = _seed_w6_episode(
                stack, work_dir, episode_id="W6E-AR-OTHER-REF", prediction_id="W6P-AR-OTHER-REF",
                execution_id="EXEC-AR-OTHER-REF", node_id="W6N-AR-OTHER", domains=("biological",), seed=252,
                predicted_probability=0.80, holdout_f1=0.45, neg_ctrl_f1=0.45,
                close_refuted_category="NEGATIVE_CONTROL_FAIL",
            )
            stack["graph"].register_node(
                project_id="UNIVERSAL_AI_FACTORY",
                node_id="W6N-AR-UNRELATED",
                statement="Existing registered node in same project with ZERO graph link to W6N-AR-REF.",
            )
            e = stack["env"]
            # Real persisted, Ed25519-signed W6ProtocolRevision stored in W6ExperienceStore.w6_episode_events (W6-ADR-01)
            signed_rev = prio.register_protocol_revision(
                project_id="UNIVERSAL_AI_FACTORY",
                revision_id="W6PREV-AR-001",
                refuted_episode_id="W6E-AR-REFUTED",
                new_protocol_sig="proto-fixed-v2",
                protocol_changes=(
                    {"field": "control_baseline", "old": "unnormalized_shuffle", "new": "stratified_block_shuffle"},
                    {"field": "feature_scaling", "old": "raw_counts", "new": "zscore_train_only"},
                ),
                rationale="Added stratified chronological blocking and train-only zscore scaling after W6E-AR-REFUTED failure.",
                author_role="experience_synthesizer",
                author_id="W6-SYNTH-1",
                author_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
            )
            verify_protocol_revision(
                signed_rev, trust_bundle=e["w6_tb"], now_iso=e["ts"]["now_iso"], expected_project_id="UNIVERSAL_AI_FACTORY"
            )
            valid_delta_ref = protocol_delta_ref_from_revision(signed_rev)
            unpersisted_fake_delta_ref = f"protocol_delta:{_sha(b'arbitrary-unpersisted-proto-sig')}"

            # Prove register_protocol_revision itself rejects unchanged protocol_sig == refuted experiment_spec_digest!
            with self.assertRaises(ValueError):
                prio.register_protocol_revision(
                    project_id="UNIVERSAL_AI_FACTORY",
                    revision_id="W6PREV-AR-UNCHANGED",
                    refuted_episode_id="W6E-AR-REFUTED",
                    new_protocol_sig=str(ref_res["episode"]["experiment_spec_digest"]),
                    protocol_changes=({"field": "control_baseline", "old": "a", "new": "b"},),
                    rationale="Attempting to register unchanged experiment spec digest must be rejected.",
                    author_role="experience_synthesizer",
                    author_id="W6-SYNTH-1",
                    author_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
                )

            cand_freeform_refs = ExperimentCandidate(
                candidate_id="CAND-REF-BLOCKED-FREEFORM",
                target_hypothesis_ids=("W6N-AR-REF",),
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=ref_fsig,
                protocol_sig="proto-fixed-v2",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.05,
                new_rationale="Added stratified chronological blocking and normalized control baseline after W6E-AR-REFUTED failure.",
                rationale_change_refs=("feature_normalization_v2", "control_margin_recalibration"),
            )
            cand_unpersisted_proto = ExperimentCandidate(
                candidate_id="CAND-REF-BLOCKED-UNPERSISTED-PROTO",
                target_hypothesis_ids=("W6N-AR-REF",),
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=ref_fsig,
                protocol_sig="proto-arbitrary-unregistered",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.05,
                new_rationale="Arbitrary new protocol_sig with no persisted signed W6ProtocolRevision record MUST fail closed.",
                rationale_change_refs=("refuted_episode:W6E-AR-REFUTED", unpersisted_fake_delta_ref),
            )
            cand_irrelevant_snapshot = ExperimentCandidate(
                candidate_id="CAND-REF-BLOCKED-IRRELEVANT-SNAP",
                target_hypothesis_ids=("W6N-AR-REF",),
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=ref_fsig,
                protocol_sig="proto-fixed-v2",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.05,
                new_rationale="Citing an existing verified calibration snapshot from unrelated hypotheses MUST fail closed.",
                rationale_change_refs=("refuted_episode:W6E-AR-REFUTED", f"calibration_snapshot:{snap.calibration_snapshot_digest}"),
            )
            cand_irrelevant_node = ExperimentCandidate(
                candidate_id="CAND-REF-BLOCKED-IRRELEVANT-NODE",
                target_hypothesis_ids=("W6N-AR-REF",),
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=ref_fsig,
                protocol_sig="proto-fixed-v2",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.05,
                new_rationale="Citing an existing registered hypothesis node with NO graph link to W6N-AR-REF MUST fail closed.",
                rationale_change_refs=("refuted_episode:W6E-AR-REFUTED", "hypothesis_node:W6N-AR-UNRELATED"),
            )
            cand_nonexistent_ref = ExperimentCandidate(
                candidate_id="CAND-REF-BLOCKED-MISSING-EP",
                target_hypothesis_ids=("W6N-AR-REF",),
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=ref_fsig,
                protocol_sig="proto-fixed-v2",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.05,
                new_rationale="Added stratified chronological blocking and normalized control baseline after nonexistent episode.",
                rationale_change_refs=("refuted_episode:W6E-DOES-NOT-EXIST", valid_delta_ref),
            )
            cand_irrelevant_ref = ExperimentCandidate(
                candidate_id="CAND-REF-BLOCKED-IRRELEVANT-EP",
                target_hypothesis_ids=("W6N-AR-REF",),
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=ref_fsig,
                protocol_sig="proto-fixed-v2",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.05,
                new_rationale="Citing an unrelated refuted episode from another hypothesis should not unblock W6N-AR-REF.",
                rationale_change_refs=(f"refuted_episode:{other_ref_res['episode']['episode_id']}", valid_delta_ref),
            )
            cand_wrong_delta = ExperimentCandidate(
                candidate_id="CAND-REF-BLOCKED-BAD-DELTA",
                target_hypothesis_ids=("W6N-AR-REF",),
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=ref_fsig,
                protocol_sig="proto-different-from-signed-revision",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.05,
                new_rationale="Signed protocol revision new_protocol_sig does not match candidate protocol_sig and must fail closed.",
                rationale_change_refs=("refuted_episode:W6E-AR-REFUTED", valid_delta_ref),
            )
            plan_blocked = prio.prioritize(
                project_id="UNIVERSAL_AI_FACTORY",
                plan_id="W6PLAN-AR-BLOCKED",
                calibration_snapshot_digest=snap.calibration_snapshot_digest,
                candidates=[
                    cand_no_rat,
                    cand_placeholder_rat,
                    cand_freeform_refs,
                    cand_unpersisted_proto,
                    cand_irrelevant_snapshot,
                    cand_irrelevant_node,
                    cand_nonexistent_ref,
                    cand_irrelevant_ref,
                    cand_wrong_delta,
                ],
                max_budget_usd=0.0,
            )
            self.assertTrue(plan_blocked["abstain_recommended"])
            for r in plan_blocked["ranked_candidates"]:
                self.assertEqual(r["anti_repeat_status"], "BLOCKED_REFUTED_NO_NEW_RATIONALE")
                self.assertEqual(r["rationale_change_refs"], [])

            cand_grounded = ExperimentCandidate(
                candidate_id="CAND-REF-GROUNDED",
                target_hypothesis_ids=("W6N-AR-REF",),
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=ref_fsig,
                protocol_sig="proto-fixed-v2",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.05,
                new_rationale="Added stratified chronological blocking and train-only zscore scaling after W6E-AR-REFUTED failure.",
                rationale_change_refs=("refuted_episode:W6E-AR-REFUTED", valid_delta_ref),
            )
            cand_after_opfail = ExperimentCandidate(
                candidate_id="CAND-OPFAIL-CLEAR",
                target_hypothesis_ids=("W6N-AR-OP",),
                domains=("technological",),
                constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                tool_id="scientific_center.chronological_holdout_eval",
                tool_version="1.0.0",
                feature_schema_signature=op_fsig,
                protocol_sig="proto-op-retry",
                p_prior=0.50,
                estimated_cost_usd=0.0,
                risk_score=0.05,
            )
            plan_ok = prio.prioritize(
                project_id="UNIVERSAL_AI_FACTORY",
                plan_id="W6PLAN-AR-ALLOWED",
                calibration_snapshot_digest=snap.calibration_snapshot_digest,
                candidates=[cand_grounded, cand_after_opfail],
                max_budget_usd=0.0,
            )
            self.assertFalse(plan_ok["abstain_recommended"])
            by_id = {r["candidate_id"]: r for r in plan_ok["ranked_candidates"]}
            self.assertEqual(by_id["CAND-REF-GROUNDED"]["anti_repeat_status"], "ALLOWED_WITH_NEW_RATIONALE")
            self.assertEqual(
                by_id["CAND-REF-GROUNDED"]["rationale_change_refs"],
                sorted(["refuted_episode:W6E-AR-REFUTED", valid_delta_ref]),
            )
            self.assertEqual(by_id["CAND-OPFAIL-CLEAR"]["anti_repeat_status"], "CLEAR")
            self.assertEqual(by_id["CAND-OPFAIL-CLEAR"]["rationale_change_refs"], [])

            # Tamper defense on persisted W6ProtocolRevision: mutate new_protocol_sig & rewrite unkeyed hash-chain ->
            # ExperimentPrioritizer.prioritize() MUST fail closed on Ed25519 re-verification!
            _rewrite_w6_experience_event_payload_and_rehash(
                work_dir / "w6_exp.sqlite3",
                project_id="UNIVERSAL_AI_FACTORY",
                transition_id="W6_PROTOCOL_REVISION_RECORDED",
                mutate_fn=lambda p: p["protocol_revision"].__setitem__("new_protocol_sig", "proto-tampered"),
            )
            with self.assertRaisesRegex(PermissionError, "w6_protocol_revision_digest_mismatch|signature"):
                prio.prioritize(
                    project_id="UNIVERSAL_AI_FACTORY",
                    plan_id="W6PLAN-AR-AFTER-TAMPER",
                    calibration_snapshot_digest=snap.calibration_snapshot_digest,
                    candidates=[cand_grounded],
                    max_budget_usd=0.0,
                )

    def test_w6_17_learning_review_gate_4_roles_5_row_verdict_table_crash_recovery_and_tamper(self) -> None:
        """W6-17: 4-role crypto separation, 3-stage append-only lifecycle, exact 5-row verdict table, crash recovery & tamper."""
        with _clean_tempdir("w6_17_") as td:
            work_dir = Path(td)
            stack = _make_w6c_stack(work_dir)
            e = stack["env"]
            cal: UncertaintyCalibrator = stack["calibrator"]
            contra: ContradictionEngine = stack["contra"]
            gate: LearningReviewGate = stack["review_gate"]

            ep_ids: list[str] = []
            for idx in range(1, 6):
                eid = f"W6E-RG-{idx}"
                _seed_w6_episode(
                    stack, work_dir, episode_id=eid, prediction_id=f"W6P-RG-{idx}", execution_id=f"EXEC-RG-{idx}",
                    node_id="W6N-RG-1" if idx <= 3 else "W6N-RG-2",
                    domains=("technological",) if idx <= 3 else ("cognitive",),
                    seed=300 + idx, predicted_probability=0.85,
                )
                ep_ids.append(eid)
            snap_ok = cal.compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-RG-OK",
                episode_ids=ep_ids,
                min_calibration_samples=5,
            )
            snap_insuff = cal.compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-RG-INSUFF",
                episode_ids=[ep_ids[0]],
                min_calibration_samples=5,
            )
            self.assertEqual(snap_ok.status, "CALIBRATED")
            self.assertEqual(snap_insuff.status, "INSUFFICIENT_EVIDENCE")

            # --- Row 4 (Priority 4): All checks pass -> APPROVED_CANDIDATE_ONLY ---
            draft_ok = gate.synthesize_draft(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-OK-1",
                target_subject="world_model:chronological_holdout",
                target_predicate="exceeds_negative_control",
                target_layer="cognitive",
                statement="Chronological holdout F1 exceeds negative control by >= 0.45.",
                domains=("technological",),
                constraints=("budget_zero_usd",),
                out_of_scope=("production_writes",),
                supporting_episode_ids=("W6E-RG-1", "W6E-RG-2"),
                primary_verified_episode_id="W6E-RG-1",
                primary_calibration_kind="binary_event_probability",
                binary_calibration_snapshot_digest=snap_ok.calibration_snapshot_digest,
                synthesizer_id="W6-SYNTH-1",
                synthesizer_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
            )
            st1 = gate.get_lesson_review_status(project_id="UNIVERSAL_AI_FACTORY", lesson_id="W6L-OK-1")
            self.assertEqual(st1["lifecycle_state"], "DRAFT_PENDING_CRITIC")
            self.assertIsNone(st1["candidate_lesson"])
            self.assertEqual(len(gate.list_pending_reviews(project_id="UNIVERSAL_AI_FACTORY")), 1)

            # Priority 0 abort: Skipping Stage 2 MUST abort fail-closed and emit ZERO CandidateLesson!
            with self.assertRaisesRegex(PermissionError, "w6_review_gate_missing_stage2_critic_review"):
                gate.verify_and_finalize_lesson(
                    project_id="UNIVERSAL_AI_FACTORY",
                    lesson_id="W6L-OK-1",
                    learning_verifier_id="W6-VERIFIER-1",
                    learning_verifier_private_key_seed_hex=e["w6_keys"]["learning_verifier"]["priv"],
                )

            # Priority 0 abort: Wrong-role key MUST fail closed!
            with self.assertRaises(PermissionError):
                gate.submit_critic_review(
                    project_id="UNIVERSAL_AI_FACTORY",
                    lesson_id="W6L-OK-1",
                    critic_recommendation="APPROVE_CANDIDATE",
                    findings=("Verified methodology.",),
                    learning_critic_id="W6-CRITIC-1",
                    learning_critic_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
                )

            crit_ok = gate.submit_critic_review(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-OK-1",
                critic_recommendation="APPROVE_CANDIDATE",
                findings=("Independent check passed with zero leakage.",),
                learning_critic_id="W6-CRITIC-1",
                learning_critic_private_key_seed_hex=e["w6_keys"]["learning_critic"]["priv"],
            )
            st2 = gate.get_lesson_review_status(project_id="UNIVERSAL_AI_FACTORY", lesson_id="W6L-OK-1")
            self.assertEqual(st2["lifecycle_state"], "CRITIC_REVIEWED_PENDING_VERIFIER")
            self.assertIsNone(st2["candidate_lesson"])

            lesson_ok = gate.verify_and_finalize_lesson(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-OK-1",
                learning_verifier_id="W6-VERIFIER-1",
                learning_verifier_private_key_seed_hex=e["w6_keys"]["learning_verifier"]["priv"],
            )
            self.assertEqual(lesson_ok["review_verdict"], "APPROVED_CANDIDATE_ONLY")
            self.assertFalse(lesson_ok["authoritative_upkb_committed"])
            self.assertFalse(lesson_ok["active_weights_mutated"])
            self.assertEqual(
                len(
                    {
                        lesson_ok["episode_author_id"],
                        lesson_ok["experience_synthesizer_id"],
                        lesson_ok["learning_critic_id"],
                        lesson_ok["learning_verifier_id"],
                    }
                ),
                4,
            )
            verify_candidate_lesson(
                lesson_ok,
                draft=draft_ok,
                critic_review=crit_ok,
                bound_snapshots=[snap_ok],
                trust_bundle=e["w6_tb"],
                now_iso=e["ts"]["now_iso"],
                expected_project_id="UNIVERSAL_AI_FACTORY",
            )
            # P1-3: Full 5-row verdict table enforcement in verify_candidate_lesson()!
            with self.assertRaisesRegex(PermissionError, "w6_candidate_lesson_bound_snapshot_missing"):
                verify_candidate_lesson(
                    lesson_ok,
                    draft=draft_ok,
                    critic_review=crit_ok,
                    bound_snapshots=[snap_insuff],
                    trust_bundle=e["w6_tb"],
                    now_iso=e["ts"]["now_iso"],
                    expected_project_id="UNIVERSAL_AI_FACTORY",
                )
            self.assertEqual(
                compute_expected_stage3_verdict(
                    critic_recommendation="APPROVE_CANDIDATE",
                    unresolved_high_contradiction_count=0,
                    bound_snapshots=[snap_ok],
                ),
                "APPROVED_CANDIDATE_ONLY",
            )
            self.assertEqual(
                compute_expected_stage3_verdict(
                    critic_recommendation="APPROVE_CANDIDATE",
                    unresolved_high_contradiction_count=0,
                    bound_snapshots=[snap_insuff],
                ),
                "ABSTAIN",
            )
            self.assertEqual(len(gate.list_pending_reviews(project_id="UNIVERSAL_AI_FACTORY")), 0)

            # --- Row 1 (Priority 1): Critic REJECT -> REJECTED ---
            gate.synthesize_draft(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-REJ-1",
                target_subject="world_model:x",
                target_predicate="holds",
                target_layer="cognitive",
                statement="Lesson to be rejected by critic.",
                domains=("technological",),
                constraints=("budget_zero_usd",),
                out_of_scope=("production_writes",),
                supporting_episode_ids=("W6E-RG-1",),
                primary_verified_episode_id="W6E-RG-1",
                primary_calibration_kind="binary_event_probability",
                binary_calibration_snapshot_digest=snap_ok.calibration_snapshot_digest,
                synthesizer_id="W6-SYNTH-1",
                synthesizer_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
            )
            gate.submit_critic_review(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-REJ-1",
                critic_recommendation="REJECT",
                findings=("Overstated generalization beyond holdout scope.",),
                learning_critic_id="W6-CRITIC-1",
                learning_critic_private_key_seed_hex=e["w6_keys"]["learning_critic"]["priv"],
            )
            lesson_rej = gate.verify_and_finalize_lesson(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-REJ-1",
                learning_verifier_id="W6-VERIFIER-1",
                learning_verifier_private_key_seed_hex=e["w6_keys"]["learning_verifier"]["priv"],
            )
            self.assertEqual(lesson_rej["review_verdict"], "REJECTED")

            # --- Row 2 (Priority 2): Critic ABSTAIN -> ABSTAIN ---
            gate.synthesize_draft(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-ABS-1",
                target_subject="world_model:x",
                target_predicate="holds",
                target_layer="cognitive",
                statement="Lesson abstained by critic.",
                domains=("technological",),
                constraints=("budget_zero_usd",),
                out_of_scope=("production_writes",),
                supporting_episode_ids=("W6E-RG-1",),
                primary_verified_episode_id="W6E-RG-1",
                primary_calibration_kind="binary_event_probability",
                binary_calibration_snapshot_digest=snap_ok.calibration_snapshot_digest,
                synthesizer_id="W6-SYNTH-1",
                synthesizer_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
            )
            gate.submit_critic_review(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-ABS-1",
                critic_recommendation="ABSTAIN",
                findings=("Need cross-domain replication.",),
                learning_critic_id="W6-CRITIC-1",
                learning_critic_private_key_seed_hex=e["w6_keys"]["learning_critic"]["priv"],
            )
            lesson_abs = gate.verify_and_finalize_lesson(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-ABS-1",
                learning_verifier_id="W6-VERIFIER-1",
                learning_verifier_private_key_seed_hex=e["w6_keys"]["learning_verifier"]["priv"],
            )
            self.assertEqual(lesson_abs["review_verdict"], "ABSTAIN")

            # --- Row 3a (Priority 3): Critic APPROVE_CANDIDATE, INSUFFICIENT_EVIDENCE calibration -> ABSTAIN! ---
            gate.synthesize_draft(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-P3-INSUFF",
                target_subject="world_model:x",
                target_predicate="holds",
                target_layer="cognitive",
                statement="Lesson with INSUFFICIENT_EVIDENCE calibration.",
                domains=("technological",),
                constraints=("budget_zero_usd",),
                out_of_scope=("production_writes",),
                supporting_episode_ids=("W6E-RG-1",),
                primary_verified_episode_id="W6E-RG-1",
                primary_calibration_kind="binary_event_probability",
                binary_calibration_snapshot_digest=snap_insuff.calibration_snapshot_digest,
                synthesizer_id="W6-SYNTH-1",
                synthesizer_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
            )
            gate.submit_critic_review(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-P3-INSUFF",
                critic_recommendation="APPROVE_CANDIDATE",
                findings=("Looks ok to critic, verifier must still enforce calibration gate.",),
                learning_critic_id="W6-CRITIC-1",
                learning_critic_private_key_seed_hex=e["w6_keys"]["learning_critic"]["priv"],
            )
            lesson_p3_insuff = gate.verify_and_finalize_lesson(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-P3-INSUFF",
                learning_verifier_id="W6-VERIFIER-1",
                learning_verifier_private_key_seed_hex=e["w6_keys"]["learning_verifier"]["priv"],
            )
            self.assertEqual(lesson_p3_insuff["review_verdict"], "ABSTAIN")

            # --- Row 3b (Priority 3): Critic APPROVE_CANDIDATE, live unresolved HIGH contradiction -> ABSTAIN! ---
            _seed_w6_episode(
                stack, work_dir, episode_id="W6E-RG-REF", prediction_id="W6P-RG-REF", execution_id="EXEC-RG-REF",
                node_id="W6N-RG-1", domains=("technological",), seed=399,
                predicted_probability=0.85, holdout_f1=0.45, neg_ctrl_f1=0.45,
                close_refuted_category="NEGATIVE_CONTROL_FAIL",
            )
            contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY", episode_a_id="W6E-RG-1", episode_b_id="W6E-RG-REF"
            )

            gate.synthesize_draft(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-P3-HIGH",
                target_subject="world_model:x",
                target_predicate="holds",
                target_layer="cognitive",
                statement="Lesson under unresolved HIGH contradiction.",
                domains=("technological",),
                constraints=("budget_zero_usd",),
                out_of_scope=("production_writes",),
                supporting_episode_ids=("W6E-RG-1",),
                primary_verified_episode_id="W6E-RG-1",
                primary_calibration_kind="binary_event_probability",
                binary_calibration_snapshot_digest=snap_ok.calibration_snapshot_digest,
                synthesizer_id="W6-SYNTH-1",
                synthesizer_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
            )
            gate.submit_critic_review(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-P3-HIGH",
                critic_recommendation="APPROVE_CANDIDATE",
                findings=("Critic approved, verifier must downgrade to ABSTAIN on HIGH contradiction.",),
                learning_critic_id="W6-CRITIC-1",
                learning_critic_private_key_seed_hex=e["w6_keys"]["learning_critic"]["priv"],
            )
            lesson_p3_high = gate.verify_and_finalize_lesson(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-P3-HIGH",
                learning_verifier_id="W6-VERIFIER-1",
                learning_verifier_private_key_seed_hex=e["w6_keys"]["learning_verifier"]["priv"],
            )
            self.assertEqual(lesson_p3_high["review_verdict"], "ABSTAIN")
            self.assertGreaterEqual(lesson_p3_high["unresolved_high_contradiction_count"], 1)

            # Cross-project isolation check
            with self.assertRaisesRegex(PermissionError, "w6_project_isolation_violation"):
                gate.get_lesson_review_status(project_id="FOREIGN_PROJECT", lesson_id="W6L-OK-1")

            # Tamper defense 1: rewrite unkeyed hash-chain to forge statement -> Ed25519 verification catches it!
            _rewrite_w6_experience_event_payload_and_rehash(
                work_dir / "w6_exp.sqlite3",
                project_id="UNIVERSAL_AI_FACTORY",
                transition_id="W6_CANDIDATE_LESSON_VERIFIED",
                mutate_fn=lambda p: p["candidate_lesson"].__setitem__("statement", "TAMPERED STATEMENT"),
            )
            with self.assertRaisesRegex(PermissionError, "w6_candidate_lesson_digest_mismatch|signature"):
                gate.get_lesson_review_status(project_id="UNIVERSAL_AI_FACTORY", lesson_id="W6L-OK-1")

            # P1-3 Tamper defense 2: Corrupt CalibrationSnapshot event in a clean store & rewrite unkeyed hash-chain ->
            # get_lesson_review_status() MUST fail closed (NEVER return FINALIZED with tampered/missing calibration!)
            cal_tamper_dir = work_dir / "p1_3_cal_tamper"
            cal_tamper_dir.mkdir(parents=True, exist_ok=True)
            stack_ct = _make_w6c_stack(cal_tamper_dir, env=e)
            ct_ep_ids: list[str] = []
            for idx in range(1, 6):
                eid = f"W6E-CT-{idx}"
                _seed_w6_episode(
                    stack_ct, cal_tamper_dir, episode_id=eid, prediction_id=f"W6P-CT-{idx}", execution_id=f"EXEC-CT-{idx}",
                    node_id="W6N-CT-1" if idx <= 3 else "W6N-CT-2",
                    domains=("technological",) if idx <= 3 else ("cognitive",),
                    seed=350 + idx, predicted_probability=0.85,
                )
                ct_ep_ids.append(eid)
            ct_snap = stack_ct["calibrator"].compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY", snapshot_id="W6CAL-CT-1", episode_ids=ct_ep_ids, min_calibration_samples=5
            )
            stack_ct["review_gate"].synthesize_draft(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-CT-1",
                target_subject="world_model:ct",
                target_predicate="holds",
                target_layer="cognitive",
                statement="Lesson bound to calibration snapshot that will be tampered on replay.",
                domains=("technological",),
                constraints=("budget_zero_usd",),
                out_of_scope=("production_writes",),
                supporting_episode_ids=("W6E-CT-1",),
                primary_verified_episode_id="W6E-CT-1",
                primary_calibration_kind="binary_event_probability",
                binary_calibration_snapshot_digest=ct_snap.calibration_snapshot_digest,
                synthesizer_id="W6-SYNTH-1",
                synthesizer_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
            )
            stack_ct["review_gate"].submit_critic_review(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-CT-1",
                critic_recommendation="APPROVE_CANDIDATE",
                findings=("Verified.",),
                learning_critic_id="W6-CRITIC-1",
                learning_critic_private_key_seed_hex=e["w6_keys"]["learning_critic"]["priv"],
            )
            stack_ct["review_gate"].verify_and_finalize_lesson(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-CT-1",
                learning_verifier_id="W6-VERIFIER-1",
                learning_verifier_private_key_seed_hex=e["w6_keys"]["learning_verifier"]["priv"],
            )
            self.assertEqual(
                stack_ct["review_gate"].get_lesson_review_status(project_id="UNIVERSAL_AI_FACTORY", lesson_id="W6L-CT-1")[
                    "lifecycle_state"
                ],
                "FINALIZED",
            )
            _rewrite_w6_experience_event_payload_and_rehash(
                cal_tamper_dir / "w6_exp.sqlite3",
                project_id="UNIVERSAL_AI_FACTORY",
                transition_id="W6_CALIBRATION_SNAPSHOT_RECORDED",
                mutate_fn=lambda p: p["calibration_snapshot"].__setitem__("brier_score", 0.0),
            )
            with self.assertRaisesRegex(PermissionError, "w6_calibration_snapshot_digest_mismatch|signature"):
                stack_ct["review_gate"].get_lesson_review_status(project_id="UNIVERSAL_AI_FACTORY", lesson_id="W6L-CT-1")

            # P1-3 Tamper defense 3: DELETE CalibrationSnapshot event & rewrite hash-chain -> get_lesson_review_status() MUST fail closed!
            conn_del = sqlite3.connect(str(cal_tamper_dir / "w6_exp.sqlite3"))
            try:
                conn_del.execute("BEGIN IMMEDIATE")
                trigs = conn_del.execute(
                    "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'w6_episode_events'"
                ).fetchall()
                for tname, _ in trigs:
                    conn_del.execute(f'DROP TRIGGER IF EXISTS "{tname}"')
                conn_del.execute(
                    "DELETE FROM w6_episode_events WHERE project_id = 'UNIVERSAL_AI_FACTORY' AND transition_id = 'W6_CALIBRATION_SNAPSHOT_RECORDED'"
                )
                rem_rows = conn_del.execute(
                    """
                    SELECT sequence_no, event_id, project_id, episode_id, transition_id, idempotency_key,
                           actor_id, actor_role, occurred_at, payload_json
                    FROM w6_episode_events WHERE project_id = 'UNIVERSAL_AI_FACTORY' ORDER BY sequence_no ASC
                    """
                ).fetchall()
                prev_h = GENESIS_EVENT_HASH
                for seq_no, ev_id, pr, ep_id, tr_id, ik, aid, arole, occ, pj in rem_rows:
                    nh = _compute_event_hash(
                        event_id=str(ev_id), project_id=str(pr), episode_id=str(ep_id), transition_id=str(tr_id),
                        idempotency_key=str(ik), actor_id=str(aid), actor_role=str(arole), occurred_at=str(occ),
                        payload_json=str(pj), previous_hash=prev_h,
                    )
                    conn_del.execute(
                        "UPDATE w6_episode_events SET previous_hash = ?, event_hash = ? WHERE sequence_no = ?",
                        (prev_h, nh, int(seq_no)),
                    )
                    prev_h = nh
                for _, tsql in trigs:
                    if tsql:
                        conn_del.execute(tsql)
                conn_del.execute("COMMIT")
            finally:
                conn_del.close()
            with self.assertRaisesRegex(PermissionError, "w6_review_gate_calibration_snapshot_not_found"):
                stack_ct["review_gate"].get_lesson_review_status(project_id="UNIVERSAL_AI_FACTORY", lesson_id="W6L-CT-1")

            # P1-1 Negative test: SAME Ed25519 pubkey pinned under DIFFERENT agent IDs across episode_author vs
            # experience_synthesizer AND episode_author vs learning_verifier MUST BOTH fail closed!
            shared_key_dir = work_dir / "p1_1_shared_key"
            shared_key_dir.mkdir(parents=True, exist_ok=True)
            e_shared = dict(e)
            ep_auth_kid = e["w6_keys"]["episode_author"]["kid"]
            ep_auth_pub = e["w6_keys"]["episode_author"]["pub"]
            shared_w6_tb, _ = create_signed_w6_trust_bundle(
                s5_trust_bundle_digest=e["s5_tb"].bundle_digest,
                trust_bundle_version="w6-tb-shared-key-test",
                trust_bundle_epoch=1,
                issued_at=e["ts"]["tb_iss"],
                expires_at=e["ts"]["tb_exp"],
                max_age_seconds=7200.0,
                revocation_snapshot_version="w6-rev-1",
                revocation_snapshot_seq=1,
                revocation_snapshot_observed_at=e["ts"]["rev_obs"],
                pinned_episode_author_pubkeys={"W6-EP-AUTHOR-1": {ep_auth_kid: ep_auth_pub}},
                pinned_experience_synthesizer_pubkeys={
                    "W6-SYNTH-1": {e["w6_keys"]["experience_synthesizer"]["kid"]: e["w6_keys"]["experience_synthesizer"]["pub"]},
                    "W6-SYNTH-CLONE": {ep_auth_kid: ep_auth_pub},
                },
                pinned_learning_critic_pubkeys={
                    "W6-CRITIC-1": {e["w6_keys"]["learning_critic"]["kid"]: e["w6_keys"]["learning_critic"]["pub"]}
                },
                pinned_learning_verifier_pubkeys={
                    "W6-VERIFIER-1": {e["w6_keys"]["learning_verifier"]["kid"]: e["w6_keys"]["learning_verifier"]["pub"]},
                    "W6-VERIFIER-CLONE": {ep_auth_kid: ep_auth_pub},
                },
                trust_root_id="W6-TRUST-ROOT-1",
                trust_root_private_key_seed_hex=e["w6_keys"]["w6_root"]["priv"],
                s5_trust_bundle=e["s5_tb"],
            )
            e_shared["w6_tb"] = shared_w6_tb
            stack_sk = _make_w6c_stack(shared_key_dir, env=e_shared)
            sk_ep_ids: list[str] = []
            for idx in range(1, 6):
                eid = f"W6E-SK-{idx}"
                _seed_w6_episode(
                    stack_sk, shared_key_dir, episode_id=eid, prediction_id=f"W6P-SK-{idx}", execution_id=f"EXEC-SK-{idx}",
                    node_id="W6N-SK-1" if idx <= 3 else "W6N-SK-2",
                    domains=("technological",) if idx <= 3 else ("cognitive",),
                    seed=380 + idx, predicted_probability=0.85,
                )
                sk_ep_ids.append(eid)
            sk_snap = stack_sk["calibrator"].compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY", snapshot_id="W6CAL-SK-1", episode_ids=sk_ep_ids, min_calibration_samples=5
            )
            # Stage 1 catches episode_author / experience_synthesizer pubkey collision under different agent IDs
            with self.assertRaisesRegex(PermissionError, "w6_role_separation_violation|share Ed25519 pubkey"):
                stack_sk["review_gate"].synthesize_draft(
                    project_id="UNIVERSAL_AI_FACTORY",
                    lesson_id="W6L-SK-COLLIDE",
                    target_subject="world_model:sk",
                    target_predicate="holds",
                    target_layer="cognitive",
                    statement="Must fail closed when synthesizer shares pubkey with episode_author under different agent ID.",
                    domains=("technological",),
                    constraints=("budget_zero_usd",),
                    out_of_scope=("production_writes",),
                    supporting_episode_ids=("W6E-SK-1",),
                    primary_verified_episode_id="W6E-SK-1",
                    primary_calibration_kind="binary_event_probability",
                    binary_calibration_snapshot_digest=sk_snap.calibration_snapshot_digest,
                    synthesizer_id="W6-SYNTH-CLONE",
                    synthesizer_private_key_seed_hex=e["w6_keys"]["episode_author"]["priv"],
                )
            # Stage 3 catches episode_author / learning_verifier pubkey collision under different agent IDs!
            stack_sk["review_gate"].synthesize_draft(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-SK-STAGE3",
                target_subject="world_model:sk3",
                target_predicate="holds",
                target_layer="cognitive",
                statement="Valid draft and critic, but Stage 3 verifier shares pubkey with episode_author.",
                domains=("technological",),
                constraints=("budget_zero_usd",),
                out_of_scope=("production_writes",),
                supporting_episode_ids=("W6E-SK-1",),
                primary_verified_episode_id="W6E-SK-1",
                primary_calibration_kind="binary_event_probability",
                binary_calibration_snapshot_digest=sk_snap.calibration_snapshot_digest,
                synthesizer_id="W6-SYNTH-1",
                synthesizer_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
            )
            stack_sk["review_gate"].submit_critic_review(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-SK-STAGE3",
                critic_recommendation="APPROVE_CANDIDATE",
                findings=("Clean draft.",),
                learning_critic_id="W6-CRITIC-1",
                learning_critic_private_key_seed_hex=e["w6_keys"]["learning_critic"]["priv"],
            )
            with self.assertRaisesRegex(PermissionError, "w6_role_separation_violation|share Ed25519 pubkey"):
                stack_sk["review_gate"].verify_and_finalize_lesson(
                    project_id="UNIVERSAL_AI_FACTORY",
                    lesson_id="W6L-SK-STAGE3",
                    learning_verifier_id="W6-VERIFIER-CLONE",
                    learning_verifier_private_key_seed_hex=e["w6_keys"]["episode_author"]["priv"],
                )

    def test_w6_18_w5_s5_handoff_adapter_preconditions_and_live_frozen_proposal_engine(self) -> None:
        """W6-18: Section 5.3 adapter preconditions + real frozen KnowledgeProposalEngine.create_proposal() with 0 UPKB bytes changed."""
        with _clean_tempdir("w6_18_") as td:
            work_dir = Path(td)
            stack = _make_w6c_stack(work_dir)
            e = stack["env"]
            cal: UncertaintyCalibrator = stack["calibrator"]
            contra: ContradictionEngine = stack["contra"]
            gate: LearningReviewGate = stack["review_gate"]

            # Create a real migrated 0001-0006 authoritative UPKB DB and snapshot its exact SHA-256 BEFORE W6-C runs!
            upkb_db = work_dir / "authoritative_upkb.sqlite3"
            _create_migrated_upkb_db(upkb_db)
            upkb_sha_before = hashlib.sha256(upkb_db.read_bytes()).hexdigest()

            ep_records: dict[str, dict[str, Any]] = {}
            ep_ids: list[str] = []
            for idx in range(1, 6):
                eid = f"W6E-H18-{idx}"
                ep_records[eid] = _seed_w6_episode(
                    stack, work_dir, episode_id=eid, prediction_id=f"W6P-H18-{idx}", execution_id=f"EXEC-H18-{idx}",
                    node_id="W6N-H18-1" if idx <= 3 else "W6N-H18-2",
                    domains=("technological",) if idx <= 3 else ("cognitive",),
                    seed=400 + idx, predicted_probability=0.90, holdout_f1=0.92, neg_ctrl_f1=0.45,
                )
                ep_ids.append(eid)

            snap_ok = cal.compute_binary_snapshot(
                project_id="UNIVERSAL_AI_FACTORY",
                snapshot_id="W6CAL-H18-OK",
                episode_ids=ep_ids,
                min_calibration_samples=5,
            )
            self.assertEqual(snap_ok.status, "CALIBRATED")

            _seed_w6_episode(
                stack, work_dir, episode_id="W6E-H18-CAV", prediction_id="W6P-H18-CAV", execution_id="EXEC-H18-CAV",
                node_id="W6N-H18-CAV", domains=("biological",), seed=450,
                predicted_probability=0.80, holdout_f1=0.45, neg_ctrl_f1=0.45,
                close_refuted_category="NEGATIVE_CONTROL_FAIL",
            )

            gate.synthesize_draft(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-H18-CAV",
                target_subject="world_model:holdout_eval_v1",
                target_predicate="beats_negative_control_margin",
                target_layer="cognitive",
                statement="Chronological holdout beats shuffled-label negative control with caveat on biological domain.",
                domains=("technological",),
                constraints=("budget_zero_usd",),
                out_of_scope=("production_writes",),
                supporting_episode_ids=("W6E-H18-1", "W6E-H18-2"),
                primary_verified_episode_id="W6E-H18-1",
                primary_calibration_kind="binary_event_probability",
                binary_calibration_snapshot_digest=snap_ok.calibration_snapshot_digest,
                refuting_or_caveat_episode_ids=("W6E-H18-CAV",),
                synthesizer_id="W6-SYNTH-1",
                synthesizer_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
            )
            gate.submit_critic_review(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-H18-CAV",
                critic_recommendation="APPROVE_CANDIDATE",
                findings=("Caveat properly preserved; safe for T10 proposal staging.",),
                learning_critic_id="W6-CRITIC-1",
                learning_critic_private_key_seed_hex=e["w6_keys"]["learning_critic"]["priv"],
            )
            lesson_cav = gate.verify_and_finalize_lesson(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-H18-CAV",
                learning_verifier_id="W6-VERIFIER-1",
                learning_verifier_private_key_seed_hex=e["w6_keys"]["learning_verifier"]["priv"],
            )
            self.assertEqual(lesson_cav["review_verdict"], "APPROVED_CANDIDATE_ONLY")

            b1 = ep_records["W6E-H18-1"]["bundle"]
            primary_bundle = W6PrimaryVerifiedW5Bundle(
                decision_envelope=b1["gate_res"].decision_envelope,
                verification_attestation=b1["gate_res"].verification_attestation,
                research_task=b1["task"],
                hypothesis_set=b1["hset"],
                evidence_bundle=b1["evidence_bundle"],
                experiment_spec=b1["spec"],
                manifest=b1["manifest"],
                execution_receipt=b1["receipt"],
                raw_provenance_receipt=b1["raw_provenance_receipt"],
                telemetry_envelope=b1["telemetry"],
                source_actor_provenance=b1["source_actor_provenance"],
                recording_provenance=b1["recording_provenance"],
                critic_report=b1["critic_res"].critic_report,
                critic_review_envelope=b1["critic_res"].critic_review_envelope,
                input_artifacts=SAMPLE_DATASET_FILES,
                output_artifacts=b1["output_artifacts"],
            )

            # 1. Build verified kwargs via W6-C read-only handoff adapter
            proposal_kwargs = build_w5_s5_proposal_inputs_from_candidate_lesson(
                candidate_lesson=lesson_cav,
                primary_bundle=primary_bundle,
                experience_store=stack["exp_store"],
                w6_trust_bundle=e["w6_tb"],
                now_iso=e["ts"]["now_iso"],
                contradiction_engine=contra,
                proposal_id="W5PROP-W6C-HANDOFF-1",
            )
            ac = proposal_kwargs["assertion_candidate"]
            self.assertLessEqual(ac["confidence"], 0.90)
            self.assertAlmostEqual(ac["confidence"] + ac["uncertainty"], 1.0, places=6)
            self.assertEqual(proposal_kwargs["target_status"], "inferred")
            self.assertEqual(proposal_kwargs["target_category"], "hypothesis")
            self.assertEqual(proposal_kwargs["source_epistemic_basis"], "observed")
            ov = json.loads(ac["object_value"])
            self.assertEqual(ov["lesson_digest"], lesson_cav["lesson_digest"])
            self.assertEqual(len(ov["refuting_or_caveat_episode_digests"]), 1)

            # 2. REAL END-TO-END INVOCATION OF FROZEN W5-S5 `KnowledgeProposalEngine.create_proposal(**kwargs)`!
            staging_store = W5S5PublicationStagingStore(work_dir / "w5_s5_staging.sqlite3")
            s5_engine = KnowledgeProposalEngine(
                proposal_author_id="W5-PROPOSAL-AUTHOR-1",
                proposal_author_private_key_seed_hex=e["w5_keys"]["proposal_author"]["priv"],
                trust_bundle=e["s5_tb"],
                pinned_trust_root_pubkeys=e["s5_pinned_roots"],
                policy=ProposalPolicy(required_approval_policy_digest=APPROVAL_POLICY_SHA),
                verification_gate_policy=e["gate_policy"],
                expected_critic_policy_digest=e["critic"].policy.digest(),
                expected_critic_code_revision=CRITIC_CODE_REV,
                expected_evaluator_config_digest=e["critic"].evaluator_config_digest,
                staging_store=staging_store,
                clock=lambda: e["ts"]["now_iso"],
                min_bundle_epoch=1,
                min_revocation_seq=1,
            )
            prop_res = s5_engine.create_proposal(**proposal_kwargs)
            self.assertEqual(prop_res.proposed_transition, "T10_VERIFIED_TO_PROPOSAL_READY")
            self.assertFalse(prop_res.authoritative_upkb_written)
            self.assertFalse(prop_res.state_committed)
            staged_row = staging_store.get_proposal(prop_res.proposal_id)
            self.assertIsNotNone(staged_row)
            assert staged_row is not None
            self.assertEqual(staged_row["lifecycle_status"], "PROPOSAL_READY")
            self.assertEqual(prop_res.knowledge_write_proposal["target_status"], "inferred")
            self.assertEqual(prop_res.knowledge_write_proposal["target_category"], "hypothesis")

            # Verify ZERO bytes modified in migrated 0001-0006 authoritative UPKB DB!
            self.assertEqual(hashlib.sha256(upkb_db.read_bytes()).hexdigest(), upkb_sha_before)

            # 3. Fail-closed adapter negative tests:
            tampered_bundle = W6PrimaryVerifiedW5Bundle(
                **{
                    **primary_bundle.__dict__,
                    "output_artifacts": {"experiment_metrics_output.json": b'{"claimed_epistemic_status":"observed"}'},
                }
            )
            with self.assertRaisesRegex(PermissionError, "w6_handoff_artifact_bundle_digest_mismatch_with_receipt"):
                build_w5_s5_proposal_inputs_from_candidate_lesson(
                    candidate_lesson=lesson_cav,
                    primary_bundle=tampered_bundle,
                    experience_store=stack["exp_store"],
                    w6_trust_bundle=e["w6_tb"],
                    now_iso=e["ts"]["now_iso"],
                )

            _seed_w6_episode(
                stack, work_dir, episode_id="W6E-H18-LATE-REF", prediction_id="W6P-H18-LATE-REF",
                execution_id="EXEC-H18-LATE-REF", node_id="W6N-H18-1", domains=("technological",), seed=499,
                predicted_probability=0.90, holdout_f1=0.45, neg_ctrl_f1=0.45,
                close_refuted_category="NEGATIVE_CONTROL_FAIL",
            )
            contra.detect_and_record(
                project_id="UNIVERSAL_AI_FACTORY", episode_a_id="W6E-H18-1", episode_b_id="W6E-H18-LATE-REF"
            )
            with self.assertRaisesRegex(PermissionError, "w6_handoff_blocked_by_live_unresolved_high_contradiction"):
                build_w5_s5_proposal_inputs_from_candidate_lesson(
                    candidate_lesson=lesson_cav,
                    primary_bundle=primary_bundle,
                    experience_store=stack["exp_store"],
                    w6_trust_bundle=e["w6_tb"],
                    now_iso=e["ts"]["now_iso"],
                    contradiction_engine=contra,
                )

            gate.synthesize_draft(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-H18-ABSTAIN",
                target_subject="world_model:y",
                target_predicate="holds",
                target_layer="cognitive",
                statement="Abstained lesson cannot enter W5-S5.",
                domains=("technological",),
                constraints=("budget_zero_usd",),
                out_of_scope=("production_writes",),
                supporting_episode_ids=("W6E-H18-1",),
                primary_verified_episode_id="W6E-H18-1",
                primary_calibration_kind="binary_event_probability",
                binary_calibration_snapshot_digest=snap_ok.calibration_snapshot_digest,
                synthesizer_id="W6-SYNTH-1",
                synthesizer_private_key_seed_hex=e["w6_keys"]["experience_synthesizer"]["priv"],
            )
            gate.submit_critic_review(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-H18-ABSTAIN",
                critic_recommendation="ABSTAIN",
                findings=("Not ready.",),
                learning_critic_id="W6-CRITIC-1",
                learning_critic_private_key_seed_hex=e["w6_keys"]["learning_critic"]["priv"],
            )
            lesson_abstain = gate.verify_and_finalize_lesson(
                project_id="UNIVERSAL_AI_FACTORY",
                lesson_id="W6L-H18-ABSTAIN",
                learning_verifier_id="W6-VERIFIER-1",
                learning_verifier_private_key_seed_hex=e["w6_keys"]["learning_verifier"]["priv"],
            )
            with self.assertRaisesRegex(PermissionError, "w6_handoff_lesson_not_approved"):
                build_w5_s5_proposal_inputs_from_candidate_lesson(
                    candidate_lesson=lesson_abstain,
                    primary_bundle=primary_bundle,
                    experience_store=stack["exp_store"],
                    w6_trust_bundle=e["w6_tb"],
                    now_iso=e["ts"]["now_iso"],
                )


if __name__ == "__main__":
    unittest.main()
