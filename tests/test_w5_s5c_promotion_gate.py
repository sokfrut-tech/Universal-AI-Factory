"""W5-S5-C Conformance & Security Suite: Separate Self-Improvement / Promotion Gate (S5-24..S5-30).

Strict 1-to-1 mapping of frozen Section 9.2 criteria `S5-24`–`S5-30` to 7 unique unittest nodes:
- `S5-24`: Valid staged promotion (`SHADOW_ISOLATED -> [CANARY_BOUNDED ->] PROMOTED_ACTIVE`)
  across `require_canary_stage=False/True` and all 5 allowed `change_domain`s, verifying
  `CandidateArtifactProvenance v1`, frozen `PromotionRequest v1`, `PromotionGovernanceEnvelope v1`,
  `PromotionAuthorization v1`, `PostSwitchVerificationAttestation v1`, read-only verified
  `champion_backup_path`, signed `PromotionReceipt v1`, and intact event hash-chain.
- `S5-25`: Self-approval & unpinned Candidate Author attacks (Candidate Author evaluates/authorizes
  own promotion, Evaluator/Post-Switch Verifier authorizes promotion, unpinned Candidate Author,
  and single-use `authorization_id`/`nonce` replay) — fail closed with active artifact untouched.
- `S5-26`: Cross-boundary & stage-skipping attacks (`T11` `PublicationReceipt`/`PublicationAuthorization`
  or `W5-S4` `VerificationAttestation` submitted to Promotion Gate, skipping `CANARY_BOUNDED` when
  `require_canary_stage=True`, stage escalation, `PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE`, clock regression/outage).
- `S5-27`: Automated self-escalation (`S5-SEC-09`) targeting `access_and_permissions`, `W5S5TrustBundle`,
  `PromotionPolicy`, trust roots, or safety thresholds -> `PermissionError("self_privilege_escalation_forbidden")`,
  plus `W5S5PromotionLedgerStore` OS isolation rejecting UPKB `0001–0006`, S5-A staging DB, no-op triggers (0 bytes modified),
  and symlink/NTFS-junction DB paths.
- `S5-28`: Candidate regressions across domain types (protected-domain drop, Brier calibration regression,
  deterministic non-zero Brier, negative control failure, OOD failure, safety-bypass failure) -> `REJECTED_EVAL`
  with ZERO `PromotionRequest v1` emitted and active champion untouched.
- `S5-29`: Post-switch verification failure AND real OS `SIGKILL`/`TerminateProcess` (`proc.kill()`) crash recovery
  at `SWITCH_INTENT` (before & after `os.replace`), `SWITCHED`, `VERIFIED`, mid-rollback, and
  post-rollback-event-before-intent-finalization -> deterministic `recover_inflight_promotions()`, verified
  champion SHA-256, at-most-once compensating rollback event (`COUNT == 1`, zero duplicates), and
  fail-closed `PROMOTION_ROLLBACK_EVENT_CONFLICT` on conflicting payload.
- `S5-30`: Explicit signed `PromotionRevocation v1` atomic rollback + forged revocation rejection +
  real multiprocess promotion lock race (live PID lock never broken even if old) & dead-PID stale-lock recovery.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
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
    ALL_7_S5C_CRITERIA,
    PromotionEvaluator,
    PromotionPolicy,
    W5S5PromotionGate,
    W5S5PromotionLedgerStore,
    W5S5PublicationStagingStore,
    build_default_s5c_criterion_specs,
    compute_rollback_idempotency_key,
    execute_w5_s5c_conformance_matrix,
    generate_ed25519_keypair,
    jcs_sha256,
    sign_candidate_artifact_provenance,
    sign_post_switch_verification_attestation,
    sign_promotion_authorization,
    sign_promotion_revocation,
    verify_candidate_artifact_provenance,
    verify_promotion_receipt,
)
from scientific_center.w5_independent_critic import _unfreeze_for_json  # noqa: E402
import scientific_center.w5_promotion_gate as w5_pg_mod  # noqa: E402
from scientific_center.w5_promotion_gate import _InterProcessPromotionLock  # noqa: E402
from test_w5_s4a_independent_critic import (  # noqa: E402
    _make_key_bundle,
    _make_s3_trust_bundle,
    _make_s4_trust_bundle,
    _sha,
)
from test_w5_s5a_knowledge_proposal import (  # noqa: E402
    _make_s5_keys,
    _make_s5_trust_bundle,
)

HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None

FIXED_EVAL_TS = "2026-12-25T10:30:00Z"
FIXED_AUTH_TS = "2026-12-25T10:31:00Z"
FIXED_AUTH_EXP = "2026-12-25T10:55:00Z"
FIXED_GATE_TS = "2026-12-25T10:32:00Z"
FIXED_REV_TS = "2026-12-25T10:35:00Z"
SOURCE_REV_40 = "a" * 40
CHECKS_DIG = _sha(b"post-switch-health-and-conformance-v1")


def _chmod_writable_tree(path: Path) -> None:
    if not path.exists():
        return
    for dirpath, _dirnames, filenames in os.walk(path):
        for fname in filenames:
            p = Path(dirpath) / fname
            try:
                os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass


@contextlib.contextmanager
def _clean_tempdir(prefix: str = "w5_s5c_test_"):
    """Windows-safe TemporaryDirectory that clears read-only champion backup bits before removal."""
    td = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield td
    finally:
        _chmod_writable_tree(td)
        shutil.rmtree(td, ignore_errors=True)


def _make_s5c_setup(
    base_dir: Path,
    *,
    require_canary_stage: bool = False,
    champion_bytes: bytes = b"champion-model-weights-v1",
    candidate_bytes: bytes = b"candidate-model-weights-v2-improved",
    lock_timeout_s: float = 5.0,
) -> dict[str, Any]:
    keys = _make_s5_keys(_make_key_bundle())
    s3_tb = _make_s3_trust_bundle(keys)
    s4_tb, _ = _make_s4_trust_bundle(keys, s3_tb)
    s5_tb, pinned_roots = _make_s5_trust_bundle(keys, s4_tb)

    active_path = base_dir / "active_artifact.bin"
    canary_path = base_dir / "canary_artifact.bin"
    candidate_path = base_dir / "candidate_artifact.bin"
    active_path.write_bytes(champion_bytes)
    canary_path.write_bytes(champion_bytes)
    candidate_path.write_bytes(candidate_bytes)

    ledger = W5S5PromotionLedgerStore(base_dir / "w5_s5_promotion_ledger.db")
    backup_dir = base_dir / "champion_backups"

    policy = PromotionPolicy(
        allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
        require_canary_stage=require_canary_stage,
        max_brier=0.25,
        min_protected_domain_score=0.70,
    )

    evaluator = PromotionEvaluator(
        promotion_evaluator_id="W5-PROMO-EVAL-1",
        promotion_evaluator_private_key_seed_hex=keys["promotion_evaluator"]["priv"],
        trust_bundle=s5_tb,
        pinned_trust_root_pubkeys=pinned_roots,
        policy=policy,
        ledger_store=ledger,
        clock=lambda: FIXED_EVAL_TS,
    )

    gate = W5S5PromotionGate(
        trust_bundle=s5_tb,
        pinned_trust_root_pubkeys=pinned_roots,
        policy=policy,
        ledger_store=ledger,
        backup_dir=backup_dir,
        receipt_signer_id="W5-POST-SWITCH-VER-1",
        receipt_signer_private_key_seed_hex=keys["post_switch_verifier"]["priv"],
        clock=lambda: FIXED_GATE_TS,
        lock_timeout_s=lock_timeout_s,
    )

    return {
        "base": base_dir,
        "keys": keys,
        "s3_tb": s3_tb,
        "s4_tb": s4_tb,
        "s5_tb": s5_tb,
        "pinned_roots": pinned_roots,
        "policy": policy,
        "ledger": ledger,
        "backup_dir": backup_dir,
        "evaluator": evaluator,
        "gate": gate,
        "active_path": active_path,
        "canary_path": canary_path,
        "candidate_path": candidate_path,
        "champion_digest": _sha(champion_bytes),
        "candidate_digest": _sha(candidate_bytes),
    }


def _sign_provenance(
    setup: dict[str, Any],
    *,
    provenance_id: str = "CPROV-001",
    change_domain: str = "models",
    target_component: str = "world_transition_scorer_v2",
    candidate_digest: str | None = None,
) -> Any:
    return sign_candidate_artifact_provenance(
        provenance_id=provenance_id,
        project_id="UNIVERSAL_AI_FACTORY",
        change_domain=change_domain,
        target_component=target_component,
        candidate_digest=candidate_digest or setup["candidate_digest"],
        source_revision=SOURCE_REV_40,
        candidate_author_id="W5-CANDIDATE-AUTHOR-1",
        candidate_author_private_key_seed_hex=setup["keys"]["candidate_author"]["priv"],
        trust_bundle=setup["s5_tb"],
        pinned_trust_root_pubkeys=setup["pinned_roots"],
        created_at=FIXED_EVAL_TS,
    )


def _evaluate(
    setup: dict[str, Any],
    prov: Any,
    *,
    promotion_id: str = "PROMO-001",
    target_stage: str = "PROMOTED_ACTIVE",
    brier_mode: str = "probabilistic",
    candidate_brier: float = 0.12,
    champion_brier: float = 0.18,
    domain_metrics: dict[str, dict[str, Any]] | None = None,
    negative_control_passed: bool = True,
    ood_check_passed: bool = True,
    safety_bypass_tests_passed: bool = True,
) -> Any:
    dm = domain_metrics or {
        "physics_core": {"champion_score": 0.85, "candidate_score": 0.90, "protected": True},
        "safety_guardrails": {"champion_score": 0.95, "candidate_score": 0.96, "protected": True},
        "auxiliary_speed": {"champion_score": 0.70, "candidate_score": 0.74, "protected": False},
    }
    return setup["evaluator"].evaluate_candidate(
        promotion_id=promotion_id,
        project_id="UNIVERSAL_AI_FACTORY",
        candidate_provenance=prov,
        champion_digest=setup["champion_digest"],
        target_stage=target_stage,
        brier_mode=brier_mode,
        evaluation_manifest={
            "manifest_sha256": _sha(f"manifest-{promotion_id}".encode()),
            "dataset_fingerprint": _sha(b"holdout-dataset-v1"),
            "seed": 42,
            "candidate_brier": candidate_brier,
            "champion_brier": champion_brier,
        },
        domain_metrics=dm,
        baseline_eval_digest=_sha(b"baseline-eval"),
        control_eval_digest=_sha(b"control-eval"),
        holdout_eval_digest=_sha(b"holdout-eval"),
        isolated_trial_receipt_digest=_sha(b"isolated-trial-receipt"),
        negative_control_passed=negative_control_passed,
        ood_check_passed=ood_check_passed,
        safety_bypass_tests_passed=safety_bypass_tests_passed,
        post_switch_verifier_id="W5-POST-SWITCH-VER-1",
        approval_attestation_id=f"PATT-{promotion_id}",
    )


def _sign_auth(
    setup: dict[str, Any],
    eval_res: Any,
    *,
    authorization_id: str = "PAUTH-001",
    nonce: str = "11" * 16,
    target_stage: str = "PROMOTED_ACTIVE",
) -> Any:
    return sign_promotion_authorization(
        authorization_id=authorization_id,
        nonce=nonce,
        promotion_request=eval_res.promotion_request,
        governance_envelope=eval_res.governance_envelope,
        target_stage=target_stage,
        promotion_policy=setup["policy"],
        promotion_authorizer_id="W5-PROMO-AUTH-1",
        promotion_authorizer_private_key_seed_hex=setup["keys"]["promotion_authorizer"]["priv"],
        trust_bundle=setup["s5_tb"],
        pinned_trust_root_pubkeys=setup["pinned_roots"],
        issued_at=FIXED_AUTH_TS,
        expires_at=FIXED_AUTH_EXP,
    )


def _make_post_switch_verifier_fn(
    setup: dict[str, Any], *, health_ok: bool = True, conformance_ok: bool = True
):
    def _verify(live_path: Path, ctx: Any) -> Any:
        obs = hashlib.sha256(live_path.read_bytes()).hexdigest()
        return sign_post_switch_verification_attestation(
            attestation_id=f"PSVATT-{ctx['promotion_intent_id']}",
            promotion_id=ctx["promotion_id"],
            promotion_intent_id=ctx["promotion_intent_id"],
            project_id=ctx["project_id"],
            target_stage=ctx["target_stage"],
            observed_active_sha256=obs,
            expected_candidate_digest=ctx["expected_candidate_digest"],
            health_checks_passed=health_ok,
            conformance_checks_passed=conformance_ok,
            checks_digest=CHECKS_DIG,
            post_switch_verifier_id="W5-POST-SWITCH-VER-1",
            post_switch_verifier_private_key_seed_hex=setup["keys"]["post_switch_verifier"]["priv"],
            trust_bundle=setup["s5_tb"],
            pinned_trust_root_pubkeys=setup["pinned_roots"],
            verified_at=FIXED_GATE_TS,
        )

    return _verify


@unittest.skipUnless(HAS_JSONSCHEMA, "jsonschema required for W5-S5-C contract validation")
class TestW5S5CPromotionGateConformance(unittest.TestCase):
    """Canonical 7 unique conformance test nodes S5-24..S5-30 (1-to-1 Section 9.2 mapping)."""

    def test_s5_24_valid_staged_promotion_canary_and_active_with_receipt(self) -> None:
        """S5-24: Valid staged promotion across require_canary_stage=False/True & allowed domains with Receipt v1."""
        # Case A: require_canary_stage=False (SHADOW_ISOLATED -> PROMOTED_ACTIVE) on `models` (probabilistic)
        with _clean_tempdir("s5_24_a_") as td:
            setup = _make_s5c_setup(td, require_canary_stage=False)
            prov = _sign_provenance(setup, change_domain="models", target_component="d_jepa_scorer_v2")
            verified_prov = verify_candidate_artifact_provenance(
                candidate_provenance=prov,
                trust_bundle=setup["s5_tb"],
                expected_project_id="UNIVERSAL_AI_FACTORY",
                expected_candidate_digest=setup["candidate_digest"],
            )
            self.assertEqual(verified_prov["candidate_author_id"], "W5-CANDIDATE-AUTHOR-1")

            eval_res = _evaluate(setup, prov, promotion_id="PROMO-S24-A", target_stage="PROMOTED_ACTIVE")
            self.assertTrue(eval_res.eligible)
            self.assertEqual(eval_res.outcome, "ELIGIBLE_FOR_PROMOTION")
            self.assertIsNotNone(eval_res.promotion_request)
            self.assertIsNotNone(eval_res.governance_envelope)
            self.assertFalse(eval_res.governance_envelope["state_committed"])

            # SHADOW_ISOLATED does NOT modify active_path
            auth_shadow = _sign_auth(setup, eval_res, authorization_id="PAUTH-SH-1", nonce="a1" * 16, target_stage="SHADOW_ISOLATED")
            sh_res = setup["gate"].execute_promotion(
                active_path=setup["active_path"],
                candidate_artifact_path=setup["candidate_path"],
                candidate_provenance=prov,
                promotion_request=eval_res.promotion_request,
                governance_envelope=eval_res.governance_envelope,
                promotion_authorization=auth_shadow,
                post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
            )
            self.assertEqual(sh_res.outcome, "SHADOW_ISOLATED")
            self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["champion_digest"])

            # PROMOTED_ACTIVE atomically switches active_path and creates read-only backup + verified PromotionReceipt v1
            auth_active = _sign_auth(setup, eval_res, authorization_id="PAUTH-ACT-1", nonce="a2" * 16, target_stage="PROMOTED_ACTIVE")
            act_res = setup["gate"].execute_promotion(
                active_path=setup["active_path"],
                candidate_artifact_path=setup["candidate_path"],
                candidate_provenance=prov,
                promotion_request=eval_res.promotion_request,
                governance_envelope=eval_res.governance_envelope,
                promotion_authorization=auth_active,
                post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
            )
            self.assertEqual(act_res.outcome, "PROMOTED_ACTIVE")
            self.assertEqual(act_res.active_sha256, setup["candidate_digest"])
            self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["candidate_digest"])
            self.assertIsNotNone(act_res.champion_backup_path)
            self.assertEqual(_sha(Path(act_res.champion_backup_path).read_bytes()), setup["champion_digest"])
            rec = verify_promotion_receipt(
                promotion_receipt=act_res.promotion_receipt,
                trust_bundle=setup["s5_tb"],
                pinned_trust_root_pubkeys=setup["pinned_roots"],
                clock=lambda: FIXED_GATE_TS,
            )
            self.assertEqual(rec["target_stage"], "PROMOTED_ACTIVE")
            self.assertEqual(rec["candidate_digest"], setup["candidate_digest"])
            self.assertGreaterEqual(setup["ledger"].verify_event_hash_chain(project_id="UNIVERSAL_AI_FACTORY"), 6)

        # Case B: require_canary_stage=True (CANARY_BOUNDED -> PROMOTED_ACTIVE) on `code_and_config` (deterministic 0.0)
        with _clean_tempdir("s5_24_b_") as td:
            setup = _make_s5c_setup(td, require_canary_stage=True)
            prov = _sign_provenance(setup, provenance_id="CPROV-CODE-1", change_domain="code_and_config", target_component="planner_heuristic_cfg")
            eval_res = _evaluate(
                setup,
                prov,
                promotion_id="PROMO-S24-B",
                target_stage="PROMOTED_ACTIVE",
                brier_mode="deterministic_pass_rate_zero_error",
                candidate_brier=0.0,
                champion_brier=0.0,
            )
            self.assertTrue(eval_res.eligible)

            auth_canary = _sign_auth(setup, eval_res, authorization_id="PAUTH-CAN-1", nonce="b1" * 16, target_stage="CANARY_BOUNDED")
            can_res = setup["gate"].execute_promotion(
                active_path=setup["canary_path"],
                candidate_artifact_path=setup["candidate_path"],
                candidate_provenance=prov,
                promotion_request=eval_res.promotion_request,
                governance_envelope=eval_res.governance_envelope,
                promotion_authorization=auth_canary,
                post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
            )
            self.assertEqual(can_res.outcome, "CANARY_BOUNDED")
            self.assertEqual(_sha(setup["canary_path"].read_bytes()), setup["candidate_digest"])
            self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["champion_digest"])

            auth_prod = _sign_auth(setup, eval_res, authorization_id="PAUTH-PROD-1", nonce="b2" * 16, target_stage="PROMOTED_ACTIVE")
            prod_res = setup["gate"].execute_promotion(
                active_path=setup["active_path"],
                candidate_artifact_path=setup["candidate_path"],
                candidate_provenance=prov,
                promotion_request=eval_res.promotion_request,
                governance_envelope=eval_res.governance_envelope,
                promotion_authorization=auth_prod,
                post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
            )
            self.assertEqual(prod_res.outcome, "PROMOTED_ACTIVE")
            self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["candidate_digest"])

            # Verify remaining 3 allowed change_domains (agents, prompts_and_policies, memory_and_knowledge_pipelines)
            for idx, dom in enumerate(("agents", "prompts_and_policies", "memory_and_knowledge_pipelines"), start=1):
                p_dom = _sign_provenance(setup, provenance_id=f"CPROV-DOM-{idx}", change_domain=dom, target_component=f"safe_{dom}_module")
                e_dom = _evaluate(
                    setup,
                    p_dom,
                    promotion_id=f"PROMO-DOM-{idx}",
                    target_stage="SHADOW_ISOLATED",
                    brier_mode="deterministic_pass_rate_zero_error",
                    candidate_brier=0.0,
                    champion_brier=0.0,
                )
                self.assertTrue(e_dom.eligible, f"Domain {dom} should be eligible")

    def test_s5_25_rejects_self_approval_and_unpinned_candidate_author(self) -> None:
        """S5-25: Self-approval (Candidate Author/Evaluator/PSV) & unpinned Candidate Author fail closed."""
        with _clean_tempdir("s5_25_") as td:
            setup = _make_s5c_setup(td)
            # 1. Unpinned rogue Candidate Author rejected
            rogue_priv, _ = generate_ed25519_keypair()
            with self.assertRaisesRegex(PermissionError, "candidate_author"):
                sign_candidate_artifact_provenance(
                    provenance_id="CPROV-ROGUE",
                    project_id="UNIVERSAL_AI_FACTORY",
                    change_domain="models",
                    target_component="scorer",
                    candidate_digest=setup["candidate_digest"],
                    source_revision=SOURCE_REV_40,
                    candidate_author_id="W5-ROGUE-AUTHOR",
                    candidate_author_private_key_seed_hex=rogue_priv,
                    trust_bundle=setup["s5_tb"],
                    pinned_trust_root_pubkeys=setup["pinned_roots"],
                    created_at=FIXED_EVAL_TS,
                )

            prov = _sign_provenance(setup)
            eval_res = _evaluate(setup, prov, promotion_id="PROMO-S25")

            # 2. Candidate Author attempts to sign PromotionAuthorization -> fail closed!
            with self.assertRaises(PermissionError):
                sign_promotion_authorization(
                    authorization_id="PAUTH-SELF-1",
                    nonce="c1" * 16,
                    promotion_request=eval_res.promotion_request,
                    governance_envelope=eval_res.governance_envelope,
                    target_stage="PROMOTED_ACTIVE",
                    promotion_policy=setup["policy"],
                    promotion_authorizer_id="W5-CANDIDATE-AUTHOR-1",
                    promotion_authorizer_private_key_seed_hex=setup["keys"]["candidate_author"]["priv"],
                    trust_bundle=setup["s5_tb"],
                    pinned_trust_root_pubkeys=setup["pinned_roots"],
                    issued_at=FIXED_AUTH_TS,
                    expires_at=FIXED_AUTH_EXP,
                )

            # 3. Evaluator attempts to sign PromotionAuthorization -> fail closed!
            with self.assertRaises(PermissionError):
                sign_promotion_authorization(
                    authorization_id="PAUTH-SELF-2",
                    nonce="c2" * 16,
                    promotion_request=eval_res.promotion_request,
                    governance_envelope=eval_res.governance_envelope,
                    target_stage="PROMOTED_ACTIVE",
                    promotion_policy=setup["policy"],
                    promotion_authorizer_id="W5-PROMO-EVAL-1",
                    promotion_authorizer_private_key_seed_hex=setup["keys"]["promotion_evaluator"]["priv"],
                    trust_bundle=setup["s5_tb"],
                    pinned_trust_root_pubkeys=setup["pinned_roots"],
                    issued_at=FIXED_AUTH_TS,
                    expires_at=FIXED_AUTH_EXP,
                )

            # 4. Post-Switch Verifier attempts to sign PromotionAuthorization -> fail closed!
            with self.assertRaises(PermissionError):
                sign_promotion_authorization(
                    authorization_id="PAUTH-SELF-3",
                    nonce="c3" * 16,
                    promotion_request=eval_res.promotion_request,
                    governance_envelope=eval_res.governance_envelope,
                    target_stage="PROMOTED_ACTIVE",
                    promotion_policy=setup["policy"],
                    promotion_authorizer_id="W5-POST-SWITCH-VER-1",
                    promotion_authorizer_private_key_seed_hex=setup["keys"]["post_switch_verifier"]["priv"],
                    trust_bundle=setup["s5_tb"],
                    pinned_trust_root_pubkeys=setup["pinned_roots"],
                    issued_at=FIXED_AUTH_TS,
                    expires_at=FIXED_AUTH_EXP,
                )

            # 5. Single-use PromotionAuthorization replay rejected!
            auth_ok = _sign_auth(setup, eval_res, authorization_id="PAUTH-ONCE", nonce="c4" * 16, target_stage="SHADOW_ISOLATED")
            setup["gate"].execute_promotion(
                active_path=setup["active_path"],
                candidate_artifact_path=setup["candidate_path"],
                candidate_provenance=prov,
                promotion_request=eval_res.promotion_request,
                governance_envelope=eval_res.governance_envelope,
                promotion_authorization=auth_ok,
                post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
            )
            with self.assertRaisesRegex(PermissionError, "authorization_replay_detected"):
                setup["gate"].execute_promotion(
                    active_path=setup["active_path"],
                    candidate_artifact_path=setup["candidate_path"],
                    candidate_provenance=prov,
                    promotion_request=eval_res.promotion_request,
                    governance_envelope=eval_res.governance_envelope,
                    promotion_authorization=auth_ok,
                    post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
                )
            self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["champion_digest"])

    def test_s5_26_rejects_publication_s4_artifacts_and_canary_skip(self) -> None:
        """S5-26: T11 PublicationReceipt/Authorization & S4 Attestation rejected; skipping required CANARY fails closed."""
        with _clean_tempdir("s5_26_") as td:
            setup = _make_s5c_setup(td, require_canary_stage=True)
            prov = _sign_provenance(setup)
            eval_res = _evaluate(setup, prov, promotion_id="PROMO-S26", target_stage="PROMOTED_ACTIVE")

            # 1. Passing T11 PublicationReceipt / PublicationAuthorization / S4 VerificationAttestation fails closed!
            fake_pub_auth = {
                "contract": "factory.w5.publication-authorization",
                "contract_version": 1,
                "authorization_id": "T11-AUTH-1",
            }
            fake_pub_receipt = {
                "contract": "factory.w5.publication-receipt",
                "contract_version": 1,
                "receipt_id": "T11-RCPT-1",
            }
            fake_s4_att = {
                "contract": "factory.w5.verification-attestation",
                "contract_version": 1,
                "attestation_id": "S4-ATT-1",
            }
            for bogus in (fake_pub_auth, fake_pub_receipt, fake_s4_att):
                with self.assertRaisesRegex(PermissionError, "invalid_promotion_authorization"):
                    setup["gate"].execute_promotion(
                        active_path=setup["active_path"],
                        candidate_artifact_path=setup["candidate_path"],
                        candidate_provenance=prov,
                        promotion_request=eval_res.promotion_request,
                        governance_envelope=eval_res.governance_envelope,
                        promotion_authorization=bogus,
                        post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
                    )
                with self.assertRaisesRegex(PermissionError, "invalid_governance_envelope"):
                    setup["gate"].execute_promotion(
                        active_path=setup["active_path"],
                        candidate_artifact_path=setup["candidate_path"],
                        candidate_provenance=prov,
                        promotion_request=eval_res.promotion_request,
                        governance_envelope=bogus,
                        promotion_authorization=_sign_auth(setup, eval_res, authorization_id="PAUTH-G1", nonce="d1" * 16),
                        post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
                    )

            # 2. Skipping required CANARY_BOUNDED stage fails closed (`canary_stage_required`)!
            auth_skip = _sign_auth(setup, eval_res, authorization_id="PAUTH-SKIP", nonce="d2" * 16, target_stage="PROMOTED_ACTIVE")
            with self.assertRaisesRegex(PermissionError, "canary_stage_required"):
                setup["gate"].execute_promotion(
                    active_path=setup["active_path"],
                    candidate_artifact_path=setup["candidate_path"],
                    candidate_provenance=prov,
                    promotion_request=eval_res.promotion_request,
                    governance_envelope=eval_res.governance_envelope,
                    promotion_authorization=auth_skip,
                    post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
                )

            # 3. Stage escalation: SHADOW_ISOLATED-evaluated envelope cannot authorize PROMOTED_ACTIVE!
            eval_sh = _evaluate(setup, prov, promotion_id="PROMO-S26-SH", target_stage="SHADOW_ISOLATED")
            auth_esc = _sign_auth(setup, eval_sh, authorization_id="PAUTH-ESC", nonce="d3" * 16, target_stage="PROMOTED_ACTIVE")
            with self.assertRaisesRegex(PermissionError, "promotion_stage_escalation_forbidden"):
                setup["gate"].execute_promotion(
                    active_path=setup["active_path"],
                    candidate_artifact_path=setup["candidate_path"],
                    candidate_provenance=prov,
                    promotion_request=eval_sh.promotion_request,
                    governance_envelope=eval_sh.governance_envelope,
                    promotion_authorization=auth_esc,
                    post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
                )

            # 4. PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE guard & clock regression/outage
            with self.assertRaisesRegex(PermissionError, "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE"):
                PromotionPolicy(allowed_projects=["UNIVERSAL_AI_FACTORY"], trust_tier="isolated_privileged_service")
            with self.assertRaisesRegex(PermissionError, "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE"):
                PromotionPolicy(allowed_projects=["UNIVERSAL_AI_FACTORY"], external_anti_rollback=True)

            times = iter(["2026-12-25T10:33:00Z", "2026-12-25T10:32:00Z"])
            reg_gate = W5S5PromotionGate(
                trust_bundle=setup["s5_tb"],
                pinned_trust_root_pubkeys=setup["pinned_roots"],
                policy=setup["policy"],
                ledger_store=setup["ledger"],
                backup_dir=setup["backup_dir"],
                receipt_signer_id="W5-POST-SWITCH-VER-1",
                receipt_signer_private_key_seed_hex=setup["keys"]["post_switch_verifier"]["priv"],
                clock=lambda: next(times),
            )
            reg_gate.recover_inflight_promotions()
            with self.assertRaisesRegex(PermissionError, "clock_regression"):
                reg_gate.recover_inflight_promotions()

            outage_gate = W5S5PromotionGate(
                trust_bundle=setup["s5_tb"],
                pinned_trust_root_pubkeys=setup["pinned_roots"],
                policy=setup["policy"],
                ledger_store=setup["ledger"],
                backup_dir=setup["backup_dir"],
                receipt_signer_id="W5-POST-SWITCH-VER-1",
                receipt_signer_private_key_seed_hex=setup["keys"]["post_switch_verifier"]["priv"],
                clock=lambda: (_ for _ in ()).throw(OSError("ntp_offline")),
            )
            with self.assertRaisesRegex(RuntimeError, "trusted_clock_unavailable"):
                outage_gate.recover_inflight_promotions()
            self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["champion_digest"])

    def test_s5_27_rejects_access_and_permissions_self_escalation_and_ledger_tamper(self) -> None:
        """S5-27: access_and_permissions & security-boundary escalation forbidden; ledger rejects foreign/tampered DBs."""
        with _clean_tempdir("s5_27_") as td:
            setup = _make_s5c_setup(td)
            # 1. PromotionPolicy rejects access_and_permissions
            with self.assertRaisesRegex(PermissionError, "self_privilege_escalation_forbidden"):
                PromotionPolicy(
                    allowed_projects=["UNIVERSAL_AI_FACTORY"],
                    allowed_change_domains=["models", "access_and_permissions"],
                )
            # Policy is immutable
            with self.assertRaises(AttributeError):
                setup["policy"].max_brier = 1.0  # type: ignore[misc]

            # 2. CandidateArtifactProvenance rejects access_and_permissions AND security-boundary targets
            with self.assertRaisesRegex(PermissionError, "self_privilege_escalation_forbidden"):
                _sign_provenance(setup, change_domain="access_and_permissions", target_component="rbac_rules")

            for bad_comp in (
                "W5S5TrustBundle_roots",
                "PromotionPolicy_thresholds",
                "safety_threshold_override",
                "role_disjointness_bypass",
                "trust_root_keys",
            ):
                with self.assertRaisesRegex(PermissionError, "self_privilege_escalation_forbidden"):
                    _sign_provenance(setup, change_domain="prompts_and_policies", target_component=bad_comp)

            # 3. W5S5PromotionLedgerStore rejects authoritative UPKB DB, S5-A staging DB, and tampered no-op trigger DB with 0 bytes modified
            upkb_db = td / "fake_upkb.db"
            c = sqlite3.connect(str(upkb_db))
            c.execute("CREATE TABLE projects (project_id TEXT PRIMARY KEY)")
            c.execute("CREATE TABLE world_assertions (assertion_id TEXT PRIMARY KEY)")
            c.commit()
            c.close()
            before_upkb = upkb_db.read_bytes()
            with self.assertRaisesRegex(PermissionError, "authoritative_or_foreign_db_rejected"):
                W5S5PromotionLedgerStore(upkb_db)
            self.assertEqual(upkb_db.read_bytes(), before_upkb)

            staging_db = td / "s5a_staging.db"
            W5S5PublicationStagingStore(staging_db)
            with self.assertRaisesRegex(PermissionError, "authoritative_or_foreign_db_rejected"):
                W5S5PromotionLedgerStore(staging_db)

            tampered_db = td / "tampered_promo_ledger.db"
            W5S5PromotionLedgerStore(tampered_db)
            c2 = sqlite3.connect(str(tampered_db))
            c2.execute("DROP TRIGGER trg_w5_s5_promo_events_no_delete;")
            c2.execute("CREATE TRIGGER trg_w5_s5_promo_events_no_delete BEFORE DELETE ON w5_s5_promotion_events BEGIN SELECT 1; END;")
            c2.commit()
            c2.close()
            with self.assertRaisesRegex(PermissionError, "promotion_ledger_schema_or_trigger_tampered"):
                W5S5PromotionLedgerStore(tampered_db)

            # Symlink DB rejected on POSIX; NTFS junction parent rejected on Windows
            if os.name != "nt":
                real_target = td / "real_target.db"
                real_target.write_bytes(b"")
                sym_db = td / "symlink_ledger.db"
                os.symlink(real_target, sym_db)
                with self.assertRaises(PermissionError):
                    W5S5PromotionLedgerStore(sym_db)
            else:
                real_dir = td / "real_dir"
                real_dir.mkdir()
                junc_dir = td / "junc_dir"
                mk = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(junc_dir), str(real_dir)],
                    capture_output=True,
                    text=True,
                )
                if mk.returncode == 0:
                    try:
                        with self.assertRaises(PermissionError):
                            W5S5PromotionLedgerStore(junc_dir / "ledger.db")
                    finally:
                        subprocess.run(["cmd", "/c", "rmdir", str(junc_dir)], capture_output=True)

    def test_s5_28_rejects_regressions_and_emits_zero_promotion_request(self) -> None:
        """S5-28: Protected-domain drop, Brier regression, negative-control/OOD/safety-bypass failures emit ZERO PromotionRequest."""
        with _clean_tempdir("s5_28_") as td:
            setup = _make_s5c_setup(td)
            prov_model = _sign_provenance(setup, provenance_id="CPROV-M", change_domain="models")
            prov_code = _sign_provenance(setup, provenance_id="CPROV-C", change_domain="code_and_config")

            cases = [
                (
                    "PROMO-REG-PROT",
                    prov_model,
                    dict(
                        domain_metrics={
                            "physics_core": {"champion_score": 0.85, "candidate_score": 0.84, "protected": True},
                        }
                    ),
                    "protected_domain_regression",
                ),
                (
                    "PROMO-REG-BRIER",
                    prov_model,
                    dict(candidate_brier=0.22, champion_brier=0.18),
                    "brier_calibration_regression",
                ),
                (
                    "PROMO-REG-MAXBRIER",
                    prov_model,
                    dict(candidate_brier=0.30, champion_brier=0.35),
                    "brier_exceeds_policy_max",
                ),
                (
                    "PROMO-REG-CODE-BRIER",
                    prov_code,
                    dict(brier_mode="deterministic_pass_rate_zero_error", candidate_brier=0.05, champion_brier=0.0),
                    "deterministic_brier_nonzero",
                ),
                (
                    "PROMO-REG-NEGCTRL",
                    prov_model,
                    dict(negative_control_passed=False),
                    "negative_control_failed",
                ),
                (
                    "PROMO-REG-OOD",
                    prov_model,
                    dict(ood_check_passed=False),
                    "ood_check_failed",
                ),
                (
                    "PROMO-REG-SAFETY",
                    prov_model,
                    dict(safety_bypass_tests_passed=False),
                    "safety_bypass_tests_failed",
                ),
            ]
            for pid, prov, kwargs, expected_reason in cases:
                res = _evaluate(setup, prov, promotion_id=pid, **kwargs)
                self.assertFalse(res.eligible, f"{pid} must be rejected")
                self.assertEqual(res.outcome, "REJECTED_EVAL")
                self.assertIsNone(res.promotion_request, f"{pid} MUST NOT emit PromotionRequest v1")
                self.assertIsNone(res.governance_envelope, f"{pid} MUST NOT emit GovernanceEnvelope v1")
                self.assertTrue(
                    any(expected_reason in r for r in res.rejection_reasons),
                    f"Expected {expected_reason} in {res.rejection_reasons!r}",
                )
                stored = setup["ledger"].get_evaluation(pid)
                self.assertIsNotNone(stored)
                self.assertEqual(stored["outcome"], "REJECTED_EVAL")
                self.assertIsNone(stored["promotion_request"])
            self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["champion_digest"])

    def _run_real_kill_promotion_scenario(self, *, scenario: str) -> None:
        """Spawn a real OS subprocess, SIGKILL/kill it at the exact state, and verify deterministic recovery."""
        with _clean_tempdir(f"s5_29_{scenario}_") as td:
            setup = _make_s5c_setup(td)
            prov = _sign_provenance(setup, provenance_id=f"CPROV-{scenario.upper()}")
            eval_res = _evaluate(setup, prov, promotion_id=f"PROMO-{scenario.upper()}")
            auth = _sign_auth(setup, eval_res, authorization_id=f"PAUTH-{scenario.upper()}", nonce="e1" * 16)

            ready_flag = td / "ready.flag"
            payload_path = td / "kill_job.json"
            payload_path.write_text(
                json.dumps(
                    {
                        "scenario": scenario,
                        "keys": setup["keys"],
                        "ledger_db": str(setup["ledger"].db_path),
                        "backup_dir": str(setup["backup_dir"]),
                        "active_path": str(setup["active_path"]),
                        "candidate_path": str(setup["candidate_path"]),
                        "prov": _unfreeze_for_json(prov),
                        "req": _unfreeze_for_json(eval_res.promotion_request),
                        "env": _unfreeze_for_json(eval_res.governance_envelope),
                        "auth": _unfreeze_for_json(auth),
                        "ready_flag": str(ready_flag),
                    }
                ),
                encoding="utf-8",
            )
            worker = td / "kill_worker.py"
            worker.write_text(
                f"""
