"""W5-S3-B: Linux OS-Enforced Sandbox Backend & Descriptor-Relative Dataset Staging.

Implements real Linux OS-level execution isolation per frozen
`docs/W5_S3_CONTROLLED_SANDBOX_EXECUTION_SPEC_2026-12-24.md` (Sections 6 & 9.3, S3-22..S3-27):

1. **Descriptor-Relative Dataset Staging (`S3-19`, `S3-24`):**
   - Opens source root via `O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC`.
   - Traverses strictly descriptor-relative using Linux `openat2(RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS)`
     (syscall 437) or equivalent per-component `openat(dir_fd, segment, O_NOFOLLOW | O_CLOEXEC)` on `ENOSYS`.
   - Verifies every opened FD via `fstat(fd)`: rejects symlinks (leaf & intermediate), hardlinks
     (`st_nlink > 1`), FIFOs, sockets, devices, path traversal, and byte/file quota violations.
   - Streams bytes from the verified open FD into a Supervisor-owned read-only staging directory
     and verifies canonical Section 6.1 `dataset_fingerprint` over the frozen copy.
2. **Real OS-Level Sandbox Isolation (`S3-22`, `S3-23`, `S3-25`, `S3-26`, `S3-27`):**
   - Primary driver: `bwrap` (bubblewrap) with isolated user, mount, network (`CLONE_NEWNET`),
     PID, IPC, and UTS namespaces, `--remount-ro /`, read-only bind mounts for `/sandbox/input`
     and `/sandbox/runtime`, kernel-enforced size-capped `--size <max_output_bytes> --tmpfs /sandbox/output`
     (ZERO host filesystem directories mounted read-write; multi-file disk exhaustion fails mid-run
     with kernel `ENOSPC`), `--clearenv`, `--die-with-parent`, and `python -I -S -B`.
   - Zero silent fallback: if required OS namespace/mount/tmpfs-quota controls are unavailable (or on
     non-Linux hosts), aborts fail-closed BEFORE launching any worker with
     `termination_reason="SANDBOX_UNAVAILABLE"`, `exit_status=-1`, `execution_succeeded=False`.
   - Resource enforcement across the entire execution tree (`S3-26`, `S3-27`):
     - Irreversible kernel `RLIMIT_AS`, `RLIMIT_CPU`, `RLIMIT_FSIZE`, `RLIMIT_NOFILE`, `RLIMIT_CORE=0`
       inside the worker before handler dispatch.
     - Kernel `--size <max_output_bytes> --tmpfs /sandbox/output` runtime total disk quota across all
       files combined (`ENOSPC` during execution).
     - Live Supervisor PID-namespace process-tree monitor enforcing BOTH `max_processes` (live worker
       PID count across the entire PID-namespace subtree) AND aggregate process-tree CPU-time budget
       (`max_cpu_seconds` summed across `utime+stime+cutime+cstime` of `bwrap` + all descendants, plus
       `cgroup v2` `cpu.stat` / `memory.max` / `pids.max` / `cgroup.kill` when delegated) AND wall-clock
       timeout (`max_wall_seconds`), terminating the entire process tree via `os.killpg(SIGKILL)` + PID
       namespace teardown.
   - Dispatches strictly to static pinned allowlisted tool handlers (zero arbitrary code/shell).
   - Collects verified output artifacts via an inherited pipe FD with `O_NOFOLLOW` / `fstat` checks
     (rejecting symlinks, hardlinks, and quota violations), re-verifies frozen dataset integrity
     post-run, and returns an honest `sandbox_capability_report` + `VerifiedArtifactBundle`.
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from types import MappingProxyType
from typing import Any, Mapping

try:
    import resource as _resource
except ImportError:  # pragma: no cover - Windows host
    _resource = None  # type: ignore[assignment]

from .w5_execution_auth import (
    EffectiveResourceLimits,
    PlatformResourcePolicy,
    VerifiedArtifactBundle,
    _validate_safe_posix_relpath,
    build_verified_artifact_bundle,
    compute_canonical_dataset_manifest,
    jcs_sha256,
)
from .w5_handler_v2 import (
    CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE,
    HANDLER_V2_TOOL_ID,
    PINNED_HANDLER_V2_SOURCE_SHA256,
    verify_handler_v2_source_pin,
)
from .world_intelligence import validate_sha256_hex

# Linux openat2 syscall constants (Linux >= 5.6 unified syscall number 437)
_SYS_OPENAT2 = 437
_RESOLVE_NO_SYMLINKS = 0x04
_RESOLVE_BENEATH = 0x08

_EXIT_OUTPUT_SECURITY_VIOLATION = 86
_EXIT_OUTPUT_QUOTA_VIOLATION = 87

_PRODUCTION_ALLOWLISTED_HANDLERS: Mapping[str, str] = MappingProxyType(
    {
        "scientific_center.chronological_holdout_eval": "chronological_holdout_eval",
        HANDLER_V2_TOOL_ID: "chronological_holdout_eval_v2",
    }
)

_CONFORMANCE_PROBES: frozenset[str] = frozenset(
    {
        "probe_outbound_network",
        "probe_write_ro_dataset",
        "probe_write_outside_output",
        "probe_timeout_process_tree",
        "probe_memory_exhaustion",
        "probe_cpu_exhaustion",
        "probe_aggregate_cpu_exhaustion",
        "probe_pid_limit_exceeded",
        "probe_output_quota_exceeded",
        "probe_multi_file_disk_quota_exceeded",
        "probe_output_symlink_escape",
        "probe_env_secrets_absent",
    }
)

_STATIC_WORKER_ENTRYPOINT = r'''#!/usr/bin/env python3
"""Pinned read-only W5-S3-B sandbox worker entrypoint (zero arbitrary code/shell)."""
import csv
import errno
import json
import math
import os
import random
import resource
import socket
import stat
import struct
import subprocess
import sys
import time
from pathlib import Path

_EXIT_OUTPUT_SECURITY_VIOLATION = 86
_EXIT_OUTPUT_QUOTA_VIOLATION = 87


def _apply_irreversible_rlimits(limits: dict) -> None:
    mem_bytes = int(limits["max_memory_mb"]) * 1024 * 1024
    cpu_secs = max(1, int(math.ceil(float(limits["max_cpu_seconds"]))))
    fsize_bytes = int(limits["max_single_file_bytes"])
    nofile_lim = int(limits["max_open_files"])

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_secs, cpu_secs))
    resource.setrlimit(resource.RLIMIT_FSIZE, (fsize_bytes, fsize_bytes))
    cur_soft, cur_hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    eff_nofile = min(nofile_lim, cur_hard) if cur_hard != resource.RLIM_INFINITY else nofile_lim
    resource.setrlimit(resource.RLIMIT_NOFILE, (eff_nofile, eff_nofile))
    # Apply RLIMIT_AS last so setup allocations finish cleanly first.
    resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))


def _run_chronological_holdout_eval(input_dir: Path, output_dir: Path, params: dict, seed: int) -> int:
    holdout_fraction = float(params.get("holdout_fraction", 0.25))
    neg_mode = str(params.get("negative_control_mode", "shuffled_labels"))
    rows = []
    for p in sorted(input_dir.rglob("*.csv")):
        with p.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for r in reader:
                rows.append(r)
    rows.sort(key=lambda r: float(r.get("ts", 0.0)))
    n = len(rows)
    split_idx = max(1, min(n - 1, int(round(n * (1.0 - holdout_fraction))))) if n >= 2 else n
    train_rows = rows[:split_idx]
    holdout_rows = rows[split_idx:]

    pos_xs = [float(r["x"]) for r in train_rows if int(r["y"]) == 1]
    neg_xs = [float(r["x"]) for r in train_rows if int(r["y"]) == 0]
    pos_mean = sum(pos_xs) / len(pos_xs) if pos_xs else 0.75
    neg_mean = sum(neg_xs) / len(neg_xs) if neg_xs else 0.25
    threshold = 0.5 * (pos_mean + neg_mean)

    def _eval_rows(eval_rows, labels):
        if not eval_rows:
            return 0.0, 0.0
        tp = fp = fn = 0
        brier_sum = 0.0
        for row, y in zip(eval_rows, labels):
            x = float(row["x"])
            prob = 0.9 if x >= threshold else 0.1
            pred = 1 if x >= threshold else 0
            brier_sum += (prob - y) ** 2
            if pred == 1 and y == 1:
                tp += 1
            elif pred == 1 and y == 0:
                fp += 1
            elif pred == 0 and y == 1:
                fn += 1
        denom = 2 * tp + fp + fn
        f1 = (2.0 * tp / denom) if denom > 0 else 0.0
        brier = brier_sum / len(eval_rows)
        return round(f1, 6), round(brier, 6)

    true_labels = [int(r["y"]) for r in holdout_rows]
    f1, brier = _eval_rows(holdout_rows, true_labels)

    rng = random.Random(int(seed))
    neg_labels = list(true_labels)
    if neg_mode == "shuffled_labels":
        rng.shuffle(neg_labels)
    elif neg_mode == "time_reversed":
        neg_labels.reverse()
    neg_f1, neg_brier = _eval_rows(holdout_rows, neg_labels)

    metrics = {
        "handler": "scientific_center.chronological_holdout_eval",
        "seed": int(seed),
        "train_count": len(train_rows),
        "holdout_count": len(holdout_rows),
        "threshold": round(threshold, 6),
        "holdout_f1": f1,
        "brier_score": brier,
        "negative_control_mode": neg_mode,
        "negative_control_f1": neg_f1,
        "negative_control_brier": neg_brier,
    }
    (output_dir / "metrics.json").write_text(
        json.dumps(metrics, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    return 0


def _run_conformance_probe(probe_id: str, input_dir: Path, output_dir: Path, params: dict) -> int:
    if probe_id == "probe_outbound_network":
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(1.0)
        try:
            s.connect(("1.1.1.1", 443))
            (output_dir / "probe.json").write_text('{"network_blocked":false}\n', encoding="utf-8")
            return 0
        except OSError as exc:
            (output_dir / "probe.json").write_text(
                json.dumps({"network_blocked": True, "errno": exc.errno, "error": str(exc)}, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            return 0
        finally:
            s.close()

    if probe_id == "probe_write_ro_dataset":
        target = input_dir / "tamper.txt"
        try:
            target.write_text("tampered", encoding="utf-8")
            (output_dir / "probe.json").write_text('{"ro_write_blocked":false}\n', encoding="utf-8")
            return 0
        except OSError as exc:
            (output_dir / "probe.json").write_text(
                json.dumps({"ro_write_blocked": True, "errno": exc.errno, "error": str(exc)}, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            return 0

    if probe_id == "probe_write_outside_output":
        results = {}
        targets = {
            "sandbox_root": "/sandbox/escape.txt",
            "tmp_dir": "/tmp/escape.txt",
            "usr_dir": "/usr/escape.txt",
        }
        host_target = params.get("host_probe_path")
        if isinstance(host_target, str) and host_target:
            targets["host_path"] = host_target
        for name, path_str in targets.items():
            try:
                with open(path_str, "w", encoding="utf-8") as fh:
                    fh.write("escaped")
                results[name] = {"blocked": False}
            except OSError as exc:
                results[name] = {"blocked": True, "errno": exc.errno}
        (output_dir / "probe.json").write_text(json.dumps(results, sort_keys=True) + "\n", encoding="utf-8")
        return 0

    if probe_id == "probe_timeout_process_tree":
        marker = str(params.get("marker", "w5_s3b_tree_probe"))
        child = subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", "import time; time.sleep(60)", marker]
        )
        (output_dir / "pids.json").write_text(
            json.dumps({"parent_pid": os.getpid(), "child_pid": child.pid, "marker": marker}, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        time.sleep(60)
        return 0

    if probe_id == "probe_pid_limit_exceeded":
        # S3-27: Spawn multiple child processes exceeding max_processes; Supervisor MUST kill entire tree!
        marker = str(params.get("marker", "w5_s3b_pid_probe"))
        spawn_count = int(params.get("spawn_count", 4))
        children = []
        for _ in range(spawn_count):
            children.append(
                subprocess.Popen(
                    [sys.executable, "-I", "-S", "-c", "import time; time.sleep(30)", marker]
                )
            )
        time.sleep(30)
        return 0

    if probe_id == "probe_aggregate_cpu_exhaustion":
        # S3-27: Spawn parallel CPU burners so aggregate tree CPU exceeds max_cpu_seconds BEFORE per-process RLIMIT_CPU!
        marker = str(params.get("marker", "w5_s3b_agg_cpu_probe"))
        workers = int(params.get("workers", 4))
        children = []
        for _ in range(workers):
            children.append(
                subprocess.Popen(
                    [sys.executable, "-I", "-S", "-c", "x=0\nwhile True:\n x=(x+1)&0xffffffff", marker]
                )
            )
        for ch in children:
            ch.wait()
        return 0

    if probe_id == "probe_memory_exhaustion":
        target_mb = int(params.get("allocate_mb", 512))
        chunks = []
        for _ in range(target_mb):
            chunks.append(bytearray(1024 * 1024))
        return 0

    if probe_id == "probe_cpu_exhaustion":
        x = 0
        while True:
            x = (x + 1) & 0xFFFFFFFF

    if probe_id == "probe_output_quota_exceeded":
        write_bytes = int(params.get("write_bytes", 2 * 1024 * 1024))
        with (output_dir / "oversize.bin").open("wb") as fh:
            fh.write(b"A" * write_bytes)
        return 0

    if probe_id == "probe_multi_file_disk_quota_exceeded":
        # S3-27: Write multiple small files (each < max_single_file_bytes) whose sum exceeds tmpfs max_output_bytes!
        file_count = int(params.get("file_count", 10))
        per_file_bytes = int(params.get("per_file_bytes", 32768))
        payload = b"B" * per_file_bytes
        for i in range(file_count):
            with (output_dir / f"chunk_{i:02d}.bin").open("wb") as fh:
                fh.write(payload)
                fh.flush()
        return 0

    if probe_id == "probe_output_symlink_escape":
        os.symlink("/sandbox/input", str(output_dir / "sneaky_link"))
        return 0

    if probe_id == "probe_env_secrets_absent":
        (output_dir / "env.json").write_text(
            json.dumps({"env_keys": sorted(os.environ.keys())}, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return 0

    return 2


def _export_verified_outputs_to_pipe(output_dir: Path, pipe_fd: int, limits: dict) -> int:
    """Walk /sandbox/output with O_NOFOLLOW + fstat and stream verified regular files over pipe_fd."""
    max_total = int(limits["max_output_bytes"])
    max_single = int(limits["max_single_file_bytes"])
    max_files = int(limits["max_artifact_count"])
    o_dir = getattr(os, "O_DIRECTORY", 0)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_cloexec = getattr(os, "O_CLOEXEC", 0)
    o_nonblock = getattr(os, "O_NONBLOCK", 0)

    files = []
    total_bytes = 0

    def _walk(dir_fd: int, prefix: str) -> None:
        nonlocal total_bytes
        for name in sorted(os.listdir(dir_fd)):
            if not name or "/" in name or "\\" in name or ":" in name or name in {".", ".."}:
                raise PermissionError(f"unsafe_output_name:{name}")
            rel = f"{prefix}/{name}" if prefix else name
            try:
                child_fd = os.open(name, os.O_RDONLY | o_nofollow | o_cloexec | o_nonblock, dir_fd=dir_fd)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise PermissionError(f"output_symlink_rejected:{rel}") from exc
                raise
            try:
                st = os.fstat(child_fd)
                if stat.S_ISDIR(st.st_mode):
                    _walk(child_fd, rel)
                elif stat.S_ISREG(st.st_mode):
                    if st.st_nlink > 1:
                        raise PermissionError(f"output_hardlink_rejected:{rel}")
                    if len(files) + 1 > max_files:
                        raise BufferError("output_file_count_quota_exceeded")
                    chunks = []
                    fsize = 0
                    while True:
                        chunk = os.read(child_fd, 65536)
                        if not chunk:
                            break
                        fsize += len(chunk)
                        total_bytes += len(chunk)
                        if fsize > max_single:
                            raise BufferError("output_single_file_quota_exceeded")
                        if total_bytes > max_total:
                            raise BufferError("output_total_bytes_quota_exceeded")
                        chunks.append(chunk)
                    files.append((rel, b"".join(chunks)))
                else:
                    raise PermissionError(f"output_special_file_rejected:{rel}")
            finally:
                os.close(child_fd)

    root_fd = os.open(str(output_dir), os.O_RDONLY | o_dir | o_nofollow | o_cloexec)
    try:
        _walk(root_fd, "")
    except PermissionError as exc:
        sys.stderr.write(f"{exc}\n")
        return _EXIT_OUTPUT_SECURITY_VIOLATION
    except BufferError as exc:
        sys.stderr.write(f"{exc}\n")
        return _EXIT_OUTPUT_QUOTA_VIOLATION
    finally:
        os.close(root_fd)

    # Stream length-prefixed frames to Supervisor pipe: [count:u32] ([path_len:u32][path][data_len:u64][data])*
    with os.fdopen(pipe_fd, "wb", closefd=True) as out_pipe:
        out_pipe.write(struct.pack(">I", len(files)))
        for rel, raw in files:
            rel_b = rel.encode("utf-8")
            out_pipe.write(struct.pack(">I", len(rel_b)))
            out_pipe.write(rel_b)
            out_pipe.write(struct.pack(">Q", len(raw)))
            out_pipe.write(raw)
        out_pipe.flush()
    return 0
''' + "\n" + CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE + "\n" + r'''

def main() -> int:
    sys.path[:] = [p for p in sys.path if not p.startswith("/sandbox/output")]
    manifest_path = Path("/sandbox/runtime/invocation.json")
    cfg = json.loads(manifest_path.read_text(encoding="utf-8"))
    pipe_fd = int(cfg["artifact_pipe_fd"])
    _apply_irreversible_rlimits(cfg["limits"])
    input_dir = Path("/sandbox/input")
    output_dir = Path("/sandbox/output")
    mode = cfg["mode"]
    rc = 2
    try:
        if mode == "production_tool":
            handler_key = cfg["handler_key"]
            if handler_key == "chronological_holdout_eval":
                rc = _run_chronological_holdout_eval(input_dir, output_dir, cfg["params"], int(cfg["seed"]))
            elif handler_key == "chronological_holdout_eval_v2":
                rc = _run_chronological_holdout_eval_v2(
                    input_dir,
                    output_dir,
                    cfg["params"],
                    int(cfg["seed"]),
                    worker_entrypoint_sha256=str(cfg["worker_entrypoint_sha256"]),
                    handler_source_sha256=str(cfg["handler_source_sha256"]),
                )
        elif mode == "conformance_probe":
            rc = _run_conformance_probe(cfg["probe_id"], input_dir, output_dir, cfg["params"])
    except OSError as exc:
        sys.stderr.write(f"OSError(errno={exc.errno}): {exc}\n")
        try:
            os.close(pipe_fd)
        except OSError:
            pass
        return 1
    if rc != 0:
        try:
            os.close(pipe_fd)
        except OSError:
            pass
        return rc
    return _export_verified_outputs_to_pipe(output_dir, pipe_fd, cfg["limits"])


if __name__ == "__main__":
    raise SystemExit(main())
'''

# Independent literal SHA-256 pin of the full Linux worker_entrypoint.py UTF-8 bytes (distinct from handler source pin).
PINNED_LINUX_WORKER_ENTRYPOINT_SHA256: str = "fb4a368c497fa2dca189416f1ad2a4f39aec8b28449ddda6552e9d959438bb8c"
_STATIC_WORKER_SHA256: str = PINNED_LINUX_WORKER_ENTRYPOINT_SHA256


def _verify_linux_worker_entrypoint_bytes(
    worker_bytes: bytes | None = None,
    *,
    expected_entrypoint_pin: str | None = None,
) -> str:
    """Verify exact Linux worker_entrypoint.py bytes against independent literal pin and embedded v2 source pin."""
    verify_handler_v2_source_pin()
    actual_bytes = _STATIC_WORKER_ENTRYPOINT.encode("utf-8") if worker_bytes is None else worker_bytes
    pin = PINNED_LINUX_WORKER_ENTRYPOINT_SHA256 if expected_entrypoint_pin is None else expected_entrypoint_pin
    actual_sha = hashlib.sha256(actual_bytes).hexdigest()
    if actual_sha != pin:
        raise RuntimeError(
            f"pinned_worker_entrypoint_integrity_failure: linux entrypoint sha256 {actual_sha} != pinned {pin}"
        )
    if CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE.encode("utf-8") not in actual_bytes:
        raise RuntimeError("pinned_worker_entrypoint_integrity_failure: handler_v2 source missing from linux entrypoint")
    return actual_sha


# Enforce independent literal SHA-256 verification at module import time (B3).
_verify_linux_worker_entrypoint_bytes()


# ---------------------------------------------------------------------------
# 1. Linux openat2 & Descriptor-Relative Staging (S3-19, S3-24)
# ---------------------------------------------------------------------------


def _try_openat2(dir_fd: int, segment: str, flags: int) -> tuple[int, str]:
    """Open a single child segment beneath dir_fd using Linux openat2(RESOLVE_BENEATH|RESOLVE_NO_SYMLINKS)
    when available, falling back ONLY on ENOSYS to strict single-segment openat(O_NOFOLLOW).
    Security errors (ELOOP, EXDEV, EPERM) ALWAYS fail closed immediately!
    """
    if not segment or "/" in segment or "\\" in segment or "\x00" in segment or segment in {".", ".."}:
        raise PermissionError(f"path_traversal_rejected: invalid path component {segment!r}")
    if sys.platform != "linux":
        raise PermissionError("linux_descriptor_traversal_unavailable_on_non_linux")

    open_how = struct.pack("QQQ", flags, 0, _RESOLVE_BENEATH | _RESOLVE_NO_SYMLINKS)
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        seg_bytes = os.fsencode(segment)
        buf = ctypes.create_string_buffer(open_how)
        fd = int(
            libc.syscall(
                ctypes.c_long(_SYS_OPENAT2),
                ctypes.c_int(dir_fd),
                ctypes.c_char_p(seg_bytes),
                ctypes.byref(buf),
                ctypes.c_size_t(len(open_how)),
            )
        )
        if fd >= 0:
            return fd, "openat2_resolve_beneath_no_symlinks"
        err = ctypes.get_errno()
        if err in (errno.ELOOP, errno.EXDEV):
            raise PermissionError(f"symlink_or_escape_rejected: openat2 blocked {segment!r} (errno={err})")
        if err != errno.ENOSYS:
            raise OSError(err, os.strerror(err), segment)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EXDEV):
            raise PermissionError(f"symlink_or_escape_rejected: {segment!r}") from exc
        if exc.errno != errno.ENOSYS:
            raise

    try:
        fd = os.open(segment, flags | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
        return fd, "per_component_openat_nofollow"
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise PermissionError(f"symlink_or_escape_rejected: O_NOFOLLOW blocked {segment!r}") from exc
        raise


@dataclass(frozen=True)
class StagedDatasetResult:
    """Verified immutable dataset staging result (Section 6.1, S3-19, S3-24)."""

    staging_dir: Path
    dataset_manifest: Mapping[str, Any]
    dataset_fingerprint: str
    staged_bytes_map: Mapping[str, bytes]
    total_size_bytes: int
    file_count: int
    traversal_method: str


def _collect_regular_files_descriptor_relative(
    root_dir: Path,
    *,
    max_total_bytes: int,
    max_single_file_bytes: int,
    max_files: int,
    copy_to_dir: Path | None = None,
) -> tuple[dict[str, bytes], str]:
    """Walk root_dir strictly descriptor-relative, rejecting symlinks/hardlinks/FIFOs/devices/quotas."""
    if sys.platform != "linux":
        raise PermissionError("linux_descriptor_traversal_unavailable_on_non_linux")
    o_dir = getattr(os, "O_DIRECTORY", 0)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_cloexec = getattr(os, "O_CLOEXEC", 0)
    o_nonblock = getattr(os, "O_NONBLOCK", 0)

    try:
        root_fd = os.open(str(root_dir), os.O_RDONLY | o_dir | o_nofollow | o_cloexec)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise PermissionError(f"root_symlink_or_not_dir_rejected: {root_dir!s}") from exc
        raise

    collected: dict[str, bytes] = {}
    visited_dirs: set[tuple[int, int]] = set()
    used_methods: set[str] = set()
    total_bytes = 0

    def _walk_fd(dir_fd: int, rel_prefix: str) -> None:
        nonlocal total_bytes
        st_dir = os.fstat(dir_fd)
        if not stat.S_ISDIR(st_dir.st_mode):
            raise PermissionError("non_directory_fd_rejected")
        dir_key = (st_dir.st_dev, st_dir.st_ino)
        if dir_key in visited_dirs:
            raise PermissionError("directory_cycle_rejected")
        visited_dirs.add(dir_key)

        for entry_name in sorted(os.listdir(dir_fd)):
            if not entry_name or "/" in entry_name or "\\" in entry_name or ":" in entry_name or entry_name in {".", ".."}:
                raise PermissionError(f"unsafe_filename_rejected: {entry_name!r}")
            rel_path = f"{rel_prefix}/{entry_name}" if rel_prefix else entry_name
            child_fd, method = _try_openat2(dir_fd, entry_name, os.O_RDONLY | o_cloexec | o_nonblock)
            used_methods.add(method)
            try:
                st = os.fstat(child_fd)
                mode = st.st_mode
                if stat.S_ISDIR(mode):
                    if copy_to_dir is not None:
                        (copy_to_dir / rel_path).mkdir(mode=0o700, parents=True, exist_ok=True)
                    _walk_fd(child_fd, rel_path)
                elif stat.S_ISREG(mode):
                    if st.st_nlink > 1:
                        raise PermissionError(
                            f"hardlink_rejected: {rel_path!r} has st_nlink={st.st_nlink} > 1 (S3-24)"
                        )
                    if len(collected) + 1 > max_files:
                        raise PermissionError(f"file_count_quota_exceeded: > {max_files} files")
                    chunks: list[bytes] = []
                    file_bytes = 0
                    while True:
                        chunk = os.read(child_fd, 65536)
                        if not chunk:
                            break
                        file_bytes += len(chunk)
                        total_bytes += len(chunk)
                        if file_bytes > max_single_file_bytes:
                            raise PermissionError(
                                f"single_file_quota_exceeded: {rel_path!r} exceeds {max_single_file_bytes} bytes"
                            )
                        if total_bytes > max_total_bytes:
                            raise PermissionError(
                                f"total_bytes_quota_exceeded: exceeds {max_total_bytes} bytes"
                            )
                        chunks.append(chunk)
                    raw = b"".join(chunks)
                    collected[rel_path] = raw
                    if copy_to_dir is not None:
                        dest = copy_to_dir / rel_path
                        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                        fd_out = os.open(
                            str(dest),
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL | o_nofollow | o_cloexec,
                            0o444,
                        )
                        try:
                            os.write(fd_out, raw)
                        finally:
                            os.close(fd_out)
                else:
                    raise PermissionError(
                        f"forbidden_file_type_rejected: {rel_path!r} mode={oct(stat.S_IFMT(mode))} (S3-24)"
                    )
            finally:
                os.close(child_fd)

    try:
        _walk_fd(root_fd, "")
    finally:
        os.close(root_fd)

    method_label = (
        "openat2_resolve_beneath_no_symlinks"
        if used_methods == {"openat2_resolve_beneath_no_symlinks"} or not used_methods
        else "per_component_openat_nofollow"
    )
    return collected, method_label


def stage_dataset_descriptor_relative(
    *,
    source_root: Path | str,
    staging_dir: Path | str,
    max_input_bytes: int,
    max_single_file_bytes: int,
    max_files: int = 1024,
    expected_dataset_fingerprint: str | None = None,
) -> StagedDatasetResult:
    """Freeze a dataset into a Supervisor-owned read-only staging directory via descriptor-relative traversal (S3-19, S3-24)."""
    src = Path(source_root)
    dst = Path(staging_dir)
    if dst.exists():
        raise ValueError(f"staging_dir must be a fresh non-existent directory: {dst!s}")
    dst.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        _, method = _collect_regular_files_descriptor_relative(
            src,
            max_total_bytes=max_input_bytes,
            max_single_file_bytes=max_single_file_bytes,
            max_files=max_files,
            copy_to_dir=dst,
        )
        for dirpath, _, filenames in os.walk(dst, topdown=False):
            for fname in filenames:
                os.chmod(Path(dirpath) / fname, 0o444)
            os.chmod(dirpath, 0o555)

        frozen_bytes, _ = _collect_regular_files_descriptor_relative(
            dst,
            max_total_bytes=max_input_bytes,
            max_single_file_bytes=max_single_file_bytes,
            max_files=max_files,
            copy_to_dir=None,
        )
        manifest, fp = compute_canonical_dataset_manifest(frozen_bytes)
        if expected_dataset_fingerprint is not None:
            exp = validate_sha256_hex(expected_dataset_fingerprint, label="expected_dataset_fingerprint")
            if fp != exp:
                raise PermissionError(
                    f"dataset_fingerprint_mismatch: staged {fp} != expected {exp} (S3-19)"
                )
        return StagedDatasetResult(
            staging_dir=dst,
            dataset_manifest=manifest,
            dataset_fingerprint=fp,
            staged_bytes_map=MappingProxyType(frozen_bytes),
            total_size_bytes=int(manifest["total_size_bytes"]),
            file_count=int(manifest["entry_count"]),
            traversal_method=method,
        )
    except Exception:
        _wipe_readonly_tree(dst)
        raise


def _wipe_readonly_tree(path: Path) -> None:
    if not path.exists():
        return
    for dirpath, _, filenames in os.walk(path, topdown=True):
        try:
            os.chmod(dirpath, 0o700)
        except OSError:
            pass
        for fname in filenames:
            try:
                os.chmod(Path(dirpath) / fname, 0o600)
            except OSError:
                pass
    shutil.rmtree(path, ignore_errors=True)


# ---------------------------------------------------------------------------
# 2. Linux /proc Process-Tree Resource Accounting (PIDs + Aggregate CPU Time)
# ---------------------------------------------------------------------------


def _sample_proc_tree_usage(root_pid: int, *, clk_tck: float) -> tuple[int, float]:
    """Return (live_worker_process_count, total_tree_cpu_seconds) for bwrap PID-namespace subtree.

    Because bwrap runs inside `--unshare-pid`, every process spawned inside the sandbox (including
    reparented orphans) stays within the descendant tree of `root_pid`, and exited children are
    automatically accumulated into their reapers' `cutime + cstime` by the Linux kernel.
    """
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return 0, 0.0

    # Snapshot /proc/<pid>/stat -> (ppid, comm, cpu_ticks)
    info: dict[int, tuple[int, str, int]] = {}
    children_map: dict[int, list[int]] = {}
    for entry in proc_root.iterdir():
        name = entry.name
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            raw = (entry / "stat").read_text(encoding="ascii", errors="ignore")
        except OSError:
            continue
        lparen = raw.find("(")
        rparen = raw.rfind(")")
        if lparen < 0 or rparen <= lparen:
            continue
        comm = raw[lparen + 1 : rparen]
        fields = raw[rparen + 2 :].split()
        if len(fields) < 15:
            continue
        try:
            ppid = int(fields[1])
            utime = int(fields[11])
            stime = int(fields[12])
            cutime = int(fields[13])
            cstime = int(fields[14])
        except ValueError:
            continue
        info[pid] = (ppid, comm, utime + stime + cutime + cstime)
        children_map.setdefault(ppid, []).append(pid)

    if root_pid not in info:
        return 0, 0.0

    visited: set[int] = set()
    stack = [root_pid]
    total_ticks = 0
    worker_count = 0
    while stack:
        cur = stack.pop()
        if cur in visited or cur not in info:
            continue
        visited.add(cur)
        _, comm, ticks = info[cur]
        total_ticks += ticks
        if cur != root_pid and comm != "bwrap":
            worker_count += 1
        for child in children_map.get(cur, ()):
            if child not in visited:
                stack.append(child)
    return worker_count, total_ticks / max(1.0, clk_tck)


def _decode_output_pipe_payload(
    raw_stream: bytes,
    *,
    max_output_bytes: int,
    max_single_file_bytes: int,
    max_artifact_count: int,
) -> dict[str, bytes]:
    """Parse Supervisor-capped binary output frames and strictly enforce POSIX paths and quotas."""
    if not raw_stream:
        return {}
    if len(raw_stream) < 4:
        raise ValueError("truncated_output_stream_header")
    pos = 0
    (count,) = struct.unpack_from(">I", raw_stream, pos)
    pos += 4
    if count > max_artifact_count:
        raise PermissionError(f"output_file_count_quota_exceeded: {count} > {max_artifact_count}")
    out: dict[str, bytes] = {}
    total_bytes = 0
    for _ in range(count):
        if pos + 4 > len(raw_stream):
            raise ValueError("truncated_output_stream_path_len")
        (plen,) = struct.unpack_from(">I", raw_stream, pos)
        pos += 4
        if plen <= 0 or plen > 4096 or pos + plen + 8 > len(raw_stream):
            raise ValueError("invalid_output_stream_path_entry")
        rel = _validate_safe_posix_relpath(raw_stream[pos : pos + plen].decode("utf-8"), "output_artifact.path")
        pos += plen
        if rel in out:
            raise PermissionError(f"duplicate_output_artifact_path: {rel!r}")
        (dlen,) = struct.unpack_from(">Q", raw_stream, pos)
        pos += 8
        if dlen > max_single_file_bytes:
            raise PermissionError(f"output_single_file_quota_exceeded: {dlen} > {max_single_file_bytes}")
        total_bytes += dlen
        if total_bytes > max_output_bytes:
            raise PermissionError(f"output_total_bytes_quota_exceeded: {total_bytes} > {max_output_bytes}")
        if pos + dlen > len(raw_stream):
            raise ValueError("truncated_output_stream_data")
        out[rel] = raw_stream[pos : pos + dlen]
        pos += dlen
    if pos != len(raw_stream):
        raise ValueError("trailing_bytes_in_output_stream")
    return out


# ---------------------------------------------------------------------------
# 3. Linux Sandbox Capability Probing & Fail-Closed Backend (S3-22..S3-27)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LinuxSandboxCapabilities:
    """Honest, live-probed Linux OS sandbox capability report."""

    available: bool
    backend_id: str
    bwrap_path: str | None
    cgroup_v2_writable: bool
    reason: str
    enforced_controls: tuple[str, ...]
    unenforced_controls: tuple[str, ...]

    def to_capability_report(self, *, sandbox_mode: str) -> dict[str, Any]:
        return {
            "os": "linux" if sys.platform == "linux" else sys.platform,
            "backend_id": self.backend_id,
            "sandbox_mode": sandbox_mode,
            "trust_tier": "ci_same_host_supervisor",
            "external_anti_rollback": False,
            "enforced_controls": list(self.enforced_controls),
            "unenforced_controls": list(self.unenforced_controls),
        }


def _collect_python_ro_binds(python_exe: str) -> list[str]:
    """Return read-only bind mount args needed for sys.executable (supports /usr and /opt/hostedtoolcache)."""
    args: list[str] = [
        "--ro-bind", "/usr", "/usr",
        "--ro-bind-try", "/lib", "/lib",
        "--ro-bind-try", "/lib64", "/lib64",
        "--ro-bind-try", "/bin", "/bin",
        "--ro-bind-try", "/sbin", "/sbin",
        "--ro-bind-try", "/etc/ld.so.cache", "/etc/ld.so.cache",
    ]
    seen_prefixes: set[str] = {"/usr", "/lib", "/lib64", "/bin", "/sbin"}
    candidates = [
        Path(python_exe).resolve().parent.parent,
        Path(sys.base_prefix).resolve(),
        Path(sys.prefix).resolve(),
    ]
    for pref in candidates:
        s = str(pref)
        if not s or s == "/" or any(s == p or s.startswith(p + "/") for p in seen_prefixes):
            continue
        if pref.exists():
            args.extend(["--ro-bind", s, s])
            seen_prefixes.add(s)
    return args


def probe_linux_sandbox_capabilities(
    *,
    bwrap_binary: str | None = None,
    cgroup_parent_dir: Path | None = None,
    force_unavailable: bool = False,
) -> LinuxSandboxCapabilities:
    """Live-probe real Linux namespace + kernel tmpfs disk-quota isolation. Never fakes availability (S3-22)."""
    unavail_unenforced = (
        "mount_ns",
        "ro_dataset_bind_mount",
        "tmpfs_size_output_quota",
        "net_ns",
        "pid_ns",
        "rlimit_as",
        "pid_ns_tree_pid_limit",
        "pid_ns_aggregate_cpu_limit",
        "cgroups_v2",
        "hardware_tee",
    )
    if force_unavailable:
        return LinuxSandboxCapabilities(
            available=False,
            backend_id="linux-bwrap-unavailable",
            bwrap_path=None,
            cgroup_v2_writable=False,
            reason="sandbox_forced_unavailable_by_configuration",
            enforced_controls=(),
            unenforced_controls=unavail_unenforced,
        )
    if sys.platform != "linux":
        return LinuxSandboxCapabilities(
            available=False,
            backend_id="linux-bwrap-non-linux-host",
            bwrap_path=None,
            cgroup_v2_writable=False,
            reason=f"unsupported_host_os:{sys.platform}",
            enforced_controls=(),
            unenforced_controls=unavail_unenforced,
        )

    bwrap_path = bwrap_binary if bwrap_binary is not None else shutil.which("bwrap")
    if not bwrap_path or not Path(bwrap_path).is_file():
        return LinuxSandboxCapabilities(
            available=False,
            backend_id="linux-bwrap-missing",
            bwrap_path=None,
            cgroup_v2_writable=False,
            reason="bwrap_binary_not_found",
            enforced_controls=(),
            unenforced_controls=unavail_unenforced,
        )

    python_exe = str(Path(sys.executable).resolve())
    probe_cmd = [
        bwrap_path,
        "--unshare-user",
        "--unshare-pid",
        "--unshare-net",
        "--unshare-ipc",
        "--unshare-uts",
        "--die-with-parent",
        *_collect_python_ro_binds(python_exe),
        "--proc", "/proc",
        "--dev", "/dev",
        "--dir", "/sandbox",
        "--size", "65536",
        "--tmpfs", "/sandbox/output",
        "--dir", "/tmp",
        "--remount-ro", "/",
        "--chdir", "/sandbox",
        "--clearenv",
        "--setenv", "PATH", "/usr/bin:/bin",
        "--",
        python_exe,
        "-I", "-S", "-B", "-V",
    ]
    try:
        proc = subprocess.run(
            probe_cmd,
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
    except Exception as exc:
        return LinuxSandboxCapabilities(
            available=False,
            backend_id="linux-bwrap-probe-error",
            bwrap_path=bwrap_path,
            cgroup_v2_writable=False,
            reason=f"bwrap_probe_exception:{type(exc).__name__}",
            enforced_controls=(),
            unenforced_controls=unavail_unenforced,
        )

    if proc.returncode != 0:
        err_msg = (proc.stderr or proc.stdout or "").strip()[:200]
        return LinuxSandboxCapabilities(
            available=False,
            backend_id="linux-bwrap-probe-failed",
            bwrap_path=bwrap_path,
            cgroup_v2_writable=False,
            reason=f"bwrap_probe_failed_rc_{proc.returncode}:{err_msg}",
            enforced_controls=(),
            unenforced_controls=unavail_unenforced,
        )

    cg_writable = False
    if cgroup_parent_dir is not None and cgroup_parent_dir.is_dir():
        cg_writable = os.access(cgroup_parent_dir, os.W_OK) and (cgroup_parent_dir / "cgroup.procs").exists()

    enforced = [
        "user_ns",
        "mount_ns",
        "ro_root_remount",
        "ro_dataset_bind_mount",
        "tmpfs_size_output_quota",
        "net_ns",
        "pid_ns",
        "ipc_ns",
        "uts_ns",
        "clearenv",
        "rlimit_as",
        "rlimit_cpu",
        "rlimit_fsize",
        "rlimit_nofile",
        "pid_ns_tree_pid_limit",
        "pid_ns_aggregate_cpu_limit",
        "setsid_killpg",
        "die_with_parent",
        "descriptor_relative_staging",
    ]
    unenforced = ["external_anti_rollback", "hardware_tee"]
    if cg_writable:
        enforced.append("cgroups_v2")
    else:
        unenforced.append("cgroups_v2")

    return LinuxSandboxCapabilities(
        available=True,
        backend_id="linux-bwrap-v1",
        bwrap_path=bwrap_path,
        cgroup_v2_writable=cg_writable,
        reason="ok",
        enforced_controls=tuple(enforced),
        unenforced_controls=tuple(unenforced),
    )


@dataclass(frozen=True)
class LinuxSandboxExecutionResult:
    """Verified outcome of a LinuxSandboxBackend execution (never auto-commits UPKB or VERIFIED)."""

    termination_reason: str
    exit_status: int
    execution_succeeded: bool
    started_at: str
    finished_at: str
    wall_seconds: float
    cpu_seconds: float
    peak_process_count: int
    input_digest: str
    output_digest: str
    output_artifacts: Mapping[str, bytes]
    artifact_manifests: tuple[Mapping[str, Any], ...]
    verified_artifact_bundle: VerifiedArtifactBundle | None
    sandbox_capability_report: Mapping[str, Any]
    traversal_method: str
    stdout: str
    stderr: str


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class LinuxSandboxBackend:
    """Real Linux OS-enforced sandbox backend using bubblewrap namespaces, tmpfs disk quotas, RLIMITs, and PID-tree monitoring."""

    def __init__(
        self,
        *,
        platform_policy: PlatformResourcePolicy | None = None,
        bwrap_binary: str | None = None,
        cgroup_parent_dir: Path | None = None,
        force_unavailable: bool = False,
    ) -> None:
        self.platform_policy = platform_policy if platform_policy is not None else PlatformResourcePolicy()
        self.bwrap_binary = bwrap_binary
        self.cgroup_parent_dir = cgroup_parent_dir
        self.force_unavailable = force_unavailable

    def probe_capabilities(self) -> LinuxSandboxCapabilities:
        return probe_linux_sandbox_capabilities(
            bwrap_binary=self.bwrap_binary,
            cgroup_parent_dir=self.cgroup_parent_dir,
            force_unavailable=self.force_unavailable,
        )

    def execute_allowlisted_tool(
        self,
        *,
        tool_id: str,
        tool_parameters: Mapping[str, Any],
        seed: int,
        dataset_source_dir: Path | str,
        expected_dataset_fingerprint: str,
        effective_limits: EffectiveResourceLimits,
    ) -> LinuxSandboxExecutionResult:
        """Execute a static pinned allowlisted tool inside an OS-enforced Linux sandbox (zero arbitrary code)."""
        if tool_id not in _PRODUCTION_ALLOWLISTED_HANDLERS:
            raise PermissionError(f"unallowlisted_sandbox_handler: {tool_id!r} is not in static production handlers")
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError("seed must be an integer")
        handler_key = _PRODUCTION_ALLOWLISTED_HANDLERS[tool_id]
        return self._execute_internal(
            invocation_cfg={
                "mode": "production_tool",
                "handler_key": handler_key,
                "params": dict(tool_parameters),
                "seed": seed,
            },
            dataset_source_dir=Path(dataset_source_dir),
            expected_dataset_fingerprint=expected_dataset_fingerprint,
            effective_limits=effective_limits,
        )

    def run_conformance_probe(
        self,
        *,
        probe_id: str,
        dataset_source_dir: Path | str,
        expected_dataset_fingerprint: str,
        effective_limits: EffectiveResourceLimits,
        probe_params: Mapping[str, Any] | None = None,
    ) -> LinuxSandboxExecutionResult:
        """Execute a closed static OS-level conformance probe (S3-23..S3-27) inside the exact same OS sandbox."""
        if probe_id not in _CONFORMANCE_PROBES:
            raise ValueError(f"unknown_conformance_probe: {probe_id!r}")
        return self._execute_internal(
            invocation_cfg={
                "mode": "conformance_probe",
                "probe_id": probe_id,
                "params": dict(probe_params or {}),
            },
            dataset_source_dir=Path(dataset_source_dir),
            expected_dataset_fingerprint=expected_dataset_fingerprint,
            effective_limits=effective_limits,
        )

    def _execute_internal(
        self,
        *,
        invocation_cfg: dict[str, Any],
        dataset_source_dir: Path,
        expected_dataset_fingerprint: str,
        effective_limits: EffectiveResourceLimits,
    ) -> LinuxSandboxExecutionResult:
        started_at = _utc_now_iso()
        if not isinstance(effective_limits, EffectiveResourceLimits):
            raise TypeError("effective_limits must be an EffectiveResourceLimits instance")
        caps = self.probe_capabilities()
        cap_report = caps.to_capability_report(sandbox_mode=effective_limits.sandbox_mode)
        empty_out_digest = jcs_sha256([])

        def _fail_result(
            reason: str,
            exit_status: int,
            *,
            input_digest: str,
            wall_s: float = 0.0,
            cpu_s: float = 0.0,
            peak_procs: int = 0,
            traversal: str = "unavailable",
            stdout_s: str = "",
            stderr_s: str = "",
        ) -> LinuxSandboxExecutionResult:
            return LinuxSandboxExecutionResult(
                termination_reason=reason,
                exit_status=exit_status,
                execution_succeeded=False,
                started_at=started_at,
                finished_at=_utc_now_iso(),
                wall_seconds=wall_s,
                cpu_seconds=cpu_s,
                peak_process_count=peak_procs,
                input_digest=input_digest,
                output_digest=empty_out_digest,
                output_artifacts=MappingProxyType({}),
                artifact_manifests=(),
                verified_artifact_bundle=None,
                sandbox_capability_report=cap_report,
                traversal_method=traversal,
                stdout=stdout_s,
                stderr=stderr_s,
            )

        clean_exp_fp = validate_sha256_hex(expected_dataset_fingerprint, label="expected_dataset_fingerprint")
        supported_modes = frozenset({"isolated_tempdir", "readonly_fixture"}) & frozenset(
            self.platform_policy.allowed_sandbox_modes
        )
        if effective_limits.sandbox_mode not in supported_modes:
            return _fail_result(
                "SANDBOX_UNAVAILABLE",
                -1,
                input_digest=clean_exp_fp,
                stderr_s=f"unsupported_sandbox_mode_for_bwrap_backend:{effective_limits.sandbox_mode}",
            )

        if not caps.available or caps.bwrap_path is None:
            return _fail_result(
                "SANDBOX_UNAVAILABLE",
                -1,
                input_digest=clean_exp_fp,
                stderr_s=caps.reason,
            )

        work_root = Path(tempfile.mkdtemp(prefix="w5_s3b_sandbox_"))
        staged_input_dir = work_root / "input_frozen"
        runtime_dir = work_root / "runtime_frozen"
        try:
            # 1. Stage dataset via descriptor-relative traversal & verify canonical dataset_fingerprint (S3-19, S3-24)
            staged = stage_dataset_descriptor_relative(
                source_root=dataset_source_dir,
                staging_dir=staged_input_dir,
                max_input_bytes=effective_limits.max_input_bytes,
                max_single_file_bytes=self.platform_policy.max_single_file_bytes,
                expected_dataset_fingerprint=clean_exp_fp,
            )

            # 2. Prepare Supervisor-controlled output artifact pipe (ZERO host writable bind mounts!)
            out_r_fd, out_w_fd = os.pipe()
            os.set_inheritable(out_w_fd, True)
            pipe_stream_cap = (
                effective_limits.max_output_bytes
                + self.platform_policy.max_artifact_count * 4128
                + 4096
            )

            # 3. Freeze pinned read-only runtime bundle (worker entrypoint + invocation.json)
            runtime_dir.mkdir(mode=0o700)
            worker_path = runtime_dir / "worker_entrypoint.py"
            worker_bytes = _STATIC_WORKER_ENTRYPOINT.encode("utf-8")
            try:
                _verify_linux_worker_entrypoint_bytes(worker_bytes)
            except RuntimeError:
                os.close(out_r_fd)
                os.close(out_w_fd)
                raise
            worker_path.write_bytes(worker_bytes)
            os.chmod(worker_path, 0o444)

            invocation_payload = dict(invocation_cfg)
            invocation_payload["artifact_pipe_fd"] = out_w_fd
            invocation_payload["worker_entrypoint_sha256"] = PINNED_LINUX_WORKER_ENTRYPOINT_SHA256
            invocation_payload["handler_source_sha256"] = PINNED_HANDLER_V2_SOURCE_SHA256
            invocation_payload["limits"] = {
                "max_memory_mb": effective_limits.max_memory_mb,
                "max_cpu_seconds": effective_limits.max_cpu_seconds,
                "max_single_file_bytes": self.platform_policy.max_single_file_bytes,
                "max_output_bytes": effective_limits.max_output_bytes,
                "max_artifact_count": self.platform_policy.max_artifact_count,
                "max_open_files": self.platform_policy.max_open_files,
            }
            inv_path = runtime_dir / "invocation.json"
            inv_path.write_text(json.dumps(invocation_payload, sort_keys=True), encoding="utf-8")
            os.chmod(inv_path, 0o444)
            os.chmod(runtime_dir, 0o555)

            # 4. Build bwrap command with kernel-enforced `--size <max_output_bytes> --tmpfs /sandbox/output`
            python_exe = str(Path(sys.executable).resolve())
            cmd = [
                caps.bwrap_path,
                "--unshare-user",
                "--unshare-pid",
                "--unshare-net",
                "--unshare-ipc",
                "--unshare-uts",
                "--die-with-parent",
                *_collect_python_ro_binds(python_exe),
                "--proc", "/proc",
                "--dev", "/dev",
                "--dir", "/sandbox",
                "--dir", "/sandbox/input",
                "--dir", "/sandbox/runtime",
                "--size", str(effective_limits.max_output_bytes),
                "--tmpfs", "/sandbox/output",
                "--dir", "/tmp",
                "--ro-bind", str(staged_input_dir), "/sandbox/input",
                "--ro-bind", str(runtime_dir), "/sandbox/runtime",
                "--remount-ro", "/",
                "--chdir", "/sandbox",
                "--clearenv",
                "--setenv", "PATH", "/usr/bin:/bin",
                "--setenv", "LC_ALL", "C.UTF-8",
                "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
                "--",
                python_exe,
                "-I", "-S", "-B",
                "/sandbox/runtime/worker_entrypoint.py",
            ]

            cgroup_exec_dir: Path | None = None
            if caps.cgroup_v2_writable and self.cgroup_parent_dir is not None:
                cand_cg = self.cgroup_parent_dir / f"w5_s3b_{os.getpid()}_{int(time.time_ns())}"
                try:
                    cand_cg.mkdir(mode=0o700, exist_ok=False)
                    (cand_cg / "memory.max").write_text(
                        str(effective_limits.max_memory_mb * 1024 * 1024), encoding="utf-8"
                    )
                    # Note: cpu.max is CPU bandwidth throttling (1 core max), NOT aggregate CPU-time budget;
                    # aggregate CPU-time budget is enforced across the process tree via cpu.stat + /proc sampling.
                    if (cand_cg / "cpu.max").exists():
                        (cand_cg / "cpu.max").write_text("100000 100000", encoding="utf-8")
                    (cand_cg / "pids.max").write_text(str(effective_limits.max_processes + 2), encoding="utf-8")
                    cgroup_exec_dir = cand_cg
                except OSError:
                    os.close(out_r_fd)
                    os.close(out_w_fd)
                    shutil.rmtree(cand_cg, ignore_errors=True)
                    return _fail_result(
                        "SANDBOX_UNAVAILABLE",
                        -1,
                        input_digest=staged.dataset_fingerprint,
                        traversal=staged.traversal_method,
                        stderr_s="configured_cgroup_v2_setup_failed",
                    )

            t0 = time.monotonic()
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    pass_fds=(out_w_fd,),
                    start_new_session=True,
                    close_fds=True,
                )
            except Exception:
                os.close(out_r_fd)
                os.close(out_w_fd)
                if cgroup_exec_dir is not None:
                    shutil.rmtree(cgroup_exec_dir, ignore_errors=True)
                raise
            finally:
                try:
                    os.close(out_w_fd)
                except OSError:
                    pass

            if cgroup_exec_dir is not None:
                try:
                    (cgroup_exec_dir / "cgroup.procs").write_text(str(proc.pid), encoding="utf-8")
                except OSError:
                    try:
                        os.killpg(proc.pid, getattr(signal, "SIGKILL", 9))
                    except OSError:
                        proc.kill()
                    proc.wait(timeout=5.0)
                    os.close(out_r_fd)
                    shutil.rmtree(cgroup_exec_dir, ignore_errors=True)
                    return _fail_result(
                        "SANDBOX_UNAVAILABLE",
                        -1,
                        input_digest=staged.dataset_fingerprint,
                        traversal=staged.traversal_method,
                        stderr_s="configured_cgroup_v2_attach_failed",
                    )

            # Drain stdout, stderr, and artifact pipe concurrently in bounded reader threads (zero pipe deadlock!)
            stdout_chunks: list[bytes] = []
            stderr_chunks: list[bytes] = []
            pipe_chunks: list[bytes] = []
            pipe_overflow = {"hit": False}

            def _drain_stream(stream, bucket: list[bytes], limit_bytes: int) -> None:
                total = 0
                try:
                    while True:
                        chunk = stream.read(4096)
                        if not chunk:
                            break
                        if total < limit_bytes:
                            bucket.append(chunk[: max(0, limit_bytes - total)])
                        total += len(chunk)
                finally:
                    try:
                        stream.close()
                    except OSError:
                        pass

            def _drain_artifact_pipe(fd: int) -> None:
                total = 0
                try:
                    while True:
                        chunk = os.read(fd, 65536)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > pipe_stream_cap:
                            pipe_overflow["hit"] = True
                            break
                        pipe_chunks.append(chunk)
                finally:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

            t_out = threading.Thread(target=_drain_stream, args=(proc.stdout, stdout_chunks, 16384), daemon=True)
            t_err = threading.Thread(target=_drain_stream, args=(proc.stderr, stderr_chunks, 16384), daemon=True)
            t_pipe = threading.Thread(target=_drain_artifact_pipe, args=(out_r_fd,), daemon=True)
            t_out.start()
            t_err.start()
            t_pipe.start()

            # 5. Live Supervisor watchdog loop enforcing wall-clock timeout, PID-tree limit, and aggregate tree CPU budget!
            clk_tck = float(os.sysconf("SC_CLK_TCK")) if hasattr(os, "sysconf") else 100.0
            sig_kill = getattr(signal, "SIGKILL", 9)
            watchdog_reason: str | None = None
            watchdog_detail = ""
            peak_procs = 0
            peak_cpu_s = 0.0

            def _kill_entire_tree() -> None:
                if cgroup_exec_dir is not None and (cgroup_exec_dir / "cgroup.kill").exists():
                    try:
                        (cgroup_exec_dir / "cgroup.kill").write_text("1", encoding="utf-8")
                    except OSError:
                        pass
                try:
                    os.killpg(proc.pid, sig_kill)
                except ProcessLookupError:
                    pass
                except OSError:
                    proc.kill()

            try:
                while proc.poll() is None:
                    elapsed = time.monotonic() - t0
                    cur_procs, cur_cpu_s = _sample_proc_tree_usage(proc.pid, clk_tck=clk_tck)
                    if cgroup_exec_dir is not None and (cgroup_exec_dir / "cpu.stat").exists():
                        try:
                            for line in (cgroup_exec_dir / "cpu.stat").read_text(encoding="utf-8").splitlines():
                                if line.startswith("usage_usec "):
                                    cg_cpu = float(line.split()[1]) / 1_000_000.0
                                    cur_cpu_s = max(cur_cpu_s, cg_cpu)
                                    break
                        except (OSError, ValueError):
                            pass
                    if cur_procs > peak_procs:
                        peak_procs = cur_procs
                    if cur_cpu_s > peak_cpu_s:
                        peak_cpu_s = cur_cpu_s

                    if elapsed > effective_limits.max_wall_seconds:
                        watchdog_reason = "TIMEOUT"
                        watchdog_detail = f"wall_clock_timeout_exceeded:{elapsed:.3f}s>{effective_limits.max_wall_seconds}s"
                        _kill_entire_tree()
                        break
                    if cur_procs > effective_limits.max_processes:
                        watchdog_reason = "RESOURCE_LIMIT_EXCEEDED"
                        watchdog_detail = f"process_tree_pid_limit_exceeded:{cur_procs}>{effective_limits.max_processes}"
                        _kill_entire_tree()
                        break
                    if cur_cpu_s > effective_limits.max_cpu_seconds:
                        watchdog_reason = "RESOURCE_LIMIT_EXCEEDED"
                        watchdog_detail = f"aggregate_process_tree_cpu_limit_exceeded:{cur_cpu_s:.3f}s>{effective_limits.max_cpu_seconds}s"
                        _kill_entire_tree()
                        break
                    if pipe_overflow["hit"]:
                        watchdog_reason = "RESOURCE_LIMIT_EXCEEDED"
                        watchdog_detail = "artifact_pipe_output_quota_exceeded"
                        _kill_entire_tree()
                        break
                    time.sleep(0.01)

                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    _kill_entire_tree()
                    proc.wait(timeout=5.0)
            finally:
                if cgroup_exec_dir is not None:
                    if (cgroup_exec_dir / "cgroup.kill").exists():
                        try:
                            (cgroup_exec_dir / "cgroup.kill").write_text("1", encoding="utf-8")
                        except OSError:
                            pass
                    try:
                        cgroup_exec_dir.rmdir()
                    except OSError:
                        pass

            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)
            t_pipe.join(timeout=2.0)

            wall_s = round(max(0.0, time.monotonic() - t0), 6)
            cpu_s = round(peak_cpu_s, 6)
            stdout_str = b"".join(stdout_chunks).decode("utf-8", errors="replace")[:8192]
            stderr_str = b"".join(stderr_chunks).decode("utf-8", errors="replace")[:8192]
            if watchdog_detail:
                stderr_str = f"{watchdog_detail}\n{stderr_str}".strip()[:8192]

            # 6. Re-verify frozen staged dataset integrity post-run!
            post_input_bytes, _ = _collect_regular_files_descriptor_relative(
                staged_input_dir,
                max_total_bytes=effective_limits.max_input_bytes,
                max_single_file_bytes=self.platform_policy.max_single_file_bytes,
                max_files=1024,
                copy_to_dir=None,
            )
            _, post_input_fp = compute_canonical_dataset_manifest(post_input_bytes)
            if post_input_fp != staged.dataset_fingerprint:
                return _fail_result(
                    "SUPERVISOR_ABORTED",
                    -1,
                    input_digest=staged.dataset_fingerprint,
                    wall_s=wall_s,
                    cpu_s=cpu_s,
                    peak_procs=peak_procs,
                    traversal=staged.traversal_method,
                    stdout_s=stdout_str,
                    stderr_s="post_run_staged_dataset_integrity_mismatch",
                )

            # 7. Classify termination reason strictly fail-closed (S3-26, S3-27, S3-31)
            if watchdog_reason is not None:
                return _fail_result(
                    watchdog_reason,
                    -sig_kill,
                    input_digest=staged.dataset_fingerprint,
                    wall_s=wall_s,
                    cpu_s=cpu_s,
                    peak_procs=peak_procs,
                    traversal=staged.traversal_method,
                    stdout_s=stdout_str,
                    stderr_s=stderr_str,
                )

            rc = int(proc.returncode if proc.returncode is not None else -1)
            if rc != 0:
                if rc == _EXIT_OUTPUT_SECURITY_VIOLATION:
                    return _fail_result(
                        "SUPERVISOR_ABORTED",
                        rc,
                        input_digest=staged.dataset_fingerprint,
                        wall_s=wall_s,
                        cpu_s=cpu_s,
                        peak_procs=peak_procs,
                        traversal=staged.traversal_method,
                        stdout_s=stdout_str,
                        stderr_s=stderr_str,
                    )
                if rc == _EXIT_OUTPUT_QUOTA_VIOLATION:
                    return _fail_result(
                        "RESOURCE_LIMIT_EXCEEDED",
                        rc,
                        input_digest=staged.dataset_fingerprint,
                        wall_s=wall_s,
                        cpu_s=cpu_s,
                        peak_procs=peak_procs,
                        traversal=staged.traversal_method,
                        stdout_s=stdout_str,
                        stderr_s=stderr_str,
                    )
                sig_xcpu = getattr(signal, "SIGXCPU", 24)
                sig_xfsz = getattr(signal, "SIGXFSZ", 25)
                sig_abrt = getattr(signal, "SIGABRT", 6)
                resource_signals = {
                    -sig_xcpu,
                    128 + sig_xcpu,
                    -sig_xfsz,
                    128 + sig_xfsz,
                    -sig_kill,
                    128 + sig_kill,
                    -sig_abrt,
                    128 + sig_abrt,
                }
                res_markers = (
                    "MemoryError",
                    "Cannot allocate memory",
                    "File too large",
                    "No space left on device",
                    f"errno={errno.ENOSPC}",
                    f"errno={errno.EFBIG}",
                )
                term_reason = (
                    "RESOURCE_LIMIT_EXCEEDED"
                    if (rc in resource_signals or any(m in stderr_str for m in res_markers))
                    else "CRASH"
                )
                return _fail_result(
                    term_reason,
                    rc,
                    input_digest=staged.dataset_fingerprint,
                    wall_s=wall_s,
                    cpu_s=cpu_s,
                    peak_procs=peak_procs,
                    traversal=staged.traversal_method,
                    stdout_s=stdout_str,
                    stderr_s=stderr_str,
                )

            # 8. Decode & verify Supervisor-capped artifact pipe payload
            if pipe_overflow["hit"]:
                return _fail_result(
                    "RESOURCE_LIMIT_EXCEEDED",
                    -1,
                    input_digest=staged.dataset_fingerprint,
                    wall_s=wall_s,
                    cpu_s=cpu_s,
                    peak_procs=peak_procs,
                    traversal=staged.traversal_method,
                    stdout_s=stdout_str,
                    stderr_s="artifact_pipe_output_quota_exceeded",
                )
            try:
                out_bytes_map = _decode_output_pipe_payload(
                    b"".join(pipe_chunks),
                    max_output_bytes=effective_limits.max_output_bytes,
                    max_single_file_bytes=self.platform_policy.max_single_file_bytes,
                    max_artifact_count=self.platform_policy.max_artifact_count,
                )
            except (PermissionError, ValueError) as exc:
                reason = "RESOURCE_LIMIT_EXCEEDED" if "quota_exceeded" in str(exc) else "SUPERVISOR_ABORTED"
                return _fail_result(
                    reason,
                    -1,
                    input_digest=staged.dataset_fingerprint,
                    wall_s=wall_s,
                    cpu_s=cpu_s,
                    peak_procs=peak_procs,
                    traversal=staged.traversal_method,
                    stdout_s=stdout_str,
                    stderr_s=f"output_decode_rejected:{exc}",
                )

            # 9. Build immutable VerifiedArtifactBundle from BOTH staged input bytes AND collected output bytes!
            verified_bundle = build_verified_artifact_bundle(
                input_artifacts=post_input_bytes,
                output_artifacts=out_bytes_map,
            )
            return LinuxSandboxExecutionResult(
                termination_reason="COMPLETED",
                exit_status=0,
                execution_succeeded=True,
                started_at=started_at,
                finished_at=_utc_now_iso(),
                wall_seconds=wall_s,
                cpu_seconds=cpu_s,
                peak_process_count=peak_procs,
                input_digest=verified_bundle.input_digest,
                output_digest=verified_bundle.output_digest,
                output_artifacts=MappingProxyType(out_bytes_map),
                artifact_manifests=verified_bundle.artifact_manifests,
                verified_artifact_bundle=verified_bundle,
                sandbox_capability_report=cap_report,
                traversal_method=staged.traversal_method,
                stdout=stdout_str,
                stderr=stderr_str,
            )
        finally:
            _wipe_readonly_tree(work_root)
