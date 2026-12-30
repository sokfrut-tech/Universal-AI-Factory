"""W5-S3-C: Windows OS-Enforced Sandbox Backend (AppContainer + Win32 Job Object + Handle-Based Staging).

Implements real Windows OS-level execution isolation per frozen
`docs/W5_S3_CONTROLLED_SANDBOX_EXECUTION_SPEC_2026-12-24.md` (Sections 6 & 9.3, S3-22..S3-27):

1. **Handle-Based Dataset Staging & Reparse-Point / Hardlink Defense (`S3-19`, `S3-24`):**
   - Opens every directory and file via Win32 `CreateFileW` with `FILE_FLAG_OPEN_REPARSE_POINT |
     FILE_FLAG_BACKUP_SEMANTICS`, preventing Windows from silently traversing symlinks or NTFS junctions.
   - Verifies every opened handle via `GetFileInformationByHandle` and `GetFileType`:
     rejects `FILE_ATTRIBUTE_REPARSE_POINT` (symlinks, NTFS directory junctions, mount points),
     NTFS hardlinks (`nNumberOfLinks > 1`), non-disk handles (pipes/devices), and byte/file quotas.
   - Streams bytes directly from the verified Win32 handle (`ReadFile`) into a Supervisor-owned
     staging directory, locks down read-only attributes + NTFS read-only ACLs (`RX` only for the
     execution's AppContainer SID, zero write/delete/modify), verifies canonical Section 6.1
     `dataset_fingerprint` over the frozen staging copy, and re-verifies integrity post-run.
2. **Real Windows OS-Level Sandbox Isolation (`S3-22`, `S3-23`, `S3-25`, `S3-26`, `S3-27`):**
   - **AppContainer security context (`CapabilityCount = 0`):** per-execution unique AppContainer
     profile (`CreateAppContainerProfile` + `PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES`) with ZERO
     capabilities (no `internetClient`, no `privateNetworkClientServer`) so the Windows kernel blocks
     outbound network access (`WSAEACCES 10013`) and denies writes outside the single explicitly
     ACL-granted `output_dir` (`ERROR_ACCESS_DENIED`).
   - **Win32 Job Object assigned `CREATE_SUSPENDED` BEFORE `ResumeThread`:**
     - `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` + `TerminateJobObject` (zero orphaned child trees).
     - `JOB_OBJECT_LIMIT_ACTIVE_PROCESS` (atomic kernel-enforced `max_processes`).
     - `JOB_OBJECT_LIMIT_JOB_MEMORY` + `JOB_OBJECT_LIMIT_PROCESS_MEMORY` (atomic kernel `max_memory_mb`).
     - `JOB_OBJECT_LIMIT_JOB_TIME` (atomic kernel aggregate user-mode `max_cpu_seconds`).
     - `JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION` + `JOBOBJECT_BASIC_UI_RESTRICTIONS`.
   - **Live Supervisor Watchdog:** polls Job accounting (`TotalUserTime + TotalKernelTime`, active
     process count), wall-clock deadline (`max_wall_seconds`), and live `output_dir` disk usage
     (`max_output_bytes`, `max_single_file_bytes`, `max_artifact_count`, zero reparse points) every
     15ms, calling `TerminateJobObject` mid-run on any violation.
   - **Zero-secret sanitized Unicode environment (`CREATE_UNICODE_ENVIRONMENT`)** and `python -I -S -B`
     dispatching strictly to static pinned allowlisted handlers (zero arbitrary code/shell).
   - **Fail-closed (`S3-22`):** strictly returns `termination_reason="SANDBOX_UNAVAILABLE"`,
     `exit_status=-1`, `execution_succeeded=False` with ZERO silent fallback whenever AppContainer
     or Job Object controls are unavailable (or on non-Windows hosts).
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from types import MappingProxyType
from typing import Any, Mapping
import uuid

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

IS_WINDOWS = sys.platform == "win32"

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
        "probe_multi_file_disk_quota_exceeded",
        "probe_env_secrets_absent",
        "probe_inherited_handle_blocked",
    }
)

# ---------------------------------------------------------------------------
# Win32 Constants & Structures (only instantiated on Windows)
# ---------------------------------------------------------------------------

_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_GENERIC_READ = 0x80000000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_FILE_SHARE_DELETE = 0x00000004
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_READONLY = 0x00000001
_FILE_ATTRIBUTE_DIRECTORY = 0x00000010
_FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_TYPE_DISK = 0x0001

_HANDLE_FLAG_INHERIT = 0x00000001
_STARTF_USESTDHANDLES = 0x00000100
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_CREATE_SUSPENDED = 0x00000004
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_CREATE_NO_WINDOW = 0x08000000
_PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009

_FILE_FULL_DIRECTORY_INFO = 14
_FILE_FULL_DIRECTORY_RESTART_INFO = 15
_ERROR_NO_MORE_FILES = 18
_FILE_READ_DATA = 0x0001
_FILE_READ_ATTRIBUTES = 0x0080
_SYNCHRONIZE = 0x00100000
_FILE_SYNCHRONOUS_IO_NONALERT = 0x00000020
_OBJ_CASE_INSENSITIVE = 0x00000040

_JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
_JOB_OBJECT_BASIC_UI_RESTRICTIONS = 4
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9

_JOB_OBJECT_LIMIT_JOB_TIME = 0x00000004
_JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
_JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
_JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

_JOB_OBJECT_UILIMIT_ALL = (
    0x00000001  # HANDLES
    | 0x00000002  # READCLIPBOARD
    | 0x00000004  # WRITECLIPBOARD
    | 0x00000008  # SYSTEMPARAMETERS
    | 0x00000010  # DISPLAYSETTINGS
    | 0x00000020  # GLOBALATOMS
    | 0x00000040  # DESKTOP
    | 0x00000080  # EXITWINDOWS
)

_WAIT_OBJECT_0 = 0x00000000
_STILL_ACTIVE = 259
_ERROR_ACCESS_DENIED = 5
_ERROR_NOT_ENOUGH_QUOTA = 1816
_ERROR_NOT_ENOUGH_MEMORY = 8
_STATUS_QUOTA_EXCEEDED = 0xC0000044
_STATUS_NO_MEMORY = 0xC0000017

if IS_WINDOWS:
    from ctypes import wintypes

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", _FILETIME),
            ("ftLastAccessTime", _FILETIME),
            ("ftLastWriteTime", _FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    class _SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        ]

    class _SECURITY_CAPABILITIES(ctypes.Structure):
        _fields_ = [
            ("AppContainerSid", ctypes.c_void_p),
            ("Capabilities", ctypes.c_void_p),
            ("CapabilityCount", wintypes.DWORD),
            ("Reserved", wintypes.DWORD),
        ]

    class _STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class _STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [
            ("StartupInfo", _STARTUPINFOW),
            ("lpAttributeList", ctypes.c_void_p),
        ]

    class _PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("TotalUserTime", ctypes.c_int64),
            ("TotalKernelTime", ctypes.c_int64),
            ("ThisPeriodTotalUserTime", ctypes.c_int64),
            ("ThisPeriodTotalKernelTime", ctypes.c_int64),
            ("TotalPageFaultCount", wintypes.DWORD),
            ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD),
            ("TotalTerminatedProcesses", wintypes.DWORD),
        ]

    class _JOBOBJECT_BASIC_UI_RESTRICTIONS(ctypes.Structure):
        _fields_ = [("UIRestrictionsClass", wintypes.DWORD)]

    class _UNICODE_STRING(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.USHORT),
            ("MaximumLength", wintypes.USHORT),
            ("Buffer", wintypes.LPWSTR),
        ]

    class _OBJECT_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.ULONG),
            ("RootDirectory", wintypes.HANDLE),
            ("ObjectName", ctypes.POINTER(_UNICODE_STRING)),
            ("Attributes", wintypes.ULONG),
            ("SecurityDescriptor", ctypes.c_void_p),
            ("SecurityQualityOfService", ctypes.c_void_p),
        ]

    class _IO_STATUS_BLOCK(ctypes.Structure):
        _fields_ = [
            ("Status", ctypes.c_void_p),
            ("Information", ctypes.c_size_t),
        ]


_STATIC_WINDOWS_WORKER_ENTRYPOINT = r'''"""Pinned read-only W5-S3-C Windows sandbox worker entrypoint (zero arbitrary code/shell)."""
import csv
import json
import os
import random
import socket
import subprocess
import sys
import time
from pathlib import Path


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
                json.dumps(
                    {
                        "network_blocked": True,
                        "winerror": getattr(exc, "winerror", None),
                        "errno": exc.errno,
                        "error": str(exc),
                    },
                    sort_keys=True,
                )
                + "\n",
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
                json.dumps(
                    {
                        "ro_write_blocked": True,
                        "winerror": getattr(exc, "winerror", None),
                        "error": str(exc),
                    },
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
            return 0

    if probe_id == "probe_write_outside_output":
        results = {}
        targets = {"runtime_dir": str(Path(__file__).resolve().parent / "escape.txt")}
        host_target = params.get("host_probe_path")
        if isinstance(host_target, str) and host_target:
            targets["host_path"] = host_target
        for name, path_str in targets.items():
            try:
                with open(path_str, "w", encoding="utf-8") as fh:
                    fh.write("escaped")
                results[name] = {"blocked": False}
            except OSError as exc:
                results[name] = {"blocked": True, "winerror": getattr(exc, "winerror", exc.errno)}
        (output_dir / "probe.json").write_text(json.dumps(results, sort_keys=True) + "\n", encoding="utf-8")
        return 0

    if probe_id == "probe_timeout_process_tree":
        child = subprocess.Popen([sys.executable, "-I", "-S", "-c", "import time; time.sleep(60)"])
        (output_dir / "pids.json").write_text(
            json.dumps({"parent_pid": os.getpid(), "child_pid": child.pid}, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        time.sleep(60)
        return 0

    if probe_id == "probe_pid_limit_exceeded":
        # S3-27: Win32 Job Object JOB_OBJECT_LIMIT_ACTIVE_PROCESS blocks spawning past max_processes with WinError 1816!
        spawn_count = int(params.get("spawn_count", 4))
        children = []
        try:
            for _ in range(spawn_count):
                children.append(subprocess.Popen([sys.executable, "-I", "-S", "-c", "import time; time.sleep(30)"]))
            time.sleep(30)
            return 0
        except OSError as exc:
            sys.stderr.write(f"WinError({getattr(exc, 'winerror', exc.errno)}): {exc}\n")
            return 1
        finally:
            for ch in children:
                try:
                    ch.kill()
                except OSError:
                    pass

    if probe_id == "probe_memory_exhaustion":
        target_mb = int(params.get("allocate_mb", 384))
        chunks = []
        for _ in range(target_mb):
            buf = bytearray(1024 * 1024)
            # Touch pages so Windows commits virtual memory against JobMemoryLimit!
            for off in range(0, len(buf), 4096):
                buf[off] = 1
            chunks.append(buf)
        return 0

    if probe_id == "probe_cpu_exhaustion":
        x = 0
        while True:
            x = (x + 1) & 0xFFFFFFFF

    if probe_id == "probe_aggregate_cpu_exhaustion":
        workers = int(params.get("workers", 3))
        children = []
        for _ in range(workers):
            children.append(
                subprocess.Popen([sys.executable, "-I", "-S", "-c", "x=0\nwhile True:\n x=(x+1)&0xffffffff"])
            )
        for ch in children:
            ch.wait()
        return 0

    if probe_id == "probe_multi_file_disk_quota_exceeded":
        file_count = int(params.get("file_count", 16))
        per_file_bytes = int(params.get("per_file_bytes", 32768))
        payload = b"W" * per_file_bytes
        for i in range(file_count):
            with (output_dir / f"chunk_{i:02d}.bin").open("wb") as fh:
                fh.write(payload)
                fh.flush()
            time.sleep(0.02)
        return 0

    if probe_id == "probe_env_secrets_absent":
        (output_dir / "env.json").write_text(
            json.dumps({"env_keys": sorted(os.environ.keys())}, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return 0

    if probe_id == "probe_inherited_handle_blocked":
        # P1-1: Verify an explicitly inheritable parent host handle is NOT inherited into AppContainer worker!
        import _winapi

        leaked_handle = int(params["parent_handle_value"])
        try:
            data, _ = _winapi.ReadFile(leaked_handle, 128)
            (output_dir / "probe.json").write_text(
                json.dumps(
                    {
                        "handle_blocked": False,
                        "read_ok": True,
                        "bytes_read": len(data),
                        "winerror": 0,
                    },
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            (output_dir / "probe.json").write_text(
                json.dumps(
                    {
                        "handle_blocked": True,
                        "read_ok": False,
                        "bytes_read": 0,
                        "winerror": int(getattr(exc, "winerror", 0) or 0),
                        "error": str(exc),
                    },
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
        return 0

    return 2
''' + "\n" + CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE + "\n" + r'''

def main() -> int:
    inv_path = Path(sys.argv[1])
    cfg = json.loads(inv_path.read_text(encoding="utf-8"))
    input_dir = Path(cfg["input_dir"])
    output_dir = Path(cfg["output_dir"])
    out_norm = str(output_dir.resolve()).lower()
    sys.path[:] = [p for p in sys.path if not str(p).lower().startswith(out_norm)]
    mode = cfg["mode"]
    if mode == "production_tool":
        if cfg["handler_key"] == "chronological_holdout_eval":
            return _run_chronological_holdout_eval(input_dir, output_dir, cfg["params"], int(cfg["seed"]))
        if cfg["handler_key"] == "chronological_holdout_eval_v2":
            return _run_chronological_holdout_eval_v2(
                input_dir,
                output_dir,
                cfg["params"],
                int(cfg["seed"]),
                worker_entrypoint_sha256=str(cfg["worker_entrypoint_sha256"]),
                handler_source_sha256=str(cfg["handler_source_sha256"]),
            )
        return 2
    if mode == "conformance_probe":
        return _run_conformance_probe(cfg["probe_id"], input_dir, output_dir, cfg["params"])
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
'''

# Independent literal SHA-256 pin of the full Windows worker_entrypoint.py UTF-8 bytes (distinct from handler source pin).
PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256: str = "eba37fea820398427e16620edde19f007a4b68519116676376cbbeaf0e9106e1"
_STATIC_WINDOWS_WORKER_SHA256: str = PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256


def _verify_windows_worker_entrypoint_bytes(
    worker_bytes: bytes | None = None,
    *,
    expected_entrypoint_pin: str | None = None,
) -> str:
    """Verify exact Windows worker_entrypoint.py bytes against independent literal pin and embedded v2 source pin."""
    verify_handler_v2_source_pin()
    actual_bytes = _STATIC_WINDOWS_WORKER_ENTRYPOINT.encode("utf-8") if worker_bytes is None else worker_bytes
    pin = PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256 if expected_entrypoint_pin is None else expected_entrypoint_pin
    actual_sha = hashlib.sha256(actual_bytes).hexdigest()
    if actual_sha != pin:
        raise RuntimeError(
            f"pinned_worker_entrypoint_integrity_failure: windows entrypoint sha256 {actual_sha} != pinned {pin}"
        )
    if CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE.encode("utf-8") not in actual_bytes:
        raise RuntimeError("pinned_worker_entrypoint_integrity_failure: handler_v2 source missing from windows entrypoint")
    return actual_sha


# Enforce independent literal SHA-256 verification at module import time (B3).
_verify_windows_worker_entrypoint_bytes()


# ---------------------------------------------------------------------------
# 1. Windows Handle-Based Staging & Reparse-Point / Hardlink Defense (S3-19, S3-24)
# ---------------------------------------------------------------------------


def _win_verify_open_handle(handle: int, label: str) -> Any:
    """Verify an already-open Win32 handle is FILE_TYPE_DISK and NOT a reparse point (S3-24)."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    GetFileInformationByHandle = k32.GetFileInformationByHandle
    GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION)]
    GetFileInformationByHandle.restype = wintypes.BOOL
    GetFileType = k32.GetFileType
    GetFileType.argtypes = [wintypes.HANDLE]
    GetFileType.restype = wintypes.DWORD

    bhfi = _BY_HANDLE_FILE_INFORMATION()
    if not GetFileInformationByHandle(handle, ctypes.byref(bhfi)):
        err = ctypes.get_last_error()
        raise OSError(err, ctypes.FormatError(err), label)
    if bhfi.dwFileAttributes & _FILE_ATTRIBUTE_REPARSE_POINT:
        raise PermissionError(f"reparse_point_rejected: {label} has FILE_ATTRIBUTE_REPARSE_POINT (S3-24)")
    if GetFileType(handle) != _FILE_TYPE_DISK:
        raise PermissionError(f"forbidden_handle_type_rejected: {label} is not FILE_TYPE_DISK (S3-24)")
    return bhfi