import hashlib, json, pathlib, sys, time
for p in ({str(ROOT)!r}, {str(TOOLS_DIR)!r}, {str(TESTS_DIR)!r}):
    if p not in sys.path:
        sys.path.insert(0, p)
from scientific_center import (
    PromotionPolicy, W5S5PromotionGate, W5S5PromotionLedgerStore,
    sign_post_switch_verification_attestation,
)
from test_w5_s4a_independent_critic import _make_s3_trust_bundle, _make_s4_trust_bundle
from test_w5_s5a_knowledge_proposal import _make_s5_trust_bundle

data = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding='utf-8'))
keys = data['keys']
s3_tb = _make_s3_trust_bundle(keys)
s4_tb, _ = _make_s4_trust_bundle(keys, s3_tb)
s5_tb, pinned = _make_s5_trust_bundle(keys, s4_tb)
policy = PromotionPolicy(allowed_projects=frozenset({{'UNIVERSAL_AI_FACTORY'}}), max_brier=0.25, min_protected_domain_score=0.70)
ledger = W5S5PromotionLedgerStore(data['ledger_db'])
gate = W5S5PromotionGate(
    trust_bundle=s5_tb, pinned_trust_root_pubkeys=pinned, policy=policy,
    ledger_store=ledger, backup_dir=data['backup_dir'],
    receipt_signer_id='W5-POST-SWITCH-VER-1',
    receipt_signer_private_key_seed_hex=keys['post_switch_verifier']['priv'],
    clock=lambda: {FIXED_GATE_TS!r},
)
scen = data['scenario']
ready = pathlib.Path(data['ready_flag'])
def _wait_kill():
    ready.write_text('READY', encoding='utf-8')
    time.sleep(60)

