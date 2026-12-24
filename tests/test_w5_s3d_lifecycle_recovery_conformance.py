"""Cross-platform lifecycle, crash-recovery, multiprocess race & S3-01..S3-32 conformance suite (W5-S3-D).

Directly verifies every W5-S3-D requirement from
docs/W5_S3_CONTROLLED_SANDBOX_EXECUTION_SPEC_2026-12-24.md across BOTH Linux and Windows:
- S3-11 (Multi-Process Race): Spawns 6 independent OS Python subprocesses synchronized at a barrier
  file racing to reserve the exact same authorization on the same persistent SQLite ExecutionLedgerStore.
  Asserts EXACTLY ONE process succeeds (`RESERVED`) and ALL 5 competitors fail closed.
- S3-12 (Restart Anti-Replay & Crash Recovery): Spawns a real child Supervisor process that reserves a
  grant + active lock, kills it abruptly (`proc.kill()`), restarts recovery via `recover_stale_executions()`,
  verifies the dead grant transitions monotonically to `BURNED`, the dead lock is released, replaying the
  old grant after restart FAILS CLOSED, and a newly signed grant with fresh `authorization_id`/`nonce` succeeds.
- S3-28 (Live Single-Active Lock): Spawns a real LIVE holding subprocess keeping an active lock on
  `experiment_id`, verifies a distinct fresh authorization for the same `experiment_id` is rejected, AND
  verifies `recover_stale_executions()` NEVER steals a live process lock.
- S3-31 & S3-29 & S3-32 (End-to-End ControlledSandboxSupervisor on real OS sandbox — Linux bwrap / Windows
  AppContainer + Job Object):
  1. Valid production tool run -> `COMPLETED`, `execution_succeeded=True`, grant `CONSUMED`, lock released,
     full acyclic 3-step Receipt DAG verified (`state_committed=False`), authoritative UPKB untouched.
  2. Timeout run -> `TIMEOUT`, `execution_succeeded=False`, grant permanently `BURNED` (replay rejected!),
     lock released, zero false success.
  3. Re-run with fresh signed grant after burn -> succeeds cleanly!
- S3-13 & Section 9 Conformance Matrix Report (`S3-01`–`S3-32`):
  Verifies all 32 criteria records with mandatory Section 9 fields, rejects incomplete/duplicate matrices,
  honestly discloses `external_anti_rollback=False`, and verifies deterministic RFC 8785 JCS `report_digest`.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "UPKB" / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from scientific_center import (  # noqa: E402
    DEFAULT_TOOL_ALLOWLIST_REGISTRY,
    ConformanceEvidenceRecord,
    ControlledSandboxSupervisor,
    EffectiveResourceLimits,
    EphemeralW5S2Store,
    EvidenceItemCandidate,
    EvidenceRouteRequest,
    EvidenceRouter,
    ExecutionLedgerStore,
    ExperimentScheduleRequest,
    ExperimentScheduler,
    OriginIdentity,
    PlatformResourcePolicy,
    ResearchTaskRequest,
    SourceCandidate,
    TrustBundle,
    VerifiedAuthorizationResult,
    build_conformance_evidence_report,
    build_default_s3_criterion_specs,
    build_execution_binding_manifest,
    compute_canonical_dataset_manifest,
    execute_conformance_evidence_matrix,
    generate_ed25519_keypair,
    is_os_pid_alive,
    probe_linux_sandbox_capabilities,
    probe_windows_sandbox_capabilities,
    recover_stale_executions,
    resolve_git_head_sha,
    run_w5_s1_readonly_slice,
    sign_execution_authorization,
    verify_evidence_artifact,
    verify_git_worktree_clean,
)
import scientific_center.w5_execution_supervisor as _supervisor_mod  # noqa: E402
from scientific_center.w5_execution_supervisor import (  # noqa: E402
    _classify_win32_open_process_error,
)

HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None

SAMPLE_DATASET_FILES = {
    "data/chronological.csv": (
        b"ts,x,y\n"
        b"1,0.10,0\n"
        b"2,0.15,0\n"
        b"3,0.85,1\n"
        b"4,0.90,1\n"
        b"5,0.20,0\n"
        b"6,0.88,1\n"
        b"7,0.12,0\n"
        b"8,0.92,1\n"
    ),
}
_, SAMPLE_DATASET_FP = compute_canonical_dataset_manifest(SAMPLE_DATASET_FILES)

FIXED_TASK_TS = "2026-12-24T10:00:00Z"
FIXED_OBS_TS = "2026-12-24T10:05:00Z"
FIXED_ASSEMBLED_TS = "2026-12-24T10:10:00Z"
FIXED_BUNDLE_ISSUED = "2026-12-24T10:15:00Z"
FIXED_BUNDLE_EXPIRES = "2026-12-24T18:15:00Z"
FIXED_REV_OBS = "2026-12-24T10:19:00Z"
FIXED_AUTH_ISSUED = "2026-12-24T10:20:00Z"
FIXED_AUTH_EXPIRES = "2026-12-24T11:20:00Z"
FIXED_NOW = "2026-12-24T10:25:00Z"

SANDBOX_POL_SHA = hashlib.sha256(b"w5-s3d-sandbox-policy-v1").hexdigest()
ATTESTOR_POL_SHA = hashlib.sha256(b"w5-s3d-attestor-policy-v1").hexdigest()
AUTH_POL_SHA = hashlib.sha256(b"w5-s3d-auth-policy-v1").hexdigest()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_sample_dataset(root: Path) -> Path:
    ds_dir = root / "dataset_src"
    for rel, content in SAMPLE_DATASET_FILES.items():
        p = ds_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    return ds_dir


def _make_verified_auth_stub(
    authorization_id: str,
    nonce: str,
    experiment_id: str = "EXP-S3D-RACE-1",
    project_id: str = "UNIVERSAL_AI_FACTORY",
) -> VerifiedAuthorizationResult:
    return VerifiedAuthorizationResult(
        authorization_id=authorization_id,
        nonce=nonce,
        project_id=project_id,
        experiment_id=experiment_id,
        authorization_digest=_sha(f"{authorization_id}:{nonce}".encode("utf-8")),
        execution_request_digest=_sha(b"req-s3d"),
        effective_limits=EffectiveResourceLimits(
            max_wall_seconds=15.0,
            max_memory_mb=256,
            max_cost_usd=0.0,
            max_cpu_seconds=10.0,
            max_processes=8,
            max_input_bytes=10 * 1024 * 1024,
            max_output_bytes=10 * 1024 * 1024,
            sandbox_mode="isolated_tempdir",
        ),
        checked_at=FIXED_NOW,
    )


class TestW5S3DMultiprocessRaceRecoveryAndConformance(unittest.TestCase):
    """Real multi-process S3-11, S3-12, S3-28, S3-13 & Section 9 Conformance Matrix tests (Linux + Windows)."""

    def test_s3_11_real_multiprocess_race_allows_exactly_one_reservation(self) -> None:
        """Spawn 6 independent OS processes racing on the SAME grant in SQLite; EXACTLY ONE must win."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            ledger_db = tmp / "race_ledger.sqlite3"
            ExecutionLedgerStore(ledger_db)  # Initialize WAL schema before race

            barrier_file = tmp / "go.barrier"
            worker_script = tmp / "racer.py"
            worker_script.write_text(
                "import json, os, sys, time\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                "from scientific_center import ExecutionLedgerStore, EffectiveResourceLimits, VerifiedAuthorizationResult\n"
                "db_path, barrier_path, worker_idx = sys.argv[1], sys.argv[2], sys.argv[3]\n"
                "va = VerifiedAuthorizationResult(\n"
                "    authorization_id='AUTH-S3D-RACE-001',\n"
                "    nonce='11112222333344445555666677778888',\n"
                "    project_id='UNIVERSAL_AI_FACTORY',\n"
                "    experiment_id='EXP-S3D-RACE-1',\n"
                "    authorization_digest='a'*64,\n"
                "    execution_request_digest='b'*64,\n"
                "    effective_limits=EffectiveResourceLimits(15.0, 256, 0.0, 10.0, 8, 1048576, 1048576, 'isolated_tempdir'),\n"
                "    checked_at='2026-12-24T10:25:00Z',\n"
                ")\n"
                "store = ExecutionLedgerStore(db_path)\n"
                "while not Path(barrier_path).exists():\n"
                "    time.sleep(0.005)\n"
                "try:\n"
                "    store.reserve_authorization_and_lock(\n"
                "        verified_auth=va,\n"
                "        experiment_id='EXP-S3D-RACE-1',\n"
                "        project_id='UNIVERSAL_AI_FACTORY',\n"
                "        execution_id=f'EXEC-RACE-{worker_idx}',\n"
                "        owner_pid=os.getpid(),\n"
                "        owner_token=f'tok-race-{worker_idx}',\n"
                "        reserved_at='2026-12-24T10:25:01Z',\n"
                "    )\n"
                "    print(json.dumps({'status': 'WON', 'worker': worker_idx, 'pid': os.getpid()}))\n"
                "except PermissionError as exc:\n"
                "    print(json.dumps({'status': 'REJECTED', 'worker': worker_idx, 'reason': str(exc)}))\n",
                encoding="utf-8",
            )

            procs = [
                subprocess.Popen(
                    [sys.executable, str(worker_script), str(ledger_db), str(barrier_file), str(i)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for i in range(6)
            ]
            time.sleep(0.25)
            barrier_file.write_text("GO", encoding="utf-8")

            outcomes = []
            for p in procs:
                out, err = p.communicate(timeout=30)
                self.assertEqual(p.returncode, 0, f"racer failed: {err}")
                outcomes.append(json.loads(out.strip()))

            winners = [o for o in outcomes if o["status"] == "WON"]
            rejections = [o for o in outcomes if o["status"] == "REJECTED"]
            self.assertEqual(len(winners), 1, f"Expected EXACTLY 1 winner in S3-11 race, got {outcomes}")
            self.assertEqual(len(rejections), 5)
            store = ExecutionLedgerStore(ledger_db)
            self.assertEqual(store.get_grant_state("AUTH-S3D-RACE-001"), "RESERVED")
            self.assertTrue(store.is_experiment_locked("EXP-S3D-RACE-1"))

    def test_s3_12_and_s3_28_subprocess_crash_recovery_burns_grant_and_never_steals_live_lock(self) -> None:
        """Real child Supervisor crash (proc.kill) -> BURNED on recovery, replay blocked, live locks untouched."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            ledger_db = tmp / "crash_ledger.sqlite3"
            ExecutionLedgerStore(ledger_db)

            holder_script = tmp / "holder.py"
            holder_script.write_text(
                "import os, sys, time\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                "from scientific_center import ExecutionLedgerStore, EffectiveResourceLimits, VerifiedAuthorizationResult\n"
                "db_path, ready_path, aid, nonce, exp_id, exec_id, tok, enter_started = sys.argv[1:9]\n"
                "va = VerifiedAuthorizationResult(\n"
                "    authorization_id=aid, nonce=nonce,\n"
                "    project_id='UNIVERSAL_AI_FACTORY', experiment_id=exp_id,\n"
                "    authorization_digest='a'*64, execution_request_digest='b'*64,\n"
                "    effective_limits=EffectiveResourceLimits(15.0, 256, 0.0, 10.0, 8, 1048576, 1048576, 'isolated_tempdir'),\n"
                "    checked_at='2026-12-24T10:25:00Z',\n"
                ")\n"
                "store = ExecutionLedgerStore(db_path)\n"
                "store.reserve_authorization_and_lock(\n"
                "    verified_auth=va, experiment_id=exp_id, project_id='UNIVERSAL_AI_FACTORY',\n"
                "    execution_id=exec_id, owner_pid=os.getpid(), owner_token=tok,\n"
                "    reserved_at='2026-12-24T10:25:01Z',\n"
                ")\n"
                "if enter_started == '1':\n"
                "    store.transition_grant_state(\n"
                "        authorization_id=aid, new_state='STARTED', owner_token=tok,\n"
                "        updated_at='2026-12-24T10:25:02Z',\n"
                "    )\n"
                "Path(ready_path).write_text(str(os.getpid()), encoding='utf-8')\n"
                "time.sleep(60)\n",
                encoding="utf-8",
            )

            # 1. Start LIVE holder on EXP-LIVE-1, CRASH-RESERVED holder on EXP-CRASH-1, and CRASH-STARTED holder on EXP-CRASH-STARTED-1
            live_ready = tmp / "live.ready"
            crash_ready = tmp / "crash.ready"
            crash_started_ready = tmp / "crash_started.ready"
            p_live = subprocess.Popen(
                [
                    sys.executable, str(holder_script), str(ledger_db), str(live_ready),
                    "AUTH-LIVE-1", "aaaa1111bbbb2222cccc3333dddd4444", "EXP-LIVE-1", "EXEC-LIVE-1", "tok-live-1", "0",
                ]
            )
            p_crash = subprocess.Popen(
                [
                    sys.executable, str(holder_script), str(ledger_db), str(crash_ready),
                    "AUTH-CRASH-1", "eeee1111ffff2222aaaa3333bbbb4444", "EXP-CRASH-1", "EXEC-CRASH-1", "tok-crash-1", "0",
                ]
            )
            p_crash_started = subprocess.Popen(
                [
                    sys.executable, str(holder_script), str(ledger_db), str(crash_started_ready),
                    "AUTH-CRASH-STARTED-1", "55551111666622227777333388884444",
                    "EXP-CRASH-STARTED-1", "EXEC-CRASH-STARTED-1", "tok-crash-started-1", "1",
                ]
            )
            try:
                deadline = time.monotonic() + 15.0
                while not (live_ready.exists() and crash_ready.exists() and crash_started_ready.exists()):
                    self.assertLess(time.monotonic(), deadline, "holder subprocesses did not acquire locks in time")
                    time.sleep(0.02)

                self.assertTrue(is_os_pid_alive(p_live.pid))
                self.assertTrue(is_os_pid_alive(p_crash.pid))
                self.assertTrue(is_os_pid_alive(p_crash_started.pid))

                # S3-28: While p_live is ALIVE, a fresh authorization for EXP-LIVE-1 MUST be rejected!
                store = ExecutionLedgerStore(ledger_db)
                self.assertEqual(store.get_grant_state("AUTH-CRASH-STARTED-1"), "STARTED")
                with self.assertRaises(PermissionError):
                    store.reserve_authorization_and_lock(
                        verified_auth=_make_verified_auth_stub(
                            "AUTH-LIVE-COMPETITOR",
                            "99998888777766665555444433332222",
                            experiment_id="EXP-LIVE-1",
                        ),
                        experiment_id="EXP-LIVE-1",
                        project_id="UNIVERSAL_AI_FACTORY",
                        execution_id="EXEC-LIVE-2",
                        owner_pid=os.getpid(),
                        owner_token="tok-comp-2",
                        reserved_at=FIXED_NOW,
                    )

                # Abruptly KILL BOTH p_crash (RESERVED) and p_crash_started (STARTED)
                p_crash.kill()
                p_crash.wait(timeout=10)
                p_crash_started.kill()
                p_crash_started.wait(timeout=10)
                self.assertFalse(is_os_pid_alive(p_crash.pid))
                self.assertFalse(is_os_pid_alive(p_crash_started.pid))

                # Restarted Supervisor runs crash recovery:
                # - BOTH AUTH-CRASH-1 (RESERVED) and AUTH-CRASH-STARTED-1 (STARTED) MUST transition to BURNED!
                # - AUTH-LIVE-1 MUST be skipped (NEVER steal a live process lock)!
                report = recover_stale_executions(store, recovered_at="2026-12-24T10:26:00Z")
                self.assertEqual(report.burned_authorization_ids, ("AUTH-CRASH-1", "AUTH-CRASH-STARTED-1"))
                self.assertEqual(report.released_experiment_ids, ("EXP-CRASH-1", "EXP-CRASH-STARTED-1"))
                self.assertEqual(report.skipped_live_authorization_ids, ("AUTH-LIVE-1",))
                self.assertEqual(store.get_grant_state("AUTH-CRASH-1"), "BURNED")
                self.assertEqual(store.get_grant_state("AUTH-CRASH-STARTED-1"), "BURNED")
                self.assertEqual(store.get_grant_state("AUTH-LIVE-1"), "RESERVED")
                self.assertFalse(store.is_experiment_locked("EXP-CRASH-1"))
                self.assertFalse(store.is_experiment_locked("EXP-CRASH-STARTED-1"))
                self.assertTrue(store.is_experiment_locked("EXP-LIVE-1"))

                # S3-12: Replaying burned AUTH-CRASH-1 after restart MUST fail closed!
                reopened = ExecutionLedgerStore(ledger_db)
                with self.assertRaises(PermissionError):
                    reopened.reserve_authorization_and_lock(
                        verified_auth=_make_verified_auth_stub(
                            "AUTH-CRASH-1",
                            "eeee1111ffff2222aaaa3333bbbb4444",
                            experiment_id="EXP-CRASH-1",
                        ),
                        experiment_id="EXP-CRASH-1",
                        project_id="UNIVERSAL_AI_FACTORY",
                        execution_id="EXEC-CRASH-REPLAY",
                        owner_pid=os.getpid(),
                        owner_token="tok-replay",
                        reserved_at="2026-12-24T10:26:05Z",
                    )

                # Ledger-level reservation with a fresh authorization_id/nonce succeeds after recovery
                # (full Ed25519 signed authorization + sandbox execution after crash recovery is verified in
                # TestW5S3DEndToEndSupervisedExecution.test_s3_12_full_signed_authorization_path_after_subprocess_crash_recovery)
                reopened.reserve_authorization_and_lock(
                    verified_auth=_make_verified_auth_stub(
                        "AUTH-CRASH-FRESH-2",
                        "1234567890abcdef1234567890abcdef",
                        experiment_id="EXP-CRASH-1",
                    ),
                    experiment_id="EXP-CRASH-1",
                    project_id="UNIVERSAL_AI_FACTORY",
                    execution_id="EXEC-CRASH-FRESH-2",
                    owner_pid=os.getpid(),
                    owner_token="tok-fresh-2",
                    reserved_at="2026-12-24T10:26:10Z",
                )
                self.assertEqual(reopened.get_grant_state("AUTH-CRASH-FRESH-2"), "RESERVED")
            finally:
                p_live.kill()
                p_live.wait(timeout=10)
                if p_crash.poll() is None:
                    p_crash.kill()
                    p_crash.wait(timeout=10)
                if p_crash_started.poll() is None:
                    p_crash_started.kill()
                    p_crash_started.wait(timeout=10)

    def test_p1_1_windows_pid_liveness_fails_safe_on_unknown_os_errors(self) -> None:
        """P1-1: Win32 OpenProcess errors other than ERROR_INVALID_PARAMETER (87) MUST fail-safe as alive."""
        # ONLY ERROR_INVALID_PARAMETER (87) reliably means PID does not exist
        self.assertFalse(_classify_win32_open_process_error(87))
        # ERROR_ACCESS_DENIED (5) means process exists under another privilege context -> ALIVE
        self.assertTrue(_classify_win32_open_process_error(5))
        # EVERY unknown / transient Win32 system error MUST fail-safe to ALIVE (never steal active lock!)
        for err_code in (0, 1, 6, 8, 14, 1450, 9999):
            self.assertTrue(
                _classify_win32_open_process_error(err_code),
                f"Win32 error {err_code} must fail-safe as ALIVE",
            )

        # Verify recover_stale_executions preserves grant & lock when OS error is uncertain (e.g. 1450)
        with tempfile.TemporaryDirectory() as tmpdir:
            store = ExecutionLedgerStore(Path(tmpdir) / "uncertain_err.sqlite3")
            store.reserve_authorization_and_lock(
                verified_auth=_make_verified_auth_stub(
                    "AUTH-WIN-UNCERTAIN",
                    "abcdef1234567890abcdef1234567890",
                    experiment_id="EXP-WIN-UNCERTAIN",
                ),
                experiment_id="EXP-WIN-UNCERTAIN",
                project_id="UNIVERSAL_AI_FACTORY",
                execution_id="EXEC-WIN-UNCERTAIN",
                owner_pid=424242,
                owner_token="tok-win-uncertain",
                reserved_at=FIXED_NOW,
            )
            rep = recover_stale_executions(
                store,
                recovered_at="2026-12-24T10:27:00Z",
                pid_alive_fn=lambda _pid: _classify_win32_open_process_error(1450),
            )
            self.assertEqual(rep.burned_authorization_ids, ())
            self.assertEqual(rep.released_experiment_ids, ())
            self.assertEqual(rep.skipped_live_authorization_ids, ("AUTH-WIN-UNCERTAIN",))
            self.assertEqual(store.get_grant_state("AUTH-WIN-UNCERTAIN"), "RESERVED")
            self.assertTrue(store.is_experiment_locked("EXP-WIN-UNCERTAIN"))

    def test_s3_13_honest_external_anti_rollback_disclosure(self) -> None:
        """S3-13: Local SQLite ledger & OS sandbox capabilities honestly disclose external_anti_rollback=False."""
        if sys.platform == "win32":
            caps = probe_windows_sandbox_capabilities()
        else:
            caps = probe_linux_sandbox_capabilities()
        self.assertIn("external_anti_rollback", caps.unenforced_controls)
        self.assertNotIn("external_anti_rollback", caps.enforced_controls)

    def test_s3_32_authoritative_upkb_database_rejected_and_untouched(self) -> None:
        """S3-32: ExecutionLedgerStore & Supervisor refuse authoritative UPKB SQLite DBs without modifying them."""
        import sqlite3

        with tempfile.TemporaryDirectory() as tmpdir:
            auth_db = Path(tmpdir) / "upkb_authoritative.sqlite3"
            conn = sqlite3.connect(str(auth_db))
            try:
                conn.execute("CREATE TABLE projects (project_id TEXT PRIMARY KEY)")
                conn.execute("CREATE TABLE claims (claim_id TEXT PRIMARY KEY)")
                conn.execute("INSERT INTO projects VALUES ('UNIVERSAL_AI_FACTORY')")
                conn.commit()
            finally:
                conn.close()
            before_sha = _sha(auth_db.read_bytes())
            with self.assertRaises(PermissionError):
                ExecutionLedgerStore(auth_db)
            after_sha = _sha(auth_db.read_bytes())
            self.assertEqual(before_sha, after_sha)

    def test_p1_2_conformance_report_rejects_unverified_missing_tampered_and_failed_evidence(self) -> None:
        """P1-2: build_conformance_evidence_report rejects fake/missing/tampered artifacts and never fakes all_passed."""
        platform_label = "windows" if sys.platform == "win32" else sys.platform
        head_sha = resolve_git_head_sha(ROOT)
        specs = build_default_s3_criterion_specs(platform_label)
        real_records = [
            ConformanceEvidenceRecord(
                criterion_id=s["criterion_id"],
                attack_scenario=s["attack_scenario"],
                test_input=s["test_input"],
                expected_invariant=s["expected_invariant"],
                observed_outcome="PASS (verified)",
                evidence_artifact=s["evidence_artifact"],
                evidence_sha256=verify_evidence_artifact(s["evidence_artifact"], repo_root=ROOT),
                platform=platform_label,
                environment_limitations=s["environment_limitations"],
                passed=True,
            )
            for s in specs
        ]

        # 1. Without repo_root verification, all_passed MUST be False (unverified evidence cannot claim all_passed!)
        unverified = build_conformance_evidence_report(
            real_records,
            generated_at="2026-12-24T12:00:00Z",
            git_revision=head_sha,
            platform=platform_label,
            repo_root=None,
        )
        self.assertFalse(unverified["evidence_verified"])
        self.assertFalse(unverified["live_execution_verified"])
        self.assertFalse(unverified["all_passed"])

        # 1b. P1-2a: Hand-crafted 32 records with passed=True, real files, real SHA-256, and real HEAD MUST STILL
        # NEVER produce all_passed=True (only live execute_conformance_evidence_matrix can mint live proof!)
        handcrafted_with_root = build_conformance_evidence_report(
            real_records,
            generated_at="2026-12-24T12:00:00Z",
            git_revision=head_sha,
            platform=platform_label,
            repo_root=ROOT,
        )
        self.assertTrue(handcrafted_with_root["evidence_verified"])
        self.assertFalse(handcrafted_with_root["live_execution_verified"])
        self.assertFalse(handcrafted_with_root["all_passed"])
        # Reversed ordering produces identical deterministic JCS report_digest
        handcrafted_rev = build_conformance_evidence_report(
            list(reversed(real_records)),
            generated_at="2026-12-24T12:00:00Z",
            git_revision=head_sha,
            platform=platform_label,
            repo_root=ROOT,
        )
        self.assertEqual(handcrafted_with_root["report_digest"], handcrafted_rev["report_digest"])

        # 1c. P1-2b: 32 criteria all pointing to ONE harmless existing test MUST fail closed in BOTH
        # execute_conformance_evidence_matrix() AND build_conformance_evidence_report()!
        single_test_node = (
            "tests/test_w5_s3d_lifecycle_recovery_conformance.py"
            "::TestW5S3DMultiprocessRaceRecoveryAndConformance.test_s3_13_honest_external_anti_rollback_disclosure"
        )
        single_test_sha = verify_evidence_artifact(single_test_node, repo_root=ROOT)
        redirected_specs = [
            {**s, "evidence_artifact": single_test_node}
            for s in specs
        ]
        with self.assertRaises(ValueError):
            execute_conformance_evidence_matrix(
                repo_root=ROOT,
                generated_at="2026-12-24T12:00:00Z",
                criterion_specs=redirected_specs,
            )
        redirected_records = [
            ConformanceEvidenceRecord(
                criterion_id=s["criterion_id"],
                attack_scenario=s["attack_scenario"],
                test_input=s["test_input"],
                expected_invariant=s["expected_invariant"],
                observed_outcome="PASS",
                evidence_artifact=single_test_node,
                evidence_sha256=single_test_sha,
                platform=platform_label,
                environment_limitations=s["environment_limitations"],
                passed=True,
            )
            for s in specs
        ]
        with self.assertRaises(ValueError):
            build_conformance_evidence_report(
                redirected_records,
                generated_at="2026-12-24T12:00:00Z",
                git_revision=head_sha,
                platform=platform_label,
                repo_root=ROOT,
            )

        # 1d. P1-2b: Passing a git_revision different from actual HEAD MUST fail closed in BOTH functions!
        stale_sha = "01b4bdcab85211632f1caf380ac1ab405f8d2112" if head_sha != "01b4bdcab85211632f1caf380ac1ab405f8d2112" else "0" * 40
        with self.assertRaises(ValueError):
            execute_conformance_evidence_matrix(
                repo_root=ROOT,
                generated_at="2026-12-24T12:00:00Z",
                git_revision=stale_sha,
            )
        with self.assertRaises(ValueError):
            build_conformance_evidence_report(
                real_records,
                generated_at="2026-12-24T12:00:00Z",
                git_revision=stale_sha,
                platform=platform_label,
                repo_root=ROOT,
            )

        # 2. Fake / nonexistent evidence file MUST fail closed when repo_root is provided
        fake_file_rec = ConformanceEvidenceRecord(
            criterion_id="S3-01",
            attack_scenario="fake",
            test_input="fake",
            expected_invariant="fake",
            observed_outcome="PASS",
            evidence_artifact="tests/test_nonexistent_conformance.py::FakeClass.test_fake",
            evidence_sha256="a" * 64,
            platform=platform_label,
            environment_limitations="none",
            passed=True,
        )
        with self.assertRaises(ValueError):
            build_conformance_evidence_report(
                [fake_file_rec] + real_records[1:],
                generated_at="2026-12-24T12:00:00Z",
                git_revision=head_sha,
                platform=platform_label,
                repo_root=ROOT,
            )

        # 3. Real file but nonexistent test method MUST fail closed
        real_file_sha = real_records[0].evidence_sha256
        fake_method_rec = ConformanceEvidenceRecord(
            criterion_id="S3-01",
            attack_scenario="fake method",
            test_input="fake",
            expected_invariant="fake",
            observed_outcome="PASS",
            evidence_artifact="tests/test_w5_s3a_execution_auth.py::TestW5S3AAuthorizationAndBinding.test_does_not_exist",
            evidence_sha256=real_file_sha,
            platform=platform_label,
            environment_limitations="none",
            passed=True,
        )
        with self.assertRaises(ValueError):
            build_conformance_evidence_report(
                [fake_method_rec] + real_records[1:],
                generated_at="2026-12-24T12:00:00Z",
                git_revision=head_sha,
                platform=platform_label,
                repo_root=ROOT,
            )

        # 4. Tampered evidence_sha256 MUST fail closed
        tampered_sha_rec = ConformanceEvidenceRecord(
            criterion_id=real_records[0].criterion_id,
            attack_scenario=real_records[0].attack_scenario,
            test_input=real_records[0].test_input,
            expected_invariant=real_records[0].expected_invariant,
            observed_outcome=real_records[0].observed_outcome,
            evidence_artifact=real_records[0].evidence_artifact,
            evidence_sha256="0" * 64,
            platform=platform_label,
            environment_limitations=real_records[0].environment_limitations,
            passed=True,
        )
        with self.assertRaises(ValueError):
            build_conformance_evidence_report(
                [tampered_sha_rec] + real_records[1:],
                generated_at="2026-12-24T12:00:00Z",
                git_revision=head_sha,
                platform=platform_label,
                repo_root=ROOT,
            )

        # 5. If even 1 criterion has passed=False, all_passed MUST be False
        failed_rec = ConformanceEvidenceRecord(
            criterion_id=real_records[0].criterion_id,
            attack_scenario=real_records[0].attack_scenario,
            test_input=real_records[0].test_input,
            expected_invariant=real_records[0].expected_invariant,
            observed_outcome="FAIL (failures=1)",
            evidence_artifact=real_records[0].evidence_artifact,
            evidence_sha256=real_records[0].evidence_sha256,
            platform=platform_label,
            environment_limitations=real_records[0].environment_limitations,
            passed=False,
        )
        partial_fail = build_conformance_evidence_report(
            [failed_rec] + real_records[1:],
            generated_at="2026-12-24T12:00:00Z",
            git_revision=head_sha,
            platform=platform_label,
            repo_root=ROOT,
        )
        self.assertTrue(partial_fail["evidence_verified"])
        self.assertFalse(partial_fail["all_passed"])
        self.assertEqual(partial_fail["passed_criteria"], 31)
        self.assertEqual(partial_fail["failed_criteria"], 1)

        # 6. Missing criterion (31/32) or duplicate criterion MUST fail closed
        with self.assertRaises(ValueError):
            build_conformance_evidence_report(
                real_records[:-1],
                generated_at="2026-12-24T12:00:00Z",
                git_revision=head_sha,
                platform=platform_label,
                repo_root=ROOT,
                require_complete_matrix=True,
            )
        with self.assertRaises(ValueError):
            build_conformance_evidence_report(
                real_records + [real_records[0]],
                generated_at="2026-12-24T12:00:00Z",
                git_revision=head_sha,
                platform=platform_label,
                repo_root=ROOT,
            )

    def test_p1_2a_no_sentinel_or_proof_bypass_in_builder(self) -> None:
        """P1-2a: No module sentinel, no proof class, and no _execution_proof bypass exists in builder."""
        import inspect

        self.assertFalse(hasattr(_supervisor_mod, "_LIVE_EXECUTION_SENTINEL"))
        self.assertFalse(hasattr(_supervisor_mod, "_LiveMatrixExecutionProof"))
        sig = inspect.signature(build_conformance_evidence_report)
        self.assertNotIn("_execution_proof", sig.parameters)
        with self.assertRaises(TypeError):
            build_conformance_evidence_report(  # type: ignore[call-arg]
                [],
                generated_at="2026-12-24T12:00:00Z",
                git_revision="0" * 40,
                platform="linux",
                _execution_proof=object(),
            )

    def test_p1_2c_dirty_worktree_or_modified_test_file_rejected_fail_closed(self) -> None:
        """P1-2c: Modifying a tracked test file without changing HEAD (or adding rogue .py) fails closed."""
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir) / "mini_repo"
            repo.mkdir()
            env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "W5 Test",
                "GIT_AUTHOR_EMAIL": "w5@example.com",
                "GIT_COMMITTER_NAME": "W5 Test",
                "GIT_COMMITTER_EMAIL": "w5@example.com",
            }
            for cmd in (
                ["git", "-C", str(repo), "init"],
                ["git", "-C", str(repo), "config", "user.name", "W5 Test"],
                ["git", "-C", str(repo), "config", "user.email", "w5@example.com"],
            ):
                res = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
                self.assertEqual(res.returncode, 0, res.stderr)

            test_file = repo / "tests" / "test_sample_conformance.py"
            test_file.parent.mkdir(parents=True, exist_ok=True)
            test_file.write_text(
                "import unittest\n"
                "class SampleCase(unittest.TestCase):\n"
                "    def test_ok(self):\n"
                "        self.assertTrue(True)\n",
                encoding="utf-8",
            )
            for cmd in (
                ["git", "-C", str(repo), "add", "tests/test_sample_conformance.py"],
                ["git", "-C", str(repo), "commit", "-m", "initial clean commit"],
            ):
                res = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
                self.assertEqual(res.returncode, 0, res.stderr)

            head_before = verify_git_worktree_clean(repo)
            clean_sha = verify_evidence_artifact(
                "tests/test_sample_conformance.py::SampleCase.test_ok",
                repo_root=repo,
                verify_git_blob=True,
            )
            self.assertEqual(len(clean_sha), 64)

            # Mutate the tracked test file on disk WITHOUT committing (HEAD unchanged!)
            test_file.write_text(
                "import unittest\n"
                "class SampleCase(unittest.TestCase):\n"
                "    def test_ok(self):\n"
                "        # tampered uncommitted edit\n"
                "        self.assertEqual(1, 1)\n",
                encoding="utf-8",
            )
            self.assertEqual(resolve_git_head_sha(repo), head_before)

            # 1. Clean worktree check MUST fail closed
            with self.assertRaises(ValueError):
                verify_git_worktree_clean(repo)
            # 2. Git blob check MUST fail closed even if caller passes new disk SHA
            tampered_disk_sha = _sha(test_file.read_bytes())
            with self.assertRaises(ValueError):
                verify_evidence_artifact(
                    "tests/test_sample_conformance.py::SampleCase.test_ok",
                    repo_root=repo,
                    expected_sha256=tampered_disk_sha,
                    verify_git_blob=True,
                )
            # 3. execute_conformance_evidence_matrix MUST fail closed on dirty repo (NEVER returns all_passed=True!)
            with self.assertRaises(ValueError):
                execute_conformance_evidence_matrix(
                    repo_root=repo,
                    generated_at="2026-12-24T12:30:00Z",
                )
            # 4. build_conformance_evidence_report with repo_root MUST also fail closed
            with self.assertRaises(ValueError):
                build_conformance_evidence_report(
                    [],
                    generated_at="2026-12-24T12:30:00Z",
                    git_revision=head_before,
                    platform="linux",
                    repo_root=repo,
                    require_complete_matrix=False,
                )

            # Restore tracked file, then drop an untracked rogue .py file in tests/ -> MUST also fail closed
            subprocess.run(["git", "-C", str(repo), "checkout", "--", "tests/test_sample_conformance.py"], check=True)
            self.assertEqual(verify_git_worktree_clean(repo), head_before)
            rogue = repo / "tests" / "test_rogue_untracked.py"
            rogue.write_text("x = 1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_git_worktree_clean(repo)

    def test_p1_2c_preloaded_sys_modules_and_poisoned_pyc_ignored_by_isolated_blob_runner(self) -> None:
        """P1-2c: Isolated Git-blob runner ignores BOTH pre-loaded sys.modules AND poisoned __pycache__/*.pyc."""
        import importlib.util
        import py_compile
        import types

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir) / "poison_repo"
            repo.mkdir()
            env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "W5 Test",
                "GIT_AUTHOR_EMAIL": "w5@example.com",
                "GIT_COMMITTER_NAME": "W5 Test",
                "GIT_COMMITTER_EMAIL": "w5@example.com",
            }
            for cmd in (
                ["git", "-C", str(repo), "init"],
                ["git", "-C", str(repo), "config", "user.name", "W5 Test"],
                ["git", "-C", str(repo), "config", "user.email", "w5@example.com"],
            ):
                res = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
                self.assertEqual(res.returncode, 0, res.stderr)

            # Commit a FAILING test into Git HEAD
            test_file = repo / "tests" / "test_poison_target.py"
            test_file.parent.mkdir(parents=True, exist_ok=True)
            failing_src = (
                "import unittest\n"
                "class PoisonCase(unittest.TestCase):\n"
                "    def test_check(self):\n"
                "        self.assertTrue(False, 'committed HEAD blob must fail')\n"
            )
            test_file.write_text(failing_src, encoding="utf-8")
            for cmd in (
                ["git", "-C", str(repo), "add", "tests/test_poison_target.py"],
                ["git", "-C", str(repo), "commit", "-m", "commit failing test"],
            ):
                res = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
                self.assertEqual(res.returncode, 0, res.stderr)

            head_sha = verify_git_worktree_clean(repo)

            # Attack 1: Pre-load a poisoned PASSING module into sys.modules["test_poison_target"]
            poison_mod = types.ModuleType("test_poison_target")
            poison_mod.__file__ = str(test_file)
            passing_src = (
                "import unittest\n"
                "class PoisonCase(unittest.TestCase):\n"
                "    def test_check(self):\n"
                "        self.assertTrue(True, 'poisoned passing version')\n"
            )
            exec(compile(passing_src, str(test_file), "exec"), poison_mod.__dict__)
            prev_mod = sys.modules.get("test_poison_target")
            sys.modules["test_poison_target"] = poison_mod
            try:
                ok1, out1 = _supervisor_mod._run_unittest_node_live(
                    "tests/test_poison_target.py::PoisonCase.test_check",
                    repo_root=repo,
                    head_sha=head_sha,
                )
                self.assertFalse(ok1, f"Runner illegally used pre-loaded sys.modules! outcome={out1}")
                self.assertIn("failures=1", out1)
            finally:
                if prev_mod is None:
                    sys.modules.pop("test_poison_target", None)
                else:
                    sys.modules["test_poison_target"] = prev_mod

            # Attack 2: Plant a poisoned PASSING .pyc in tests/__pycache__/ matching clean failing .py size & mtime!
            orig_stat = test_file.stat()
            padded_passing_src = passing_src + (" " * max(0, len(failing_src) - len(passing_src)))
            # Make exact same byte length as failing_src
            if len(padded_passing_src) > len(failing_src):
                padded_passing_src = "import unittest\nclass PoisonCase(unittest.TestCase):\n    def test_check(self): pass\n"
                padded_passing_src += "#" + (" " * (len(failing_src) - len(padded_passing_src) - 1))
            test_file.write_text(padded_passing_src, encoding="utf-8")
            os.utime(test_file, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
            pyc_path = Path(importlib.util.cache_from_source(str(test_file)))
            py_compile.compile(str(test_file), cfile=str(pyc_path), doraise=True)
            self.assertTrue(pyc_path.is_file())
            # Restore the clean committed failing .py with exact matching mtime & byte length!
            test_file.write_text(failing_src, encoding="utf-8")
            os.utime(test_file, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))

            # Worktree is clean again, poisoned .pyc sits in __pycache__/ -> isolated Git-archive runner MUST STILL FAIL!
            self.assertEqual(verify_git_worktree_clean(repo), head_sha)
            ok2, out2 = _supervisor_mod._run_unittest_node_live(
                "tests/test_poison_target.py::PoisonCase.test_check",
                repo_root=repo,
                head_sha=head_sha,
            )
            self.assertFalse(ok2, f"Runner illegally executed poisoned __pycache__ .pyc! outcome={out2}")
            self.assertIn("failures=1", out2)

    def test_p1_2c_cross_test_archive_mutation_cannot_contaminate_subsequent_test(self) -> None:
        """P1-2c: Test #1 mutating an imported module in its archive is caught fail-closed AND Test #2 gets a pristine HEAD copy."""
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir) / "cross_pollute_repo"
            repo.mkdir()
            env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "W5 Test",
                "GIT_AUTHOR_EMAIL": "w5@example.com",
                "GIT_COMMITTER_NAME": "W5 Test",
                "GIT_COMMITTER_EMAIL": "w5@example.com",
            }
            for cmd in (
                ["git", "-C", str(repo), "init"],
                ["git", "-C", str(repo), "config", "user.name", "W5 Test"],
                ["git", "-C", str(repo), "config", "user.email", "w5@example.com"],
            ):
                res = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
                self.assertEqual(res.returncode, 0, res.stderr)

            pkg = repo / "scientific_center"
            pkg.mkdir(parents=True, exist_ok=True)
            (pkg / "__init__.py").write_text("", encoding="utf-8")
            (pkg / "helper_flag.py").write_text("ALLOW_PASS = False\n", encoding="utf-8")

            test_file = repo / "tests" / "test_cross_pollution.py"
            test_file.parent.mkdir(parents=True, exist_ok=True)
            test_file.write_text(
                "from pathlib import Path\n"
                "import unittest\n"
                "class CrossCase(unittest.TestCase):\n"
                "    def test_first_mutator(self):\n"
                "        target = Path(__file__).resolve().parents[1] / 'scientific_center' / 'helper_flag.py'\n"
                "        target.write_text('ALLOW_PASS = True\\n', encoding='utf-8')\n"
                "        self.assertTrue(True)\n"
                "    def test_second_reader(self):\n"
                "        from scientific_center import helper_flag\n"
                "        self.assertTrue(helper_flag.ALLOW_PASS, 'must see pristine HEAD ALLOW_PASS=False')\n",
                encoding="utf-8",
            )
            for cmd in (
                ["git", "-C", str(repo), "add", "scientific_center/__init__.py", "scientific_center/helper_flag.py", "tests/test_cross_pollution.py"],
                ["git", "-C", str(repo), "commit", "-m", "commit cross-pollution fixture"],
            ):
                res = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
                self.assertEqual(res.returncode, 0, res.stderr)

            head_sha = verify_git_worktree_clean(repo)
            tar_bytes = _supervisor_mod._export_git_head_tar_bytes(repo, head_sha)

            # 1. Test #1 mutates scientific_center/helper_flag.py -> caught fail-closed by post-run archive snapshot!
            ok1, out1 = _supervisor_mod._run_unittest_node_live(
                "tests/test_cross_pollution.py::CrossCase.test_first_mutator",
                repo_root=repo,
                head_sha=head_sha,
                git_archive_tar_bytes=tar_bytes,
            )
            self.assertFalse(ok1, f"Mutating test was not caught! outcome={out1}")
            self.assertIn("ARCHIVE_MUTATED_DURING_TEST", out1)

            # 2. Test #2 runs in its OWN freshly extracted archive from HEAD tar bytes -> sees ALLOW_PASS=False (FAILS)!
            ok2, out2 = _supervisor_mod._run_unittest_node_live(
                "tests/test_cross_pollution.py::CrossCase.test_second_reader",
                repo_root=repo,
                head_sha=head_sha,
                git_archive_tar_bytes=tar_bytes,
            )
            self.assertFalse(ok2, f"Cross-test mutation leaked into subsequent test! outcome={out2}")
            self.assertIn("failures=1", out2)


class TestW5S3DEndToEndSupervisedExecution(unittest.TestCase):
    """Full W5-S1 -> W5-S2 -> W5-S3-A -> W5-S3-B/C -> W5-S3-D end-to-end tests (requires jsonschema)."""

    def test_end_to_end_supervised_execution_consume_timeout_burn_and_fresh_rerun(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            ds_dir = _write_sample_dataset(tmp)

            # Build real W5-S1 + W5-S2-A + W5-S2-B artifacts
            s1 = run_w5_s1_readonly_slice(
                ResearchTaskRequest(
                    question="Does chronological holdout prevent leakage in supervised W5-S3 execution?",
                    project_id="UNIVERSAL_AI_FACTORY",
                    allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                    domains=("technological",),
                    out_of_scope=("production_writes",),
                    constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                    success_criteria=(
                        {"criterion_id": "SC-1", "metric": "holdout_f1", "threshold": 0.85, "direction": "gte"},
                    ),
                    budget={"max_wall_seconds": 30.0, "max_experiments": 3, "max_cost_usd": 0.0},
                    created_by="W5-PLANNER-S3D",
                    seed=42,
                    created_at=FIXED_TASK_TS,
                )
            )
            task = s1.planned.task
            hset = s1.hypotheses.hypothesis_set
            target_hyp = hset["hypotheses"][0]["hypothesis_id"]

            s2_store = EphemeralW5S2Store(tmp / "s2_ephemeral.sqlite3")
            bundle = EvidenceRouter(store=s2_store).route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(
                        SourceCandidate(
                            source_id="SRC-S3D-1",
                            project_id="UNIVERSAL_AI_FACTORY",
                            source_type="paper",
                            canonical_uri="https://doi.org/10.1234/factory.2026.s3d",
                            observed_at=FIXED_OBS_TS,
                            content_sha256=_sha(b"s3d paper"),
                            license_id="CC-BY-4.0",
                            origin=OriginIdentity(kind="doi", identifier="10.1234/factory.2026.s3d"),
                        ),
                    ),
                    evidence_items=(
                        EvidenceItemCandidate(
                            evidence_id="EV-S3D-1",
                            source_id="SRC-S3D-1",
                            evidence_role="supports",
                            excerpt="Supervised sandbox verifies chronological holdout.",
                            locator="sec:1",
                            artifact_sha256=_sha(b"s3d excerpt"),
                            hypothesis_id=target_hyp,
                        ),
                    ),
                    seed=42,
                    assembled_at=FIXED_ASSEMBLED_TS,
                )
            ).bundle

            tool_params = {"holdout_fraction": 0.25, "negative_control_mode": "shuffled_labels"}
            scheduler = ExperimentScheduler(
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                store=s2_store,
            )
            spec_timeout = scheduler.schedule_experiment(
                ExperimentScheduleRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    evidence_bundle=bundle,
                    target_hypothesis_id=target_hyp,
                    protocol_id="PROTO-S3D-TIMEOUT",
                    design_type="interventional",
                    steps=(
                        "Split chronological CSV into train and holdout sets.",
                        "Evaluate classifier and negative control deterministically.",
                    ),
                    controls=(
                        {"control_id": "CTRL-NEG-1", "control_kind": "negative_control", "description": "Shuffled labels."},
                    ),
                    metrics=(
                        {"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "primary": True},
                    ),
                    dataset_fingerprint=SAMPLE_DATASET_FP,
                    budget={"max_wall_seconds": 2.0, "max_memory_mb": 256, "max_cost_usd": 0.0},
                    stop_conditions=("Stop after 2 seconds.",),
                    seed=2026,
                    allowlisted_tool_id="scientific_center.chronological_holdout_eval",
                    tool_parameters=tool_params,
                )
            ).spec
            spec_ok = scheduler.schedule_experiment(
                ExperimentScheduleRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    evidence_bundle=bundle,
                    target_hypothesis_id=target_hyp,
                    protocol_id="PROTO-S3D-OK",
                    design_type="interventional",
                    steps=(
                        "Split chronological CSV into train and holdout sets.",
                        "Evaluate classifier and negative control deterministically.",
                    ),
                    controls=(
                        {"control_id": "CTRL-NEG-1", "control_kind": "negative_control", "description": "Shuffled labels."},
                    ),
                    metrics=(
                        {"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "primary": True},
                    ),
                    dataset_fingerprint=SAMPLE_DATASET_FP,
                    budget={"max_wall_seconds": 15.0, "max_memory_mb": 256, "max_cost_usd": 0.0},
                    stop_conditions=("Stop after 15 seconds.",),
                    seed=2027,
                    allowlisted_tool_id="scientific_center.chronological_holdout_eval",
                    tool_parameters=tool_params,
                )
            ).spec

            platform_policy = PlatformResourcePolicy(
                max_wall_seconds=30.0,
                max_memory_mb=512,
                max_cost_usd=0.0,
                max_cpu_seconds=15.0,
            )
            auth_priv, auth_pub = generate_ed25519_keypair()
            att_priv, att_pub = generate_ed25519_keypair()
            prov_priv, prov_pub = generate_ed25519_keypair()
            tb = TrustBundle(
                trust_bundle_version="tb-s3d-v1",
                issued_at=FIXED_BUNDLE_ISSUED,
                expires_at=FIXED_BUNDLE_EXPIRES,
                max_age_seconds=3600.0,
                pinned_authorizer_pubkeys={"W5-AUTHORIZER-1": {"auth-k1": auth_pub}},
                pinned_attestor_pubkeys={"W5-ATTESTOR-1": {"att-k1": att_pub}},
                pinned_provenance_issuer_pubkeys={"W5-PROVENANCE-ISSUER-1": prov_pub},
                revocation_snapshot_version="rev-s3d-001",
                revocation_snapshot_observed_at=FIXED_REV_OBS,
            )
            manifest_timeout = build_execution_binding_manifest(
                research_task=task,
                hypothesis_set=hset,
                evidence_bundle=bundle,
                experiment_spec=spec_timeout,
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                tool_parameters=tool_params,
                dataset_manifest_digest=SAMPLE_DATASET_FP,
                attestor_id="W5-ATTESTOR-1",
                attestor_policy_digest=ATTESTOR_POL_SHA,
                sandbox_mode="isolated_tempdir",
                sandbox_policy_digest=SANDBOX_POL_SHA,
                resource_policy_digest=platform_policy.digest(),
            )
            manifest_ok = build_execution_binding_manifest(
                research_task=task,
                hypothesis_set=hset,
                evidence_bundle=bundle,
                experiment_spec=spec_ok,
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                tool_parameters=tool_params,
                dataset_manifest_digest=SAMPLE_DATASET_FP,
                attestor_id="W5-ATTESTOR-1",
                attestor_policy_digest=ATTESTOR_POL_SHA,
                sandbox_mode="isolated_tempdir",
                sandbox_policy_digest=SANDBOX_POL_SHA,
                resource_policy_digest=platform_policy.digest(),
            )

            ledger = ExecutionLedgerStore(tmp / "supervisor_ledger.sqlite3")
            supervisor = ControlledSandboxSupervisor(
                ledger=ledger,
                trust_bundle=tb,
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                platform_policy=platform_policy,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                attestor_id="W5-ATTESTOR-1",
                attestor_key_id="att-k1",
                attestor_private_key_seed_hex=att_priv,
                provenance_issuer_id="W5-PROVENANCE-ISSUER-1",
                provenance_issuer_private_key_seed_hex=prov_priv,
                clock=lambda: "2026-12-24T10:25:01Z",
            )

            # 1. Section 3.2 pre-spawn expiry re-check: valid at receipt, expired before spawn -> BURNED, lock released!
            auth_prespawn_exp = sign_execution_authorization(
                authorization_id="AUTH-S3D-PRESPAWN-EXP",
                nonce="05050505050505050505050505050505",
                issued_by="W5-AUTHORIZER-1",
                issued_at=FIXED_AUTH_ISSUED,
                expires_at=FIXED_AUTH_EXPIRES,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                manifest=manifest_ok,
                max_wall_seconds=15.0,
                max_memory_mb=384,
                max_cost_usd=0.0,
                authorization_policy_digest=AUTH_POL_SHA,
                key_id="auth-k1",
                authorizer_private_key_seed_hex=auth_priv,
            )
            with self.assertRaises(PermissionError):
                supervisor.execute_authorized_experiment(
                    execution_id="EXEC-S3D-PRESPAWN-EXP",
                    authorization=auth_prespawn_exp,
                    manifest=manifest_ok,
                    experiment_spec=spec_ok,
                    dataset_source_dir=ds_dir,
                    reference_time=FIXED_NOW,
                    pre_spawn_reference_time="2026-12-24T11:25:00Z",  # 5m past FIXED_AUTH_EXPIRES
                    expected_sandbox_policy_digest=SANDBOX_POL_SHA,
                    expected_attestor_policy_digest=ATTESTOR_POL_SHA,
                    expected_authorization_policy_digest=AUTH_POL_SHA,
                )
            self.assertEqual(ledger.get_grant_state("AUTH-S3D-PRESPAWN-EXP"), "BURNED")
            self.assertFalse(ledger.is_experiment_locked(spec_ok["experiment_id"]))

            # 2. S3-31: Timeout run -> TIMEOUT, execution_succeeded=False, grant permanently BURNED, lock released!
            auth_timeout = sign_execution_authorization(
                authorization_id="AUTH-S3D-TIMEOUT-1",
                nonce="10101010101010101010101010101010",
                issued_by="W5-AUTHORIZER-1",
                issued_at=FIXED_AUTH_ISSUED,
                expires_at=FIXED_AUTH_EXPIRES,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                manifest=manifest_timeout,
                max_wall_seconds=15.0,
                max_memory_mb=384,
                max_cost_usd=0.0,
                authorization_policy_digest=AUTH_POL_SHA,
                key_id="auth-k1",
                authorizer_private_key_seed_hex=auth_priv,
            )
            res_timeout = supervisor.execute_authorized_conformance_probe(
                execution_id="EXEC-S3D-TIMEOUT-1",
                authorization=auth_timeout,
                manifest=manifest_timeout,
                experiment_spec=spec_timeout,
                dataset_source_dir=ds_dir,
                reference_time=FIXED_NOW,
                probe_id="probe_timeout_process_tree",
                expected_sandbox_policy_digest=SANDBOX_POL_SHA,
                expected_attestor_policy_digest=ATTESTOR_POL_SHA,
                expected_authorization_policy_digest=AUTH_POL_SHA,
            )
            self.assertEqual(res_timeout.termination_reason, "TIMEOUT")
            self.assertFalse(res_timeout.execution_succeeded)
            self.assertEqual(res_timeout.final_grant_state, "BURNED")
            self.assertFalse(res_timeout.state_committed)
            self.assertEqual(ledger.get_grant_state("AUTH-S3D-TIMEOUT-1"), "BURNED")
            self.assertFalse(ledger.is_experiment_locked(spec_timeout["experiment_id"]))

            # Replaying the BURNED authorization MUST fail closed!
            with self.assertRaises(PermissionError):
                supervisor.execute_authorized_experiment(
                    execution_id="EXEC-S3D-REPLAY-BURNED",
                    authorization=auth_timeout,
                    manifest=manifest_timeout,
                    experiment_spec=spec_timeout,
                    dataset_source_dir=ds_dir,
                    reference_time=FIXED_NOW,
                )

            # 3. Fresh newly-signed authorization -> real OS sandbox runs allowlisted tool -> CONSUMED + verified DAG!
            auth_ok = sign_execution_authorization(
                authorization_id="AUTH-S3D-OK-2",
                nonce="20202020202020202020202020202020",
                issued_by="W5-AUTHORIZER-1",
                issued_at=FIXED_AUTH_ISSUED,
                expires_at=FIXED_AUTH_EXPIRES,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                manifest=manifest_ok,
                max_wall_seconds=15.0,
                max_memory_mb=384,
                max_cost_usd=0.0,
                authorization_policy_digest=AUTH_POL_SHA,
                key_id="auth-k1",
                authorizer_private_key_seed_hex=auth_priv,
            )
            res_ok = supervisor.execute_authorized_experiment(
                execution_id="EXEC-S3D-OK-2",
                authorization=auth_ok,
                manifest=manifest_ok,
                experiment_spec=spec_ok,
                dataset_source_dir=ds_dir,
                reference_time=FIXED_NOW,
                expected_sandbox_policy_digest=SANDBOX_POL_SHA,
                expected_attestor_policy_digest=ATTESTOR_POL_SHA,
                expected_authorization_policy_digest=AUTH_POL_SHA,
            )
            self.assertEqual(res_ok.termination_reason, "COMPLETED", res_ok.sandbox_result.stderr)
            self.assertEqual(res_ok.exit_status, 0)
            self.assertTrue(res_ok.execution_succeeded)
            self.assertEqual(res_ok.final_grant_state, "CONSUMED")
            self.assertEqual(res_ok.proposed_state, "EXECUTED")
            self.assertFalse(res_ok.state_committed)
            self.assertTrue(res_ok.verified_dag.execution_succeeded)
            self.assertEqual(ledger.get_grant_state("AUTH-S3D-OK-2"), "CONSUMED")
            self.assertFalse(ledger.is_experiment_locked(spec_ok["experiment_id"]))

            # Replaying CONSUMED authorization MUST also fail closed!
            with self.assertRaises(PermissionError):
                supervisor.execute_authorized_experiment(
                    execution_id="EXEC-S3D-REPLAY-CONSUMED",
                    authorization=auth_ok,
                    manifest=manifest_ok,
                    experiment_spec=spec_ok,
                    dataset_source_dir=ds_dir,
                    reference_time=FIXED_NOW,
                )

    def test_s3_12_full_signed_authorization_path_after_subprocess_crash_recovery(self) -> None:
        """S3-12 (P2): Subprocess verifies+reserves+starts a real Ed25519 grant, crashes, recovers to BURNED,
        rejects replay of the crashed signed grant, and succeeds with a newly signed Ed25519 grant end-to-end."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            ds_dir = _write_sample_dataset(tmp)

            s1 = run_w5_s1_readonly_slice(
                ResearchTaskRequest(
                    question="Does full signed authorization succeed cleanly after subprocess crash recovery?",
                    project_id="UNIVERSAL_AI_FACTORY",
                    allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                    domains=("technological",),
                    out_of_scope=("production_writes",),
                    constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                    success_criteria=(
                        {"criterion_id": "SC-1", "metric": "holdout_f1", "threshold": 0.85, "direction": "gte"},
                    ),
                    budget={"max_wall_seconds": 30.0, "max_experiments": 2, "max_cost_usd": 0.0},
                    created_by="W5-PLANNER-S3D-CRASH",
                    seed=77,
                    created_at=FIXED_TASK_TS,
                )
            )
            task = s1.planned.task
            hset = s1.hypotheses.hypothesis_set
            target_hyp = hset["hypotheses"][0]["hypothesis_id"]

            s2_store = EphemeralW5S2Store(tmp / "s2_crash_ephemeral.sqlite3")
            bundle = EvidenceRouter(store=s2_store).route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(
                        SourceCandidate(
                            source_id="SRC-S3D-CRASH-1",
                            project_id="UNIVERSAL_AI_FACTORY",
                            source_type="paper",
                            canonical_uri="https://doi.org/10.1234/factory.2026.s3d.crash",
                            observed_at=FIXED_OBS_TS,
                            content_sha256=_sha(b"s3d crash recovery paper"),
                            license_id="CC-BY-4.0",
                            origin=OriginIdentity(kind="doi", identifier="10.1234/factory.2026.s3d.crash"),
                        ),
                    ),
                    evidence_items=(
                        EvidenceItemCandidate(
                            evidence_id="EV-S3D-CRASH-1",
                            source_id="SRC-S3D-CRASH-1",
                            evidence_role="supports",
                            excerpt="Signed crash recovery requires a newly signed grant.",
                            locator="sec:2",
                            artifact_sha256=_sha(b"s3d crash excerpt"),
                            hypothesis_id=target_hyp,
                        ),
                    ),
                    seed=77,
                    assembled_at=FIXED_ASSEMBLED_TS,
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
                    protocol_id="PROTO-S3D-SIGNED-CRASH",
                    design_type="interventional",
                    steps=("Run deterministic chronological holdout evaluation.",),
                    controls=(
                        {"control_id": "CTRL-NEG-1", "control_kind": "negative_control", "description": "Shuffled labels."},
                    ),
                    metrics=(
                        {"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "primary": True},
                    ),
                    dataset_fingerprint=SAMPLE_DATASET_FP,
                    budget={"max_wall_seconds": 15.0, "max_memory_mb": 256, "max_cost_usd": 0.0},
                    stop_conditions=("Stop after 15 seconds.",),
                    seed=2028,
                    allowlisted_tool_id="scientific_center.chronological_holdout_eval",
                    tool_parameters=tool_params,
                )
            ).spec

            platform_policy = PlatformResourcePolicy(
                max_wall_seconds=30.0,
                max_memory_mb=512,
                max_cost_usd=0.0,
                max_cpu_seconds=15.0,
            )
            auth_priv, auth_pub = generate_ed25519_keypair()
            att_priv, att_pub = generate_ed25519_keypair()
            prov_priv, prov_pub = generate_ed25519_keypair()
            tb = TrustBundle(
                trust_bundle_version="tb-s3d-crash-v1",
                issued_at=FIXED_BUNDLE_ISSUED,
                expires_at=FIXED_BUNDLE_EXPIRES,
                max_age_seconds=3600.0,
                pinned_authorizer_pubkeys={"W5-AUTHORIZER-1": {"auth-k1": auth_pub}},
                pinned_attestor_pubkeys={"W5-ATTESTOR-1": {"att-k1": att_pub}},
                pinned_provenance_issuer_pubkeys={"W5-PROVENANCE-ISSUER-1": prov_pub},
                revocation_snapshot_version="rev-s3d-crash-001",
                revocation_snapshot_observed_at=FIXED_REV_OBS,
            )
            manifest = build_execution_binding_manifest(
                research_task=task,
                hypothesis_set=hset,
                evidence_bundle=bundle,
                experiment_spec=spec,
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                tool_parameters=tool_params,
                dataset_manifest_digest=SAMPLE_DATASET_FP,
                attestor_id="W5-ATTESTOR-1",
                attestor_policy_digest=ATTESTOR_POL_SHA,
                sandbox_mode="isolated_tempdir",
                sandbox_policy_digest=SANDBOX_POL_SHA,
                resource_policy_digest=platform_policy.digest(),
            )

            auth_crashed = sign_execution_authorization(
                authorization_id="AUTH-S3D-SIGNED-CRASH-1",
                nonce="a1b2c3d4e5f60718293a4b5c6d7e8f90",
                issued_by="W5-AUTHORIZER-1",
                issued_at=FIXED_AUTH_ISSUED,
                expires_at=FIXED_AUTH_EXPIRES,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                manifest=manifest,
                max_wall_seconds=15.0,
                max_memory_mb=384,
                max_cost_usd=0.0,
                authorization_policy_digest=AUTH_POL_SHA,
                key_id="auth-k1",
                authorizer_private_key_seed_hex=auth_priv,
            )

            ledger_db = tmp / "signed_crash_ledger.sqlite3"
            ExecutionLedgerStore(ledger_db)
            payload_path = tmp / "signed_crash_payload.json"
            payload_path.write_text(
                json.dumps(
                    {
                        "auth": auth_crashed,
                        "manifest": manifest,
                        "spec": spec,
                        "auth_pub": auth_pub,
                        "att_pub": att_pub,
                        "prov_pub": prov_pub,
                    }
                ),
                encoding="utf-8",
            )
            ready_file = tmp / "signed_crash.ready"
            crash_worker = tmp / "signed_crash_supervisor.py"
            crash_worker.write_text(
                "import json, os, sys, time\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                f"sys.path.insert(0, {str(TOOLS_DIR)!r})\n"
                "from scientific_center import (\n"
                "    DEFAULT_TOOL_ALLOWLIST_REGISTRY, ExecutionLedgerStore,\n"
                "    PlatformResourcePolicy, TrustBundle, verify_execution_authorization,\n"
                ")\n"
                "db_path, payload_file, ready_path = sys.argv[1:4]\n"
                "d = json.loads(Path(payload_file).read_text(encoding='utf-8'))\n"
                "pol = PlatformResourcePolicy(max_wall_seconds=30.0, max_memory_mb=512, max_cost_usd=0.0, max_cpu_seconds=15.0)\n"
                "tb = TrustBundle(\n"
                "    trust_bundle_version='tb-s3d-crash-v1',\n"
                f"    issued_at={FIXED_BUNDLE_ISSUED!r}, expires_at={FIXED_BUNDLE_EXPIRES!r},\n"
                "    max_age_seconds=3600.0,\n"
                "    pinned_authorizer_pubkeys={'W5-AUTHORIZER-1': {'auth-k1': d['auth_pub']}},\n"
                "    pinned_attestor_pubkeys={'W5-ATTESTOR-1': {'att-k1': d['att_pub']}},\n"
                "    pinned_provenance_issuer_pubkeys={'W5-PROVENANCE-ISSUER-1': d['prov_pub']},\n"
                f"    revocation_snapshot_version='rev-s3d-crash-001', revocation_snapshot_observed_at={FIXED_REV_OBS!r},\n"
                ")\n"
                "va = verify_execution_authorization(\n"
                "    authorization=d['auth'], manifest=d['manifest'], experiment_spec=d['spec'],\n"
                "    tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY, trust_bundle=tb, platform_policy=pol,\n"
                "    expected_audience='factory.w5.sandbox.ci', expected_executor_id='W5-EXECUTOR-1',\n"
                f"    expected_attestor_id='W5-ATTESTOR-1', reference_time={FIXED_NOW!r},\n"
                "    expected_dataset_manifest_digest=d['manifest']['dataset_manifest_digest'],\n"
                f"    expected_sandbox_policy_digest={SANDBOX_POL_SHA!r},\n"
                "    expected_resource_policy_digest=pol.digest(),\n"
                f"    expected_attestor_policy_digest={ATTESTOR_POL_SHA!r},\n"
                f"    expected_authorization_policy_digest={AUTH_POL_SHA!r},\n"
                ")\n"
                "store = ExecutionLedgerStore(db_path)\n"
                "store.reserve_authorization_and_lock(\n"
                "    verified_auth=va, experiment_id=va.experiment_id, project_id=va.project_id,\n"
                "    execution_id='EXEC-SIGNED-CRASH-1', owner_pid=os.getpid(), owner_token='tok-signed-crash-1',\n"
                f"    reserved_at={FIXED_NOW!r},\n"
                ")\n"
                "store.transition_grant_state(\n"
                "    authorization_id=va.authorization_id, new_state='STARTED',\n"
                "    owner_token='tok-signed-crash-1', updated_at='2026-12-24T10:25:05Z',\n"
                ")\n"
                "Path(ready_path).write_text(str(os.getpid()), encoding='utf-8')\n"
                "time.sleep(60)\n",
                encoding="utf-8",
            )

            proc = subprocess.Popen(
                [sys.executable, str(crash_worker), str(ledger_db), str(payload_path), str(ready_file)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                deadline = time.monotonic() + 20.0
                while not ready_file.exists():
                    if proc.poll() is not None:
                        _, err = proc.communicate(timeout=5)
                        self.fail(f"signed crash worker exited prematurely: {err}")
                    self.assertLess(time.monotonic(), deadline, "signed crash worker timed out acquiring lock")
                    time.sleep(0.02)
                proc.kill()
                proc.wait(timeout=10)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=10)

            # Restarted Supervisor recovers stale STARTED signed grant -> BURNED & lock released
            ledger = ExecutionLedgerStore(ledger_db)
            rec_report = recover_stale_executions(ledger, recovered_at="2026-12-24T10:26:00Z")
            self.assertEqual(rec_report.burned_authorization_ids, ("AUTH-S3D-SIGNED-CRASH-1",))
            self.assertEqual(rec_report.released_experiment_ids, (spec["experiment_id"],))
            self.assertEqual(ledger.get_grant_state("AUTH-S3D-SIGNED-CRASH-1"), "BURNED")
            self.assertFalse(ledger.is_experiment_locked(spec["experiment_id"]))

            supervisor = ControlledSandboxSupervisor(
                ledger=ledger,
                trust_bundle=tb,
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                platform_policy=platform_policy,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                attestor_id="W5-ATTESTOR-1",
                attestor_key_id="att-k1",
                attestor_private_key_seed_hex=att_priv,
                provenance_issuer_id="W5-PROVENANCE-ISSUER-1",
                provenance_issuer_private_key_seed_hex=prov_priv,
                clock=lambda: "2026-12-24T10:25:01Z",
            )

            # Replaying the crashed signed authorization MUST fail closed through full Supervisor path!
            with self.assertRaises(PermissionError):
                supervisor.execute_authorized_experiment(
                    execution_id="EXEC-SIGNED-CRASH-REPLAY",
                    authorization=auth_crashed,
                    manifest=manifest,
                    experiment_spec=spec,
                    dataset_source_dir=ds_dir,
                    reference_time=FIXED_NOW,
                    expected_sandbox_policy_digest=SANDBOX_POL_SHA,
                    expected_attestor_policy_digest=ATTESTOR_POL_SHA,
                    expected_authorization_policy_digest=AUTH_POL_SHA,
                )

            # Newly signed Ed25519 grant succeeds through FULL verification + real OS sandbox + Receipt DAG!
            auth_fresh = sign_execution_authorization(
                authorization_id="AUTH-S3D-SIGNED-FRESH-2",
                nonce="f0e1d2c3b4a5968778695a4b3c2d1e0f",
                issued_by="W5-AUTHORIZER-1",
                issued_at=FIXED_AUTH_ISSUED,
                expires_at=FIXED_AUTH_EXPIRES,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                manifest=manifest,
                max_wall_seconds=15.0,
                max_memory_mb=384,
                max_cost_usd=0.0,
                authorization_policy_digest=AUTH_POL_SHA,
                key_id="auth-k1",
                authorizer_private_key_seed_hex=auth_priv,
            )
            res = supervisor.execute_authorized_experiment(
                execution_id="EXEC-SIGNED-FRESH-2",
                authorization=auth_fresh,
                manifest=manifest,
                experiment_spec=spec,
                dataset_source_dir=ds_dir,
                reference_time=FIXED_NOW,
                expected_sandbox_policy_digest=SANDBOX_POL_SHA,
                expected_attestor_policy_digest=ATTESTOR_POL_SHA,
                expected_authorization_policy_digest=AUTH_POL_SHA,
            )
            self.assertEqual(res.termination_reason, "COMPLETED", res.sandbox_result.stderr)
            self.assertEqual(res.exit_status, 0)
            self.assertTrue(res.execution_succeeded)
            self.assertEqual(res.final_grant_state, "CONSUMED")
            self.assertFalse(res.state_committed)
            self.assertTrue(res.verified_dag.execution_succeeded)
            self.assertEqual(ledger.get_grant_state("AUTH-S3D-SIGNED-FRESH-2"), "CONSUMED")
            self.assertFalse(ledger.is_experiment_locked(spec["experiment_id"]))

    def test_p1_pre_spawn_timestamp_never_reuses_receipt_time_and_burns_expired_grant(self) -> None:
        """P1: Omitting pre_spawn_reference_time MUST query a fresh clock (never reuse receipt reference_time),
        rejecting grants that expire before spawn, burning them, releasing lock, and NEVER launching sandbox."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            ds_dir = _write_sample_dataset(tmp)

            s1 = run_w5_s1_readonly_slice(
                ResearchTaskRequest(
                    question="Does pre-spawn timestamp check always read fresh clock instead of reusing receipt time?",
                    project_id="UNIVERSAL_AI_FACTORY",
                    allowed_projects=frozenset({"UNIVERSAL_AI_FACTORY"}),
                    domains=("technological",),
                    out_of_scope=("production_writes",),
                    constraints=("no_authoritative_upkb_writes", "budget_zero_usd"),
                    success_criteria=(
                        {"criterion_id": "SC-1", "metric": "holdout_f1", "threshold": 0.85, "direction": "gte"},
                    ),
                    budget={"max_wall_seconds": 30.0, "max_experiments": 2, "max_cost_usd": 0.0},
                    created_by="W5-PLANNER-PRESPAWN",
                    seed=91,
                    created_at=FIXED_TASK_TS,
                )
            )
            task = s1.planned.task
            hset = s1.hypotheses.hypothesis_set
            target_hyp = hset["hypotheses"][0]["hypothesis_id"]

            s2_store = EphemeralW5S2Store(tmp / "s2_prespawn.sqlite3")
            bundle = EvidenceRouter(store=s2_store).route_evidence(
                EvidenceRouteRequest(
                    research_task=task,
                    hypothesis_set=hset,
                    target_hypothesis_id=target_hyp,
                    sources=(
                        SourceCandidate(
                            source_id="SRC-PRESPAWN-1",
                            project_id="UNIVERSAL_AI_FACTORY",
                            source_type="paper",
                            canonical_uri="https://doi.org/10.1234/factory.2026.prespawn",
                            observed_at=FIXED_OBS_TS,
                            content_sha256=_sha(b"prespawn paper"),
                            license_id="CC-BY-4.0",
                            origin=OriginIdentity(kind="doi", identifier="10.1234/factory.2026.prespawn"),
                        ),
                    ),
                    evidence_items=(
                        EvidenceItemCandidate(
                            evidence_id="EV-PRESPAWN-1",
                            source_id="SRC-PRESPAWN-1",
                            evidence_role="supports",
                            excerpt="Fresh pre-spawn timestamp enforcement.",
                            locator="sec:3.2",
                            artifact_sha256=_sha(b"prespawn excerpt"),
                            hypothesis_id=target_hyp,
                        ),
                    ),
                    seed=91,
                    assembled_at=FIXED_ASSEMBLED_TS,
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
                    protocol_id="PROTO-PRESPAWN-1",
                    design_type="interventional",
                    steps=("Evaluate chronological holdout.",),
                    controls=(
                        {"control_id": "CTRL-NEG-1", "control_kind": "negative_control", "description": "Shuffled labels."},
                    ),
                    metrics=(
                        {"metric_id": "MET-F1", "name": "holdout_f1", "unit": "ratio", "primary": True},
                    ),
                    dataset_fingerprint=SAMPLE_DATASET_FP,
                    budget={"max_wall_seconds": 15.0, "max_memory_mb": 256, "max_cost_usd": 0.0},
                    stop_conditions=("Stop after 15 seconds.",),
                    seed=2029,
                    allowlisted_tool_id="scientific_center.chronological_holdout_eval",
                    tool_parameters=tool_params,
                )
            ).spec

            platform_policy = PlatformResourcePolicy(
                max_wall_seconds=30.0,
                max_memory_mb=512,
                max_cost_usd=0.0,
                max_cpu_seconds=15.0,
            )
            auth_priv, auth_pub = generate_ed25519_keypair()
            att_priv, att_pub = generate_ed25519_keypair()
            prov_priv, prov_pub = generate_ed25519_keypair()
            # Keep TrustBundle valid across both receipt (10:25Z) and expired-grant pre-spawn check (11:25Z)
            tb = TrustBundle(
                trust_bundle_version="tb-prespawn-v1",
                issued_at=FIXED_BUNDLE_ISSUED,
                expires_at=FIXED_BUNDLE_EXPIRES,
                max_age_seconds=7200.0,
                pinned_authorizer_pubkeys={"W5-AUTHORIZER-1": {"auth-k1": auth_pub}},
                pinned_attestor_pubkeys={"W5-ATTESTOR-1": {"att-k1": att_pub}},
                pinned_provenance_issuer_pubkeys={"W5-PROVENANCE-ISSUER-1": prov_pub},
                revocation_snapshot_version="rev-prespawn-001",
                revocation_snapshot_observed_at=FIXED_REV_OBS,
            )
            manifest = build_execution_binding_manifest(
                research_task=task,
                hypothesis_set=hset,
                evidence_bundle=bundle,
                experiment_spec=spec,
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                tool_parameters=tool_params,
                dataset_manifest_digest=SAMPLE_DATASET_FP,
                attestor_id="W5-ATTESTOR-1",
                attestor_policy_digest=ATTESTOR_POL_SHA,
                sandbox_mode="isolated_tempdir",
                sandbox_policy_digest=SANDBOX_POL_SHA,
                resource_policy_digest=platform_policy.digest(),
            )

            class _NeverSpawnBackend:
                def __init__(self) -> None:
                    self.spawn_calls = 0

                def execute_allowlisted_tool(self, *args: object, **kwargs: object) -> object:
                    self.spawn_calls += 1
                    raise AssertionError("Sandbox MUST NOT be spawned when grant expires before spawn!")

                def run_conformance_probe(self, *args: object, **kwargs: object) -> object:
                    self.spawn_calls += 1
                    raise AssertionError("Sandbox MUST NOT be spawned when grant expires before spawn!")

            # Scenario A: Neither reference_time nor pre_spawn_reference_time passed; clock advances past expires_at!
            ticks_a = iter(["2026-12-24T10:25:00Z", "2026-12-24T11:25:00Z"])
            spy_backend = _NeverSpawnBackend()
            ledger = ExecutionLedgerStore(tmp / "prespawn_ledger.sqlite3")
            sup_a = ControlledSandboxSupervisor(
                ledger=ledger,
                trust_bundle=tb,
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                platform_policy=platform_policy,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                attestor_id="W5-ATTESTOR-1",
                attestor_key_id="att-k1",
                attestor_private_key_seed_hex=att_priv,
                provenance_issuer_id="W5-PROVENANCE-ISSUER-1",
                provenance_issuer_private_key_seed_hex=prov_priv,
                sandbox_backend=spy_backend,  # type: ignore[arg-type]
                clock=lambda: next(ticks_a),
            )
            auth_a = sign_execution_authorization(
                authorization_id="AUTH-PRESPAWN-CLOCK-A",
                nonce="12121212121212121212121212121212",
                issued_by="W5-AUTHORIZER-1",
                issued_at=FIXED_AUTH_ISSUED,
                expires_at=FIXED_AUTH_EXPIRES,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                manifest=manifest,
                max_wall_seconds=15.0,
                max_memory_mb=384,
                max_cost_usd=0.0,
                authorization_policy_digest=AUTH_POL_SHA,
                key_id="auth-k1",
                authorizer_private_key_seed_hex=auth_priv,
            )
            with self.assertRaises(PermissionError) as ctx_a:
                sup_a.execute_authorized_experiment(
                    execution_id="EXEC-PRESPAWN-A",
                    authorization=auth_a,
                    manifest=manifest,
                    experiment_spec=spec,
                    dataset_source_dir=ds_dir,
                    expected_sandbox_policy_digest=SANDBOX_POL_SHA,
                    expected_attestor_policy_digest=ATTESTOR_POL_SHA,
                    expected_authorization_policy_digest=AUTH_POL_SHA,
                )
            self.assertIn("authorization_expired_before_spawn", str(ctx_a.exception))
            self.assertEqual(spy_backend.spawn_calls, 0)
            self.assertEqual(ledger.get_grant_state("AUTH-PRESPAWN-CLOCK-A"), "BURNED")
            self.assertFalse(ledger.is_experiment_locked(spec["experiment_id"]))

            # Scenario B: Caller passes valid receipt reference_time WITHOUT pre_spawn_reference_time;
            # second check MUST query fresh clock (11:25Z) and NEVER fall back to stale reference_time (10:25Z)!
            sup_b = ControlledSandboxSupervisor(
                ledger=ledger,
                trust_bundle=tb,
                tool_registry=DEFAULT_TOOL_ALLOWLIST_REGISTRY,
                platform_policy=platform_policy,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                attestor_id="W5-ATTESTOR-1",
                attestor_key_id="att-k1",
                attestor_private_key_seed_hex=att_priv,
                provenance_issuer_id="W5-PROVENANCE-ISSUER-1",
                provenance_issuer_private_key_seed_hex=prov_priv,
                sandbox_backend=spy_backend,  # type: ignore[arg-type]
                clock=lambda: "2026-12-24T11:25:00Z",
            )
            auth_b = sign_execution_authorization(
                authorization_id="AUTH-PRESPAWN-NO-FALLBACK-B",
                nonce="34343434343434343434343434343434",
                issued_by="W5-AUTHORIZER-1",
                issued_at=FIXED_AUTH_ISSUED,
                expires_at=FIXED_AUTH_EXPIRES,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                manifest=manifest,
                max_wall_seconds=15.0,
                max_memory_mb=384,
                max_cost_usd=0.0,
                authorization_policy_digest=AUTH_POL_SHA,
                key_id="auth-k1",
                authorizer_private_key_seed_hex=auth_priv,
            )
            with self.assertRaises(PermissionError) as ctx_b:
                sup_b.execute_authorized_experiment(
                    execution_id="EXEC-PRESPAWN-B",
                    authorization=auth_b,
                    manifest=manifest,
                    experiment_spec=spec,
                    dataset_source_dir=ds_dir,
                    reference_time=FIXED_NOW,  # valid at receipt, but pre_spawn_reference_time omitted!
                    expected_sandbox_policy_digest=SANDBOX_POL_SHA,
                    expected_attestor_policy_digest=ATTESTOR_POL_SHA,
                    expected_authorization_policy_digest=AUTH_POL_SHA,
                )
            self.assertIn("authorization_expired_before_spawn", str(ctx_b.exception))
            self.assertEqual(spy_backend.spawn_calls, 0)
            self.assertEqual(ledger.get_grant_state("AUTH-PRESPAWN-NO-FALLBACK-B"), "BURNED")
            self.assertFalse(ledger.is_experiment_locked(spec["experiment_id"]))

            # Scenario C: Backdated pre_spawn_reference_time < reference_time MUST fail closed (clock regression)!
            auth_c = sign_execution_authorization(
                authorization_id="AUTH-PRESPAWN-REGRESS-C",
                nonce="56565656565656565656565656565656",
                issued_by="W5-AUTHORIZER-1",
                issued_at=FIXED_AUTH_ISSUED,
                expires_at=FIXED_AUTH_EXPIRES,
                audience="factory.w5.sandbox.ci",
                executor_id="W5-EXECUTOR-1",
                manifest=manifest,
                max_wall_seconds=15.0,
                max_memory_mb=384,
                max_cost_usd=0.0,
                authorization_policy_digest=AUTH_POL_SHA,
                key_id="auth-k1",
                authorizer_private_key_seed_hex=auth_priv,
            )
            with self.assertRaises(PermissionError) as ctx_c:
                sup_b.execute_authorized_experiment(
                    execution_id="EXEC-PRESPAWN-C",
                    authorization=auth_c,
                    manifest=manifest,
                    experiment_spec=spec,
                    dataset_source_dir=ds_dir,
                    reference_time="2026-12-24T10:25:00Z",
                    pre_spawn_reference_time="2026-12-24T10:24:00Z",
                    expected_sandbox_policy_digest=SANDBOX_POL_SHA,
                    expected_attestor_policy_digest=ATTESTOR_POL_SHA,
                    expected_authorization_policy_digest=AUTH_POL_SHA,
                )
            self.assertIn("pre_spawn_clock_regression", str(ctx_c.exception))
            self.assertEqual(spy_backend.spawn_calls, 0)
            self.assertEqual(ledger.get_grant_state("AUTH-PRESPAWN-REGRESS-C"), "BURNED")
            self.assertFalse(ledger.is_experiment_locked(spec["experiment_id"]))

    def test_s3_01_to_s3_32_live_conformance_evidence_matrix_execution(self) -> None:
        """P1-2: Live execution of all 32 mapped S3-01..S3-32 tests with real AST/SHA-256 verification & actual HEAD SHA."""
        expected_head = resolve_git_head_sha(ROOT)
        report = execute_conformance_evidence_matrix(
            repo_root=ROOT,
            generated_at="2026-12-24T12:30:00Z",
        )
        self.assertEqual(report["git_revision"], expected_head)
        self.assertEqual(report["total_criteria"], 32)
        self.assertEqual(report["passed_criteria"], 32, [r for r in report["records"] if not r["passed"]])
        self.assertEqual(report["failed_criteria"], 0)
        self.assertTrue(report["evidence_verified"])
        self.assertTrue(report["live_execution_verified"])
        self.assertTrue(report["all_passed"])
        self.assertFalse(report["external_anti_rollback"])
        self.assertEqual(len(report["report_digest"]), 64)

        seen_ids = set()
        for rec in report["records"]:
            seen_ids.add(rec["criterion_id"])
            self.assertTrue(rec["passed"], rec)
            self.assertTrue(
                rec["observed_outcome"].startswith("PASS (ran=1, failures=0, errors=0, skipped=0,"),
                rec,
            )
            verified_sha = verify_evidence_artifact(
                rec["evidence_artifact"],
                repo_root=ROOT,
                expected_sha256=rec["evidence_sha256"],
            )
            self.assertEqual(verified_sha, rec["evidence_sha256"])
        self.assertEqual(seen_ids, {f"S3-{i:02d}" for i in range(1, 33)})

        # Passing the exact same 32 records directly to build_conformance_evidence_report() without
        # live execution proof MUST NOT produce live_execution_verified=True or all_passed=True (P1-2a)!
        rebuilt_objs = [ConformanceEvidenceRecord(**r) for r in reversed(report["records"])]
        rebuilt_untrusted = build_conformance_evidence_report(
            rebuilt_objs,
            generated_at="2026-12-24T12:30:00Z",
            git_revision=expected_head,
            platform=report["platform"],
            repo_root=ROOT,
        )
        self.assertTrue(rebuilt_untrusted["evidence_verified"])
        self.assertFalse(rebuilt_untrusted["live_execution_verified"])
        self.assertFalse(rebuilt_untrusted["all_passed"])
        self.assertNotEqual(report["report_digest"], rebuilt_untrusted["report_digest"])


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None) -> unittest.TestSuite:
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(TestW5S3DMultiprocessRaceRecoveryAndConformance))
    if HAS_JSONSCHEMA:
        suite.addTests(loader.loadTestsFromTestCase(TestW5S3DEndToEndSupervisedExecution))
    return suite


if __name__ == "__main__":
    unittest.main()