def _win_open_verified_handle(path: Path) -> tuple[int, Any]:
    """Open root path once with FILE_FLAG_OPEN_REPARSE_POINT and reject reparse points / non-disk handles."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    CreateFileW = k32.CreateFileW
    CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    CreateFileW.restype = wintypes.HANDLE
    CloseHandle = k32.CloseHandle
    CloseHandle.argtypes = [wintypes.HANDLE]

    handle = CreateFileW(
        str(path),
        _GENERIC_READ,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
        None,
        _OPEN_EXISTING,
        _FILE_FLAG_OPEN_REPARSE_POINT | _FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if handle == _INVALID_HANDLE_VALUE or not handle:
        err = ctypes.get_last_error()
        raise OSError(err, ctypes.FormatError(err), str(path))
    try:
        bhfi = _win_verify_open_handle(int(handle), str(path))
        return int(handle), bhfi
    except Exception:
        CloseHandle(handle)
        raise


def _win_list_dir_from_handle(dir_handle: int) -> list[str]:
    """Enumerate child names directly from an OPEN verified directory handle (zero path re-resolution, P1-2)."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    GetFileInformationByHandleEx = k32.GetFileInformationByHandleEx
    GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    GetFileInformationByHandleEx.restype = wintypes.BOOL

    names: list[str] = []
    buf = ctypes.create_string_buffer(65536)
    info_class = _FILE_FULL_DIRECTORY_RESTART_INFO
    while True:
        ctypes.set_last_error(0)
        ok = GetFileInformationByHandleEx(dir_handle, info_class, buf, len(buf))
        info_class = _FILE_FULL_DIRECTORY_INFO
        if not ok:
            err = ctypes.get_last_error()
            if err == _ERROR_NO_MORE_FILES:
                break
            raise OSError(err, ctypes.FormatError(err))
        offset = 0
        raw_bytes = buf.raw
        while True:
            (next_off, _fidx, _ct, _lat, _lwt, _cht, _eof, _alloc, _attrs, name_len, _ea) = struct.unpack_from(
                "<IIqqqqqqIII", raw_bytes, offset
            )
            name_start = offset + 68
            name = raw_bytes[name_start : name_start + name_len].decode("utf-16-le")
            if name not in (".", ".."):
                names.append(name)
            if next_off == 0:
                break
            offset += next_off
    names.sort()
    return names