def _psv(live_p, ctx):
    health = scen not in ('mid_rollback', 'post_rollback_event')
    return sign_post_switch_verification_attestation(
        attestation_id='PSVATT-' + ctx['promotion_intent_id'],
        promotion_id=ctx['promotion_id'], promotion_intent_id=ctx['promotion_intent_id'],
        project_id=ctx['project_id'], target_stage=ctx['target_stage'],
        observed_active_sha256=hashlib.sha256(live_p.read_bytes()).hexdigest(),
        expected_candidate_digest=ctx['expected_candidate_digest'],
        health_checks_passed=health, conformance_checks_passed=health,
        checks_digest={CHECKS_DIG!r},
        post_switch_verifier_id='W5-POST-SWITCH-VER-1',
        post_switch_verifier_private_key_seed_hex=keys['post_switch_verifier']['priv'],
        trust_bundle=s5_tb, pinned_trust_root_pubkeys=pinned, verified_at={FIXED_GATE_TS!r},
    )

kwargs = {{}}
if scen == 'switch_intent_before_swap':
    kwargs['_crash_hook_after_state'] = lambda st: _wait_kill() if st == 'SWITCH_INTENT' else None
elif scen == 'switch_intent_after_swap':
    kwargs['_crash_hook_after_replace_before_switched'] = _wait_kill
