"""OS-level acceptance & adversarial security test suite for W5-S3-C (Windows Sandbox Backend).

Directly verifies real Windows kernel-enforced controls from
docs/W5_S3_CONTROLLED_SANDBOX_EXECUTION_SPEC_2026-12-24.md (Section 6 & Section 9.3):
- S3-19 & S3-24: Win32 handle-based staging (`CreateFileW(FILE_FLAG_OPEN_REPARSE_POINT)` +
  `GetFileInformationByHandle`), rejecting NTFS directory junctions (`mklink /J`), NTFS hardlinks
  (`nNumberOfLinks > 1`), dataset fingerprint mismatches, and byte quotas.
- S3-22: Fail-closed `SANDBOX_UNAVAILABLE` with ZERO silent fallback when forced unavailable,
  given unsupported `sandbox_mode="container"`, or on non-Windows hosts; live capability probe
  passes on Windows.
- S3-23: Real Windows AppContainer (`CapabilityCount=0`, zero network capabilities) blocks
  outbound TCP connect to `1.1.1.1:443` at kernel level (`WSAEACCES 10013`, not Python mock).
- S3-25: Real Windows AppContainer + explicit NTFS ACLs block writes to frozen read-only dataset,
  frozen runtime directory, and host filesystem paths outside `output_dir`.
- S3-26: Wall-clock timeout triggers `TerminateJobObject` + `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`,
  returning `TIMEOUT` with `active_processes_after_cleanup == 0`.
- S3-27: Real OS-level enforcement of:
  1. Win32 Job Object `JOB_OBJECT_LIMIT_JOB_MEMORY` / `PROCESS_MEMORY` (`RESOURCE_LIMIT_EXCEEDED`).
  2. Win32 Job Object `JOB_OBJECT_LIMIT_ACTIVE_PROCESS` (`WinError 1816`, atomic kernel PID limit).
  3. Win32 Job Object `JOB_OBJECT_LIMIT_JOB_TIME` + Supervisor aggregate CPU monitor across
     parallel workers (`RESOURCE_LIMIT_EXCEEDED`, `active_processes_after_cleanup == 0`).
  4. Runtime multi-file total disk quota watchdog terminating mid-run (`RESOURCE_LIMIT_EXCEEDED`).
- Sanitized Unicode environment (`CREATE_UNICODE_ENVIRONMENT`) strips host secrets (`FACTORY_TEST_SECRET_TOKEN`,
  `GITHUB_TOKEN`, `AWS_SECRET_ACCESS_KEY`).
- End-to-end production allowlisted tool execution (`scientific_center.chronological_holdout_eval`)
  producing a `VerifiedArtifactBundle` that verifies through `W5-S3-A` acyclic 3-step Receipt DAG.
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
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "UPKB" / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from scientific_center import (  # noqa: E402
    DEFAULT_TOOL_ALLOWLIST_REGISTRY,
    EffectiveResourceLimits,
    PlatformResourcePolicy,
    TrustBundle,
    WindowsSandboxBackend,
    build_evidence_provenance_receipt,
    compute_canonical_dataset_manifest,
    generate_ed25519_keypair,
    jcs_sha256,
    probe_windows_sandbox_capabilities,
    sign_execution_telemetry_envelope,
    stage_dataset_windows_handle_verified,
    verify_execution_receipt_dag,
)

IS_WINDOWS = sys.platform == "win32"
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


def _write_sample_dataset(root: Path) -> Path:
    ds_dir = root / "dataset_src"
    for rel, content in SAMPLE_DATASET_FILES.items():
        p = ds_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    return ds_dir


def _default_limits(**overrides) -> EffectiveResourceLimits:
    base = dict(
        max_wall_seconds=20.0,
        max_memory_mb=256,
        max_cost_usd=0.0,
        max_cpu_seconds=10.0,
        max_processes=8,
        max_input_bytes=10 * 1024 * 1024,
        max_output_bytes=10 * 1024 * 1024,
        sandbox_mode="isolated_tempdir",
    )
    base.update(overrides)
    return EffectiveResourceLimits(**base)


class TestW5S3CWindowsSandboxFailClosed(unittest.TestCase):
    """Cross-platform S3-22 fail-closed and unallowlisted-handler checks (runs on Windows & Linux)."""

    def test_s3_22_unavailable_sandbox_and_unsupported_mode_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ds_dir = _write_sample_dataset(Path(tmpdir))
            backend = WindowsSandboxBackend(force_unavailable=True)
            caps = backend.probe_capabilities()
            self.assertFalse(caps.available)
            self.assertEqual(caps.enforced_controls, ())

            res = backend.execute_allowlisted_tool(
                tool_id="scientific_center.chronological_holdout_eval",
                tool_parameters={"holdout_fraction": 0.25, "negative_control_mode": "shuffled_labels"},
                seed=42,
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(),
            )
            self.assertEqual(res.termination_reason, "SANDBOX_UNAVAILABLE")
            self.assertEqual(res.exit_status, -1)
            self.assertFalse(res.execution_succeeded)
            self.assertIsNone(res.verified_artifact_bundle)

            res_container = WindowsSandboxBackend().execute_allowlisted_tool(
                tool_id="scientific_center.chronological_holdout_eval",
                tool_parameters={"holdout_fraction": 0.25, "negative_control_mode": "shuffled_labels"},
                seed=42,
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(sandbox_mode="container"),
            )
            self.assertEqual(res_container.termination_reason, "SANDBOX_UNAVAILABLE")
            self.assertFalse(res_container.execution_succeeded)

    def test_unallowlisted_tool_and_unknown_probe_rejected_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ds_dir = _write_sample_dataset(Path(tmpdir))
            backend = WindowsSandboxBackend()
            with self.assertRaises(PermissionError):
                backend.execute_allowlisted_tool(
                    tool_id="evil.powershell_exec",
                    tool_parameters={},
                    seed=1,
                    dataset_source_dir=ds_dir,
                    expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                    effective_limits=_default_limits(),
                )
            with self.assertRaises(ValueError):
                backend.run_conformance_probe(
                    probe_id="probe_arbitrary_code",
                    dataset_source_dir=ds_dir,
                    expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                    effective_limits=_default_limits(),
                )


class TestW5S3CWindowsOSIsolation(unittest.TestCase):
    """Real Windows OS-enforced tests for S3-19, S3-22..S3-27 (loaded exclusively on Windows via load_tests)."""

    def test_s3_22_live_windows_appcontainer_and_job_object_probe_passes(self) -> None:
        caps = probe_windows_sandbox_capabilities()
        self.assertTrue(
            caps.available,
            f"Real Windows AppContainer + Job Object sandbox MUST be available; reason={caps.reason!r}",
        )
        self.assertEqual(caps.backend_id, "windows-appcontainer-job-v1")
        for ctrl in (
            "appcontainer_zero_capability",
            "appcontainer_network_denial",
            "explicit_handle_inheritance_allowlist",
            "ntfs_explicit_acl_isolation",
            "ro_staged_dataset_acl",
            "win32_job_kill_on_close",
            "win32_job_memory_limit",
            "win32_job_cpu_time_limit",
            "win32_job_active_process_limit",
            "runtime_output_disk_quota_watchdog",
            "handle_relative_ntopenfile_staging",
        ):
            self.assertIn(ctrl, caps.enforced_controls)
        self.assertEqual(set(caps.enforced_controls) & set(caps.unenforced_controls), set())
        self.assertIn("external_anti_rollback", caps.unenforced_controls)

    def test_s3_19_s3_24_handle_staging_blocks_ntfs_junctions_hardlinks_and_tamper(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            ds_dir = _write_sample_dataset(tmp)

            # 1. Valid dataset stages cleanly via Win32 handle inspection
            staged = stage_dataset_windows_handle_verified(
                source_root=ds_dir,
                staging_dir=tmp / "staged_ok",
                max_input_bytes=1024 * 1024,
                max_single_file_bytes=512 * 1024,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
            )
            self.assertEqual(staged.dataset_fingerprint, SAMPLE_DATASET_FP)
            self.assertEqual(staged.file_count, 1)

            # 2. S3-19: Wrong expected_dataset_fingerprint fails closed & cleans staging_dir
            with self.assertRaises(PermissionError):
                stage_dataset_windows_handle_verified(
                    source_root=ds_dir,
                    staging_dir=tmp / "staged_bad_fp",
                    max_input_bytes=1024 * 1024,
                    max_single_file_bytes=512 * 1024,
                    expected_dataset_fingerprint="0" * 64,
                )
            self.assertFalse((tmp / "staged_bad_fp").exists())

            # 3. S3-24: NTFS directory junction (mklink /J) -> FILE_ATTRIBUTE_REPARSE_POINT rejected!
            outside = tmp / "outside_secret"
            outside.mkdir()
            (outside / "secret.csv").write_bytes(b"ts,x,y\n1,0.5,1\n")
            junc_ds = tmp / "ds_junction"
            junc_ds.mkdir()
            junc_link = junc_ds / "linked_sub"
            mk = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(junc_link), str(outside)],
                capture_output=True,
                check=False,
            )
            self.assertEqual(mk.returncode, 0, f"mklink /J failed: {mk.stderr}")
            with self.assertRaises(PermissionError):
                stage_dataset_windows_handle_verified(
                    source_root=junc_ds,
                    staging_dir=tmp / "staged_junc",
                    max_input_bytes=1024 * 1024,
                    max_single_file_bytes=512 * 1024,
                )

            # 4. S3-24: NTFS hardlink (nNumberOfLinks > 1) -> rejected!
            hl_ds = tmp / "ds_hardlink"
            hl_ds.mkdir()
            orig_f = tmp / "shared_file.csv"
            orig_f.write_bytes(b"ts,x,y\n1,0.1,0\n")
            os.link(str(orig_f), str(hl_ds / "hardlinked.csv"))
            with self.assertRaises(PermissionError):
                stage_dataset_windows_handle_verified(
                    source_root=hl_ds,
                    staging_dir=tmp / "staged_hl",
                    max_input_bytes=1024 * 1024,
                    max_single_file_bytes=512 * 1024,
                )

            # 5. Input byte quota exceeded -> rejected!
            with self.assertRaises(PermissionError):
                stage_dataset_windows_handle_verified(
                    source_root=ds_dir,
                    staging_dir=tmp / "staged_quota",
                    max_input_bytes=10,
                    max_single_file_bytes=512 * 1024,
                )

    def test_p1_1_inheritable_host_handle_blocked_by_handle_list(self) -> None:
        """P1-1: Parent creates an inheritable Win32 handle to a secret host file; worker MUST NOT inherit it."""
        import ctypes
        from ctypes import wintypes

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            ds_dir = _write_sample_dataset(tmp)
            secret_file = tmp / "host_only_secret.txt"
            secret_file.write_bytes(b"HOST_SECRET_MUST_NEVER_BE_INHERITED")

            class _SA(ctypes.Structure):
                _fields_ = [
                    ("nLength", wintypes.DWORD),
                    ("lpSecurityDescriptor", ctypes.c_void_p),
                    ("bInheritHandle", wintypes.BOOL),
                ]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            CreateFileW = k32.CreateFileW
            CreateFileW.argtypes = [
                wintypes.LPCWSTR,
                wintypes.DWORD,
                wintypes.DWORD,
                ctypes.POINTER(_SA),
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.HANDLE,
            ]
            CreateFileW.restype = wintypes.HANDLE
            CloseHandle = k32.CloseHandle
            CloseHandle.argtypes = [wintypes.HANDLE]

            sa = _SA(ctypes.sizeof(_SA), None, True)  # Explicitly INHERITABLE handle in parent!
            h_secret = CreateFileW(str(secret_file), 0x80000000, 0x7, ctypes.byref(sa), 3, 0x80, None)
            self.assertNotEqual(h_secret, ctypes.c_void_p(-1).value)
            try:
                backend = WindowsSandboxBackend()
                res = backend.run_conformance_probe(
                    probe_id="probe_inherited_handle_blocked",
                    dataset_source_dir=ds_dir,
                    expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                    effective_limits=_default_limits(),
                    probe_params={"parent_handle_value": int(h_secret)},
                )
                # Windows kernel MUST block access to the parent's inheritable handle either by:
                # 1) AppContainer Strict Handle Check terminating the worker with STATUS_INVALID_HANDLE (0xC0000008), OR
                # 2) ReadFile failing with OSError (ERROR_INVALID_HANDLE = 6) and zero bytes read.
                self.assertNotIn("HOST_SECRET_MUST_NEVER_BE_INHERITED", res.stdout)
                self.assertNotIn("HOST_SECRET_MUST_NEVER_BE_INHERITED", res.stderr)
                if res.termination_reason == "COMPLETED":
                    probe = json.loads(res.output_artifacts["probe.json"].decode("utf-8"))
                    self.assertTrue(probe["handle_blocked"], f"Inheritable host handle leaked into AppContainer: {probe}")
                    self.assertFalse(probe["read_ok"])
                    self.assertEqual(probe["bytes_read"], 0)
                    self.assertEqual(probe["winerror"], 6)
                else:
                    self.assertEqual(
                        res.exit_status & 0xFFFFFFFF,
                        0xC0000008,
                        f"Expected STATUS_INVALID_HANDLE (0xC0000008) on blocked handle, got rc={hex(res.exit_status & 0xFFFFFFFF)} stderr={res.stderr!r}",
                    )
                    self.assertFalse(res.execution_succeeded)
            finally:
                CloseHandle(h_secret)

    def test_p1_2_concurrent_toctou_junction_swap_never_escapes_source_root(self) -> None:
        """P1-2 (S3-24): Concurrent attacker swapping intermediate subdirs to NTFS junctions MUST NEVER leak outside bytes."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            outside = tmp / "outside_secret"
            outside.mkdir()
            leaked_marker = b"TOCTOU_ESCAPED_OUTSIDE_SECRET_DATA"
            (outside / "pwned.csv").write_bytes(leaked_marker)

            src = tmp / "race_dataset"
            src.mkdir()
            for idx in range(12):
                sub = src / f"sub_{idx:02d}"
                sub.mkdir()
                (sub / "data.csv").write_bytes(f"ts,x,y\n{idx},0.5,1\n".encode("utf-8"))

            stop_flag = threading.Event()
            swap_events = {"swaps": 0}

            def _attacker() -> None:
                i = 0
                while not stop_flag.is_set():
                    target = src / f"sub_{i % 12:02d}"
                    backup = tmp / f"bak_{i % 12:02d}"
                    try:
                        if target.exists() and not backup.exists():
                            target.rename(backup)
                            mk = subprocess.run(
                                ["cmd", "/c", "mklink", "/J", str(target), str(outside)],
                                capture_output=True,
                                check=False,
                            )
                            if mk.returncode == 0:
                                swap_events["swaps"] += 1
                            time.sleep(0.005)
                            subprocess.run(["cmd", "/c", "rmdir", str(target)], capture_output=True, check=False)
                            backup.rename(target)
                    except OSError:
                        pass
                    i += 1

            t = threading.Thread(target=_attacker, daemon=True)
            t.start()
            reparse_rejections = 0
            try:
                for run_idx in range(25):
                    staging_target = tmp / f"staged_race_{run_idx}"
                    try:
                        staged = stage_dataset_windows_handle_verified(
                            source_root=src,
                            staging_dir=staging_target,
                            max_input_bytes=1024 * 1024,
                            max_single_file_bytes=512 * 1024,
                        )
                        self.assertEqual(staged.traversal_method, "win32_ntopenfile_handle_relative")
                        # Regardless of timing, outside_secret bytes MUST NEVER enter staged dataset!
                        for rel, raw in staged.staged_bytes_map.items():
                            self.assertNotIn(leaked_marker, raw, f"TOCTOU junction escape leaked {rel!r}!")
                            self.assertNotIn("pwned.csv", rel)
                    except PermissionError as exc:
                        self.assertIn("reparse_point_rejected", str(exc))
                        reparse_rejections += 1
                    except OSError:
                        # Concurrent rename/disappearance during open is also fail-closed (no staged output)
                        pass
            finally:
                stop_flag.set()
                t.join(timeout=5.0)
            self.assertGreater(swap_events["swaps"], 0, "Attacker thread must execute at least one junction swap")
            self.assertGreater(
                reparse_rejections,
                0,
                "Handle-relative NtOpenFile traversal should catch and reject active junction swaps",
            )

    def test_s3_23_outbound_network_blocked_by_windows_appcontainer(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ds_dir = _write_sample_dataset(Path(tmpdir))
            backend = WindowsSandboxBackend()
            res = backend.run_conformance_probe(
                probe_id="probe_outbound_network",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(),
            )
            self.assertEqual(res.termination_reason, "COMPLETED", res.stderr)
            self.assertTrue(res.execution_succeeded)
            probe = json.loads(res.output_artifacts["probe.json"].decode("utf-8"))
            self.assertTrue(probe["network_blocked"], f"Expected AppContainer to block TCP connect: {probe}")
            self.assertEqual(probe["winerror"], 10013)  # WSAEACCES (zero internetClient capability)

    def test_s3_25_writes_to_ro_dataset_and_outside_output_blocked_by_windows_acls(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            ds_dir = _write_sample_dataset(tmp)
            host_probe_file = tmp / "host_should_not_exist.txt"
            backend = WindowsSandboxBackend()

            # 1. Read-only ACL staged dataset MUST block writes
            res_ro = backend.run_conformance_probe(
                probe_id="probe_write_ro_dataset",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(),
            )
            self.assertEqual(res_ro.termination_reason, "COMPLETED", res_ro.stderr)
            ro_data = json.loads(res_ro.output_artifacts["probe.json"].decode("utf-8"))
            self.assertTrue(ro_data["ro_write_blocked"], f"Expected RO dataset write blocked: {ro_data}")

            # 2. Writes to frozen runtime_dir and host path outside output_dir MUST be blocked
            res_out = backend.run_conformance_probe(
                probe_id="probe_write_outside_output",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(),
                probe_params={"host_probe_path": str(host_probe_file)},
            )
            self.assertEqual(res_out.termination_reason, "COMPLETED", res_out.stderr)
            out_data = json.loads(res_out.output_artifacts["probe.json"].decode("utf-8"))
            for name, outcome in out_data.items():
                self.assertTrue(outcome["blocked"], f"Write outside output_dir succeeded for {name}: {outcome}")
            self.assertFalse(host_probe_file.exists())

    def test_s3_26_wall_clock_timeout_terminates_entire_job_object(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ds_dir = _write_sample_dataset(Path(tmpdir))
            backend = WindowsSandboxBackend()
            res = backend.run_conformance_probe(
                probe_id="probe_timeout_process_tree",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(max_wall_seconds=1.5),
            )
            self.assertEqual(res.termination_reason, "TIMEOUT", res.stderr)
            self.assertFalse(res.execution_succeeded)
            self.assertIsNone(res.verified_artifact_bundle)
            self.assertEqual(res.active_processes_after_cleanup, 0)

    def test_s3_27_job_memory_pids_aggregate_cpu_and_runtime_disk_quota_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ds_dir = _write_sample_dataset(Path(tmpdir))
            backend = WindowsSandboxBackend()

            # 1. Atomic Win32 Job Object memory limit (JOB_OBJECT_LIMIT_JOB_MEMORY)
            res_mem = backend.run_conformance_probe(
                probe_id="probe_memory_exhaustion",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(max_memory_mb=128, max_wall_seconds=15.0),
                probe_params={"allocate_mb": 384},
            )
            self.assertEqual(res_mem.termination_reason, "RESOURCE_LIMIT_EXCEEDED", res_mem.stderr)
            self.assertNotEqual(res_mem.exit_status, 0)
            self.assertFalse(res_mem.execution_succeeded)

            # 2. Atomic Win32 Job Object active process limit (JOB_OBJECT_LIMIT_ACTIVE_PROCESS -> WinError 1816)
            res_pids = backend.run_conformance_probe(
                probe_id="probe_pid_limit_exceeded",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(max_processes=2, max_wall_seconds=15.0),
                probe_params={"spawn_count": 4},
            )
            self.assertEqual(res_pids.termination_reason, "RESOURCE_LIMIT_EXCEEDED", res_pids.stderr)
            self.assertNotEqual(res_pids.exit_status, 0)
            self.assertFalse(res_pids.execution_succeeded)
            self.assertEqual(res_pids.active_processes_after_cleanup, 0)

            # 3. Win32 Job Object aggregate CPU-time limit across parallel workers
            res_cpu = backend.run_conformance_probe(
                probe_id="probe_aggregate_cpu_exhaustion",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(max_cpu_seconds=1.2, max_wall_seconds=15.0, max_processes=8),
                probe_params={"workers": 3},
            )
            self.assertEqual(res_cpu.termination_reason, "RESOURCE_LIMIT_EXCEEDED", res_cpu.stderr)
            self.assertFalse(res_cpu.execution_succeeded)
            self.assertEqual(res_cpu.active_processes_after_cleanup, 0)

            # 4. Runtime multi-file total output disk quota watchdog terminates mid-run
            tight_policy = PlatformResourcePolicy(
                max_single_file_bytes=64 * 1024,
                max_output_bytes=128 * 1024,
            )
            tight_backend = WindowsSandboxBackend(platform_policy=tight_policy)
            res_disk = tight_backend.run_conformance_probe(
                probe_id="probe_multi_file_disk_quota_exceeded",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(max_output_bytes=128 * 1024, max_wall_seconds=15.0),
                probe_params={"file_count": 16, "per_file_bytes": 32768},
            )
            self.assertEqual(res_disk.termination_reason, "RESOURCE_LIMIT_EXCEEDED", res_disk.stderr)
            self.assertFalse(res_disk.execution_succeeded)
            self.assertEqual(res_disk.active_processes_after_cleanup, 0)

    def test_host_env_secrets_stripped_and_end_to_end_allowlisted_tool_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ds_dir = _write_sample_dataset(Path(tmpdir))
            backend = WindowsSandboxBackend()

            # 1. Host secrets stripped by sanitized Unicode environment block
            prev = os.environ.get("FACTORY_TEST_SECRET_TOKEN")
            os.environ["FACTORY_TEST_SECRET_TOKEN"] = "super-secret-windows-token"
            try:
                res_env = backend.run_conformance_probe(
                    probe_id="probe_env_secrets_absent",
                    dataset_source_dir=ds_dir,
                    expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                    effective_limits=_default_limits(),
                )
            finally:
                if prev is None:
                    os.environ.pop("FACTORY_TEST_SECRET_TOKEN", None)
                else:
                    os.environ["FACTORY_TEST_SECRET_TOKEN"] = prev
            self.assertEqual(res_env.termination_reason, "COMPLETED", res_env.stderr)
            env_keys = set(json.loads(res_env.output_artifacts["env.json"].decode("utf-8"))["env_keys"])
            self.assertNotIn("FACTORY_TEST_SECRET_TOKEN", env_keys)
            self.assertNotIn("GITHUB_TOKEN", env_keys)
            self.assertNotIn("AWS_SECRET_ACCESS_KEY", env_keys)

            # 2. End-to-end production allowlisted tool execution inside AppContainer + Job Object
            res = backend.execute_allowlisted_tool(
                tool_id="scientific_center.chronological_holdout_eval",
                tool_parameters={"holdout_fraction": 0.25, "negative_control_mode": "shuffled_labels"},
                seed=2026,
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(),
            )
            self.assertEqual(res.termination_reason, "COMPLETED", res.stderr)
            self.assertEqual(res.exit_status, 0)
            self.assertTrue(res.execution_succeeded)
            self.assertIsNotNone(res.verified_artifact_bundle)
            self.assertIn("metrics.json", res.output_artifacts)
            metrics = json.loads(res.output_artifacts["metrics.json"].decode("utf-8"))
            self.assertEqual(metrics["handler"], "scientific_center.chronological_holdout_eval")
            self.assertEqual(metrics["holdout_f1"], 1.0)

            # 3. Full W5-S3-A acyclic 3-step Receipt DAG verification (when jsonschema is installed, e.g. CI)
            if HAS_JSONSCHEMA:
                _, auth_pub = generate_ed25519_keypair()
                att_priv, att_pub = generate_ed25519_keypair()
                prov_priv, prov_pub = generate_ed25519_keypair()
                now_ts = res.finished_at
                tb = TrustBundle(
                    trust_bundle_version="tb-s3c-v1",
                    issued_at="2026-01-01T00:00:00Z",
                    expires_at="2030-01-01T00:00:00Z",
                    max_age_seconds=365 * 86400 * 5,
                    pinned_authorizer_pubkeys={"W5-AUTHORIZER-1": {"auth-k1": auth_pub}},
                    pinned_attestor_pubkeys={"W5-ATTESTOR-1": {"att-k1": att_pub}},
                    pinned_provenance_issuer_pubkeys={"W5-PROVENANCE-ISSUER-1": prov_pub},
                    revocation_snapshot_version="rev-s3c-001",
                    revocation_snapshot_observed_at="2026-01-01T00:00:00Z",
                )
                fake_hash = hashlib.sha256(b"s3c-e2e-anchor").hexdigest()
                telemetry = sign_execution_telemetry_envelope(
                    execution_id="EXEC-S3C-E2E-1",
                    experiment_id="EXP-S3C-E2E-1",
                    project_id="UNIVERSAL_AI_FACTORY",
                    executor_id="W5-EXECUTOR-1",
                    attestor_id="W5-ATTESTOR-1",
                    authorization_id="AUTH-S3C-E2E-1",
                    nonce="a1b2c3d4e5f60718293a4b5c6d7e8f90",
                    authorization_digest=fake_hash,
                    experiment_spec_digest=fake_hash,
                    protocol_digest=fake_hash,
                    tool_registry_digest=DEFAULT_TOOL_ALLOWLIST_REGISTRY.registry_digest,
                    execution_request_digest=fake_hash,
                    sandbox_policy_digest=fake_hash,
                    resource_policy_digest=fake_hash,
                    attestor_policy_digest=fake_hash,
                    input_digest=res.input_digest,
                    output_digest=res.output_digest,
                    termination_reason=res.termination_reason,
                    exit_status=res.exit_status,
                    execution_succeeded=res.execution_succeeded,
                    started_at=res.started_at,
                    finished_at=res.finished_at,
                    resource_usage={
                        "wall_seconds": res.wall_seconds,
                        "cpu_seconds": res.cpu_seconds,
                        "peak_memory_mb": 64.0,
                        "output_bytes": sum(len(b) for b in res.output_artifacts.values()),
                        "artifact_count": len(res.output_artifacts),
                    },
                    artifact_manifests=[dict(m) for m in res.artifact_manifests],
                    authorization_verification_result={
                        "verified": True,
                        "key_id": "auth-k1",
                        "trust_bundle_version": tb.trust_bundle_version,
                        "revocation_snapshot_version": tb.revocation_snapshot_version,
                        "checked_at": now_ts,
                    },
                    sandbox_capability_report=res.sandbox_capability_report,
                    key_id="att-k1",
                    attestor_private_key_seed_hex=att_priv,
                    verified_artifact_bundle=res.verified_artifact_bundle,
                )
                raw_prov = build_evidence_provenance_receipt(
                    project_id="UNIVERSAL_AI_FACTORY",
                    subject="EXP-S3C-E2E-1",
                    predicate="windows_sandbox_execution_completed",
                    executor_id="W5-EXECUTOR-1",
                    critic_id="W5-CRITIC-PENDING",
                    author_id="W5-PLANNER-1",
                    evidence_payload={
                        "execution_id": "EXEC-S3C-E2E-1",
                        "experiment_id": "EXP-S3C-E2E-1",
                        "project_id": "UNIVERSAL_AI_FACTORY",
                        "executor_id": "W5-EXECUTOR-1",
                        "attestor_id": "W5-ATTESTOR-1",
                        "input_digest": res.input_digest,
                        "output_digest": res.output_digest,
                        "execution_telemetry_envelope_sha256": jcs_sha256(telemetry),
                    },
                    issuer_agent_id="W5-PROVENANCE-ISSUER-1",
                    issuer_private_key_seed_hex=prov_priv,
                    issued_at=now_ts,
                )
                tool_entry = DEFAULT_TOOL_ALLOWLIST_REGISTRY.resolve_active_tool(
                    "scientific_center.chronological_holdout_eval"
                )
                exec_receipt = {
                    "contract": "factory.w5.execution-receipt",
                    "contract_version": 1,
                    "execution_id": "EXEC-S3C-E2E-1",
                    "experiment_id": "EXP-S3C-E2E-1",
                    "project_id": "UNIVERSAL_AI_FACTORY",
                    "executor_id": "W5-EXECUTOR-1",
                    "tool_identity": {
                        "tool_id": tool_entry.tool_id,
                        "version": tool_entry.version,
                        "code_revision": tool_entry.code_revision,
                    },
                    "input_digest": res.input_digest,
                    "output_digest": res.output_digest,
                    "environment_manifest": {
                        "os": "windows",
                        "runtime": "python-appcontainer-job-isolated",
                        "seed": 2026,
                        "sandbox_mode": "isolated_tempdir",
                    },
                    "started_at": res.started_at,
                    "finished_at": res.finished_at,
                    "exit_status": 0,
                    "evidence_provenance_receipt_sha256": hashlib.sha256(raw_prov.encode("utf-8")).hexdigest(),
                }
                dag_res = verify_execution_receipt_dag(
                    execution_receipt=exec_receipt,
                    raw_provenance_receipt=raw_prov,
                    telemetry_envelope=telemetry,
                    trust_bundle=tb,
                    reference_time=now_ts,
                    expected_project_id="UNIVERSAL_AI_FACTORY",
                    expected_experiment_id="EXP-S3C-E2E-1",
                    expected_executor_id="W5-EXECUTOR-1",
                    expected_attestor_id="W5-ATTESTOR-1",
                    expected_provenance_issuer_id="W5-PROVENANCE-ISSUER-1",
                    expected_experiment_spec_digest=fake_hash,
                    expected_protocol_digest=fake_hash,
                    expected_tool_registry_digest=DEFAULT_TOOL_ALLOWLIST_REGISTRY.registry_digest,
                    expected_authorization_digest=fake_hash,
                    expected_input_digest=SAMPLE_DATASET_FP,
                    expected_input_artifacts=SAMPLE_DATASET_FILES,
                    expected_output_artifacts=res.output_artifacts,
                )
                self.assertTrue(dag_res.execution_succeeded)
                self.assertFalse(dag_res.state_committed)


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None) -> unittest.TestSuite:
    """Load cross-platform fail-closed tests everywhere and OS-level Windows tests exclusively on Windows (0 skips)."""
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(TestW5S3CWindowsSandboxFailClosed))
    if IS_WINDOWS:
        suite.addTests(loader.loadTestsFromTestCase(TestW5S3CWindowsOSIsolation))
    return suite


if __name__ == "__main__":
    unittest.main()
