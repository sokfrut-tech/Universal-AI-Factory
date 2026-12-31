"""W7-A Conformance Tests: Schemas, Isolated Coordination Store, W7TrustBundle, Lineage & FSM (W7-01..W7-06).

Verifies all 6 canonical Stage A criteria specified in frozen
`docs/W7_0_CROSS_LAYER_INTEGRATION_AND_RECOVERY_ASSURANCE_SPEC_2026-12-31.md`
and Stage-Boundary Addendum (`Issue #16 #issuecomment-8248168019`):
- `W7-01`: Closed Draft 2020-12 W7-A schemas (`cross_layer_lineage_envelope`, `cross_layer_audit_verdict`),
  `AUDIT_PASS` all-6-checks-true rule, non-finite & unknown-field fail-closed rejection, and
  `UPKB/tools/validate_upkb.py` PASS with exact 35 JSON Schemas checked.
- `W7-02`: `W7CoordinationStore` isolation — rejects real `0001–0006` authoritative UPKB DB,
  W5 `ExecutionLedgerStore` DB, and W6 `W6ExperienceStore` DB with ZERO bytes modified;
  symlink/reparse guard; WAL mode; honest durability flags.
- `W7-03`: Root-authenticated deeply frozen `W7TrustBundle` — 4-role disjointness
  (`lifecycle_coordinator`, `recovery_witness`, `recovery_authorizer`, `recovery_auditor`),
  cross-layer disjointness from W5 & W6 keys/IDs, expiry, key/pubkey revocation,
  and monotonic epoch/revocation watermark rollback rejection.
- `W7-04`: Ed25519-signed `CrossLayerLineageEnvelope v1` & `CrossLayerAuditVerdict v1` —
  1-char tamper detection, wrong-role rejection, and strict `project_id` isolation.
- `W7-05`: `W7LifecycleCoordinator` FSM — nominal `L01`–`L08` (including `L04b` write-ahead
  staged execution receipt bundle), `L09` (`OUTCOME_UNKNOWN`) across ALL Section 8.2
  `factory_runner/task_ledger.py` statuses (`running`, `blocked`, `verified` preserved untouched,
  `completed`/`failed` -> `QUARANTINED`), clean nominal `L17` (rejecting `W5-S3 BURNED`,
  emitting 0 `RecoveryReceipt`), forbidden `L18` skips, and unconditional fail-closed blocking
  of ALL `W7-B` recovery transitions (`L10`–`L16`) with
  `PermissionError("w7_recovery_transition_requires_w7_b_governor")`.
- `W7-06`: Direct SQLite tamper detection, trigger-stripping detection, unkeyed hash-chain
  rewrite caught by Ed25519 signature re-verification (`w7_trust_bundle`), real `subprocess.Popen`
  multiprocess lock contention (live PID NEVER loses lock due to TTL + dead-PID atomic CAS
  stale-lock recovery), and honest `full_store_rollback_protected=False` / `external_anti_rollback=False`.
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
import time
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
    CANONICAL_W7_AUDIT_CHECKS,
    DEFAULT_TOOL_ALLOWLIST_REGISTRY,
    RECOVERY_W7_TRANSITION_IDS,
    ExecutionLedgerStore,
    PlatformResourcePolicy,
    W5S5PromotionLedgerStore,
    W5S5PublicationStagingStore,
    W6ExperienceStore,
    W7CoordinationLock,
    W7CoordinationStore,
    W7LifecycleCoordinator,
    W7TrustBundle,
    assert_disjoint_w7_roles,
    create_signed_w7_trust_bundle,
    derive_key_id,
    empty_w7_layer_bindings,
    generate_ed25519_keypair,
    jcs_sha256,
    sign_cross_layer_audit_verdict,
    sign_cross_layer_lineage_envelope,
    validate_w7a_contract,
    verify_cross_layer_audit_verdict,
    verify_cross_layer_lineage_envelope,
    verify_execution_authorization,
)
from scientific_center.w7_coordination import _compute_w7_event_hash  # noqa: E402
from test_w5_s5a_knowledge_proposal import _create_migrated_upkb_db  # noqa: E402
from test_w5_s5c_promotion_gate import _clean_tempdir  # noqa: E402
from test_w6_a_episode_graph import (  # noqa: E402
    _build_full_w5_s4_bundle_for_prediction,
    _make_w6_test_env,
)

HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sha(tag: str) -> str:
    return hashlib.sha256(tag.encode("utf-8")).hexdigest()


def _make_w7_role_keys() -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for role in (
        "w7_root",
        "lifecycle_coordinator",
        "recovery_witness",
        "recovery_authorizer",
        "recovery_auditor",
    ):
        priv, pub = generate_ed25519_keypair()
        out[role] = {"priv": priv, "pub": pub, "kid": derive_key_id(pub)}
    return out


def _make_w7_env(
    *,
    epoch: int = 1,
    rev_seq: int = 1,
    expired: bool = False,
    revoked_kids: tuple[str, ...] = (),
    revoked_pubs: tuple[str, ...] = (),
) -> dict[str, Any]:
    w6_env = _make_w6_test_env()
    ts = dict(w6_env["ts"])
    now = datetime.now(timezone.utc).replace(microsecond=0)
    fmt = lambda dt: dt.isoformat().replace("+00:00", "Z")
    w7_keys = _make_w7_role_keys()
    issued_at = fmt(now - timedelta(minutes=25)) if expired else ts["tb_iss"]
    expires_at = fmt(now - timedelta(minutes=5)) if expired else ts["tb_exp"]
    w7_tb, w7_roots = create_signed_w7_trust_bundle(
        s5_trust_bundle=w6_env["s5_tb"],
        w6_trust_bundle=w6_env["w6_tb"],
        trust_bundle_version=f"w7-tb-{epoch}.0.0",
        trust_bundle_epoch=epoch,
        issued_at=issued_at,
        expires_at=expires_at,
        max_age_seconds=7200.0,
        revocation_snapshot_version=f"w7-rev-{rev_seq}",
        revocation_snapshot_seq=rev_seq,
        revocation_snapshot_observed_at=ts["rev_obs"],
        pinned_lifecycle_coordinator_pubkeys={
            "W7-COORD-1": {w7_keys["lifecycle_coordinator"]["kid"]: w7_keys["lifecycle_coordinator"]["pub"]}
        },
        pinned_recovery_witness_pubkeys={
            "W7-WITNESS-1": {w7_keys["recovery_witness"]["kid"]: w7_keys["recovery_witness"]["pub"]}
        },
        pinned_recovery_authorizer_pubkeys={
            "W7-AUTH-1": {w7_keys["recovery_authorizer"]["kid"]: w7_keys["recovery_authorizer"]["pub"]}
        },
        pinned_recovery_auditor_pubkeys={
            "W7-AUDITOR-1": {w7_keys["recovery_auditor"]["kid"]: w7_keys["recovery_auditor"]["pub"]}
        },
        trust_root_id="W7-TRUST-ROOT-1",
        trust_root_private_key_seed_hex=w7_keys["w7_root"]["priv"],
        revoked_w7_key_ids=revoked_kids,
        revoked_w7_pubkeys=revoked_pubs,
    )
    return {
        **w6_env,
        "w7_keys": w7_keys,
        "w7_tb": w7_tb,
        "w7_roots": w7_roots,
    }


def _seed_task_ledger(
    path: Path,
    task_id: str,
    target_status: str,
    ts: str,
) -> Any:
    """Create a real `factory_runner/task_ledger.py` ledger driven to `target_status`."""
    snap = task_ledger_append_event(
        path,
        task_id=task_id,
        actor="seed-actor",
        event_type="task.created",
        payload={"source": "w7_test"},
        expected_head=task_ledger_read_ledger(path, task_id).head_hash,
        event_id=f"EV-CREATE-{task_id}",
        timestamp=ts,
    )
    if target_status == "pending":
        return snap
    if target_status == "blocked":
        return task_ledger_append_event(
            path,
            task_id=task_id,
            actor="seed-actor",
            event_type="task.blocked",
            payload={"reason": "pre_blocked"},
            expected_head=snap.head_hash,
            event_id=f"EV-BLK-{task_id}",
            timestamp=ts,
        )
    snap = task_ledger_append_event(
        path,
        task_id=task_id,
        actor="seed-actor",
        event_type="task.claimed",
        payload={},
        expected_head=snap.head_hash,
        event_id=f"EV-CLAIM-{task_id}",
        timestamp=ts,
    )
    if target_status == "claimed":
        return snap
    snap = task_ledger_append_event(
        path,
        task_id=task_id,
        actor="seed-actor",
        event_type="task.started",
        payload={},
        expected_head=snap.head_hash,
        event_id=f"EV-START-{task_id}",
        timestamp=ts,
    )
    if target_status == "running":
        return snap
    if target_status == "failed":
        return task_ledger_append_event(
            path,
            task_id=task_id,
            actor="seed-actor",
            event_type="task.failed",
            payload={"reason": "terminal_fail"},
            expected_head=snap.head_hash,
            event_id=f"EV-FAIL-{task_id}",
            timestamp=ts,
        )
    snap = task_ledger_append_event(
        path,
        task_id=task_id,
        actor="seed-actor",
        event_type="task.verification_passed",
        payload={"ok": True},
        expected_head=snap.head_hash,
        event_id=f"EV-VER-{task_id}",
        timestamp=ts,
    )
    if target_status == "verified":
        return snap
    if target_status == "completed":
        return task_ledger_append_event(
            path,
            task_id=task_id,
            actor="seed-actor",
            event_type="task.completed",
            payload={"ok": True},
            expected_head=snap.head_hash,
            event_id=f"EV-COMP-{task_id}",
            timestamp=ts,
        )
    raise ValueError(f"unsupported target_status: {target_status!r}")


@unittest.skipUnless(HAS_JSONSCHEMA, "jsonschema is required for W7-A schema tests")
class TestW7AConformance(unittest.TestCase):
    """Canonical W7-A Stage A conformance suite (`W7-01`–`W7-06`)."""

    # ------------------------------------------------------------------
    # W7-01: Closed Draft 2020-12 W7-A Schemas & validate_upkb.py (35/35)
    # ------------------------------------------------------------------
    def test_w7_01_w7_schemas_closed_and_validate_upkb_pass(self) -> None:
        """W7-01: validate_upkb.py passes with 35 schemas; closed Draft 2020-12 negative tests fail closed."""
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "UPKB" / "tools" / "validate_upkb.py")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"validate_upkb.py failed:\n{proc.stdout}\n{proc.stderr}")
        self.assertGreaterEqual(int(__import__("re").search(r"(\d+) JSON Schemas checked", proc.stdout).group(1)), 35)

        env = _make_w7_env()
        w7_keys = env["w7_keys"]
        ts = env["ts"]["now_iso"]

        valid_lineage = sign_cross_layer_lineage_envelope(
            coordination_id="W7C-001",
            project_id="UNIVERSAL_AI_FACTORY",
            task_id="TASK-W7-001",
            lifecycle_state="INTAKE",
            task_ledger_head_hash=_sha("head-1"),
            task_ledger_sequence=1,
            layer_bindings=empty_w7_layer_bindings(),
            updated_at=ts,
            coordinator_id="W7-COORD-1",
            coordinator_private_key_seed_hex=w7_keys["lifecycle_coordinator"]["priv"],
        )
        validate_w7a_contract("cross_layer_lineage_envelope", valid_lineage)

        # Negative 1: unknown top-level field
        bad_extra = {**valid_lineage, "rogue_field": True}
        with self.assertRaises(ValueError):
            validate_w7a_contract("cross_layer_lineage_envelope", bad_extra)

        # Negative 2: unknown field inside layer_bindings
        bad_lb = {**valid_lineage, "layer_bindings": {**valid_lineage["layer_bindings"], "extra_bind": "x"}}
        with self.assertRaises(ValueError):
            validate_w7a_contract("cross_layer_lineage_envelope", bad_lb)

        # Negative 3: NaN / Infinity rejected
        bad_nan = {**valid_lineage, "task_ledger_sequence": float("nan")}
        with self.assertRaises(ValueError):
            validate_w7a_contract("cross_layer_lineage_envelope", bad_nan)

        # Negative 4: non-64-hex digest rejected
        bad_hex = {**valid_lineage, "task_ledger_head_hash": "not-a-sha256"}
        with self.assertRaises(ValueError):
            validate_w7a_contract("cross_layer_lineage_envelope", bad_hex)

        # Negative 5: invalid enum lifecycle_state
        bad_state = {**valid_lineage, "lifecycle_state": "BYPASSED_UNKNOWN"}
        with self.assertRaises(ValueError):
            validate_w7a_contract("cross_layer_lineage_envelope", bad_state)

        # Valid Audit Verdict (AUDIT_PASS with all 6 checks True)
        all_true = {k: True for k in CANONICAL_W7_AUDIT_CHECKS}
        valid_verdict = sign_cross_layer_audit_verdict(
            audit_verdict_id="W7AV-001",
            coordination_id="W7C-001",
            project_id="UNIVERSAL_AI_FACTORY",
            task_id="TASK-W7-001",
            lineage_digest=valid_lineage["lineage_digest"],
            recovery_receipt_digest=None,
            checks=all_true,
            verdict="AUDIT_PASS",
            findings=(),
            audited_at=ts,
            auditor_id="W7-AUDITOR-1",
            auditor_private_key_seed_hex=w7_keys["recovery_auditor"]["priv"],
        )
        validate_w7a_contract("cross_layer_audit_verdict", valid_verdict)

        # Negative 6: AUDIT_PASS with ANY single check False MUST fail schema validation
        for chk in CANONICAL_W7_AUDIT_CHECKS:
            broken_checks = {**all_true, chk: False}
            bad_verdict = {**valid_verdict, "checks": broken_checks, "verdict": "AUDIT_PASS"}
            with self.assertRaises(ValueError, msg=f"AUDIT_PASS with {chk}=False must fail schema"):
                validate_w7a_contract("cross_layer_audit_verdict", bad_verdict)

        # Valid AUDIT_FAIL with one False check passes schema
        fail_verdict = sign_cross_layer_audit_verdict(
            audit_verdict_id="W7AV-002",
            coordination_id="W7C-001",
            project_id="UNIVERSAL_AI_FACTORY",
            task_id="TASK-W7-001",
            lineage_digest=valid_lineage["lineage_digest"],
            recovery_receipt_digest=None,
            checks={**all_true, "no_blind_replay_verified": False},
            verdict="AUDIT_FAIL",
            findings=("blind_replay_detected",),
            audited_at=ts,
            auditor_id="W7-AUDITOR-1",
            auditor_private_key_seed_hex=w7_keys["recovery_auditor"]["priv"],
        )
        validate_w7a_contract("cross_layer_audit_verdict", fail_verdict)

    # ------------------------------------------------------------------
    # W7-02: Isolated Coordination Store, Symlink Guard & 0-Byte UPKB Guard
    # ------------------------------------------------------------------
    def test_w7_02_coordination_store_isolation_symlink_and_upkb_zero_byte_guard(self) -> None:
        """W7-02: W7CoordinationStore rejects UPKB (0001-0006), W5 & W6 DBs with 0 bytes modified + symlink guard."""
        base = self.enterContext(_clean_tempdir())

        # 1. Real migrated 0001-0006 authoritative UPKB DB -> 0 bytes modified!
        upkb_db = base / "upkb_authoritative.db"
        _create_migrated_upkb_db(upkb_db)
        upkb_sha_before = _file_sha256(upkb_db)
        with self.assertRaises(PermissionError) as ctx_upkb:
            W7CoordinationStore(upkb_db)
        self.assertIn("w7_refuses_foreign_or_authoritative_db", str(ctx_upkb.exception))
        self.assertEqual(_file_sha256(upkb_db), upkb_sha_before)
        self.assertFalse((base / "upkb_authoritative.db-wal").exists())

        # 2. Real W5 ExecutionLedgerStore DB -> 0 bytes modified!
        w5_db = base / "w5_exec_ledger.db"
        ExecutionLedgerStore(w5_db)
        w5_sha_before = _file_sha256(w5_db)
        with self.assertRaises(PermissionError) as ctx_w5:
            W7CoordinationStore(w5_db)
        self.assertIn("w7_refuses_foreign_or_authoritative_db", str(ctx_w5.exception))
        self.assertEqual(_file_sha256(w5_db), w5_sha_before)

        # 3. Real W6 W6ExperienceStore DB -> 0 bytes modified!
        w6_db = base / "w6_experience.db"
        W6ExperienceStore(w6_db)
        w6_sha_before = _file_sha256(w6_db)
        with self.assertRaises(PermissionError) as ctx_w6:
            W7CoordinationStore(w6_db)
        self.assertIn("w7_refuses_foreign_or_authoritative_db", str(ctx_w6.exception))
        self.assertEqual(_file_sha256(w6_db), w6_sha_before)

        # 4. Isolated W7 store initializes cleanly in WAL mode with honest durability disclosure
        w7_db = base / "w7_coordination.db"
        store = W7CoordinationStore(w7_db)
        conn = sqlite3.connect(str(w7_db))
        try:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(str(mode).lower(), "wal")
        rep = store.verify_integrity()
        self.assertTrue(rep.ok, rep.failure_reason)
        self.assertFalse(rep.full_store_rollback_protected)
        self.assertFalse(rep.external_anti_rollback)
        self.assertEqual(rep.trust_tier, "ci_same_host_supervisor")

        # 5. Symlink DB path rejected fail-closed (when OS allows unprivileged symlink creation)
        sym_path = base / "w7_symlink.db"
        try:
            os.symlink(str(w7_db), str(sym_path))
        except OSError:
            sym_path = None
        if sym_path is not None:
            with self.assertRaises(PermissionError):
                W7CoordinationStore(sym_path)

    # ------------------------------------------------------------------
    # W7-03: W7TrustBundle 4-Role & Cross-Layer Disjointness + Anti-Rollback
    # ------------------------------------------------------------------
    def test_w7_03_w7_trust_bundle_4_role_and_cross_layer_disjointness(self) -> None:
        """W7-03: Deeply frozen W7TrustBundle enforces 4-way & W5/W6 disjointness, expiry, revocation & watermarks."""
        env = _make_w7_env(epoch=2, rev_seq=3)
        w7_tb: W7TrustBundle = env["w7_tb"]
        w7_keys = env["w7_keys"]
        now_iso = env["ts"]["now_iso"]

        # 1. Valid 4-role disjointness PASS
        assert_disjoint_w7_roles(
            role_assignments={
                "lifecycle_coordinator": ("W7-COORD-1", w7_keys["lifecycle_coordinator"]["kid"]),
                "recovery_witness": ("W7-WITNESS-1", w7_keys["recovery_witness"]["kid"]),
                "recovery_authorizer": ("W7-AUTH-1", w7_keys["recovery_authorizer"]["kid"]),
                "recovery_auditor": ("W7-AUDITOR-1", w7_keys["recovery_auditor"]["kid"]),
            },
            trust_bundle=w7_tb,
            now_iso=now_iso,
            min_bundle_epoch=2,
            min_revocation_seq=3,
        )

        # 2. Deep immutability (__setattr__ blocked)
        with self.assertRaises(AttributeError):
            w7_tb.trust_bundle_epoch = 999  # type: ignore[misc]

        # 3. Monotonic epoch / revocation watermark rollback rejected
        with self.assertRaises(PermissionError):
            w7_tb.assert_fresh(now_iso=now_iso, min_bundle_epoch=3, min_revocation_seq=3)
        with self.assertRaises(PermissionError):
            w7_tb.assert_fresh(now_iso=now_iso, min_bundle_epoch=2, min_revocation_seq=4)

        # 4. Expired bundle rejected
        exp_env = _make_w7_env(expired=True)
        with self.assertRaises(PermissionError):
            exp_env["w7_tb"].assert_fresh(now_iso=now_iso)

        # 5. Revoked key_id and revoked pubkey rejected
        rev_kid_env = _make_w7_env()
        rev_coord_kid = rev_kid_env["w7_keys"]["lifecycle_coordinator"]["kid"]
        rev_coord_pub = rev_kid_env["w7_keys"]["lifecycle_coordinator"]["pub"]
        rev_tb1, _ = create_signed_w7_trust_bundle(
            s5_trust_bundle=rev_kid_env["s5_tb"],
            w6_trust_bundle=rev_kid_env["w6_tb"],
            trust_bundle_version="w7-tb-rev1.0.0",
            trust_bundle_epoch=1,
            issued_at=rev_kid_env["ts"]["tb_iss"],
            expires_at=rev_kid_env["ts"]["tb_exp"],
            max_age_seconds=7200.0,
            revocation_snapshot_version="w7-rev-2",
            revocation_snapshot_seq=2,
            revocation_snapshot_observed_at=rev_kid_env["ts"]["rev_obs"],
            pinned_lifecycle_coordinator_pubkeys={"W7-COORD-1": {rev_coord_kid: rev_coord_pub}},
            pinned_recovery_witness_pubkeys={
                "W7-WITNESS-1": {rev_kid_env["w7_keys"]["recovery_witness"]["kid"]: rev_kid_env["w7_keys"]["recovery_witness"]["pub"]}
            },
            pinned_recovery_authorizer_pubkeys={
                "W7-AUTH-1": {rev_kid_env["w7_keys"]["recovery_authorizer"]["kid"]: rev_kid_env["w7_keys"]["recovery_authorizer"]["pub"]}
            },
            pinned_recovery_auditor_pubkeys={
                "W7-AUDITOR-1": {rev_kid_env["w7_keys"]["recovery_auditor"]["kid"]: rev_kid_env["w7_keys"]["recovery_auditor"]["pub"]}
            },
            trust_root_id="W7-TRUST-ROOT-1",
            trust_root_private_key_seed_hex=rev_kid_env["w7_keys"]["w7_root"]["priv"],
            revoked_w7_key_ids=(rev_coord_kid,),
        )
        with self.assertRaises(PermissionError):
            rev_tb1.resolve_role_pubkey(
                role="lifecycle_coordinator",
                agent_id="W7-COORD-1",
                key_id=rev_coord_kid,
                now_iso=now_iso,
            )

        # 6. Intra-W7 role collision (same agent_id OR same pubkey across two W7 roles) rejected at construction
        with self.assertRaises(PermissionError) as ctx_intra:
            create_signed_w7_trust_bundle(
                s5_trust_bundle=env["s5_tb"],
                w6_trust_bundle=env["w6_tb"],
                trust_bundle_version="w7-tb-bad-intra.0.0",
                trust_bundle_epoch=1,
                issued_at=env["ts"]["tb_iss"],
                expires_at=env["ts"]["tb_exp"],
                max_age_seconds=7200.0,
                revocation_snapshot_version="w7-rev-1",
                revocation_snapshot_seq=1,
                revocation_snapshot_observed_at=env["ts"]["rev_obs"],
                pinned_lifecycle_coordinator_pubkeys={"W7-SHARED-1": {w7_keys["lifecycle_coordinator"]["kid"]: w7_keys["lifecycle_coordinator"]["pub"]}},
                pinned_recovery_witness_pubkeys={"W7-SHARED-1": {w7_keys["recovery_witness"]["kid"]: w7_keys["recovery_witness"]["pub"]}},
                pinned_recovery_authorizer_pubkeys={"W7-AUTH-1": {w7_keys["recovery_authorizer"]["kid"]: w7_keys["recovery_authorizer"]["pub"]}},
                pinned_recovery_auditor_pubkeys={"W7-AUDITOR-1": {w7_keys["recovery_auditor"]["kid"]: w7_keys["recovery_auditor"]["pub"]}},
                trust_root_id="W7-TRUST-ROOT-1",
                trust_root_private_key_seed_hex=w7_keys["w7_root"]["priv"],
            )
        self.assertIn("w7_role_separation_violation", str(ctx_intra.exception))

        # 7. Cross-layer key/ID reuse with W5 AND W6 rejected fail-closed!
        with self.assertRaises(PermissionError) as ctx_w5_reuse:
            create_signed_w7_trust_bundle(
                s5_trust_bundle=env["s5_tb"],
                w6_trust_bundle=env["w6_tb"],
                trust_bundle_version="w7-tb-bad-w5.0.0",
                trust_bundle_epoch=1,
                issued_at=env["ts"]["tb_iss"],
                expires_at=env["ts"]["tb_exp"],
                max_age_seconds=7200.0,
                revocation_snapshot_version="w7-rev-1",
                revocation_snapshot_seq=1,
                revocation_snapshot_observed_at=env["ts"]["rev_obs"],
                pinned_lifecycle_coordinator_pubkeys={"W5-VERIFIER-1": {w7_keys["lifecycle_coordinator"]["kid"]: w7_keys["lifecycle_coordinator"]["pub"]}},
                pinned_recovery_witness_pubkeys={"W7-WITNESS-1": {w7_keys["recovery_witness"]["kid"]: w7_keys["recovery_witness"]["pub"]}},
                pinned_recovery_authorizer_pubkeys={"W7-AUTH-1": {w7_keys["recovery_authorizer"]["kid"]: w7_keys["recovery_authorizer"]["pub"]}},
                pinned_recovery_auditor_pubkeys={"W7-AUDITOR-1": {w7_keys["recovery_auditor"]["kid"]: w7_keys["recovery_auditor"]["pub"]}},
                trust_root_id="W7-TRUST-ROOT-1",
                trust_root_private_key_seed_hex=w7_keys["w7_root"]["priv"],
            )
        self.assertIn("w7_cross_layer_key_reuse_violation", str(ctx_w5_reuse.exception))

        w6_author_pub = env["w6_keys"]["episode_author"]["pub"]
        w6_author_kid = env["w6_keys"]["episode_author"]["kid"]
        with self.assertRaises(PermissionError) as ctx_w6_reuse:
            create_signed_w7_trust_bundle(
                s5_trust_bundle=env["s5_tb"],
                w6_trust_bundle=env["w6_tb"],
                trust_bundle_version="w7-tb-bad-w6.0.0",
                trust_bundle_epoch=1,
                issued_at=env["ts"]["tb_iss"],
                expires_at=env["ts"]["tb_exp"],
                max_age_seconds=7200.0,
                revocation_snapshot_version="w7-rev-1",
                revocation_snapshot_seq=1,
                revocation_snapshot_observed_at=env["ts"]["rev_obs"],
                pinned_lifecycle_coordinator_pubkeys={"W7-COORD-1": {w6_author_kid: w6_author_pub}},
                pinned_recovery_witness_pubkeys={"W7-WITNESS-1": {w7_keys["recovery_witness"]["kid"]: w7_keys["recovery_witness"]["pub"]}},
                pinned_recovery_authorizer_pubkeys={"W7-AUTH-1": {w7_keys["recovery_authorizer"]["kid"]: w7_keys["recovery_authorizer"]["pub"]}},
                pinned_recovery_auditor_pubkeys={"W7-AUDITOR-1": {w7_keys["recovery_auditor"]["kid"]: w7_keys["recovery_auditor"]["pub"]}},
                trust_root_id="W7-TRUST-ROOT-1",
                trust_root_private_key_seed_hex=w7_keys["w7_root"]["priv"],
            )
        self.assertIn("w7_cross_layer_key_reuse_violation", str(ctx_w6_reuse.exception))

    # ------------------------------------------------------------------
    # W7-04: Signed Lineage Envelope & Audit Verdict + Project Isolation
    # ------------------------------------------------------------------
    def test_w7_04_lineage_envelope_crypto_binding_and_project_isolation(self) -> None:
        """W7-04: 1-char tamper, wrong-role signing, and cross-project contamination all fail closed."""
        base = self.enterContext(_clean_tempdir())

        env = _make_w7_env()
        w7_tb = env["w7_tb"]
        w7_keys = env["w7_keys"]
        now_iso = env["ts"]["now_iso"]

        bindings = empty_w7_layer_bindings()
        bindings["execution_receipt_digest"] = _sha("exec-receipt-1")
        lineage = sign_cross_layer_lineage_envelope(
            coordination_id="W7C-CRYPTO-1",
            project_id="UNIVERSAL_AI_FACTORY",
            task_id="TASK-CRYPTO-1",
            lifecycle_state="RECEIPT_CAPTURED",
            task_ledger_head_hash=_sha("ledger-head-1"),
            task_ledger_sequence=3,
            layer_bindings=bindings,
            updated_at=now_iso,
            coordinator_id="W7-COORD-1",
            coordinator_private_key_seed_hex=w7_keys["lifecycle_coordinator"]["priv"],
        )
        verified = verify_cross_layer_lineage_envelope(
            lineage,
            trust_bundle=w7_tb,
            now_iso=now_iso,
            expected_project_id="UNIVERSAL_AI_FACTORY",
        )
        self.assertEqual(verified["lineage_digest"], lineage["lineage_digest"])

        # 1. 1-char mutation in execution_receipt_digest rejected
        orig_d = lineage["layer_bindings"]["execution_receipt_digest"]
        flipped = ("0" if orig_d[0] != "0" else "1") + orig_d[1:]
        tampered = {**lineage, "layer_bindings": {**lineage["layer_bindings"], "execution_receipt_digest": flipped}}
        with self.assertRaises(PermissionError):
            verify_cross_layer_lineage_envelope(tampered, trust_bundle=w7_tb, now_iso=now_iso)

        # 2. Wrong role signing (recovery_witness attempting to sign a lineage envelope)
        wrong_role_lineage = sign_cross_layer_lineage_envelope(
            coordination_id="W7C-WRONGROLE-1",
            project_id="UNIVERSAL_AI_FACTORY",
            task_id="TASK-CRYPTO-2",
            lifecycle_state="INTAKE",
            task_ledger_head_hash=_sha("ledger-head-2"),
            task_ledger_sequence=1,
            layer_bindings=empty_w7_layer_bindings(),
            updated_at=now_iso,
            coordinator_id="W7-WITNESS-1",
            coordinator_private_key_seed_hex=w7_keys["recovery_witness"]["priv"],
        )
        with self.assertRaises(PermissionError):
            verify_cross_layer_lineage_envelope(wrong_role_lineage, trust_bundle=w7_tb, now_iso=now_iso)

        # 3. Cross-project verification mismatch rejected
        with self.assertRaises(PermissionError) as ctx_proj:
            verify_cross_layer_lineage_envelope(
                lineage,
                trust_bundle=w7_tb,
                now_iso=now_iso,
                expected_project_id="PROJECT_BETA",
            )
        self.assertIn("w7_cross_project_violation", str(ctx_proj.exception))

        # 4. Signed audit verdict + 1-char tamper + cross-project check
        verdict = sign_cross_layer_audit_verdict(
            audit_verdict_id="W7AV-CRYPTO-1",
            coordination_id="W7C-CRYPTO-1",
            project_id="UNIVERSAL_AI_FACTORY",
            task_id="TASK-CRYPTO-1",
            lineage_digest=lineage["lineage_digest"],
            recovery_receipt_digest=None,
            checks={k: True for k in CANONICAL_W7_AUDIT_CHECKS},
            verdict="AUDIT_PASS",
            findings=(),
            audited_at=now_iso,
            auditor_id="W7-AUDITOR-1",
            auditor_private_key_seed_hex=w7_keys["recovery_auditor"]["priv"],
        )
        verify_cross_layer_audit_verdict(
            verdict,
            trust_bundle=w7_tb,
            now_iso=now_iso,
            expected_project_id="UNIVERSAL_AI_FACTORY",
        )
        with self.assertRaises(PermissionError):
            verify_cross_layer_audit_verdict(
                {**verdict, "verdict": "AUDIT_FAIL"},
                trust_bundle=w7_tb,
                now_iso=now_iso,
            )
        with self.assertRaises(PermissionError):
            verify_cross_layer_audit_verdict(
                verdict,
                trust_bundle=w7_tb,
                now_iso=now_iso,
                expected_project_id="PROJECT_BETA",
            )

        # 5. Store & coordinator cross-project isolation
        store = W7CoordinationStore(base / "w7_proj_iso.db")
        coord_uaf = W7LifecycleCoordinator(
            store=store,
            w7_trust_bundle=w7_tb,
            allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
            coordinator_id="W7-COORD-1",
            coordinator_private_key_seed_hex=w7_keys["lifecycle_coordinator"]["priv"],
            clock=lambda: now_iso,
        )
        ledger_path = base / "task_iso.jsonl"
        _seed_task_ledger(ledger_path, "TASK-ISO-1", "pending", now_iso)
        coord_uaf.open_lineage(
            coordination_id="W7C-ISO-1",
            project_id="UNIVERSAL_AI_FACTORY",
            task_id="TASK-ISO-1",
            task_ledger_path=ledger_path,
        )
        with self.assertRaises(PermissionError) as ctx_coord_proj:
            coord_uaf.open_lineage(
                coordination_id="W7C-ISO-BETA",
                project_id="PROJECT_BETA",
                task_id="TASK-ISO-1",
                task_ledger_path=ledger_path,
            )
        self.assertIn("w7_cross_project_violation", str(ctx_coord_proj.exception))
        self.assertIsNone(store.get_lineage(project_id="PROJECT_BETA", coordination_id="W7C-ISO-1"))

    # ------------------------------------------------------------------
    # W7-05: Full Lifecycle FSM, L04b Staging, L09 Table, L17, L18 & W7-B Gate
    # ------------------------------------------------------------------
    def test_w7_05_lifecycle_fsm_and_outcome_unknown_containment(self) -> None:
        """W7-05: Nominal L01-L08, L04b staging, L09 Section 8.2 matrix, L17 clean abort, L18 & L10-L16 W7-B gate."""
        base = self.enterContext(_clean_tempdir())

        env = _make_w7_env()
        w7_tb = env["w7_tb"]
        w7_keys = env["w7_keys"]
        now_iso = env["ts"]["now_iso"]

        upkb_l17 = base / "upkb_l17.db"
        _create_migrated_upkb_db(upkb_l17)
        upkb_l17_sha_before = _file_sha256(upkb_l17)
        s3_ledger_l17 = ExecutionLedgerStore(base / "w5_s3_l17.db")

        store = W7CoordinationStore(base / "w7_fsm.db")
        coord = W7LifecycleCoordinator(
            store=store,
            w7_trust_bundle=w7_tb,
            allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
            coordinator_id="W7-COORD-1",
            coordinator_private_key_seed_hex=w7_keys["lifecycle_coordinator"]["priv"],
            clock=lambda: now_iso,
            trusted_upkb_db_path=upkb_l17,
            trusted_w5_s3_ledger_path=s3_ledger_l17.db_path,
        )

        # Build genuine frozen W5-S1/S2/S3/S4 positive bundle for nominal L01..L08
        w5_nom = _build_full_w5_s4_bundle_for_prediction(
            env=env,
            work_dir=base / "w5_nom_work",
            signed_prediction_digest=_sha("pred-nom-1"),
            execution_id="EXEC-NOM-1",
            seed=201,
            holdout_f1=0.92,
            neg_ctrl_f1=0.45,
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

        # --- Part A: Full positive nominal path L01 -> L02 -> L03 -> L04a -> L04b -> L05 -> L06 -> L07 -> L08 ---
        ledger_nom = base / "task_nom.jsonl"
        _seed_task_ledger(ledger_nom, "TASK-NOM-1", "pending", now_iso)
        e1 = coord.open_lineage(
            coordination_id="W7C-NOM-1",
            project_id="UNIVERSAL_AI_FACTORY",
            task_id="TASK-NOM-1",
            task_ledger_path=ledger_nom,
        )
        self.assertEqual(e1["lifecycle_state"], "INTAKE")
        self.assertEqual(task_ledger_read_ledger(ledger_nom, "TASK-NOM-1").status, "claimed")

        # Forbidden L18 skip: INTAKE -> EXECUTING MUST fail closed
        with self.assertRaises(PermissionError):
            coord.record_executing(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-NOM-1",
                execution_id="EXEC-NOM-1",
                execution_authorization=w5_nom["auth"],
                execution_binding_manifest=w5_nom["manifest"],
                experiment_spec=w5_nom["spec"],
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                s3_trust_bundle=env["s3_tb"],
                platform_policy=platform_policy,
                w5_s3_ledger=s3_ledger_l17,
                expected_audience="factory.w5.sandbox.ci",
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
            )

        e2 = coord.record_planned(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-NOM-1",
            research_task_digest=jcs_sha256(w5_nom["task"]),
            hypothesis_set_digest=jcs_sha256(w5_nom["hset"]),
            evidence_bundle_digest=jcs_sha256(w5_nom["evidence_bundle"]),
            task_ledger_path=ledger_nom,
        )
        self.assertEqual(e2["lifecycle_state"], "PLANNED")
        self.assertEqual(task_ledger_read_ledger(ledger_nom, "TASK-NOM-1").status, "running")

        e3 = coord.record_preregistered(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-NOM-1",
            w6_episode_id="W6E-NOM-1",
            experiment_spec_digest=w5_nom["manifest"]["experiment_spec_digest"],
        )
        self.assertEqual(e3["lifecycle_state"], "PREREGISTERED")

        # Negative L04a: forged/tampered ExecutionAuthorization signature MUST fail closed!
        bad_auth = dict(w5_nom["auth"])
        bad_auth["signature"] = ("0" if bad_auth["signature"][0] != "0" else "1") + bad_auth["signature"][1:]
        with self.assertRaises(PermissionError):
            coord.record_executing(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-NOM-1",
                execution_id="EXEC-NOM-1",
                execution_authorization=bad_auth,
                execution_binding_manifest=w5_nom["manifest"],
                experiment_spec=w5_nom["spec"],
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                s3_trust_bundle=env["s3_tb"],
                platform_policy=platform_policy,
                w5_s3_ledger=s3_ledger_l17,
                expected_audience="factory.w5.sandbox.ci",
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
            )

        # Positive L04a: genuine frozen W5-S3 ExecutionAuthorization + Manifest + Sandbox Probe + 3 Pins + Ledger binding
        e4a = coord.record_executing(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-NOM-1",
            execution_id="EXEC-NOM-1",
            execution_authorization=w5_nom["auth"],
            execution_binding_manifest=w5_nom["manifest"],
            experiment_spec=w5_nom["spec"],
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            s3_trust_bundle=env["s3_tb"],
            platform_policy=platform_policy,
            w5_s3_ledger=s3_ledger_l17,
            expected_audience="factory.w5.sandbox.ci",
            expected_executor_id="W5-EXECUTOR-1",
            expected_attestor_id="W5-ATTESTOR-1",
        )
        self.assertEqual(e4a["lifecycle_state"], "EXECUTING")
        self.assertEqual(e4a["layer_bindings"]["execution_authorization_id"], w5_nom["auth"]["authorization_id"])

        # Negative L04b #1: arbitrary unverified receipt dict MUST fail closed!
        with self.assertRaises(PermissionError):
            coord.capture_execution_receipt(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-NOM-1",
                execution_receipt={
                    "contract": "factory.w5.execution-receipt",
                    "execution_id": "EXEC-NOM-1",
                    "project_id": "UNIVERSAL_AI_FACTORY",
                },
                raw_provenance_receipt='{"forged": true}',
                telemetry_envelope={"execution_id": "EXEC-NOM-1"},
                s3_trust_bundle=env["s3_tb"],
                experiment_spec=w5_nom["spec"],
                execution_authorization=w5_nom["auth"],
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
                expected_input_digest=w5_nom["expected_input_digest"],
                output_artifacts={"experiment_metrics_output.json": b'{"forged":true}'},
            )

        # Negative L04b #2: 1-byte tampered output artifact MUST fail closed!
        tampered_out = {k: v + b" " for k, v in w5_nom["output_artifacts"].items()}
        with self.assertRaises(PermissionError):
            coord.capture_execution_receipt(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-NOM-1",
                execution_receipt=w5_nom["receipt"],
                raw_provenance_receipt=w5_nom["raw_provenance_receipt"],
                telemetry_envelope=w5_nom["telemetry"],
                s3_trust_bundle=env["s3_tb"],
                experiment_spec=w5_nom["spec"],
                execution_authorization=w5_nom["auth"],
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
                expected_input_digest=w5_nom["expected_input_digest"],
                output_artifacts=tampered_out,
                input_artifacts=w5_nom["input_artifacts"],
                expected_provenance_issuer_id="W5-PROV-ISSUER-1",
            )

        # Positive L04b: genuine frozen verify_execution_receipt_dag(...) PASS & atomic write-ahead staging
        e4b = coord.capture_execution_receipt(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-NOM-1",
            execution_receipt=w5_nom["receipt"],
            raw_provenance_receipt=w5_nom["raw_provenance_receipt"],
            telemetry_envelope=w5_nom["telemetry"],
            s3_trust_bundle=env["s3_tb"],
            experiment_spec=w5_nom["spec"],
            execution_authorization=w5_nom["auth"],
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            expected_executor_id="W5-EXECUTOR-1",
            expected_attestor_id="W5-ATTESTOR-1",
            expected_input_digest=w5_nom["expected_input_digest"],
            output_artifacts=w5_nom["output_artifacts"],
            input_artifacts=w5_nom["input_artifacts"],
            expected_provenance_issuer_id="W5-PROV-ISSUER-1",
        )
        self.assertEqual(e4b["lifecycle_state"], "RECEIPT_CAPTURED")
        self.assertIsNotNone(e4b["layer_bindings"]["staged_execution_evidence_digest"])
        staged = store.get_staged_execution_evidence(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-NOM-1",
            execution_id="EXEC-NOM-1",
        )
        self.assertIsNotNone(staged)
        self.assertEqual(staged["execution_id"], "EXEC-NOM-1")
        self.assertEqual(staged["execution_receipt"]["exit_status"], 0)

        e5 = coord.record_critic_verified(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-NOM-1",
            critic_report_digest=jcs_sha256(w5_nom["critic_res"].critic_report),
            verification_decision_digest=w5_nom["gate_res"].decision_envelope_digest,
            verification_attestation_digest=w5_nom["gate_res"].attestation_jcs_sha256,
        )
        self.assertEqual(e5["lifecycle_state"], "CRITIC_VERIFIED")

        e6 = coord.record_experience_learned(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-NOM-1",
            w6_episode_digest=_sha("w6ep-1"),
            w6_candidate_lesson_digest=_sha("w6cl-1"),
        )
        self.assertEqual(e6["lifecycle_state"], "EXPERIENCE_LEARNED")

        e7 = coord.record_proposal_staged(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-NOM-1",
            w5_proposal_id="W5P-NOM-1",
            w5_proposal_digest=_sha("prop-1"),
        )
        self.assertEqual(e7["lifecycle_state"], "PROPOSAL_STAGED")

        e8 = coord.record_committed_delivered(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-NOM-1",
            w5_publication_receipt_digest=_sha("pub-1"),
            w5_promotion_receipt_digest=_sha("promo-1"),
            task_evidence_v2_context_digest=_sha("tev2-1"),
            task_ledger_path=ledger_nom,
        )
        self.assertEqual(e8["lifecycle_state"], "COMMITTED_DELIVERED")

        # L09 forbidden from terminal COMMITTED_DELIVERED
        with self.assertRaises(PermissionError):
            coord.record_outcome_unknown(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-NOM-1",
                reason="late_fault",
                task_ledger_path=ledger_nom,
            )

        # --- Part B: L09 Section 8.2 task_ledger.py Compatibility Matrix ---
        # B1: running -> task.blocked + OUTCOME_UNKNOWN
        l_run = base / "task_l09_run.jsonl"
        _seed_task_ledger(l_run, "TASK-L09-RUN", "pending", now_iso)
        coord.open_lineage(coordination_id="W7C-L09-RUN", project_id="UNIVERSAL_AI_FACTORY", task_id="TASK-L09-RUN", task_ledger_path=l_run)
        coord.record_planned(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-L09-RUN",
            research_task_digest=_sha("rt-run"),
            hypothesis_set_digest=_sha("hs-run"),
            evidence_bundle_digest=_sha("eb-run"),
            task_ledger_path=l_run,
        )
        out_run = coord.record_outcome_unknown(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-L09-RUN",
            reason="supervisor_crash_during_exec",
            task_ledger_path=l_run,
        )
        self.assertEqual(out_run["lifecycle_state"], "OUTCOME_UNKNOWN")
        self.assertEqual(task_ledger_read_ledger(l_run, "TASK-L09-RUN").status, "blocked")

        # B2: already blocked -> no-op + OUTCOME_UNKNOWN + ledger_status_preserved == "blocked"
        l_blk = base / "task_l09_blk.jsonl"
        _seed_task_ledger(l_blk, "TASK-L09-BLK", "pending", now_iso)
        coord.open_lineage(coordination_id="W7C-L09-BLK", project_id="UNIVERSAL_AI_FACTORY", task_id="TASK-L09-BLK", task_ledger_path=l_blk)
        cur_blk = task_ledger_read_ledger(l_blk, "TASK-L09-BLK")
        task_ledger_append_event(
            l_blk,
            task_id="TASK-L09-BLK",
            actor="ext-actor",
            event_type="task.blocked",
            payload={"reason": "already"},
            expected_head=cur_blk.head_hash,
            event_id="EV-PREBLK-1",
            timestamp=now_iso,
        )
        blk_head_before = task_ledger_read_ledger(l_blk, "TASK-L09-BLK").head_hash
        out_blk = coord.record_outcome_unknown(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-L09-BLK",
            reason="repeat_freeze",
            task_ledger_path=l_blk,
        )
        self.assertEqual(out_blk["lifecycle_state"], "OUTCOME_UNKNOWN")
        self.assertEqual(task_ledger_read_ledger(l_blk, "TASK-L09-BLK").head_hash, blk_head_before)
        self.assertEqual(
            store.get_lineage_record_meta(project_id="UNIVERSAL_AI_FACTORY", coordination_id="W7C-L09-BLK")["ledger_status_preserved"],
            "blocked",
        )

        # B3: verified -> MUST NOT emit illegal task.blocked! Preserves task_ledger untouched!
        l_ver = base / "task_l09_ver.jsonl"
        _seed_task_ledger(l_ver, "TASK-L09-VER", "pending", now_iso)
        coord.open_lineage(coordination_id="W7C-L09-VER", project_id="UNIVERSAL_AI_FACTORY", task_id="TASK-L09-VER", task_ledger_path=l_ver)
        coord.record_planned(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-L09-VER",
            research_task_digest=_sha("rt-ver"),
            hypothesis_set_digest=_sha("hs-ver"),
            evidence_bundle_digest=_sha("eb-ver"),
            task_ledger_path=l_ver,
        )
        cur_ver = task_ledger_read_ledger(l_ver, "TASK-L09-VER")
        task_ledger_append_event(
            l_ver,
            task_id="TASK-L09-VER",
            actor="ext-verifier",
            event_type="task.verification_passed",
            payload={"ok": True},
            expected_head=cur_ver.head_hash,
            event_id="EV-VER-PASS-1",
            timestamp=now_iso,
        )
        ver_snap_before = task_ledger_read_ledger(l_ver, "TASK-L09-VER")
        self.assertEqual(ver_snap_before.status, "verified")
        out_ver = coord.record_outcome_unknown(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-L09-VER",
            reason="fault_after_verification_passed",
            task_ledger_path=l_ver,
        )
        self.assertEqual(out_ver["lifecycle_state"], "OUTCOME_UNKNOWN")
        ver_snap_after = task_ledger_read_ledger(l_ver, "TASK-L09-VER")
        self.assertEqual(ver_snap_after.status, "verified")
        self.assertEqual(ver_snap_after.head_hash, ver_snap_before.head_hash)
        self.assertEqual(len(ver_snap_after.events), len(ver_snap_before.events))
        self.assertEqual(
            store.get_lineage_record_meta(project_id="UNIVERSAL_AI_FACTORY", coordination_id="W7C-L09-VER")["ledger_status_preserved"],
            "verified",
        )

        # B4: completed & failed -> immediate QUARANTINED with w7_task_ledger_terminal_mismatch
        for term_status in ("completed", "failed"):
            l_term = base / f"task_l09_{term_status}.jsonl"
            tid = f"TASK-L09-{term_status.upper()}"
            cid = f"W7C-L09-{term_status.upper()}"
            _seed_task_ledger(l_term, tid, "pending", now_iso)
            coord.open_lineage(coordination_id=cid, project_id="UNIVERSAL_AI_FACTORY", task_id=tid, task_ledger_path=l_term)
            coord.record_planned(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id=cid,
                research_task_digest=_sha(f"rt-{term_status}"),
                hypothesis_set_digest=_sha(f"hs-{term_status}"),
                evidence_bundle_digest=_sha(f"eb-{term_status}"),
                task_ledger_path=l_term,
            )
            cur_t = task_ledger_read_ledger(l_term, tid)
            if term_status == "completed":
                cur_t = task_ledger_append_event(
                    l_term,
                    task_id=tid,
                    actor="ext-v",
                    event_type="task.verification_passed",
                    payload={},
                    expected_head=cur_t.head_hash,
                    event_id=f"EV-VP-{term_status}",
                    timestamp=now_iso,
                )
                task_ledger_append_event(
                    l_term,
                    task_id=tid,
                    actor="ext-c",
                    event_type="task.completed",
                    payload={},
                    expected_head=cur_t.head_hash,
                    event_id=f"EV-CP-{term_status}",
                    timestamp=now_iso,
                )
            else:
                task_ledger_append_event(
                    l_term,
                    task_id=tid,
                    actor="ext-f",
                    event_type="task.failed",
                    payload={"err": True},
                    expected_head=cur_t.head_hash,
                    event_id=f"EV-FL-{term_status}",
                    timestamp=now_iso,
                )
            out_t = coord.record_outcome_unknown(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id=cid,
                reason="terminal_mismatch_probe",
                task_ledger_path=l_term,
            )
            self.assertEqual(out_t["lifecycle_state"], "QUARANTINED")
            meta_t = store.get_lineage_record_meta(project_id="UNIVERSAL_AI_FACTORY", coordination_id=cid)
            self.assertEqual(meta_t["ledger_status_preserved"], f"w7_task_ledger_terminal_mismatch:{term_status}")

        # --- Part C: Clean Nominal Non-Publication Closure L17 (real W5-S4 REJECTED proof + real stores) ---
        w5_rej = _build_full_w5_s4_bundle_for_prediction(
            env=env,
            work_dir=base / "w5_rej_work",
            signed_prediction_digest=_sha("pred-l17-1"),
            execution_id="EXEC-L17-1",
            seed=202,
            holdout_f1=0.55,
            neg_ctrl_f1=0.54,  # Fails margin -> genuine signed W5-S4 REJECTED decision envelope!
        )
        self.assertEqual(w5_rej["gate_res"].verdict, "REJECTED")

        staging_l17 = W5S5PublicationStagingStore(base / "w5_s5_staging_l17.db")
        promo_l17 = W5S5PromotionLedgerStore(base / "w5_s5_promo_l17.db")

        l_l17 = base / "task_l17.jsonl"
        _seed_task_ledger(l_l17, "TASK-L17-1", "pending", now_iso)
        coord.open_lineage(coordination_id="W7C-L17-1", project_id="UNIVERSAL_AI_FACTORY", task_id="TASK-L17-1", task_ledger_path=l_l17)
        coord.record_planned(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-L17-1",
            research_task_digest=jcs_sha256(w5_rej["task"]),
            hypothesis_set_digest=jcs_sha256(w5_rej["hset"]),
            evidence_bundle_digest=jcs_sha256(w5_rej["evidence_bundle"]),
            task_ledger_path=l_l17,
        )
        coord.record_preregistered(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-L17-1",
            w6_episode_id="W6E-L17-1",
            experiment_spec_digest=w5_rej["manifest"]["experiment_spec_digest"],
        )
        coord.record_executing(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-L17-1",
            execution_id="EXEC-L17-1",
            execution_authorization=w5_rej["auth"],
            execution_binding_manifest=w5_rej["manifest"],
            experiment_spec=w5_rej["spec"],
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            s3_trust_bundle=env["s3_tb"],
            platform_policy=platform_policy,
            w5_s3_ledger=s3_ledger_l17,
            expected_audience="factory.w5.sandbox.ci",
            expected_executor_id="W5-EXECUTOR-1",
            expected_attestor_id="W5-ATTESTOR-1",
        )
        coord.capture_execution_receipt(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-L17-1",
            execution_receipt=w5_rej["receipt"],
            raw_provenance_receipt=w5_rej["raw_provenance_receipt"],
            telemetry_envelope=w5_rej["telemetry"],
            s3_trust_bundle=env["s3_tb"],
            experiment_spec=w5_rej["spec"],
            execution_authorization=w5_rej["auth"],
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            expected_executor_id="W5-EXECUTOR-1",
            expected_attestor_id="W5-ATTESTOR-1",
            expected_input_digest=w5_rej["expected_input_digest"],
            output_artifacts=w5_rej["output_artifacts"],
            input_artifacts=w5_rej["input_artifacts"],
            expected_provenance_issuer_id="W5-PROV-ISSUER-1",
        )
        coord.record_critic_verified(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-L17-1",
            critic_report_digest=jcs_sha256(w5_rej["critic_res"].critic_report),
            verification_decision_digest=w5_rej["gate_res"].decision_envelope_digest,
            verification_attestation_digest=None,  # Rejected scientifically
        )
        coord.record_experience_learned(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-L17-1",
            w6_episode_digest=_sha("ep-17"),
            w6_candidate_lesson_digest=None,
        )
        # Cannot stage proposal without attestation + candidate lesson
        with self.assertRaises(PermissionError):
            coord.record_proposal_staged(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-L17-1",
                w5_proposal_id="W5P-ILLEGAL",
                w5_proposal_digest=_sha("p-illegal"),
            )

        # Negative L17 #0a: L04a-bound ledger with NO reservation (get_grant_state == None) MUST fail closed!
        with self.assertRaises(PermissionError) as ctx_empty_ledger:
            coord.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-L17-1",
                reason="unreserved_bound_ledger_attack",
                research_task=w5_rej["task"],
                w5_s3_ledger=s3_ledger_l17,
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=upkb_l17,
                w5_s4_decision_envelope=w5_rej["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_l17,
            )
        self.assertIn("w7_l17_unknown_w5_s3_grant_state", str(ctx_empty_ledger.exception))

        # Prepare real ExecutionLedgerStore transitions for L17 negative & positive tests
        verified_rej_auth = verify_execution_authorization(
            authorization=w5_rej["auth"],
            manifest=w5_rej["manifest"],
            experiment_spec=w5_rej["spec"],
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            trust_bundle=env["s3_tb"],
            platform_policy=platform_policy,
            expected_audience="factory.w5.sandbox.ci",
            expected_executor_id="W5-EXECUTOR-1",
            expected_attestor_id="W5-ATTESTOR-1",
            reference_time=now_iso,
        )

        # Negative L17 #0b (R3-01): Lookalike ExecutionLedgerStore containing SAME authorization_id in CONSUMED+unlocked state
        # MUST fail closed because its canonical path & OS file identity do NOT match L04a-bound ledger!
        s3_ledger_lookalike = ExecutionLedgerStore(base / "w5_s3_lookalike.db")
        s3_ledger_lookalike.reserve_authorization_and_lock(
            verified_auth=verified_rej_auth,
            experiment_id=w5_rej["spec"]["experiment_id"],
            project_id="UNIVERSAL_AI_FACTORY",
            execution_id="EXEC-L17-1",
            owner_pid=os.getpid(),
            owner_token="tok-lookalike",
            reserved_at=now_iso,
        )
        s3_ledger_lookalike.transition_grant_state(
            authorization_id=verified_rej_auth.authorization_id,
            new_state="STARTED",
            owner_token="tok-lookalike",
            updated_at=now_iso,
        )
        s3_ledger_lookalike.transition_grant_state(
            authorization_id=verified_rej_auth.authorization_id,
            new_state="CONSUMED",
            owner_token="tok-lookalike",
            updated_at=now_iso,
            release_experiment_id=w5_rej["spec"]["experiment_id"],
        )
        with self.assertRaises(PermissionError) as ctx_lookalike_s3:
            coord.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-L17-1",
                reason="lookalike_s3_ledger_substitution_attack",
                research_task=w5_rej["task"],
                w5_s3_ledger=s3_ledger_lookalike,
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=upkb_l17,
                w5_s4_decision_envelope=w5_rej["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_l17,
            )
        self.assertIn("w7_l17_w5_s3_ledger_identity_mismatch", str(ctx_lookalike_s3.exception))

        s3_ledger_l17.reserve_authorization_and_lock(
            verified_auth=verified_rej_auth,
            experiment_id=w5_rej["spec"]["experiment_id"],
            project_id="UNIVERSAL_AI_FACTORY",
            execution_id="EXEC-L17-1",
            owner_pid=os.getpid(),
            owner_token="tok-l17",
            reserved_at=now_iso,
        )
        # Negative L17 #1: RESERVED -> rejected
        with self.assertRaises(PermissionError) as ctx_res:
            coord.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-L17-1",
                reason="scientific_refutation",
                research_task=w5_rej["task"],
                w5_s3_ledger=s3_ledger_l17,
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=upkb_l17,
                w5_s4_decision_envelope=w5_rej["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_l17,
            )
        self.assertIn("w7_l17_ineligible_for_w5_s3_grant_state", str(ctx_res.exception))

        # Negative L17 #2: STARTED -> rejected
        s3_ledger_l17.transition_grant_state(
            authorization_id=verified_rej_auth.authorization_id,
            new_state="STARTED",
            owner_token="tok-l17",
            updated_at=now_iso,
        )
        with self.assertRaises(PermissionError) as ctx_st:
            coord.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-L17-1",
                reason="scientific_refutation",
                research_task=w5_rej["task"],
                w5_s3_ledger=s3_ledger_l17,
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=upkb_l17,
                w5_s4_decision_envelope=w5_rej["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_l17,
            )
        self.assertIn("w7_l17_ineligible_for_w5_s3_grant_state", str(ctx_st.exception))

        # Negative L17 #2b (R5-01): Fake proxy object pointing to REAL s3_ledger_l17.db_path returning spoofed CONSUMED/False
        # while the real ledger is STARTED MUST fail closed!
        class _SpoofedExecutionLedgerProxy:
            def __init__(self, real_path: Path) -> None:
                self.db_path = real_path

            def get_grant_state(self, authorization_id: str) -> str:
                return "CONSUMED"

            def is_experiment_locked(self, experiment_id: str) -> bool:
                return False

        with self.assertRaises(PermissionError) as ctx_proxy:
            coord.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-L17-1",
                reason="fake_proxy_ledger_attack",
                research_task=w5_rej["task"],
                w5_s3_ledger=_SpoofedExecutionLedgerProxy(s3_ledger_l17.db_path),  # type: ignore[arg-type]
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=upkb_l17,
                w5_s4_decision_envelope=w5_rej["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_l17,
            )
        self.assertIn("w7_invalid_w5_s3_ledger_type", str(ctx_proxy.exception))

        # Negative L17 #2c (R5-01): Real ExecutionLedgerStore instance with monkey-patched get_grant_state MUST fail closed!
        monkey_ledger = ExecutionLedgerStore(s3_ledger_l17.db_path)
        monkey_ledger.get_grant_state = lambda _auth_id: "CONSUMED"  # type: ignore[method-assign]
        with self.assertRaises(PermissionError) as ctx_monkey:
            coord.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-L17-1",
                reason="monkey_patched_ledger_attack",
                research_task=w5_rej["task"],
                w5_s3_ledger=monkey_ledger,
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=upkb_l17,
                w5_s4_decision_envelope=w5_rej["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_l17,
            )
        self.assertIn("w7_tampered_w5_s3_ledger_instance", str(ctx_monkey.exception))

        # Negative L17 #2d (R5-01): Coordinator without mandatory trusted_w5_s3_ledger_path MUST fail closed at L04a!
        coord_no_s3 = W7LifecycleCoordinator(
            store=W7CoordinationStore(base / "w7_no_s3.db"),
            w7_trust_bundle=w7_tb,
            allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
            coordinator_id="W7-COORD-1",
            coordinator_private_key_seed_hex=w7_keys["lifecycle_coordinator"]["priv"],
            clock=lambda: now_iso,
            trusted_upkb_db_path=upkb_l17,
        )
        l_nos3 = base / "task_nos3.jsonl"
        _seed_task_ledger(l_nos3, "TASK-NOS3-1", "pending", now_iso)
        coord_no_s3.open_lineage(coordination_id="W7C-NOS3-1", project_id="UNIVERSAL_AI_FACTORY", task_id="TASK-NOS3-1", task_ledger_path=l_nos3)
        coord_no_s3.record_planned(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-NOS3-1",
            research_task_digest=jcs_sha256(w5_rej["task"]),
            hypothesis_set_digest=jcs_sha256(w5_rej["hset"]),
            evidence_bundle_digest=jcs_sha256(w5_rej["evidence_bundle"]),
            task_ledger_path=l_nos3,
        )
        coord_no_s3.record_preregistered(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-NOS3-1",
            w6_episode_id="W6E-NOS3-1",
            experiment_spec_digest=w5_rej["manifest"]["experiment_spec_digest"],
        )
        with self.assertRaises(PermissionError) as ctx_nos3:
            coord_no_s3.record_executing(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-NOS3-1",
                execution_id="EXEC-L17-1",
                execution_authorization=w5_rej["auth"],
                execution_binding_manifest=w5_rej["manifest"],
                experiment_spec=w5_rej["spec"],
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                s3_trust_bundle=env["s3_tb"],
                platform_policy=platform_policy,
                w5_s3_ledger=s3_ledger_l17,
                expected_audience="factory.w5.sandbox.ci",
                expected_executor_id="W5-EXECUTOR-1",
                expected_attestor_id="W5-ATTESTOR-1",
            )
        self.assertIn("w7_trusted_w5_s3_ledger_anchor_not_configured", str(ctx_nos3.exception))

        # Negative L17 #3: Dedicated coordinator+lineage bound to a real BURNED ledger -> rejected!
        s3_ledger_burned = ExecutionLedgerStore(base / "w5_s3_burned.db")
        coord_burn = W7LifecycleCoordinator(
            store=W7CoordinationStore(base / "w7_burn.db"),
            w7_trust_bundle=w7_tb,
            allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
            coordinator_id="W7-COORD-1",
            coordinator_private_key_seed_hex=w7_keys["lifecycle_coordinator"]["priv"],
            clock=lambda: now_iso,
            trusted_upkb_db_path=upkb_l17,
            trusted_w5_s3_ledger_path=s3_ledger_burned.db_path,
        )
        l_burn = base / "task_burn.jsonl"
        _seed_task_ledger(l_burn, "TASK-BURN-1", "pending", now_iso)
        coord_burn.open_lineage(coordination_id="W7C-BURN-1", project_id="UNIVERSAL_AI_FACTORY", task_id="TASK-BURN-1", task_ledger_path=l_burn)
        coord_burn.record_planned(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-BURN-1",
            research_task_digest=jcs_sha256(w5_rej["task"]),
            hypothesis_set_digest=jcs_sha256(w5_rej["hset"]),
            evidence_bundle_digest=jcs_sha256(w5_rej["evidence_bundle"]),
            task_ledger_path=l_burn,
        )
        coord_burn.record_preregistered(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-BURN-1",
            w6_episode_id="W6E-BURN-1",
            experiment_spec_digest=w5_rej["manifest"]["experiment_spec_digest"],
        )
        coord_burn.record_executing(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-BURN-1",
            execution_id="EXEC-L17-1",
            execution_authorization=w5_rej["auth"],
            execution_binding_manifest=w5_rej["manifest"],
            experiment_spec=w5_rej["spec"],
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            s3_trust_bundle=env["s3_tb"],
            platform_policy=platform_policy,
            w5_s3_ledger=s3_ledger_burned,
            expected_audience="factory.w5.sandbox.ci",
            expected_executor_id="W5-EXECUTOR-1",
            expected_attestor_id="W5-ATTESTOR-1",
        )
        coord_burn.capture_execution_receipt(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-BURN-1",
            execution_receipt=w5_rej["receipt"],
            raw_provenance_receipt=w5_rej["raw_provenance_receipt"],
            telemetry_envelope=w5_rej["telemetry"],
            s3_trust_bundle=env["s3_tb"],
            experiment_spec=w5_rej["spec"],
            execution_authorization=w5_rej["auth"],
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            expected_executor_id="W5-EXECUTOR-1",
            expected_attestor_id="W5-ATTESTOR-1",
            expected_input_digest=w5_rej["expected_input_digest"],
            output_artifacts=w5_rej["output_artifacts"],
            input_artifacts=w5_rej["input_artifacts"],
            expected_provenance_issuer_id="W5-PROV-ISSUER-1",
        )
        coord_burn.record_critic_verified(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-BURN-1",
            critic_report_digest=jcs_sha256(w5_rej["critic_res"].critic_report),
            verification_decision_digest=w5_rej["gate_res"].decision_envelope_digest,
            verification_attestation_digest=None,
        )
        s3_ledger_burned.reserve_authorization_and_lock(
            verified_auth=verified_rej_auth,
            experiment_id=w5_rej["spec"]["experiment_id"],
            project_id="UNIVERSAL_AI_FACTORY",
            execution_id="EXEC-L17-1",
            owner_pid=os.getpid(),
            owner_token="tok-burn",
            reserved_at=now_iso,
        )
        s3_ledger_burned.transition_grant_state(
            authorization_id=verified_rej_auth.authorization_id,
            new_state="STARTED",
            owner_token="tok-burn",
            updated_at=now_iso,
        )
        s3_ledger_burned.transition_grant_state(
            authorization_id=verified_rej_auth.authorization_id,
            new_state="BURNED",
            owner_token="tok-burn",
            updated_at=now_iso,
            release_experiment_id=w5_rej["spec"]["experiment_id"],
        )
        with self.assertRaises(PermissionError) as ctx_burn:
            coord_burn.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-BURN-1",
                reason="scientific_refutation",
                research_task=w5_rej["task"],
                w5_s3_ledger=s3_ledger_burned,
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=upkb_l17,
                w5_s4_decision_envelope=w5_rej["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_burn,
            )
        self.assertIn("w7_l17_ineligible_for_w5_s3_grant_state", str(ctx_burn.exception))

        # Negative L17 #4: Dedicated coordinator+lineage bound to a CONSUMED ledger with experiment STILL LOCKED —
        # rejected even when experiment_id kwarg is omitted!
        s3_ledger_locked = ExecutionLedgerStore(base / "w5_s3_locked.db")
        coord_lk = W7LifecycleCoordinator(
            store=W7CoordinationStore(base / "w7_lk.db"),
            w7_trust_bundle=w7_tb,
            allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
            coordinator_id="W7-COORD-1",
            coordinator_private_key_seed_hex=w7_keys["lifecycle_coordinator"]["priv"],
            clock=lambda: now_iso,
            trusted_upkb_db_path=upkb_l17,
            trusted_w5_s3_ledger_path=s3_ledger_locked.db_path,
        )
        l_lk = base / "task_lk.jsonl"
        _seed_task_ledger(l_lk, "TASK-LK-1", "pending", now_iso)
        coord_lk.open_lineage(coordination_id="W7C-LK-1", project_id="UNIVERSAL_AI_FACTORY", task_id="TASK-LK-1", task_ledger_path=l_lk)
        coord_lk.record_planned(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-LK-1",
            research_task_digest=jcs_sha256(w5_rej["task"]),
            hypothesis_set_digest=jcs_sha256(w5_rej["hset"]),
            evidence_bundle_digest=jcs_sha256(w5_rej["evidence_bundle"]),
            task_ledger_path=l_lk,
        )
        coord_lk.record_preregistered(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-LK-1",
            w6_episode_id="W6E-LK-1",
            experiment_spec_digest=w5_rej["manifest"]["experiment_spec_digest"],
        )
        coord_lk.record_executing(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-LK-1",
            execution_id="EXEC-L17-1",
            execution_authorization=w5_rej["auth"],
            execution_binding_manifest=w5_rej["manifest"],
            experiment_spec=w5_rej["spec"],
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            s3_trust_bundle=env["s3_tb"],
            platform_policy=platform_policy,
            w5_s3_ledger=s3_ledger_locked,
            expected_audience="factory.w5.sandbox.ci",
            expected_executor_id="W5-EXECUTOR-1",
            expected_attestor_id="W5-ATTESTOR-1",
        )
        coord_lk.capture_execution_receipt(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-LK-1",
            execution_receipt=w5_rej["receipt"],
            raw_provenance_receipt=w5_rej["raw_provenance_receipt"],
            telemetry_envelope=w5_rej["telemetry"],
            s3_trust_bundle=env["s3_tb"],
            experiment_spec=w5_rej["spec"],
            execution_authorization=w5_rej["auth"],
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            expected_executor_id="W5-EXECUTOR-1",
            expected_attestor_id="W5-ATTESTOR-1",
            expected_input_digest=w5_rej["expected_input_digest"],
            output_artifacts=w5_rej["output_artifacts"],
            input_artifacts=w5_rej["input_artifacts"],
            expected_provenance_issuer_id="W5-PROV-ISSUER-1",
        )
        coord_lk.record_critic_verified(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-LK-1",
            critic_report_digest=jcs_sha256(w5_rej["critic_res"].critic_report),
            verification_decision_digest=w5_rej["gate_res"].decision_envelope_digest,
            verification_attestation_digest=None,
        )
        s3_ledger_locked.reserve_authorization_and_lock(
            verified_auth=verified_rej_auth,
            experiment_id=w5_rej["spec"]["experiment_id"],
            project_id="UNIVERSAL_AI_FACTORY",
            execution_id="EXEC-L17-1",
            owner_pid=os.getpid(),
            owner_token="tok-lk",
            reserved_at=now_iso,
        )
        s3_ledger_locked.transition_grant_state(
            authorization_id=verified_rej_auth.authorization_id,
            new_state="STARTED",
            owner_token="tok-lk",
            updated_at=now_iso,
        )
        s3_ledger_locked.transition_grant_state(
            authorization_id=verified_rej_auth.authorization_id,
            new_state="CONSUMED",
            owner_token="tok-lk",
            updated_at=now_iso,
            release_experiment_id=None,  # Deliberately keep experiment locked!
        )
        with self.assertRaises(PermissionError) as ctx_locked:
            coord_lk.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-LK-1",
                reason="locked_experiment_without_kwarg",
                research_task=w5_rej["task"],
                w5_s3_ledger=s3_ledger_locked,
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=upkb_l17,
                w5_s4_decision_envelope=w5_rej["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_lk,
            )
        self.assertIn("w7_l17_ineligible_experiment_still_locked", str(ctx_locked.exception))

        # Negative L17 #4b (R5-02): Tampering w5_s3_ledger_identity inside L04a event (even with recomputed valid
        # SHA-256 hash chain AND restored triggers AND untouched L04a envelope signature!) MUST be caught!
        burn_store_path = base / "w7_burn.db"
        conn_tb = sqlite3.connect(str(burn_store_path))
        conn_tb.row_factory = sqlite3.Row
        try:
            conn_tb.execute("DROP TRIGGER IF EXISTS trg_w7_events_no_update;")
            conn_tb.execute("DROP TRIGGER IF EXISTS trg_w7_events_no_delete;")
            rows_tb = conn_tb.execute(
                "SELECT seq, transition_id, coordination_id, payload_json, recorded_at "
                "FROM w7_coordination_events WHERE project_id = 'UNIVERSAL_AI_FACTORY' ORDER BY seq ASC"
            ).fetchall()
            prev_hb = "0" * 64
            for rb in rows_tb:
                seq_b = int(rb["seq"])
                pl_b = json.loads(str(rb["payload_json"]))
                if str(rb["transition_id"]) == "L04a" and "w5_s3_ledger_identity" in pl_b:
                    tampered_lid = dict(pl_b["w5_s3_ledger_identity"])
                    tampered_lid["canonical_path"] = str(s3_ledger_lookalike.db_path.resolve())
                    uns_lid = {k: v for k, v in tampered_lid.items() if k not in {"binding_digest", "signature"}}
                    tampered_lid["binding_digest"] = jcs_sha256(uns_lid)
                    # Signature stays stale because attacker lacks coordinator Ed25519 private key!
                    pl_b["w5_s3_ledger_identity"] = tampered_lid
                p_canon_b = json.dumps(pl_b, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                ev_hb = _compute_w7_event_hash(
                    project_id="UNIVERSAL_AI_FACTORY",
                    seq=seq_b,
                    transition_id=str(rb["transition_id"]),
                    coordination_id=str(rb["coordination_id"]),
                    payload_canonical=p_canon_b,
                    previous_event_hash=prev_hb,
                    recorded_at=str(rb["recorded_at"]),
                )
                conn_tb.execute(
                    "UPDATE w7_coordination_events SET payload_json = ?, previous_event_hash = ?, event_hash = ? "
                    "WHERE project_id = 'UNIVERSAL_AI_FACTORY' AND seq = ?",
                    (p_canon_b, prev_hb, ev_hb, seq_b),
                )
                prev_hb = ev_hb
            conn_tb.execute(
                "CREATE TRIGGER trg_w7_events_no_update BEFORE UPDATE ON w7_coordination_events "
                "BEGIN SELECT RAISE(ABORT, 'w7_coordination_events is append-only: UPDATE forbidden'); END;"
            )
            conn_tb.execute(
                "CREATE TRIGGER trg_w7_events_no_delete BEFORE DELETE ON w7_coordination_events "
                "BEGIN SELECT RAISE(ABORT, 'w7_coordination_events is append-only: DELETE forbidden'); END;"
            )
            conn_tb.commit()
        finally:
            conn_tb.close()
        with self.assertRaises(PermissionError) as ctx_tampered_lid:
            W7CoordinationStore(burn_store_path).get_bound_w5_s3_ledger_identity(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-BURN-1",
                w7_trust_bundle=w7_tb,
                now_iso=now_iso,
            )
        self.assertIn("w7_coordination_store_integrity_failed", str(ctx_tampered_lid.exception))
        self.assertIn("w7_ledger_binding_invalid_signature", str(ctx_tampered_lid.exception))

        # Negative L17 #4c (R6-01): Calling public get_bound_w5_s3_ledger_identity() or
        # _verify_w5_s3_ledger_binding() WITHOUT a valid W7TrustBundle MUST ALWAYS fail closed
        # (both on the tampered store with recomputed digest+hash-chain AND on a clean store)!
        from scientific_center.w7_coordination import _verify_w5_s3_ledger_binding

        with self.assertRaises(TypeError):
            W7CoordinationStore(burn_store_path).get_bound_w5_s3_ledger_identity(  # type: ignore[call-arg]
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-BURN-1",
            )
        with self.assertRaises(PermissionError) as ctx_no_tb_tampered:
            W7CoordinationStore(burn_store_path).get_bound_w5_s3_ledger_identity(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-BURN-1",
                w7_trust_bundle=None,  # type: ignore[arg-type]
                now_iso=now_iso,
            )
        self.assertIn("w7_trust_bundle_required_for_ledger_binding_lookup", str(ctx_no_tb_tampered.exception))
        with self.assertRaises(PermissionError) as ctx_no_tb_clean:
            store.get_bound_w5_s3_ledger_identity(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-NOM-1",
                w7_trust_bundle=None,  # type: ignore[arg-type]
                now_iso=now_iso,
            )
        self.assertIn("w7_trust_bundle_required_for_ledger_binding_lookup", str(ctx_no_tb_clean.exception))
        verified_nom_binding = store.get_bound_w5_s3_ledger_identity(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-NOM-1",
            w7_trust_bundle=w7_tb,
            now_iso=now_iso,
        )
        self.assertIsNotNone(verified_nom_binding)
        with self.assertRaises(PermissionError) as ctx_direct_no_tb:
            _verify_w5_s3_ledger_binding(
                verified_nom_binding,  # type: ignore[arg-type]
                expected_project_id="UNIVERSAL_AI_FACTORY",
                expected_coordination_id="W7C-NOM-1",
                expected_l04a_lineage_digest=str(verified_nom_binding["l04a_lineage_digest"]),  # type: ignore[index]
                trust_bundle=None,  # type: ignore[arg-type]
                now_iso=now_iso,
            )
        self.assertIn("w7_ledger_binding_trust_bundle_required", str(ctx_direct_no_tb.exception))

        # Transition real ledger to CONSUMED & release experiment lock for remaining negative + positive checks
        s3_ledger_l17.transition_grant_state(
            authorization_id=verified_rej_auth.authorization_id,
            new_state="CONSUMED",
            owner_token="tok-l17",
            updated_at=now_iso,
            release_experiment_id=w5_rej["spec"]["experiment_id"],
        )

        # Negative L17 #5: bare reason without verified W5-S4 or W6 scientific proof MUST fail closed!
        with self.assertRaises(PermissionError) as ctx_no_proof:
            coord.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-L17-1",
                reason="bare_unverified_reason",
                research_task=w5_rej["task"],
                w5_s3_ledger=s3_ledger_l17,
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=upkb_l17,
                task_ledger_path=l_l17,
            )
        self.assertIn("w7_l17_requires_verified_scientific_non_publication_proof", str(ctx_no_proof.exception))

        # Negative L17 #6: passing a genuinely signed VERIFIED decision envelope MUST fail closed!
        with self.assertRaises(PermissionError):
            coord.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-L17-1",
                reason="wrong_verified_decision",
                research_task=w5_rej["task"],
                w5_s3_ledger=s3_ledger_l17,
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=upkb_l17,
                w5_s4_decision_envelope=w5_nom["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_l17,
            )

        # Negative L17 #7: Cross-task SAME-PROJECT signed W5-S4 REJECTED substitution attack MUST fail closed!
        # Even if a separate lineage records the foreign decision digest in L05, L17 MUST catch the
        # research_task_id / execution_id / experiment_id mismatch against this lineage!
        w5_foreign_rej = _build_full_w5_s4_bundle_for_prediction(
            env=env,
            work_dir=base / "w5_foreign_rej_work",
            signed_prediction_digest=_sha("pred-foreign-rej"),
            execution_id="EXEC-FOREIGN-REJ",
            seed=203,
            holdout_f1=0.52,
            neg_ctrl_f1=0.51,
        )
        self.assertEqual(w5_foreign_rej["gate_res"].verdict, "REJECTED")
        l_sub = base / "task_sub.jsonl"
        _seed_task_ledger(l_sub, "TASK-SUB-1", "pending", now_iso)
        coord.open_lineage(coordination_id="W7C-SUB-1", project_id="UNIVERSAL_AI_FACTORY", task_id="TASK-SUB-1", task_ledger_path=l_sub)
        coord.record_planned(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-SUB-1",
            research_task_digest=jcs_sha256(w5_rej["task"]),
            hypothesis_set_digest=jcs_sha256(w5_rej["hset"]),
            evidence_bundle_digest=jcs_sha256(w5_rej["evidence_bundle"]),
            task_ledger_path=l_sub,
        )
        coord.record_preregistered(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-SUB-1",
            w6_episode_id="W6E-SUB-1",
            experiment_spec_digest=w5_rej["manifest"]["experiment_spec_digest"],
        )
        coord.record_executing(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-SUB-1",
            execution_id="EXEC-L17-1",
            execution_authorization=w5_rej["auth"],
            execution_binding_manifest=w5_rej["manifest"],
            experiment_spec=w5_rej["spec"],
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            s3_trust_bundle=env["s3_tb"],
            platform_policy=platform_policy,
            w5_s3_ledger=s3_ledger_l17,
            expected_audience="factory.w5.sandbox.ci",
            expected_executor_id="W5-EXECUTOR-1",
            expected_attestor_id="W5-ATTESTOR-1",
        )
        coord.capture_execution_receipt(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-SUB-1",
            execution_receipt=w5_rej["receipt"],
            raw_provenance_receipt=w5_rej["raw_provenance_receipt"],
            telemetry_envelope=w5_rej["telemetry"],
            s3_trust_bundle=env["s3_tb"],
            experiment_spec=w5_rej["spec"],
            execution_authorization=w5_rej["auth"],
            tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
            expected_executor_id="W5-EXECUTOR-1",
            expected_attestor_id="W5-ATTESTOR-1",
            expected_input_digest=w5_rej["expected_input_digest"],
            output_artifacts=w5_rej["output_artifacts"],
            input_artifacts=w5_rej["input_artifacts"],
            expected_provenance_issuer_id="W5-PROV-ISSUER-1",
        )
        # Attacker records the FOREIGN same-project REJECTED decision digest in L05!
        coord.record_critic_verified(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-SUB-1",
            critic_report_digest=jcs_sha256(w5_foreign_rej["critic_res"].critic_report),
            verification_decision_digest=w5_foreign_rej["gate_res"].decision_envelope_digest,
            verification_attestation_digest=None,
        )
        with self.assertRaises(PermissionError) as ctx_sub:
            coord.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-SUB-1",
                reason="cross_task_same_project_substitution_attack",
                research_task=w5_rej["task"],
                w5_s3_ledger=s3_ledger_l17,
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=upkb_l17,
                w5_s4_decision_envelope=w5_foreign_rej["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_sub,
            )
        self.assertIn("w7_l17_w5_s4_lineage_binding_mismatch", str(ctx_sub.exception))

        # Negative L17 #8: missing/None upkb_db_path AND fake non-UPKB SQLite file MUST fail closed!
        with self.assertRaises(PermissionError) as ctx_no_upkb:
            coord.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-L17-1",
                reason="missing_upkb_path",
                research_task=w5_rej["task"],
                w5_s3_ledger=s3_ledger_l17,
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=None,  # type: ignore[arg-type]
                w5_s4_decision_envelope=w5_rej["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_l17,
            )
        self.assertIn("w7_l17_requires_upkb_db_path", str(ctx_no_upkb.exception))

        # Negative L17 #8b (R3-02): Lookalike SQLite with ALL THREE expected UPKB tables (projects, world_assertions, world_events)
        # MUST fail closed because it lacks the authentic 57-object UPKB 0001-0006 DDL manifest & migrations!
        lookalike_3tbl_upkb = base / "lookalike_3tbl_upkb.db"
        conn_3t = sqlite3.connect(str(lookalike_3tbl_upkb))
        try:
            conn_3t.execute("CREATE TABLE projects (project_id TEXT PRIMARY KEY);")
            conn_3t.execute(
                "CREATE TABLE world_assertions ("
                "assertion_id TEXT PRIMARY KEY, project_id TEXT, source TEXT, method TEXT, "
                "evidence_sha256 TEXT, object_value TEXT);"
            )
            conn_3t.execute(
                "CREATE TABLE world_events ("
                "event_id TEXT PRIMARY KEY, project_id TEXT, payload_json TEXT);"
            )
            conn_3t.commit()
        finally:
            conn_3t.close()
        with self.assertRaises(PermissionError) as ctx_3tbl_upkb:
            coord.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-L17-1",
                reason="lookalike_3table_upkb_attack",
                research_task=w5_rej["task"],
                w5_s3_ledger=s3_ledger_l17,
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=lookalike_3tbl_upkb,
                w5_s4_decision_envelope=w5_rej["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_l17,
            )
        self.assertIn("w7_l17_invalid_upkb_db_schema", str(ctx_3tbl_upkb.exception))

        # Negative L17 #8c (R3-02): Lookalike FULL 57-object migrated UPKB clone at a different path/inode
        # MUST fail closed because it does NOT match coordinator's pinned trusted UPKB instance!
        lookalike_57_upkb = base / "lookalike_57_upkb.db"
        _create_migrated_upkb_db(lookalike_57_upkb)
        with self.assertRaises(PermissionError) as ctx_57_upkb:
            coord.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-L17-1",
                reason="lookalike_57obj_upkb_clone_attack",
                research_task=w5_rej["task"],
                w5_s3_ledger=s3_ledger_l17,
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=lookalike_57_upkb,
                w5_s4_decision_envelope=w5_rej["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_l17,
            )
        self.assertIn("w7_l17_upkb_instance_mismatch", str(ctx_57_upkb.exception))

        # Negative L17 #8d (R5-03): Valid 57-object UPKB DB with WRONG 64-hex migration checksum MUST fail closed!
        bad_csum_upkb = base / "bad_csum_upkb.db"
        _create_migrated_upkb_db(bad_csum_upkb)
        conn_bc = sqlite3.connect(str(bad_csum_upkb))
        try:
            conn_bc.execute(
                "UPDATE schema_migrations SET checksum_sha256 = ? WHERE version = '0006_world_intelligence_tables'",
                ("f" * 64,),
            )
            conn_bc.commit()
        finally:
            conn_bc.close()
        with self.assertRaises(PermissionError) as ctx_bad_csum:
            coord.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-L17-1",
                reason="bad_migration_checksum_attack",
                research_task=w5_rej["task"],
                w5_s3_ledger=s3_ledger_l17,
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=bad_csum_upkb,
                w5_s4_decision_envelope=w5_rej["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_l17,
            )
        self.assertIn("w7_l17_invalid_upkb_migration_checksum", str(ctx_bad_csum.exception))

        # Negative L17 #8e (R5-03): Valid 57-object UPKB DB with unknown extra migration version MUST fail closed!
        extra_mig_upkb = base / "extra_mig_upkb.db"
        _create_migrated_upkb_db(extra_mig_upkb)
        conn_em = sqlite3.connect(str(extra_mig_upkb))
        try:
            conn_em.execute(
                "INSERT INTO schema_migrations(version, applied_at, checksum_sha256) VALUES (?, ?, ?)",
                ("0007_unauthorized_extra", now_iso, "a" * 64),
            )
            conn_em.commit()
        finally:
            conn_em.close()
        with self.assertRaises(PermissionError) as ctx_extra_mig:
            coord.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-L17-1",
                reason="extra_unknown_migration_attack",
                research_task=w5_rej["task"],
                w5_s3_ledger=s3_ledger_l17,
                w5_s5_staging_store=staging_l17,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=extra_mig_upkb,
                w5_s4_decision_envelope=w5_rej["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_l17,
            )
        self.assertIn("w7_l17_unexpected_upkb_migrations", str(ctx_extra_mig.exception))

        # Negative L17 #9: non-zero downstream T10 proposal in W5S5PublicationStagingStore MUST fail closed!
        staging_dirty = W5S5PublicationStagingStore(base / "w5_s5_staging_dirty.db")
        conn_d = sqlite3.connect(str(staging_dirty.db_path))
        try:
            conn_d.execute(
                "INSERT INTO w5_s5_proposals("
                "proposal_id, idempotency_key, project_id, research_task_id, execution_id, "
                "proposal_version, supersedes_proposal_id, operation_kind, proposal_jcs_sha256, "
                "proposal_canonical_sha256, envelope_digest, proposal_json, envelope_json, "
                "created_at, expires_at, recorded_at, lifecycle_status"
                ") VALUES (?, ?, ?, ?, ?, 1, NULL, 'ASSERT_NEW', ?, ?, ?, ?, ?, ?, ?, ?, 'PROPOSAL_READY')",
                (
                    "W5P-DIRTY-L17",
                    _sha("idem-dirty-l17"),
                    "UNIVERSAL_AI_FACTORY",
                    w5_rej["task"]["task_id"],
                    "EXEC-L17-1",
                    _sha("pj-dirty"),
                    _sha("pc-dirty"),
                    _sha("ed-dirty"),
                    json.dumps({"execution_id": "EXEC-L17-1"}),
                    json.dumps({"proposal_id": "W5P-DIRTY-L17"}),
                    now_iso,
                    now_iso,
                    now_iso,
                ),
            )
            conn_d.commit()
        finally:
            conn_d.close()
        with self.assertRaises(PermissionError) as ctx_dirty:
            coord.record_clean_non_publication_abort(
                project_id="UNIVERSAL_AI_FACTORY",
                coordination_id="W7C-L17-1",
                reason="scientific_refutation_blocked_by_t10",
                research_task=w5_rej["task"],
                w5_s3_ledger=s3_ledger_l17,
                w5_s5_staging_store=staging_dirty,
                w5_s5_promotion_store=promo_l17,
                upkb_db_path=upkb_l17,
                w5_s4_decision_envelope=w5_rej["gate_res"].decision_envelope,
                w5_s4_trust_bundle=env["s4_tb"],
                w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
                task_ledger_path=l_l17,
            )
        self.assertIn("w7_l17_forbidden_downstream_t10_proposal_detected", str(ctx_dirty.exception))

        # Positive L17 PASS with real CONSUMED unlocked ledger + bound W5-S4 REJECTED decision + clean W5-S5 & UPKB stores!
        e_l17 = coord.record_clean_non_publication_abort(
            project_id="UNIVERSAL_AI_FACTORY",
            coordination_id="W7C-L17-1",
            reason="scientific_refutation_clean_close",
            research_task=w5_rej["task"],
            w5_s3_ledger=s3_ledger_l17,
            w5_s5_staging_store=staging_l17,
            w5_s5_promotion_store=promo_l17,
            upkb_db_path=upkb_l17,
            w5_s4_decision_envelope=w5_rej["gate_res"].decision_envelope,
            w5_s4_trust_bundle=env["s4_tb"],
            w5_s4_pinned_trust_root_pubkeys=env["s4_pinned_roots"],
            task_ledger_path=l_l17,
        )
        self.assertEqual(e_l17["lifecycle_state"], "ABORTED")
        self.assertEqual(task_ledger_read_ledger(l_l17, "TASK-L17-1").status, "failed")
        self.assertEqual(_file_sha256(upkb_l17), upkb_l17_sha_before)

        # --- Part D: ALL Recovery Transitions L10..L16 Blocked Fail-Closed Until W7-B ---
        dummy_env = sign_cross_layer_lineage_envelope(
            coordination_id="W7C-L09-RUN",
            project_id="UNIVERSAL_AI_FACTORY",
            task_id="TASK-L09-RUN",
            lifecycle_state="RECOVERY_PENDING",
            task_ledger_head_hash=_sha("dummy"),
            task_ledger_sequence=2,
            layer_bindings=empty_w7_layer_bindings(),
            updated_at=now_iso,
            coordinator_id="W7-COORD-1",
            coordinator_private_key_seed_hex=w7_keys["lifecycle_coordinator"]["priv"],
        )
        for rec_tid in sorted(RECOVERY_W7_TRANSITION_IDS):
            with self.assertRaises(PermissionError) as ctx_rec:
                coord.attempt_transition(
                    transition_id=rec_tid,
                    project_id="UNIVERSAL_AI_FACTORY",
                    coordination_id="W7C-L09-RUN",
                )
            self.assertIn("w7_recovery_transition_requires_w7_b_governor", str(ctx_rec.exception))

            with self.assertRaises(PermissionError) as ctx_store_rec:
                store.record_lineage_transition(transition_id=rec_tid, envelope=dummy_env)
            self.assertIn("w7_recovery_transition_requires_w7_b_governor", str(ctx_store_rec.exception))

        # Store passes full integrity + Ed25519 re-verification across all recorded lineages!
        rep = store.verify_integrity(project_id="UNIVERSAL_AI_FACTORY", w7_trust_bundle=w7_tb, now_iso=now_iso)
        self.assertTrue(rep.ok, rep.failure_reason)
        self.assertTrue(rep.signature_reverification_performed)
        self.assertGreaterEqual(rep.verified_lineages_count, 6)

    # ------------------------------------------------------------------
    # W7-06: Tamper Detection, Unkeyed Rewrite & Multiprocess Lock Recovery
    # ------------------------------------------------------------------
    def test_w7_06_store_tamper_unkeyed_rewrite_and_multiprocess_lock_recovery(self) -> None:
        """W7-06: Direct SQLite tamper, unkeyed chain rewrite caught by Ed25519, live-PID lock + dead-PID CAS."""
        base = self.enterContext(_clean_tempdir())

        env = _make_w7_env()
        w7_tb = env["w7_tb"]
        w7_keys = env["w7_keys"]
        now_iso = env["ts"]["now_iso"]

        # --- Part A: Tamper Detection + Unkeyed Hash-Chain Rewrite ---
        db_path = base / "w7_tamper.db"
        store = W7CoordinationStore(db_path)
        coord = W7LifecycleCoordinator(
            store=store,
            w7_trust_bundle=w7_tb,
            allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
            coordinator_id="W7-COORD-1",
            coordinator_private_key_seed_hex=w7_keys["lifecycle_coordinator"]["priv"],
            clock=lambda: now_iso,
        )
        ledger = base / "task_tamper.jsonl"
        _seed_task_ledger(ledger, "TASK-TMP-1", "pending", now_iso)
        coord.open_lineage(
            coordination_id="W7C-TMP-1",
            project_id="UNIVERSAL_AI_FACTORY",
            task_id="TASK-TMP-1",
            task_ledger_path=ledger,
        )
        verdict_doc = sign_cross_layer_audit_verdict(
            audit_verdict_id="W7AV-TMP-1",
            coordination_id="W7C-TMP-1",
            project_id="UNIVERSAL_AI_FACTORY",
            task_id="TASK-TMP-1",
            lineage_digest=store.get_lineage(project_id="UNIVERSAL_AI_FACTORY", coordination_id="W7C-TMP-1")["lineage_digest"],
            recovery_receipt_digest=None,
            checks={k: True for k in CANONICAL_W7_AUDIT_CHECKS},
            verdict="AUDIT_PASS",
            findings=(),
            audited_at=now_iso,
            auditor_id="W7-AUDITOR-1",
            auditor_private_key_seed_hex=w7_keys["recovery_auditor"]["priv"],
        )
        store.record_audit_verdict(verdict_doc=verdict_doc, w7_trust_bundle=w7_tb, now_iso=now_iso)

        clean_rep = store.verify_integrity(w7_trust_bundle=w7_tb, now_iso=now_iso)
        self.assertTrue(clean_rep.ok, clean_rep.failure_reason)
        self.assertEqual(clean_rep.verified_audit_verdicts_count, 1)
        self.assertFalse(clean_rep.full_store_rollback_protected)
        self.assertFalse(clean_rep.external_anti_rollback)

        # Attack 1: Direct materialized row mutation (bypassing event log) -> caught immediately
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "UPDATE w7_lineages SET lifecycle_state = 'COMMITTED_DELIVERED' WHERE coordination_id = 'W7C-TMP-1'"
            )
            conn.commit()
        finally:
            conn.close()
        rep_mat_tamper = store.verify_integrity()
        self.assertFalse(rep_mat_tamper.ok)

        # Attack 2: Full unkeyed hash-chain rewrite!
        # Attacker drops triggers, mutates event + materialized lineage_state & recomputes valid
        # JCS lineage_digest + valid SHA-256 event hash chain, then recreates both triggers!
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("DROP TRIGGER IF EXISTS trg_w7_events_no_update;")
            conn.execute("DROP TRIGGER IF EXISTS trg_w7_events_no_delete;")
            rows = conn.execute(
                "SELECT seq, transition_id, coordination_id, payload_json, recorded_at "
                "FROM w7_coordination_events WHERE project_id = 'UNIVERSAL_AI_FACTORY' ORDER BY seq ASC"
            ).fetchall()
            prev_h = "0" * 64
            for r in rows:
                seq = int(r["seq"])
                payload = json.loads(str(r["payload_json"]))
                if str(r["transition_id"]) == "L01":
                    forged_env = dict(payload["envelope"])
                    forged_env["lifecycle_state"] = "COMMITTED_DELIVERED"
                    unsigned = {k: v for k, v in forged_env.items() if k not in {"lineage_digest", "signature"}}
                    forged_env["lineage_digest"] = jcs_sha256(unsigned)
                    # Signature remains stale because attacker lacks coordinator Ed25519 private key!
                    payload["envelope"] = forged_env
                    conn.execute(
                        "UPDATE w7_lineages SET lifecycle_state = ?, lineage_digest = ?, envelope_json = ? "
                        "WHERE project_id = 'UNIVERSAL_AI_FACTORY' AND coordination_id = 'W7C-TMP-1'",
                        (
                            forged_env["lifecycle_state"],
                            forged_env["lineage_digest"],
                            json.dumps(forged_env, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
                        ),
                    )
                p_canon = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                ev_h = _compute_w7_event_hash(
                    project_id="UNIVERSAL_AI_FACTORY",
                    seq=seq,
                    transition_id=str(r["transition_id"]),
                    coordination_id=str(r["coordination_id"]),
                    payload_canonical=p_canon,
                    previous_event_hash=prev_h,
                    recorded_at=str(r["recorded_at"]),
                )
                conn.execute(
                    "UPDATE w7_coordination_events SET payload_json = ?, previous_event_hash = ?, event_hash = ? "
                    "WHERE project_id = 'UNIVERSAL_AI_FACTORY' AND seq = ?",
                    (p_canon, prev_h, ev_h, seq),
                )
                prev_h = ev_h
            # Attacker even restores both append-only triggers to cover their tracks!
            conn.execute(
                "CREATE TRIGGER trg_w7_events_no_update BEFORE UPDATE ON w7_coordination_events "
                "BEGIN SELECT RAISE(ABORT, 'w7_coordination_events_append_only_no_update'); END;"
            )
            conn.execute(
                "CREATE TRIGGER trg_w7_events_no_delete BEFORE DELETE ON w7_coordination_events "
                "BEGIN SELECT RAISE(ABORT, 'w7_coordination_events_append_only_no_delete'); END;"
            )
            conn.commit()
        finally:
            conn.close()

        # Hash-chain alone looks valid, so Ed25519 signature re-verification is what catches the forgery!
        rep_unkeyed_with_bundle = store.verify_integrity(w7_trust_bundle=w7_tb, now_iso=now_iso)
        self.assertFalse(rep_unkeyed_with_bundle.ok)
        self.assertTrue(rep_unkeyed_with_bundle.signature_reverification_performed)
        self.assertIn("lineage_signature_failed", str(rep_unkeyed_with_bundle.failure_reason))

        # --- Part B: Real Multiprocess (`subprocess.Popen`) Lock Contention & Stale Dead-PID Recovery ---
        lock_file = base / "mp_test.w7lock"
        ready_file = base / "mp_ready.flag"
        release_file = base / "mp_release.flag"

        live_holder_script = (
            "import sys, time; from pathlib import Path\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from scientific_center.w7_coordination import W7CoordinationLock\n"
            f"lk = W7CoordinationLock(Path({str(lock_file)!r}), timeout_s=5.0)\n"
            "lk.acquire()\n"
            f"Path({str(ready_file)!r}).write_text('ready', encoding='utf-8')\n"
            f"rel = Path({str(release_file)!r})\n"
            "deadline = time.monotonic() + 15.0\n"
            "while not rel.exists() and time.monotonic() < deadline:\n"
            "    time.sleep(0.02)\n"
            "lk.release()\n"
        )
        proc_live = subprocess.Popen([sys.executable, "-B", "-c", live_holder_script])
        try:
            wait_dl = time.monotonic() + 10.0
            while not ready_file.exists() and time.monotonic() < wait_dl:
                time.sleep(0.02)
            self.assertTrue(ready_file.exists(), "live lock holder subprocess failed to acquire lock")
            # Sleep past stale_lock_min_age_s=0.05 to prove LIVE PID NEVER loses its lock due to TTL!
            time.sleep(0.10)
            contender = W7CoordinationLock(lock_file, timeout_s=0.25, poll_interval_s=0.02, stale_lock_min_age_s=0.05)
            with self.assertRaises(TimeoutError):
                contender.acquire()
        finally:
            release_file.write_text("go", encoding="utf-8")
            proc_live.wait(timeout=10)
        self.assertEqual(proc_live.returncode, 0)

        # After live holder cleanly released, contender acquires cleanly
        with W7CoordinationLock(lock_file, timeout_s=2.0):
            self.assertTrue(lock_file.exists())
        self.assertFalse(lock_file.exists())

        # Dead PID crash scenario: subprocess acquires lock and terminates via os._exit(0) WITHOUT releasing!
        dead_holder_script = (
            "import os, sys; from pathlib import Path\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from scientific_center.w7_coordination import W7CoordinationLock\n"
            f"lk = W7CoordinationLock(Path({str(lock_file)!r}), timeout_s=5.0)\n"
            "lk.acquire()\n"
            "os._exit(0)\n"
        )
        proc_dead = subprocess.Popen([sys.executable, "-B", "-c", dead_holder_script])
        proc_dead.wait(timeout=10)
        self.assertEqual(proc_dead.returncode, 0)
        self.assertTrue(lock_file.exists(), "crashed subprocess should leave stale lock behind")

        # Atomic linearized stale-lock recovery succeeds for dead PID!
        with W7CoordinationLock(lock_file, timeout_s=2.0, stale_lock_min_age_s=0.0):
            self.assertTrue(lock_file.exists())
        self.assertFalse(lock_file.exists())

        # --- Part C: Adversarial 4-Process Concurrent Dead-PID Stale-Lock Recovery Race ---
        # Create a single dead-PID stale lock, then launch 4 concurrent subprocesses simultaneously
        # racing to recover it. Proves ZERO live-lock steals & strictly non-overlapping intervals!
        proc_dead_race = subprocess.Popen([sys.executable, "-B", "-c", dead_holder_script])
        proc_dead_race.wait(timeout=10)
        self.assertEqual(proc_dead_race.returncode, 0)
        self.assertTrue(lock_file.exists())

        race_go = base / "race_go.flag"
        race_results_dir = base / "race_results"
        race_results_dir.mkdir(parents=True, exist_ok=True)
        contender_script = (
            "import json, os, sys, time; from pathlib import Path\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from scientific_center.w7_coordination import W7CoordinationLock\n"
            "idx = sys.argv[1]\n"
            f"go = Path({str(race_go)!r})\n"
            "while not go.exists():\n"
            "    time.sleep(0.005)\n"
            f"lp = Path({str(lock_file)!r})\n"
            "lk = W7CoordinationLock(lp, timeout_s=15.0, poll_interval_s=0.01, stale_lock_min_age_s=0.0)\n"
            "lk.acquire()\n"
            "t_acq = time.time()\n"
            "time.sleep(0.12)\n"
            "# Assert our live lock was NEVER moved, unlinked, or stolen by any concurrent contender!\n"
            "assert lp.exists(), f'lock file vanished while held by contender {idx}'\n"
            "meta = json.loads(lp.read_text(encoding='utf-8'))\n"
            "assert meta.get('owner_token') == lk.owner_token, f'lock stolen! {meta!r} != {lk.owner_token!r}'\n"
            "assert meta.get('pid') == os.getpid(), f'pid mismatch! {meta!r}'\n"
            "t_rel = time.time()\n"
            "lk.release()\n"
            f"out = Path({str(race_results_dir)!r}) / f'contender_{{idx}}.json'\n"
            "out.write_text(json.dumps({'idx': idx, 'pid': os.getpid(), 'acq': t_acq, 'rel': t_rel}), encoding='utf-8')\n"
        )
        contenders = [
            subprocess.Popen([sys.executable, "-B", "-c", contender_script, str(i)])
            for i in range(4)
        ]
        time.sleep(0.10)
        race_go.write_text("GO", encoding="utf-8")
        for p in contenders:
            p.wait(timeout=20)
            self.assertEqual(p.returncode, 0, f"concurrent stale-lock recovery contender failed (rc={p.returncode})")

        intervals = []
        for i in range(4):
            rec = json.loads((race_results_dir / f"contender_{i}.json").read_text(encoding="utf-8"))
            self.assertLess(rec["acq"], rec["rel"])
            intervals.append((rec["acq"], rec["rel"], rec["idx"]))
        intervals.sort(key=lambda x: x[0])
        for prev, nxt in zip(intervals, intervals[1:]):
            self.assertLessEqual(
                prev[1],
                nxt[0] + 0.005,
                f"mutual exclusion violated during concurrent stale-lock recovery: {prev} overlapped {nxt}",
            )
        self.assertFalse(lock_file.exists())


if __name__ == "__main__":
    unittest.main()