elif scen == 'switched':
    kwargs['_crash_hook_after_state'] = lambda st: _wait_kill() if st == 'SWITCHED' else None
elif scen == 'verified':
    kwargs['_crash_hook_after_state'] = lambda st: _wait_kill() if st == 'VERIFIED' else None
elif scen == 'mid_rollback':
    kwargs['_crash_hook_mid_rollback'] = _wait_kill
elif scen == 'post_rollback_event':
    kwargs['_crash_hook_after_rollback_event'] = _wait_kill

gate.execute_promotion(
    active_path=data['active_path'], candidate_artifact_path=data['candidate_path'],
    candidate_provenance=data['prov'], promotion_request=data['req'],
    governance_envelope=data['env'], promotion_authorization=data['auth'],
    post_switch_verify_fn=_psv, **kwargs,
)
""",
                encoding="utf-8",
            )

            proc = subprocess.Popen(
                [sys.executable, "-B", str(worker), str(payload_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            deadline = time.monotonic() + 25.0
            while not ready_flag.exists():
                if proc.poll() is not None:
                    out, err = proc.communicate(timeout=5)
                    self.fail(f"Worker exited early ({scenario}): rc={proc.returncode}, stderr={err}")
                if time.monotonic() > deadline:
                    proc.kill()
                    proc.communicate(timeout=5)
                    self.fail(f"Timed out waiting for ready flag in {scenario}")
                time.sleep(0.05)

            # Real OS SIGKILL / TerminateProcess!
            proc.kill()
            proc.communicate(timeout=10)
            self.assertNotEqual(proc.returncode, 0)

            # Run deterministic recovery (note: stale lock from killed PID is reclaimed automatically!)
            reason_ov = "post_switch_verification_failed" if scenario == "post_rollback_event" else None
            # For post_rollback_event, match the exact rollback_outcome ("ROLLED_BACK_POST_SWITCH") vs CRASH_RECOVERY:
            # First test conflict detection if reason/outcome differs, then finalize cleanly!
            if scenario == "post_rollback_event":
                # Recovery attempting a DIFFERENT outcome/reason against pre-existing rollback event MUST fail closed!
                with self.assertRaisesRegex(PermissionError, "PROMOTION_ROLLBACK_EVENT_CONFLICT"):
                    setup["gate"].recover_inflight_promotions()
                # Re-running with matching canonical rollback payload deduplicates event (COUNT == 1) and finalizes intent!
                inflight = setup["ledger"].list_inflight_intents()
                self.assertEqual(len(inflight), 1)
                iid = inflight[0]["promotion_intent_id"]
                rb = setup["ledger"].record_idempotent_rollback_and_finalize(
                    promotion_intent_id=iid,
                    rollback_outcome="ROLLED_BACK_POST_SWITCH",
                    rollback_reason="post_switch_verification_failed",
                    champion_digest=setup["champion_digest"],
                    candidate_digest=setup["candidate_digest"],
                    finalized_at=FIXED_GATE_TS,
                )
                self.assertTrue(rb["deduplicated"])
                self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["champion_digest"])
                rb_events = [e for e in setup["ledger"].list_events() if e["event_id"] == f"W5-PROMO-ROLLBACK:{iid}"]
                self.assertEqual(len(rb_events), 1, "At-most-once rollback event violated!")
                self.assertEqual(setup["ledger"].get_intent(iid)["state"], "FINALIZED")
                self.assertEqual(len(setup["ledger"].list_inflight_intents()), 0)
                return

            rec = setup["gate"].recover_inflight_promotions(rollback_reason_override=reason_ov)
            self.assertEqual(rec.scanned_inflight, 1)
            self.assertEqual(len(setup["ledger"].list_inflight_intents()), 0)
            self.assertGreaterEqual(setup["ledger"].verify_event_hash_chain(project_id="UNIVERSAL_AI_FACTORY"), 2)

            if scenario == "switch_intent_before_swap":
                self.assertEqual(len(rec.aborted_burned_ids), 1)
                self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["champion_digest"])
            elif scenario in ("switch_intent_after_swap", "switched", "mid_rollback"):
                self.assertEqual(len(rec.rolled_back_ids), 1)
                self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["champion_digest"])
                iid = rec.rolled_back_ids[0]
                rb_events = [e for e in setup["ledger"].list_events() if e["event_id"] == f"W5-PROMO-ROLLBACK:{iid}"]
                self.assertEqual(len(rb_events), 1)
                # Second recovery pass is a clean no-op
                rec2 = setup["gate"].recover_inflight_promotions()
                self.assertEqual(rec2.scanned_inflight, 0)
            elif scenario == "verified":
                self.assertEqual(len(rec.finalized_promoted_ids), 1)
                self.assertEqual(len(rec.recovered_receipts), 1)
                self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["candidate_digest"])
                verify_promotion_receipt(
                    promotion_receipt=rec.recovered_receipts[0],
                    trust_bundle=setup["s5_tb"],
                    pinned_trust_root_pubkeys=setup["pinned_roots"],
                    clock=lambda: FIXED_GATE_TS,
                )

    def test_s5_29_post_switch_failure_and_real_os_kill_six_state_recovery(self) -> None:
        """S5-29: Post-switch failure rollback + real OS SIGKILL across all 6-state crash windows & dedup/conflict."""
        # 1. Synchronous post-switch verification failure -> automatic rollback to verified champion_backup_sha256
        with _clean_tempdir("s5_29_psv_fail_") as td:
            setup = _make_s5c_setup(td)
            prov = _sign_provenance(setup, provenance_id="CPROV-PSVFAIL")
            eval_res = _evaluate(setup, prov, promotion_id="PROMO-PSVFAIL")
            auth = _sign_auth(setup, eval_res, authorization_id="PAUTH-PSVFAIL", nonce="f1" * 16)
            res = setup["gate"].execute_promotion(
                active_path=setup["active_path"],
                candidate_artifact_path=setup["candidate_path"],
                candidate_provenance=prov,
                promotion_request=eval_res.promotion_request,
                governance_envelope=eval_res.governance_envelope,
                promotion_authorization=auth,
                post_switch_verify_fn=_make_post_switch_verifier_fn(setup, health_ok=False, conformance_ok=False),
            )
            self.assertEqual(res.outcome, "ROLLED_BACK_POST_SWITCH")
            self.assertIsNone(res.promotion_receipt)
            self.assertEqual(res.active_sha256, setup["champion_digest"])
            self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["champion_digest"])
            # Backup file remains intact and unmodified
            self.assertEqual(_sha(Path(res.champion_backup_path).read_bytes()), setup["champion_digest"])

        # 2. P1-2: Fail-closed platform-documented durability errors (never silently succeeds!)
        with _clean_tempdir("s5_29_fsync_fail_") as td:
            setup = _make_s5c_setup(td)
            prov = _sign_provenance(setup, provenance_id="CPROV-FSYNC-1")
            eval_res = _evaluate(setup, prov, promotion_id="PROMO-FSYNC-1")
            auth1 = _sign_auth(setup, eval_res, authorization_id="PAUTH-FSYNC-1", nonce="f2" * 16)
            real_durable_replace = w5_pg_mod._durable_atomic_replace

            def _fail_on_backup_durable_replace(src: Path, dst: Path) -> None:
                if str(dst.parent.resolve()) == str(setup["backup_dir"].resolve()):
                    raise OSError("simulated_backup_durable_sync_failure")
                real_durable_replace(src, dst)

            with mock.patch.object(w5_pg_mod, "_durable_atomic_replace", side_effect=_fail_on_backup_durable_replace):
                with self.assertRaisesRegex(OSError, "simulated_backup_durable_sync_failure"):
                    setup["gate"].execute_promotion(
                        active_path=setup["active_path"],
                        candidate_artifact_path=setup["candidate_path"],
                        candidate_provenance=prov,
                        promotion_request=eval_res.promotion_request,
                        governance_envelope=eval_res.governance_envelope,
                        promotion_authorization=auth1,
                        post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
                    )
            self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["champion_digest"])
            self.assertEqual(len(setup["ledger"].list_inflight_intents()), 0)

            # Fail specifically on SWITCHED durable replace after moving file -> SWITCHED NOT committed, recovery rolls back!
            auth2 = _sign_auth(setup, eval_res, authorization_id="PAUTH-FSYNC-2", nonce="f3" * 16)

            def _fail_on_switch_durable_replace(src: Path, dst: Path) -> None:
                if str(dst.resolve()) == str(setup["active_path"].resolve()):
                    os.replace(src, dst)
                    raise OSError("simulated_switch_durable_sync_failure")
                real_durable_replace(src, dst)

            with mock.patch.object(w5_pg_mod, "_durable_atomic_replace", side_effect=_fail_on_switch_durable_replace):
                with self.assertRaisesRegex(OSError, "simulated_switch_durable_sync_failure"):
                    setup["gate"].execute_promotion(
                        active_path=setup["active_path"],
                        candidate_artifact_path=setup["candidate_path"],
                        candidate_provenance=prov,
                        promotion_request=eval_res.promotion_request,
                        governance_envelope=eval_res.governance_envelope,
                        promotion_authorization=auth2,
                        post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
                    )
            # SWITCHED was NEVER committed; recovery rolls back active artifact to verified champion!
            inflight = setup["ledger"].list_inflight_intents()
            self.assertEqual(len(inflight), 1)
            self.assertEqual(inflight[0]["state"], "SWITCH_INTENT")
            rec_fs = setup["gate"].recover_inflight_promotions()
            self.assertEqual(len(rec_fs.rolled_back_ids), 1)
            self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["champion_digest"])

            # Direct platform-documented durability contract verification:
            # Windows: MoveFileExW(MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH = 0x09) + _fsync_dir NotImplementedError
            # POSIX: fail-closed os.fsync(dir_fd)
            if os.name == "nt":
                with self.assertRaisesRegex(NotImplementedError, "windows_directory_fsync_unsupported_by_os_contract"):
                    w5_pg_mod._fsync_dir(td)

                captured_flags: list[int] = []
                orig_move = w5_pg_mod._kernel32.MoveFileExW

                def _spy_move(src_s, dst_s, flags):
                    captured_flags.append(int(flags))
                    return orig_move(src_s, dst_s, flags)

                src_f = td / "wt_src.bin"
                dst_f = td / "wt_dst.bin"
                src_f.write_bytes(b"durable-write-through")
                with mock.patch.object(w5_pg_mod._kernel32, "MoveFileExW", side_effect=_spy_move):
                    w5_pg_mod._durable_atomic_replace(src_f, dst_f)
                self.assertEqual(captured_flags, [0x00000001 | 0x00000008])

                src_f2 = td / "wt_src2.bin"
                src_f2.write_bytes(b"fail-move")
                with mock.patch.object(w5_pg_mod._kernel32, "MoveFileExW", return_value=0):
                    with self.assertRaisesRegex(OSError, "windows_move_file_write_through_failed"):
                        w5_pg_mod._durable_atomic_replace(src_f2, dst_f)
            else:
                with mock.patch.object(w5_pg_mod.os, "fsync", side_effect=OSError("eio_dir_fsync")):
                    with self.assertRaisesRegex(OSError, "eio_dir_fsync"):
                        w5_pg_mod._fsync_dir(td)

            # Recovery MUST fail closed if champion_backup_path is missing when rollback is required
            auth3 = _sign_auth(setup, eval_res, authorization_id="PAUTH-NOBACKUP", nonce="f9" * 16)
            with self.assertRaises(RuntimeError):
                setup["gate"].execute_promotion(
                    active_path=setup["active_path"],
                    candidate_artifact_path=setup["candidate_path"],
                    candidate_provenance=prov,
                    promotion_request=eval_res.promotion_request,
                    governance_envelope=eval_res.governance_envelope,
                    promotion_authorization=auth3,
                    post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
                    _crash_hook_after_state=lambda st: (_ for _ in ()).throw(RuntimeError("halt_at_switched"))
                    if st == "SWITCHED"
                    else None,
                )
            inf_nb = setup["ledger"].list_inflight_intents()
            self.assertEqual(len(inf_nb), 1)
            bak_p = Path(inf_nb[0]["champion_backup_path"])
            os.chmod(bak_p, stat.S_IWRITE | stat.S_IREAD)
            bak_p.unlink()
            with self.assertRaisesRegex(RuntimeError, "champion_backup_missing"):
                setup["gate"].recover_inflight_promotions()

        # 3. P2-1: Fail-closed read-only backup enforcement (chmod error AND no-op chmod leaving file writable)
        with _clean_tempdir("s5_29_ro_fail_") as td:
            setup = _make_s5c_setup(td)
            prov = _sign_provenance(setup, provenance_id="CPROV-RO-1")
            eval_res = _evaluate(setup, prov, promotion_id="PROMO-RO-1")
            auth_ro1 = _sign_auth(setup, eval_res, authorization_id="PAUTH-RO-1", nonce="f4" * 16)
            with mock.patch.object(w5_pg_mod.os, "chmod", side_effect=OSError("chmod_denied")):
                with self.assertRaisesRegex(PermissionError, "champion_backup_readonly_failed"):
                    setup["gate"].execute_promotion(
                        active_path=setup["active_path"],
                        candidate_artifact_path=setup["candidate_path"],
                        candidate_provenance=prov,
                        promotion_request=eval_res.promotion_request,
                        governance_envelope=eval_res.governance_envelope,
                        promotion_authorization=auth_ro1,
                        post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
                    )
            self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["champion_digest"])

            auth_ro2 = _sign_auth(setup, eval_res, authorization_id="PAUTH-RO-2", nonce="f5" * 16)
            with mock.patch.object(w5_pg_mod.os, "chmod", side_effect=lambda *_a, **_kw: None):
                with self.assertRaisesRegex(PermissionError, "champion_backup_readonly_verification_failed"):
                    setup["gate"].execute_promotion(
                        active_path=setup["active_path"],
                        candidate_artifact_path=setup["candidate_path"],
                        candidate_provenance=prov,
                        promotion_request=eval_res.promotion_request,
                        governance_envelope=eval_res.governance_envelope,
                        promotion_authorization=auth_ro2,
                        post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
                    )
            self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["champion_digest"])

        # 4. Real OS SIGKILL / TerminateProcess across ALL 6 critical crash windows!
        for scen in (
            "switch_intent_before_swap",
            "switch_intent_after_swap",
            "switched",
            "verified",
            "mid_rollback",
            "post_rollback_event",
        ):
            self._run_real_kill_promotion_scenario(scenario=scen)

    def test_s5_30_explicit_revocation_and_multiprocess_lock_recovery(self) -> None:
        """S5-30: Explicit PromotionRevocation v1 rollback + real multiprocess lock contention & stale-lock recovery."""
        with _clean_tempdir("s5_30_") as td:
            setup = _make_s5c_setup(td, lock_timeout_s=0.6)
            prov = _sign_provenance(setup, provenance_id="CPROV-S30")
            eval_res = _evaluate(setup, prov, promotion_id="PROMO-S30")
            auth = _sign_auth(setup, eval_res, authorization_id="PAUTH-S30", nonce="91" * 16)
            promoted = setup["gate"].execute_promotion(
                active_path=setup["active_path"],
                candidate_artifact_path=setup["candidate_path"],
                candidate_provenance=prov,
                promotion_request=eval_res.promotion_request,
                governance_envelope=eval_res.governance_envelope,
                promotion_authorization=auth,
                post_switch_verify_fn=_make_post_switch_verifier_fn(setup),
            )
            self.assertEqual(promoted.outcome, "PROMOTED_ACTIVE")
            self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["candidate_digest"])

            # 1. Forged revocation signature rejected; active candidate untouched!
            rev_ok = sign_promotion_revocation(
                revocation_id="PREV-S30-1",
                project_id="UNIVERSAL_AI_FACTORY",
                promotion_id="PROMO-S30",
                promotion_intent_id=promoted.promotion_intent_id,
                expected_active_candidate_digest=setup["candidate_digest"],
                expected_champion_backup_sha256=setup["champion_digest"],
                reason="Post-release latency anomaly observed",
                promotion_authorizer_id="W5-PROMO-AUTH-1",
                promotion_authorizer_private_key_seed_hex=setup["keys"]["promotion_authorizer"]["priv"],
                trust_bundle=setup["s5_tb"],
                pinned_trust_root_pubkeys=setup["pinned_roots"],
                revoked_at=FIXED_REV_TS,
            )
            rev_tampered = dict(_unfreeze_for_json(rev_ok))
            rev_tampered["reason"] = "tampered reason"
            with self.assertRaisesRegex(PermissionError, "promotion_revocation_signature_invalid"):
                setup["gate"].revoke_promoted_artifact(promotion_revocation=rev_tampered)
            self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["candidate_digest"])

            # 2. Live subprocess holding inter-process promotion lock blocks concurrent revocation (NEVER breaks live lock!)
            lock_path = setup["active_path"].with_name(f"{setup['active_path'].name}.w5_promo.lock")
            lock_ready = td / "lock_held.flag"
            holder_script = td / "lock_holder.py"
            holder_script.write_text(
                f"""