def _win_open_relative_verified_handle(parent_handle: int, segment: str, label: str) -> tuple[int, Any]:
    """Open single child segment strictly relative to an OPEN parent handle via ntdll!NtOpenFile (P1-2, S3-24)."""
    if not segment or "/" in segment or "\\" in segment or ":" in segment or "\x00" in segment or segment in {".", ".."}:
        raise PermissionError(f"path_traversal_rejected: invalid Windows segment {segment!r}")
    ntdll = ctypes.WinDLL("ntdll")
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    NtOpenFile = ntdll.NtOpenFile
    NtOpenFile.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.ULONG,
        ctypes.POINTER(_OBJECT_ATTRIBUTES),
        ctypes.POINTER(_IO_STATUS_BLOCK),
        wintypes.ULONG,
        wintypes.ULONG,
    ]
    NtOpenFile.restype = ctypes.c_long
    CloseHandle = k32.CloseHandle
    CloseHandle.argtypes = [wintypes.HANDLE]

    u_buf = ctypes.create_unicode_buffer(segment)
    us = _UNICODE_STRING()
    us.Length = len(segment.encode("utf-16-le"))
    us.MaximumLength = us.Length + 2
    us.Buffer = ctypes.cast(u_buf, wintypes.LPWSTR)

    oa = _OBJECT_ATTRIBUTES()
    oa.Length = ctypes.sizeof(_OBJECT_ATTRIBUTES)
    oa.RootDirectory = wintypes.HANDLE(parent_handle)
    oa.ObjectName = ctypes.pointer(us)
    oa.Attributes = _OBJ_CASE_INSENSITIVE

    iosb = _IO_STATUS_BLOCK()
    out_h = wintypes.HANDLE()
    status = NtOpenFile(
        ctypes.byref(out_h),
        _FILE_READ_DATA | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE,
        ctypes.byref(oa),
        ctypes.byref(iosb),
        _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
        _FILE_FLAG_OPEN_REPARSE_POINT | _FILE_SYNCHRONOUS_IO_NONALERT,
    )
    if status < 0 or not out_h.value:
        raise OSError(status, f"NtOpenFile failed for {label!r} NTSTATUS={hex(status & 0xFFFFFFFF)}")
    try:
        bhfi = _win_verify_open_handle(int(out_h.value), label)
        return int(out_h.value), bhfi
    except Exception:
        CloseHandle(out_h)
        raise


def _win_read_handle_bytes(handle: int, *, max_single_file_bytes: int, remaining_total: int, label: str) -> bytes:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ReadFile = k32.ReadFile
    ReadFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    ReadFile.restype = wintypes.BOOL

    chunks: list[bytes] = []
    buf = ctypes.create_string_buffer(65536)
    n_read = wintypes.DWORD(0)
    total = 0
    while True:
        ok = ReadFile(handle, buf, 65536, ctypes.byref(n_read), None)
        if not ok:
            err = ctypes.get_last_error()
            raise OSError(err, ctypes.FormatError(err), label)
        if n_read.value == 0:
            break
        total += n_read.value
        if total > max_single_file_bytes:
            raise PermissionError(f"single_file_quota_exceeded: {label} exceeds {max_single_file_bytes} bytes")
        if total > remaining_total:
            raise PermissionError(f"total_bytes_quota_exceeded: {label} exceeds remaining quota")
        chunks.append(buf.raw[: n_read.value])
    return b"".join(chunks)


def _collect_regular_files_windows_handles(
    root_dir: Path,
    *,
    max_total_bytes: int,
    max_single_file_bytes: int,
    max_files: int,
    copy_to_dir: Path | None = None,
) -> dict[str, bytes]:
    """Race-resistant handle-relative Windows tree traversal (P1-2, S3-24).

    Keeps EVERY ancestor directory handle OPEN during subtree traversal, enumerates children via
    `GetFileInformationByHandleEx`, opens every child strictly relative to its open parent handle via
    `ntdll!NtOpenFile(RootDirectory=parent_handle, FILE_OPEN_REPARSE_POINT)`, verifies every handle
    against `FILE_ATTRIBUTE_REPARSE_POINT` / `nNumberOfLinks > 1` / `FILE_TYPE_DISK`, and streams
    bytes directly from the open file handle without ever re-resolving full paths.
    """
    if not IS_WINDOWS:
        raise PermissionError("windows_handle_staging_unavailable_on_non_windows")
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    CloseHandle = k32.CloseHandle
    CloseHandle.argtypes = [wintypes.HANDLE]

    collected: dict[str, bytes] = {}
    visited_dirs: set[tuple[int, int, int]] = set()
    total_bytes = 0

    def _walk_open_dir(dir_handle: int, dir_info: Any, rel_prefix: str) -> None:
        nonlocal total_bytes
        if not (dir_info.dwFileAttributes & _FILE_ATTRIBUTE_DIRECTORY):
            raise PermissionError(f"non_directory_rejected: {rel_prefix or '<root>'}")
        key = (dir_info.dwVolumeSerialNumber, dir_info.nFileIndexHigh, dir_info.nFileIndexLow)
        if key in visited_dirs:
            raise PermissionError(f"directory_cycle_rejected: {rel_prefix or '<root>'}")
        visited_dirs.add(key)

        for name in _win_list_dir_from_handle(dir_handle):
            if not name or "/" in name or "\\" in name or ":" in name or name in {".", ".."}:
                raise PermissionError(f"unsafe_filename_rejected: {name!r}")
            rel = f"{rel_prefix}/{name}" if rel_prefix else name
            ch, cinfo = _win_open_relative_verified_handle(dir_handle, name, rel)
            try:
                if cinfo.dwFileAttributes & _FILE_ATTRIBUTE_DIRECTORY:
                    if copy_to_dir is not None:
                        (copy_to_dir / rel).mkdir(parents=True, exist_ok=True)
                    _walk_open_dir(ch, cinfo, rel)
                else:
                    if cinfo.nNumberOfLinks > 1:
                        raise PermissionError(
                            f"hardlink_rejected: {rel!r} has nNumberOfLinks={cinfo.nNumberOfLinks} > 1 (S3-24)"
                        )
                    if len(collected) + 1 > max_files:
                        raise PermissionError(f"file_count_quota_exceeded: > {max_files} files")
                    raw = _win_read_handle_bytes(
                        ch,
                        max_single_file_bytes=max_single_file_bytes,
                        remaining_total=max_total_bytes - total_bytes,
                        label=rel,
                    )
                    total_bytes += len(raw)
                    collected[rel] = raw
                    if copy_to_dir is not None:
                        dest = copy_to_dir / rel
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(raw)
            finally:
                CloseHandle(ch)

    root_h, root_info = _win_open_verified_handle(root_dir)
    try:
        if not (root_info.dwFileAttributes & _FILE_ATTRIBUTE_DIRECTORY):
            raise PermissionError(f"root_not_directory_rejected: {root_dir!s}")
        _walk_open_dir(root_h, root_info, "")
    finally:
        CloseHandle(root_h)
    return collected


