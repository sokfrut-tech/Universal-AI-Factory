"""OS-level acceptance & adversarial security test suite for W5-S3-B (Linux Sandbox Backend).

Directly verifies real Linux kernel-enforced controls from
docs/W5_S3_CONTROLLED_SANDBOX_EXECUTION_SPEC_2026-12-24.md (Section 6 & Section 9.3):
- S3-19 & S3-24: Descriptor-relative staging (`openat2(RESOLVE_BENEATH|RESOLVE_NO_SYMLINKS)` or
  per-component `openat(O_NOFOLLOW)`), rejecting root symlinks, intermediate directory symlinks,
  leaf symlinks, hardlinks (`st_nlink > 1`), FIFOs, dataset fingerprint mismatches, and byte quotas.
- S3-22: Fail-closed `SANDBOX_UNAVAILABLE` with ZERO silent fallback when `bwrap` is unavailable,
  misconfigured, or on a non-Linux host.
- S3-23: Real OS-level outbound network attempt blocked inside `CLONE_NEWNET` (not Python mock).
- S3-25: Real OS-level write attempts blocked outside `/sandbox/output` (to read-only bind-mounted
  `/sandbox/input`, `/sandbox`, `/tmp`, `/usr`, and host filesystem paths).
- S3-26: Wall-clock timeout triggers `TIMEOUT` and kills the ENTIRE process tree (parent + spawned
  grandchild verified dead via `/proc` scan).
- S3-27: Real OS-level `RLIMIT_AS` memory exhaustion, `RLIMIT_CPU` exhaustion, and `RLIMIT_FSIZE` /
  output quota enforcement terminate with `RESOURCE_LIMIT_EXCEEDED` and `execution_succeeded=False`.
- Output symlink escape rejected fail-closed by descriptor-relative output collector (`SUPERVISOR_ABORTED`).
- Host environment secrets (`AWS_SECRET_ACCESS_KEY`, `GITHUB_TOKEN`, `FACTORY_SIGNING_KEY`) stripped
  by `--clearenv`.
- End-to-end production allowlisted tool execution (`scientific_center.chronological_holdout_eval`)
  emitting a `VerifiedArtifactBundle` that passes full `W5-S3-A` acyclic 3-step Receipt DAG
  verification (`ExecutionReceipt v1 -> factory.evidence-provenance-receipt v2 -> ExecutionTelemetryEnvelope v2`).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "UPKB" / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from scientific_center import (  # noqa: E402
    DEFAULT_TOOL_ALLOWLIST_REGISTRY,
    EffectiveResourceLimits,
    LinuxSandboxBackend,
    PlatformResourcePolicy,
    TrustBundle,
    build_evidence_provenance_receipt,
    compute_canonical_dataset_manifest,
    generate_ed25519_keypair,
    jcs_sha256,
    probe_linux_sandbox_capabilities,
    sign_execution_telemetry_envelope,
    stage_dataset_descriptor_relative,
    verify_execution_receipt_dag,
)

IS_LINUX = sys.platform == "linux"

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
        max_wall_seconds=15.0,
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


def _find_proc_with_marker(marker: str) -> list[int]:
    """Scan Linux /proc/[pid]/cmdline to verify zero surviving grandchild processes after killpg."""
    matches: list[int] = []
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return matches
    marker_bytes = marker.encode("utf-8")
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == os.getpid():
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if marker_bytes in cmdline:
            matches.append(pid)
    return matches


class TestW5S3BLinuxSandboxFailClosed(unittest.TestCase):
    """Cross-platform S3-22 fail-closed and unallowlisted-handler checks (runs on Linux & Windows)."""

    def test_s3_22_unavailable_sandbox_fails_closed_with_zero_downgrade(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ds_dir = _write_sample_dataset(Path(tmpdir))
            backend = LinuxSandboxBackend(force_unavailable=True)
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

            # Missing / invalid bwrap binary path MUST also fail closed with SANDBOX_UNAVAILABLE
            missing_backend = LinuxSandboxBackend(bwrap_binary="/nonexistent/path/to/bwrap")
            res_missing = missing_backend.execute_allowlisted_tool(
                tool_id="scientific_center.chronological_holdout_eval",
                tool_parameters={"holdout_fraction": 0.25, "negative_control_mode": "shuffled_labels"},
                seed=42,
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(),
            )
            self.assertEqual(res_missing.termination_reason, "SANDBOX_UNAVAILABLE")
            self.assertFalse(res_missing.execution_succeeded)

            # Unsupported sandbox_mode ('container') on bwrap backend MUST also fail closed with SANDBOX_UNAVAILABLE
            res_container = LinuxSandboxBackend().execute_allowlisted_tool(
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
            backend = LinuxSandboxBackend()
            with self.assertRaises(PermissionError):
                backend.execute_allowlisted_tool(
                    tool_id="evil.arbitrary_shell",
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


@unittest.skipUnless(IS_LINUX, "Linux kernel namespace and openat2 OS-level tests run on Linux")
class TestW5S3BLinuxOSIsolation(unittest.TestCase):
    """Real Linux OS-enforced tests for S3-19, S3-22..S3-27 (MUST run with zero skips on Linux)."""

    def test_s3_22_live_linux_bwrap_capability_probe_passes(self) -> None:
        caps = probe_linux_sandbox_capabilities()
        self.assertTrue(
            caps.available,
            f"Real Linux bwrap sandbox MUST be available on Linux test host; reason={caps.reason!r}",
        )
        self.assertEqual(caps.backend_id, "linux-bwrap-v1")
        for ctrl in (
            "user_ns",
            "mount_ns",
            "ro_root_remount",
            "ro_dataset_bind_mount",
            "tmpfs_size_output_quota",
            "net_ns",
            "pid_ns",
            "rlimit_as",
            "pid_ns_tree_pid_limit",
            "pid_ns_aggregate_cpu_limit",
        ):
            self.assertIn(ctrl, caps.enforced_controls)
        # Disjoint enforced/unenforced controls & honest external_anti_rollback disclosure
        self.assertEqual(set(caps.enforced_controls) & set(caps.unenforced_controls), set())
        self.assertIn("external_anti_rollback", caps.unenforced_controls)

    def test_s3_19_s3_24_descriptor_relative_staging_blocks_symlinks_hardlinks_fifos_and_tamper(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            ds_dir = _write_sample_dataset(tmp)

            # 1. Valid dataset stages cleanly using openat2 or per-component openat+O_NOFOLLOW
            staged = stage_dataset_descriptor_relative(
                source_root=ds_dir,
                staging_dir=tmp / "staged_ok",
                max_input_bytes=1024 * 1024,
                max_single_file_bytes=512 * 1024,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
            )
            self.assertEqual(staged.dataset_fingerprint, SAMPLE_DATASET_FP)
            self.assertIn(
                staged.traversal_method,
                {"openat2_resolve_beneath_no_symlinks", "per_component_openat_nofollow"},
            )
            self.assertEqual(staged.file_count, 1)

            # 2. S3-19: Wrong expected_dataset_fingerprint MUST fail closed and wipe staging_dir
            with self.assertRaises(PermissionError):
                stage_dataset_descriptor_relative(
                    source_root=ds_dir,
                    staging_dir=tmp / "staged_bad_fp",
                    max_input_bytes=1024 * 1024,
                    max_single_file_bytes=512 * 1024,
                    expected_dataset_fingerprint="0" * 64,
                )
            self.assertFalse((tmp / "staged_bad_fp").exists())

            # 3. S3-24: Root directory is a symlink -> rejected
            root_link = tmp / "root_symlink"
            os.symlink(str(ds_dir), str(root_link))
            with self.assertRaises(PermissionError):
                stage_dataset_descriptor_relative(
                    source_root=root_link,
                    staging_dir=tmp / "staged_root_link",
                    max_input_bytes=1024 * 1024,
                    max_single_file_bytes=512 * 1024,
                )

            # 4. S3-24: Intermediate directory symlink -> rejected
            inter_dir = tmp / "ds_intermediate_symlink"
            inter_dir.mkdir()
            outside = tmp / "outside_dir"
            outside.mkdir()
            (outside / "secret.csv").write_bytes(b"ts,x,y\n1,0.5,1\n")
            os.symlink(str(outside), str(inter_dir / "linked_subdir"))
            with self.assertRaises(PermissionError):
                stage_dataset_descriptor_relative(
                    source_root=inter_dir,
                    staging_dir=tmp / "staged_inter",
                    max_input_bytes=1024 * 1024,
                    max_single_file_bytes=512 * 1024,
                )

            # 5. S3-24: Leaf file symlink -> rejected
            leaf_dir = tmp / "ds_leaf_symlink"
            (leaf_dir / "sub").mkdir(parents=True)
            os.symlink(str(outside / "secret.csv"), str(leaf_dir / "sub" / "evil.csv"))
            with self.assertRaises(PermissionError):
                stage_dataset_descriptor_relative(
                    source_root=leaf_dir,
                    staging_dir=tmp / "staged_leaf",
                    max_input_bytes=1024 * 1024,
                    max_single_file_bytes=512 * 1024,
                )

            # 6. S3-24: Hardlink (st_nlink > 1) -> rejected
            hl_dir = tmp / "ds_hardlink"
            hl_dir.mkdir()
            orig_file = tmp / "shared_target.csv"
            orig_file.write_bytes(b"ts,x,y\n1,0.1,0\n")
            os.link(str(orig_file), str(hl_dir / "hardlinked.csv"))
            with self.assertRaises(PermissionError):
                stage_dataset_descriptor_relative(
                    source_root=hl_dir,
                    staging_dir=tmp / "staged_hl",
                    max_input_bytes=1024 * 1024,
                    max_single_file_bytes=512 * 1024,
                )

            # 7. S3-24: FIFO (named pipe) -> rejected immediately without hanging!
            fifo_dir = tmp / "ds_fifo"
            fifo_dir.mkdir()
            os.mkfifo(str(fifo_dir / "pipe.csv"))
            with self.assertRaises(PermissionError):
                stage_dataset_descriptor_relative(
                    source_root=fifo_dir,
                    staging_dir=tmp / "staged_fifo",
                    max_input_bytes=1024 * 1024,
                    max_single_file_bytes=512 * 1024,
                )

            # 8. Input byte quota enforcement
            with self.assertRaises(PermissionError):
                stage_dataset_descriptor_relative(
                    source_root=ds_dir,
                    staging_dir=tmp / "staged_quota",
                    max_input_bytes=10,
                    max_single_file_bytes=512 * 1024,
                )

    def test_s3_23_outbound_network_blocked_by_linux_netns(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ds_dir = _write_sample_dataset(Path(tmpdir))
            backend = LinuxSandboxBackend()
            res = backend.run_conformance_probe(
                probe_id="probe_outbound_network",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(),
            )
            self.assertEqual(res.termination_reason, "COMPLETED", res.stderr)
            self.assertTrue(res.execution_succeeded)
            probe_data = json.loads(res.output_artifacts["probe.json"].decode("utf-8"))
            self.assertTrue(probe_data["network_blocked"], f"Expected CLONE_NEWNET to block TCP connect: {probe_data}")

    def test_s3_25_writes_outside_output_dir_and_to_ro_dataset_blocked_by_os(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            ds_dir = _write_sample_dataset(tmp)
            host_probe_file = tmp / "host_should_stay_absent.txt"
            backend = LinuxSandboxBackend()

            # 1. Read-only bind-mounted dataset MUST reject writes at kernel level
            res_ro = backend.run_conformance_probe(
                probe_id="probe_write_ro_dataset",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(),
            )
            self.assertEqual(res_ro.termination_reason, "COMPLETED", res_ro.stderr)
            ro_data = json.loads(res_ro.output_artifacts["probe.json"].decode("utf-8"))
            self.assertTrue(ro_data["ro_write_blocked"], f"Expected RO dataset write to be blocked: {ro_data}")

            # 2. Writes to /sandbox, /tmp, /usr, and host temp path MUST all be blocked
            res_out = backend.run_conformance_probe(
                probe_id="probe_write_outside_output",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(),
                probe_params={"host_probe_path": str(host_probe_file)},
            )
            self.assertEqual(res_out.termination_reason, "COMPLETED", res_out.stderr)
            out_data = json.loads(res_out.output_artifacts["probe.json"].decode("utf-8"))
            for target_name, outcome in out_data.items():
                self.assertTrue(outcome["blocked"], f"Write outside output_dir succeeded for {target_name}: {outcome}")
            self.assertFalse(host_probe_file.exists())

    def test_s3_26_wall_clock_timeout_kills_entire_process_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ds_dir = _write_sample_dataset(Path(tmpdir))
            marker = f"w5_s3b_tree_{uuid.uuid4().hex}"
            backend = LinuxSandboxBackend()
            res = backend.run_conformance_probe(
                probe_id="probe_timeout_process_tree",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(max_wall_seconds=1.5),
                probe_params={"marker": marker},
            )
            self.assertEqual(res.termination_reason, "TIMEOUT")
            self.assertNotEqual(res.exit_status, 0)
            self.assertFalse(res.execution_succeeded)
            self.assertIsNone(res.verified_artifact_bundle)
            # Kernel PID namespace + killpg(SIGKILL) MUST leave ZERO surviving grandchild processes!
            survivors = _find_proc_with_marker(marker)
            self.assertEqual(survivors, [], f"Orphaned grandchild process survived timeout kill: {survivors}")

    def test_s3_27_memory_cpu_and_output_quota_limits_enforced_by_os(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ds_dir = _write_sample_dataset(Path(tmpdir))
            backend = LinuxSandboxBackend()

            # 1. RLIMIT_AS memory exhaustion -> RESOURCE_LIMIT_EXCEEDED
            res_mem = backend.run_conformance_probe(
                probe_id="probe_memory_exhaustion",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(max_memory_mb=128, max_wall_seconds=10.0),
                probe_params={"allocate_mb": 256},
            )
            self.assertEqual(res_mem.termination_reason, "RESOURCE_LIMIT_EXCEEDED", res_mem.stderr)
            self.assertNotEqual(res_mem.exit_status, 0)
            self.assertFalse(res_mem.execution_succeeded)

            # 2. RLIMIT_CPU exhaustion -> RESOURCE_LIMIT_EXCEEDED
            res_cpu = backend.run_conformance_probe(
                probe_id="probe_cpu_exhaustion",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(max_cpu_seconds=1.0, max_wall_seconds=10.0),
            )
            self.assertEqual(res_cpu.termination_reason, "RESOURCE_LIMIT_EXCEEDED", res_cpu.stderr)
            self.assertNotEqual(res_cpu.exit_status, 0)
            self.assertFalse(res_cpu.execution_succeeded)

            # 3. Single-file RLIMIT_FSIZE -> RESOURCE_LIMIT_EXCEEDED
            tight_policy = PlatformResourcePolicy(
                max_single_file_bytes=64 * 1024,
                max_output_bytes=128 * 1024,
            )
            tight_backend = LinuxSandboxBackend(platform_policy=tight_policy)
            res_fsize = tight_backend.run_conformance_probe(
                probe_id="probe_output_quota_exceeded",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(max_output_bytes=128 * 1024),
                probe_params={"write_bytes": 512 * 1024},
            )
            self.assertEqual(res_fsize.termination_reason, "RESOURCE_LIMIT_EXCEEDED", res_fsize.stderr)
            self.assertNotEqual(res_fsize.exit_status, 0)
            self.assertFalse(res_fsize.execution_succeeded)

            # 4. P1-1 Runtime multi-file total disk quota via kernel tmpfs `--size` (each file < RLIMIT_FSIZE!)
            res_disk = tight_backend.run_conformance_probe(
                probe_id="probe_multi_file_disk_quota_exceeded",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(max_output_bytes=128 * 1024),
                probe_params={"file_count": 10, "per_file_bytes": 32768},
            )
            self.assertEqual(res_disk.termination_reason, "RESOURCE_LIMIT_EXCEEDED", res_disk.stderr)
            self.assertNotEqual(res_disk.exit_status, 0)
            self.assertFalse(res_disk.execution_succeeded)
            self.assertIn("No space left on device", res_disk.stderr)

            # 5. P1-1 Process-tree PID count limit (`max_processes`) kills entire tree & leaves 0 survivors!
            pid_marker = f"w5_s3b_pidlim_{uuid.uuid4().hex}"
            res_pids = backend.run_conformance_probe(
                probe_id="probe_pid_limit_exceeded",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(max_processes=2, max_wall_seconds=10.0),
                probe_params={"marker": pid_marker, "spawn_count": 4},
            )
            self.assertEqual(res_pids.termination_reason, "RESOURCE_LIMIT_EXCEEDED", res_pids.stderr)
            self.assertIn("process_tree_pid_limit_exceeded", res_pids.stderr)
            self.assertGreater(res_pids.peak_process_count, 2)
            self.assertFalse(res_pids.execution_succeeded)
            self.assertLess(res_pids.wall_seconds, 5.0)
            self.assertEqual(_find_proc_with_marker(pid_marker), [])

            # 6. P1-1 Aggregate process-tree CPU-time budget across 4 parallel workers (hits 1.2s aggregate
            #    BEFORE any single worker reaches per-process RLIMIT_CPU=2s or max_wall_seconds=10s!)
            cpu_marker = f"w5_s3b_aggcpu_{uuid.uuid4().hex}"
            res_agg_cpu = backend.run_conformance_probe(
                probe_id="probe_aggregate_cpu_exhaustion",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(max_cpu_seconds=1.2, max_wall_seconds=10.0, max_processes=8),
                probe_params={"marker": cpu_marker, "workers": 4},
            )
            self.assertEqual(res_agg_cpu.termination_reason, "RESOURCE_LIMIT_EXCEEDED", res_agg_cpu.stderr)
            self.assertIn("aggregate_process_tree_cpu_limit_exceeded", res_agg_cpu.stderr)
            self.assertGreater(res_agg_cpu.cpu_seconds, 1.2)
            self.assertLess(res_agg_cpu.wall_seconds, 5.0)
            self.assertFalse(res_agg_cpu.execution_succeeded)
            self.assertEqual(_find_proc_with_marker(cpu_marker), [])

    def test_output_symlink_escape_and_host_env_secret_stripping(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ds_dir = _write_sample_dataset(Path(tmpdir))
            backend = LinuxSandboxBackend()

            # 1. Symlink dropped inside /sandbox/output MUST be rejected by descriptor-relative collector
            res_link = backend.run_conformance_probe(
                probe_id="probe_output_symlink_escape",
                dataset_source_dir=ds_dir,
                expected_dataset_fingerprint=SAMPLE_DATASET_FP,
                effective_limits=_default_limits(),
            )
            self.assertEqual(res_link.termination_reason, "SUPERVISOR_ABORTED")
            self.assertFalse(res_link.execution_succeeded)
            self.assertIsNone(res_link.verified_artifact_bundle)

            # 2. Host secrets in os.environ MUST NEVER leak into the sandboxed worker (--clearenv)
            prev = os.environ.get("FACTORY_TEST_SECRET_TOKEN")
            os.environ["FACTORY_TEST_SECRET_TOKEN"] = "super-secret-value-do-not-leak"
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

    def test_end_to_end_allowlisted_tool_in_linux_sandbox_verifies_w5_s3a_receipt_dag(self) -> None:
        """Real allowlisted tool runs in bwrap Linux sandbox and produces a fully verified W5-S3-A Receipt DAG."""
        with tempfile.TemporaryDirectory() as tmpdir:
            ds_dir = _write_sample_dataset(Path(tmpdir))
            backend = LinuxSandboxBackend()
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

            # Plug directly into W5-S3-A acyclic 3-step Receipt DAG & verify!
            _, auth_pub = generate_ed25519_keypair()
            att_priv, att_pub = generate_ed25519_keypair()
            prov_priv, prov_pub = generate_ed25519_keypair()
            now_ts = res.finished_at
            tb = TrustBundle(
                trust_bundle_version="tb-s3b-v1",
                issued_at="2026-01-01T00:00:00Z",
                expires_at="2030-01-01T00:00:00Z",
                max_age_seconds=365 * 86400 * 5,
                pinned_authorizer_pubkeys={"W5-AUTHORIZER-1": {"auth-k1": auth_pub}},
                pinned_attestor_pubkeys={"W5-ATTESTOR-1": {"att-k1": att_pub}},
                pinned_provenance_issuer_pubkeys={"W5-PROVENANCE-ISSUER-1": prov_pub},
                revocation_snapshot_version="rev-s3b-001",
                revocation_snapshot_observed_at="2026-01-01T00:00:00Z",
            )
            fake_hash = hashlib.sha256(b"s3b-e2e-anchor").hexdigest()
            telemetry = sign_execution_telemetry_envelope(
                execution_id="EXEC-S3B-E2E-1",
                experiment_id="EXP-S3B-E2E-1",
                project_id="UNIVERSAL_AI_FACTORY",
                executor_id="W5-EXECUTOR-1",
                attestor_id="W5-ATTESTOR-1",
                authorization_id="AUTH-S3B-E2E-1",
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
                    "cpu_seconds": res.wall_seconds,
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
                subject="EXP-S3B-E2E-1",
                predicate="linux_sandbox_execution_completed",
                executor_id="W5-EXECUTOR-1",
                critic_id="W5-CRITIC-PENDING",
                author_id="W5-PLANNER-1",
                evidence_payload={
                    "execution_id": "EXEC-S3B-E2E-1",
                    "experiment_id": "EXP-S3B-E2E-1",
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
                "execution_id": "EXEC-S3B-E2E-1",
                "experiment_id": "EXP-S3B-E2E-1",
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
                    "os": "linux",
                    "runtime": "python-bwrap-isolated",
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
                expected_experiment_id="EXP-S3B-E2E-1",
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


if __name__ == "__main__":
    unittest.main()