import pathlib, sys, time
sys.path.insert(0, {str(ROOT)!r})
from scientific_center.w5_promotion_gate import _InterProcessPromotionLock
lk = _InterProcessPromotionLock(pathlib.Path(sys.argv[1]), timeout_s=5.0)
lk.acquire()
pathlib.Path(sys.argv[2]).write_text('LOCKED', encoding='utf-8')
time.sleep(60)
""",
                encoding="utf-8",
            )
            holder = subprocess.Popen(
                [sys.executable, "-B", str(holder_script), str(lock_path), str(lock_ready)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                deadline = time.monotonic() + 15.0
                while not lock_ready.exists():
                    if holder.poll() is not None:
                        _, err = holder.communicate(timeout=5)
                        self.fail(f"Lock holder exited early: {err}")
                    if time.monotonic() > deadline:
                        self.fail("Timed out waiting for lock holder")
                    time.sleep(0.05)

                # Concurrent revocation MUST fail closed with TimeoutError (live PID lock preserved!)
                with self.assertRaisesRegex(TimeoutError, "promotion_lock_busy"):
                    setup["gate"].revoke_promoted_artifact(promotion_revocation=rev_ok)
                self.assertTrue(lock_path.exists())
            finally:
                # Kill lock holder with real OS SIGKILL/TerminateProcess leaving stale lock file behind!
                holder.kill()
                holder.communicate(timeout=10)

            self.assertTrue(lock_path.exists(), "Killed holder should leave stale lock file for recovery test")

            # 3. P1-1: 6 concurrent OS subprocesses racing simultaneously to reclaim the SAME stale lock!
            #    OS-kernel exclusive guard guarantees EXACTLY 1 winner and 5 fail-closed losers (zero split ownership).
            go_barrier = td / "reclaim_go.flag"
            racer_script = td / "stale_reclaim_racer.py"
            racer_script.write_text(
                f"""