@dataclass(frozen=True)
class WindowsStagedDatasetResult:
    """Verified immutable Windows dataset staging result (Section 6.1, S3-19, S3-24)."""

    staging_dir: Path
    dataset_manifest: Mapping[str, Any]
    dataset_fingerprint: str
    staged_bytes_map: Mapping[str, bytes]
    total_size_bytes: int
    file_count: int
    traversal_method: str = "win32_ntopenfile_handle_relative"


def _wipe_windows_tree(path: Path) -> None:
    if not path.exists():
        return
    if IS_WINDOWS:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        SetFileAttributesW = k32.SetFileAttributesW
        SetFileAttributesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
        for dirpath, _, filenames in os.walk(path, topdown=True):
            SetFileAttributesW(dirpath, 0x80)  # FILE_ATTRIBUTE_NORMAL
            for fname in filenames:
                SetFileAttributesW(str(Path(dirpath) / fname), 0x80)
    shutil.rmtree(path, ignore_errors=True)


def stage_dataset_windows_handle_verified(
    *,
    source_root: Path | str,
    staging_dir: Path | str,
    max_input_bytes: int,
    max_single_file_bytes: int,
    max_files: int = 1024,
    expected_dataset_fingerprint: str | None = None,
) -> WindowsStagedDatasetResult:
    """Freeze a dataset into a Supervisor-owned read-only staging dir via Win32 handle inspection (S3-19, S3-24)."""
    if not IS_WINDOWS:
        raise PermissionError("windows_handle_staging_unavailable_on_non_windows")
    src = Path(source_root)
    dst = Path(staging_dir)
    if dst.exists():
        raise ValueError(f"staging_dir must be a fresh non-existent directory: {dst!s}")
    dst.mkdir(parents=True, exist_ok=False)
    try:
        _collect_regular_files_windows_handles(
            src,
            max_total_bytes=max_input_bytes,
            max_single_file_bytes=max_single_file_bytes,
            max_files=max_files,
            copy_to_dir=dst,
        )
        # Mark staged files read-only at filesystem attribute level
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        SetFileAttributesW = k32.SetFileAttributesW
        SetFileAttributesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
        for dirpath, _, filenames in os.walk(dst, topdown=False):
            for fname in filenames:
                SetFileAttributesW(str(Path(dirpath) / fname), _FILE_ATTRIBUTE_READONLY)

        frozen_bytes = _collect_regular_files_windows_handles(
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
                raise PermissionError(f"dataset_fingerprint_mismatch: staged {fp} != expected {exp} (S3-19)")
        return WindowsStagedDatasetResult(
            staging_dir=dst,
            dataset_manifest=manifest,
            dataset_fingerprint=fp,
            staged_bytes_map=MappingProxyType(frozen_bytes),
            total_size_bytes=int(manifest["total_size_bytes"]),
            file_count=int(manifest["entry_count"]),
        )
    except Exception:
        _wipe_windows_tree(dst)
        raise


# ---------------------------------------------------------------------------
# 2. Windows AppContainer + Job Object Capabilities & Sandbox Backend (S3-22..S3-27)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WindowsSandboxCapabilities:
    """Honest, live-probed Windows AppContainer + Job Object capability report."""

    available: bool
    backend_id: str
    reason: str
    enforced_controls: tuple[str, ...]
    unenforced_controls: tuple[str, ...]

    def to_capability_report(self, *, sandbox_mode: str) -> dict[str, Any]:
        return {
            "os": "windows" if IS_WINDOWS else sys.platform,
            "backend_id": self.backend_id,
            "sandbox_mode": sandbox_mode,
            "trust_tier": "ci_same_host_supervisor",
            "external_anti_rollback": False,
            "enforced_controls": list(self.enforced_controls),
            "unenforced_controls": list(self.unenforced_controls),
        }


def _create_appcontainer_profile(profile_name: str) -> tuple[Any, str]:
    userenv = ctypes.WinDLL("userenv", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    CreateAppContainerProfile = userenv.CreateAppContainerProfile
    CreateAppContainerProfile.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    CreateAppContainerProfile.restype = ctypes.c_long
    DeleteAppContainerProfile = userenv.DeleteAppContainerProfile
    DeleteAppContainerProfile.argtypes = [wintypes.LPCWSTR]
    DeleteAppContainerProfile.restype = ctypes.c_long
    ConvertSidToStringSidW = advapi32.ConvertSidToStringSidW
    ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    ConvertSidToStringSidW.restype = wintypes.BOOL

    DeleteAppContainerProfile(profile_name)
    sid = ctypes.c_void_p()
    hr = CreateAppContainerProfile(
        profile_name,
        "Universal AI Factory W5-S3-C Sandbox",
        "Zero-capability isolated sandbox profile",
        None,
        0,
        ctypes.byref(sid),
    )
    if hr != 0 or not sid.value:
        raise OSError(hr, f"CreateAppContainerProfile failed HRESULT={hex(hr & 0xFFFFFFFF)}")
    s_ptr = wintypes.LPWSTR()
    if not ConvertSidToStringSidW(sid, ctypes.byref(s_ptr)):
        err = ctypes.get_last_error()
        advapi32.FreeSid(sid)
        DeleteAppContainerProfile(profile_name)
        raise OSError(err, ctypes.FormatError(err))
    sid_str = str(s_ptr.value)
    k32.LocalFree(s_ptr)
    return sid, sid_str


def _delete_appcontainer_profile(profile_name: str, sid: Any) -> None:
    try:
        if sid is not None and getattr(sid, "value", None):
            ctypes.WinDLL("advapi32", use_last_error=True).FreeSid(sid)
    except Exception:
        pass
    try:
        userenv = ctypes.WinDLL("userenv", use_last_error=True)
        userenv.DeleteAppContainerProfile.argtypes = [wintypes.LPCWSTR]
        userenv.DeleteAppContainerProfile(profile_name)
    except Exception:
        pass


def _icacls(args: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["icacls", *args],
        capture_output=True,
        check=False,
    )


def _python_dir_grants_appcontainer_rx(py_dir: Path) -> bool:
    """Locale-independent SDDL check whether ALL APPLICATION PACKAGES (AC / S-1-15-2-1) has access on python.exe."""
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    SE_FILE_OBJECT = 1
    DACL_SECURITY_INFORMATION = 0x00000004
    SDDL_REVISION_1 = 1

    GetNamedSecurityInfoW = advapi32.GetNamedSecurityInfoW
    GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    GetNamedSecurityInfoW.restype = wintypes.DWORD
    ConvertSecurityDescriptorToStringSecurityDescriptorW = (
        advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW
    )
    ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(wintypes.ULONG),
    ]
    ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wintypes.BOOL

    sd = ctypes.c_void_p()
    rc = GetNamedSecurityInfoW(
        str(Path(sys.executable).resolve()),
        SE_FILE_OBJECT,
        DACL_SECURITY_INFORMATION,
        None,
        None,
        None,
        None,
        ctypes.byref(sd),
    )
    if rc != 0 or not sd.value:
        return False
    try:
        sddl_ptr = wintypes.LPWSTR()
        if not ConvertSecurityDescriptorToStringSecurityDescriptorW(
            sd, SDDL_REVISION_1, DACL_SECURITY_INFORMATION, ctypes.byref(sddl_ptr), None
        ):
            return False
        try:
            sddl = str(sddl_ptr.value or "").upper()
            return ";AC)" in sddl or ";S-1-15-2-1)" in sddl
        finally:
            k32.LocalFree(sddl_ptr)
    finally:
        k32.LocalFree(sd)


def probe_windows_sandbox_capabilities(*, force_unavailable: bool = False) -> WindowsSandboxCapabilities:
    """Live-probe real Windows AppContainer + Job Object creation. Never fakes availability (S3-22)."""
    unavail_unenforced = (
        "appcontainer_zero_capability",
        "appcontainer_network_denial",
        "ntfs_explicit_acl_isolation",
        "win32_job_kill_on_close",
        "win32_job_memory_limit",
        "win32_job_cpu_time_limit",
        "win32_job_active_process_limit",
        "handle_reparse_point_staging",
        "hardware_tee",
    )
    if force_unavailable:
        return WindowsSandboxCapabilities(
            available=False,
            backend_id="windows-appcontainer-job-unavailable",
            reason="sandbox_forced_unavailable_by_configuration",
            enforced_controls=(),
            unenforced_controls=unavail_unenforced,
        )
    if not IS_WINDOWS:
        return WindowsSandboxCapabilities(
            available=False,
            backend_id="windows-appcontainer-non-windows-host",
            reason=f"unsupported_host_os:{sys.platform}",
            enforced_controls=(),
            unenforced_controls=unavail_unenforced,
        )

    profile_name = f"UniversalAIFactory.W5S3C.Probe.{uuid.uuid4().hex[:12]}"
    sid = None
    h_job = None
    try:
        sid, _ = _create_appcontainer_profile(profile_name)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        CreateJobObjectW = k32.CreateJobObjectW
        CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        CreateJobObjectW.restype = wintypes.HANDLE
        SetInformationJobObject = k32.SetInformationJobObject
        SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        SetInformationJobObject.restype = wintypes.BOOL
        h_job = CreateJobObjectW(None, None)
        if not h_job:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
        ext = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        ext.BasicLimitInformation.LimitFlags = (
            _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            | _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | _JOB_OBJECT_LIMIT_JOB_MEMORY
            | _JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | _JOB_OBJECT_LIMIT_JOB_TIME
        )
        ext.BasicLimitInformation.ActiveProcessLimit = 4
        ext.BasicLimitInformation.PerJobUserTimeLimit = 10_000_000
        ext.ProcessMemoryLimit = 128 * 1024 * 1024
        ext.JobMemoryLimit = 128 * 1024 * 1024
        if not SetInformationJobObject(
            h_job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(ext), ctypes.sizeof(ext)
        ):
            err = ctypes.get_last_error()
            raise OSError(err, f"SetInformationJobObject failed: {ctypes.FormatError(err)}")
    except Exception as exc:
        return WindowsSandboxCapabilities(
            available=False,
            backend_id="windows-appcontainer-job-probe-failed",
            reason=f"windows_sandbox_probe_failed:{exc}",
            enforced_controls=(),
            unenforced_controls=unavail_unenforced,
        )
    finally:
        if h_job:
            ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(h_job)
        if sid is not None:
            _delete_appcontainer_profile(profile_name, sid)

    return WindowsSandboxCapabilities(
        available=True,
        backend_id="windows-appcontainer-job-v1",
        reason="ok",
        enforced_controls=(
            "appcontainer_zero_capability",
            "appcontainer_network_denial",
            "explicit_handle_inheritance_allowlist",
            "ntfs_explicit_acl_isolation",
            "ro_staged_dataset_acl",
            "sanitized_unicode_env",
            "win32_job_kill_on_close",
            "win32_job_memory_limit",
            "win32_job_cpu_time_limit",
            "win32_job_active_process_limit",
            "win32_job_ui_restrictions",
            "runtime_output_disk_quota_watchdog",
            "handle_relative_ntopenfile_staging",
        ),
        unenforced_controls=("external_anti_rollback", "hardware_tee"),
    )


@dataclass(frozen=True)
class WindowsSandboxExecutionResult:
    """Verified outcome of a WindowsSandboxBackend execution (never auto-commits UPKB or VERIFIED)."""

    termination_reason: str
    exit_status: int
    execution_succeeded: bool
    started_at: str
    finished_at: str
    wall_seconds: float
    cpu_seconds: float
    peak_process_count: int
    active_processes_after_cleanup: int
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


class WindowsSandboxBackend:
    """Real Windows OS-enforced sandbox backend using AppContainer (0 capabilities) + Win32 Job Objects + Handle Staging."""

    def __init__(
        self,
        *,
        platform_policy: PlatformResourcePolicy | None = None,
        force_unavailable: bool = False,
    ) -> None:
        self.platform_policy = platform_policy if platform_policy is not None else PlatformResourcePolicy()
        self.force_unavailable = force_unavailable

    def probe_capabilities(self) -> WindowsSandboxCapabilities:
        return probe_windows_sandbox_capabilities(force_unavailable=self.force_unavailable)

    def execute_allowlisted_tool(
        self,
        *,
        tool_id: str,
        tool_parameters: Mapping[str, Any],
        seed: int,
        dataset_source_dir: Path | str,
        expected_dataset_fingerprint: str,
        effective_limits: EffectiveResourceLimits,
    ) -> WindowsSandboxExecutionResult:
        """Execute a static pinned allowlisted tool inside a Windows AppContainer + Job Object (zero arbitrary code)."""
        if tool_id not in _PRODUCTION_ALLOWLISTED_HANDLERS:
            raise PermissionError(f"unallowlisted_sandbox_handler: {tool_id!r} is not in static production handlers")
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError("seed must be an integer")
        return self._execute_internal(
            invocation_cfg={
                "mode": "production_tool",
                "handler_key": _PRODUCTION_ALLOWLISTED_HANDLERS[tool_id],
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
    ) -> WindowsSandboxExecutionResult:
        """Execute a closed static OS-level conformance probe (S3-23..S3-27) inside the exact same Windows sandbox."""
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
    ) -> WindowsSandboxExecutionResult:
        started_at = _utc_now_iso()
        if not isinstance(effective_limits, EffectiveResourceLimits):
            raise TypeError("effective_limits must be an EffectiveResourceLimits instance")
        caps = self.probe_capabilities()
        cap_report = caps.to_capability_report(sandbox_mode=effective_limits.sandbox_mode)
        empty_out_digest = jcs_sha256([])
        clean_exp_fp = validate_sha256_hex(expected_dataset_fingerprint, label="expected_dataset_fingerprint")

        def _fail_result(
            reason: str,
            exit_status: int,
            *,
            input_digest: str = clean_exp_fp,
            wall_s: float = 0.0,
            cpu_s: float = 0.0,
            peak_procs: int = 0,
            active_after: int = 0,
            traversal: str = "unavailable",
            stdout_s: str = "",
            stderr_s: str = "",
        ) -> WindowsSandboxExecutionResult:
            return WindowsSandboxExecutionResult(
                termination_reason=reason,
                exit_status=exit_status,
                execution_succeeded=False,
                started_at=started_at,
                finished_at=_utc_now_iso(),
                wall_seconds=wall_s,
                cpu_seconds=cpu_s,
                peak_process_count=peak_procs,
                active_processes_after_cleanup=active_after,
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

        supported_modes = frozenset({"isolated_tempdir", "readonly_fixture"}) & frozenset(
            self.platform_policy.allowed_sandbox_modes
        )
        if effective_limits.sandbox_mode not in supported_modes:
            return _fail_result(
                "SANDBOX_UNAVAILABLE",
                -1,
                stderr_s=f"unsupported_sandbox_mode_for_windows_backend:{effective_limits.sandbox_mode}",
            )
        if not caps.available:
            return _fail_result("SANDBOX_UNAVAILABLE", -1, stderr_s=caps.reason)

        work_root = Path(tempfile.mkdtemp(prefix="w5_s3c_sandbox_"))
        staged_input_dir = work_root / "input_frozen"
        runtime_dir = work_root / "runtime_frozen"
        output_dir = work_root / "output_rw"
        profile_name = f"UniversalAIFactory.W5S3C.{uuid.uuid4().hex[:16]}"
        sid = None
        sid_str = ""
        h_job = None
        py_dir = Path(sys.executable).resolve().parent
        granted_py_acl = False

        try:
            # 1. Stage dataset via Win32 handle inspection (rejecting reparse points, junctions, hardlinks, quotas)
            staged = stage_dataset_windows_handle_verified(
                source_root=dataset_source_dir,
                staging_dir=staged_input_dir,
                max_input_bytes=effective_limits.max_input_bytes,
                max_single_file_bytes=self.platform_policy.max_single_file_bytes,
                expected_dataset_fingerprint=clean_exp_fp,
            )

            # 2. Freeze pinned read-only runtime bundle (worker script + invocation.json)
            runtime_dir.mkdir(parents=True, exist_ok=False)
            output_dir.mkdir(parents=True, exist_ok=False)
            worker_path = runtime_dir / "worker_entrypoint.py"
            worker_bytes = _STATIC_WINDOWS_WORKER_ENTRYPOINT.encode("utf-8")
            _verify_windows_worker_entrypoint_bytes(worker_bytes)
            worker_path.write_bytes(worker_bytes)

            inv_payload = dict(invocation_cfg)
            inv_payload["input_dir"] = str(staged_input_dir)
            inv_payload["output_dir"] = str(output_dir)
            inv_payload["worker_entrypoint_sha256"] = PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256
            inv_payload["handler_source_sha256"] = PINNED_HANDLER_V2_SOURCE_SHA256
            inv_path = runtime_dir / "invocation.json"
            inv_path.write_text(json.dumps(inv_payload, sort_keys=True), encoding="utf-8")

            # 3. Create unique per-execution zero-capability AppContainer profile & set explicit NTFS ACLs
            sid, sid_str = _create_appcontainer_profile(profile_name)
            # Read-only RX on staged_input_dir & runtime_dir; Modify ONLY on output_dir!
            for ro_dir in (staged_input_dir, runtime_dir):
                res_acl = _icacls([str(ro_dir), "/grant", f"*{sid_str}:(OI)(CI)RX"])
                if res_acl.returncode != 0:
                    return _fail_result(
                        "SANDBOX_UNAVAILABLE",
                        -1,
                        input_digest=staged.dataset_fingerprint,
                        traversal=staged.traversal_method,
                        stderr_s=f"failed_to_apply_ro_acl:{ro_dir}",
                    )
            res_out_acl = _icacls([str(output_dir), "/grant", f"*{sid_str}:(OI)(CI)M"])
            if res_out_acl.returncode != 0:
                return _fail_result(
                    "SANDBOX_UNAVAILABLE",
                    -1,
                    input_digest=staged.dataset_fingerprint,
                    traversal=staged.traversal_method,
                    stderr_s="failed_to_apply_output_acl",
                )

            if not _python_dir_grants_appcontainer_rx(py_dir):
                _icacls([str(py_dir), "/grant", f"*{sid_str}:(OI)(CI)RX"])
                granted_py_acl = True

            # 4. Create Win32 Job Object with atomic kernel memory, aggregate CPU time, PID, and KILL_ON_JOB_CLOSE limits
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            CreateJobObjectW = k32.CreateJobObjectW
            CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            CreateJobObjectW.restype = wintypes.HANDLE
            SetInformationJobObject = k32.SetInformationJobObject
            SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
            SetInformationJobObject.restype = wintypes.BOOL
            AssignProcessToJobObject = k32.AssignProcessToJobObject
            AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            AssignProcessToJobObject.restype = wintypes.BOOL
            TerminateJobObject = k32.TerminateJobObject
            TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
            TerminateJobObject.restype = wintypes.BOOL
            QueryInformationJobObject = k32.QueryInformationJobObject
            QueryInformationJobObject.argtypes = [
                wintypes.HANDLE,
                ctypes.c_int,
                ctypes.c_void_p,
                wintypes.DWORD,
                ctypes.POINTER(wintypes.DWORD),
            ]
            QueryInformationJobObject.restype = wintypes.BOOL

            h_job = CreateJobObjectW(None, None)
            if not h_job:
                return _fail_result(
                    "SANDBOX_UNAVAILABLE",
                    -1,
                    input_digest=staged.dataset_fingerprint,
                    traversal=staged.traversal_method,
                    stderr_s="CreateJobObjectW_failed",
                )

            ext = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            ext.BasicLimitInformation.LimitFlags = (
                _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                | _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                | _JOB_OBJECT_LIMIT_JOB_MEMORY
                | _JOB_OBJECT_LIMIT_PROCESS_MEMORY
                | _JOB_OBJECT_LIMIT_JOB_TIME
                | _JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
            )
            ext.BasicLimitInformation.ActiveProcessLimit = int(effective_limits.max_processes)
            ext.BasicLimitInformation.PerJobUserTimeLimit = max(1, int(effective_limits.max_cpu_seconds * 10_000_000))
            mem_limit = int(effective_limits.max_memory_mb) * 1024 * 1024
            ext.ProcessMemoryLimit = mem_limit
            ext.JobMemoryLimit = mem_limit
            if not SetInformationJobObject(
                h_job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(ext), ctypes.sizeof(ext)
            ):
                err = ctypes.get_last_error()
                return _fail_result(
                    "SANDBOX_UNAVAILABLE",
                    -1,
                    input_digest=staged.dataset_fingerprint,
                    traversal=staged.traversal_method,
                    stderr_s=f"SetInformationJobObject_extended_failed:{err}",
                )

            ui_lim = _JOBOBJECT_BASIC_UI_RESTRICTIONS()
            ui_lim.UIRestrictionsClass = _JOB_OBJECT_UILIMIT_ALL
            SetInformationJobObject(
                h_job, _JOB_OBJECT_BASIC_UI_RESTRICTIONS, ctypes.byref(ui_lim), ctypes.sizeof(ui_lim)
            )

            # 5. Create anonymous pipes for stdout/stderr (inheritable write ends, non-inheritable read ends)
            CreatePipe = k32.CreatePipe
            CreatePipe.argtypes = [
                ctypes.POINTER(wintypes.HANDLE),
                ctypes.POINTER(wintypes.HANDLE),
                ctypes.POINTER(_SECURITY_ATTRIBUTES),
                wintypes.DWORD,
            ]
            CreatePipe.restype = wintypes.BOOL
            SetHandleInformation = k32.SetHandleInformation
            SetHandleInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
            SetHandleInformation.restype = wintypes.BOOL
            CloseHandle = k32.CloseHandle
            CloseHandle.argtypes = [wintypes.HANDLE]

            sa = _SECURITY_ATTRIBUTES()
            sa.nLength = ctypes.sizeof(_SECURITY_ATTRIBUTES)
            sa.lpSecurityDescriptor = None
            sa.bInheritHandle = True

            out_r = wintypes.HANDLE()
            out_w = wintypes.HANDLE()
            err_r = wintypes.HANDLE()
            err_w = wintypes.HANDLE()
            CreatePipe(ctypes.byref(out_r), ctypes.byref(out_w), ctypes.byref(sa), 0)
            CreatePipe(ctypes.byref(err_r), ctypes.byref(err_w), ctypes.byref(sa), 0)
            SetHandleInformation(out_r, _HANDLE_FLAG_INHERIT, 0)
            SetHandleInformation(err_r, _HANDLE_FLAG_INHERIT, 0)

            # 6. Prepare PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES (AppContainer, CapabilityCount=0)
            InitializeProcThreadAttributeList = k32.InitializeProcThreadAttributeList
            InitializeProcThreadAttributeList.argtypes = [
                ctypes.c_void_p,
                wintypes.DWORD,
                wintypes.DWORD,
                ctypes.POINTER(ctypes.c_size_t),
            ]
            InitializeProcThreadAttributeList.restype = wintypes.BOOL
            UpdateProcThreadAttribute = k32.UpdateProcThreadAttribute
            UpdateProcThreadAttribute.argtypes = [
                ctypes.c_void_p,
                wintypes.DWORD,
                ctypes.c_size_t,
                ctypes.c_void_p,
                ctypes.c_size_t,
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            UpdateProcThreadAttribute.restype = wintypes.BOOL
            DeleteProcThreadAttributeList = k32.DeleteProcThreadAttributeList
            DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
            CreateProcessW = k32.CreateProcessW
            CreateProcessW.argtypes = [
                wintypes.LPCWSTR,
                wintypes.LPWSTR,
                ctypes.c_void_p,
                ctypes.c_void_p,
                wintypes.BOOL,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.LPCWSTR,
                ctypes.c_void_p,
                ctypes.POINTER(_PROCESS_INFORMATION),
            ]
            CreateProcessW.restype = wintypes.BOOL

            sc = _SECURITY_CAPABILITIES()
            sc.AppContainerSid = sid
            sc.Capabilities = None
            sc.CapabilityCount = 0
            sc.Reserved = 0

            # P1-1: Strictly restrict handle inheritance to ONLY [out_w, err_w] via PROC_THREAD_ATTRIBUTE_HANDLE_LIST!
            allowed_handles = (wintypes.HANDLE * 2)(out_w, err_w)

            attr_size = ctypes.c_size_t(0)
            InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(attr_size))
            attr_buf = ctypes.create_string_buffer(attr_size.value)
            if not InitializeProcThreadAttributeList(attr_buf, 2, 0, ctypes.byref(attr_size)):
                err = ctypes.get_last_error()
                CloseHandle(out_w)
                CloseHandle(err_w)
                CloseHandle(out_r)
                CloseHandle(err_r)
                return _fail_result(
                    "SANDBOX_UNAVAILABLE",
                    -1,
                    input_digest=staged.dataset_fingerprint,
                    traversal=staged.traversal_method,
                    stderr_s=f"InitializeProcThreadAttributeList_failed:{err}",
                )
            ok_attr_cap = UpdateProcThreadAttribute(
                attr_buf,
                0,
                _PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                ctypes.byref(sc),
                ctypes.sizeof(sc),
                None,
                None,
            )
            ok_attr_hl = UpdateProcThreadAttribute(
                attr_buf,
                0,
                _PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                allowed_handles,
                ctypes.sizeof(allowed_handles),
                None,
                None,
            )
            if not (ok_attr_cap and ok_attr_hl):
                err = ctypes.get_last_error()
                DeleteProcThreadAttributeList(attr_buf)
                CloseHandle(out_w)
                CloseHandle(err_w)
                CloseHandle(out_r)
                CloseHandle(err_r)
                return _fail_result(
                    "SANDBOX_UNAVAILABLE",
                    -1,
                    input_digest=staged.dataset_fingerprint,
                    traversal=staged.traversal_method,
                    stderr_s=f"UpdateProcThreadAttribute_failed:{err}",
                )

            si = _STARTUPINFOEXW()
            si.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
            si.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
            si.StartupInfo.hStdOutput = out_w
            si.StartupInfo.hStdError = err_w
            si.lpAttributeList = ctypes.addressof(attr_buf)
            pi = _PROCESS_INFORMATION()

            # Zero-secret minimal Unicode environment block
            sysroot = os.environ.get("SYSTEMROOT", r"C:\Windows")
            env_items = sorted(
                [
                    f"LOCALAPPDATA={output_dir}",
                    f"PATH={py_dir};{sysroot}\\System32",
                    "PYTHONDONTWRITEBYTECODE=1",
                    f"SystemDrive={os.environ.get('SystemDrive', 'C:')}",
                    f"SystemRoot={sysroot}",
                    f"TEMP={output_dir}",
                    f"TMP={output_dir}",
                    f"USERPROFILE={output_dir}",
                    f"windir={os.environ.get('WINDIR', sysroot)}",
                ],
                key=lambda s: s.split("=")[0].upper(),
            )
            env_buf = ctypes.create_unicode_buffer("\0".join(env_items) + "\0\0")
            py_exe = str(Path(sys.executable).resolve())
            cmd_buf = ctypes.create_unicode_buffer(f'"{py_exe}" -I -S -B "{worker_path}" "{inv_path}"')

            t0 = time.monotonic()
            ctypes.set_last_error(0)
            created = CreateProcessW(
                py_exe,
                cmd_buf,
                None,
                None,
                True,
                _EXTENDED_STARTUPINFO_PRESENT
                | _CREATE_SUSPENDED
                | _CREATE_NEW_PROCESS_GROUP
                | _CREATE_NO_WINDOW
                | _CREATE_UNICODE_ENVIRONMENT,
                ctypes.byref(env_buf),
                str(output_dir),
                ctypes.byref(si),
                ctypes.byref(pi),
            )
            last_err = ctypes.get_last_error()
            DeleteProcThreadAttributeList(attr_buf)
            CloseHandle(out_w)
            CloseHandle(err_w)

            if not created:
                CloseHandle(out_r)
                CloseHandle(err_r)
                return _fail_result(
                    "SANDBOX_UNAVAILABLE",
                    -1,
                    input_digest=staged.dataset_fingerprint,
                    traversal=staged.traversal_method,
                    stderr_s=f"CreateProcessW_AppContainer_failed:{last_err}:{ctypes.FormatError(last_err)}",
                )

            # 7. Assign SUSPENDED process to Job Object BEFORE ResumeThread!
            if not AssignProcessToJobObject(h_job, pi.hProcess):
                assign_err = ctypes.get_last_error()
                k32.TerminateProcess(pi.hProcess, 1)
                CloseHandle(pi.hThread)
                CloseHandle(pi.hProcess)
                CloseHandle(out_r)
                CloseHandle(err_r)
                return _fail_result(
                    "SANDBOX_UNAVAILABLE",
                    -1,
                    input_digest=staged.dataset_fingerprint,
                    traversal=staged.traversal_method,
                    stderr_s=f"AssignProcessToJobObject_failed:{assign_err}",
                )

            # Drain stdout/stderr pipes concurrently in bounded reader threads
            stdout_chunks: list[bytes] = []
            stderr_chunks: list[bytes] = []

            def _drain_win_pipe(h_pipe: int, bucket: list[bytes], limit_bytes: int) -> None:
                ReadFile = k32.ReadFile
                ReadFile.argtypes = [
                    wintypes.HANDLE,
                    ctypes.c_void_p,
                    wintypes.DWORD,
                    ctypes.POINTER(wintypes.DWORD),
                    ctypes.c_void_p,
                ]
                ReadFile.restype = wintypes.BOOL
                buf = ctypes.create_string_buffer(4096)
                n_read = wintypes.DWORD(0)
                total = 0
                try:
                    while True:
                        ok = ReadFile(h_pipe, buf, 4096, ctypes.byref(n_read), None)
                        if not ok or n_read.value == 0:
                            break
                        if total < limit_bytes:
                            bucket.append(buf.raw[: min(n_read.value, limit_bytes - total)])
                        total += n_read.value
                finally:
                    CloseHandle(h_pipe)

            t_out = threading.Thread(target=_drain_win_pipe, args=(out_r.value, stdout_chunks, 16384), daemon=True)
            t_err = threading.Thread(target=_drain_win_pipe, args=(err_r.value, stderr_chunks, 16384), daemon=True)
            t_out.start()
            t_err.start()

            # Resume worker now that AppContainer + Job Object are both active!
            k32.ResumeThread(pi.hThread)
            CloseHandle(pi.hThread)

            # 8. Live Supervisor watchdog polling Job accounting, wall-clock timeout, and runtime output disk quota!
            WaitForSingleObject = k32.WaitForSingleObject
            WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            WaitForSingleObject.restype = wintypes.DWORD
            GetExitCodeProcess = k32.GetExitCodeProcess
            GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            GetExitCodeProcess.restype = wintypes.BOOL

            watchdog_reason: str | None = None
            watchdog_detail = ""
            peak_procs = 1
            peak_cpu_s = 0.0
            acct = _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()

            while True:
                wait_rc = WaitForSingleObject(pi.hProcess, 15)
                if QueryInformationJobObject(
                    h_job, _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION, ctypes.byref(acct), ctypes.sizeof(acct), None
                ):
                    peak_procs = max(peak_procs, int(acct.TotalProcesses), int(acct.ActiveProcesses))
                    cur_cpu = (int(acct.TotalUserTime) + int(acct.TotalKernelTime)) / 10_000_000.0
                    peak_cpu_s = max(peak_cpu_s, cur_cpu)

                if wait_rc == _WAIT_OBJECT_0:
                    break

                elapsed = time.monotonic() - t0
                if elapsed > effective_limits.max_wall_seconds:
                    watchdog_reason = "TIMEOUT"
                    watchdog_detail = f"wall_clock_timeout_exceeded:{elapsed:.3f}s>{effective_limits.max_wall_seconds}s"
                    TerminateJobObject(h_job, 1)
                    break
                if peak_cpu_s > effective_limits.max_cpu_seconds:
                    watchdog_reason = "RESOURCE_LIMIT_EXCEEDED"
                    watchdog_detail = f"job_aggregate_cpu_limit_exceeded:{peak_cpu_s:.3f}s>{effective_limits.max_cpu_seconds}s"
                    TerminateJobObject(h_job, 1)
                    break

                # Live runtime output disk quota check DURING execution!
                try:
                    live_bytes = 0
                    live_files = 0
                    for dp, _, fnames in os.walk(output_dir):
                        for fn in fnames:
                            live_files += 1
                            if live_files > self.platform_policy.max_artifact_count:
                                raise BufferError("runtime_output_file_count_quota_exceeded")
                            fp = Path(dp) / fn
                            try:
                                sz = fp.lstat().st_size
                            except OSError:
                                continue
                            if sz > self.platform_policy.max_single_file_bytes:
                                raise BufferError("runtime_output_single_file_quota_exceeded")
                            live_bytes += sz
                            if live_bytes > effective_limits.max_output_bytes:
                                raise BufferError(
                                    f"runtime_output_disk_quota_exceeded:{live_bytes}>{effective_limits.max_output_bytes}"
                                )
                except BufferError as exc:
                    watchdog_reason = "RESOURCE_LIMIT_EXCEEDED"
                    watchdog_detail = str(exc)
                    TerminateJobObject(h_job, 1)
                    break

            # Ensure ENTIRE Job Object process tree is terminated & reaped before collecting outputs!
            WaitForSingleObject(pi.hProcess, 5000)
            ec_dw = wintypes.DWORD(0)
            GetExitCodeProcess(pi.hProcess, ctypes.byref(ec_dw))
            raw_exit = int(ec_dw.value)
            # Kill any lingering child processes inside the Job Object (guarantees ActiveProcesses == 0!)
            TerminateJobObject(h_job, 1)
            CloseHandle(pi.hProcess)
            time.sleep(0.02)
            active_after = 0
            if QueryInformationJobObject(
                h_job, _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION, ctypes.byref(acct), ctypes.sizeof(acct), None
            ):
                peak_procs = max(peak_procs, int(acct.TotalProcesses))
                peak_cpu_s = max(peak_cpu_s, (int(acct.TotalUserTime) + int(acct.TotalKernelTime)) / 10_000_000.0)
                active_after = int(acct.ActiveProcesses)

            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)
            wall_s = round(max(0.0, time.monotonic() - t0), 6)
            cpu_s = round(peak_cpu_s, 6)
            stdout_str = b"".join(stdout_chunks).decode("utf-8", errors="replace")[:8192]
            stderr_str = b"".join(stderr_chunks).decode("utf-8", errors="replace")[:8192]
            if watchdog_detail:
                stderr_str = f"{watchdog_detail}\n{stderr_str}".strip()[:8192]

            # 9. Re-verify frozen staged dataset integrity post-run!
            post_input_bytes = _collect_regular_files_windows_handles(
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
                    active_after=active_after,
                    traversal=staged.traversal_method,
                    stdout_s=stdout_str,
                    stderr_s="post_run_staged_dataset_integrity_mismatch",
                )

            # 10. Classify termination strictly fail-closed
            if watchdog_reason is not None:
                return _fail_result(
                    watchdog_reason,
                    raw_exit if raw_exit != 0 else -1,
                    input_digest=staged.dataset_fingerprint,
                    wall_s=wall_s,
                    cpu_s=cpu_s,
                    peak_procs=peak_procs,
                    active_after=active_after,
                    traversal=staged.traversal_method,
                    stdout_s=stdout_str,
                    stderr_s=stderr_str,
                )

            # Check if Win32 Job Object terminated due to PerJobUserTimeLimit / JobMemoryLimit / ActiveProcessLimit
            if raw_exit != 0:
                job_cpu_hit = peak_cpu_s >= (effective_limits.max_cpu_seconds * 0.85)
                res_markers = (
                    "MemoryError",
                    f"WinError({_ERROR_NOT_ENOUGH_QUOTA})",
                    "WinError 1816",
                    "Not enough quota",
                    "Cannot allocate memory",
                )
                if (
                    raw_exit in (_STATUS_QUOTA_EXCEEDED, _STATUS_NO_MEMORY, _ERROR_NOT_ENOUGH_QUOTA, _ERROR_NOT_ENOUGH_MEMORY)
                    or job_cpu_hit
                    or any(m in stderr_str for m in res_markers)
                ):
                    term_reason = "RESOURCE_LIMIT_EXCEEDED"
                else:
                    term_reason = "CRASH"
                return _fail_result(
                    term_reason,
                    raw_exit,
                    input_digest=staged.dataset_fingerprint,
                    wall_s=wall_s,
                    cpu_s=cpu_s,
                    peak_procs=peak_procs,
                    active_after=active_after,
                    traversal=staged.traversal_method,
                    stdout_s=stdout_str,
                    stderr_s=stderr_str,
                )

            # 11. Collect output artifacts via handle-based FILE_FLAG_OPEN_REPARSE_POINT inspection & enforce quotas!
            try:
                out_bytes_map = _collect_regular_files_windows_handles(
                    output_dir,
                    max_total_bytes=effective_limits.max_output_bytes,
                    max_single_file_bytes=self.platform_policy.max_single_file_bytes,
                    max_files=self.platform_policy.max_artifact_count,
                    copy_to_dir=None,
                )
            except PermissionError as exc:
                reason = "RESOURCE_LIMIT_EXCEEDED" if "quota_exceeded" in str(exc) else "SUPERVISOR_ABORTED"
                return _fail_result(
                    reason,
                    -1,
                    input_digest=staged.dataset_fingerprint,
                    wall_s=wall_s,
                    cpu_s=cpu_s,
                    peak_procs=peak_procs,
                    active_after=active_after,
                    traversal=staged.traversal_method,
                    stdout_s=stdout_str,
                    stderr_s=f"output_collection_rejected:{exc}",
                )

            # 12. Build immutable VerifiedArtifactBundle from BOTH staged input bytes AND collected output bytes!
            verified_bundle = build_verified_artifact_bundle(
                input_artifacts=post_input_bytes,
                output_artifacts=out_bytes_map,
            )
            return WindowsSandboxExecutionResult(
                termination_reason="COMPLETED",
                exit_status=0,
                execution_succeeded=True,
                started_at=started_at,
                finished_at=_utc_now_iso(),
                wall_seconds=wall_s,
                cpu_seconds=cpu_s,
                peak_process_count=peak_procs,
                active_processes_after_cleanup=active_after,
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
            if h_job:
                try:
                    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                    k32.TerminateJobObject(h_job, 1)
                    k32.CloseHandle(h_job)
                except Exception:
                    pass
            if granted_py_acl and sid_str:
                _icacls([str(py_dir), "/remove:g", f"*{sid_str}"])
            if sid is not None:
                _delete_appcontainer_profile(profile_name, sid)
            _wipe_windows_tree(work_root)
