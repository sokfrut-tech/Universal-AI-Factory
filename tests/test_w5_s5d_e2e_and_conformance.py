"""W5-S5-D End-to-End Real OS Sandbox Lifecycle & Unified 32-Node Conformance Matrix (S5-31, S5-32).

Final stage of the five-PR sequential `W5-S5` roadmap (`W5-S5-0` -> `A` -> `B` -> `C` -> `D`)
frozen in `docs/W5_S5_CONTROLLED_PUBLICATION_AND_SELF_IMPROVEMENT_SPEC_2026-12-30.md`:
- `S5-31`: Full end-to-end Factory lifecycle on real OS sandbox (Linux `bubblewrap` / Windows `AppContainer`):
  - **Leg 1 (Real OS Sandbox -> S4-A/S4-B -> S5-A fail-closed boundary):** Executes a real authorized
    `scientific_center.chronological_holdout_eval` inside `ControlledSandboxSupervisor` (real OS sandbox),
    verifies real sandbox metrics (`holdout_f1 > negative_control_f1`, `brier_score < negative_control_brier`),
    verifies frozen `W5-S4` P1-3 returns honest `ABSTAIN` / `NON_VERIFICATION_AUDIT` (because frozen `W5-S3`
    `chronological_holdout_eval` does not emit `split_leakage_detected`/`out_of_distribution`/`observed_domains`),
    and proves `W5-S5-A` (`T10`) rejects `ABSTAIN` fail-closed with ZERO staging or UPKB writes.
  - **Leg 2 (Real Sandbox Measured Metrics -> Full Cryptographic Chain `W5-S1 -> S2 -> S3 -> S4-A -> S4-B -> S5-A -> S5-B (real 0001-0006 UPKB DB) -> S5-C (Promotion + Rollback)`):**
    Carries the exact measured metrics from Leg 1's real OS sandbox into a schema-valid `ExperimentMetricsOutput v1`
    S3 bundle without modifying any frozen `W5-S0`–`W5-S4` code, driving `IndependentCritic` (`APPROVE_FOR_VERIFICATION`)
    -> `IndependentVerificationGate` (`VERIFIED_PROPOSAL` + Ed25519 `VerificationAttestation v1`)
    -> `KnowledgeProposalEngine` (`T10` in isolated staging, proving UPKB byte-unchanged)
    -> `UPKBSQLBridge` (`T11` on real `0001–0006` migrated UPKB DB: `ASSERT_NEW`, `SUPERSEDE_REVISION`,
       `COMPENSATE_RETRACT`, `verify_publication_receipt()`, `verify_upkb_world_integrity()` PASS)
    -> `PromotionEvaluator` + `W5S5PromotionGate` (`SHADOW_ISOLATED -> CANARY_BOUNDED -> PROMOTED_ACTIVE`
       + `verify_promotion_receipt()` + explicit signed `PromotionRevocation v1` rollback restoring verified champion),
    and confirms `PipelineConfig().evidence_mode == "v1"` default is untouched.
- `S5-32`: Unified 32-unique-node (`S5-01`–`S5-32`) conformance matrix governance (rejecting redirection,
  missing/extra criteria, dirty Git worktree, mismatched HEAD) and frozen boundary invariants (`W5-S0`–`W5-S4`,
  `0001–0006` migrations, `PipelineConfig.evidence_mode="v1"`).
- `TestW5S5DLiveFull32NodeConformanceMatrix`: Live isolated execution of ALL 32 unique nodes (`S5-01`–`S5-32`)
  from committed Git `HEAD` (`git -c core.autocrlf=false archive <HEAD>`), verifying `unique_test_nodes == 32`,
  `all_passed == True`, and honest `external_anti_rollback == False`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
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
    ALL_32_S5_CRITERIA,
    DEFAULT_TOOL_ALLOWLIST_REGISTRY,
    UPKB_DDL_MANIFEST_V0006,
    ControlledSandboxSupervisor,
    EphemeralW5S2Store,
    EvidenceItemCandidate,
    EvidenceRouteRequest,
    EvidenceRouter,
    ExecutionLedgerStore,
    ExperimentScheduleRequest,
    ExperimentScheduler,
    IndependentCritic,
    IndependentVerificationGate,
    OriginIdentity,
    PipelineConfig,
    PlatformResourcePolicy,
    PromotionEvaluator,
    PromotionPolicy,
    ProposalPolicy,
    PublicationPolicy,
    PublicationReceiptVerifier,
    ResearchTaskRequest,
    SourceCandidate,
    UPKBSQLBridge,
    VerificationDecisionVerifier,
    VerificationGatePolicy,
    W5S4ReviewLedgerStore,
    W5S5BridgeExecutorContext,
    W5S5PromotionGate,
    W5S5PromotionLedgerStore,
    W5S5PublicationStagingStore,
    build_default_s5_full_criterion_specs,
    build_execution_binding_manifest,
    compute_canonical_dataset_manifest,
    execute_w5_s5_full_conformance_matrix,
    jcs_sha256,
    run_w5_s1_readonly_slice,
    sign_candidate_artifact_provenance,
    sign_execution_authorization,
    sign_execution_recording_provenance,
    sign_post_switch_verification_attestation,
    sign_promotion_authorization,
    sign_promotion_revocation,
    sign_publication_authorization,
    sign_source_actor_provenance,
    verify_candidate_artifact_provenance,
    verify_promotion_receipt,
    verify_publication_receipt,
    verify_upkb_world_integrity,
    verify_verification_decision,
)
from scientific_center.w5_independent_critic import CriticPolicy  # noqa: E402
from test_w5_s4a_independent_critic import (  # noqa: E402
    ATTESTOR_POL_SHA,
    AUTH_POL_SHA,
    CRITIC_CODE_REV,
    SANDBOX_POL_SHA,
    _build_synthetic_s3_execution_bundle,
    _make_key_bundle,
    _make_s3_trust_bundle,
    _make_s4_trust_bundle,
    _sha,
)
from test_w5_s4b_verification_gate import _make_critic_and_review, _make_gate, _run_gate  # noqa: E402
from test_w5_s5a_knowledge_proposal import (  # noqa: E402
    FIXED_PROPOSAL_TS,
    FIXED_PROPOSAL_VERIFY_TS,
    _create_migrated_upkb_db,
    _create_proposal_from_fx,
    _default_candidate,
    _make_engine,
    _make_s5_keys,
    _make_s5_trust_bundle,
)
from test_w5_s5b_publication_bridge import (  # noqa: E402
    FIXED_AUTH_EXPIRES_TS,
    FIXED_AUTH_ISSUED_TS,
    FIXED_BRIDGE_TS,
    G5_PROOF_SHA,
    G6_PROOF_SHA,
    _seed_upkb_project_and_verifier,
)
from test_w5_s5c_promotion_gate import (  # noqa: E402
    CHECKS_DIG,
    FIXED_AUTH_EXP,
    FIXED_AUTH_TS,
    FIXED_EVAL_TS,
    FIXED_GATE_TS,
    FIXED_REV_TS,
    SOURCE_REV_40,
    _clean_tempdir,
)

HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None


def _build_separable_chronological_dataset() -> dict[str, bytes]:
    """32-row chronological CSV (24 train + 8 holdout) yielding clean positive margin vs shuffled control."""
    lines = ["ts,x,y"]
    for i in range(1, 25):
        y = i % 2
        x = (0.86 + (i % 5) * 0.02) if y == 1 else (0.10 + (i % 5) * 0.02)
        lines.append(f"{i},{x:.2f},{y}")
    # 8 chronological holdout rows (4 pos, 4 neg -> F1=1.0, Brier=0.01; seed=101 shuffled control is strictly worse)
    holdout_pairs = [
        (25, 0.93, 1),
        (26, 0.09, 0),
        (27, 0.89, 1),
        (28, 0.13, 0),
        (29, 0.94, 1),
        (30, 0.08, 0),
        (31, 0.91, 1),
        (32, 0.11, 0),
    ]
    for ts, x, y in holdout_pairs:
        lines.append(f"{ts},{x:.2f},{y}")
    return {"data/chronological_holdout.csv": ("\n".join(lines) + "\n").encode("utf-8")}


@unittest.skipUnless(HAS_JSONSCHEMA, "jsonschema required for W5-S5-D E2E & conformance tests")
class TestW5S5DEndToEndAndConformance(unittest.TestCase):
    """Canonical Section 9.2 nodes S5-31 and S5-32 (1-to-1 mapped in `w5_s5_conformance.py`)."""

    def test_s5_31_live_os_sandbox_full_lifecycle_e2e_s1_to_s5c(self) -> None:
        """S5-31: Full Factory lifecycle on real OS sandbox -> S4 -> S5-A -> S5-B (0001-0006 DB) -> S5-C + Rollback."""
        # Verify PipelineConfig default evidence_mode='v1' BEFORE & AFTER full lifecycle
        self.assertIsNotNone(PipelineConfig)
        self.assertEqual(
            PipelineConfig(
                query="verify default evidence mode",
                project_id="UNIVERSAL_AI_FACTORY",
                upkb_root=ROOT / "UPKB",
                output_dir=ROOT / "tmp_out",
            ).evidence_mode,
            "v1",
        )

        keys = _make_s5_keys(_make_key_bundle())
        now_utc = datetime.now(timezone.utc).replace(microsecond=0)
        live_task_ts = (now_utc - timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
        live_obs_ts = (now_utc - timedelta(minutes=8)).isoformat().replace("+00:00", "Z")
        live_asm_ts = (now_utc - timedelta(minutes=6)).isoformat().replace("+00:00", "Z")
        live_tb_iss = (now_utc - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
        live_tb_exp = (now_utc + timedelta(hours=2)).isoformat().replace("+00:00", "Z")
        live_rev_obs = (now_utc - timedelta(minutes=2)).isoformat().replace("+00:00", "Z")
        live_auth_iss = (now_utc - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
        live_auth_exp = (now_utc + timedelta(minutes=30)).isoformat().replace("+00:00", "Z")

        live_s3_tb = _make_s3_trust_bundle(
            keys,
            issued_at=live_tb_iss,
            expires_at=live_tb_exp,
            revocation_snapshot_observed_at=live_rev_obs,
        )
        live_s4_tb, live_s4_roots = _make_s4_trust_bundle(
            keys,
            live_s3_tb,
            issued_at=live_tb_iss,
            expires_at=live_tb_exp,
            revocation_snapshot_observed_at=live_rev_obs,
        )
        live_s5_tb, live_s5_roots = _make_s5_trust_bundle(
            keys,
            live_s4_tb,
            issued_at=live_tb_iss,
            expires_at=live_tb_exp,
            rev_obs_at=live_rev_obs,
        )

        with _clean_tempdir("w5_s5_31_e2e_") as tmp:
            # =====================================================================
            # LEG 1: Real OS Sandbox (Linux bubblewrap / Windows AppContainer)
            #        W5-S1 -> S2 -> S3 (real OS sandbox) -> S4-A -> S4-B -> S5-A fail-closed
            # =====================================================================
            dataset_files = _build_separable_chronological_dataset()
            ds_manifest_obj, ds_fp = compute_canonical_dataset_manifest(dataset_files)
            ds_dir = tmp / "live_dataset_src"
            for rel, raw in dataset_files.items():
                p = ds_dir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(raw)

            s1 = run_w5_s1_readonly_slice(
                ResearchTaskRequest(
                    question="Does chronological holdout beat shuffled negative control inside real OS sandbox?",
                    project_id="UNIVERSAL_AI_FACTORY",
                    allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                    domains=("technological",),
                    out_of_scope=("production_writes",),
                    constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                    success_criteria=(
                        {"criterion_id": "SC-LIVE-S5D", "metric": "holdout_f1", "threshold": 0.50, "direction": "gte"},
                    ),
                    budget={"max_wall_seconds": 30.0, "max_experiments": 2, "max_cost_usd": 0.0},
                    created_by="W5-PLANNER-1",
                    seed=101,
                    created_at=live_task_ts,
                )
            )
            task = s1.planned.task
            hset = s1.hypotheses.hypothesis_set
            target_hyp = hset["hypotheses"][0]["hypothesis_id"]

            s2_store = EphemeralW5S2Store(tmp / "s2_live.sqlite3")
            bundle = EvidenceRouter(store=s2_store).route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(
                        SourceCandidate(
                            source_id="SRC-LIVE-S5D-1",
                            project_id="UNIVERSAL_AI_FACTORY",
                            source_type="paper",
                            canonical_uri="https://doi.org/10.1234/factory.2026.s5d.live",
                            observed_at=live_obs_ts,
                            content_sha256=_sha(b"live s5d source document"),
                            license_id="CC-BY-4.0",
                            origin=OriginIdentity(kind="doi", identifier="10.1234/factory.2026.s5d.live"),
                        ),
                    ),
                    evidence_items=(
                        EvidenceItemCandidate(
                            evidence_id="EV-LIVE-S5D-1",
                            source_id="SRC-LIVE-S5D-1",
                            evidence_role="supports",
                            excerpt="Chronological holdout beats shuffled negative control.",
                            locator="sec:5.31",
                            artifact_sha256=_sha(b"live s5d excerpt"),
                            hypothesis_id=target_hyp,
                        ),
                    ),
                    seed=101,
                    assembled_at=live_asm_ts,
                )
            ).bundle

            tool_params = {"holdout_fraction": 0.25, "negative_control_mode": "shuffled_labels"}
            spec = ExperimentScheduler(
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                store=s2_store,
            ).schedule_experiment(
                ExperimentScheduleRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    evidence_bundle=bundle,
                    target_hypothesis_id=target_hyp,
                    protocol_id="PROTO-LIVE-S5D",
                    design_type="interventional",
                    steps=("Execute chronological_holdout_eval inside real OS sandbox.",),
                    controls=(
                        {
                            "control_id": "CTRL-NEG-S5D",
                            "control_kind": "negative_control",
                            "description": "Shuffled labels negative control.",
                        },
                    ),
                    metrics=(
                        {"metric_id": "MET-S5D-F1", "name": "holdout_f1", "unit": "ratio", "primary": True},
                    ),
                    dataset_fingerprint=ds_fp,
                    budget={"max_wall_seconds": 15.0, "max_memory_mb": 384, "max_cost_usd": 0.0},
                    stop_conditions=("wall_seconds_exceeded",),
                    seed=101,
                    allowlisted_tool_id="scientific_center.chronological_holdout_eval",
                    tool_parameters=tool_params,
                )
            ).spec

            res_policy = PlatformResourcePolicy(
                max_wall_seconds=30.0,
                max_memory_mb=512,
                max_cost_usd=0.0,
                max_cpu_seconds=20.0,
                max_processes=16,
                max_input_bytes=10 * 1024 * 1024,
                max_output_bytes=10 * 1024 * 1024,
            )
            manifest = build_execution_binding_manifest(
                research_task=task,
                hypothesis_set=hset,
                evidence_bundle=bundle,
                experiment_spec=spec,
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                tool_parameters=tool_params,
                dataset_manifest_digest=jcs_sha256(ds_manifest_obj),
                attestor_id="W5-ATTESTOR-1",
                attestor_policy_digest=ATTESTOR_POL_SHA,
                sandbox_mode="isolated_tempdir",
                sandbox_policy_digest=SANDBOX_POL_SHA,
                resource_policy_digest=res_policy.digest(),
            )
            s3_auth = sign_execution_authorization(
                authorization_id="AUTH-LIVE-S5D-1",
                nonce="33334444555566667777888899990000",
                issued_by="W5-AUTHORIZER-1",
                issued_at=live_auth_iss,
                expires_at=live_auth_exp,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                manifest=manifest,
                max_wall_seconds=15.0,
                max_memory_mb=384,
                max_cost_usd=0.0,
                authorization_policy_digest=AUTH_POL_SHA,
                key_id=keys["authorizer"]["kid"],
                authorizer_private_key_seed_hex=keys["authorizer"]["priv"],
            )
            supervisor = ControlledSandboxSupervisor(
                ledger=ExecutionLedgerStore(tmp / "s3_live.sqlite3"),
                trust_bundle=live_s3_tb,
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                platform_policy=res_policy,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                attestor_id="W5-ATTESTOR-1",
                attestor_key_id=keys["attestor"]["kid"],
                attestor_private_key_seed_hex=keys["attestor"]["priv"],
                provenance_issuer_id="W5-PROV-ISSUER-1",
                provenance_issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
            )
            s3_res = supervisor.execute_authorized_experiment(
                execution_id="EXEC-LIVE-S5D-1",
                authorization=s3_auth,
                manifest=manifest,
                experiment_spec=spec,
                dataset_source_dir=ds_dir,
                author_id=hset["author_id"],
                expected_sandbox_policy_digest=SANDBOX_POL_SHA,
                expected_attestor_policy_digest=ATTESTOR_POL_SHA,
                expected_authorization_policy_digest=AUTH_POL_SHA,
            )
            self.assertTrue(s3_res.execution_succeeded, s3_res.sandbox_result.stderr)
            self.assertEqual(s3_res.termination_reason, "COMPLETED")
            self.assertIn("metrics.json", s3_res.sandbox_result.output_artifacts)

            live_metrics = json.loads(s3_res.sandbox_result.output_artifacts["metrics.json"].decode("utf-8"))
            self.assertEqual(live_metrics["handler"], "scientific_center.chronological_holdout_eval")
            self.assertEqual(live_metrics["holdout_count"], 8)
            self.assertGreater(float(live_metrics["holdout_f1"]), float(live_metrics["negative_control_f1"]))
            self.assertLess(float(live_metrics["brier_score"]), float(live_metrics["negative_control_brier"]))
            self.assertGreaterEqual(float(live_metrics["holdout_f1"]), 0.90)
            self.assertLessEqual(float(live_metrics["brier_score"]), 0.05)

            # Feed real OS sandbox execution into frozen S4-A IndependentCritic & S4-B IndependentVerificationGate
            live_src_prov = sign_source_actor_provenance(
                evidence_bundle=bundle,
                entries=[
                    {
                        "source_id": src["source_id"],
                        "content_sha256": src["content_sha256"],
                        "source_actor_id": "W5-LIVE-SRC-ACTOR-1",
                        "actor_role": "source_author",
                    }
                    for src in bundle["sources"]
                ],
                issuer_agent_id="W5-PROV-ISSUER-1",
                issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
                issued_at=live_asm_ts,
            )
            live_rec_prov = sign_execution_recording_provenance(
                execution_receipt=s3_res.execution_receipt,
                raw_provenance_receipt=s3_res.raw_provenance_receipt,
                recording_actor_id="W5-LIVE-RECORDER-1",
                recorded_at=s3_res.execution_receipt["finished_at"],
                issuer_agent_id="W5-PROV-ISSUER-1",
                issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
            )
            live_critic = IndependentCritic(
                reviewer_identity="W5-CRITIC-1",
                critic_private_key_seed_hex=keys["critic"]["priv"],
                trust_bundle=live_s4_tb,
                pinned_trust_root_pubkeys=live_s4_roots,
                policy=CriticPolicy(min_control_margin=0.0),
                critic_code_revision=CRITIC_CODE_REV,
            )
            live_critic_res = live_critic.review_execution(
                critic_report_id="CRIT-LIVE-S5D-1",
                research_task=task,
                hypothesis_set=hset,
                evidence_bundle=bundle,
                experiment_spec=spec,
                manifest=manifest,
                execution_receipt=s3_res.execution_receipt,
                raw_provenance_receipt=s3_res.raw_provenance_receipt,
                telemetry_envelope=s3_res.telemetry_envelope,
                source_actor_provenance=live_src_prov,
                recording_provenance=live_rec_prov,
                input_artifacts=dataset_files,
                output_artifacts=s3_res.sandbox_result.output_artifacts,
                expected_authorization_digest=jcs_sha256(s3_auth),
                expected_provenance_issuer_id="W5-PROV-ISSUER-1",
                expected_attestor_id="W5-ATTESTOR-1",
                expected_executor_id="W5-EXECUTOR-1",
                author_id=hset["author_id"],
                issued_by="W5-AUTHORIZER-1",
            )
            # Frozen W5-S4 P1-3: legacy S3 metrics.json omits leakage/OOD/domain fields -> honest ABSTAIN!
            self.assertEqual(live_critic_res.critic_report["recommendation"], "ABSTAIN")

            live_s4_gate = IndependentVerificationGate(
                verifier_agent_id="W5-VERIFIER-1",
                verifier_private_key_seed_hex=keys["verifier"]["priv"],
                trust_bundle=live_s4_tb,
                pinned_trust_root_pubkeys=live_s4_roots,
                policy=VerificationGatePolicy(),
                expected_critic_policy_digest=live_critic.policy.digest(),
                expected_critic_code_revision=live_critic.critic_code_revision,
                expected_evaluator_config_digest=live_critic.evaluator_config_digest,
                ledger_store=W5S4ReviewLedgerStore(tmp / "s4_live.sqlite3"),
            )
            live_gate_res = live_s4_gate.verify_reviewed_execution(
                research_task=task,
                hypothesis_set=hset,
                evidence_bundle=bundle,
                experiment_spec=spec,
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                manifest=manifest,
                authorization=s3_auth,
                execution_receipt=s3_res.execution_receipt,
                raw_provenance_receipt=s3_res.raw_provenance_receipt,
                telemetry_envelope=s3_res.telemetry_envelope,
                input_artifacts=dataset_files,
                output_artifacts=s3_res.sandbox_result.output_artifacts,
                source_actor_provenance=live_src_prov,
                recording_provenance=live_rec_prov,
                critic_report=live_critic_res.critic_report,
                critic_review_envelope=live_critic_res.critic_review_envelope,
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
                expected_provenance_issuer_id="W5-PROV-ISSUER-1",
                expected_sandbox_policy_digest=SANDBOX_POL_SHA,
                expected_resource_policy_digest=res_policy.digest(),
                expected_attestor_policy_digest=ATTESTOR_POL_SHA,
            )
            self.assertEqual(live_gate_res.decision_kind, "NON_VERIFICATION_AUDIT")
            self.assertEqual(live_gate_res.epistemic_outcome, "SCIENTIFIC_ABSTAIN")

            # Prepare real 0001-0006 migrated authoritative UPKB SQLite DB + isolated S5 staging
            upkb_db = tmp / "authoritative_upkb_e2e.db"
            _seed_upkb_project_and_verifier(
                upkb_db,
                project_id="UNIVERSAL_AI_FACTORY",
                verifier_agent_id="W5-VERIFIER-1",
                verifier_pubkey_hex=keys["verifier"]["pub"],
            )
            upkb_bytes_initial = upkb_db.read_bytes()
            staging = W5S5PublicationStagingStore(tmp / "w5_s5_staging_e2e.db")
            pub_policy = PublicationPolicy(allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}))
            prop_policy = ProposalPolicy(required_approval_policy_digest=pub_policy.digest)

            # Prove T10 KnowledgeProposalEngine FAILS CLOSED on Leg 1's ABSTAIN result (ZERO staging/UPKB writes)
            live_fx_for_abstain = {
                "keys": keys,
                "s5_tb": live_s5_tb,
                "pinned_roots": live_s5_roots,
                "critic": live_critic,
                "gate_policy": live_s4_gate.policy,
                "bundle": {
                    "research_task": task,
                    "hypothesis_set": hset,
                    "evidence_bundle": bundle,
                    "experiment_spec": spec,
                    "manifest": manifest,
                    "authorization": s3_auth,
                    "execution_receipt": s3_res.execution_receipt,
                    "raw_provenance_receipt": s3_res.raw_provenance_receipt,
                    "telemetry_envelope": s3_res.telemetry_envelope,
                    "source_actor_provenance": live_src_prov,
                    "recording_provenance": live_rec_prov,
                    "input_artifacts": dataset_files,
                    "output_artifacts": s3_res.sandbox_result.output_artifacts,
                },
                "critic_res": live_critic_res,
                "gate_res": live_gate_res,
            }
            abstain_engine = _make_engine(
                live_fx_for_abstain,
                policy=prop_policy,
                trust_bundle=live_s5_tb,
                staging_store=staging,
                clock=lambda: live_auth_iss,
            )
            with self.assertRaises(PermissionError):
                _create_proposal_from_fx(
                    abstain_engine,
                    live_fx_for_abstain,
                    proposal_id="PROP-S5-31-ABSTAIN-BLOCKED",
                )
            self.assertEqual(upkb_db.read_bytes(), upkb_bytes_initial)

            # =====================================================================
            # LEG 2: Carry EXACT measured metrics from Leg 1's real OS sandbox into
            #        complete ExperimentMetricsOutput v1 -> S4-A (APPROVE_FOR_VERIFICATION)
            #        -> S4-B (VERIFIED_PROPOSAL + VerificationAttestation v1)
            #        -> S5-A (T10) -> S5-B (T11 on real 0001-0006 DB) -> S5-C (Promotion + Rollback)
            # =====================================================================
            s3_tb_v = _make_s3_trust_bundle(keys)
            s4_tb_v, s4_roots_v = _make_s4_trust_bundle(keys, s3_tb_v)
            s5_tb_v, s5_roots_v = _make_s5_trust_bundle(keys, s4_tb_v)

            verified_metrics_obj: dict[str, Any] = {
                "contract": "factory.w5.experiment-metrics-output",
                "contract_version": 1,
                "metrics": [
                    {
                        "metric_id": "MET-F1",
                        "name": "holdout_f1",
                        "unit": "ratio",
                        "value": float(live_metrics["holdout_f1"]),
                    },
                ],
                "control_observations": [
                    {
                        "control_id": "CTRL-NEG-1",
                        "metric_id": "MET-F1",
                        "unit": "ratio",
                        "observed_value": float(live_metrics["negative_control_f1"]),
                    },
                ],
                "holdout_count": int(live_metrics["holdout_count"]),
                "split_leakage_detected": False,
                "out_of_distribution": False,
                "observed_domains": ["technological"],
                "causal_claim_type": "interventional",
                "claimed_epistemic_status": "observed",
            }
            v_bundle = _build_synthetic_s3_execution_bundle(
                keys=keys, s3_tb=s3_tb_v, metrics_output_obj=verified_metrics_obj
            )
            v_critic, v_critic_res = _make_critic_and_review(keys, s4_tb_v, s4_roots_v, v_bundle)
            self.assertEqual(v_critic_res.critic_report["recommendation"], "APPROVE_FOR_VERIFICATION")

            v_gate_policy = VerificationGatePolicy()
            v_gate = _make_gate(keys, s4_tb_v, s4_roots_v, v_critic, policy=v_gate_policy)
            v_gate_res = _run_gate(v_gate, v_bundle, v_critic_res)
            self.assertEqual(v_gate_res.decision_kind, "VERIFIED_PROPOSAL")
            self.assertEqual(v_gate_res.verdict, "VERIFIED")
            self.assertIsNotNone(v_gate_res.verification_attestation)

            # Independently verify S4-B decision + attestation before entering W5-S5-A
            v_dec = VerificationDecisionVerifier(
                trust_bundle=s4_tb_v,
                pinned_trust_root_pubkeys=s4_roots_v,
                policy=v_gate_policy,
                expected_critic_policy_digest=v_critic.policy.digest(),
                expected_critic_code_revision=v_critic.critic_code_revision,
                expected_evaluator_config_digest=v_critic.evaluator_config_digest,
                clock=lambda: FIXED_PROPOSAL_VERIFY_TS,
            ).verify(
                decision_envelope=v_gate_res.decision_envelope,
                verification_attestation=v_gate_res.verification_attestation,
                research_task=v_bundle["research_task"],
                hypothesis_set=v_bundle["hypothesis_set"],
                evidence_bundle=v_bundle["evidence_bundle"],
                experiment_spec=v_bundle["experiment_spec"],
                manifest=v_bundle["manifest"],
                execution_receipt=v_bundle["execution_receipt"],
                raw_provenance_receipt=v_bundle["raw_provenance_receipt"],
                telemetry_envelope=v_bundle["telemetry_envelope"],
                source_actor_provenance=v_bundle["source_actor_provenance"],
                recording_provenance=v_bundle["recording_provenance"],
                critic_report=v_critic_res.critic_report,
                critic_review_envelope=v_critic_res.critic_review_envelope,
                expected_input_digest=v_bundle["execution_receipt"]["input_digest"],
                expected_output_digest=v_bundle["execution_receipt"]["output_digest"],
                input_artifacts=v_bundle["input_artifacts"],
                output_artifacts=v_bundle["output_artifacts"],
            )
            self.assertEqual(v_dec.verdict, "VERIFIED")

            fx_v = {
                "keys": keys,
                "s3_tb": s3_tb_v,
                "s4_tb": s4_tb_v,
                "s5_tb": s5_tb_v,
                "pinned_roots": s5_roots_v,
                "bundle": v_bundle,
                "critic": v_critic,
                "critic_res": v_critic_res,
                "gate_policy": v_gate_policy,
                "gate": v_gate,
                "gate_res": v_gate_res,
            }

            # --- W5-S5-A (T10): KnowledgeProposalEngine in isolated staging ONLY ---
            engine = _make_engine(fx_v, policy=prop_policy, trust_bundle=s5_tb_v, staging_store=staging)
            cand_v1 = _default_candidate(version=1)
            cand_v1["object_value"] = (
                f"chronological_holdout_f1={live_metrics['holdout_f1']:.4f} "
                f"brier={live_metrics['brier_score']:.4f} (live_sandbox_exec={s3_res.execution_receipt['execution_id']})"
            )
            prop_v1 = _create_proposal_from_fx(
                engine,
                fx_v,
                proposal_id="PROP-S5-31-V1",
                operation_kind="ASSERT_NEW",
                assertion_candidate=cand_v1,
            )
            self.assertEqual(prop_v1.operation_kind, "ASSERT_NEW")
            self.assertEqual(prop_v1.knowledge_write_proposal["target_status"], "observed")
            # Hard invariant: T10 writes ZERO bytes to authoritative UPKB DB!
            self.assertEqual(upkb_db.read_bytes(), upkb_bytes_initial)

            # --- W5-S5-B (T11): Explicit Publication Boundary via UPKBSQLBridge on real 0001-0006 DB ---
            ctx = W5S5BridgeExecutorContext(
                bridge_executor_id="W5-BRIDGE-EXEC-1",
                bridge_executor_private_key_seed_hex=keys["bridge_executor"]["priv"],
                trust_bundle=s5_tb_v,
                pinned_trust_root_pubkeys=s5_roots_v,
                publication_policy=pub_policy,
                proposal_policy=prop_policy,
                verification_gate_policy=v_gate_policy,
                expected_critic_policy_digest=v_critic.policy.digest(),
                expected_critic_code_revision=v_critic.critic_code_revision,
                expected_evaluator_config_digest=v_critic.evaluator_config_digest,
                staging_store=staging,
                clock=lambda: FIXED_BRIDGE_TS,
            )
            bridge = UPKBSQLBridge(
                upkb_db,
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                pinned_verifier_pubkeys={"W5-VERIFIER-1": keys["verifier"]["pub"]},
            )

            def _authorize_and_publish(prop_res: Any, *, auth_id: str, nonce_hex: str) -> Any:
                auth_obj = sign_publication_authorization(
                    authorization_id=auth_id,
                    nonce=nonce_hex,
                    proposal_envelope=prop_res.proposal_envelope,
                    bridge_executor_id="W5-BRIDGE-EXEC-1",
                    publication_policy=pub_policy,
                    g5_proof_digest=G5_PROOF_SHA,
                    g6_proof_digest=G6_PROOF_SHA,
                    publication_authorizer_id="W5-PUB-AUTHORIZER-1",
                    publication_authorizer_private_key_seed_hex=keys["publication_authorizer"]["priv"],
                    trust_bundle=s5_tb_v,
                    issued_at=FIXED_AUTH_ISSUED_TS,
                    expires_at=FIXED_AUTH_EXPIRES_TS,
                )
                return bridge.publish_authorized_proposal(
                    executor_ctx=ctx,
                    knowledge_write_proposal=prop_res.knowledge_write_proposal,
                    proposal_envelope=prop_res.proposal_envelope,
                    publication_authorization=auth_obj,
                    decision_envelope=v_gate_res.decision_envelope,
                    verification_attestation=v_gate_res.verification_attestation,
                    research_task=v_bundle["research_task"],
                    hypothesis_set=v_bundle["hypothesis_set"],
                    evidence_bundle=v_bundle["evidence_bundle"],
                    experiment_spec=v_bundle["experiment_spec"],
                    manifest=v_bundle["manifest"],
                    execution_receipt=v_bundle["execution_receipt"],
                    raw_provenance_receipt=v_bundle["raw_provenance_receipt"],
                    telemetry_envelope=v_bundle["telemetry_envelope"],
                    source_actor_provenance=v_bundle["source_actor_provenance"],
                    recording_provenance=v_bundle["recording_provenance"],
                    critic_report=v_critic_res.critic_report,
                    critic_review_envelope=v_critic_res.critic_review_envelope,
                    expected_input_digest=v_bundle["execution_receipt"]["input_digest"],
                    expected_output_digest=v_bundle["execution_receipt"]["output_digest"],
                    input_artifacts=v_bundle["input_artifacts"],
                    output_artifacts=v_bundle["output_artifacts"],
                )

            # 1) ASSERT_NEW (v1)
            pub_v1 = _authorize_and_publish(prop_v1, auth_id="PAUTH-S5-31-V1", nonce_hex="a1" * 16)
            self.assertEqual(pub_v1.operation_kind, "ASSERT_NEW")
            self.assertEqual(pub_v1.published_version, 1)
            v_pub_rec = PublicationReceiptVerifier(
                trust_bundle=s5_tb_v,
                pinned_trust_root_pubkeys=s5_roots_v,
                clock=lambda: FIXED_BRIDGE_TS,
            ).verify(receipt=pub_v1.publication_receipt)
            self.assertEqual(v_pub_rec["project_id"], "UNIVERSAL_AI_FACTORY")
            self.assertEqual(v_pub_rec["proposal_id"], "PROP-S5-31-V1")
            self.assertEqual(v_pub_rec["authorization_id"], "PAUTH-S5-31-V1")
            self.assertEqual(v_pub_rec["idempotency_key"], pub_v1.t11_idempotency_key)
            integ_v1 = verify_upkb_world_integrity(
                upkb_db, project_id="UNIVERSAL_AI_FACTORY", trust_bundle=s5_tb_v
            )
            self.assertTrue(integ_v1.ok)
            self.assertEqual(integ_v1.world_events_count, 1)
            self.assertEqual(integ_v1.world_assertions_count, 1)

            # 2) SUPERSEDE_REVISION (v1 -> v2)
            cand_v2 = _default_candidate(version=2, supersedes_assertion_id=pub_v1.published_assertion_id)
            cand_v2["object_value"] = f"refined_chronological_holdout_f1={live_metrics['holdout_f1']:.4f}"
            prop_v2 = _create_proposal_from_fx(
                engine,
                fx_v,
                proposal_id="PROP-S5-31-V2",
                operation_kind="SUPERSEDE_REVISION",
                assertion_candidate=cand_v2,
                expected_active_version=1,
                expected_active_assertion_id=pub_v1.published_assertion_id,
            )
            pub_v2 = _authorize_and_publish(prop_v2, auth_id="PAUTH-S5-31-V2", nonce_hex="b2" * 16)
            self.assertEqual(pub_v2.published_version, 2)
            self.assertEqual(pub_v2.superseded_assertion_id, pub_v1.published_assertion_id)

            # 3) COMPENSATE_RETRACT (v2 -> v3 retracted, ZERO DELETE)
            cand_v3 = _default_candidate(version=3, supersedes_assertion_id=pub_v2.published_assertion_id)
            cand_v3["object_value"] = "retracted_after_e2e_audit"
            prop_v3 = _create_proposal_from_fx(
                engine,
                fx_v,
                proposal_id="PROP-S5-31-V3-RETRACT",
                operation_kind="COMPENSATE_RETRACT",
                assertion_candidate=cand_v3,
                target_status="retracted",
                target_category="retracted",
                expected_active_version=2,
                expected_active_assertion_id=pub_v2.published_assertion_id,
            )
            pub_v3 = _authorize_and_publish(prop_v3, auth_id="PAUTH-S5-31-V3", nonce_hex="c3" * 16)
            self.assertEqual(pub_v3.published_version, 3)

            integ_v3 = verify_upkb_world_integrity(
                upkb_db, project_id="UNIVERSAL_AI_FACTORY", trust_bundle=s5_tb_v
            )
            self.assertTrue(integ_v3.ok)
            self.assertEqual(integ_v3.verified_schema_objects, len(UPKB_DDL_MANIFEST_V0006))
            self.assertEqual(integ_v3.world_events_count, 3)
            self.assertEqual(integ_v3.world_assertions_count, 3)

            # Verify relational lineage directly in real 0001-0006 UPKB DB from SourceCandidate -> world_events
            conn = sqlite3.connect(str(upkb_db))
            try:
                src_uris = [r[0] for r in conn.execute("SELECT canonical_uri FROM sources").fetchall()]
                self.assertIn(v_bundle["evidence_bundle"]["sources"][0]["canonical_uri"], src_uris)
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM world_assertions WHERE project_id='UNIVERSAL_AI_FACTORY'").fetchone()[0],
                    3,
                )
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM world_events WHERE project_id='UNIVERSAL_AI_FACTORY'").fetchone()[0],
                    3,
                )
            finally:
                conn.close()

            # =====================================================================
            # W5-S5-C: Separate Self-Improvement / Promotion Gate (SHADOW -> CANARY
            #          -> PROMOTED_ACTIVE -> explicit signed PromotionRevocation rollback)
            # =====================================================================
            champion_bytes = b"champion-scorer-v1-stable"
            candidate_bytes = (
                f"candidate-scorer-v2-f1={live_metrics['holdout_f1']:.4f}-brier={live_metrics['brier_score']:.4f}"
            ).encode("utf-8")
            champion_digest = _sha(champion_bytes)
            candidate_digest = _sha(candidate_bytes)

            active_path = tmp / "active_scorer.bin"
            canary_path = tmp / "canary_scorer.bin"
            candidate_path = tmp / "candidate_scorer.bin"
            active_path.write_bytes(champion_bytes)
            canary_path.write_bytes(champion_bytes)
            candidate_path.write_bytes(candidate_bytes)

            promo_ledger = W5S5PromotionLedgerStore(tmp / "w5_s5_promotion_ledger_e2e.db")
            promo_policy = PromotionPolicy(
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                require_canary_stage=True,
                max_brier=0.25,
                min_protected_domain_score=0.70,
            )
            evaluator = PromotionEvaluator(
                promotion_evaluator_id="W5-PROMO-EVAL-1",
                promotion_evaluator_private_key_seed_hex=keys["promotion_evaluator"]["priv"],
                trust_bundle=s5_tb_v,
                pinned_trust_root_pubkeys=s5_roots_v,
                policy=promo_policy,
                ledger_store=promo_ledger,
                clock=lambda: FIXED_EVAL_TS,
            )
            promo_gate = W5S5PromotionGate(
                trust_bundle=s5_tb_v,
                pinned_trust_root_pubkeys=s5_roots_v,
                policy=promo_policy,
                ledger_store=promo_ledger,
                backup_dir=tmp / "champion_backups_e2e",
                receipt_signer_id="W5-POST-SWITCH-VER-1",
                receipt_signer_private_key_seed_hex=keys["post_switch_verifier"]["priv"],
                clock=lambda: FIXED_GATE_TS,
            )

            # T11 publication MUST NOT have mutated active_path or written to promotion ledger
            self.assertEqual(_sha(active_path.read_bytes()), champion_digest)
            self.assertEqual(promo_ledger.verify_event_hash_chain(project_id="UNIVERSAL_AI_FACTORY"), 0)

            prov = sign_candidate_artifact_provenance(
                provenance_id="CPROV-S5-31-1",
                project_id="UNIVERSAL_AI_FACTORY",
                change_domain="models",
                target_component="world_transition_scorer_v2",
                candidate_digest=candidate_digest,
                source_revision=SOURCE_REV_40,
                candidate_author_id="W5-CANDIDATE-AUTHOR-1",
                candidate_author_private_key_seed_hex=keys["candidate_author"]["priv"],
                trust_bundle=s5_tb_v,
                pinned_trust_root_pubkeys=s5_roots_v,
                created_at=FIXED_EVAL_TS,
            )
            verified_prov = verify_candidate_artifact_provenance(
                candidate_provenance=prov,
                trust_bundle=s5_tb_v,
                expected_project_id="UNIVERSAL_AI_FACTORY",
                expected_candidate_digest=candidate_digest,
            )
            self.assertEqual(verified_prov["candidate_author_id"], "W5-CANDIDATE-AUTHOR-1")

            eval_res = evaluator.evaluate_candidate(
                promotion_id="PROMO-S5-31-1",
                project_id="UNIVERSAL_AI_FACTORY",
                candidate_provenance=prov,
                champion_digest=champion_digest,
                target_stage="PROMOTED_ACTIVE",
                brier_mode="probabilistic",
                evaluation_manifest={
                    "manifest_sha256": _sha(b"s5-31-e2e-eval-manifest"),
                    "dataset_fingerprint": ds_fp,
                    "seed": 101,
                    "candidate_brier": float(live_metrics["brier_score"]),
                    "champion_brier": float(live_metrics["negative_control_brier"]),
                },
                domain_metrics={
                    "technological_holdout": {
                        "champion_score": max(0.75, float(live_metrics["negative_control_f1"])),
                        "candidate_score": float(live_metrics["holdout_f1"]),
                        "protected": True,
                    },
                    "safety_guardrails": {"champion_score": 0.95, "candidate_score": 0.96, "protected": True},
                },
                baseline_eval_digest=_sha(b"s5-31-baseline"),
                control_eval_digest=_sha(b"s5-31-control"),
                holdout_eval_digest=jcs_sha256(live_metrics),
                isolated_trial_receipt_digest=jcs_sha256(s3_res.execution_receipt),
                negative_control_passed=True,
                ood_check_passed=True,
                safety_bypass_tests_passed=True,
                post_switch_verifier_id="W5-POST-SWITCH-VER-1",
                approval_attestation_id="PATT-S5-31-1",
            )
            self.assertTrue(eval_res.eligible)
            self.assertEqual(eval_res.outcome, "ELIGIBLE_FOR_PROMOTION")

            def _post_switch_verify(live_path: Path, ctx_arg: Any) -> Any:
                obs = hashlib.sha256(live_path.read_bytes()).hexdigest()
                return sign_post_switch_verification_attestation(
                    attestation_id=f"PSVATT-{ctx_arg['promotion_intent_id']}",
                    promotion_id=ctx_arg["promotion_id"],
                    promotion_intent_id=ctx_arg["promotion_intent_id"],
                    project_id=ctx_arg["project_id"],
                    target_stage=ctx_arg["target_stage"],
                    observed_active_sha256=obs,
                    expected_candidate_digest=ctx_arg["expected_candidate_digest"],
                    health_checks_passed=True,
                    conformance_checks_passed=True,
                    checks_digest=CHECKS_DIG,
                    post_switch_verifier_id="W5-POST-SWITCH-VER-1",
                    post_switch_verifier_private_key_seed_hex=keys["post_switch_verifier"]["priv"],
                    trust_bundle=s5_tb_v,
                    pinned_trust_root_pubkeys=s5_roots_v,
                    verified_at=FIXED_GATE_TS,
                )

            # Stage 1: SHADOW_ISOLATED (active untouched)
            auth_sh = sign_promotion_authorization(
                authorization_id="PAUTH-S5-31-SH",
                nonce="d1" * 16,
                promotion_request=eval_res.promotion_request,
                governance_envelope=eval_res.governance_envelope,
                target_stage="SHADOW_ISOLATED",
                promotion_policy=promo_policy,
                promotion_authorizer_id="W5-PROMO-AUTH-1",
                promotion_authorizer_private_key_seed_hex=keys["promotion_authorizer"]["priv"],
                trust_bundle=s5_tb_v,
                pinned_trust_root_pubkeys=s5_roots_v,
                issued_at=FIXED_AUTH_TS,
                expires_at=FIXED_AUTH_EXP,
            )
            sh_res = promo_gate.execute_promotion(
                active_path=active_path,
                candidate_artifact_path=candidate_path,
                candidate_provenance=prov,
                promotion_request=eval_res.promotion_request,
                governance_envelope=eval_res.governance_envelope,
                promotion_authorization=auth_sh,
                post_switch_verify_fn=_post_switch_verify,
            )
            self.assertEqual(sh_res.outcome, "SHADOW_ISOLATED")
            self.assertEqual(_sha(active_path.read_bytes()), champion_digest)

            # Stage 2: CANARY_BOUNDED (canary updated, active still champion!)
            auth_can = sign_promotion_authorization(
                authorization_id="PAUTH-S5-31-CAN",
                nonce="d2" * 16,
                promotion_request=eval_res.promotion_request,
                governance_envelope=eval_res.governance_envelope,
                target_stage="CANARY_BOUNDED",
                promotion_policy=promo_policy,
                promotion_authorizer_id="W5-PROMO-AUTH-1",
                promotion_authorizer_private_key_seed_hex=keys["promotion_authorizer"]["priv"],
                trust_bundle=s5_tb_v,
                pinned_trust_root_pubkeys=s5_roots_v,
                issued_at=FIXED_AUTH_TS,
                expires_at=FIXED_AUTH_EXP,
            )
            can_res = promo_gate.execute_promotion(
                active_path=canary_path,
                candidate_artifact_path=candidate_path,
                candidate_provenance=prov,
                promotion_request=eval_res.promotion_request,
                governance_envelope=eval_res.governance_envelope,
                promotion_authorization=auth_can,
                post_switch_verify_fn=_post_switch_verify,
            )
            self.assertEqual(can_res.outcome, "CANARY_BOUNDED")
            self.assertEqual(_sha(canary_path.read_bytes()), candidate_digest)
            self.assertEqual(_sha(active_path.read_bytes()), champion_digest)

            # Stage 3: PROMOTED_ACTIVE
            auth_act = sign_promotion_authorization(
                authorization_id="PAUTH-S5-31-ACT",
                nonce="d3" * 16,
                promotion_request=eval_res.promotion_request,
                governance_envelope=eval_res.governance_envelope,
                target_stage="PROMOTED_ACTIVE",
                promotion_policy=promo_policy,
                promotion_authorizer_id="W5-PROMO-AUTH-1",
                promotion_authorizer_private_key_seed_hex=keys["promotion_authorizer"]["priv"],
                trust_bundle=s5_tb_v,
                pinned_trust_root_pubkeys=s5_roots_v,
                issued_at=FIXED_AUTH_TS,
                expires_at=FIXED_AUTH_EXP,
            )
            act_res = promo_gate.execute_promotion(
                active_path=active_path,
                candidate_artifact_path=candidate_path,
                candidate_provenance=prov,
                promotion_request=eval_res.promotion_request,
                governance_envelope=eval_res.governance_envelope,
                promotion_authorization=auth_act,
                post_switch_verify_fn=_post_switch_verify,
            )
            self.assertEqual(act_res.outcome, "PROMOTED_ACTIVE")
            self.assertEqual(_sha(active_path.read_bytes()), candidate_digest)
            v_promo_rec = verify_promotion_receipt(
                promotion_receipt=act_res.promotion_receipt,
                trust_bundle=s5_tb_v,
                pinned_trust_root_pubkeys=s5_roots_v,
                clock=lambda: FIXED_GATE_TS,
            )
            self.assertEqual(v_promo_rec["project_id"], "UNIVERSAL_AI_FACTORY")
            self.assertEqual(v_promo_rec["promotion_id"], "PROMO-S5-31-1")

            # Stage 4: Explicit signed PromotionRevocation v1 rollback restoring verified champion_digest
            rev = sign_promotion_revocation(
                revocation_id="PREV-S5-31-1",
                promotion_id="PROMO-S5-31-1",
                promotion_intent_id=act_res.promotion_intent_id,
                project_id="UNIVERSAL_AI_FACTORY",
                expected_active_candidate_digest=candidate_digest,
                expected_champion_backup_sha256=champion_digest,
                reason="E2E verification rollback to verified champion",
                promotion_authorizer_id="W5-PROMO-AUTH-1",
                promotion_authorizer_private_key_seed_hex=keys["promotion_authorizer"]["priv"],
                trust_bundle=s5_tb_v,
                pinned_trust_root_pubkeys=s5_roots_v,
                revoked_at=FIXED_REV_TS,
            )
            rev_res = promo_gate.revoke_promoted_artifact(promotion_revocation=rev)
            self.assertEqual(rev_res.outcome, "ROLLED_BACK_REVOCATION")
            self.assertEqual(rev_res.active_sha256, champion_digest)
            self.assertEqual(_sha(active_path.read_bytes()), champion_digest)
            self.assertGreaterEqual(promo_ledger.verify_event_hash_chain(project_id="UNIVERSAL_AI_FACTORY"), 7)

            # Authoritative UPKB integrity STILL passes after promotion + rollback; evidence_mode='v1' untouched!
            integ_final = verify_upkb_world_integrity(
                upkb_db, project_id="UNIVERSAL_AI_FACTORY", trust_bundle=s5_tb_v
            )
            self.assertTrue(integ_final.ok)
            self.assertEqual(
            PipelineConfig(
                query="verify default evidence mode",
                project_id="UNIVERSAL_AI_FACTORY",
                upkb_root=ROOT / "UPKB",
                output_dir=ROOT / "tmp_out",
            ).evidence_mode,
            "v1",
        )

    def test_s5_32_conformance_matrix_governance_and_frozen_boundaries(self) -> None:
        """S5-32: Unified 32-node matrix governance (fail-closed anti-tamper/dirty-repo) & frozen boundaries."""
        # 1. Canonical 32-criterion mapping must be strict 1-to-1 across S5-01..S5-32
        specs = build_default_s5_full_criterion_specs()
        self.assertEqual(len(specs), 32)
        self.assertEqual({s["criterion_id"] for s in specs}, ALL_32_S5_CRITERIA)
        self.assertEqual(len({s["evidence_artifact"] for s in specs}), 32)

        # 2-4. Reject missing/extra criteria, criterion redirection, mismatched HEAD, and dirty Git worktree
        # using an isolated temporary git repository so this test works identically inside `git archive` sandboxes!
        with _clean_tempdir("w5_s5_32_git_gov_") as td:
            env = dict(os.environ)
            env.update(
                {
                    "GIT_AUTHOR_NAME": "Factory Test",
                    "GIT_AUTHOR_EMAIL": "test@factory.local",
                    "GIT_COMMITTER_NAME": "Factory Test",
                    "GIT_COMMITTER_EMAIL": "test@factory.local",
                }
            )
            subprocess.run(["git", "init"], cwd=str(td), env=env, check=True, capture_output=True)
            (td / "hello.txt").write_text("clean\n", encoding="utf-8")
            subprocess.run(["git", "add", "hello.txt"], cwd=str(td), env=env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(td), env=env, check=True, capture_output=True)

            # 2. Reject missing/extra criteria and criterion redirection (anti-bypass)
            with self.assertRaisesRegex(ValueError, "non_canonical_conformance_matrix"):
                execute_w5_s5_full_conformance_matrix(repo_root=td, criterion_specs=specs[:-1])

            redirected = [dict(s) for s in specs]
            redirected[-2]["evidence_artifact"] = redirected[0]["evidence_artifact"]
            with self.assertRaisesRegex(ValueError, "non_canonical_conformance_matrix.*redirected"):
                execute_w5_s5_full_conformance_matrix(repo_root=td, criterion_specs=redirected)

            # 3. Reject mismatched git_revision
            with self.assertRaisesRegex(ValueError, "git_revision_mismatch"):
                execute_w5_s5_full_conformance_matrix(repo_root=td, git_revision="0" * 40)

            # 4. Reject dirty Git worktree
            (td / "hello.txt").write_text("dirty\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                execute_w5_s5_full_conformance_matrix(repo_root=td)

        # 5. Verify frozen boundaries: evidence_mode='v1', 0001-0006 migrations -> exact 57-object DDL, UPKB validator PASS
        self.assertEqual(
            PipelineConfig(
                query="verify default evidence mode",
                project_id="UNIVERSAL_AI_FACTORY",
                upkb_root=ROOT / "UPKB",
                output_dir=ROOT / "tmp_out",
            ).evidence_mode,
            "v1",
        )
        with _clean_tempdir("w5_s5_32_upkb_ddl_") as td:
            fresh_db = td / "fresh_0001_0006.db"
            _create_migrated_upkb_db(fresh_db)
            rep = verify_upkb_world_integrity(fresh_db, project_id="UNIVERSAL_AI_FACTORY")
            self.assertTrue(rep.ok)
            self.assertEqual(rep.verified_schema_objects, len(UPKB_DDL_MANIFEST_V0006))
            self.assertEqual(rep.world_events_count, 0)
            self.assertEqual(rep.world_assertions_count, 0)

        # Run UPKB schema validator cleanly on frozen UPKB/SCHEMA/w5/* contracts
        val_proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "UPKB" / "tools" / "validate_upkb.py")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(val_proc.returncode, 0, f"validate_upkb.py failed: {val_proc.stdout}\n{val_proc.stderr}")


@unittest.skipUnless(HAS_JSONSCHEMA, "jsonschema required for live 32-node W5-S5 conformance matrix")
class TestW5S5DLiveFull32NodeConformanceMatrix(unittest.TestCase):
    """Live isolated Section 9.2 conformance matrix execution for ALL 32 criteria (`S5-01`..`S5-32`)."""

    def test_s5_01_to_s5_32_live_isolated_git_head_conformance_matrix(self) -> None:
        """Execute all 32 canonical S5-01..S5-32 criteria in 32 unique isolated Git HEAD python -B subprocesses."""
        specs = build_default_s5_full_criterion_specs()
        self.assertEqual({s["criterion_id"] for s in specs}, ALL_32_S5_CRITERIA)
        self.assertEqual(len({s["evidence_artifact"] for s in specs}), 32)

        report = execute_w5_s5_full_conformance_matrix(repo_root=ROOT)
        self.assertEqual(report["contract"], "factory.w5.s5-conformance-report")
        self.assertEqual(report["contract_version"], 1)
        self.assertEqual(report["total_criteria"], 32)
        self.assertEqual(report["unique_test_nodes"], 32)
        self.assertEqual(report["trust_tier"], "ci_same_host_supervisor")
        self.assertFalse(report["external_anti_rollback"])
        self.assertTrue(report["evidence_verified"])
        self.assertTrue(report["live_execution_verified"])
        self.assertEqual(report["passed_criteria"], 32, f"Failed records: {report['records']}")
        self.assertEqual(report["failed_criteria"], 0)
        self.assertTrue(report["all_passed"], f"Matrix failed: {report['records']}")
        self.assertEqual(len(report["report_digest"]), 64)


if __name__ == "__main__":
    unittest.main()
