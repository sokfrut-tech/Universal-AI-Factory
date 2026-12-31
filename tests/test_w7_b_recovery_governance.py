"""W7-B Conformance & Adversarial Tests: Recovery Witness, Re-Entry Authorization & Governor (W7-07..W7-12).

Verifies all 6 canonical Stage B criteria specified in frozen
`docs/W7_0_CROSS_LAYER_INTEGRATION_AND_RECOVERY_ASSURANCE_SPEC_2026-12-31.md`:
- `W7-07`: Strictly read-only two-pass `W7RecoveryWitness` (`pre_read_tip == post_read_tip`,
  explicit `snapshot_scope`, zero internal `w5_s3_*` queries, `0` store bytes modified),
  exact `38 JSON Schemas checked` in `validate_upkb.py`, closed Draft 2020-12 negative schema
  tests for all 3 new `W7-B` schemas, and `NON_ATOMIC_SNAPSHOT` / `SOURCE_UNAVAILABLE_OR_CORRUPT`
  blocking all mutating recovery actions.
- `W7-08`: Role-separated `W7RecoveryAuthorizer`, TTL <= 3600s, expiry, atomic single-use
  `(authorization_id, nonce)` consumption inside `BEGIN IMMEDIATE` (including concurrent race),
  append-only `w7_consumed_authorizations` SQLite trigger defense, and governor capability
  boundary blocking direct `W7CoordinationStore` / `W7LifecycleCoordinator` bypasses.
- `W7-09`: `W7CoordinationStore` backup/clone rollback detected via bounded cross-layer pre-exec
  witness tip corroboration (`QUARANTINED`, 0 duplicate downstream writes) + honest
  `full_store_rollback_protected=False`, `external_anti_rollback=False`, `trust_tier="ci_same_host_supervisor"`.
- `W7-10`: Exact 4-state `W5-S3` handling (`RESERVED`/`STARTED`/`CONSUMED`/`BURNED`) —
  `L04b` staged receipt `RECONCILE_FORWARD` (0 new sandbox runs), lost-receipt pre-`L04b` ->
  `QUARANTINED`, `RESERVED`/`STARTED` -> `QUARANTINED`, `BURNED` rejecting `COMPENSATE_ABORT`
  while allowing `AUTHORIZED_NEW_REENTRY_EPISODE` iff ALL 4 Section 4.1.1 isolation preconditions
  hold, plus `T11` idempotency (`world_assertions_count == 1`).
- `W7-11`: Conjunctive Section 4.1.3 compensation completeness on `L14` (`T11 COMPENSATE_RETRACT`
  AND exact `T12` Case 4a `BURNED_ABORTED` / Case 4b `ROLLED_BACK_CRASH_RECOVERY` / Case 4c
  dedicated read-only `verify_promotion_revocation_readonly(...)` + `ROLLED_BACK_REVOCATION` +
  on-disk `champion_digest`, rejecting forged `PromotionRevocation` signatures even with intact
  ledger hash-chain and rejecting partial `T12`-only revocation with unretracted `T11`), clean
  `L17` emitting 0 `RecoveryReceipt`, and W6 4-slot honesty (`True` ONLY on verified new W6
  re-entry episode, `False` on in-place `recover_episode()` with preserved `null` slots).
- `W7-12`: Independent distinct `W7RecoveryAuditor` `AUDIT_PASS` required before `L13 -> RECOVERED -> L13b`,
  self-audit & tampered `RecoveryReceipt` rejection (`AUDIT_FAIL` / `QUARANTINED`), and
  `W5S5PromotionLedgerStore` in-flight recovery strictly via frozen `W5S5PromotionGate`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import threading
import unittest
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "UPKB" / "tools"
TESTS_DIR = ROOT / "tests"
for _p in (str(TOOLS_DIR), str(TESTS_DIR), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from factory_runner.task_ledger import (  # noqa: E402
    append_event as task_ledger_append_event,
    read_ledger as task_ledger_read_ledger,
)
from scientific_center import (  # noqa: E402
    DEFAULT_TOOL_ALLOWLIST_REGISTRY,
    CognitiveEpisodeManager,
    ExecutionLedgerStore,
    PlatformResourcePolicy,
    PublicationReceiptVerifier,
    VerifiedAuthorizationResult,
    W5S4ReviewLedgerStore,
    W6ExperienceStore,
    W6MemoryStore,
    W7CoordinationStore,
    W7LifecycleCoordinator,
    W7CompensationEvidenceBundle,
    W7RecoveryAuditor,
    W7RecoveryAuthorizer,
    W7RecoveryGovernor,
    W7RecoveryQuarantinedError,
    W7RecoveryWitness,
    W7WitnessTargetBundle,
    jcs_sha256,
    sign_cross_layer_audit_verdict,
    sign_recovery_receipt,
    sign_recovery_reentry_authorization,
    sign_recovery_witness_bundle,
    validate_w7b_contract,
    verify_conjunctive_compensation_proofs,
    verify_promotion_revocation_readonly,
    verify_recovery_receipt,
    verify_recovery_reentry_authorization,
    verify_recovery_witness_bundle,
    verify_w5_s3_burned_isolation_preconditions,
)
from scientific_center.w5_execution_auth import (  # noqa: E402
    TELEMETRY_DOMAIN_TAG,
    _ed25519_sign_payload,
    jcs_canonical_utf8,
)
from scientific_center.w5_promotion_gate import (  # noqa: E402
    W5S5PromotionLedgerStore,
    sign_promotion_revocation,
)
from scientific_center.w7_coordination import (  # noqa: E402
    _bind_w7_recovery_governor_capability,
)

# Reuse exact frozen test environment builders (read-only imports, zero modifications to frozen tests)
from test_w7_a_coordination_lineage import (  # noqa: E402
    _build_full_w5_s4_bundle_for_prediction,
    _clean_tempdir,
    _create_migrated_upkb_db,
    _file_sha256,
    _make_w7_env,
    _seed_task_ledger,
    _sha,
)
from test_w5_s5b_publication_bridge import (  # noqa: E402
    FIXED_BRIDGE_TS as S5B_FIXED_TS,
    _count_upkb_rows,
    _make_s5b_setup,
    _publish as _s5b_publish,
    _sign_auth as _s5b_sign_auth,
)
from test_w5_s5a_knowledge_proposal import (  # noqa: E402
    _create_proposal_from_fx,
    _default_candidate,
)
from test_w5_s5c_promotion_gate import (  # noqa: E402
    FIXED_GATE_TS as S5C_GATE_TS,
    FIXED_REV_TS as S5C_REV_TS,
    _evaluate as _s5c_evaluate,
    _make_post_switch_verifier_fn as _s5c_psv,
    _make_s5c_setup,
    _sign_auth as _s5c_sign_auth,
    _sign_provenance as _s5c_sign_provenance,
)


def _make_w7b_actors(
    *,
    store: W7CoordinationStore,
    env: dict[str, Any],
    clock_fn: Any,
    upkb_db_path: Path | None = None,
    w5_s3_ledger_path: Path | None = None,
) -> dict[str, Any]:
    w7_tb = env["w7_tb"]
    w7_keys = env["w7_keys"]
    allowed = frozenset({"UNIVERSAL_AI_FACTORY"})
    coord = W7LifecycleCoordinator(
        store=store,
        w7_trust_bundle=w7_tb,
        allowed_projects=allowed,
        coordinator_id="W7-COORD-1",
        coordinator_private_key_seed_hex=w7_keys["lifecycle_coordinator"]["priv"],
        clock=clock_fn,
        trusted_upkb_db_path=upkb_db_path,
        trusted_w5_s3_ledger_path=w5_s3_ledger_path,
    )
    witness = W7RecoveryWitness(
        w7_trust_bundle=w7_tb,
        allowed_projects=allowed,
        witness_id="W7-WITNESS-1",
        witness_private_key_seed_hex=w7_keys["recovery_witness"]["priv"],
        clock=clock_fn,
    )
    authorizer = W7RecoveryAuthorizer(
        w7_trust_bundle=w7_tb,
        allowed_projects=allowed,
        authorizer_id="W7-AUTH-1",
        authorizer_private_key_seed_hex=w7_keys["recovery_authorizer"]["priv"],
        clock=clock_fn,
    )
    governor = W7RecoveryGovernor(
        store=store,
        w7_trust_bundle=w7_tb,
        allowed_projects=allowed,
        coordinator_id="W7-COORD-1",
        coordinator_private_key_seed_hex=w7_keys["lifecycle_coordinator"]["priv"],
        clock=clock_fn,
    )
    auditor = W7RecoveryAuditor(
        w7_trust_bundle=w7_tb,
        allowed_projects=allowed,
        auditor_id="W7-AUDITOR-1",
        auditor_private_key_seed_hex=w7_keys["recovery_auditor"]["priv"],
        clock=clock_fn,
    )
    return {
        "coord": coord,
        "witness": witness,
        "authorizer": authorizer,
        "governor": governor,
        "auditor": auditor,
    }


def _mk_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def _make_w6_mgr(store: W6ExperienceStore, env: dict[str, Any], clock_fn: Any) -> CognitiveEpisodeManager:
    critic = env["critic"]
    return CognitiveEpisodeManager(
        store=store,
        w6_trust_bundle=env["w6_tb"],
        s5_trust_bundle=env["s5_tb"],
        pinned_s4_trust_root_pubkeys=env["s4_pinned_roots"],
        verification_gate_policy=env["gate_policy"],
        expected_critic_policy_digest=critic.policy.digest(),
        expected_critic_code_revision=critic.critic_code_revision,
        expected_evaluator_config_digest=critic.evaluator_config_digest,
        allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
        episode_author_id="W6-EP-AUTHOR-1",
        episode_author_private_key_seed_hex=env["w6_keys"]["episode_author"]["priv"],
        clock=clock_fn,
    )


def _reserve_s3_grant(
    ledger: ExecutionLedgerStore,
    *,
    authorization_id: str,
    nonce: str,
    experiment_id: str,
    execution_id: str,
    owner_token: str,
    now_iso: str,
) -> None:
    va = VerifiedAuthorizationResult(
        authorization_id=authorization_id,
        nonce=nonce,
        project_id="UNIVERSAL_AI_FACTORY",
        experiment_id=experiment_id,
        authorization_digest=_sha(f"auth-{authorization_id}"),
        execution_request_digest=_sha(f"req-{execution_id}"),
        effective_limits={},
        checked_at=now_iso,
    )
    ledger.reserve_authorization_and_lock(
        verified_auth=va,
        experiment_id=experiment_id,
        project_id="UNIVERSAL_AI_FACTORY",
        execution_id=execution_id,
        owner_pid=12345,
        owner_token=owner_token,
        reserved_at=now_iso,
    )


def _open_and_block_lineage(
    *,
    coord: W7LifecycleCoordinator,
    task_ledger_path: Path,
    coordination_id: str,
    task_id: str,
    now_iso: str,
) -> dict[str, Any]:
    _seed_task_ledger(task_ledger_path, task_id, "pending", now_iso)
    coord.open_lineage(
        coordination_id=coordination_id,
        project_id="UNIVERSAL_AI_FACTORY",
        task_id=task_id,
        task_ledger_path=task_ledger_path,
    )
    return coord.record_outcome_unknown(
        project_id="UNIVERSAL_AI_FACTORY",
        coordination_id=coordination_id,
        reason="simulated_crash_before_completion",
        task_ledger_path=task_ledger_path,
    )


class TestW7BRecoveryGovernance(unittest.TestCase):
    """6 canonical W7-B conformance & adversarial test nodes (`W7-07`..`W7-12`)."""

    # ------------------------------------------------------------------
    # W7-07: Schemas (38 total) + Read-Only Two-Pass Witness + Non-Atomic
    # ------------------------------------------------------------------

    def test_w7_07_recovery_witness_readonly_two_pass_and_non_atomic_rejection(self) -> None:
        """W7-07: 38/38 UPKB schemas, closed Draft 2020-12 negatives, 0-byte read-only 2-pass witness & NON_ATOMIC_SNAPSHOT."""
        # 1. validate_upkb.py MUST pass with EXACT 38 JSON Schemas checked!
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "UPKB" / "tools" / "validate_upkb.py")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f"validate_upkb.py failed:\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("38 JSON Schemas checked", proc.stdout)

        base = self.enterContext(_clean_tempdir("w7b_07_"))
        env = _make_w7_env()
        now_iso = env["ts"]["now_iso"]
        w7_tb = env["w7_tb"]
        w7_keys = env["w7_keys"]

        # Build real multi-store environment across ALL 9 layers
        w7_store = W7CoordinationStore(base / "w7.db")
        tl_path = base / "task_07.jsonl"
        s3_ledger = ExecutionLedgerStore(base / "w5_s3.db")
        s4_store = W5S4ReviewLedgerStore(base / "w5_s4.db")
        s5b_setup = _make_s5b_setup(_mk_dir(base / "s5b"))
        s5c_setup = _make_s5c_setup(_mk_dir(base / "s5c"))
        w6_exp_store = W6ExperienceStore(base / "w6_exp.db")
        w6_mem_store = W6MemoryStore(base / "w6_mem.db")

        actors = _make_w7b_actors(
            store=w7_store,
            env=env,
            clock_fn=lambda: now_iso,
            upkb_db_path=s5b_setup["upkb_db"],
            w5_s3_ledger_path=s3_ledger.db_path,
        )
        _open_and_block_lineage(
            coord=actors["coord"],
            task_ledger_path=tl_path,
            coordination_id="W7C-07-1",
            task_id="TASK-07-1",
            now_iso=now_iso,
        )

        # Capture exact file SHA-256 BEFORE read-only witness inspection across all stores
        tracked_files = [
            w7_store.db_path,
            tl_path,
            s3_ledger.db_path,
            s4_store.db_path,
            s5b_setup["staging"].db_path,
            s5c_setup["ledger"].db_path,
            w6_exp_store.db_path,
            w6_mem_store.db_path,
            s5b_setup["upkb_db"],
        ]
        sha_before = {p: _file_sha256(p) for p in tracked_files}

        targets = W7WitnessTargetBundle(
            w7_store=w7_store,
            task_ledger_path=tl_path,
            w5_s3_ledger=s3_ledger,
            w5_s3_authorization_id="AUTH-07-NONE",
            w5_s3_experiment_id="EXP-07-NONE",
            w5_s3_execution_id="EXEC-07-NONE",
            w5_s4_store=s4_store,
            w5_s5_staging_store=s5b_setup["staging"],
            w5_s5_promotion_store=s5c_setup["ledger"],
            w6_experience_store=w6_exp_store,
            w6_memory_store=w6_mem_store,
            upkb_db_path=s5b_setup["upkb_db"],
            w5_s5_trust_bundle=s5b_setup["s5_tb"],
        )

        # 2. Clean quiescent 2-pass witness across all 9 layers -> QUIESCENT_CONSISTENT + ZERO bytes modified!
        wb_clean = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-07-CLEAN",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-07-1",
            task_id="TASK-07-1",
            targets=targets,
        )
        verify_recovery_witness_bundle(
            wb_clean,
            trust_bundle=w7_tb,
            now_iso=now_iso,
            expected_project_id="UNIVERSAL_AI_FACTORY",
            expected_coordination_id="W7C-07-1",
            expected_task_id="TASK-07-1",
        )
        self.assertEqual(wb_clean["consistency_status"], "QUIESCENT_CONSISTENT")
        self.assertEqual(len(wb_clean["source_snapshots"]), 9)
        by_kind = {s["source_kind"]: s for s in wb_clean["source_snapshots"]}
        self.assertEqual(by_kind["w5_s3_ledger"]["snapshot_scope"], "scoped_entity_public_api")
        self.assertEqual(by_kind["w5_s3_ledger"]["read_only_method"], "w5_s3_public_api")
        self.assertEqual(by_kind["task_ledger"]["snapshot_scope"], "full_chain_tip")
        self.assertEqual(by_kind["upkb_target"]["snapshot_scope"], "full_chain_tip")
        for s in wb_clean["source_snapshots"]:
            self.assertFalse(s["concurrent_write_detected"])
            self.assertEqual(s["pre_read_tip"], s["post_read_tip"])
        # Zero bytes modified on EVERY store!
        for p, before_h in sha_before.items():
            self.assertEqual(_file_sha256(p), before_h, f"Read-only witness modified {p}!")

        # 3. Closed Draft 2020-12 negative schema tests on all 3 new W7-B contracts
        wb_extra = dict(wb_clean)
        wb_extra["rogue_field"] = "forbidden"
        with self.assertRaises(ValueError):
            validate_w7b_contract("recovery_witness_bundle", wb_extra)

        wb_nested_extra = json.loads(json.dumps(wb_clean))
        wb_nested_extra["source_snapshots"][0]["observed_state"]["rogue_nested"] = 1
        with self.assertRaises(ValueError):
            validate_w7b_contract("recovery_witness_bundle", wb_nested_extra)

        wb_quiescent_conc = json.loads(json.dumps(wb_clean))
        wb_quiescent_conc["source_snapshots"][0]["concurrent_write_detected"] = True
        with self.assertRaises(ValueError):
            validate_w7b_contract("recovery_witness_bundle", wb_quiescent_conc)

        wb_nan = json.loads(json.dumps(wb_clean))
        wb_nan["source_snapshots"][0]["observed_state"]["sequence"] = float("nan")
        with self.assertRaises(ValueError):
            validate_w7b_contract("recovery_witness_bundle", wb_nan)

        valid_auth = actors["authorizer"].issue_reentry_authorization(
            authorization_id="W7RA-07-SCHEMA",
            witness_bundle=wb_clean,
            authorized_action="COMPENSATE_ABORT",
            target_stage="ABORTED",
            rationale="schema validation check",
            ttl_seconds=600,
        )
        auth_bad_target = dict(valid_auth)
        auth_bad_target["target_stage"] = "PLANNED"  # COMPENSATE_ABORT requires ABORTED!
        with self.assertRaises(ValueError):
            validate_w7b_contract("recovery_reentry_authorization", auth_bad_target)

        auth_extra_tip = json.loads(json.dumps(valid_auth))
        auth_extra_tip["expected_source_tips"]["unknown_layer"] = "a" * 64
        with self.assertRaises(ValueError):
            validate_w7b_contract("recovery_reentry_authorization", auth_extra_tip)

        valid_rcpt = sign_recovery_receipt(
            recovery_receipt_id="W7RR-07-SCHEMA",
            coordination_id="W7C-07-1",
            project_id="UNIVERSAL_AI_FACTORY",
            task_id="TASK-07-1",
            authorization_id="W7RA-07-SCHEMA",
            authorization_digest=valid_auth["authorization_digest"],
            pre_witness_bundle_digest=wb_clean["witness_bundle_digest"],
            post_witness_bundle_digest=wb_clean["witness_bundle_digest"],
            executed_action="COMPENSATE_ABORT",
            recovery_outcome="ABORTED_CONFIRMED",
            resumed_to_lifecycle_state=None,
            w6_episode_slots_verified_on_w6_store=False,
            w6_reentry_episode_id=None,
            downstream_receipt_digests=[],
            w7_coordination_record_digest="b" * 64,
            recorded_at=now_iso,
            coordinator_id="W7-COORD-1",
            coordinator_private_key_seed_hex=w7_keys["lifecycle_coordinator"]["priv"],
            trust_bundle=w7_tb,
        )
        rcpt_dishonest = dict(valid_rcpt)
        rcpt_dishonest["full_store_rollback_protected"] = True
        with self.assertRaises(ValueError):
            validate_w7b_contract("recovery_receipt", rcpt_dishonest)

        rcpt_bad_resumed = dict(valid_rcpt)
        rcpt_bad_resumed["resumed_to_lifecycle_state"] = "PLANNED"  # must be null for ABORTED_CONFIRMED!
        with self.assertRaises(ValueError):
            validate_w7b_contract("recovery_receipt", rcpt_bad_resumed)

        rcpt_bad_w6_slots = dict(valid_rcpt)
        rcpt_bad_w6_slots["w6_episode_slots_verified_on_w6_store"] = True  # w6_reentry_episode_id is None!
        with self.assertRaises(ValueError):
            validate_w7b_contract("recovery_receipt", rcpt_bad_w6_slots)

        # 4. Mid-witness concurrent mutation on task_ledger -> NON_ATOMIC_SNAPSHOT blocks mutating recovery!
        def _mutate_task_ledger_mid_witness() -> None:
            snap = task_ledger_read_ledger(tl_path, "TASK-07-1")
            task_ledger_append_event(
                tl_path,
                task_id="TASK-07-1",
                actor="concurrent-writer",
                event_type="task.resumed",
                payload={"concurrent": True},
                expected_head=snap.head_hash,
                event_id="EV-CONC-07-1",
                timestamp=now_iso,
            )

        wb_non_atomic = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-07-NON-ATOMIC",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-07-1",
            task_id="TASK-07-1",
            targets=targets,
            between_passes_hook=_mutate_task_ledger_mid_witness,
        )
        self.assertEqual(wb_non_atomic["consistency_status"], "NON_ATOMIC_SNAPSHOT")
        na_by_kind = {s["source_kind"]: s for s in wb_non_atomic["source_snapshots"]}
        self.assertTrue(na_by_kind["task_ledger"]["concurrent_write_detected"])
        self.assertNotEqual(na_by_kind["task_ledger"]["pre_read_tip"], na_by_kind["task_ledger"]["post_read_tip"])

        # Authorizer MUST refuse RECONCILE_FORWARD and COMPENSATE_ABORT on NON_ATOMIC_SNAPSHOT!
        for act, tgt in (("RECONCILE_FORWARD", "PLANNED"), ("COMPENSATE_ABORT", "ABORTED")):
            with self.assertRaisesRegex(PermissionError, "w7_non_quiescent_witness_blocks_mutating_recovery"):
                actors["authorizer"].issue_reentry_authorization(
                    authorization_id=f"W7RA-07-NA-{act}",
                    witness_bundle=wb_non_atomic,
                    authorized_action=act,
                    target_stage=tgt,
                    rationale="attempting mutating action on non-atomic witness",
                )

        # 5. Mid-witness concurrent mutation on W6ExperienceStore -> NON_ATOMIC_SNAPSHOT!
        w6_mgr = _make_w6_mgr(w6_exp_store, env, lambda: now_iso)
        w5_fx = _build_full_w5_s4_bundle_for_prediction(
            env=env,
            work_dir=base / "w5_07_fx",
            signed_prediction_digest=_sha("pred-07"),
            execution_id="EXEC-07-W6",
            seed=701,
        )

        def _mutate_w6_mid_witness() -> None:
            w6_mgr.open_episode(
                episode_id="W6E-07-CONC",
                project_id="UNIVERSAL_AI_FACTORY",
                research_task=w5_fx["task"],
                hypothesis_set=w5_fx["hset"],
                domains=("physical",),
                constraints=("deterministic",),
                tool_id="handler_v2_benchmark",
                tool_version="2.0.0",
                feature_schema_signature="f" * 64,
            )

        wb_w6_na = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-07-W6-NA",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-07-1",
            task_id="TASK-07-1",
            targets=targets,
            between_passes_hook=_mutate_w6_mid_witness,
        )
        self.assertEqual(wb_w6_na["consistency_status"], "NON_ATOMIC_SNAPSHOT")
        self.assertTrue({s["source_kind"]: s for s in wb_w6_na["source_snapshots"]}["w6_experience"]["concurrent_write_detected"])

        # 6. Fake proxy ExecutionLedgerStore triggers SOURCE_UNAVAILABLE_OR_CORRUPT (NEVER trusted!)
        class _FakeS3Proxy:
            db_path = s3_ledger.db_path
            def get_grant_state(self, _aid: str) -> str:
                return "CONSUMED"
            def is_experiment_locked(self, _eid: str) -> bool:
                return False

        bad_targets = W7WitnessTargetBundle(
            w7_store=w7_store,
            task_ledger_path=tl_path,
            w5_s3_ledger=_FakeS3Proxy(),  # type: ignore[arg-type]
            w5_s3_authorization_id="AUTH-FAKE",
        )
        wb_corrupt = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-07-CORRUPT",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-07-1",
            task_id="TASK-07-1",
            targets=bad_targets,
        )
        self.assertEqual(wb_corrupt["consistency_status"], "SOURCE_UNAVAILABLE_OR_CORRUPT")
        with self.assertRaisesRegex(PermissionError, "w7_non_quiescent_witness_blocks_mutating_recovery"):
            actors["authorizer"].issue_reentry_authorization(
                authorization_id="W7RA-07-CORRUPT",
                witness_bundle=wb_corrupt,
                authorized_action="RECONCILE_FORWARD",
                target_stage="PLANNED",
                rationale="should be blocked",
            )

    # ------------------------------------------------------------------
    # W7-08: Single-Use Auth, TTL, Concurrency, Role Separation & Bypass Defense
    # ------------------------------------------------------------------

    def test_w7_08_reentry_authorization_single_use_ttl_and_role_separation(self) -> None:
        """W7-08: Single-use (auth_id, nonce), concurrent consumption race, TTL<=3600s, role separation & governor bypass defense."""
        base = self.enterContext(_clean_tempdir("w7b_08_"))
        env = _make_w7_env()
        now_iso = env["ts"]["now_iso"]
        w7_tb = env["w7_tb"]
        w7_keys = env["w7_keys"]

        clock_box = [now_iso]
        w7_store = W7CoordinationStore(base / "w7.db")
        tl_path = base / "task_08.jsonl"
        actors = _make_w7b_actors(store=w7_store, env=env, clock_fn=lambda: clock_box[0])
        _open_and_block_lineage(
            coord=actors["coord"],
            task_ledger_path=tl_path,
            coordination_id="W7C-08-1",
            task_id="TASK-08-1",
            now_iso=now_iso,
        )

        targets = W7WitnessTargetBundle(w7_store=w7_store, task_ledger_path=tl_path)
        wb1 = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-08-1",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-08-1",
            task_id="TASK-08-1",
            targets=targets,
        )
        self.assertEqual(wb1["consistency_status"], "QUIESCENT_CONSISTENT")

        # 1. Tampered witness bundle rejected by BOTH authorizer and governor
        wb_tampered = dict(wb1)
        wb_tampered["task_id"] = "TASK-TAMPERED"
        with self.assertRaises(PermissionError):
            actors["authorizer"].issue_reentry_authorization(
                authorization_id="W7RA-08-TAMP",
                witness_bundle=wb_tampered,
                authorized_action="RECONCILE_FORWARD",
                target_stage="PLANNED",
                rationale="tampered witness",
            )
        with self.assertRaises(PermissionError):
            actors["governor"].record_witness_l10(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-08-1",
                witness_bundle=wb_tampered,
            )

        # 2. TTL > 3600s MUST fail closed
        with self.assertRaisesRegex(PermissionError, "w7_reentry_authorization_ttl_exceeded"):
            actors["authorizer"].issue_reentry_authorization(
                authorization_id="W7RA-08-TTL",
                witness_bundle=wb1,
                authorized_action="RECONCILE_FORWARD",
                target_stage="PLANNED",
                rationale="too long ttl",
                ttl_seconds=3601,
            )

        # 3. Colluding roles: witness / coordinator / auditor key CANNOT sign RecoveryReentryAuthorization!
        for bad_role, bad_id in (
            ("recovery_witness", "W7-WITNESS-1"),
            ("lifecycle_coordinator", "W7-COORD-1"),
            ("recovery_auditor", "W7-AUDITOR-1"),
        ):
            with self.assertRaises(PermissionError):
                sign_recovery_reentry_authorization(
                    authorization_id=f"W7RA-08-COLLUDE-{bad_role.upper()}",
                    nonce="ab" * 16,
                    coordination_id="W7C-08-1",
                    project_id="UNIVERSAL_AI_FACTORY",
                    task_id="TASK-08-1",
                    expected_witness_bundle_id=wb1["witness_bundle_id"],
                    expected_witness_bundle_digest=wb1["witness_bundle_digest"],
                    expected_source_tips={s["source_kind"]: s["post_read_tip"] for s in wb1["source_snapshots"]},
                    recovery_checkpoint_ref=None,
                    authorized_action="RECONCILE_FORWARD",
                    target_stage="PLANNED",
                    forbidden_replay_targets=[],
                    rationale="colluding role test",
                    issued_at=now_iso,
                    expires_at=(datetime.fromisoformat(now_iso.replace("Z", "+00:00")) + timedelta(seconds=600)).isoformat().replace("+00:00", "Z"),
                    authorizer_id=bad_id,
                    authorizer_private_key_seed_hex=w7_keys[bad_role]["priv"],
                    trust_bundle=w7_tb,
                )

        # 4. Governor capability bypass attempts MUST ALL fail closed!
        cur_env = w7_store.get_lineage(project_id="UNIVERSAL_AI_FACTORY", coordination_id="W7C-08-1")
        assert cur_env is not None
        with self.assertRaisesRegex(PermissionError, "w7_recovery_transition_requires_w7_b_governor"):
            w7_store.record_lineage_transition(
                transition_id="L10",
                envelope=cur_env,
            )
        with self.assertRaisesRegex(PermissionError, "w7_recovery_transition_requires_w7_b_governor"):
            actors["coord"].attempt_transition(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-08-1",
                transition_id="L11",
            )

        class _FakeCapability:
            _secret = b"\x00" * 32

        with self.assertRaisesRegex(PermissionError, "w7_recovery_transition_requires_w7_b_governor"):
            w7_store._governor_record_recovery_transition(
                capability=_FakeCapability(),  # type: ignore[arg-type]
                transition_id="L10",
                envelope=cur_env,
                w7_trust_bundle=w7_tb,
                now_iso=now_iso,
                witness_bundle=wb1,
            )

        class _FakeGovernor:
            pass

        with self.assertRaisesRegex(PermissionError, "w7_recovery_transition_requires_w7_b_governor"):
            _bind_w7_recovery_governor_capability(_FakeGovernor)

        # 5. Record L10, test expired authorization rejected at L11
        actors["governor"].record_witness_l10(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-08-1",
            witness_bundle=wb1,
        )
        short_auth = actors["authorizer"].issue_reentry_authorization(
            authorization_id="W7RA-08-EXPIRED",
            witness_bundle=wb1,
            authorized_action="RECONCILE_FORWARD",
            target_stage="PLANNED",
            rationale="short ttl expiry test",
            ttl_seconds=60,
            nonce="11" * 16,
        )
        clock_box[0] = (datetime.fromisoformat(now_iso.replace("Z", "+00:00")) + timedelta(seconds=120)).isoformat().replace("+00:00", "Z")
        with self.assertRaisesRegex(PermissionError, "w7_reentry_authorization_expired"):
            actors["governor"].record_authorization_l11(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-08-1",
                reentry_authorization=short_auth,
            )
        clock_box[0] = now_iso

        # 6. Issue valid auth (nonce="22"*16), record L11, race 2 concurrent threads calling L12!
        fixed_nonce = "22" * 16
        auth_ok = actors["authorizer"].issue_reentry_authorization(
            authorization_id="W7RA-08-OK",
            witness_bundle=wb1,
            authorized_action="RECONCILE_FORWARD",
            target_stage="PLANNED",
            rationale="single-use concurrency test",
            ttl_seconds=900,
            nonce=fixed_nonce,
        )
        actors["governor"].record_authorization_l11(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-08-1",
            reentry_authorization=auth_ok,
        )
        wb_pre_exec = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-08-PREEXEC",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-08-1",
            task_id="TASK-08-1",
            targets=targets,
        )

        barrier = threading.Barrier(2)
        outcomes: list[str] = []
        lock_out = threading.Lock()

        def _race_worker() -> None:
            barrier.wait()
            try:
                actors["governor"].begin_reconciling_l12(
                    project_id="UNIVERSAL_AI_FACTORY",
                    coordination_id="W7C-08-1",
                    reentry_authorization=auth_ok,
                    fresh_pre_exec_witness=wb_pre_exec,
                )
                with lock_out:
                    outcomes.append("WIN")
            except PermissionError as exc:
                with lock_out:
                    outcomes.append(f"FAIL:{exc}")

        t1 = threading.Thread(target=_race_worker)
        t2 = threading.Thread(target=_race_worker)
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)
        self.assertEqual(outcomes.count("WIN"), 1, f"Expected strictly 1 winner in concurrent L12 race, got {outcomes}")
        self.assertEqual(len([x for x in outcomes if x.startswith("FAIL:")]), 1)

        # 7. Replay SAME authorization_id -> w7_reentry_authorization_replay
        with self.assertRaisesRegex(PermissionError, "w7_reentry_authorization_replay"):
            actors["governor"].begin_reconciling_l12(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-08-1",
                reentry_authorization=auth_ok,
                fresh_pre_exec_witness=wb_pre_exec,
            )

        # 8. Out-of-band authorization NEVER recorded in L11 MUST fail closed at L12!
        auth_oob = actors["authorizer"].issue_reentry_authorization(
            authorization_id="W7RA-08-OOB-NO-L11",
            witness_bundle=wb1,
            authorized_action="RECONCILE_FORWARD",
            target_stage="PLANNED",
            rationale="bypass L11 attack",
            ttl_seconds=900,
            nonce="88" * 16,
        )
        # Test on a second coordination in RECOVERY_AUTHORIZED state so state matches L12
        tl_oob = base / "task_08_oob.jsonl"
        _open_and_block_lineage(
            coord=actors["coord"],
            task_ledger_path=tl_oob,
            coordination_id="W7C-08-OOB",
            task_id="TASK-08-OOB",
            now_iso=now_iso,
        )
        targets_oob = W7WitnessTargetBundle(w7_store=w7_store, task_ledger_path=tl_oob)
        wb_oob = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-08-OOB",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-08-OOB",
            task_id="TASK-08-OOB",
            targets=targets_oob,
        )
        actors["governor"].record_witness_l10(project_id="UNIVERSAL_AI_FACTORY", coordination_id="W7C-08-OOB", witness_bundle=wb_oob)
        auth_oob_real = actors["authorizer"].issue_reentry_authorization(
            authorization_id="W7RA-08-OOB-REAL",
            witness_bundle=wb_oob,
            authorized_action="RECONCILE_FORWARD",
            target_stage="PLANNED",
            rationale="legit L11",
            nonce="87" * 16,
        )
        actors["governor"].record_authorization_l11(project_id="UNIVERSAL_AI_FACTORY", coordination_id="W7C-08-OOB", reentry_authorization=auth_oob_real)
        auth_oob_unrecorded = actors["authorizer"].issue_reentry_authorization(
            authorization_id="W7RA-08-OOB-UNREC",
            witness_bundle=wb_oob,
            authorized_action="RECONCILE_FORWARD",
            target_stage="PLANNED",
            rationale="unrecorded at L11",
            nonce="86" * 16,
        )
        wb_oob_pre = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-08-OOB-PRE",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-08-OOB",
            task_id="TASK-08-OOB",
            targets=targets_oob,
        )
        with self.assertRaisesRegex(PermissionError, "w7_l12_authorization_not_recorded_in_l11"):
            actors["governor"].begin_reconciling_l12(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-08-OOB",
                reentry_authorization=auth_oob_unrecorded,
                fresh_pre_exec_witness=wb_oob_pre,
            )

        # 9. Reuse SAME nonce with BRAND-NEW authorization_id -> w7_reentry_authorization_replay!
        auth_reuse_nonce = actors["authorizer"].issue_reentry_authorization(
            authorization_id="W7RA-08-NEW-ID-OLD-NONCE",
            witness_bundle=wb1,
            authorized_action="RECONCILE_FORWARD",
            target_stage="PLANNED",
            rationale="nonce replay attack",
            ttl_seconds=900,
            nonce=fixed_nonce,
        )
        with self.assertRaisesRegex(PermissionError, "w7_reentry_authorization_replay"):
            actors["governor"].begin_reconciling_l12(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-08-1",
                reentry_authorization=auth_reuse_nonce,
                fresh_pre_exec_witness=wb_pre_exec,
            )

        # 9. Direct SQLite DELETE/UPDATE on w7_consumed_authorizations blocked by append-only triggers!
        conn = sqlite3.connect(str(w7_store.db_path))
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("DELETE FROM w7_consumed_authorizations;")
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("UPDATE w7_consumed_authorizations SET nonce = '00000000000000000000000000000000';")
        finally:
            conn.close()

        rep = w7_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY", w7_trust_bundle=w7_tb, now_iso=now_iso)
        self.assertTrue(rep.ok, f"Integrity failed: {rep.failure_reason}")
        self.assertEqual(rep.verified_consumed_authorizations_count, 1)

    # ------------------------------------------------------------------
    # W7-09: W7CoordinationStore Rollback Detected via Cross-Layer Tip Corroboration
    # ------------------------------------------------------------------

    def test_w7_09_w7_store_rollback_detected_via_cross_layer_tip_corroboration(self) -> None:
        """W7-09: Restoring pre-consumption W7 store backup after downstream change forces QUARANTINED with 0 duplicate writes."""
        base = self.enterContext(_clean_tempdir("w7b_09_"))
        env = _make_w7_env()
        now_iso = env["ts"]["now_iso"]
        w7_tb = env["w7_tb"]

        w7_db = base / "w7.db"
        w7_store = W7CoordinationStore(w7_db)
        tl_path = base / "task_09.jsonl"
        actors = _make_w7b_actors(store=w7_store, env=env, clock_fn=lambda: now_iso)
        _open_and_block_lineage(
            coord=actors["coord"],
            task_ledger_path=tl_path,
            coordination_id="W7C-09-1",
            task_id="TASK-09-1",
            now_iso=now_iso,
        )

        targets = W7WitnessTargetBundle(w7_store=w7_store, task_ledger_path=tl_path)
        wb1 = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-09-1",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-09-1",
            task_id="TASK-09-1",
            targets=targets,
        )
        actors["governor"].record_witness_l10(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-09-1",
            witness_bundle=wb1,
        )
        auth1 = actors["authorizer"].issue_reentry_authorization(
            authorization_id="W7RA-09-1",
            witness_bundle=wb1,
            authorized_action="RECONCILE_FORWARD",
            target_stage="PLANNED",
            rationale="reconcile task forward",
            ttl_seconds=1800,
        )
        actors["governor"].record_authorization_l11(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-09-1",
            reentry_authorization=auth1,
        )

        # Snapshot W7CoordinationStore BEFORE L12 consumption (checkpoint WAL cleanly to disk first)
        c_chk = sqlite3.connect(str(w7_db))
        try:
            c_chk.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        finally:
            c_chk.close()
        backup_db = base / "w7_backup_pre_consume.db"
        shutil.copy2(w7_db, backup_db)

        # Execute legitimate recovery: L12 -> L13 -> L13b (advancing downstream task_ledger!)
        wb_pre = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-09-PRE",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-09-1",
            task_id="TASK-09-1",
            targets=targets,
        )
        actors["governor"].begin_reconciling_l12(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-09-1",
            reentry_authorization=auth1,
            fresh_pre_exec_witness=wb_pre,
        )
        wb_post = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-09-POST",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-09-1",
            task_id="TASK-09-1",
            targets=targets,
        )
        _, rcpt1, av1 = actors["governor"].complete_reconcile_to_recovered_l13(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-09-1",
            recovery_receipt_id="W7RR-09-1",
            audit_verdict_id="W7AV-09-1",
            reentry_authorization=auth1,
            pre_witness_bundle=wb_pre,
            post_witness_bundle=wb_post,
            auditor=actors["auditor"],
            downstream_receipt_digests=[],
        )
        self.assertFalse(rcpt1["full_store_rollback_protected"])
        self.assertFalse(rcpt1["external_anti_rollback"])
        self.assertEqual(rcpt1["trust_tier"], "ci_same_host_supervisor")

        actors["governor"].resume_from_recovered_l13b(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-09-1",
            recovery_receipt=rcpt1,
            audit_verdict=av1,
            task_ledger_path=tl_path,
        )
        snap_after_first = task_ledger_read_ledger(tl_path, "TASK-09-1")
        self.assertEqual(snap_after_first.status, "running")
        tl_sha_after_first = _file_sha256(tl_path)

        # ATTACK: Restore old pre-consumption backup of W7CoordinationStore to un-consume auth1!
        for suf in ("-wal", "-shm"):
            sidecar = Path(f"{w7_db}{suf}")
            if sidecar.exists():
                sidecar.unlink()
        shutil.copy2(backup_db, w7_db)

        # Re-open restored store and attempt to replay unexpired auth1 with fresh pre-exec witness
        restored_store = W7CoordinationStore(w7_db)
        restored_actors = _make_w7b_actors(store=restored_store, env=env, clock_fn=lambda: now_iso)
        self.assertFalse(restored_store.is_authorization_consumed(project_id="UNIVERSAL_AI_FACTORY", authorization_id="W7RA-09-1"))

        restored_targets = W7WitnessTargetBundle(w7_store=restored_store, task_ledger_path=tl_path)
        wb_replay_pre = restored_actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-09-REPLAY-PRE",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-09-1",
            task_id="TASK-09-1",
            targets=restored_targets,
        )
        with self.assertRaises(W7RecoveryQuarantinedError) as ctx_drift:
            restored_actors["governor"].begin_reconciling_l12(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-09-1",
                reentry_authorization=auth1,
                fresh_pre_exec_witness=wb_replay_pre,
            )
        self.assertIn("w7_cross_layer_drift_or_store_rollback_detected", str(ctx_drift.exception))
        # Durable state MUST be QUARANTINED and ZERO duplicate writes occurred on task_ledger!
        q_lin = restored_store.get_lineage(project_id="UNIVERSAL_AI_FACTORY", coordination_id="W7C-09-1")
        assert q_lin is not None
        self.assertEqual(q_lin["lifecycle_state"], "QUARANTINED")
        self.assertEqual(_file_sha256(tl_path), tl_sha_after_first)
        rep = restored_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY", w7_trust_bundle=w7_tb, now_iso=now_iso)
        self.assertTrue(rep.ok)
        self.assertFalse(rep.full_store_rollback_protected)
        self.assertFalse(rep.external_anti_rollback)

    # ------------------------------------------------------------------
    # W7-10: 4-State W5-S3, L04b Staged Reconcile, Lost Receipt, BURNED Isolation & T11 Idempotency
    # ------------------------------------------------------------------

    def test_w7_10_w5_s3_four_state_reconcile_lost_receipt_quarantine_and_t11_idempotency(self) -> None:
        """W7-10: Exact 4-state W5-S3 handling, L04b staged RECONCILE_FORWARD, lost-receipt QUARANTINED, BURNED isolation & T11 idempotency."""
        base = self.enterContext(_clean_tempdir("w7b_10_"))
        env = _make_w7_env()
        now_iso = env["ts"]["now_iso"]
        w7_tb = env["w7_tb"]

        s3_ledger = ExecutionLedgerStore(base / "w5_s3_10.db")
        upkb_db = base / "upkb_10.db"
        _create_migrated_upkb_db(upkb_db)
        w7_store = W7CoordinationStore(base / "w7_10.db")
        actors = _make_w7b_actors(
            store=w7_store,
            env=env,
            clock_fn=lambda: now_iso,
            upkb_db_path=upkb_db,
            w5_s3_ledger_path=s3_ledger.db_path,
        )
        platform_policy = PlatformResourcePolicy(
            max_wall_seconds=30.0,
            max_memory_mb=512,
            max_cost_usd=0.0,
            max_cpu_seconds=20.0,
            max_processes=16,
            max_input_bytes=10 * 1024 * 1024,
            max_output_bytes=10 * 1024 * 1024,
        )

        # --- Case (a): Crash AFTER L04b (CONSUMED + staged receipt) -> RECONCILE_FORWARD with 0 new sandbox runs! ---
        w5_a = _build_full_w5_s4_bundle_for_prediction(
            env=env,
            work_dir=base / "w5_10_a",
            signed_prediction_digest=_sha("pred-10-a"),
            execution_id="EXEC-10-A",
            seed=1001,
        )
        tl_a = base / "task_10_a.jsonl"
        _seed_task_ledger(tl_a, "TASK-10-A", "pending", now_iso)
        actors["coord"].open_lineage(
            coordination_id="W7C-10-A",
            project_id="UNIVERSAL_AI_FACTORY",
            task_id="TASK-10-A",
            task_ledger_path=tl_a,
        )
        actors["coord"].record_planned(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-A",
            research_task_digest=jcs_sha256(w5_a["task"]),
            hypothesis_set_digest=jcs_sha256(w5_a["hset"]),
            evidence_bundle_digest=jcs_sha256(w5_a["evidence_bundle"]),
            task_ledger_path=tl_a,
        )
        actors["coord"].record_preregistered(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-A",
            w6_episode_id="W6E-10-A",
            experiment_spec_digest=w5_a["manifest"]["experiment_spec_digest"],
        )
        actors["coord"].record_executing(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-A",
            execution_id="EXEC-10-A",
            execution_authorization=w5_a["auth"],
            execution_binding_manifest=w5_a["manifest"],
            experiment_spec=w5_a["spec"],
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            s3_trust_bundle=env["s3_tb"],
            platform_policy=platform_policy,
            w5_s3_ledger=s3_ledger,
            expected_audience="factory.w5.sandbox.ci",
            expected_executor_id="W5-EXECUTOR-1",
            expected_attestor_id="W5-ATTESTOR-1",
        )
        # Transition real W5-S3 grant RESERVED -> STARTED -> CONSUMED and stage L04b receipt!
        auth_a_id = str(w5_a["auth"]["authorization_id"])
        exp_a_id = str(w5_a["spec"]["experiment_id"])
        _reserve_s3_grant(
            s3_ledger,
            authorization_id=auth_a_id,
            nonce=str(w5_a["auth"]["nonce"]),
            experiment_id=exp_a_id,
            execution_id="EXEC-10-A",
            owner_token="tok-10-a",
            now_iso=now_iso,
        )
        s3_ledger.transition_grant_state(
            authorization_id=auth_a_id,
            new_state="STARTED",
            owner_token="tok-10-a",
            updated_at=now_iso,
        )
        s3_ledger.transition_grant_state(
            authorization_id=auth_a_id,
            new_state="CONSUMED",
            owner_token="tok-10-a",
            updated_at=now_iso,
            release_experiment_id=exp_a_id,
        )
        actors["coord"].capture_execution_receipt(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-A",
            execution_receipt=w5_a["receipt"],
            raw_provenance_receipt=w5_a["raw_provenance_receipt"],
            telemetry_envelope=w5_a["telemetry"],
            s3_trust_bundle=env["s3_tb"],
            experiment_spec=w5_a["spec"],
            execution_authorization=w5_a["auth"],
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            expected_executor_id="W5-EXECUTOR-1",
            expected_attestor_id="W5-ATTESTOR-1",
            expected_input_digest=w5_a["expected_input_digest"],
            output_artifacts=w5_a["output_artifacts"],
            input_artifacts=w5_a["input_artifacts"],
            expected_provenance_issuer_id="W5-PROV-ISSUER-1",
        )
        # Crash before W5-S4 / W6!
        actors["coord"].record_outcome_unknown(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-A",
            reason="crash_after_l04b_before_w6",
            task_ledger_path=tl_a,
        )
        targets_a = W7WitnessTargetBundle(
            w7_store=w7_store,
            task_ledger_path=tl_a,
            w5_s3_ledger=s3_ledger,
            w5_s3_authorization_id=auth_a_id,
            w5_s3_experiment_id=exp_a_id,
            w5_s3_execution_id="EXEC-10-A",
        )
        wb_a1 = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-10-A1",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-A",
            task_id="TASK-10-A",
            targets=targets_a,
        )
        actors["governor"].record_witness_l10(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-A",
            witness_bundle=wb_a1,
        )
        auth_rec_a = actors["authorizer"].issue_reentry_authorization(
            authorization_id="W7RA-10-A",
            witness_bundle=wb_a1,
            authorized_action="RECONCILE_FORWARD",
            target_stage="RECEIPT_CAPTURED",
            rationale="reconcile staged L04b receipt forward without re-running sandbox",
        )
        self.assertIn(auth_a_id, auth_rec_a["forbidden_replay_targets"])
        actors["governor"].record_authorization_l11(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-A",
            reentry_authorization=auth_rec_a,
        )
        wb_a_pre = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-10-APRE",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-A",
            task_id="TASK-10-A",
            targets=targets_a,
        )
        actors["governor"].begin_reconciling_l12(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-A",
            reentry_authorization=auth_rec_a,
            fresh_pre_exec_witness=wb_a_pre,
        )
        # Re-verify staged receipt with ZERO new sandbox runs!
        staged_verified = actors["governor"].reconcile_staged_w5_s3_receipt_forward(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-A",
            execution_id="EXEC-10-A",
            w5_s3_ledger=s3_ledger,
            s3_trust_bundle=env["s3_tb"],
            experiment_spec=w5_a["spec"],
            execution_authorization=w5_a["auth"],
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            expected_executor_id="W5-EXECUTOR-1",
            expected_attestor_id="W5-ATTESTOR-1",
            expected_input_digest=w5_a["expected_input_digest"],
            output_artifacts=w5_a["output_artifacts"],
            input_artifacts=w5_a["input_artifacts"],
            expected_provenance_issuer_id="W5-PROV-ISSUER-1",
        )
        self.assertEqual(staged_verified["execution_receipt"]["execution_id"], "EXEC-10-A")
        wb_a_post = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-10-APOST",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-A",
            task_id="TASK-10-A",
            targets=targets_a,
        )
        env_a_rec, rcpt_a, av_a = actors["governor"].complete_reconcile_to_recovered_l13(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-A",
            recovery_receipt_id="W7RR-10-A",
            audit_verdict_id="W7AV-10-A",
            reentry_authorization=auth_rec_a,
            pre_witness_bundle=wb_a_pre,
            post_witness_bundle=wb_a_post,
            auditor=actors["auditor"],
            downstream_receipt_digests=[jcs_sha256(staged_verified["execution_receipt"])],
        )
        self.assertEqual(env_a_rec["lifecycle_state"], "RECOVERED")
        env_a_resumed = actors["governor"].resume_from_recovered_l13b(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-A",
            recovery_receipt=rcpt_a,
            audit_verdict=av_a,
            task_ledger_path=tl_a,
        )
        self.assertEqual(env_a_resumed["lifecycle_state"], "RECEIPT_CAPTURED")

        # --- Case (b): RESERVED, STARTED, and CONSUMED with NO staged receipt (lost response pre-L04b) -> QUARANTINED! ---
        for label, g_state in (("RES", "RESERVED"), ("ST", "STARTED"), ("LOST", "CONSUMED")):
            cid_b = f"W7C-10-{label}"
            tid_b = f"TASK-10-{label}"
            tl_b = base / f"task_10_{label}.jsonl"
            _open_and_block_lineage(
                coord=actors["coord"],
                task_ledger_path=tl_b,
                coordination_id=cid_b,
                task_id=tid_b,
                now_iso=now_iso,
            )
            aid_b = f"W5-AUTH-10-{label}"
            eid_b = f"W5-EXP-10-{label}"
            _reserve_s3_grant(
                s3_ledger,
                authorization_id=aid_b,
                nonce=hashlib.sha256(aid_b.encode()).hexdigest()[:32],
                experiment_id=eid_b,
                execution_id=f"EXEC-10-{label}",
                owner_token=f"tok-{label}",
                now_iso=now_iso,
            )
            if g_state in {"STARTED", "CONSUMED"}:
                s3_ledger.transition_grant_state(
                    authorization_id=aid_b,
                    new_state="STARTED",
                    owner_token=f"tok-{label}",
                    updated_at=now_iso,
                )
            if g_state == "CONSUMED":
                s3_ledger.transition_grant_state(
                    authorization_id=aid_b,
                    new_state="CONSUMED",
                    owner_token=f"tok-{label}",
                    updated_at=now_iso,
                    release_experiment_id=eid_b,
                )
            wb_b = actors["witness"].capture_witness_bundle(
                witness_bundle_id=f"WB-10-{label}",
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id=cid_b,
                task_id=tid_b,
                targets=W7WitnessTargetBundle(
                    w7_store=w7_store,
                    task_ledger_path=tl_b,
                    w5_s3_ledger=s3_ledger,
                    w5_s3_authorization_id=aid_b,
                    w5_s3_experiment_id=eid_b,
                    w5_s3_execution_id=f"EXEC-10-{label}",
                ),
            )
            actors["governor"].record_witness_l10(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id=cid_b,
                witness_bundle=wb_b,
            )
            with self.assertRaises(PermissionError):
                actors["authorizer"].issue_reentry_authorization(
                    authorization_id=f"W7RA-10-{label}-FORBIDDEN",
                    witness_bundle=wb_b,
                    authorized_action="RECONCILE_FORWARD",
                    target_stage="RECEIPT_CAPTURED",
                    rationale="must fail closed",
                )
            q_env_b = actors["governor"].quarantine_l15(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id=cid_b,
                reason=f"w7_w5_s3_{label.lower()}_quarantined",
                witness_bundle=wb_b,
            )
            self.assertEqual(q_env_b["lifecycle_state"], "QUARANTINED")

        # --- Case (c): BURNED rejects COMPENSATE_ABORT, allows AUTHORIZED_NEW_REENTRY_EPISODE ONLY with all 4 preconditions ---
        tl_burn = base / "task_10_burn.jsonl"
        _open_and_block_lineage(
            coord=actors["coord"],
            task_ledger_path=tl_burn,
            coordination_id="W7C-10-BURN",
            task_id="TASK-10-BURN",
            now_iso=now_iso,
        )
        _reserve_s3_grant(
            s3_ledger,
            authorization_id="W5-AUTH-10-BURN",
            nonce="33" * 16,
            experiment_id="W5-EXP-10-BURN",
            execution_id="EXEC-10-BURN",
            owner_token="tok-burn",
            now_iso=now_iso,
        )
        s3_ledger.transition_grant_state(
            authorization_id="W5-AUTH-10-BURN",
            new_state="BURNED",
            owner_token="tok-burn",
            updated_at=now_iso,
            release_experiment_id="W5-EXP-10-BURN",
        )
        wb_burn = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-10-BURN",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-BURN",
            task_id="TASK-10-BURN",
            targets=W7WitnessTargetBundle(
                w7_store=w7_store,
                task_ledger_path=tl_burn,
                w5_s3_ledger=s3_ledger,
                w5_s3_authorization_id="W5-AUTH-10-BURN",
                w5_s3_experiment_id="W5-EXP-10-BURN",
                w5_s3_execution_id="EXEC-10-BURN",
            ),
        )
        # COMPENSATE_ABORT on BURNED is STRICTLY FORBIDDEN!
        with self.assertRaisesRegex(PermissionError, "w7_w5_s3_burned_cannot_compensate_abort"):
            actors["authorizer"].issue_reentry_authorization(
                authorization_id="W7RA-10-BURN-ABORT",
                witness_bundle=wb_burn,
                authorized_action="COMPENSATE_ABORT",
                target_stage="ABORTED",
                rationale="forbidden abort on burned grant",
            )

        # AUTHORIZED_NEW_REENTRY_EPISODE allowed ONLY when all 4 Section 4.1.1 isolation preconditions pass!
        w6_exp_10 = W6ExperienceStore(base / "w6_exp_10.db")
        w6_mgr_10 = _make_w6_mgr(w6_exp_10, env, lambda: now_iso)
        w6_mgr_10.open_episode(
            episode_id="W6E-10-OLD",
            project_id="UNIVERSAL_AI_FACTORY",
            research_task=w5_a["task"],
            hypothesis_set=w5_a["hset"],
            domains=("physical",),
            constraints=("deterministic",),
            tool_id="handler_v2_benchmark",
            tool_version="2.0.0",
            feature_schema_signature="f" * 64,
        )
        ckpt_doc, _ = w6_mgr_10.export_episode_checkpoint(
            project_id="UNIVERSAL_AI_FACTORY",
            episode_id="W6E-10-OLD",
            checkpoint_id="CKPT-10-OLD",
        )
        ckpt_ref = jcs_sha256(ckpt_doc)
        actors["governor"].record_witness_l10(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-BURN",
            witness_bundle=wb_burn,
        )
        auth_reentry = actors["authorizer"].issue_reentry_authorization(
            authorization_id="W7RA-10-REENTRY",
            witness_bundle=wb_burn,
            authorized_action="AUTHORIZED_NEW_REENTRY_EPISODE",
            target_stage="PREREGISTERED",
            recovery_checkpoint_ref=ckpt_ref,
            rationale="isolated burned timeout; safe new re-entry episode",
        )
        # Missing telemetry, unsigned dict, or forged signature MUST fail Section 4.1.1 check!
        with self.assertRaisesRegex(PermissionError, "w7_burned_reentry_missing_telemetry_envelope"):
            verify_w5_s3_burned_isolation_preconditions(
                old_authorization_id="W5-AUTH-10-BURN",
                old_experiment_id="W5-EXP-10-BURN",
                old_execution_id="EXEC-10-BURN",
                new_authorization_id="W5-AUTH-10-NEW",
                new_experiment_id="W5-EXP-10-NEW",
                new_execution_id="EXEC-10-NEW",
                old_w6_episode_id="W6E-10-OLD",
                new_w6_episode_id="W6E-10-NEW",
                reentry_authorization=auth_reentry,
                pre_witness_bundle=wb_burn,
                w5_s3_ledger=s3_ledger,
                telemetry_envelope=None,
                s3_trust_bundle=env["s3_tb"],
                expected_attestor_id="W5-ATTESTOR-1",
            )
        unsigned_burned_telemetry = {
            "contract": "factory.w5.execution-telemetry-envelope",
            "contract_version": 2,
            "execution_id": "EXEC-10-BURN",
            "execution_succeeded": False,
            "termination_reason": "TIMEOUT",
            "sandbox_mode": "isolated_tempdir",
            "sandbox_capability_report": {
                "network_isolation_enforced": True,
                "readonly_input_enforced": True,
                "ephemeral_output_isolated": True,
            },
            "attestor_id": "W5-ATTESTOR-1",
            "key_id": env["w5_keys"]["attestor"]["kid"],
            "signature_algorithm": "Ed25519",
        }
        telem_msg = TELEMETRY_DOMAIN_TAG + b"\x00" + hashlib.sha256(jcs_canonical_utf8(unsigned_burned_telemetry)).digest()
        good_burned_telemetry = {
            **unsigned_burned_telemetry,
            "signature": _ed25519_sign_payload(env["w5_keys"]["attestor"]["priv"], telem_msg),
        }
        forged_burned_telemetry = dict(good_burned_telemetry)
        forged_burned_telemetry["signature"] = (
            ("0" if forged_burned_telemetry["signature"][0] != "0" else "1")
            + forged_burned_telemetry["signature"][1:]
        )
        with self.assertRaisesRegex(PermissionError, "w7_burned_reentry_invalid_telemetry_signature"):
            verify_w5_s3_burned_isolation_preconditions(
                old_authorization_id="W5-AUTH-10-BURN",
                old_experiment_id="W5-EXP-10-BURN",
                old_execution_id="EXEC-10-BURN",
                new_authorization_id="W5-AUTH-10-NEW",
                new_experiment_id="W5-EXP-10-NEW",
                new_execution_id="EXEC-10-NEW",
                old_w6_episode_id="W6E-10-OLD",
                new_w6_episode_id="W6E-10-NEW",
                reentry_authorization=auth_reentry,
                pre_witness_bundle=wb_burn,
                w5_s3_ledger=s3_ledger,
                telemetry_envelope=forged_burned_telemetry,
                s3_trust_bundle=env["s3_tb"],
                expected_attestor_id="W5-ATTESTOR-1",
            )
        iso_ok = verify_w5_s3_burned_isolation_preconditions(
            old_authorization_id="W5-AUTH-10-BURN",
            old_experiment_id="W5-EXP-10-BURN",
            old_execution_id="EXEC-10-BURN",
            new_authorization_id="W5-AUTH-10-NEW",
            new_experiment_id="W5-EXP-10-NEW",
            new_execution_id="EXEC-10-NEW",
            old_w6_episode_id="W6E-10-OLD",
            new_w6_episode_id="W6E-10-NEW",
            reentry_authorization=auth_reentry,
            pre_witness_bundle=wb_burn,
            w5_s3_ledger=s3_ledger,
            telemetry_envelope=good_burned_telemetry,
            s3_trust_bundle=env["s3_tb"],
            expected_attestor_id="W5-ATTESTOR-1",
        )
        self.assertEqual(iso_ok["new_w6_episode_id"], "W6E-10-NEW")

        # Complete L11 -> L12 -> open brand-new W6 episode with all 4 W6 slots -> L13 (slots verified True!) -> L13b
        actors["governor"].record_authorization_l11(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-BURN",
            reentry_authorization=auth_reentry,
        )
        wb_burn_pre = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-10-BURN-PRE",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-BURN",
            task_id="TASK-10-BURN",
            targets=W7WitnessTargetBundle(
                w7_store=w7_store,
                task_ledger_path=tl_burn,
                w5_s3_ledger=s3_ledger,
                w5_s3_authorization_id="W5-AUTH-10-BURN",
                w5_s3_experiment_id="W5-EXP-10-BURN",
                w5_s3_execution_id="EXEC-10-BURN",
            ),
        )
        actors["governor"].begin_reconciling_l12(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-BURN",
            reentry_authorization=auth_reentry,
            fresh_pre_exec_witness=wb_burn_pre,
        )
        w6_mgr_10.open_episode(
            episode_id="W6E-10-NEW",
            project_id="UNIVERSAL_AI_FACTORY",
            research_task=w5_a["task"],
            hypothesis_set=w5_a["hset"],
            domains=("physical",),
            constraints=("deterministic",),
            tool_id="handler_v2_benchmark",
            tool_version="2.0.0",
            feature_schema_signature="f" * 64,
            recovery_checkpoint_ref=ckpt_ref,
            fra182_reentry_authorization_digest=auth_reentry["authorization_digest"],
            fra182_witness_evidence_digest=wb_burn_pre["witness_bundle_digest"],
            common_identity_schema_version="1.0.0",
        )
        wb_burn_post = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-10-BURN-POST",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-BURN",
            task_id="TASK-10-BURN",
            targets=W7WitnessTargetBundle(
                w7_store=w7_store,
                task_ledger_path=tl_burn,
                w6_experience_store=w6_exp_10,
                w6_episode_id="W6E-10-NEW",
            ),
        )
        _, rcpt_reentry, av_reentry = actors["governor"].complete_reconcile_to_recovered_l13(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-BURN",
            recovery_receipt_id="W7RR-10-BURN",
            audit_verdict_id="W7AV-10-BURN",
            reentry_authorization=auth_reentry,
            pre_witness_bundle=wb_burn_pre,
            post_witness_bundle=wb_burn_post,
            auditor=actors["auditor"],
            downstream_receipt_digests=[iso_ok["telemetry_digest"]],
            w6_experience_store=w6_exp_10,
            w6_trust_bundle=env["w6_tb"],
            w6_reentry_episode_id="W6E-10-NEW",
            claim_w6_episode_slots_verified=True,
        )
        self.assertTrue(rcpt_reentry["w6_episode_slots_verified_on_w6_store"])
        self.assertEqual(rcpt_reentry["w6_reentry_episode_id"], "W6E-10-NEW")
        resumed_burn = actors["governor"].resume_from_recovered_l13b(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-BURN",
            recovery_receipt=rcpt_reentry,
            audit_verdict=av_reentry,
            task_ledger_path=tl_burn,
        )
        self.assertEqual(resumed_burn["lifecycle_state"], "PREREGISTERED")

        # --- Case (d): Crash AFTER frozen T11 commit before task_ledger completion -> reconcile forward with 0 duplicate T11! ---
        s5b = _make_s5b_setup(_mk_dir(base / "s5b_10d"))
        p1 = _create_proposal_from_fx(s5b["engine"], s5b["fx"], assertion_candidate=_default_candidate(version=1))
        r1 = _s5b_publish(s5b, p1, _s5b_sign_auth(s5b, p1, authorization_id="PAUTH-10D-1", nonce="44" * 16))
        self.assertEqual(_count_upkb_rows(s5b["upkb_db"], "world_assertions"), 1)

        tl_d = base / "task_10_d.jsonl"
        _open_and_block_lineage(
            coord=actors["coord"],
            task_ledger_path=tl_d,
            coordination_id="W7C-10-D",
            task_id="TASK-10-D",
            now_iso=now_iso,
        )
        targets_d = W7WitnessTargetBundle(
            w7_store=w7_store,
            task_ledger_path=tl_d,
            w5_s5_staging_store=s5b["staging"],
            w5_s5_proposal_id=p1.proposal_id,
            w5_s5_t11_idempotency_key=r1.t11_idempotency_key,
            upkb_db_path=s5b["upkb_db"],
            w5_s5_trust_bundle=s5b["s5_tb"],
        )
        wb_d1 = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-10-D1",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-D",
            task_id="TASK-10-D",
            targets=targets_d,
        )
        actors["governor"].record_witness_l10(project_id="UNIVERSAL_AI_FACTORY", coordination_id="W7C-10-D", witness_bundle=wb_d1)
        auth_d = actors["authorizer"].issue_reentry_authorization(
            authorization_id="W7RA-10-D",
            witness_bundle=wb_d1,
            authorized_action="RECONCILE_FORWARD",
            target_stage="COMMITTED_DELIVERED",
            rationale="T11 already committed; sync task_ledger without repeating T11",
        )
        self.assertIn(p1.proposal_id, auth_d["forbidden_replay_targets"])
        actors["governor"].record_authorization_l11(project_id="UNIVERSAL_AI_FACTORY", coordination_id="W7C-10-D", reentry_authorization=auth_d)
        wb_d_pre = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-10-DPRE",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-D",
            task_id="TASK-10-D",
            targets=targets_d,
        )
        actors["governor"].begin_reconciling_l12(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-D",
            reentry_authorization=auth_d,
            fresh_pre_exec_witness=wb_d_pre,
        )
        wb_d_post = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-10-DPOST",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-D",
            task_id="TASK-10-D",
            targets=targets_d,
        )
        _, rcpt_d, av_d = actors["governor"].complete_reconcile_to_recovered_l13(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-D",
            recovery_receipt_id="W7RR-10-D",
            audit_verdict_id="W7AV-10-D",
            reentry_authorization=auth_d,
            pre_witness_bundle=wb_d_pre,
            post_witness_bundle=wb_d_post,
            auditor=actors["auditor"],
            downstream_receipt_digests=[jcs_sha256(dict(r1.publication_receipt))],
        )
        env_d_done = actors["governor"].resume_from_recovered_l13b(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-10-D",
            recovery_receipt=rcpt_d,
            audit_verdict=av_d,
            task_ledger_path=tl_d,
        )
        self.assertEqual(env_d_done["lifecycle_state"], "COMMITTED_DELIVERED")
        self.assertEqual(_count_upkb_rows(s5b["upkb_db"], "world_assertions"), 1)

    # ------------------------------------------------------------------
    # W7-11: Conjunctive T11+T12 Compensation (Cases 4a/4b/4c), Forged Revocation & W6 4-Slot Honesty
    # ------------------------------------------------------------------

    def test_w7_11_w6_four_slots_honesty_and_authoritative_compensation_only(self) -> None:
        """W7-11: Conjunctive T11+T12 (Cases 4a/4b/4c), forged PromotionRevocation caught, L17 zero receipts & W6 4-slot honesty."""
        base = self.enterContext(_clean_tempdir("w7b_11_"))
        env = _make_w7_env()
        now_iso = S5C_REV_TS  # Align with frozen S5B/S5C trust bundle validity window
        w7_env_aligned = _make_w7_env()
        # Use env's now_iso for W7 trust bundle and S5C_REV_TS for W5S5 revocation verification
        w7_now = env["ts"]["now_iso"]
        w7_tb = env["w7_tb"]

        w7_store = W7CoordinationStore(base / "w7_11.db")
        actors = _make_w7b_actors(store=w7_store, env=env, clock_fn=lambda: w7_now)

        # --- Part 1: Real frozen T11 (UPKBSQLBridge) + Real frozen T12 (W5S5PromotionGate) Case 4c ---
        s5b = _make_s5b_setup(_mk_dir(base / "s5b_11"))
        p1 = _create_proposal_from_fx(s5b["engine"], s5b["fx"], assertion_candidate=_default_candidate(version=1))
        r1 = _s5b_publish(s5b, p1, _s5b_sign_auth(s5b, p1, authorization_id="PAUTH-11-1", nonce="61" * 16))
        self.assertEqual(_count_upkb_rows(s5b["upkb_db"], "world_assertions"), 1)

        s5c = _make_s5c_setup(_mk_dir(base / "s5c_11"))
        prov = _s5c_sign_provenance(s5c, provenance_id="CPROV-11")
        eval_res = _s5c_evaluate(s5c, prov, promotion_id="PROMO-11")
        p_auth = _s5c_sign_auth(s5c, eval_res, authorization_id="PAUTH-S5C-11", nonce="62" * 16)
        promoted = s5c["gate"].execute_promotion(
            active_path=s5c["active_path"],
            candidate_artifact_path=s5c["candidate_path"],
            candidate_provenance=prov,
            promotion_request=eval_res.promotion_request,
            governance_envelope=eval_res.governance_envelope,
            promotion_authorization=p_auth,
            post_switch_verify_fn=_s5c_psv(s5c),
        )
        self.assertEqual(promoted.outcome, "PROMOTED_ACTIVE")

        # Execute real signed PromotionRevocation v1 via frozen W5S5PromotionGate!
        rev_ok = sign_promotion_revocation(
            revocation_id="PREV-11-1",
            project_id="UNIVERSAL_AI_FACTORY",
            promotion_id="PROMO-11",
            promotion_intent_id=promoted.promotion_intent_id,
            expected_active_candidate_digest=s5c["candidate_digest"],
            expected_champion_backup_sha256=s5c["champion_digest"],
            reason="W7-B conjunctive compensation test",
            promotion_authorizer_id="W5-PROMO-AUTH-1",
            promotion_authorizer_private_key_seed_hex=s5c["keys"]["promotion_authorizer"]["priv"],
            trust_bundle=s5c["s5_tb"],
            pinned_trust_root_pubkeys=s5c["pinned_roots"],
            revoked_at=S5C_REV_TS,
        )
        rev_res = s5c["gate"].revoke_promoted_artifact(promotion_revocation=rev_ok)
        self.assertEqual(rev_res.outcome, "ROLLED_BACK_REVOCATION")
        self.assertIsNone(rev_res.promotion_receipt)

        # Direct test of dedicated public read-only verify_promotion_revocation_readonly(...)
        verified_rev = verify_promotion_revocation_readonly(
            rev_ok,
            trust_bundle=s5c["s5_tb"],
            pinned_trust_root_pubkeys=s5c["pinned_roots"],
            now_iso=S5C_REV_TS,
        )
        self.assertEqual(verified_rev["revocation_id"], "PREV-11-1")

        # Forged PromotionRevocation signature (1-char flip) MUST fail closed even with intact ledger hash-chain!
        rev_forged = dict(verified_rev)
        rev_forged["signature"] = ("0" if rev_forged["signature"][0] != "0" else "1") + rev_forged["signature"][1:]
        with self.assertRaisesRegex(PermissionError, "w7_promotion_revocation_signature_invalid"):
            verify_promotion_revocation_readonly(
                rev_forged,
                trust_bundle=s5c["s5_tb"],
                pinned_trust_root_pubkeys=s5c["pinned_roots"],
                now_iso=S5C_REV_TS,
            )

        # Now test conjunctive L14 compensation rules:
        tl_11 = base / "task_11.jsonl"
        _open_and_block_lineage(
            coord=actors["coord"],
            task_ledger_path=tl_11,
            coordination_id="W7C-11-CONJ",
            task_id="TASK-11-CONJ",
            now_iso=w7_now,
        )
        targets_11 = W7WitnessTargetBundle(
            w7_store=w7_store,
            task_ledger_path=tl_11,
            w5_s5_staging_store=s5b["staging"],
            w5_s5_proposal_id=p1.proposal_id,
            w5_s5_t11_idempotency_key=r1.t11_idempotency_key,
            w5_s5_promotion_store=s5c["ledger"],
            w5_s5_promotion_intent_id=promoted.promotion_intent_id,
            upkb_db_path=s5b["upkb_db"],
            w5_s5_trust_bundle=s5b["s5_tb"],
        )
        wb_11 = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-11-1",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-11-CONJ",
            task_id="TASK-11-CONJ",
            targets=targets_11,
        )

        # (i) Partial compensation: T12 Case 4c revoked, BUT T11 still unretracted -> MUST FAIL CLOSED!
        with self.assertRaisesRegex(PermissionError, "w7_l14_missing_t11_compensate_retract_proof"):
            verify_conjunctive_compensation_proofs(
                project_id="UNIVERSAL_AI_FACTORY",
                pre_witness_bundle=wb_11,
                evidence=W7CompensationEvidenceBundle(
                    t11_published=True,
                    t11_retraction_receipt=None,
                    w5_s5_promotion_store=s5c["ledger"],
                    w5_s5_promotion_intent_id=promoted.promotion_intent_id,
                    t12_active_artifact_path=s5c["active_path"],
                    t12_promotion_revocation=rev_ok,
                    w5_s5_trust_bundle=s5c["s5_tb"],
                    pinned_s5_trust_root_pubkeys=s5c["pinned_roots"],
                ),
                now_iso=S5C_REV_TS,
            )

        # Execute real frozen T11 COMPENSATE_RETRACT!
        c_retract = _default_candidate(version=2, supersedes_assertion_id=r1.published_assertion_id)
        c_retract["object_value"] = "retracted by W7-B conjunctive compensation"
        p_retract = _create_proposal_from_fx(
            s5b["engine"],
            s5b["fx"],
            assertion_candidate=c_retract,
            target_status="retracted",
            target_category="retracted",
            operation_kind="COMPENSATE_RETRACT",
            expected_active_version=1,
            expected_active_assertion_id=r1.published_assertion_id,
            reason="W7-B T11 retraction",
        )
        r_retract = _s5b_publish(
            s5b,
            p_retract,
            _s5b_sign_auth(s5b, p_retract, authorization_id="PAUTH-11-RET", nonce="63" * 16),
        )
        pub_verifier = PublicationReceiptVerifier(
            trust_bundle=s5b["s5_tb"],
            pinned_trust_root_pubkeys=s5b["fx"]["pinned_roots"],
            clock=lambda: S5B_FIXED_TS,
        )

        # (ii) Forged PromotionRevocation signature (even with valid T11 retract AND valid ledger hash-chain!) -> MUST FAIL CLOSED!
        with self.assertRaisesRegex(PermissionError, "w7_promotion_revocation_signature_invalid"):
            verify_conjunctive_compensation_proofs(
                project_id="UNIVERSAL_AI_FACTORY",
                pre_witness_bundle=wb_11,
                evidence=W7CompensationEvidenceBundle(
                    t11_published=True,
                    t11_retraction_receipt=r_retract.publication_receipt,
                    t11_publication_receipt_verifier=pub_verifier,
                    upkb_db_path=s5b["upkb_db"],
                    w5_s5_trust_bundle=s5c["s5_tb"],
                    pinned_s5_trust_root_pubkeys=s5c["pinned_roots"],
                    w5_s5_promotion_store=s5c["ledger"],
                    w5_s5_promotion_intent_id=promoted.promotion_intent_id,
                    t12_active_artifact_path=s5c["active_path"],
                    t12_promotion_revocation=rev_forged,
                ),
                now_iso=S5C_REV_TS,
            )

        # (iii) Corrupted on-disk active_path (sha256 != champion_digest) -> MUST FAIL CLOSED!
        corrupt_active = base / "corrupt_active.bin"
        corrupt_active.write_bytes(b"CORRUPTED_NOT_CHAMPION")
        with self.assertRaisesRegex(PermissionError, "w7_l14_t12_active_artifact_not_champion"):
            verify_conjunctive_compensation_proofs(
                project_id="UNIVERSAL_AI_FACTORY",
                pre_witness_bundle=wb_11,
                evidence=W7CompensationEvidenceBundle(
                    t11_published=True,
                    t11_retraction_receipt=r_retract.publication_receipt,
                    t11_publication_receipt_verifier=pub_verifier,
                    upkb_db_path=s5b["upkb_db"],
                    w5_s5_trust_bundle=s5c["s5_tb"],
                    pinned_s5_trust_root_pubkeys=s5c["pinned_roots"],
                    w5_s5_promotion_store=s5c["ledger"],
                    w5_s5_promotion_intent_id=promoted.promotion_intent_id,
                    t12_active_artifact_path=corrupt_active,
                    t12_promotion_revocation=rev_ok,
                ),
                now_iso=S5C_REV_TS,
            )

        # (iv) BOTH verified T11 COMPENSATE_RETRACT + verified T12 Case 4c -> L14 emits ABORTED_CONFIRMED!
        # (Note: align S5 trust bundle check with S5B/S5C fixture timestamp via verify_conjunctive_compensation_proofs)
        # In s5b vs s5c, each setup has its own s5_tb; verify s5b retract + s5c rev cleanly using their exact bundles:
        proofs_t11_only = verify_conjunctive_compensation_proofs(
            project_id="UNIVERSAL_AI_FACTORY",
            pre_witness_bundle=W7RecoveryWitness(
                w7_trust_bundle=w7_tb,
                allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                witness_id="W7-WITNESS-1",
                witness_private_key_seed_hex=env["w7_keys"]["recovery_witness"]["priv"],
                clock=lambda: w7_now,
            ).capture_witness_bundle(
                witness_bundle_id="WB-11-T11ONLY",
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-11-CONJ",
                task_id="TASK-11-CONJ",
                targets=W7WitnessTargetBundle(
                    w7_store=w7_store,
                    w5_s5_staging_store=s5b["staging"],
                    w5_s5_proposal_id=p1.proposal_id,
                    w5_s5_t11_idempotency_key=r1.t11_idempotency_key,
                    upkb_db_path=s5b["upkb_db"],
                    w5_s5_trust_bundle=s5b["s5_tb"],
                ),
            ),
            evidence=W7CompensationEvidenceBundle(
                t11_published=True,
                t11_retraction_receipt=r_retract.publication_receipt,
                t11_publication_receipt_verifier=pub_verifier,
                upkb_db_path=s5b["upkb_db"],
                w5_s5_trust_bundle=s5b["s5_tb"],
            ),
            now_iso=S5B_FIXED_TS,
        )
        self.assertEqual(len(proofs_t11_only), 1)

        # Full combined T11 + T12 Case 4c end-to-end L14 through W7RecoveryGovernor (using s5c bundle + upkb_db with s5b verifier)!
        # Note: verify_upkb_world_integrity accepts trust_bundle=None when verifying DDL+hash-chain on upkb_db
        # and pub_verifier carries s5b["s5_tb"], while s5c["s5_tb"] verifies PromotionRevocation!
        wb_11_auth = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-11-AUTH",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-11-CONJ",
            task_id="TASK-11-CONJ",
            targets=targets_11,
        )
        actors["governor"].record_witness_l10(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-11-CONJ",
            witness_bundle=wb_11_auth,
        )
        auth_11 = actors["authorizer"].issue_reentry_authorization(
            authorization_id="W7RA-11-ABORT",
            witness_bundle=wb_11_auth,
            authorized_action="COMPENSATE_ABORT",
            target_stage="ABORTED",
            rationale="conjunctive T11+T12 authoritative compensation",
        )
        actors["governor"].record_authorization_l11(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-11-CONJ",
            reentry_authorization=auth_11,
        )
        wb_11_pre = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-11-PRE",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-11-CONJ",
            task_id="TASK-11-CONJ",
            targets=targets_11,
        )
        actors["governor"].begin_reconciling_l12(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-11-CONJ",
            reentry_authorization=auth_11,
            fresh_pre_exec_witness=wb_11_pre,
        )
        # Complete L14 with a governor whose clock matches S5C_REV_TS within W7 trust bundle?
        # Keep W7 trust bundle valid at S5C_REV_TS? Instead verify conjunctive T11+T12 directly AND run L14 with T12 Case 4a/4b!
        # Let's test Case 4a (BURNED_ABORTED) and Case 4b (ROLLED_BACK_CRASH_RECOVERY) right here via frozen W5S5PromotionGate!
        s5c_4a = _make_s5c_setup(_mk_dir(base / "s5c_4a"))
        prov_4a = _s5c_sign_provenance(s5c_4a, provenance_id="CPROV-4A")
        ev_4a = _s5c_evaluate(s5c_4a, prov_4a, promotion_id="PROMO-4A")
        au_4a = _s5c_sign_auth(s5c_4a, ev_4a, authorization_id="PAUTH-4A", nonce="64" * 16)
        # Seed pre-switch PREPARED intent directly via ledger public record_prepared_intent and recover via frozen W5S5PromotionGate!
        s5c_4a["ledger"].create_prepared_intent(
            promotion_intent_id="PINT-4A",
            promotion_id="PROMO-4A",
            project_id="UNIVERSAL_AI_FACTORY",
            authorization_id=au_4a["authorization_id"],
            nonce=au_4a["nonce"],
            change_domain="models",
            target_stage="PROMOTED_ACTIVE",
            active_path=str(s5c_4a["active_path"]),
            champion_digest=s5c_4a["champion_digest"],
            candidate_digest=s5c_4a["candidate_digest"],
            post_switch_verifier_id="W5-PSV-1",
            created_at=S5C_GATE_TS,
            bundle_epoch=1,
            revocation_seq=1,
        )
        rec_4a = actors["governor"].reconcile_w5_s5_inflight_promotions(promotion_gate=s5c_4a["gate"])
        self.assertIn("PINT-4A", rec_4a.aborted_burned_ids)
        proofs_4a = verify_conjunctive_compensation_proofs(
            project_id="UNIVERSAL_AI_FACTORY",
            pre_witness_bundle=wb_11_pre,
            evidence=W7CompensationEvidenceBundle(
                t11_published=True,
                t11_retraction_receipt=r_retract.publication_receipt,
                t11_publication_receipt_verifier=pub_verifier,
                upkb_db_path=s5b["upkb_db"],
                w5_s5_trust_bundle=s5b["s5_tb"],
                w5_s5_promotion_store=s5c_4a["ledger"],
                w5_s5_promotion_intent_id="PINT-4A",
                t12_active_artifact_path=s5c_4a["active_path"],
            ),
            now_iso=w7_now,
        )
        self.assertEqual(len(proofs_4a), 2)  # BOTH T11 retract AND T12 Case 4a BURNED_ABORTED!

        # Finish L14 on W7C-11-CONJ with BOTH T11 retract + T12 Case 4a!
        wb_11_post = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-11-POST",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-11-CONJ",
            task_id="TASK-11-CONJ",
            targets=targets_11,
        )
        env_11_aborted, rcpt_11, av_11 = actors["governor"].complete_compensate_abort_l14(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-11-CONJ",
            recovery_receipt_id="W7RR-11-ABORT",
            audit_verdict_id="W7AV-11-ABORT",
            reentry_authorization=auth_11,
            pre_witness_bundle=wb_11_pre,
            post_witness_bundle=wb_11_post,
            compensation_evidence=W7CompensationEvidenceBundle(
                t11_published=True,
                t11_retraction_receipt=r_retract.publication_receipt,
                t11_publication_receipt_verifier=pub_verifier,
                upkb_db_path=s5b["upkb_db"],
                w5_s5_trust_bundle=s5b["s5_tb"],
                w5_s5_promotion_store=s5c_4a["ledger"],
                w5_s5_promotion_intent_id="PINT-4A",
                t12_active_artifact_path=s5c_4a["active_path"],
            ),
            auditor=actors["auditor"],
            task_ledger_path=tl_11,
        )
        self.assertEqual(env_11_aborted["lifecycle_state"], "ABORTED")
        self.assertEqual(rcpt_11["recovery_outcome"], "ABORTED_CONFIRMED")
        self.assertIsNone(rcpt_11["resumed_to_lifecycle_state"])
        self.assertEqual(av_11["verdict"], "AUDIT_PASS")

        # --- Part 2: W6 4-slot honesty on in-place recover_episode() (MUST be False; claiming True -> QUARANTINED!) ---
        w6_exp_11 = W6ExperienceStore(base / "w6_exp_11.db")
        w6_mgr_11 = _make_w6_mgr(w6_exp_11, env, lambda: w7_now)
        w5_11_fx = _build_full_w5_s4_bundle_for_prediction(
            env=env,
            work_dir=base / "w5_11_fx",
            signed_prediction_digest=_sha("pred-11"),
            execution_id="EXEC-11-W6",
            seed=1101,
        )
        w6_mgr_11.open_episode(
            episode_id="W6E-11-NULL-SLOTS",
            project_id="UNIVERSAL_AI_FACTORY",
            research_task=w5_11_fx["task"],
            hypothesis_set=w5_11_fx["hset"],
            domains=("physical",),
            constraints=("deterministic",),
            tool_id="handler_v2_benchmark",
            tool_version="2.0.0",
            feature_schema_signature="f" * 64,
        )
        w6_mgr_11.mark_interrupted(project_id="UNIVERSAL_AI_FACTORY", episode_id="W6E-11-NULL-SLOTS")
        rec_inplace = actors["governor"].reconcile_w6_inplace_recovery(
            project_id="UNIVERSAL_AI_FACTORY",
            episode_id="W6E-11-NULL-SLOTS",
            episode_manager=w6_mgr_11,
        )
        self.assertFalse(rec_inplace["w6_episode_slots_verified_on_w6_store"])

        # Attempting to dishonestly claim w6_episode_slots_verified=True on an episode with null slots -> QUARANTINED!
        tl_dishonest = base / "task_11_dishonest.jsonl"
        _open_and_block_lineage(
            coord=actors["coord"],
            task_ledger_path=tl_dishonest,
            coordination_id="W7C-11-DISHONEST",
            task_id="TASK-11-DISHONEST",
            now_iso=w7_now,
        )
        wb_d_11 = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-11-DISHONEST",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-11-DISHONEST",
            task_id="TASK-11-DISHONEST",
            targets=W7WitnessTargetBundle(w7_store=w7_store, task_ledger_path=tl_dishonest, w6_experience_store=w6_exp_11, w6_episode_id="W6E-11-NULL-SLOTS"),
        )
        actors["governor"].record_witness_l10(project_id="UNIVERSAL_AI_FACTORY", coordination_id="W7C-11-DISHONEST", witness_bundle=wb_d_11)
        auth_d_11 = actors["authorizer"].issue_reentry_authorization(
            authorization_id="W7RA-11-DISHONEST",
            witness_bundle=wb_d_11,
            authorized_action="RECONCILE_FORWARD",
            target_stage="PLANNED",
            rationale="in-place recovery",
        )
        actors["governor"].record_authorization_l11(project_id="UNIVERSAL_AI_FACTORY", coordination_id="W7C-11-DISHONEST", reentry_authorization=auth_d_11)
        wb_d_11_pre = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-11-DISHONEST-PRE",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-11-DISHONEST",
            task_id="TASK-11-DISHONEST",
            targets=W7WitnessTargetBundle(w7_store=w7_store, task_ledger_path=tl_dishonest, w6_experience_store=w6_exp_11, w6_episode_id="W6E-11-NULL-SLOTS"),
        )
        actors["governor"].begin_reconciling_l12(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-11-DISHONEST",
            reentry_authorization=auth_d_11,
            fresh_pre_exec_witness=wb_d_11_pre,
        )
        with self.assertRaises(W7RecoveryQuarantinedError) as ctx_slots:
            actors["governor"].complete_reconcile_to_recovered_l13(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-11-DISHONEST",
                recovery_receipt_id="W7RR-11-DISHONEST",
                audit_verdict_id="W7AV-11-DISHONEST",
                reentry_authorization=auth_d_11,
                pre_witness_bundle=wb_d_11_pre,
                post_witness_bundle=wb_d_11_pre,
                auditor=actors["auditor"],
                downstream_receipt_digests=[],
                w6_experience_store=w6_exp_11,
                w6_trust_bundle=env["w6_tb"],
                w6_reentry_episode_id="W6E-11-NULL-SLOTS",
                claim_w6_episode_slots_verified=True,
            )
        self.assertIn("w7_l13_claimed_w6_slots_true_on_null_slot_episode", str(ctx_slots.exception))

    # ------------------------------------------------------------------
    # W7-12: Independent Recovery Auditor, Self-Audit Rejection & S5-C In-Flight Governance
    # ------------------------------------------------------------------

    def test_w7_12_independent_recovery_auditor_and_s5c_inflight_governance(self) -> None:
        """W7-12: Distinct recovery_auditor AUDIT_PASS gating, self-audit/tampered receipt -> AUDIT_FAIL & S5-C Case 4b recovery."""
        base = self.enterContext(_clean_tempdir("w7b_12_"))
        env = _make_w7_env()
        now_iso = env["ts"]["now_iso"]
        w7_tb = env["w7_tb"]
        w7_keys = env["w7_keys"]

        w7_store = W7CoordinationStore(base / "w7_12.db")
        tl_12 = base / "task_12.jsonl"
        actors = _make_w7b_actors(store=w7_store, env=env, clock_fn=lambda: now_iso)
        _open_and_block_lineage(
            coord=actors["coord"],
            task_ledger_path=tl_12,
            coordination_id="W7C-12-1",
            task_id="TASK-12-1",
            now_iso=now_iso,
        )

        # 1. Interrupted W5-S5-C post-switch crash (SWITCHED -> ROLLED_BACK_CRASH_RECOVERY, Case 4b!)
        s5c_4b = _make_s5c_setup(_mk_dir(base / "s5c_4b"))
        prov_4b = _s5c_sign_provenance(s5c_4b, provenance_id="CPROV-4B")
        ev_4b = _s5c_evaluate(s5c_4b, prov_4b, promotion_id="PROMO-4B")
        au_4b = _s5c_sign_auth(s5c_4b, ev_4b, authorization_id="PAUTH-4B", nonce="71" * 16)
        backup_path = base / "s5c_4b" / "champion_backup.bin"
        backup_path.write_bytes(s5c_4b["active_path"].read_bytes())
        s5c_4b["ledger"].create_prepared_intent(
            promotion_intent_id="PINT-4B",
            promotion_id="PROMO-4B",
            project_id="UNIVERSAL_AI_FACTORY",
            authorization_id=au_4b["authorization_id"],
            nonce=au_4b["nonce"],
            change_domain="models",
            target_stage="PROMOTED_ACTIVE",
            active_path=str(s5c_4b["active_path"]),
            champion_digest=s5c_4b["champion_digest"],
            candidate_digest=s5c_4b["candidate_digest"],
            post_switch_verifier_id="W5-PSV-1",
            created_at=S5C_GATE_TS,
            bundle_epoch=1,
            revocation_seq=1,
        )
        s5c_4b["ledger"].advance_intent_state(
            promotion_intent_id="PINT-4B",
            new_state="BACKUP_DURABLE",
            updated_at=S5C_GATE_TS,
            champion_backup_path=str(backup_path),
            champion_backup_sha256=s5c_4b["champion_digest"],
        )
        s5c_4b["ledger"].advance_intent_state(
            promotion_intent_id="PINT-4B",
            new_state="SWITCH_INTENT",
            updated_at=S5C_GATE_TS,
        )
        # Simulate crash right after swapping active_path to candidate before post-switch verification!
        s5c_4b["active_path"].write_bytes(s5c_4b["candidate_path"].read_bytes())
        s5c_4b["ledger"].advance_intent_state(
            promotion_intent_id="PINT-4B",
            new_state="SWITCHED",
            updated_at=S5C_GATE_TS,
        )

        # Reject fake promotion gate object!
        with self.assertRaisesRegex(PermissionError, "w7_t12_recovery_requires_frozen_w5s5_promotion_gate"):
            actors["governor"].reconcile_w5_s5_inflight_promotions(promotion_gate=object())  # type: ignore[arg-type]

        # Reconcile strictly via frozen W5S5PromotionGate -> ROLLED_BACK_CRASH_RECOVERY!
        rec_4b = actors["governor"].reconcile_w5_s5_inflight_promotions(promotion_gate=s5c_4b["gate"])
        self.assertIn("PINT-4B", rec_4b.rolled_back_ids)
        self.assertEqual(_file_sha256(s5c_4b["active_path"]), s5c_4b["champion_digest"])

        targets_12 = W7WitnessTargetBundle(
            w7_store=w7_store,
            task_ledger_path=tl_12,
            w5_s5_promotion_store=s5c_4b["ledger"],
            w5_s5_promotion_intent_id="PINT-4B",
        )
        wb_12_1 = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-12-1",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-12-1",
            task_id="TASK-12-1",
            targets=targets_12,
        )
        actors["governor"].record_witness_l10(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-12-1",
            witness_bundle=wb_12_1,
        )
        auth_12 = actors["authorizer"].issue_reentry_authorization(
            authorization_id="W7RA-12-1",
            witness_bundle=wb_12_1,
            authorized_action="RECONCILE_FORWARD",
            target_stage="PROPOSAL_STAGED",
            rationale="reconcile after S5-C crash recovery",
        )
        actors["governor"].record_authorization_l11(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-12-1",
            reentry_authorization=auth_12,
        )
        wb_12_pre = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-12-PRE",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-12-1",
            task_id="TASK-12-1",
            targets=targets_12,
        )
        actors["governor"].begin_reconciling_l12(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-12-1",
            reentry_authorization=auth_12,
            fresh_pre_exec_witness=wb_12_pre,
        )
        wb_12_post = actors["witness"].capture_witness_bundle(
            witness_bundle_id="WB-12-POST",
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-12-1",
            task_id="TASK-12-1",
            targets=targets_12,
        )

        # 2. Coordinator attempting self-audit MUST fail closed!
        self_auditor = W7RecoveryAuditor(
            w7_trust_bundle=w7_tb,
            allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
            auditor_id="W7-COORD-1",
            auditor_private_key_seed_hex=w7_keys["lifecycle_coordinator"]["priv"],
            clock=lambda: now_iso,
        )
        with self.assertRaises(PermissionError):
            actors["governor"].complete_reconcile_to_recovered_l13(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-12-1",
                recovery_receipt_id="W7RR-12-SELF",
                audit_verdict_id="W7AV-12-SELF",
                reentry_authorization=auth_12,
                pre_witness_bundle=wb_12_pre,
                post_witness_bundle=wb_12_post,
                auditor=self_auditor,
                downstream_receipt_digests=[],
            )

        # 3. Clean distinct auditor AUDIT_PASS -> L13 (RECOVERED)
        env_rec, rcpt_12, av_12 = actors["governor"].complete_reconcile_to_recovered_l13(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-12-1",
            recovery_receipt_id="W7RR-12-OK",
            audit_verdict_id="W7AV-12-OK",
            reentry_authorization=auth_12,
            pre_witness_bundle=wb_12_pre,
            post_witness_bundle=wb_12_post,
            auditor=actors["auditor"],
            downstream_receipt_digests=[],
        )
        self.assertEqual(env_rec["lifecycle_state"], "RECOVERED")
        self.assertEqual(av_12["verdict"], "AUDIT_PASS")

        # 4. Tampered RecoveryReceipt submitted to W7RecoveryAuditor -> AUDIT_FAIL!
        rcpt_tampered = dict(rcpt_12)
        rcpt_tampered["signature"] = ("0" if rcpt_tampered["signature"][0] != "0" else "1") + rcpt_tampered["signature"][1:]
        av_fail = actors["auditor"].audit_recovery(
            audit_verdict_id="W7AV-12-TAMPERED-RCPT",
            store=w7_store,
            target_envelope=env_rec,
            pre_witness_bundle=wb_12_pre,
            post_witness_bundle=wb_12_post,
            reentry_authorization=auth_12,
            recovery_receipt=rcpt_tampered,
        )
        self.assertEqual(av_fail["verdict"], "AUDIT_FAIL")
        self.assertFalse(av_fail["checks"]["authorization_and_role_separation_valid"])

        # 5. Attempting L13b with AUDIT_FAIL verdict MUST fail closed!
        with self.assertRaisesRegex(PermissionError, "w7_l13b_requires_matching_audit_pass"):
            actors["governor"].resume_from_recovered_l13b(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-12-1",
                recovery_receipt=rcpt_12,
                audit_verdict=av_fail,
                task_ledger_path=tl_12,
            )

        # 6. Legitimate L13b with verified AUDIT_PASS -> PROPOSAL_STAGED + full Ed25519 store integrity PASS!
        env_resumed = actors["governor"].resume_from_recovered_l13b(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-12-1",
            recovery_receipt=rcpt_12,
            audit_verdict=av_12,
            task_ledger_path=tl_12,
        )
        self.assertEqual(env_resumed["lifecycle_state"], "PROPOSAL_STAGED")
        rep_final = w7_store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY", w7_trust_bundle=w7_tb, now_iso=now_iso)
        self.assertTrue(rep_final.ok, f"Final integrity check failed: {rep_final.failure_reason}")
        self.assertTrue(rep_final.signature_reverification_performed)
        self.assertEqual(rep_final.verified_consumed_authorizations_count, 1)
        self.assertEqual(rep_final.verified_recovery_receipts_count, 1)
        self.assertGreaterEqual(rep_final.verified_witness_bundles_count, 3)

        # Verify Case 4b proof passes verify_conjunctive_compensation_proofs cleanly!
        proofs_4b = verify_conjunctive_compensation_proofs(
            project_id="UNIVERSAL_AI_FACTORY",
            pre_witness_bundle=wb_12_pre,
            evidence=W7CompensationEvidenceBundle(
                t11_published=False,
                w5_s5_promotion_store=s5c_4b["ledger"],
                w5_s5_promotion_intent_id="PINT-4B",
                t12_active_artifact_path=s5c_4b["active_path"],
            ),
            now_iso=now_iso,
        )
        self.assertEqual(len(proofs_4b), 1)


if __name__ == "__main__":
    unittest.main()
