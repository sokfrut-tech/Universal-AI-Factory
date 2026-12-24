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
    build_execution_binding_manifest,
    compute_canonical_dataset_manifest,
    generate_ed25519_keypair,
    is_os_pid_alive,
    recover_stale_executions,
    run_w5_s1_readonly_slice,
    sign_execution_authorization,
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

                # Fresh newly-signed authorization for EXP-CRASH-1 succeeds cleanly after recovery!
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

    def test_s3_01_to_s3_32_structured_conformance_evidence_matrix_report(self) -> None:
        """Section 9 conformance report enforces all 32 criteria S3-01..S3-32 and honest S3-13 disclosure."""
        platform_label = "windows" if sys.platform == "win32" else sys.platform
        records = [
            ConformanceEvidenceRecord(
                criterion_id=f"S3-{i:02d}",
                attack_scenario=f"Verified security invariant scenario for S3-{i:02d}",
                test_input=f"deterministic-fixture-s3-{i:02d}",
                expected_invariant=f"Fail-closed enforcement for S3-{i:02d}",
                observed_outcome=f"PASS (verified on {platform_label})",
                evidence_artifact=f"tests/test_w5_s3_conformance::S3-{i:02d}",
                platform=platform_label,
                environment_limitations=(
                    "Local SQLite anti-replay without external anti-rollback service (external_anti_rollback=False)"
                    if i == 13
                    else "ci_same_host_supervisor trust tier; hardware TEE unavailable on standard CI runners"
                ),
                passed=True,
            )
            for i in range(1, 33)
        ]

        report = build_conformance_evidence_report(
            records,
            generated_at="2026-12-24T12:00:00Z",
            git_revision="01b4bdcab85211632f1caf380ac1ab405f8d2112",
            platform=platform_label,
        )
        self.assertEqual(report["total_criteria"], 32)
        self.assertEqual(report["passed_criteria"], 32)
        self.assertEqual(report["failed_criteria"], 0)
        self.assertTrue(report["all_passed"])
        self.assertFalse(report["external_anti_rollback"])
        self.assertEqual(len(report["report_digest"]), 64)

        # Deterministic JCS digest regardless of input record ordering
        report_rev = build_conformance_evidence_report(
            list(reversed(records)),
            generated_at="2026-12-24T12:00:00Z",
            git_revision="01b4bdcab85211632f1caf380ac1ab405f8d2112",
            platform=platform_label,
        )
        self.assertEqual(report["report_digest"], report_rev["report_digest"])

        # Missing any criterion (e.g. only 31 records) MUST fail closed when require_complete_matrix=True
        with self.assertRaises(ValueError):
            build_conformance_evidence_report(
                records[:-1],
                generated_at="2026-12-24T12:00:00Z",
                git_revision="01b4bdcab85211632f1caf380ac1ab405f8d2112",
                platform=platform_label,
                require_complete_matrix=True,
            )
        # Duplicate criterion_id MUST fail closed
        with self.assertRaises(ValueError):
            build_conformance_evidence_report(
                records + [records[0]],
                generated_at="2026-12-24T12:00:00Z",
                git_revision="01b4bdcab85211632f1caf380ac1ab405f8d2112",
                platform=platform_label,
            )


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


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None) -> unittest.TestSuite:
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(TestW5S3DMultiprocessRaceRecoveryAndConformance))
    if HAS_JSONSCHEMA:
        suite.addTests(loader.loadTestsFromTestCase(TestW5S3DEndToEndSupervisedExecution))
    return suite


if __name__ == "__main__":
    unittest.main()
