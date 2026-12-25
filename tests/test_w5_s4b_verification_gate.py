"""W5-S4-B Conformance & Security Suite: Independent Verification Gate, W5S4ReviewLedgerStore & S4-01..S4-28.

Covers every W5-S4-B requirement frozen in `docs/W5_S4_INDEPENDENT_CRITIC_AND_VERIFIER_SPEC_2026-12-24.md`
with a strict 1-to-1 mapping of all 28 criteria (`S4-01`–`S4-28`) to 28 unique isolated unittest nodes:
- Four mutually exclusive Verification Gate outcomes (`VERIFIED_PROPOSAL`, `NON_VERIFICATION_AUDIT`,
  `OPERATIONAL_VERIFICATION_REFUSAL`, `UNAUTHENTICATED_LOCAL_REFUSAL`), always `state_committed=False`.
- Verifier pairwise identity disjointness against ALL roles including Critic & case aliases (`S4-03`).
- Exclusive trusted clock (zero caller-supplied timestamp/skew overrides, regression/outage guards) &
  `PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE` guard (`S4-08`).
- Single-field tamper on `VerificationAttestation v1` / `VerificationDecisionEnvelope v1`, S3 DAG tampering,
  optional `max_age_seconds` present & omitted, expiry, causal timestamp checks, and frozen `VERIFIED`
  invariants (`S4-11`–`S4-15`).
- OOD `ABSTAIN` never verified (`S4-20`), incomplete 6/7 Critic checks refused by Gate (`S4-21`).
- Forbidden `EXECUTED -> VERIFIED` (`S4-22`), `T09` distinct epistemic preservation (`S4-23`), terminal
  `REJECTED -> VERIFIED` immutability (`S4-24`), idempotent replay vs. conflicting digest + real multiprocess
  concurrency & crash-during-write recovery (`S4-25`).
- Opt-in `evidence_mode="v2"` Task Evidence v2 gate (`S4-26`): Ed25519-signed context ONLY (rejecting manually
  constructed `TrustedTaskEvidenceV2` & duck-typed objects, P1-1), strict binding to `manifest["tool_code_revision"]`
  with zero `expected_v2_commit_sha` override (P1-2), and ZERO silent fallback to `v1`.
- Isolated `W5S4ReviewLedgerStore` (`S4-27`): authoritative UPKB (`0001–0006`) & World Intelligence DBs rejected
  with ZERO bytes modified, POSIX symlink & Windows NTFS junction rejection (DB, parent, `-wal`/`-shm`),
  adversarial A->B->A TOCTOU swap defense (Linux `/proc/self/fd` inode check & Windows non-delete-share kernel lock,
  P1-3), and strict versioned schema + protective trigger verification rejecting no-op triggers & tampered tables (P1-4).
- Live OS sandbox E2E (`W5-S1 -> S2 -> S3 ControlledSandboxSupervisor -> W5-S4-A -> W5-S4-B -> Ledger`) on
  Linux `bubblewrap` and Windows `AppContainer`, plus live 28/28 unique-node `S4-01`–`S4-28` conformance matrix (`S4-28`).
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import inspect
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "UPKB" / "tools"
TESTS_DIR = ROOT / "tests"
for _p in (str(TOOLS_DIR), str(TESTS_DIR), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scientific_center import (  # noqa: E402
    ALL_28_S4_CRITERIA,
    DEFAULT_TOOL_ALLOWLIST_REGISTRY,
    DOMAIN_CRITIC_REVIEW_ENVELOPE_V1,
    DOMAIN_VERIFICATION_ATTESTATION_V1,
    ControlledSandboxSupervisor,
    CriticPolicy,
    CriticReviewVerifier,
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
    PlatformResourcePolicy,
    ResearchTaskRequest,
    SourceCandidate,
    VerificationDecisionVerifier,
    VerificationGatePolicy,
    W5S4ConformanceRecord,
    W5S4ReviewLedgerStore,
    build_default_s4_criterion_specs,
    build_execution_binding_manifest,
    build_w5_s4_conformance_report,
    compute_canonical_dataset_manifest,
    derive_key_id,
    execute_w5_s4_conformance_matrix,
    generate_ed25519_keypair,
    jcs_sha256,
    run_w5_s1_readonly_slice,
    sign_execution_authorization,
    sign_execution_recording_provenance,
    sign_source_actor_provenance,
    sign_task_evidence_v2_context,
    verify_critic_review,
    verify_verification_attestation,
    verify_verification_decision,
)
from scientific_center.w5_execution_auth import (  # noqa: E402
    _domain_signing_bytes,
    _ed25519_sign_payload,
    _load_w5_contract_validator,
)
from scientific_center.w5_execution_supervisor import (  # noqa: E402
    verify_git_worktree_clean,
)
from scientific_center.w5_independent_critic import _unfreeze_for_json  # noqa: E402
import scientific_center.w5_verification_gate as w5_vg_mod  # noqa: E402
from test_w5_s4a_independent_critic import (  # noqa: E402
    ATTESTOR_POL_SHA,
    AUTH_POL_SHA,
    CRITIC_CODE_REV,
    FIXED_REVIEW_TS,
    FIXED_VERIFY_TS,
    SAMPLE_DATASET_FILES,
    SAMPLE_DATASET_FP,
    SANDBOX_POL_SHA,
    _build_synthetic_s3_execution_bundle,
    _make_key_bundle,
    _make_s3_trust_bundle,
    _make_s4_trust_bundle,
    _sha,
)

HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None


def _make_critic_and_review(
    keys: dict[str, dict[str, str]],
    s4_tb: Any,
    pinned_roots: Any,
    bundle: dict[str, Any],
    *,
    policy: CriticPolicy | None = None,
    critic_report_id: str = "CRIT-S4B-1",
    review_ts: str = FIXED_REVIEW_TS,
) -> tuple[IndependentCritic, Any]:
    critic = IndependentCritic(
        reviewer_identity="W5-CRITIC-1",
        critic_private_key_seed_hex=keys["critic"]["priv"],
        trust_bundle=s4_tb,
        pinned_trust_root_pubkeys=pinned_roots,
        policy=policy or CriticPolicy(min_control_margin=0.05),
        critic_code_revision=CRITIC_CODE_REV,
        clock=lambda: review_ts,
    )
    res = critic.review_execution(
        critic_report_id=critic_report_id,
        research_task=bundle["research_task"],
        hypothesis_set=bundle["hypothesis_set"],
        evidence_bundle=bundle["evidence_bundle"],
        experiment_spec=bundle["experiment_spec"],
        manifest=bundle["manifest"],
        execution_receipt=bundle["execution_receipt"],
        raw_provenance_receipt=bundle["raw_provenance_receipt"],
        telemetry_envelope=bundle["telemetry_envelope"],
        source_actor_provenance=bundle["source_actor_provenance"],
        recording_provenance=bundle["recording_provenance"],
        input_artifacts=bundle["input_artifacts"],
        output_artifacts=bundle["output_artifacts"],
        expected_authorization_digest=jcs_sha256(bundle["authorization"]),
        expected_provenance_issuer_id="W5-PROV-ISSUER-1",
        expected_attestor_id="W5-ATTESTOR-1",
        expected_executor_id=bundle["execution_receipt"]["executor_id"],
        author_id=bundle["hypothesis_set"]["author_id"],
        issued_by=bundle["authorization"]["issued_by"],
    )
    return critic, res


def _make_gate(
    keys: dict[str, dict[str, str]],
    s4_tb: Any,
    pinned_roots: Any,
    critic: IndependentCritic,
    *,
    policy: VerificationGatePolicy | None = None,
    verifier_agent_id: str = "W5-VERIFIER-1",
    verifier_key_slot: str = "verifier",
    clock: Any = None,
    ledger_store: W5S4ReviewLedgerStore | None = None,
    min_bundle_epoch: int = 1,
    min_revocation_seq: int = 1,
) -> IndependentVerificationGate:
    return IndependentVerificationGate(
        verifier_agent_id=verifier_agent_id,
        verifier_private_key_seed_hex=keys[verifier_key_slot]["priv"],
        trust_bundle=s4_tb,
        pinned_trust_root_pubkeys=pinned_roots,
        policy=policy or VerificationGatePolicy(),
        expected_critic_policy_digest=critic.policy.digest(),
        expected_critic_code_revision=critic.critic_code_revision,
        expected_evaluator_config_digest=critic.evaluator_config_digest,
        clock=clock or (lambda: FIXED_VERIFY_TS),
        min_bundle_epoch=min_bundle_epoch,
        min_revocation_seq=min_revocation_seq,
        ledger_store=ledger_store,
    )


def _run_gate(
    gate: IndependentVerificationGate,
    bundle: dict[str, Any],
    critic_res: Any | None,
    **overrides: Any,
) -> Any:
    kwargs: dict[str, Any] = {
        "research_task": bundle["research_task"],
        "hypothesis_set": bundle["hypothesis_set"],
        "evidence_bundle": bundle["evidence_bundle"],
        "experiment_spec": bundle["experiment_spec"],
        "tool_registry": DEFAULT_TOOL_ALLOWLIST_REGISTRY,
        "manifest": bundle["manifest"],
        "authorization": bundle["authorization"],
        "execution_receipt": bundle["execution_receipt"],
        "raw_provenance_receipt": bundle["raw_provenance_receipt"],
        "telemetry_envelope": bundle["telemetry_envelope"],
        "input_artifacts": bundle["input_artifacts"],
        "output_artifacts": bundle["output_artifacts"],
        "source_actor_provenance": bundle["source_actor_provenance"],
        "recording_provenance": bundle["recording_provenance"],
        "critic_report": critic_res.critic_report if critic_res is not None else None,
        "critic_review_envelope": critic_res.critic_review_envelope if critic_res is not None else None,
        "expected_executor_id": bundle["execution_receipt"]["executor_id"],
        "expected_attestor_id": bundle["manifest"]["attestor_id"],
        "expected_provenance_issuer_id": "W5-PROV-ISSUER-1",
        "expected_sandbox_policy_digest": SANDBOX_POL_SHA,
        "expected_resource_policy_digest": bundle["manifest"]["resource_policy_digest"],
        "expected_attestor_policy_digest": ATTESTOR_POL_SHA,
    }
    kwargs.update(overrides)
    return gate.verify_reviewed_execution(**kwargs)


def _verify_critic_res(
    critic: IndependentCritic,
    critic_res: Any,
    bundle: dict[str, Any],
    s4_tb: Any,
    pinned_roots: Any,
    *,
    clock: Any = None,
) -> Any:
    w5_val = _load_w5_contract_validator()
    return CriticReviewVerifier(
        trust_bundle=s4_tb,
        pinned_trust_root_pubkeys=pinned_roots,
        clock=clock or (lambda: FIXED_VERIFY_TS),
    ).verify(
        critic_report=critic_res.critic_report,
        critic_review_envelope=critic_res.critic_review_envelope,
        research_task=bundle["research_task"],
        hypothesis_set=bundle["hypothesis_set"],
        evidence_bundle=bundle["evidence_bundle"],
        manifest=bundle["manifest"],
        execution_receipt=bundle["execution_receipt"],
        raw_provenance_receipt=bundle["raw_provenance_receipt"],
        telemetry_envelope=bundle["telemetry_envelope"],
        source_actor_provenance=bundle["source_actor_provenance"],
        recording_provenance=bundle["recording_provenance"],
        expected_project_id=bundle["research_task"]["project_id"],
        expected_experiment_id=bundle["experiment_spec"]["experiment_id"],
        expected_execution_id=bundle["execution_receipt"]["execution_id"],
        expected_experiment_spec_digest=w5_val.canonical_contract_digest(bundle["experiment_spec"]),
        expected_protocol_digest=bundle["experiment_spec"]["protocol"]["protocol_digest"],
        expected_evidence_bundle_digest=w5_val.canonical_contract_digest(bundle["evidence_bundle"]),
        expected_execution_receipt_digest=critic_res.verified_s3_dag.execution_receipt_digest,
        expected_provenance_receipt_sha256=critic_res.verified_s3_dag.provenance_receipt_sha256,
        expected_telemetry_envelope_digest=critic_res.verified_s3_dag.telemetry_envelope_sha256,
        expected_input_digest=bundle["execution_receipt"]["input_digest"],
        expected_output_digest=bundle["execution_receipt"]["output_digest"],
        expected_finished_at=bundle["execution_receipt"]["finished_at"],
        expected_critic_policy_digest=critic.policy.digest(),
        expected_critic_code_revision=critic.critic_code_revision,
        expected_evaluator_config_digest=critic.evaluator_config_digest,
    )


def _verify_gate_decision(
    gate_res: Any,
    bundle: dict[str, Any],
    critic: IndependentCritic,
    critic_res: Any | None,
    s4_tb: Any,
    pinned_roots: Any,
    *,
    policy: VerificationGatePolicy | None = None,
    clock: Any = None,
    **overrides: Any,
) -> Any:
    verifier = VerificationDecisionVerifier(
        trust_bundle=s4_tb,
        pinned_trust_root_pubkeys=pinned_roots,
        policy=policy or VerificationGatePolicy(),
        expected_critic_policy_digest=critic.policy.digest(),
        expected_critic_code_revision=critic.critic_code_revision,
        expected_evaluator_config_digest=critic.evaluator_config_digest,
        clock=clock or (lambda: FIXED_VERIFY_TS),
    )
    kwargs: dict[str, Any] = {
        "decision_envelope": gate_res.decision_envelope,
        "verification_attestation": gate_res.verification_attestation,
        "research_task": bundle["research_task"],
        "hypothesis_set": bundle["hypothesis_set"],
        "evidence_bundle": bundle["evidence_bundle"],
        "experiment_spec": bundle["experiment_spec"],
        "manifest": bundle["manifest"],
        "execution_receipt": bundle["execution_receipt"],
        "raw_provenance_receipt": bundle["raw_provenance_receipt"],
        "telemetry_envelope": bundle["telemetry_envelope"],
        "source_actor_provenance": bundle["source_actor_provenance"],
        "recording_provenance": bundle["recording_provenance"],
        "critic_report": critic_res.critic_report if critic_res is not None else None,
        "critic_review_envelope": critic_res.critic_review_envelope if critic_res is not None else None,
        "expected_input_digest": bundle["execution_receipt"]["input_digest"],
        "expected_output_digest": bundle["execution_receipt"]["output_digest"],
        "input_artifacts": bundle["input_artifacts"],
        "output_artifacts": bundle["output_artifacts"],
    }
    kwargs.update(overrides)
    return verifier.verify(**kwargs)


class TestW5S4BVerificationGateAndAttestation(unittest.TestCase):
    """Covers S4-01, S4-03, S4-05..08, S4-11..15, S4-20, S4-21, and S4-26 (1 unique method per criterion)."""

    def test_s4_01_happy_path_verified_proposal_and_orchestrator_t08_guard(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle)
        gate = _make_gate(keys, s4_tb, pinned_roots, critic)

        gate_res = _run_gate(gate, bundle, critic_res)
        self.assertEqual(gate_res.decision_kind, "VERIFIED_PROPOSAL")
        self.assertEqual(gate_res.verdict, "VERIFIED")
        self.assertEqual(gate_res.epistemic_outcome, "VERIFIED")
        self.assertEqual(gate_res.critic_recommendation, "APPROVE_FOR_VERIFICATION")
        self.assertEqual(gate_res.proposed_transition, "T08_CRITIC_REVIEWED_TO_VERIFIED")
        self.assertFalse(gate_res.state_committed)
        self.assertIsNotNone(gate_res.verification_attestation)
        self.assertEqual(gate_res.rejection_reasons, ())
        self.assertEqual(gate_res.evidence_mode, "v1")
        self.assertFalse(gate_res.task_evidence_v2_checked)

        att = gate_res.verification_attestation
        assert att is not None
        self.assertEqual(att["contract"], "factory.w5.verification-attestation")
        self.assertEqual(att["verdict"], "VERIFIED")
        self.assertEqual(att["verifier_agent_id"], "W5-VERIFIER-1")
        self.assertEqual(att["verifier_key_id"], keys["verifier"]["kid"])
        self.assertTrue(att["revocation_check"]["external_pin_verified"])
        self.assertFalse(att["revocation_check"]["key_revoked"])
        self.assertEqual(att["max_age_seconds"], gate.policy.max_attestation_age_s)

        verified = _verify_gate_decision(gate_res, bundle, critic, critic_res, s4_tb, pinned_roots)
        self.assertEqual(verified.verdict, "VERIFIED")
        self.assertEqual(verified.decision_kind, "VERIFIED_PROPOSAL")
        self.assertEqual(verified.proposed_transition, "T08_CRITIC_REVIEWED_TO_VERIFIED")
        self.assertFalse(verified.state_committed)

    def test_s4_03_verifier_identity_collisions_with_all_roles_fail_closed(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)

        for label, bundle_kwargs in (
            ("executor_case_alias", {"executor_id": "w5-verifier-1"}),
            ("planner_author", {"created_by": "W5-VERIFIER-1"}),
            ("source_actor_case_alias", {"source_actor_id": "w5-verifier-1"}),
            ("recording_actor", {"recording_actor_id": "W5-VERIFIER-1"}),
            ("source_id", {"source_id": "W5-VERIFIER-1"}),
        ):
            bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb, **bundle_kwargs)
            critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle)
            gate = _make_gate(keys, s4_tb, pinned_roots, critic)
            res = _run_gate(gate, bundle, critic_res)
            self.assertEqual(res.decision_kind, "OPERATIONAL_VERIFICATION_REFUSAL", label)
            self.assertEqual(res.verdict, "REFUSED", label)
            self.assertIsNone(res.verification_attestation, label)
            self.assertTrue(any("verifier_identity_collision" in r for r in res.rejection_reasons), label)

        bundle_ok = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        critic_ok, critic_res_ok = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle_ok)
        gate_ok = _make_gate(keys, s4_tb, pinned_roots, critic_ok)
        res_extra = _run_gate(
            gate_ok, bundle_ok, critic_res_ok, extra_upstream_participant_ids=("w5-verifier-1",)
        )
        self.assertEqual(res_extra.decision_kind, "OPERATIONAL_VERIFICATION_REFUSAL")
        self.assertIsNone(res_extra.verification_attestation)

        with self.assertRaisesRegex(PermissionError, "cross_role_agent_collision"):
            _make_s4_trust_bundle(
                keys,
                s3_tb,
                pinned_verifier_pubkeys={"w5-critic-1": {keys["verifier"]["kid"]: keys["verifier"]["pub"]}},
            )

    def test_s4_05_unpinned_key_and_forged_root_trust_anchor_refused(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle)

        # Unpinned Verifier key -> Outcome 3B PermissionError (ZERO signed artifacts!)
        rogue_priv, _ = generate_ed25519_keypair()
        keys_rogue = dict(keys)
        keys_rogue["rogue"] = {"priv": rogue_priv, "pub": "", "kid": ""}
        gate_unpinned = _make_gate(keys_rogue, s4_tb, pinned_roots, critic, verifier_key_slot="rogue")
        with self.assertRaisesRegex(PermissionError, "unpinned_verifier_key"):
            _run_gate(gate_unpinned, bundle, critic_res)

        # Wrong pinned trust root -> TRUST_ANCHOR_UNAUTHENTICATED (ZERO signed artifacts!)
        _, other_root_pub = generate_ed25519_keypair()
        wrong_roots = {"W5-TRUST-ROOT-1": {derive_key_id(other_root_pub): other_root_pub}}
        gate_bad_root = _make_gate(keys, s4_tb, wrong_roots, critic)
        with self.assertRaisesRegex(PermissionError, "TRUST_ANCHOR_UNAUTHENTICATED"):
            _run_gate(gate_bad_root, bundle, critic_res)

    def test_s4_06_revoked_verifier_key_attestation_and_watermark_rollback_refused(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle)

        # Revoked Verifier key_id & pubkey -> Outcome 3B
        s4_tb_rev_kid, roots_rev = _make_s4_trust_bundle(
            keys, s3_tb, revoked_verifier_key_ids=frozenset({keys["verifier"]["kid"]})
        )
        with self.assertRaisesRegex(PermissionError, "verifier_key_revoked"):
            _run_gate(_make_gate(keys, s4_tb_rev_kid, roots_rev, critic), bundle, critic_res)

        s4_tb_rev_pub, roots_rev2 = _make_s4_trust_bundle(
            keys, s3_tb, revoked_verifier_pubkeys=frozenset({keys["verifier"]["pub"]})
        )
        with self.assertRaisesRegex(PermissionError, "verifier_key_revoked"):
            _run_gate(_make_gate(keys, s4_tb_rev_pub, roots_rev2, critic), bundle, critic_res)

        # Rolled-back trust_bundle_epoch / revocation_snapshot_seq -> Outcome 3B
        with self.assertRaisesRegex(PermissionError, "TRUST_BUNDLE_ROLLBACK_DETECTED"):
            _run_gate(_make_gate(keys, s4_tb, pinned_roots, critic, min_bundle_epoch=2), bundle, critic_res)
        with self.assertRaisesRegex(PermissionError, "TRUST_BUNDLE_ROLLBACK_DETECTED"):
            _run_gate(_make_gate(keys, s4_tb, pinned_roots, critic, min_revocation_seq=2), bundle, critic_res)

        # Revoked attestation_id -> rejected both pre-sign at Gate and at VerificationDecisionVerifier
        ok_res = _run_gate(_make_gate(keys, s4_tb, pinned_roots, critic), bundle, critic_res)
        assert ok_res.verification_attestation is not None
        att_id = ok_res.verification_attestation["attestation_id"]
        s4_tb_rev_att, roots_rev_att = _make_s4_trust_bundle(
            keys, s3_tb, revoked_attestation_ids=frozenset({att_id})
        )
        with self.assertRaisesRegex(PermissionError, "attestation_revoked"):
            _run_gate(_make_gate(keys, s4_tb_rev_att, roots_rev_att, critic), bundle, critic_res)
        with self.assertRaisesRegex(PermissionError, "attestation_revoked"):
            _verify_gate_decision(ok_res, bundle, critic, critic_res, s4_tb_rev_att, roots_rev_att)

    def test_s4_07_expired_stale_and_presign_expiring_trust_bundle_refused(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle)

        # Expired W5S4TrustBundle -> Outcome 3B PermissionError (ZERO signed artifacts)
        gate_expired = _make_gate(keys, s4_tb, pinned_roots, critic, clock=lambda: "2026-12-25T20:00:00Z")
        with self.assertRaisesRegex(PermissionError, "TRUST_ANCHOR_STALE_OR_UNAVAILABLE"):
            _run_gate(gate_expired, bundle, critic_res)

        # Pre-sign expiration between Step 0 (valid) and Step 7 pre-sign check (expired) -> Outcome 3B!
        tick_seq = iter([FIXED_VERIFY_TS, "2026-12-25T20:00:00Z"])
        gate_presign_exp = _make_gate(keys, s4_tb, pinned_roots, critic, clock=lambda: next(tick_seq))
        with self.assertRaisesRegex(PermissionError, "TRUST_ANCHOR_STALE_OR_UNAVAILABLE"):
            _run_gate(gate_presign_exp, bundle, critic_res)

    def test_s4_08_exclusive_trusted_clock_no_override_regression_outage_and_prod_guard(self) -> None:
        for fn in (
            IndependentVerificationGate.verify_reviewed_execution,
            VerificationDecisionVerifier.verify,
            verify_verification_decision,
            verify_verification_attestation,
        ):
            params = inspect.signature(fn).parameters
            for forbidden in (
                "reference_time",
                "verified_at",
                "decided_at",
                "trusted_clock_dt",
                "max_future_skew_s",
                "max_cross_domain_clock_skew_s",
            ):
                self.assertNotIn(forbidden, params, f"{fn.__qualname__} exposed forbidden {forbidden!r}")

        with self.assertRaisesRegex(PermissionError, "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE"):
            VerificationGatePolicy(trust_tier="isolated_privileged_service")
        with self.assertRaisesRegex(PermissionError, "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE"):
            VerificationGatePolicy(external_anti_rollback=True)

        pol = VerificationGatePolicy()
        with self.assertRaises(AttributeError):
            pol.evidence_mode = "v2"  # type: ignore[misc]

        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle)

        reg_ticks = iter(["2026-12-25T10:27:10Z", "2026-12-25T10:27:05Z"])
        with self.assertRaisesRegex(PermissionError, "clock_regression"):
            _run_gate(_make_gate(keys, s4_tb, pinned_roots, critic, clock=lambda: next(reg_ticks)), bundle, critic_res)

        def _dead_clock() -> str:
            raise OSError("rtc failure")

        with self.assertRaisesRegex(RuntimeError, "trusted_clock_unavailable"):
            _run_gate(_make_gate(keys, s4_tb, pinned_roots, critic, clock=_dead_clock), bundle, critic_res)

        ok_res = _run_gate(_make_gate(keys, s4_tb, pinned_roots, critic), bundle, critic_res)
        v_ticks = iter(["2026-12-25T10:27:10Z", "2026-12-25T10:27:00Z"])
        verifier = VerificationDecisionVerifier(
            trust_bundle=s4_tb,
            pinned_trust_root_pubkeys=pinned_roots,
            policy=VerificationGatePolicy(),
            expected_critic_policy_digest=critic.policy.digest(),
            expected_critic_code_revision=critic.critic_code_revision,
            expected_evaluator_config_digest=critic.evaluator_config_digest,
            clock=lambda: next(v_ticks),
        )
        v_kwargs = {
            "decision_envelope": ok_res.decision_envelope,
            "verification_attestation": ok_res.verification_attestation,
            "research_task": bundle["research_task"],
            "hypothesis_set": bundle["hypothesis_set"],
            "evidence_bundle": bundle["evidence_bundle"],
            "experiment_spec": bundle["experiment_spec"],
            "manifest": bundle["manifest"],
            "execution_receipt": bundle["execution_receipt"],
            "raw_provenance_receipt": bundle["raw_provenance_receipt"],
            "telemetry_envelope": bundle["telemetry_envelope"],
            "source_actor_provenance": bundle["source_actor_provenance"],
            "recording_provenance": bundle["recording_provenance"],
            "critic_report": critic_res.critic_report,
            "critic_review_envelope": critic_res.critic_review_envelope,
            "expected_input_digest": bundle["execution_receipt"]["input_digest"],
            "expected_output_digest": bundle["execution_receipt"]["output_digest"],
            "input_artifacts": bundle["input_artifacts"],
            "output_artifacts": bundle["output_artifacts"],
        }
        verifier.verify(**v_kwargs)
        with self.assertRaisesRegex(PermissionError, "clock_regression"):
            verifier.verify(**v_kwargs)

    def test_s4_11_single_field_mutation_on_attestation_and_decision_envelope(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle)
        ok_res = _run_gate(_make_gate(keys, s4_tb, pinned_roots, critic), bundle, critic_res)
        assert ok_res.verification_attestation is not None

        for field, bad_val in (
            ("subject_digest", "0" * 64),
            ("evidence_digest", "0" * 64),
            ("verdict", "REJECTED"),
            ("verified_at", "2026-12-25T10:27:01Z"),
            ("signature", "f" * 128),
        ):
            mut_att = dict(_unfreeze_for_json(ok_res.verification_attestation))
            mut_att[field] = bad_val
            with self.assertRaises(PermissionError, msg=f"attestation mutation on {field} must fail"):
                _verify_gate_decision(
                    ok_res, bundle, critic, critic_res, s4_tb, pinned_roots, verification_attestation=mut_att
                )

        mut_env = dict(_unfreeze_for_json(ok_res.decision_envelope))
        mut_env["envelope_id"] = "VDE-TAMPERED-1234"
        with self.assertRaisesRegex(PermissionError, "invalid_verifier_signature"):
            _verify_gate_decision(
                ok_res, bundle, critic, critic_res, s4_tb, pinned_roots, decision_envelope=mut_env
            )

    def test_s4_12_critic_report_bound_to_mismatched_execution_refused(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb, seed=42)
        other_bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb, seed=99)
        critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle)
        gate = _make_gate(keys, s4_tb, pinned_roots, critic)

        mismatch_res = _run_gate(gate, other_bundle, critic_res)
        self.assertEqual(mismatch_res.decision_kind, "OPERATIONAL_VERIFICATION_REFUSAL")
        self.assertEqual(mismatch_res.verdict, "REFUSED")
        self.assertIsNone(mismatch_res.verification_attestation)
        verified_refusal = _verify_gate_decision(
            mismatch_res, other_bundle, critic, critic_res, s4_tb, pinned_roots
        )
        self.assertEqual(verified_refusal.decision_kind, "OPERATIONAL_VERIFICATION_REFUSAL")
        self.assertIsNone(verified_refusal.verification_attestation)

    def test_s4_13_tampered_s3_dag_or_artifact_bytes_refused_without_attestation(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle)
        gate = _make_gate(keys, s4_tb, pinned_roots, critic)

        tampered_b = copy.deepcopy(bundle)
        tampered_b["output_artifacts"] = {"experiment_metrics_output.json": b'{"tampered": 1}'}
        tampered_res = _run_gate(gate, tampered_b, critic_res)
        self.assertEqual(tampered_res.decision_kind, "OPERATIONAL_VERIFICATION_REFUSAL")
        self.assertEqual(tampered_res.verdict, "REFUSED")
        self.assertEqual(tampered_res.epistemic_outcome, "UNINTERPRETABLE_OPERATIONAL_REFUSAL")
        self.assertIsNone(tampered_res.verification_attestation)

    def test_s4_14_causal_timestamp_expiry_and_optional_max_age_seconds(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle)

        # Causal violation: Gate clock precedes critic.reviewed_at -> OPERATIONAL_VERIFICATION_REFUSAL
        early_gate = _make_gate(keys, s4_tb, pinned_roots, critic, clock=lambda: "2026-12-25T10:25:30Z")
        early_res = _run_gate(early_gate, bundle, critic_res)
        self.assertEqual(early_res.decision_kind, "OPERATIONAL_VERIFICATION_REFUSAL")
        self.assertIsNone(early_res.verification_attestation)

        # Expired present max_age_seconds -> PermissionError("attestation_expired")
        short_pol = VerificationGatePolicy(max_attestation_age_s=60.0)
        short_res = _run_gate(_make_gate(keys, s4_tb, pinned_roots, critic, policy=short_pol), bundle, critic_res)
        with self.assertRaisesRegex(PermissionError, "attestation_expired"):
            _verify_gate_decision(
                short_res, bundle, critic, critic_res, s4_tb, pinned_roots,
                policy=short_pol, clock=lambda: "2026-12-25T10:30:00Z",
            )

        # Schema-valid VerificationAttestation v1 OMITTING optional max_age_seconds
        ok_res = _run_gate(_make_gate(keys, s4_tb, pinned_roots, critic), bundle, critic_res)
        assert ok_res.verification_attestation is not None
        unsigned_no_age = {
            k: v for k, v in _unfreeze_for_json(ok_res.verification_attestation).items()
            if k not in {"signature", "max_age_seconds"}
        }
        att_no_age = dict(unsigned_no_age)
        att_no_age["signature"] = _ed25519_sign_payload(
            keys["verifier"]["priv"],
            _domain_signing_bytes(DOMAIN_VERIFICATION_ATTESTATION_V1, unsigned_no_age),
        )
        ver_id, ver_kid, _ = w5_vg_mod._verify_attestation_at(
            verification_attestation=att_no_age,
            trust_bundle=s4_tb,
            policy=short_pol,
            expected_project_id=bundle["research_task"]["project_id"],
            expected_subject_digest=att_no_age["subject_digest"],
            expected_evidence_digest=att_no_age["evidence_digest"],
            expected_provenance_receipt_sha256=att_no_age["provenance_receipt_sha256"],
            expected_reviewed_at=critic_res.critic_report["reviewed_at"],
            trusted_clock_dt=datetime(2026, 12, 25, 10, 27, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(ver_id, "W5-VERIFIER-1")
        self.assertEqual(ver_kid, keys["verifier"]["kid"])
        with self.assertRaisesRegex(PermissionError, "attestation_expired"):
            w5_vg_mod._verify_attestation_at(
                verification_attestation=att_no_age,
                trust_bundle=s4_tb,
                policy=short_pol,
                expected_project_id=bundle["research_task"]["project_id"],
                expected_subject_digest=att_no_age["subject_digest"],
                expected_evidence_digest=att_no_age["evidence_digest"],
                expected_provenance_receipt_sha256=att_no_age["provenance_receipt_sha256"],
                expected_reviewed_at=critic_res.critic_report["reviewed_at"],
                trusted_clock_dt=datetime(2026, 12, 25, 10, 29, 0, tzinfo=timezone.utc),
            )

    def test_s4_15_verified_attestation_mandatory_provenance_and_pin_invariants(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle)
        ok_res = _run_gate(_make_gate(keys, s4_tb, pinned_roots, critic), bundle, critic_res)
        assert ok_res.verification_attestation is not None

        for mutate_fn in (
            lambda d: d.pop("provenance_receipt_sha256", None),
            lambda d: d["revocation_check"].__setitem__("external_pin_verified", False),
            lambda d: d["revocation_check"].__setitem__("key_revoked", True),
        ):
            bad_u = copy.deepcopy(
                {k: v for k, v in _unfreeze_for_json(ok_res.verification_attestation).items() if k != "signature"}
            )
            mutate_fn(bad_u)
            bad_u["signature"] = _ed25519_sign_payload(
                keys["verifier"]["priv"],
                _domain_signing_bytes(DOMAIN_VERIFICATION_ATTESTATION_V1, bad_u),
            )
            with self.assertRaises(PermissionError):
                w5_vg_mod._verify_attestation_at(
                    verification_attestation=bad_u,
                    trust_bundle=s4_tb,
                    policy=VerificationGatePolicy(),
                    expected_project_id=bundle["research_task"]["project_id"],
                    expected_subject_digest=ok_res.verification_attestation["subject_digest"],
                    expected_evidence_digest=ok_res.verification_attestation["evidence_digest"],
                    expected_provenance_receipt_sha256=ok_res.verification_attestation["provenance_receipt_sha256"],
                    expected_reviewed_at=critic_res.critic_report["reviewed_at"],
                    trusted_clock_dt=datetime(2026, 12, 25, 10, 27, 10, tzinfo=timezone.utc),
                )

    def test_s4_20_ood_and_unsupported_domain_abstain_never_verified(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        ood_out = {
            "contract": "factory.w5.experiment-metrics-output",
            "contract_version": 1,
            "metrics": [{"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": 0.92}],
            "control_observations": [
                {"control_id": "CTRL-NEG-1", "metric_id": "MET-F1", "unit": "ratio", "observed_value": 0.45}
            ],
            "holdout_count": 4,
            "split_leakage_detected": False,
            "out_of_distribution": True,
            "observed_domains": ["biological"],
            "causal_claim_type": "interventional",
            "claimed_epistemic_status": "inferred",
        }
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb, metrics_output_obj=ood_out)
        critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle, critic_report_id="CRIT-S4B-OOD")
        self.assertEqual(critic_res.critic_report["recommendation"], "ABSTAIN")
        self.assertEqual(critic_res.critic_review_envelope["check_results"]["CRITIC_CHK_06_OOD_SUPPORT"], "ABSTAIN")

        gate = _make_gate(keys, s4_tb, pinned_roots, critic)
        g_res = _run_gate(gate, bundle, critic_res)
        self.assertEqual(g_res.decision_kind, "NON_VERIFICATION_AUDIT")
        self.assertEqual(g_res.verdict, "REJECTED")
        self.assertEqual(g_res.epistemic_outcome, "SCIENTIFIC_ABSTAIN")
        self.assertEqual(g_res.critic_recommendation, "ABSTAIN")
        self.assertEqual(g_res.proposed_transition, "NONE_ORCHESTRATOR_T09_VIA_CRITIC_REPORT")
        self.assertFalse(g_res.state_committed)

    def test_s4_21_incomplete_critic_checks_and_inconsistent_envelope_rejected_by_gate(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle)
        gate = _make_gate(keys, s4_tb, pinned_roots, critic)

        # Re-sign a tampered CriticReviewEnvelope with only 6/7 checks_executed (even with genuine Critic key!)
        partial_unsigned = {
            k: v for k, v in _unfreeze_for_json(critic_res.critic_review_envelope).items() if k != "signature"
        }
        partial_unsigned["checks_executed"] = list(partial_unsigned["checks_executed"])[:6]
        partial_env = dict(partial_unsigned)
        partial_env["signature"] = _ed25519_sign_payload(
            keys["critic"]["priv"],
            _domain_signing_bytes(DOMAIN_CRITIC_REVIEW_ENVELOPE_V1, partial_unsigned),
        )
        res_partial = _run_gate(gate, bundle, critic_res, critic_review_envelope=partial_env)
        self.assertEqual(res_partial.decision_kind, "OPERATIONAL_VERIFICATION_REFUSAL")
        self.assertEqual(res_partial.verdict, "REFUSED")
        self.assertIsNone(res_partial.verification_attestation)

        # Re-sign an envelope claiming APPROVE_FOR_VERIFICATION while check_results contains a FAIL
        inconsistent_u = {
            k: v for k, v in _unfreeze_for_json(critic_res.critic_review_envelope).items() if k != "signature"
        }
        inconsistent_u["check_results"] = dict(inconsistent_u["check_results"])
        inconsistent_u["check_results"]["CRITIC_CHK_04_CONTROLS"] = "FAIL"
        inconsistent_u["failed_check_ids"] = ["CRITIC_CHK_04_CONTROLS"]
        inconsistent_env = dict(inconsistent_u)
        inconsistent_env["signature"] = _ed25519_sign_payload(
            keys["critic"]["priv"],
            _domain_signing_bytes(DOMAIN_CRITIC_REVIEW_ENVELOPE_V1, inconsistent_u),
        )
        res_incons = _run_gate(gate, bundle, critic_res, critic_review_envelope=inconsistent_env)
        self.assertEqual(res_incons.decision_kind, "OPERATIONAL_VERIFICATION_REFUSAL")
        self.assertIsNone(res_incons.verification_attestation)

    def test_s4_26_opt_in_task_evidence_v2_gate_and_zero_fallback_to_v1(self) -> None:
        # P1-2: Confirm `expected_v2_commit_sha` override is completely absent from all public Gate/Verifier APIs
        for fn in (
            IndependentVerificationGate.verify_reviewed_execution,
            VerificationDecisionVerifier.verify,
            verify_verification_decision,
        ):
            self.assertNotIn("expected_v2_commit_sha", inspect.signature(fn).parameters)

        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb)
        critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle)

        # Default v1 policy remains completely offline & passes with task_evidence_v2_context=None
        v1_res = _run_gate(_make_gate(keys, s4_tb, pinned_roots, critic), bundle, critic_res, task_evidence_v2_context=None)
        self.assertEqual(v1_res.verdict, "VERIFIED")
        self.assertEqual(v1_res.evidence_mode, "v1")
        self.assertFalse(v1_res.task_evidence_v2_checked)

        # Opt-in v2 policy
        v2_pol = VerificationGatePolicy(
            evidence_mode="v2",
            expected_v2_repository="sokfrut-tech/Universal-AI-Factory",
            expected_v2_source_workflow=".github/workflows/factory-core-tests.yml",
            expected_v2_source_job="core-tests",
            max_v2_context_age_seconds=3600.0,
        )
        v2_gate = _make_gate(keys, s4_tb, pinned_roots, critic, policy=v2_pol)
        commit_sha = bundle["manifest"]["tool_code_revision"]

        valid_v2 = sign_task_evidence_v2_context(
            repository="sokfrut-tech/Universal-AI-Factory",
            commit_sha=commit_sha,
            observer_run_id=51841561588,
            source_run_id=51841229129,
            source_workflow=".github/workflows/factory-core-tests.yml",
            source_job_name="core-tests",
            source_job_id=99001122,
            verdict="PASS",
            observed_at="2026-12-25T10:20:00Z",
            context_payload_sha256=_sha(b"v2-payload"),
            context_job_logs_sha256=_sha(b"v2-logs"),
            issuer_agent_id="W5-PROV-ISSUER-1",
            issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
        )
        v2_ok = _run_gate(v2_gate, bundle, critic_res, task_evidence_v2_context=valid_v2)
        self.assertEqual(v2_ok.decision_kind, "VERIFIED_PROPOSAL")
        self.assertEqual(v2_ok.verdict, "VERIFIED")
        self.assertEqual(v2_ok.evidence_mode, "v2")
        self.assertTrue(v2_ok.task_evidence_v2_checked)
        self.assertIsNotNone(v2_ok.task_evidence_v2_context_digest)
        v2_verified = _verify_gate_decision(
            v2_ok, bundle, critic, critic_res, s4_tb, pinned_roots, policy=v2_pol, task_evidence_v2_context=valid_v2
        )
        self.assertTrue(v2_verified.task_evidence_v2_checked)

        # P1-1: Manually constructed TrustedTaskEvidenceV2 AND arbitrary duck-typed object MUST BOTH fail closed!
        from factory_runner.task_evidence_v2_coordinator import TrustedTaskEvidenceV2
        from factory_runner.task_ledger import VerificationContext, VerificationContextV2

        forged_dataclass = TrustedTaskEvidenceV2(
            verification_context=VerificationContextV2(
                task_context=VerificationContext(
                    project_id="UNIVERSAL_AI_FACTORY",
                    repository="sokfrut-tech/Universal-AI-Factory",
                    base_commit="0" * 40,
                    tested_commit=commit_sha,
                    profile_id="factory-core",
                    required_check_ids=frozenset({"core-tests"}),
                    allowed_evidence_hosts=frozenset({"github.com"}),
                ),
                expected_independent_verification={"verdict": "PASS"},
            ),
            independent_verification={
                "verdict": "PASS",
                "passed": True,
                "source_workflow": ".github/workflows/factory-core-tests.yml",
                "source_job": "core-tests",
                "observed_at": "2026-12-25T10:20:00Z",
            },
            observer_run_id=51841561588,
            source_run_id=51841229129,
            context_job_id=99001122,
            context_job_logs_sha256=_sha(b"forged-logs"),
            context_payload_sha256=_sha(b"forged-payload"),
        )
        duck_typed_fake = types.SimpleNamespace(
            verification_context=forged_dataclass.verification_context,
            independent_verification=forged_dataclass.independent_verification,
            observer_run_id=1,
            source_run_id=2,
            context_job_id=3,
            context_job_logs_sha256=_sha(b"duck-logs"),
            context_payload_sha256=_sha(b"duck-payload"),
        )

        # P1-2: Validly signed v2 context for commit X != manifest.tool_code_revision (commit Y) -> REFUSED!
        wrong_commit_sha = "b" * 40 if commit_sha != "b" * 40 else "c" * 40
        wrong_commit_v2 = sign_task_evidence_v2_context(
            repository="sokfrut-tech/Universal-AI-Factory",
            commit_sha=wrong_commit_sha,
            observer_run_id=51841561588,
            source_run_id=51841229129,
            source_workflow=".github/workflows/factory-core-tests.yml",
            source_job_name="core-tests",
            source_job_id=99001122,
            verdict="PASS",
            observed_at="2026-12-25T10:20:00Z",
            context_payload_sha256=_sha(b"v2-payload"),
            context_job_logs_sha256=_sha(b"v2-logs"),
            issuer_agent_id="W5-PROV-ISSUER-1",
            issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
        )
        stale_v2 = sign_task_evidence_v2_context(
            repository="sokfrut-tech/Universal-AI-Factory",
            commit_sha=commit_sha,
            observer_run_id=51841561588,
            source_run_id=51841229129,
            source_workflow=".github/workflows/factory-core-tests.yml",
            source_job_name="core-tests",
            source_job_id=99001122,
            verdict="PASS",
            observed_at="2026-12-25T08:00:00Z",
            context_payload_sha256=_sha(b"v2-payload"),
            context_job_logs_sha256=_sha(b"v2-logs"),
            issuer_agent_id="W5-PROV-ISSUER-1",
            issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
        )
        wrong_job_v2 = sign_task_evidence_v2_context(
            repository="sokfrut-tech/Universal-AI-Factory",
            commit_sha=commit_sha,
            observer_run_id=51841561588,
            source_run_id=51841229129,
            source_workflow=".github/workflows/factory-core-tests.yml",
            source_job_name="untrusted-job",
            source_job_id=99001122,
            verdict="PASS",
            observed_at="2026-12-25T10:20:00Z",
            context_payload_sha256=_sha(b"v2-payload"),
            context_job_logs_sha256=_sha(b"v2-logs"),
            issuer_agent_id="W5-PROV-ISSUER-1",
            issuer_private_key_seed_hex=keys["provenance_issuer"]["priv"],
        )
        forged_sig_v2 = dict(valid_v2)
        forged_sig_v2["signature"] = "0" * 128

        for label, bad_ctx, expected_substr in (
            ("missing", None, "task_evidence_v2_missing"),
            ("forged_dataclass", forged_dataclass, "task_evidence_v2_unauthenticated_object_rejected"),
            ("duck_typed_fake", duck_typed_fake, "task_evidence_v2_unauthenticated_object_rejected"),
            ("wrong_commit", wrong_commit_v2, "task_evidence_v2_commit_mismatch"),
            ("stale", stale_v2, "task_evidence_v2_stale"),
            ("wrong_job", wrong_job_v2, "task_evidence_v2_job_mismatch"),
            ("forged_sig", forged_sig_v2, "task_evidence_v2_invalid_signature"),
        ):
            ref = _run_gate(v2_gate, bundle, critic_res, task_evidence_v2_context=bad_ctx)
            self.assertEqual(ref.decision_kind, "OPERATIONAL_VERIFICATION_REFUSAL", label)
            self.assertEqual(ref.verdict, "REFUSED", label)
            self.assertEqual(ref.evidence_mode, "v2", label)
            self.assertTrue(ref.task_evidence_v2_checked, label)
            self.assertIsNone(ref.verification_attestation, label)
            self.assertTrue(any(expected_substr in r for r in ref.rejection_reasons), f"{label}: {ref.rejection_reasons}")


class TestW5S4BReviewLedgerIsolationAndIdempotency(unittest.TestCase):
    """Covers S4-22, S4-23, S4-24, S4-25, and S4-27 (1 unique method per criterion)."""

    def test_s4_22_executed_to_verified_bypass_blocked_at_gate_and_ledger(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        b_ok = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb, seed=10)
        critic_ok, critic_res_ok = _make_critic_and_review(keys, s4_tb, pinned_roots, b_ok)

        with tempfile.TemporaryDirectory() as tmpdir:
            ledger = W5S4ReviewLedgerStore(Path(tmpdir) / "s4_22.sqlite3")
            gate = _make_gate(keys, s4_tb, pinned_roots, critic_ok, ledger_store=ledger)

            # Gate refuses EXECUTED -> VERIFIED when CriticReport is missing
            bypass_res = _run_gate(gate, b_ok, None)
            self.assertEqual(bypass_res.decision_kind, "OPERATIONAL_VERIFICATION_REFUSAL")
            self.assertEqual(bypass_res.verdict, "REFUSED")
            self.assertIsNone(bypass_res.verification_attestation)

            # Ledger T08 refuses even a valid VERIFIED proposal when T07 CRITIC_REVIEWED was never recorded!
            ver_res = _run_gate(gate, b_ok, critic_res_ok)
            verified_dec = _verify_gate_decision(ver_res, b_ok, critic_ok, critic_res_ok, s4_tb, pinned_roots)
            with self.assertRaisesRegex(PermissionError, "forbidden_transition_executed_to_verified"):
                ledger.record_t08_verified(
                    verified_decision=verified_dec,
                    research_task_id=b_ok["research_task"]["task_id"],
                    recorded_at=FIXED_VERIFY_TS,
                )

    def test_s4_23_non_approving_critic_non_verification_audit_and_t09_epistemic_preservation(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)

        non_approve_cases = (
            (
                "REJECT",
                "SCIENTIFIC_REJECT",
                {
                    "contract": "factory.w5.experiment-metrics-output",
                    "contract_version": 1,
                    "metrics": [{"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": 0.65}],
                    "control_observations": [
                        {"control_id": "CTRL-NEG-1", "metric_id": "MET-F1", "unit": "ratio", "observed_value": 0.40}
                    ],
                    "holdout_count": 4,
                    "split_leakage_detected": False,
                    "out_of_distribution": False,
                    "observed_domains": ["technological"],
                    "causal_claim_type": "interventional",
                    "claimed_epistemic_status": "inferred",
                },
                21,
            ),
            (
                "CHALLENGE",
                "SCIENTIFIC_CHALLENGE",
                {
                    "contract": "factory.w5.experiment-metrics-output",
                    "contract_version": 1,
                    "metrics": [{"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": 0.85}],
                    "control_observations": [
                        {"control_id": "CTRL-NEG-1", "metric_id": "MET-F1", "unit": "ratio", "observed_value": 0.84}
                    ],
                    "holdout_count": 4,
                    "split_leakage_detected": False,
                    "out_of_distribution": False,
                    "observed_domains": ["technological"],
                    "causal_claim_type": "interventional",
                    "claimed_epistemic_status": "inferred",
                },
                22,
            ),
            (
                "ABSTAIN",
                "SCIENTIFIC_ABSTAIN",
                {
                    "contract": "factory.w5.experiment-metrics-output",
                    "contract_version": 1,
                    "metrics": [{"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": 0.90}],
                    "control_observations": [
                        {"control_id": "CTRL-NEG-1", "metric_id": "MET-F1", "unit": "ratio", "observed_value": 0.50}
                    ],
                    "holdout_count": 4,
                    "split_leakage_detected": False,
                    "out_of_distribution": True,
                    "observed_domains": ["technological"],
                    "causal_claim_type": "interventional",
                    "claimed_epistemic_status": "inferred",
                },
                23,
            ),
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            for exp_rec, exp_epistemic, out_obj, seed_val in non_approve_cases:
                case_ledger = W5S4ReviewLedgerStore(Path(tmpdir) / f"s4_23_{exp_rec}.sqlite3")
                b_case = _build_synthetic_s3_execution_bundle(
                    keys=keys, s3_tb=s3_tb, metrics_output_obj=out_obj, seed=seed_val
                )
                c_case, c_res = _make_critic_and_review(
                    keys, s4_tb, pinned_roots, b_case, critic_report_id=f"CRIT-S4B-{exp_rec}"
                )
                self.assertEqual(c_res.critic_report["recommendation"], exp_rec)
                gate = _make_gate(keys, s4_tb, pinned_roots, c_case, ledger_store=case_ledger)
                g_res = _run_gate(gate, b_case, c_res)
                self.assertEqual(g_res.decision_kind, "NON_VERIFICATION_AUDIT")
                self.assertEqual(g_res.verdict, "REJECTED")
                self.assertEqual(g_res.critic_recommendation, exp_rec)
                self.assertEqual(g_res.epistemic_outcome, exp_epistemic)
                self.assertEqual(g_res.proposed_transition, "NONE_ORCHESTRATOR_T09_VIA_CRITIC_REPORT")
                self.assertFalse(g_res.state_committed)
                self.assertIsNotNone(g_res.verification_attestation)

                v_critic = _verify_critic_res(c_case, c_res, b_case, s4_tb, pinned_roots)
                v_audit = _verify_gate_decision(g_res, b_case, c_case, c_res, s4_tb, pinned_roots)
                case_ledger.record_t07_critic_reviewed(
                    verified_critic=v_critic,
                    research_task_id=b_case["research_task"]["task_id"],
                    critic_report=c_res.critic_report,
                    critic_review_envelope=c_res.critic_review_envelope,
                    recorded_at=FIXED_REVIEW_TS,
                )
                t09_rec = case_ledger.record_t09_rejected(
                    verified_critic=v_critic,
                    research_task_id=b_case["research_task"]["task_id"],
                    critic_report=c_res.critic_report,
                    critic_review_envelope=c_res.critic_review_envelope,
                    non_verification_audit=v_audit,
                    recorded_at=FIXED_VERIFY_TS,
                )
                self.assertEqual(t09_rec["state"], "REJECTED")
                self.assertEqual(t09_rec["required_contract"], "factory.w5.critic-report")
                self.assertEqual(t09_rec["critic_recommendation"], exp_rec)
                self.assertEqual(t09_rec["epistemic_outcome"], exp_epistemic)
                self.assertFalse(t09_rec["authoritative_upkb_written"])

                st = case_ledger.get_execution_state(b_case["execution_receipt"]["execution_id"])
                assert st is not None
                self.assertEqual(st["state"], "REJECTED")
                self.assertEqual(st["critic_recommendation"], exp_rec)
                self.assertEqual(st["epistemic_outcome"], exp_epistemic)

    def test_s4_24_terminal_rejected_to_verified_permanently_blocked(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)

        rej_out = {
            "contract": "factory.w5.experiment-metrics-output",
            "contract_version": 1,
            "metrics": [{"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "value": 0.65}],
            "control_observations": [
                {"control_id": "CTRL-NEG-1", "metric_id": "MET-F1", "unit": "ratio", "observed_value": 0.40}
            ],
            "holdout_count": 4,
            "split_leakage_detected": False,
            "out_of_distribution": False,
            "observed_domains": ["technological"],
            "causal_claim_type": "interventional",
            "claimed_epistemic_status": "inferred",
        }
        b_rej = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb, metrics_output_obj=rej_out, seed=24)
        c_rej, c_rej_res = _make_critic_and_review(keys, s4_tb, pinned_roots, b_rej, critic_report_id="CRIT-S4-24-REJ")
        v_rej_critic = _verify_critic_res(c_rej, c_rej_res, b_rej, s4_tb, pinned_roots)

        b_ok = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb, seed=25)
        c_ok, c_ok_res = _make_critic_and_review(keys, s4_tb, pinned_roots, b_ok, critic_report_id="CRIT-S4-24-OK")
        g_ok = _make_gate(keys, s4_tb, pinned_roots, c_ok)
        ver_dec = _verify_gate_decision(_run_gate(g_ok, b_ok, c_ok_res), b_ok, c_ok, c_ok_res, s4_tb, pinned_roots)

        with tempfile.TemporaryDirectory() as tmpdir:
            ledger = W5S4ReviewLedgerStore(Path(tmpdir) / "s4_24.sqlite3")
            ledger.record_t07_critic_reviewed(
                verified_critic=v_rej_critic,
                research_task_id=b_rej["research_task"]["task_id"],
                critic_report=c_rej_res.critic_report,
                critic_review_envelope=c_rej_res.critic_review_envelope,
                recorded_at=FIXED_REVIEW_TS,
            )
            ledger.record_t09_rejected(
                verified_critic=v_rej_critic,
                research_task_id=b_rej["research_task"]["task_id"],
                critic_report=c_rej_res.critic_report,
                critic_review_envelope=c_rej_res.critic_review_envelope,
                recorded_at=FIXED_VERIFY_TS,
            )
            retargeted = copy.copy(ver_dec)
            object.__setattr__(retargeted, "execution_id", b_rej["execution_receipt"]["execution_id"])
            object.__setattr__(retargeted, "research_task_id", b_rej["research_task"]["task_id"])
            with self.assertRaisesRegex(PermissionError, "forbidden_transition_rejected_to_verified"):
                ledger.record_t08_verified(
                    verified_decision=retargeted,
                    research_task_id=b_rej["research_task"]["task_id"],
                    recorded_at=FIXED_VERIFY_TS,
                )
            self.assertEqual(ledger.get_execution_state(b_rej["execution_receipt"]["execution_id"])["state"], "REJECTED")

    def test_s4_25_idempotency_conflict_multiprocess_race_and_crash_recovery(self) -> None:
        keys = _make_key_bundle()
        s3_tb = _make_s3_trust_bundle(keys)
        s4_tb, pinned_roots = _make_s4_trust_bundle(keys, s3_tb)
        bundle = _build_synthetic_s3_execution_bundle(keys=keys, s3_tb=s3_tb, seed=55)
        critic, critic_res = _make_critic_and_review(keys, s4_tb, pinned_roots, bundle)
        gate = _make_gate(keys, s4_tb, pinned_roots, critic)
        gate_res = _run_gate(gate, bundle, critic_res)

        v_critic = _verify_critic_res(critic, critic_res, bundle, s4_tb, pinned_roots)
        v_dec = _verify_gate_decision(gate_res, bundle, critic, critic_res, s4_tb, pinned_roots)

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "s4_idem.sqlite3"
            ledger = W5S4ReviewLedgerStore(db_path)

            t07_1 = ledger.record_t07_critic_reviewed(
                verified_critic=v_critic,
                research_task_id=bundle["research_task"]["task_id"],
                critic_report=critic_res.critic_report,
                critic_review_envelope=critic_res.critic_review_envelope,
                recorded_at=FIXED_REVIEW_TS,
            )
            t07_2 = ledger.record_t07_critic_reviewed(
                verified_critic=v_critic,
                research_task_id=bundle["research_task"]["task_id"],
                critic_report=critic_res.critic_report,
                critic_review_envelope=critic_res.critic_review_envelope,
                recorded_at=FIXED_REVIEW_TS,
            )
            self.assertFalse(t07_1["replayed"])
            self.assertTrue(t07_2["replayed"])
            self.assertEqual(len(ledger.list_critic_reviews()), 1)

            t08_1 = ledger.record_t08_verified(
                verified_decision=v_dec,
                research_task_id=bundle["research_task"]["task_id"],
                recorded_at=FIXED_VERIFY_TS,
            )
            t08_2 = ledger.record_t08_verified(
                verified_decision=v_dec,
                research_task_id=bundle["research_task"]["task_id"],
                recorded_at=FIXED_VERIFY_TS,
            )
            self.assertFalse(t08_1["replayed"])
            self.assertTrue(t08_2["replayed"])
            self.assertEqual(len(ledger.list_verification_decisions()), 1)

            conflict_dec = copy.copy(v_dec)
            object.__setattr__(conflict_dec, "decision_envelope_digest", "f" * 64)
            with self.assertRaisesRegex(PermissionError, "idempotency_conflict"):
                ledger.record_t08_verified(
                    verified_decision=conflict_dec,
                    research_task_id=bundle["research_task"]["task_id"],
                    recorded_at=FIXED_VERIFY_TS,
                    idempotency_key=t08_1["idempotency_key"],
                )

            self.assertEqual(
                ledger.advance_trust_watermarks(bundle_epoch=3, revocation_seq=5, updated_at=FIXED_VERIFY_TS), (3, 5)
            )
            ledger_reopened = W5S4ReviewLedgerStore(db_path)
            self.assertEqual(ledger_reopened.get_trust_watermarks(), (3, 5))
            with self.assertRaisesRegex(PermissionError, "TRUST_BUNDLE_ROLLBACK_DETECTED"):
                ledger_reopened.advance_trust_watermarks(bundle_epoch=2, revocation_seq=5, updated_at=FIXED_VERIFY_TS)

            env_json_path = Path(tmpdir) / "gate_env.json"
            env_json_path.write_text(
                json.dumps(_unfreeze_for_json(gate_res.decision_envelope), sort_keys=True),
                encoding="utf-8",
            )
            worker_code = (
                "import json, sys; from pathlib import Path; "
                "sys.path.insert(0, sys.argv[1]); "
                "from scientific_center import W5S4ReviewLedgerStore; "
                "store = W5S4ReviewLedgerStore(Path(sys.argv[2])); "
                "env = json.loads(Path(sys.argv[3]).read_text(encoding='utf-8')); "
                "res = store.record_gate_audit_envelope(decision_envelope=env, recorded_at='2026-12-25T10:27:00Z'); "
                "print(json.dumps(res))"
            )
            procs = [
                subprocess.Popen(
                    [sys.executable, "-B", "-c", worker_code, str(ROOT), str(db_path), str(env_json_path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for _ in range(4)
            ]
            results = []
            for p in procs:
                out, err = p.communicate(timeout=30)
                self.assertEqual(p.returncode, 0, f"multiprocess worker failed: {err}")
                results.append(json.loads(out.strip()))
            self.assertEqual(sum(1 for r in results if not r["replayed"]), 1)
            self.assertEqual(sum(1 for r in results if r["replayed"]), 3)
            self.assertEqual(len(ledger.list_verification_decisions()), 2)

            crash_code = (
                "import os, sqlite3, sys; "
                "conn = sqlite3.connect(sys.argv[1], isolation_level=None); "
                "conn.execute('BEGIN IMMEDIATE'); "
                "conn.execute(\"INSERT INTO w5_s4_idempotency_keys VALUES ('crashkey', 'T08', 'EX', 'aa', '{}', '2026-12-25T10:27:00Z')\"); "
                "os._exit(99)"
            )
            cproc = subprocess.run([sys.executable, "-B", "-c", crash_code, str(db_path)], check=False, timeout=20)
            self.assertEqual(cproc.returncode, 99)
            recovered = W5S4ReviewLedgerStore(db_path)
            self.assertEqual(len(recovered.list_verification_decisions()), 2)
            self.assertEqual(recovered.get_execution_state(bundle["execution_receipt"]["execution_id"])["state"], "VERIFIED")

    def test_s4_27_authoritative_upkb_db_symlinks_junctions_toctou_and_schema_tamper_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)

            # 1. Authoritative UPKB (0001-0006) SQLite DB rejected with ZERO bytes modified!
            upkb_db = tmp / "authoritative_upkb.sqlite3"
            conn = sqlite3.connect(str(upkb_db))
            conn.execute("CREATE TABLE projects (project_id TEXT PRIMARY KEY)")
            conn.execute("CREATE TABLE claims (claim_id TEXT PRIMARY KEY)")
            conn.execute("INSERT INTO projects VALUES ('UNIVERSAL_AI_FACTORY')")
            conn.commit()
            conn.close()
            before_bytes = upkb_db.read_bytes()
            before_sha = _sha(before_bytes)

            with self.assertRaisesRegex(PermissionError, "authoritative_upkb_database_rejected"):
                W5S4ReviewLedgerStore(upkb_db)
            self.assertEqual(upkb_db.read_bytes(), before_bytes)
            self.assertEqual(_sha(upkb_db.read_bytes()), before_sha)
            self.assertFalse(Path(f"{upkb_db}-wal").exists())
            self.assertFalse(Path(f"{upkb_db}-shm").exists())

            # 2. World Intelligence DB rejected with ZERO bytes modified!
            wi_db = tmp / "world_intelligence.sqlite3"
            conn2 = sqlite3.connect(str(wi_db))
            conn2.execute("CREATE TABLE world_assertions (assertion_id TEXT PRIMARY KEY)")
            conn2.commit()
            conn2.close()
            wi_before = wi_db.read_bytes()
            with self.assertRaisesRegex(PermissionError, "authoritative_upkb_database_rejected"):
                W5S4ReviewLedgerStore(wi_db)
            self.assertEqual(wi_db.read_bytes(), wi_before)

            # 3. P1-4: Pre-seeded DB with right table names but a no-op protective trigger, missing trigger,
            #    or altered table DDL MUST fail closed (`ledger_schema_or_trigger_tampered`) with 0 bytes modified!
            tampered_trg_db = tmp / "tampered_trigger.sqlite3"
            W5S4ReviewLedgerStore(tampered_trg_db)
            tc = sqlite3.connect(str(tampered_trg_db))
            tc.execute("DROP TRIGGER trg_w5_s4_exec_state_terminal_guard")
            tc.execute(
                "CREATE TRIGGER trg_w5_s4_exec_state_terminal_guard "
                "BEFORE UPDATE ON w5_s4_execution_states BEGIN SELECT 1; END"
            )
            tc.commit()
            tc.close()
            tampered_trg_bytes = tampered_trg_db.read_bytes()
            with self.assertRaisesRegex(PermissionError, "ledger_schema_or_trigger_tampered"):
                W5S4ReviewLedgerStore(tampered_trg_db)
            self.assertEqual(tampered_trg_db.read_bytes(), tampered_trg_bytes)

            missing_trg_db = tmp / "missing_trigger.sqlite3"
            W5S4ReviewLedgerStore(missing_trg_db)
            mc = sqlite3.connect(str(missing_trg_db))
            mc.execute("DROP TRIGGER trg_w5_s4_decisions_no_update")
            mc.commit()
            mc.close()
            with self.assertRaisesRegex(PermissionError, "ledger_schema_or_trigger_tampered"):
                W5S4ReviewLedgerStore(missing_trg_db)

            altered_tbl_db = tmp / "altered_table.sqlite3"
            ac = sqlite3.connect(str(altered_tbl_db))
            ac.execute("CREATE TABLE w5_s4_execution_states (execution_id TEXT PRIMARY KEY, state TEXT)")
            ac.commit()
            ac.close()
            with self.assertRaisesRegex(PermissionError, "ledger_schema_or_trigger_tampered"):
                W5S4ReviewLedgerStore(altered_tbl_db)

            # 4. P1-3: Adversarial A->B->A TOCTOU swap between pre-check and sqlite3.connect()!
            toctou_a = tmp / "toctou_a.sqlite3"
            toctou_b = tmp / "toctou_b.sqlite3"
            ledger_a = W5S4ReviewLedgerStore(toctou_a)
            W5S4ReviewLedgerStore(toctou_b)
            real_connect = sqlite3.connect

            if sys.platform == "win32":
                # On Windows, _connect_verified holds a non-FILE_SHARE_DELETE handle across sqlite3.connect(),
                # so the NTFS kernel physically blocks any A->B->A rename/replace attempt during connect!
                swap_blocked_by_os = False

                def _win_swap_attempt(*args: Any, **kwargs: Any) -> sqlite3.Connection:
                    nonlocal swap_blocked_by_os
                    try:
                        os.replace(toctou_b, toctou_a)
                    except PermissionError:
                        swap_blocked_by_os = True
                    return real_connect(*args, **kwargs)

                with mock.patch.object(w5_vg_mod.sqlite3, "connect", side_effect=_win_swap_attempt):
                    self.assertEqual(ledger_a.get_trust_watermarks(), (1, 1))
                self.assertTrue(swap_blocked_by_os, "Windows kernel non-delete-share handle must block A->B->A swap")
            else:
                # On Linux, simulate an A->B->A swap strictly around sqlite3.connect():
                # path points to B during connect(), then is restored to A BEFORE post-check!
                # Path-only post-check would be fooled, but /proc/self/fd inode verification catches B!
                stash = tmp / "toctou_stash.sqlite3"

                def _linux_aba_swap(*args: Any, **kwargs: Any) -> sqlite3.Connection:
                    os.rename(toctou_a, stash)
                    os.rename(toctou_b, toctou_a)
                    try:
                        conn_b = real_connect(*args, **kwargs)
                    finally:
                        os.rename(toctou_a, toctou_b)
                        os.rename(stash, toctou_a)
                    return conn_b

                with mock.patch.object(w5_vg_mod.sqlite3, "connect", side_effect=_linux_aba_swap):
                    with self.assertRaisesRegex(PermissionError, "toctou_opened_fd_identity_mismatch"):
                        ledger_a.get_trust_watermarks()

            # 5. Symlink / NTFS junction attacks on DB path, parent dir, AND -wal/-shm sidecars!
            if sys.platform == "win32":
                real_dir = tmp / "real_target_dir"
                real_dir.mkdir()
                (real_dir / "target.sqlite3").write_bytes(before_bytes)
                junc_dir = tmp / "junction_parent"
                mk = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(junc_dir), str(real_dir)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(mk.returncode, 0, f"mklink /J failed: {mk.stderr} {mk.stdout}")
                with self.assertRaisesRegex(PermissionError, "reparse_point_or_junction_rejected"):
                    W5S4ReviewLedgerStore(junc_dir / "ledger.sqlite3")
                with self.assertRaisesRegex(PermissionError, "reparse_point_or_junction_rejected"):
                    W5S4ReviewLedgerStore(junc_dir)

                wal_attack_db = tmp / "sidecar_attack.sqlite3"
                wal_junc = Path(f"{wal_attack_db}-wal")
                mk2 = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(wal_junc), str(real_dir)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(mk2.returncode, 0, f"mklink /J for -wal failed: {mk2.stderr}")
                with self.assertRaisesRegex(PermissionError, "reparse_point_or_junction_rejected"):
                    W5S4ReviewLedgerStore(wal_attack_db)
                self.assertEqual((real_dir / "target.sqlite3").read_bytes(), before_bytes)
            else:
                sym_db = tmp / "symlink_to_upkb.sqlite3"
                os.symlink(upkb_db, sym_db)
                with self.assertRaisesRegex(PermissionError, "symlink_rejected"):
                    W5S4ReviewLedgerStore(sym_db)
                self.assertEqual(upkb_db.read_bytes(), before_bytes)

                real_dir = tmp / "real_dir"
                real_dir.mkdir()
                sym_dir = tmp / "sym_parent_dir"
                os.symlink(real_dir, sym_dir)
                with self.assertRaisesRegex(PermissionError, "symlink_rejected"):
                    W5S4ReviewLedgerStore(sym_dir / "ledger.sqlite3")

                sidecar_db = tmp / "sidecar_sym.sqlite3"
                os.symlink(upkb_db, Path(f"{sidecar_db}-wal"))
                with self.assertRaisesRegex(PermissionError, "symlink_rejected"):
                    W5S4ReviewLedgerStore(sidecar_db)
                self.assertEqual(upkb_db.read_bytes(), before_bytes)

                sidecar_db2 = tmp / "sidecar_shm_sym.sqlite3"
                os.symlink(upkb_db, Path(f"{sidecar_db2}-shm"))
                with self.assertRaisesRegex(PermissionError, "symlink_rejected"):
                    W5S4ReviewLedgerStore(sidecar_db2)
                self.assertEqual(upkb_db.read_bytes(), before_bytes)


class TestW5S4BEndToEndSandboxAndConformance(unittest.TestCase):
    """Covers S4-28 live OS sandbox E2E (Linux bwrap & Windows AppContainer) and 28/28 unique-node conformance."""

    def test_s4_28_live_e2e_w5_s1_s2_s3_os_sandbox_into_critic_gate_and_ledger(self) -> None:
        keys = _make_key_bundle()
        now_utc = datetime.now(timezone.utc).replace(microsecond=0)
        live_task_ts = (now_utc - timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
        live_obs_ts = (now_utc - timedelta(minutes=8)).isoformat().replace("+00:00", "Z")
        live_asm_ts = (now_utc - timedelta(minutes=6)).isoformat().replace("+00:00", "Z")
        live_tb_iss = (now_utc - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
        live_tb_exp = (now_utc + timedelta(hours=2)).isoformat().replace("+00:00", "Z")
        live_rev_obs = (now_utc - timedelta(minutes=2)).isoformat().replace("+00:00", "Z")
        live_auth_iss = (now_utc - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
        live_auth_exp = (now_utc + timedelta(minutes=30)).isoformat().replace("+00:00", "Z")

        s3_tb = _make_s3_trust_bundle(
            keys,
            issued_at=live_tb_iss,
            expires_at=live_tb_exp,
            revocation_snapshot_observed_at=live_rev_obs,
        )
        s4_tb, pinned_roots = _make_s4_trust_bundle(
            keys,
            s3_tb,
            issued_at=live_tb_iss,
            expires_at=live_tb_exp,
            revocation_snapshot_observed_at=live_rev_obs,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            ds_dir = tmp / "dataset_src"
            for rel, raw in SAMPLE_DATASET_FILES.items():
                p = ds_dir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(raw)

            s1 = run_w5_s1_readonly_slice(
                ResearchTaskRequest(
                    question="Live OS sandbox E2E into Critic and Verification Gate?",
                    project_id="UNIVERSAL_AI_FACTORY",
                    allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                    domains=("technological",),
                    out_of_scope=("production_writes",),
                    constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                    success_criteria=(
                        {"criterion_id": "SC-LIVE-S4B", "metric": "holdout_f1", "threshold": 0.50, "direction": "gte"},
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

            s2_store = EphemeralW5S2Store(tmp / "s2.sqlite3")
            bundle = EvidenceRouter(store=s2_store).route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(
                        SourceCandidate(
                            source_id="SRC-LIVE-S4B-1",
                            project_id="UNIVERSAL_AI_FACTORY",
                            source_type="paper",
                            canonical_uri="https://doi.org/10.1234/factory.2026.s4b.live",
                            observed_at=live_obs_ts,
                            content_sha256=_sha(b"live s4b source"),
                            license_id="CC-BY-4.0",
                            origin=OriginIdentity(kind="doi", identifier="10.1234/factory.2026.s4b.live"),
                        ),
                    ),
                    evidence_items=(
                        EvidenceItemCandidate(
                            evidence_id="EV-LIVE-S4B-1",
                            source_id="SRC-LIVE-S4B-1",
                            evidence_role="supports",
                            excerpt="Live OS sandbox chronological holdout evidence.",
                            locator="sec:4",
                            artifact_sha256=_sha(b"live s4b excerpt"),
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
                    protocol_id="PROTO-LIVE-S4B",
                    design_type="interventional",
                    steps=("Execute chronological_holdout_eval inside real OS sandbox.",),
                    controls=(
                        {"control_id": "CTRL-NEG-S4B", "control_kind": "negative_control", "description": "Shuffled labels."},
                    ),
                    metrics=(
                        {"metric_id": "MET-S4B-F1", "name": "holdout_f1", "unit": "ratio", "primary": True},
                    ),
                    dataset_fingerprint=SAMPLE_DATASET_FP,
                    budget={"max_wall_seconds": 15.0, "max_memory_mb": 384, "max_cost_usd": 0.0},
                    stop_conditions=("wall_seconds_exceeded",),
                    seed=101,
                    allowlisted_tool_id="scientific_center.chronological_holdout_eval",
                    tool_parameters=tool_params,
                )
            ).spec

            ds_manifest_obj, _ = compute_canonical_dataset_manifest(SAMPLE_DATASET_FILES)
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
            auth = sign_execution_authorization(
                authorization_id="AUTH-LIVE-S4B-1",
                nonce="11112222333344445555666677778888",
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
            s3_ledger = ExecutionLedgerStore(tmp / "s3_live.sqlite3")
            supervisor = ControlledSandboxSupervisor(
                ledger=s3_ledger,
                trust_bundle=s3_tb,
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
                execution_id="EXEC-LIVE-S4B-1",
                authorization=auth,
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

            critic = IndependentCritic(
                reviewer_identity="W5-CRITIC-1",
                critic_private_key_seed_hex=keys["critic"]["priv"],
                trust_bundle=s4_tb,
                pinned_trust_root_pubkeys=pinned_roots,
                policy=CriticPolicy(min_control_margin=0.0),
                critic_code_revision=CRITIC_CODE_REV,
            )
            critic_res = critic.review_execution(
                critic_report_id="CRIT-LIVE-S4B-1",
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
                input_artifacts=SAMPLE_DATASET_FILES,
                output_artifacts=s3_res.sandbox_result.output_artifacts,
                expected_authorization_digest=jcs_sha256(auth),
                expected_provenance_issuer_id="W5-PROV-ISSUER-1",
                expected_attestor_id="W5-ATTESTOR-1",
                expected_executor_id="W5-EXECUTOR-1",
                author_id=hset["author_id"],
                issued_by="W5-AUTHORIZER-1",
            )
            self.assertEqual(critic_res.critic_report["recommendation"], "ABSTAIN")

            s4_ledger = W5S4ReviewLedgerStore(tmp / "s4_live.sqlite3")
            gate = IndependentVerificationGate(
                verifier_agent_id="W5-VERIFIER-1",
                verifier_private_key_seed_hex=keys["verifier"]["priv"],
                trust_bundle=s4_tb,
                pinned_trust_root_pubkeys=pinned_roots,
                policy=VerificationGatePolicy(),
                expected_critic_policy_digest=critic.policy.digest(),
                expected_critic_code_revision=critic.critic_code_revision,
                expected_evaluator_config_digest=critic.evaluator_config_digest,
                ledger_store=s4_ledger,
            )
            gate_res = gate.verify_reviewed_execution(
                research_task=task,
                hypothesis_set=hset,
                evidence_bundle=bundle,
                experiment_spec=spec,
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                manifest=manifest,
                authorization=auth,
                execution_receipt=s3_res.execution_receipt,
                raw_provenance_receipt=s3_res.raw_provenance_receipt,
                telemetry_envelope=s3_res.telemetry_envelope,
                input_artifacts=SAMPLE_DATASET_FILES,
                output_artifacts=s3_res.sandbox_result.output_artifacts,
                source_actor_provenance=live_src_prov,
                recording_provenance=live_rec_prov,
                critic_report=critic_res.critic_report,
                critic_review_envelope=critic_res.critic_review_envelope,
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
                expected_provenance_issuer_id="W5-PROV-ISSUER-1",
                expected_sandbox_policy_digest=SANDBOX_POL_SHA,
                expected_resource_policy_digest=res_policy.digest(),
                expected_attestor_policy_digest=ATTESTOR_POL_SHA,
            )
            self.assertEqual(gate_res.decision_kind, "NON_VERIFICATION_AUDIT")
            self.assertEqual(gate_res.verdict, "REJECTED")
            self.assertEqual(gate_res.epistemic_outcome, "SCIENTIFIC_ABSTAIN")
            self.assertFalse(gate_res.state_committed)

            w5_val = _load_w5_contract_validator()
            v_critic = verify_critic_review(
                critic_report=critic_res.critic_report,
                critic_review_envelope=critic_res.critic_review_envelope,
                trust_bundle=s4_tb,
                pinned_trust_root_pubkeys=pinned_roots,
                research_task=task,
                hypothesis_set=hset,
                evidence_bundle=bundle,
                manifest=manifest,
                execution_receipt=s3_res.execution_receipt,
                raw_provenance_receipt=s3_res.raw_provenance_receipt,
                telemetry_envelope=s3_res.telemetry_envelope,
                source_actor_provenance=live_src_prov,
                recording_provenance=live_rec_prov,
                expected_project_id=task["project_id"],
                expected_experiment_id=spec["experiment_id"],
                expected_execution_id=s3_res.execution_receipt["execution_id"],
                expected_experiment_spec_digest=w5_val.canonical_contract_digest(spec),
                expected_protocol_digest=spec["protocol"]["protocol_digest"],
                expected_evidence_bundle_digest=w5_val.canonical_contract_digest(bundle),
                expected_execution_receipt_digest=critic_res.verified_s3_dag.execution_receipt_digest,
                expected_provenance_receipt_sha256=critic_res.verified_s3_dag.provenance_receipt_sha256,
                expected_telemetry_envelope_digest=critic_res.verified_s3_dag.telemetry_envelope_sha256,
                expected_input_digest=s3_res.execution_receipt["input_digest"],
                expected_output_digest=s3_res.execution_receipt["output_digest"],
                expected_finished_at=s3_res.execution_receipt["finished_at"],
                expected_critic_policy_digest=critic.policy.digest(),
                expected_critic_code_revision=critic.critic_code_revision,
                expected_evaluator_config_digest=critic.evaluator_config_digest,
            )
            v_dec = verify_verification_decision(
                decision_envelope=gate_res.decision_envelope,
                verification_attestation=gate_res.verification_attestation,
                trust_bundle=s4_tb,
                pinned_trust_root_pubkeys=pinned_roots,
                policy=VerificationGatePolicy(),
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
                critic_report=critic_res.critic_report,
                critic_review_envelope=critic_res.critic_review_envelope,
                expected_input_digest=s3_res.execution_receipt["input_digest"],
                expected_output_digest=s3_res.execution_receipt["output_digest"],
                input_artifacts=SAMPLE_DATASET_FILES,
                output_artifacts=s3_res.sandbox_result.output_artifacts,
                expected_critic_policy_digest=critic.policy.digest(),
                expected_critic_code_revision=critic.critic_code_revision,
                expected_evaluator_config_digest=critic.evaluator_config_digest,
            )
            self.assertEqual(v_dec.epistemic_outcome, "SCIENTIFIC_ABSTAIN")
            s4_ledger.record_t07_critic_reviewed(
                verified_critic=v_critic,
                research_task_id=task["task_id"],
                critic_report=critic_res.critic_report,
                critic_review_envelope=critic_res.critic_review_envelope,
            )
            t09 = s4_ledger.record_t09_rejected(
                verified_critic=v_critic,
                research_task_id=task["task_id"],
                critic_report=critic_res.critic_report,
                critic_review_envelope=critic_res.critic_review_envelope,
                non_verification_audit=v_dec,
            )
            self.assertEqual(t09["state"], "REJECTED")
            self.assertEqual(t09["epistemic_outcome"], "SCIENTIFIC_ABSTAIN")

            # Part 2: Full APPROVE_FOR_VERIFICATION -> VERIFIED (T08) path
            b_ver = _build_synthetic_s3_execution_bundle(
                keys=keys, s3_tb=s3_tb, seed=303, finished_at=live_asm_ts
            )
            c_ver, c_ver_res = _make_critic_and_review(
                keys, s4_tb, pinned_roots, b_ver, critic_report_id="CRIT-LIVE-VER-1", review_ts=live_auth_iss
            )
            self.assertEqual(c_ver_res.critic_report["recommendation"], "APPROVE_FOR_VERIFICATION")
            now_iso = now_utc.isoformat().replace("+00:00", "Z")
            g_ver = _make_gate(keys, s4_tb, pinned_roots, c_ver, clock=lambda: now_iso, ledger_store=s4_ledger)
            g_ver_res = _run_gate(g_ver, b_ver, c_ver_res)
            self.assertEqual(g_ver_res.verdict, "VERIFIED")
            self.assertEqual(g_ver_res.decision_kind, "VERIFIED_PROPOSAL")
            self.assertFalse(g_ver_res.state_committed)
            v_ver_dec = _verify_gate_decision(
                g_ver_res, b_ver, c_ver, c_ver_res, s4_tb, pinned_roots, clock=lambda: now_iso
            )
            v_ver_critic = _verify_critic_res(c_ver, c_ver_res, b_ver, s4_tb, pinned_roots, clock=lambda: now_iso)
            s4_ledger.record_t07_critic_reviewed(
                verified_critic=v_ver_critic,
                research_task_id=b_ver["research_task"]["task_id"],
                critic_report=c_ver_res.critic_report,
                critic_review_envelope=c_ver_res.critic_review_envelope,
            )
            t08 = s4_ledger.record_t08_verified(
                verified_decision=v_ver_dec,
                research_task_id=b_ver["research_task"]["task_id"],
            )
            self.assertEqual(t08["state"], "VERIFIED")
            self.assertFalse(t08["authoritative_upkb_written"])

    def test_w5_s4_conformance_matrix_guards_and_canonical_mapping(self) -> None:
        specs = build_default_s4_criterion_specs()
        self.assertEqual(len(specs), 28)
        self.assertEqual({s["criterion_id"] for s in specs}, ALL_28_S4_CRITERIA)
        # P2-1: Enforce strict 1-to-1 bijection between 28 criteria and 28 unique unittest nodes!
        self.assertEqual(len({s["evidence_artifact"] for s in specs}), 28)

        fake_records = [
            W5S4ConformanceRecord(
                criterion_id=s["criterion_id"],
                attack_scenario=s["attack_scenario"],
                test_input=s["test_input"],
                expected_invariant=s["expected_invariant"],
                observed_outcome="UNEXECUTED_CLAIM",
                evidence_artifact=s["evidence_artifact"],
                evidence_sha256="a" * 64,
                platform="linux",
                environment_limitations=s["environment_limitations"],
                passed=True,
            )
            for s in specs
        ]
        rep = build_w5_s4_conformance_report(
            fake_records,
            generated_at=FIXED_VERIFY_TS,
            git_revision="b" * 40,
            platform="linux",
            repo_root=None,
        )
        self.assertFalse(rep["live_execution_verified"])
        self.assertFalse(rep["all_passed"])
        self.assertFalse(rep["external_anti_rollback"])

        tampered_specs = [dict(s) for s in specs]
        tampered_specs[0]["evidence_artifact"] = tampered_specs[1]["evidence_artifact"]
        with self.assertRaisesRegex(ValueError, "non_canonical_conformance_matrix|dirty_git_worktree"):
            execute_w5_s4_conformance_matrix(repo_root=ROOT, criterion_specs=tampered_specs)

    def test_s4_01_to_s4_28_live_conformance_matrix_execution(self) -> None:
        """Execute all 28 canonical S4-01..S4-28 criteria in 28 unique isolated Git HEAD subprocesses (P2-1)."""
        head_sha = verify_git_worktree_clean(ROOT)
        report = execute_w5_s4_conformance_matrix(repo_root=ROOT, git_revision=head_sha)
        self.assertEqual(report["contract"], "factory.w5.s4-conformance-report")
        self.assertEqual(report["contract_version"], 1)
        self.assertEqual(report["git_revision"], head_sha)
        self.assertEqual(report["total_criteria"], 28)
        self.assertEqual(report["unique_test_nodes"], 28)
        self.assertEqual(report["passed_criteria"], 28, report["records"])
        self.assertEqual(report["failed_criteria"], 0)
        self.assertTrue(report["evidence_verified"])
        self.assertTrue(report["live_execution_verified"])
        self.assertTrue(report["all_passed"])
        self.assertFalse(report["external_anti_rollback"])
        self.assertEqual({r["criterion_id"] for r in report["records"]}, ALL_28_S4_CRITERIA)
        self.assertEqual(len({r["evidence_artifact"] for r in report["records"]}), 28)
        for rec in report["records"]:
            self.assertTrue(rec["passed"], f"{rec['criterion_id']} failed: {rec['observed_outcome']}")
            self.assertIn("PASS (ran=1, failures=0, errors=0, skipped=0", rec["observed_outcome"])


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str) -> unittest.TestSuite:
    """Only register jsonschema-backed W5-S4-B tests when jsonschema is installed (0 skipped on minimal envs)."""
    if not HAS_JSONSCHEMA:
        return unittest.TestSuite()
    return tests


if __name__ == "__main__":
    unittest.main()