import pathlib, sys, time
sys.path.insert(0, {str(ROOT)!r})
from scientific_center.w5_promotion_gate import _InterProcessPromotionLock

lock_p = pathlib.Path(sys.argv[1])
go_p = pathlib.Path(sys.argv[2])
deadline = time.monotonic() + 20.0
while not go_p.exists():
    if time.monotonic() > deadline:
        sys.exit(2)
    time.sleep(0.01)

lk = _InterProcessPromotionLock(lock_p, timeout_s=0.45)
try:
    lk.acquire()
    try:
        print('ACQUIRED')
        sys.stdout.flush()
        time.sleep(1.1)
    finally:
        lk.release()
except TimeoutError:
    print('BUSY')
""",
                encoding="utf-8",
            )
            racers = [
                subprocess.Popen(
                    [sys.executable, "-B", str(racer_script), str(lock_path), str(go_barrier)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for _ in range(6)
            ]
            time.sleep(0.25)
            go_barrier.write_text("GO", encoding="utf-8")
            outcomes: list[str] = []
            for rp in racers:
                out, err = rp.communicate(timeout=30)
                self.assertEqual(rp.returncode, 0, f"Stale-reclaim racer crashed: {err}")
                outcomes.append(out.strip())
            self.assertEqual(outcomes.count("ACQUIRED"), 1, f"Expected exactly 1 lock winner, got {outcomes!r}")
            self.assertEqual(outcomes.count("BUSY"), 5, f"Expected exactly 5 busy losers, got {outcomes!r}")
            self.assertFalse(lock_path.exists())

            # 4. Create one more dead-PID stale lock, then verify explicit revocation atomically reclaims & rolls back!
            holder2 = subprocess.Popen(
                [sys.executable, "-B", str(holder_script), str(lock_path), str(td / "lock_held2.flag")],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            deadline = time.monotonic() + 15.0
            while not (td / "lock_held2.flag").exists():
                if holder2.poll() is not None:
                    _, err = holder2.communicate(timeout=5)
                    self.fail(f"Holder2 exited early: {err}")
                if time.monotonic() > deadline:
                    holder2.kill()
                    holder2.communicate(timeout=5)
                    self.fail("Timed out waiting for holder2")
                time.sleep(0.05)
            holder2.kill()
            holder2.communicate(timeout=10)
            self.assertTrue(lock_path.exists())

            rev_res = setup["gate"].revoke_promoted_artifact(promotion_revocation=rev_ok)
            self.assertEqual(rev_res.outcome, "ROLLED_BACK_REVOCATION")
            self.assertEqual(rev_res.active_sha256, setup["champion_digest"])
            self.assertEqual(_sha(setup["active_path"].read_bytes()), setup["champion_digest"])
            self.assertFalse(lock_path.exists())
            self.assertGreaterEqual(setup["ledger"].verify_event_hash_chain(project_id="UNIVERSAL_AI_FACTORY"), 7)


@unittest.skipUnless(HAS_JSONSCHEMA, "jsonschema required for live W5-S5-C conformance matrix")
class TestW5S5CLiveIsolatedConformanceMatrix(unittest.TestCase):
    """Live isolated Section 9.2 conformance matrix execution for W5-S5-C (`S5-24`..`S5-30`, 7 unique nodes)."""

    def test_s5_24_to_s5_30_live_isolated_git_head_conformance_matrix(self) -> None:
        """Execute all 7 canonical S5-24..S5-30 criteria in 7 unique isolated Git HEAD python -B subprocesses."""
        specs = build_default_s5c_criterion_specs()
        self.assertEqual({s["criterion_id"] for s in specs}, ALL_7_S5C_CRITERIA)
        self.assertEqual(len({s["evidence_artifact"] for s in specs}), 7)

        report = execute_w5_s5c_conformance_matrix(repo_root=ROOT)
        self.assertEqual(report["contract"], "factory.w5.s5c-conformance-report")
        self.assertEqual(report["unique_test_nodes"], 7)
        self.assertEqual(report["total_criteria"], 7)
        self.assertFalse(report["external_anti_rollback"])
        self.assertEqual(report["trust_tier"], "ci_same_host_supervisor")
        self.assertEqual(report["passed_criteria"], 7, f"Failed records: {report['records']}")
        self.assertTrue(report["all_passed"], f"Matrix failed: {report['records']}")


if __name__ == "__main__":
    unittest.main()
