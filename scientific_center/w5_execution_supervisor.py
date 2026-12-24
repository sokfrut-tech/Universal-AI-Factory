"""W5-S3-D: End-to-End Controlled Sandbox Supervisor, Crash Recovery & S3-01..S3-32 Conformance Report.

Composes W5-S3-A (Auth, Binding, Persistent Anti-Replay Ledger, Acyclic 3-Step Receipt DAG),
W5-S3-B (Linux OS-Enforced Sandbox Backend), and W5-S3-C (Windows OS-Enforced Sandbox Backend)
into a complete, fail-closed, crash-recoverable execution supervisor per frozen
`docs/W5_S3_CONTROLLED_SANDBOX_EXECUTION_SPEC_2026-12-24.md`:

1. **ControlledSandboxSupervisor (`execute_authorized_experiment`):**
   - Verifies `ExecutionAuthorization v1`, `ExecutionBindingManifest v1`, `TrustBundle`,
     `ToolAllowlistRegistry`, and 4-tier `PlatformResourcePolicy` BEFORE touching the ledger or
     spawning any worker.
   - Atomically reserves the single-use grant (`RESERVED`) + acquires the single-active
     `experiment_id` lock in persistent SQLite (`BEGIN IMMEDIATE`) (`S3-10`, `S3-11`, `S3-28`).
   - Transitions monotonically `RESERVED -> STARTED` before invoking the real OS sandbox backend
     (`LinuxSandboxBackend` on Linux / `WindowsSandboxBackend` on Windows; zero silent downgrade).
   - Emits and independently self-verifies the strict 3-step acyclic Receipt DAG
     (`ExecutionReceipt v1 -> factory.evidence-provenance-receipt v2 -> ExecutionTelemetryEnvelope v2`)
     against staged input AND collected output artifact bytes (`S3-29`, `S3-30`).
   - Transitions monotonically to `CONSUMED` (ONLY if verified `execution_succeeded=True`) or
     `BURNED` (on any crash, timeout, cancellation, quota violation, or supervisor abort) and
     releases the active lock verifying `owner_token` (`S3-31`).
   - Never writes to authoritative UPKB (`0001–0006`) and never auto-commits state-machine
     transitions (`state_committed=False`, `S3-32`).
2. **Crash Recovery (`recover_stale_executions`, `S3-12`, `S3-31`):**
   - Detects dead Supervisor PIDs safely on both POSIX (`os.kill(pid, 0)` treating `EPERM` as alive)
     and Windows (`OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` + `GetExitCodeProcess == STILL_ACTIVE`,
     treating `ERROR_ACCESS_DENIED` as alive — never stealing a live process lock).
   - Transitions stale dead `RESERVED` / `STARTED` grants monotonically to `BURNED` and releases
     only matching dead `w5_s3_active_locks` inside a single `BEGIN IMMEDIATE` transaction.
3. **Structured Conformance Matrix Report (`ConformanceEvidenceRecord`, `build_conformance_evidence_report`):**
   - Enforces the exact Section 9 schema (`criterion_id`, `attack_scenario`, `test_input`,
     `expected_invariant`, `observed_outcome`, `evidence_artifact`, `platform`,
     `environment_limitations`) across all 32 criteria `S3-01`–`S3-32` with canonical JCS SHA-256.
"""
from __future__ import annotations

import ast
import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import Any, Callable, Mapping
import unittest

from .w5_execution_auth import (
    ExecutionLedgerStore,
    PlatformResourcePolicy,
    TrustBundle,
    VerifiedAuthorizationResult,
    VerifiedReceiptDAGResult,
    _parse_iso_utc,
    jcs_sha256,
    sign_execution_telemetry_envelope,
    verify_execution_authorization,
    verify_execution_receipt_dag,
)
from .w5_experiment_scheduler import ToolAllowlistRegistry
from .w5_linux_sandbox import (
    LinuxSandboxBackend,
    LinuxSandboxExecutionResult,
    _collect_regular_files_descriptor_relative,
)
from .w5_windows_sandbox import (
    WindowsSandboxBackend,
    WindowsSandboxExecutionResult,
    _collect_regular_files_windows_handles,
)
from .world_intelligence import build_evidence_provenance_receipt

_CRITERION_ID_RE = re.compile(r"^S3-(0[1-9]|[12][0-9]|3[0-2])$")
_GIT_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_EVIDENCE_ARTIFACT_NODE_RE = re.compile(
    r"^(?P<rel_path>[A-Za-z0-9_./-]+\.py)::(?P<cls>[A-Za-z_][A-Za-z0-9_]*)\.(?P<method>[A-Za-z_][A-Za-z0-9_]*)$"
)
_ALL_32_CRITERIA: frozenset[str] = frozenset(f"S3-{i:02d}" for i in range(1, 33))

_WIN32_ERROR_ACCESS_DENIED = 5
_WIN32_ERROR_INVALID_PARAMETER = 87


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# 1. Cross-Platform Safe OS PID Liveness Check (Never Steals Live Locks)
# ---------------------------------------------------------------------------


def _classify_win32_open_process_error(win_error: int) -> bool:
    """Fail-safe PID liveness classification when Win32 OpenProcess returns NULL (P1-1).

    ONLY `ERROR_INVALID_PARAMETER` (87) reliably indicates that no process with the given PID exists.
    `ERROR_ACCESS_DENIED` (5) AND every unrecognized or transient Win32 system error (e.g.
    `ERROR_NOT_ENOUGH_MEMORY` (8), `ERROR_NO_SYSTEM_RESOURCES` (1450), `0`, etc.) MUST return `True`
    (fail-safe: assume alive) so crash recovery NEVER burns an active grant or steals a live lock on
    an uncertain OS API result.
    """
    if isinstance(win_error, bool) or not isinstance(win_error, int):
        return True
    if win_error == _WIN32_ERROR_INVALID_PARAMETER:
        return False
    return True


def is_os_pid_alive(pid: int) -> bool:
    """Return True if OS process `pid` is alive or status is uncertain (fail-safe: never steal a live lock!)."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        OpenProcess = k32.OpenProcess
        OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        OpenProcess.restype = wintypes.HANDLE
        GetExitCodeProcess = k32.GetExitCodeProcess
        GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        GetExitCodeProcess.restype = wintypes.BOOL
        CloseHandle = k32.CloseHandle
        CloseHandle.argtypes = [wintypes.HANDLE]

        ctypes.set_last_error(0)
        h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            err = ctypes.get_last_error()
            return _classify_win32_open_process_error(int(err))
        try:
            ec = wintypes.DWORD(0)
            if not GetExitCodeProcess(h, ctypes.byref(ec)):
                return True  # Fail-safe: unknown -> assume alive
            return int(ec.value) == STILL_ACTIVE
        finally:
            CloseHandle(h)

    # POSIX (Linux / macOS)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # EPERM means process exists but owned by another UID -> ALIVE!
        return True
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
        return True


# ---------------------------------------------------------------------------
# 2. Supervisor Crash Recovery (S3-12, S3-31)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CrashRecoveryReport:
    """Audit record of monotonic crash recovery on ExecutionLedgerStore."""

    recovered_at: str
    burned_authorization_ids: tuple[str, ...]
    released_experiment_ids: tuple[str, ...]
    skipped_live_authorization_ids: tuple[str, ...]
    skipped_live_experiment_ids: tuple[str, ...]


def recover_stale_executions(
    ledger: ExecutionLedgerStore,
    *,
    recovered_at: str | None = None,
    pid_alive_fn: Callable[[int], bool] = is_os_pid_alive,
) -> CrashRecoveryReport:
    """Monotonically burn stale RESERVED/STARTED grants whose owner PID is dead and release dead locks.

    Guarantees:
    - Executes inside a single `BEGIN IMMEDIATE` SQLite transaction.
    - NEVER steals a lock or burns a grant whose owner PID is still alive.
    - NEVER resurrects or deletes any authorization record (`RESERVED|STARTED -> BURNED` only).
    - Releases `w5_s3_active_locks` ONLY where `owner_pid` is dead AND `owner_token` matches.
    """
    if not isinstance(ledger, ExecutionLedgerStore):
        raise TypeError("ledger must be an ExecutionLedgerStore instance")
    ts = recovered_at.strip() if isinstance(recovered_at, str) and recovered_at.strip() else _utc_now_iso()
    _parse_iso_utc(ts, "recovered_at")

    burned_auths: list[str] = []
    released_exps: list[str] = []
    skipped_auths: list[str] = []
    skipped_exps: list[str] = []

    with ledger._connect(write=True) as conn:
        stale_grants = conn.execute(
            "SELECT authorization_id, experiment_id, state, owner_pid, owner_token "
            "FROM w5_s3_authorizations WHERE state IN ('RESERVED', 'STARTED') ORDER BY authorization_id"
        ).fetchall()
        for row in stale_grants:
            aid = str(row["authorization_id"])
            exp_id = str(row["experiment_id"])
            pid = int(row["owner_pid"])
            tok = str(row["owner_token"])
            if pid_alive_fn(pid):
                skipped_auths.append(aid)
                continue
            conn.execute(
                "UPDATE w5_s3_authorizations SET state = 'BURNED', updated_at = ? "
                "WHERE authorization_id = ? AND owner_token = ? AND state IN ('RESERVED', 'STARTED')",
                (ts, aid, tok),
            )
            burned_auths.append(aid)
            cur_del = conn.execute(
                "DELETE FROM w5_s3_active_locks WHERE experiment_id = ? AND owner_token = ?",
                (exp_id, tok),
            )
            if cur_del.rowcount > 0:
                released_exps.append(exp_id)

        # Also clean up any orphaned dead active locks that no longer have a live owner PID
        remaining_locks = conn.execute(
            "SELECT experiment_id, owner_pid, owner_token FROM w5_s3_active_locks ORDER BY experiment_id"
        ).fetchall()
        for lrow in remaining_locks:
            exp_id = str(lrow["experiment_id"])
            pid = int(lrow["owner_pid"])
            tok = str(lrow["owner_token"])
            if pid_alive_fn(pid):
                skipped_exps.append(exp_id)
                continue
            cur_del = conn.execute(
                "DELETE FROM w5_s3_active_locks WHERE experiment_id = ? AND owner_token = ?",
                (exp_id, tok),
            )
            if cur_del.rowcount > 0 and exp_id not in released_exps:
                released_exps.append(exp_id)

    return CrashRecoveryReport(
        recovered_at=ts,
        burned_authorization_ids=tuple(burned_auths),
        released_experiment_ids=tuple(released_exps),
        skipped_live_authorization_ids=tuple(skipped_auths),
        skipped_live_experiment_ids=tuple(skipped_exps),
    )


# ---------------------------------------------------------------------------
# 3. End-to-End ControlledSandboxSupervisor (W5-S3-A + B/C + D)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SupervisedExecutionResult:
    """Complete verified output of ControlledSandboxSupervisor.execute_authorized_experiment."""

    execution_id: str
    experiment_id: str
    project_id: str
    authorization_id: str
    final_grant_state: str
    termination_reason: str
    exit_status: int
    execution_succeeded: bool
    execution_receipt: Mapping[str, Any]
    raw_provenance_receipt: str
    telemetry_envelope: Mapping[str, Any]
    verified_dag: VerifiedReceiptDAGResult
    sandbox_result: LinuxSandboxExecutionResult | WindowsSandboxExecutionResult
    proposed_state: str = "EXECUTED"
    state_committed: bool = False


class ControlledSandboxSupervisor:
    """End-to-end fail-closed W5-S3 Supervisor uniting Auth/Ledger/Receipt DAG with Linux/Windows OS sandboxes."""

    def __init__(
        self,
        *,
        ledger: ExecutionLedgerStore,
        trust_bundle: TrustBundle,
        tool_registry: ToolAllowlistRegistry,
        platform_policy: PlatformResourcePolicy,
        audience: str,
        executor_id: str,
        attestor_id: str,
        attestor_key_id: str,
        attestor_private_key_seed_hex: str,
        provenance_issuer_id: str,
        provenance_issuer_private_key_seed_hex: str,
        sandbox_backend: LinuxSandboxBackend | WindowsSandboxBackend | None = None,
        clock: Callable[[], str] = _utc_now_iso,
    ) -> None:
        if not isinstance(ledger, ExecutionLedgerStore):
            raise TypeError("ledger must be an ExecutionLedgerStore")
        if not isinstance(trust_bundle, TrustBundle):
            raise TypeError("trust_bundle must be a TrustBundle")
        if not isinstance(tool_registry, ToolAllowlistRegistry):
            raise TypeError("tool_registry must be a ToolAllowlistRegistry")
        if not isinstance(platform_policy, PlatformResourcePolicy):
            raise TypeError("platform_policy must be a PlatformResourcePolicy")
        if not callable(clock):
            raise TypeError("clock must be a callable returning an RFC 3339 UTC timestamp")
        self.ledger = ledger
        self.trust_bundle = trust_bundle
        self.tool_registry = tool_registry
        self.platform_policy = platform_policy
        self.audience = audience
        self.executor_id = executor_id
        self.attestor_id = attestor_id
        self.attestor_key_id = attestor_key_id
        self._attestor_priv = attestor_private_key_seed_hex
        self.provenance_issuer_id = provenance_issuer_id
        self._prov_priv = provenance_issuer_private_key_seed_hex
        self._clock = clock
        if sandbox_backend is not None:
            self.sandbox_backend: LinuxSandboxBackend | WindowsSandboxBackend = sandbox_backend
        elif sys.platform == "win32":
            self.sandbox_backend = WindowsSandboxBackend(platform_policy=platform_policy)
        else:
            self.sandbox_backend = LinuxSandboxBackend(platform_policy=platform_policy)

    def execute_authorized_experiment(
        self,
        *,
        execution_id: str,
        authorization: Mapping[str, Any],
        manifest: Mapping[str, Any],
        experiment_spec: Mapping[str, Any],
        dataset_source_dir: Path | str,
        reference_time: str | None = None,
        pre_spawn_reference_time: str | None = None,
        expected_sandbox_policy_digest: str | None = None,
        expected_attestor_policy_digest: str | None = None,
        expected_authorization_policy_digest: str | None = None,
        critic_id: str = "W5-CRITIC-PENDING",
        author_id: str = "W5-PLANNER-S3",
    ) -> SupervisedExecutionResult:
        """Production entry: verify auth+binding, reserve grant+lock, run allowlisted tool in OS sandbox, verify Receipt DAG."""
        return self._execute_supervised(
            execution_id=execution_id,
            authorization=authorization,
            manifest=manifest,
            experiment_spec=experiment_spec,
            dataset_source_dir=dataset_source_dir,
            reference_time=reference_time,
            pre_spawn_reference_time=pre_spawn_reference_time,
            expected_sandbox_policy_digest=expected_sandbox_policy_digest,
            expected_attestor_policy_digest=expected_attestor_policy_digest,
            expected_authorization_policy_digest=expected_authorization_policy_digest,
            critic_id=critic_id,
            author_id=author_id,
            conformance_probe_id=None,
            conformance_probe_params=None,
        )

    def execute_authorized_conformance_probe(
        self,
        *,
        execution_id: str,
        authorization: Mapping[str, Any],
        manifest: Mapping[str, Any],
        experiment_spec: Mapping[str, Any],
        dataset_source_dir: Path | str,
        probe_id: str,
        reference_time: str | None = None,
        probe_params: Mapping[str, Any] | None = None,
        pre_spawn_reference_time: str | None = None,
        expected_sandbox_policy_digest: str | None = None,
        expected_attestor_policy_digest: str | None = None,
        expected_authorization_policy_digest: str | None = None,
    ) -> SupervisedExecutionResult:
        """Conformance test entry running a closed static OS probe through the exact same auth/ledger/DAG lifecycle."""
        return self._execute_supervised(
            execution_id=execution_id,
            authorization=authorization,
            manifest=manifest,
            experiment_spec=experiment_spec,
            dataset_source_dir=dataset_source_dir,
            reference_time=reference_time,
            pre_spawn_reference_time=pre_spawn_reference_time,
            expected_sandbox_policy_digest=expected_sandbox_policy_digest,
            expected_attestor_policy_digest=expected_attestor_policy_digest,
            expected_authorization_policy_digest=expected_authorization_policy_digest,
            critic_id="W5-CRITIC-PENDING",
            author_id="W5-PLANNER-S3",
            conformance_probe_id=probe_id,
            conformance_probe_params=probe_params,
        )

    def _execute_supervised(
        self,
        *,
        execution_id: str,
        authorization: Mapping[str, Any],
        manifest: Mapping[str, Any],
        experiment_spec: Mapping[str, Any],
        dataset_source_dir: Path | str,
        reference_time: str | None,
        pre_spawn_reference_time: str | None,
        expected_sandbox_policy_digest: str | None,
        expected_attestor_policy_digest: str | None,
        expected_authorization_policy_digest: str | None,
        critic_id: str,
        author_id: str,
        conformance_probe_id: str | None,
        conformance_probe_params: Mapping[str, Any] | None,
    ) -> SupervisedExecutionResult:
        # 1. Pre-launch fail-closed verification #1 (upon receipt; zero ledger mutation, zero process spawn on failure!)
        receipt_ts = (
            reference_time.strip()
            if isinstance(reference_time, str) and reference_time.strip()
            else self._clock()
        )
        receipt_dt = _parse_iso_utc(receipt_ts, "reference_time")
        verified_auth: VerifiedAuthorizationResult = verify_execution_authorization(
            authorization=authorization,
            manifest=manifest,
            experiment_spec=experiment_spec,
            tool_registry=self.tool_registry,
            trust_bundle=self.trust_bundle,
            platform_policy=self.platform_policy,
            expected_audience=self.audience,
            expected_executor_id=self.executor_id,
            expected_attestor_id=self.attestor_id,
            reference_time=receipt_ts,
            expected_dataset_manifest_digest=str(manifest["dataset_manifest_digest"]),
            expected_sandbox_policy_digest=expected_sandbox_policy_digest,
            expected_resource_policy_digest=self.platform_policy.digest(),
            expected_attestor_policy_digest=expected_attestor_policy_digest,
            expected_authorization_policy_digest=expected_authorization_policy_digest,
        )

        exp_id = verified_auth.experiment_id
        proj_id = verified_auth.project_id
        owner_token = secrets.token_hex(16)
        owner_pid = os.getpid()

        # 2. Atomic single-use reservation + single-active experiment lock (S3-10, S3-11, S3-28)
        self.ledger.reserve_authorization_and_lock(
            verified_auth=verified_auth,
            experiment_id=exp_id,
            project_id=proj_id,
            execution_id=execution_id,
            owner_pid=owner_pid,
            owner_token=owner_token,
            reserved_at=receipt_ts,
        )

        grant_finalized = False
        try:
            # 3a. Mandatory second timestamp + revocation check immediately before spawn (Section 3.2):
            # NEVER falls back to stale `reference_time`; always queries a fresh clock reading unless an explicit
            # `pre_spawn_reference_time` is provided, and rejects clock regression (`spawn_dt < receipt_dt`)!
            if pre_spawn_reference_time is not None:
                if not isinstance(pre_spawn_reference_time, str) or not pre_spawn_reference_time.strip():
                    raise ValueError("pre_spawn_reference_time must be a non-empty RFC 3339 UTC timestamp")
                spawn_check_ts = pre_spawn_reference_time.strip()
            else:
                spawn_check_ts = self._clock()
            spawn_dt = self.trust_bundle.assert_fresh(reference_time=spawn_check_ts)
            if spawn_dt < receipt_dt:
                raise PermissionError(
                    "pre_spawn_clock_regression: pre-spawn timestamp precedes initial authorization receipt time"
                )
            self.trust_bundle.resolve_authorizer_pubkey(
                agent_id=str(authorization["issued_by"]),
                key_id=str(authorization["key_id"]),
                authorization_id=verified_auth.authorization_id,
            )
            self.trust_bundle.resolve_attestor_pubkey(
                agent_id=self.attestor_id,
                key_id=self.attestor_key_id,
            )
            auth_exp_dt = _parse_iso_utc(str(authorization["expires_at"]), "authorization.expires_at")
            if spawn_dt > auth_exp_dt:
                raise PermissionError("authorization_expired_before_spawn: grant expired between receipt and spawn")

            # 3b. Monotonic RESERVED -> STARTED immediately before launching OS sandbox
            self.ledger.transition_grant_state(
                authorization_id=verified_auth.authorization_id,
                new_state="STARTED",
                owner_token=owner_token,
                updated_at=_utc_now_iso(),
            )

            # 4. Execute strictly inside real OS-enforced sandbox backend
            if conformance_probe_id is not None:
                sb_res = self.sandbox_backend.run_conformance_probe(
                    probe_id=conformance_probe_id,
                    dataset_source_dir=dataset_source_dir,
                    expected_dataset_fingerprint=str(manifest["dataset_fingerprint"]),
                    effective_limits=verified_auth.effective_limits,
                    probe_params=conformance_probe_params,
                )
            else:
                sb_res = self.sandbox_backend.execute_allowlisted_tool(
                    tool_id=str(manifest["tool_id"]),
                    tool_parameters=manifest["tool_parameters"],
                    seed=int(experiment_spec["seed"]),
                    dataset_source_dir=dataset_source_dir,
                    expected_dataset_fingerprint=str(manifest["dataset_fingerprint"]),
                    effective_limits=verified_auth.effective_limits,
                )

            # 5. Emit strict 3-step acyclic Receipt DAG (Step 1: Telemetry -> Step 2: Provenance -> Step 3: Receipt)
            telem_bundle = sb_res.verified_artifact_bundle if sb_res.execution_succeeded else None
            out_bytes_sum = sum(len(b) for b in sb_res.output_artifacts.values())
            telemetry = sign_execution_telemetry_envelope(
                execution_id=execution_id,
                experiment_id=exp_id,
                project_id=proj_id,
                executor_id=self.executor_id,
                attestor_id=self.attestor_id,
                authorization_id=verified_auth.authorization_id,
                nonce=verified_auth.nonce,
                authorization_digest=verified_auth.authorization_digest,
                experiment_spec_digest=str(manifest["experiment_spec_digest"]),
                protocol_digest=str(manifest["protocol_digest"]),
                tool_registry_digest=str(manifest["tool_registry_digest"]),
                execution_request_digest=verified_auth.execution_request_digest,
                sandbox_policy_digest=str(manifest["sandbox_policy_digest"]),
                resource_policy_digest=str(manifest["resource_policy_digest"]),
                attestor_policy_digest=str(manifest["attestor_policy_digest"]),
                input_digest=sb_res.input_digest,
                output_digest=sb_res.output_digest,
                termination_reason=sb_res.termination_reason,
                exit_status=sb_res.exit_status,
                execution_succeeded=sb_res.execution_succeeded,
                started_at=sb_res.started_at,
                finished_at=sb_res.finished_at,
                resource_usage={
                    "wall_seconds": sb_res.wall_seconds,
                    "cpu_seconds": sb_res.cpu_seconds,
                    "peak_memory_mb": 0.0,
                    "output_bytes": out_bytes_sum,
                    "artifact_count": len(sb_res.artifact_manifests),
                },
                artifact_manifests=[dict(m) for m in sb_res.artifact_manifests],
                authorization_verification_result={
                    "verified": True,
                    "key_id": str(authorization["key_id"]),
                    "trust_bundle_version": self.trust_bundle.trust_bundle_version,
                    "revocation_snapshot_version": self.trust_bundle.revocation_snapshot_version,
                    "checked_at": verified_auth.checked_at,
                },
                sandbox_capability_report=sb_res.sandbox_capability_report,
                key_id=self.attestor_key_id,
                attestor_private_key_seed_hex=self._attestor_priv,
                verified_artifact_bundle=telem_bundle,
            )

            raw_prov = build_evidence_provenance_receipt(
                project_id=proj_id,
                subject=exp_id,
                predicate=(
                    "sandbox_execution_completed"
                    if sb_res.execution_succeeded
                    else f"sandbox_execution_{sb_res.termination_reason.lower()}"
                ),
                executor_id=self.executor_id,
                critic_id=critic_id,
                author_id=author_id,
                evidence_payload={
                    "execution_id": execution_id,
                    "experiment_id": exp_id,
                    "project_id": proj_id,
                    "executor_id": self.executor_id,
                    "attestor_id": self.attestor_id,
                    "input_digest": sb_res.input_digest,
                    "output_digest": sb_res.output_digest,
                    "execution_telemetry_envelope_sha256": jcs_sha256(telemetry),
                },
                issuer_agent_id=self.provenance_issuer_id,
                issuer_private_key_seed_hex=self._prov_priv,
                issued_at=sb_res.finished_at,
            )

            tool_entry = self.tool_registry.resolve_active_tool(str(manifest["tool_id"]))
            exec_receipt = {
                "contract": "factory.w5.execution-receipt",
                "contract_version": 1,
                "execution_id": execution_id,
                "experiment_id": exp_id,
                "project_id": proj_id,
                "executor_id": self.executor_id,
                "tool_identity": {
                    "tool_id": tool_entry.tool_id,
                    "version": tool_entry.version,
                    "code_revision": tool_entry.code_revision,
                },
                "input_digest": sb_res.input_digest,
                "output_digest": sb_res.output_digest,
                "environment_manifest": {
                    "os": str(sb_res.sandbox_capability_report["os"]),
                    "runtime": f"python-{sys.version_info.major}.{sys.version_info.minor}-{sb_res.sandbox_capability_report['backend_id']}",
                    "seed": int(experiment_spec["seed"]),
                    "sandbox_mode": str(verified_auth.effective_limits.sandbox_mode),
                },
                "started_at": sb_res.started_at,
                "finished_at": sb_res.finished_at,
                "exit_status": sb_res.exit_status,
                "evidence_provenance_receipt_sha256": hashlib.sha256(raw_prov.encode("utf-8")).hexdigest(),
            }

            # 6. Independently verify the entire acyclic 3-step Receipt DAG (with staged input + output bytes!)
            exp_in_artifacts: Mapping[str, bytes] | None = None
            exp_out_artifacts: Mapping[str, bytes] | None = None
            if sb_res.execution_succeeded and sb_res.verified_artifact_bundle is not None:
                exp_in_artifacts = _read_verified_dataset_bytes_safe(
                    Path(dataset_source_dir),
                    max_input_bytes=verified_auth.effective_limits.max_input_bytes,
                    max_single_file_bytes=self.platform_policy.max_single_file_bytes,
                )
                exp_out_artifacts = sb_res.output_artifacts

            verified_dag = verify_execution_receipt_dag(
                execution_receipt=exec_receipt,
                raw_provenance_receipt=raw_prov,
                telemetry_envelope=telemetry,
                trust_bundle=self.trust_bundle,
                reference_time=spawn_check_ts,
                expected_project_id=proj_id,
                expected_experiment_id=exp_id,
                expected_executor_id=self.executor_id,
                expected_attestor_id=self.attestor_id,
                expected_provenance_issuer_id=self.provenance_issuer_id,
                expected_experiment_spec_digest=str(manifest["experiment_spec_digest"]),
                expected_protocol_digest=str(manifest["protocol_digest"]),
                expected_tool_registry_digest=str(manifest["tool_registry_digest"]),
                expected_authorization_digest=verified_auth.authorization_digest,
                expected_input_digest=str(manifest["dataset_fingerprint"]),
                expected_input_artifacts=exp_in_artifacts,
                expected_output_artifacts=exp_out_artifacts,
            )

            # 7. Persist verified receipt and finalize monotonic grant state (CONSUMED vs BURNED) + release lock
            final_state = "CONSUMED" if verified_dag.execution_succeeded else "BURNED"
            self.ledger.record_verified_receipt(verified_dag=verified_dag, recorded_at=sb_res.finished_at)
            self.ledger.transition_grant_state(
                authorization_id=verified_auth.authorization_id,
                new_state=final_state,
                owner_token=owner_token,
                updated_at=_utc_now_iso(),
                release_experiment_id=exp_id,
            )
            grant_finalized = True

            return SupervisedExecutionResult(
                execution_id=execution_id,
                experiment_id=exp_id,
                project_id=proj_id,
                authorization_id=verified_auth.authorization_id,
                final_grant_state=final_state,
                termination_reason=verified_dag.termination_reason,
                exit_status=verified_dag.exit_status,
                execution_succeeded=verified_dag.execution_succeeded,
                execution_receipt=exec_receipt,
                raw_provenance_receipt=raw_prov,
                telemetry_envelope=telemetry,
                verified_dag=verified_dag,
                sandbox_result=sb_res,
                proposed_state="EXECUTED",
                state_committed=False,
            )
        finally:
            if not grant_finalized:
                try:
                    self.ledger.transition_grant_state(
                        authorization_id=verified_auth.authorization_id,
                        new_state="BURNED",
                        owner_token=owner_token,
                        updated_at=_utc_now_iso(),
                        release_experiment_id=exp_id,
                    )
                except Exception:
                    pass


def _read_verified_dataset_bytes_safe(
    root: Path,
    *,
    max_input_bytes: int,
    max_single_file_bytes: int,
) -> dict[str, bytes]:
    """Read dataset bytes via OS-specific race-resistant handle/descriptor traversal (zero symlink/junction following)."""
    if sys.platform == "win32":
        return _collect_regular_files_windows_handles(
            root,
            max_total_bytes=max_input_bytes,
            max_single_file_bytes=max_single_file_bytes,
            max_files=1024,
            copy_to_dir=None,
        )
    collected, _ = _collect_regular_files_descriptor_relative(
        root,
        max_total_bytes=max_input_bytes,
        max_single_file_bytes=max_single_file_bytes,
        max_files=1024,
        copy_to_dir=None,
    )
    return collected


# ---------------------------------------------------------------------------
# 4. Structured Section 9 Conformance Evidence Matrix Report (S3-01..S3-32)
# ---------------------------------------------------------------------------


def _git_cmd_prefix(repo_root: Path) -> list[str]:
    """Return the exact git command prefix for `repo_root` (supporting Windows-created worktrees under WSL)."""
    root = repo_root.resolve()
    if sys.platform != "win32":
        dot_git = root / ".git"
        if dot_git.is_file():
            text = dot_git.read_text(encoding="utf-8").strip()
            if text.startswith("gitdir:"):
                raw_dir = text.split(":", 1)[1].strip()
                m = re.match(r"^([A-Za-z]):[\\/](.*)$", raw_dir)
                if m is not None:
                    wsl_gitdir = Path(f"/mnt/{m.group(1).lower()}/{m.group(2).replace(chr(92), '/')}")
                    if wsl_gitdir.exists():
                        return [
                            "git",
                            f"--git-dir={wsl_gitdir}",
                            f"--work-tree={root}",
                            "-c",
                            "core.autocrlf=true",
                        ]
    return ["git", "-C", str(root)]


def resolve_git_head_sha(repo_root: Path | str) -> str:
    """Resolve the exact 40-char lowercase git HEAD SHA of `repo_root` (fail-closed)."""
    root = Path(repo_root).resolve()
    cmd = _git_cmd_prefix(root) + ["rev-parse", "HEAD"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"failed to resolve git HEAD in {root}: {proc.stderr.strip()}")
    sha = proc.stdout.strip().lower()
    if not _GIT_SHA40_RE.fullmatch(sha):
        raise ValueError(f"invalid git HEAD SHA resolved from {root}: {sha!r}")
    return sha


def verify_git_worktree_clean(repo_root: Path | str) -> str:
    """Fail closed if `repo_root` has any uncommitted tracked changes or untracked Python files; return exact HEAD SHA."""
    root = Path(repo_root).resolve()
    head_sha = resolve_git_head_sha(root)
    prefix = _git_cmd_prefix(root)

    # 1. Zero uncommitted modifications/staged changes/deletions across ALL tracked files in the repository
    st_tracked = subprocess.run(
        prefix + ["status", "--porcelain", "--untracked-files=no"],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if st_tracked.returncode != 0:
        raise RuntimeError(f"git status failed in {root}: {st_tracked.stderr.strip()}")
    dirty_lines = [ln for ln in st_tracked.stdout.splitlines() if ln.strip()]
    if dirty_lines:
        raise ValueError(
            f"dirty_git_worktree: uncommitted tracked modifications present at HEAD {head_sha}: {dirty_lines[:5]!r}"
        )

    # 2. Zero untracked Python source files inside `scientific_center/` or `tests/` (excluding __pycache__/)
    st_untracked = subprocess.run(
        prefix + ["status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if st_untracked.returncode != 0:
        raise RuntimeError(f"git untracked scan failed in {root}: {st_untracked.stderr.strip()}")
    rogue_py: list[str] = []
    for ln in st_untracked.stdout.splitlines():
        if not ln.startswith("?? "):
            continue
        rel = ln[3:].strip().replace("\\", "/")
        if "__pycache__/" in rel or rel.endswith(".pyc"):
            continue
        if rel.endswith(".py") and (rel.startswith("scientific_center/") or rel.startswith("tests/")):
            rogue_py.append(rel)
    if rogue_py:
        raise ValueError(
            f"dirty_git_worktree: untracked Python files present in source/test trees: {rogue_py[:5]!r}"
        )
    return head_sha


def _read_git_head_blob_bytes(repo_root: Path, rel_path: str, head_sha: str) -> bytes:
    """Read the exact committed blob bytes for `head_sha:rel_path` from the Git object database (fail-closed)."""
    prefix = _git_cmd_prefix(repo_root)
    proc = subprocess.run(
        prefix + ["show", f"{head_sha}:{rel_path}"],
        capture_output=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        err_msg = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"git_blob_missing: {head_sha}:{rel_path!r} not in Git tree ({err_msg})")
    return proc.stdout


def _disk_bytes_match_git_blob(disk_bytes: bytes, blob_bytes: bytes) -> bool:
    """Return True iff `disk_bytes` matches committed `blob_bytes` exactly (allowing only pure LF->CRLF Windows checkout)."""
    if disk_bytes == blob_bytes:
        return True
    if b"\r" not in blob_bytes and disk_bytes.replace(b"\r\n", b"\n") == blob_bytes:
        return True
    return False


def verify_evidence_artifact(
    evidence_artifact: str,
    *,
    repo_root: Path | str,
    expected_sha256: str | None = None,
    verify_git_blob: bool = True,
) -> str:
    """Verify `evidence_artifact` (`rel/path.py::ClassName.test_method`) exists, matches Git HEAD blob, and contains AST symbol."""
    if not isinstance(evidence_artifact, str):
        raise ValueError("evidence_artifact must be a string")
    m = _EVIDENCE_ARTIFACT_NODE_RE.fullmatch(evidence_artifact.strip())
    if m is None:
        raise ValueError(
            f"evidence_artifact must match '<rel_path.py>::<ClassName>.<method_name>', got {evidence_artifact!r}"
        )
    rel_path = m.group("rel_path")
    cls_name = m.group("cls")
    method_name = m.group("method")
    if rel_path.startswith("/") or ".." in Path(rel_path).parts:
        raise ValueError(f"evidence_artifact path escapes repository root: {rel_path!r}")

    root = Path(repo_root).resolve()
    target = (root / rel_path).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"evidence_artifact resolves outside repository root: {rel_path!r}") from exc
    if not target.is_file():
        raise ValueError(f"evidence_artifact file does not exist: {rel_path!r}")

    disk_bytes = target.read_bytes()
    if verify_git_blob:
        head_sha = resolve_git_head_sha(root)
        blob_bytes = _read_git_head_blob_bytes(root, rel_path, head_sha)
        if not _disk_bytes_match_git_blob(disk_bytes, blob_bytes):
            raise ValueError(
                f"working_tree_file_differs_from_git_head_blob: {rel_path!r} on disk does not match committed {head_sha}"
            )
        canonical_bytes = blob_bytes
    else:
        canonical_bytes = disk_bytes

    actual_sha = hashlib.sha256(canonical_bytes).hexdigest()
    if expected_sha256 is not None:
        if not isinstance(expected_sha256, str) or not _SHA256_HEX_RE.fullmatch(expected_sha256):
            raise ValueError(f"expected_sha256 must be 64-char lowercase hex, got {expected_sha256!r}")
        if actual_sha != expected_sha256:
            raise ValueError(
                f"evidence_artifact SHA-256 mismatch for {rel_path!r}: expected {expected_sha256}, actual {actual_sha}"
            )

    tree = ast.parse(canonical_bytes.decode("utf-8"), filename=str(target))
    found_method = False
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == cls_name:
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name == method_name:
                    found_method = True
                    break
            break
    if not found_method:
        raise ValueError(
            f"evidence_artifact symbol not found: {cls_name}.{method_name} in {rel_path!r}"
        )
    return actual_sha


@dataclass(frozen=True)
class ConformanceEvidenceRecord:
    """Single mandatory Section 9 conformance test evidence record."""

    criterion_id: str
    attack_scenario: str
    test_input: str
    expected_invariant: str
    observed_outcome: str
    evidence_artifact: str
    evidence_sha256: str
    platform: str
    environment_limitations: str
    passed: bool

    def __post_init__(self) -> None:
        if not isinstance(self.criterion_id, str) or not _CRITERION_ID_RE.fullmatch(self.criterion_id):
            raise ValueError(f"invalid S3 criterion_id: {self.criterion_id!r}")
        for attr in (
            "attack_scenario",
            "test_input",
            "expected_invariant",
            "observed_outcome",
            "evidence_artifact",
            "platform",
            "environment_limitations",
        ):
            val = getattr(self, attr)
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"ConformanceEvidenceRecord.{attr} must be a non-empty string")
        if _EVIDENCE_ARTIFACT_NODE_RE.fullmatch(self.evidence_artifact.strip()) is None:
            raise ValueError(
                f"ConformanceEvidenceRecord.evidence_artifact must match '<rel_path.py>::<ClassName>.<method_name>', "
                f"got {self.evidence_artifact!r}"
            )
        if not isinstance(self.evidence_sha256, str) or not _SHA256_HEX_RE.fullmatch(self.evidence_sha256):
            raise ValueError(
                f"ConformanceEvidenceRecord.evidence_sha256 must be 64-char lowercase hex, got {self.evidence_sha256!r}"
            )
        if not isinstance(self.passed, bool):
            raise ValueError("ConformanceEvidenceRecord.passed must be boolean")

    def to_dict(self) -> dict[str, Any]:
        return {
            "criterion_id": self.criterion_id,
            "attack_scenario": self.attack_scenario,
            "test_input": self.test_input,
            "expected_invariant": self.expected_invariant,
            "observed_outcome": self.observed_outcome,
            "evidence_artifact": self.evidence_artifact,
            "evidence_sha256": self.evidence_sha256,
            "platform": self.platform,
            "environment_limitations": self.environment_limitations,
            "passed": self.passed,
        }


def _canonical_artifact_map(platform_name: str) -> dict[str, str]:
    """Return the frozen canonical Section 9 mapping `{criterion_id: evidence_artifact}` for `platform_name`."""
    return {
        spec["criterion_id"]: spec["evidence_artifact"]
        for spec in build_default_s3_criterion_specs(platform_name)
    }


def _validate_records_against_canonical_matrix(
    records: list[dict[str, Any]],
    *,
    platform_name: str,
) -> str:
    """Fail closed if any criterion is mapped to a non-canonical test node; return canonical mapping JCS digest."""
    expected_map = _canonical_artifact_map(platform_name)
    for rec in records:
        cid = str(rec["criterion_id"])
        art = str(rec["evidence_artifact"])
        expected_art = expected_map.get(cid)
        if expected_art is None or art != expected_art:
            raise ValueError(
                f"non_canonical_conformance_matrix: criterion {cid!r} must map to canonical artifact "
                f"{expected_art!r}, got {art!r}"
            )
    return jcs_sha256(expected_map)


def build_conformance_evidence_report(
    records: tuple[ConformanceEvidenceRecord, ...] | list[ConformanceEvidenceRecord],
    *,
    generated_at: str,
    git_revision: str,
    platform: str,
    repo_root: Path | str | None = None,
    require_complete_matrix: bool = True,
) -> dict[str, Any]:
    """Assemble and validate a Section 9 W5-S3 conformance evidence report from caller-supplied records.

    Fail-closed security invariants (P1-2a, P1-2b, P1-2c):
    - This builder NEVER accepts an execution proof parameter and NEVER sets `live_execution_verified=True`
      or `all_passed=True`. Caller-supplied `ConformanceEvidenceRecord` objects are unexecuted claims; ONLY
      `execute_conformance_evidence_matrix()` can execute the canonical matrix live and emit `all_passed=True`.
    - When `repo_root` is provided:
      1. The Git worktree MUST be clean (`verify_git_worktree_clean(repo_root)`) and `git_revision` MUST
         equal actual `HEAD`.
      2. EVERY record MUST map to the frozen canonical Section 9 test node for `(criterion_id, platform)`.
      3. EVERY record's `evidence_artifact` MUST exist on disk, match the committed Git `HEAD` blob, match
         `evidence_sha256`, and contain the exact AST symbol.
    """
    if not isinstance(generated_at, str) or not generated_at.strip():
        raise ValueError("generated_at must be a non-empty RFC 3339 UTC timestamp")
    _parse_iso_utc(generated_at.strip(), "generated_at")
    if not isinstance(git_revision, str) or not _GIT_SHA40_RE.fullmatch(git_revision.strip()):
        raise ValueError(f"git_revision must be a 40-char lowercase hex SHA, got {git_revision!r}")
    if not isinstance(platform, str) or not platform.strip():
        raise ValueError("platform must be a non-empty string")
    rev_clean = git_revision.strip()
    plat_clean = platform.strip()

    seen: set[str] = set()
    serialized: list[dict[str, Any]] = []
    evidence_verified = repo_root is not None

    if repo_root is not None:
        actual_head = verify_git_worktree_clean(repo_root)
        if rev_clean != actual_head:
            raise ValueError(
                f"git_revision_mismatch: report git_revision {rev_clean!r} does not match actual HEAD {actual_head!r}"
            )

    for rec in records:
        if not isinstance(rec, ConformanceEvidenceRecord):
            raise TypeError("records must contain ConformanceEvidenceRecord instances")
        if rec.criterion_id in seen:
            raise ValueError(f"duplicate criterion_id in conformance report: {rec.criterion_id!r}")
        if repo_root is not None:
            verify_evidence_artifact(
                rec.evidence_artifact,
                repo_root=repo_root,
                expected_sha256=rec.evidence_sha256,
                verify_git_blob=True,
            )
        seen.add(rec.criterion_id)
        serialized.append(rec.to_dict())
    serialized.sort(key=lambda r: r["criterion_id"])

    if repo_root is not None:
        _validate_records_against_canonical_matrix(serialized, platform_name=plat_clean)

    missing = sorted(_ALL_32_CRITERIA - seen)
    if require_complete_matrix and missing:
        raise ValueError(f"incomplete_conformance_matrix: missing criteria {missing!r}")

    passed_count = sum(1 for r in serialized if r["passed"])
    body: dict[str, Any] = {
        "contract": "factory.w5.s3-conformance-report",
        "contract_version": 1,
        "generated_at": generated_at.strip(),
        "git_revision": rev_clean,
        "platform": plat_clean,
        "total_criteria": len(serialized),
        "passed_criteria": passed_count,
        "failed_criteria": len(serialized) - passed_count,
        "evidence_verified": evidence_verified,
        "live_execution_verified": False,
        "all_passed": False,
        "external_anti_rollback": False,
        "records": serialized,
    }
    report = dict(body)
    report["report_digest"] = jcs_sha256(body)
    return report


def build_default_s3_criterion_specs(platform_name: str | None = None) -> tuple[dict[str, str], ...]:
    """Return the exact Section 9 `S3-01`–`S3-32` specification mapped to real unittest nodes for `platform_name`."""
    plat = (platform_name or ("windows" if sys.platform == "win32" else sys.platform)).strip().lower()
    is_win = plat == "windows" or plat == "win32"

    s3a_auth = "tests/test_w5_s3a_execution_auth.py::TestW5S3AAuthorizationAndBinding"
    s3a_ledger = "tests/test_w5_s3a_execution_auth.py::TestW5S3APersistentLedgerAndReceiptDAG"
    s3d_core = "tests/test_w5_s3d_lifecycle_recovery_conformance.py::TestW5S3DMultiprocessRaceRecoveryAndConformance"
    s3d_e2e = "tests/test_w5_s3d_lifecycle_recovery_conformance.py::TestW5S3DEndToEndSupervisedExecution"

    if is_win:
        os_nodes = {
            "S3-22": "tests/test_w5_s3c_windows_sandbox.py::TestW5S3CWindowsOSIsolation.test_s3_22_live_windows_appcontainer_and_job_object_probe_passes",
            "S3-23": "tests/test_w5_s3c_windows_sandbox.py::TestW5S3CWindowsOSIsolation.test_s3_23_outbound_network_blocked_by_windows_appcontainer",
            "S3-24": "tests/test_w5_s3c_windows_sandbox.py::TestW5S3CWindowsOSIsolation.test_s3_19_s3_24_handle_staging_blocks_ntfs_junctions_hardlinks_and_tamper",
            "S3-25": "tests/test_w5_s3c_windows_sandbox.py::TestW5S3CWindowsOSIsolation.test_s3_25_writes_to_ro_dataset_and_outside_output_blocked_by_windows_acls",
            "S3-26": "tests/test_w5_s3c_windows_sandbox.py::TestW5S3CWindowsOSIsolation.test_s3_26_wall_clock_timeout_terminates_entire_job_object",
            "S3-27": "tests/test_w5_s3c_windows_sandbox.py::TestW5S3CWindowsOSIsolation.test_s3_27_job_memory_pids_aggregate_cpu_and_runtime_disk_quota_enforced",
        }
        os_lim = "Windows AppContainer + Win32 Job Object under ci_same_host_supervisor trust tier; no hardware TEE"
    else:
        os_nodes = {
            "S3-22": "tests/test_w5_s3b_linux_sandbox.py::TestW5S3BLinuxOSIsolation.test_s3_22_live_linux_bwrap_capability_probe_passes",
            "S3-23": "tests/test_w5_s3b_linux_sandbox.py::TestW5S3BLinuxOSIsolation.test_s3_23_outbound_network_blocked_by_linux_netns",
            "S3-24": "tests/test_w5_s3b_linux_sandbox.py::TestW5S3BLinuxOSIsolation.test_s3_19_s3_24_descriptor_relative_staging_blocks_symlinks_hardlinks_fifos_and_tamper",
            "S3-25": "tests/test_w5_s3b_linux_sandbox.py::TestW5S3BLinuxOSIsolation.test_s3_25_writes_outside_output_dir_and_to_ro_dataset_blocked_by_os",
            "S3-26": "tests/test_w5_s3b_linux_sandbox.py::TestW5S3BLinuxOSIsolation.test_s3_26_wall_clock_timeout_kills_entire_process_tree",
            "S3-27": "tests/test_w5_s3b_linux_sandbox.py::TestW5S3BLinuxOSIsolation.test_s3_27_memory_cpu_and_output_quota_limits_enforced_by_os",
        }
        os_lim = "Linux bubblewrap mount/net/pid/ipc/uts namespaces + /proc monitor under ci_same_host_supervisor trust tier; no hardware TEE"

    default_lim = "ci_same_host_supervisor trust tier; hardware TEE unavailable on standard CI runners"
    s3_13_lim = "Local SQLite anti-replay without external anti-rollback service (external_anti_rollback=False)"

    rows: list[tuple[str, str, str, str, str, str]] = [
        ("S3-01", "Valid Ed25519 signature + fresh TrustBundle", "Signed ExecutionAuthorization v1 + pinned authorizer key", "Grant accepted with exact binding", f"{s3a_auth}.test_s3_01_valid_authorization_and_s3_02_single_field_tamper", default_lim),
        ("S3-02", "Single-field mutation of signed ExecutionAuthorization v1", "Signed grant with single mutated field", "Ed25519 signature verification fails closed", f"{s3a_auth}.test_s3_01_valid_authorization_and_s3_02_single_field_tamper", default_lim),
        ("S3-03", "Unknown or unpinned authorizer key", "Grant signed by unpinned key_id", "Fail-closed PermissionError reject", f"{s3a_auth}.test_s3_03_to_s3_09_key_revocation_time_roles_and_recipient_binding", default_lim),
        ("S3-04", "Revoked authorizer key_id or pubkey", "Grant signed by key listed in TrustBundle revocations", "Fail-closed PermissionError reject", f"{s3a_auth}.test_s3_03_to_s3_09_key_revocation_time_roles_and_recipient_binding", default_lim),
        ("S3-05", "Revoked authorization_id under valid key", "Grant whose authorization_id is revoked", "Fail-closed PermissionError reject", f"{s3a_auth}.test_s3_03_to_s3_09_key_revocation_time_roles_and_recipient_binding", default_lim),
        ("S3-06", "Expired grant (now > expires_at)", "Grant evaluated after expires_at", "Fail-closed PermissionError reject", f"{s3a_auth}.test_s3_03_to_s3_09_key_revocation_time_roles_and_recipient_binding", default_lim),
        ("S3-07", "Grant issued_at beyond allowed future clock skew", "Grant with future issued_at > skew", "Fail-closed PermissionError reject", f"{s3a_auth}.test_s3_03_to_s3_09_key_revocation_time_roles_and_recipient_binding", default_lim),
        ("S3-08", "Role-separation violation (Authorizer/Executor/Attestor overlap)", "Grant where issued_by/executor_id/attestor_id collide", "Fail-closed PermissionError reject", f"{s3a_auth}.test_s3_03_to_s3_09_key_revocation_time_roles_and_recipient_binding", default_lim),
        ("S3-09", "Mismatched audience, executor_id, attestor_id, or attestor_policy_digest", "Grant targeting wrong recipient/policy", "Fail-closed PermissionError reject", f"{s3a_auth}.test_s3_03_to_s3_09_key_revocation_time_roles_and_recipient_binding", default_lim),
        ("S3-10", "Duplicate authorization_id or nonce replay", "Second reservation of same authorization_id or nonce", "Fail-closed PermissionError reject", f"{s3a_ledger}.test_s3_10_s3_12_s3_28_persistent_anti_replay_monotonic_lifecycle_and_active_lock", default_lim),
        ("S3-11", "Concurrent 6-process OS race on same grant in persistent SQLite", "6 barrier-synchronized subprocesses racing on same grant", "Exactly 1 RESERVED succeeds; 5 fail closed", f"{s3d_core}.test_s3_11_real_multiprocess_race_allows_exactly_one_reservation", default_lim),
        ("S3-12", "Supervisor crash after reservation/start + restart anti-replay + fresh signed rerun", "Killed child supervisor holding signed grant -> recover -> replay rejected -> fresh signed run succeeds", "Crashed grant stays BURNED; replay rejected; new signed grant succeeds", f"{s3d_e2e}.test_s3_12_full_signed_authorization_path_after_subprocess_crash_recovery", default_lim),
        ("S3-13", "Local ledger snapshot rollback threat model disclosure", "Inspect sandbox capability report and ledger rollback disclosure", "Honest external_anti_rollback=False disclosure", f"{s3d_core}.test_s3_13_honest_external_anti_rollback_disclosure", s3_13_lim),
        ("S3-14", "ExperimentSpec digest mismatch", "Altered ExperimentSpec against signed manifest", "Execution refused before reservation", f"{s3a_auth}.test_s3_14_to_s3_21_immutable_binding_and_four_tier_resource_limits", default_lim),
        ("S3-15", "Protocol digest mismatch on independent recomputation", "Tampered protocol_digest vs recomputed S1/S2/tool digest", "Execution refused before reservation", f"{s3a_auth}.test_s3_14_to_s3_21_immutable_binding_and_four_tier_resource_limits", default_lim),
        ("S3-16", "ToolAllowlistRegistry digest mismatch", "Altered registry digest vs active ToolAllowlistRegistry", "Execution refused before reservation", f"{s3a_auth}.test_s3_14_to_s3_21_immutable_binding_and_four_tier_resource_limits", default_lim),
        ("S3-17", "Tool version or code_revision mismatch", "Altered tool_version or 40-hex code_revision", "Execution refused before reservation", f"{s3a_auth}.test_s3_14_to_s3_21_immutable_binding_and_four_tier_resource_limits", default_lim),
        ("S3-18", "Altered tool_parameters vs execution_request_digest", "Mutated tool_parameters post-authorization", "Execution refused before reservation", f"{s3a_auth}.test_s3_14_to_s3_21_immutable_binding_and_four_tier_resource_limits", default_lim),
        ("S3-19", "Altered dataset file vs dataset_fingerprint / immutable staging", "Mutated dataset byte vs expected dataset_fingerprint", "Execution refused fail-closed", f"{s3a_auth}.test_s3_14_to_s3_21_immutable_binding_and_four_tier_resource_limits", default_lim),
        ("S3-20", "Budget exceeds any of the 4 tiers (Spec, Tool, Auth, Platform)", "Requested resource exceeding tier ceiling", "Execution refused fail-closed", f"{s3a_auth}.test_s3_14_to_s3_21_immutable_binding_and_four_tier_resource_limits", default_lim),
        ("S3-21", "Modified sandbox/resource/attestor policy digest post-auth", "Mismatched expected policy digest", "Execution refused fail-closed", f"{s3a_auth}.test_s3_14_to_s3_21_immutable_binding_and_four_tier_resource_limits", default_lim),
        ("S3-22", "Required OS sandbox capability probe / fail-closed unavailable", "Native OS sandbox availability probe", "Real OS backend available or SANDBOX_UNAVAILABLE with zero downgrade", os_nodes["S3-22"], os_lim),
        ("S3-23", "Outbound network attempt from sandboxed worker", "Conformance probe opening outbound TCP socket", "Blocked at OS kernel level", os_nodes["S3-23"], os_lim),
        ("S3-24", "Path traversal / symlink / NTFS junction / hardlink / TOCTOU swap", "Adversarial symlink/junction/hardlink staging inputs", "Rejected via descriptor/handle-relative traversal", os_nodes["S3-24"], os_lim),
        ("S3-25", "Write attempt outside output_dir or into read-only dataset", "Conformance probe writing to dataset and host outside output_dir", "Blocked at OS level", os_nodes["S3-25"], os_lim),
        ("S3-26", "Wall-clock timeout exceeded with spawned child processes", "Conformance probe spawning sleeping child tree past max_wall_seconds", "Entire process tree terminated; TIMEOUT", os_nodes["S3-26"], os_lim),
        ("S3-27", "Memory / CPU / PIDs / multi-file disk quota limits exceeded", "Conformance probes exhausting memory, aggregate CPU, PIDs, and disk quota", "Force-terminated at OS level; non-zero exit", os_nodes["S3-27"], os_lim),
        ("S3-28", "Concurrent run for same experiment_id while live process holds lock", "Live subprocess holding active lock + second authorization for same experiment_id", "Single-active lock rejects second run and recovery never steals live lock", f"{s3d_core}.test_s3_12_and_s3_28_subprocess_crash_recovery_burns_grant_and_never_steals_live_lock", default_lim),
        ("S3-29", "Valid execution emits acyclic 3-step Receipt DAG verified against independent anchors", "ExecutionReceipt v1 -> provenance receipt v2 -> ExecutionTelemetryEnvelope v2", "Both Ed25519 signatures, hash links, and shared fields verify", f"{s3a_ledger}.test_s3_29_s3_30_s3_31_acyclic_receipt_dag_verification_and_tamper_detection", default_lim),
        ("S3-30", "Output or input artifact bytes tampered after execution", "Mutated output/input artifact byte vs VerifiedArtifactBundle", "output_digest / input_digest verification fails closed", f"{s3a_ledger}.test_p1_1_mandatory_artifact_byte_proof_and_p2_canonical_provenance", default_lim),
        ("S3-31", "Timeout / abort / pre-spawn failure lifecycle semantics", "Supervised execution timeout + pre-spawn expiry + fresh rerun", "Zero false success; grant permanently BURNED; replay rejected", f"{s3d_e2e}.test_end_to_end_supervised_execution_consume_timeout_burn_and_fresh_rerun", default_lim),
        ("S3-32", "Attempted authoritative UPKB SQLite DB write or auto-promotion", "Authoritative UPKB SQLite DB passed to ExecutionLedgerStore", "Fail-closed PermissionError; zero bytes modified; state_committed=False", f"{s3d_core}.test_s3_32_authoritative_upkb_database_rejected_and_untouched", default_lim),
    ]
    return tuple(
        {
            "criterion_id": cid,
            "attack_scenario": scen,
            "test_input": tinp,
            "expected_invariant": inv,
            "evidence_artifact": art,
            "environment_limitations": lim,
        }
        for cid, scen, tinp, inv, art, lim in rows
    )


_ISOLATED_RESULT_PREFIX = "W5_S3D_LIVE_RESULT:"

_ISOLATED_BLOB_TEST_RUNNER = r"""
import hashlib, json, sys, time, types, unittest
from pathlib import Path

sys.dont_write_bytecode = True
archive_root = Path(sys.argv[1]).resolve()
rel_path = sys.argv[2]
cls_name = sys.argv[3]
method_name = sys.argv[4]
expected_sha = sys.argv[5]

for p in (str(archive_root / "UPKB" / "tools"), str(archive_root / "tests"), str(archive_root)):
    if p not in sys.path:
        sys.path.insert(0, p)

target = (archive_root / rel_path).resolve()
try:
    target.relative_to(archive_root)
except ValueError:
    print("W5_S3D_LIVE_RESULT:" + json.dumps({"ok": False, "outcome": "PATH_ESCAPE"}))
    sys.exit(0)

raw = target.read_bytes()
actual_sha = hashlib.sha256(raw).hexdigest()
if actual_sha != expected_sha:
    print("W5_S3D_LIVE_RESULT:" + json.dumps({"ok": False, "outcome": f"BLOB_SHA_MISMATCH ({actual_sha} != {expected_sha})"}))
    sys.exit(0)

mod_name = target.stem
mod = types.ModuleType(mod_name)
mod.__file__ = str(target)
mod.__package__ = ""
sys.modules[mod_name] = mod
code = compile(raw.decode("utf-8"), str(target), "exec")
exec(code, mod.__dict__)

cls = getattr(mod, cls_name, None)
if cls is None or not isinstance(cls, type) or not issubclass(cls, unittest.TestCase):
    print("W5_S3D_LIVE_RESULT:" + json.dumps({"ok": False, "outcome": f"TEST_CLASS_NOT_FOUND ({cls_name})"}))
    sys.exit(0)
if not hasattr(cls, method_name):
    print("W5_S3D_LIVE_RESULT:" + json.dumps({"ok": False, "outcome": f"TEST_METHOD_NOT_FOUND ({cls_name}.{method_name})"}))
    sys.exit(0)

suite = unittest.TestSuite([cls(method_name)])
result = unittest.TestResult()
t0 = time.monotonic()
suite.run(result)
elapsed = time.monotonic() - t0
passed = (
    result.testsRun == 1
    and len(result.failures) == 0
    and len(result.errors) == 0
    and len(result.skipped) == 0
)
if passed:
    outcome = f"PASS (ran=1, failures=0, errors=0, skipped=0, elapsed={elapsed:.3f}s)"
else:
    details = []
    if result.failures:
        details.append(f"failures={len(result.failures)}")
    if result.errors:
        details.append(f"errors={len(result.errors)}")
    if result.skipped:
        details.append(f"skipped={len(result.skipped)}")
    if result.testsRun != 1:
        details.append(f"ran={result.testsRun}")
    outcome = f"FAIL ({', '.join(details) or 'unknown'}, elapsed={elapsed:.3f}s)"
print("W5_S3D_LIVE_RESULT:" + json.dumps({"ok": passed, "outcome": outcome}))
"""


def _export_git_head_tar_bytes(repo_root: Path, head_sha: str) -> bytes:
    """Export committed Git `head_sha` tree as raw tar bytes via `git -c core.autocrlf=false archive`."""
    prefix = _git_cmd_prefix(repo_root)
    proc = subprocess.run(
        prefix + ["-c", "core.autocrlf=false", "archive", "--format=tar", head_sha],
        capture_output=True,
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git archive failed for {head_sha} in {repo_root}: {err}")
    return proc.stdout


def _extract_tar_bytes_to_fresh_dir(tar_bytes: bytes, dest_dir: Path) -> Path:
    """Extract committed Git archive tar bytes into a fresh private directory (zero __pycache__/.pyc/dirty files)."""
    dest_resolved = dest_dir.resolve()
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tf:
        for member in tf.getmembers():
            norm = member.name.replace("\\", "/")
            if norm.startswith("/") or ".." in Path(norm).parts:
                raise ValueError(f"unsafe path in git archive: {member.name!r}")
            if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                continue
            out_path = (dest_resolved / norm).resolve()
            out_path.relative_to(dest_resolved)
            if member.isdir():
                out_path.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                out_path.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is None:
                    raise RuntimeError(f"failed to extract regular file from git archive: {member.name!r}")
                out_path.write_bytes(extracted.read())
    return dest_resolved


def _snapshot_archive_python_tree(archive_dir: Path) -> dict[str, str]:
    """Return `{posix_relpath: sha256}` of all `.py` and `.pyc` files inside `archive_dir` to detect any mutation."""
    snap: dict[str, str] = {}
    root = archive_dir.resolve()
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if p.suffix not in {".py", ".pyc"}:
            continue
        rel = p.relative_to(root).as_posix()
        snap[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return snap


def _run_unittest_node_live(
    evidence_artifact: str,
    *,
    repo_root: Path,
    head_sha: str | None = None,
    git_archive_tar_bytes: bytes | None = None,
) -> tuple[bool, str]:
    """Execute a real `rel/path.py::ClassName.test_method` in a fresh isolated `python -B` subprocess & fresh per-node archive.

    Guarantees (P1-2c):
    - Never reads parent `sys.modules` and never loads `__pycache__/*.pyc` from disk.
    - Every test node runs in its OWN freshly extracted, single-use `TemporaryDirectory` from committed Git `HEAD`
      tar bytes (zero shared writable archive directory between sequential tests).
    - Snapshots all `.py`/`.pyc` files in the per-node archive before and after execution; any mutation of imported
      source files or bytecode during the test fails closed (`ARCHIVE_MUTATED_DURING_TEST`).
    """
    m = _EVIDENCE_ARTIFACT_NODE_RE.fullmatch(evidence_artifact.strip())
    if m is None:
        return False, f"INVALID_ARTIFACT_NODE ({evidence_artifact})"
    rel_path = m.group("rel_path")
    cls_name = m.group("cls")
    method_name = m.group("method")
    root = Path(repo_root).resolve()
    sha_commit = head_sha or resolve_git_head_sha(root)
    blob_bytes = _read_git_head_blob_bytes(root, rel_path, sha_commit)
    expected_blob_sha = hashlib.sha256(blob_bytes).hexdigest()
    tar_data = git_archive_tar_bytes if git_archive_tar_bytes is not None else _export_git_head_tar_bytes(root, sha_commit)

    with tempfile.TemporaryDirectory(prefix="w5_s3d_node_archive_") as tmp_arch:
        clean_dir = _extract_tar_bytes_to_fresh_dir(tar_data, Path(tmp_arch))
        archived_file = (clean_dir / rel_path).resolve()
        archived_file.relative_to(clean_dir.resolve())
        if not archived_file.is_file():
            return False, f"ARCHIVED_FILE_MISSING ({rel_path})"
        if archived_file.read_bytes() != blob_bytes:
            return False, f"ARCHIVED_BLOB_MISMATCH ({rel_path})"

        pre_snap = _snapshot_archive_python_tree(clean_dir)
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"PYTHONPATH", "PYTHONSTARTUP", "PYTHONINSPECT", "PYTHONHOME"}
        }
        clean_env["PYTHONDONTWRITEBYTECODE"] = "1"
        clean_env["UPKB_SQL_CORE_ROOT"] = str(clean_dir)
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                _ISOLATED_BLOB_TEST_RUNNER,
                str(clean_dir),
                rel_path,
                cls_name,
                method_name,
                expected_blob_sha,
            ],
            cwd=str(clean_dir),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        post_snap = _snapshot_archive_python_tree(clean_dir)
        if post_snap != pre_snap:
            changed = sorted(set(pre_snap.keys()) ^ set(post_snap.keys())) + sorted(
                k for k in (set(pre_snap.keys()) & set(post_snap.keys())) if pre_snap[k] != post_snap[k]
            )
            return False, f"ARCHIVE_MUTATED_DURING_TEST ({changed[:5]})"
        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:]
            return False, f"ISOLATED_RUNNER_ERROR (rc={proc.returncode}, {err_tail})"
        for line in reversed(proc.stdout.splitlines()):
            if line.startswith(_ISOLATED_RESULT_PREFIX):
                payload = json.loads(line[len(_ISOLATED_RESULT_PREFIX) :])
                return bool(payload.get("ok", False)), str(payload.get("outcome", "UNKNOWN"))
        return False, "ISOLATED_RUNNER_NO_RESULT"


def execute_conformance_evidence_matrix(
    *,
    repo_root: Path | str,
    generated_at: str | None = None,
    git_revision: str | None = None,
    platform: str | None = None,
    criterion_specs: tuple[Mapping[str, str], ...] | list[Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    """Execute the frozen canonical Section 9 `S3-01`–`S3-32` test matrix live and build a verified JCS-hashed report.

    Security invariants (P1-2a, P1-2b, P1-2c):
    - Verifies the Git worktree is clean (`verify_git_worktree_clean`) BOTH before AND after test execution,
      and binds every executed test file to its exact committed Git `HEAD` blob (`verify_git_blob=True`).
    - `git_revision` is ALWAYS bound to actual `resolve_git_head_sha(repo_root)`; passing any differing SHA fails closed.
    - `criterion_specs` CANNOT substitute or redirect any criterion away from the canonical Section 9 mapping for
      `platform`; any missing, duplicate, or substituted mapping fails closed BEFORE test execution.
    - Every `passed` boolean and `observed_outcome` is derived strictly from live `unittest.TestResult` execution.
    - This function is the sole code path that emits `live_execution_verified=True` and `all_passed=True`;
      no sentinel or proof object is exposed to callers.
    """
    root = Path(repo_root).resolve()
    plat = (platform or ("windows" if sys.platform == "win32" else sys.platform)).strip()
    ts = generated_at.strip() if isinstance(generated_at, str) and generated_at.strip() else _utc_now_iso()
    _parse_iso_utc(ts, "generated_at")

    # P1-2c: Fail closed before execution if working tree is dirty or differs from committed HEAD
    actual_head = verify_git_worktree_clean(root)
    if git_revision is not None:
        if not isinstance(git_revision, str) or not _GIT_SHA40_RE.fullmatch(git_revision.strip()):
            raise ValueError(f"git_revision must be a 40-char lowercase hex SHA, got {git_revision!r}")
        if git_revision.strip() != actual_head:
            raise ValueError(
                f"git_revision_mismatch: supplied git_revision {git_revision.strip()!r} != actual HEAD {actual_head!r}"
            )
    rev = actual_head

    canonical_specs = build_default_s3_criterion_specs(plat)
    canonical_map = {s["criterion_id"]: s["evidence_artifact"] for s in canonical_specs}

    if criterion_specs is not None:
        supplied_map: dict[str, str] = {}
        for s in criterion_specs:
            cid = str(s.get("criterion_id", ""))
            art = str(s.get("evidence_artifact", ""))
            if cid in supplied_map:
                raise ValueError(f"duplicate criterion_id in criterion_specs: {cid!r}")
            supplied_map[cid] = art
        if set(supplied_map.keys()) != _ALL_32_CRITERIA:
            missing = sorted(_ALL_32_CRITERIA - set(supplied_map.keys()))
            extra = sorted(set(supplied_map.keys()) - _ALL_32_CRITERIA)
            raise ValueError(f"non_canonical_conformance_matrix: missing={missing!r}, extra={extra!r}")
        for cid, expected_art in canonical_map.items():
            if supplied_map[cid] != expected_art:
                raise ValueError(
                    f"non_canonical_conformance_matrix: criterion {cid!r} redirected to {supplied_map[cid]!r}, "
                    f"expected canonical {expected_art!r}"
                )
        specs: tuple[Mapping[str, str], ...] | list[Mapping[str, str]] = criterion_specs
    else:
        specs = canonical_specs

    # Export immutable committed HEAD tar bytes ONCE in memory; each unique canonical test node gets its OWN
    # freshly extracted, single-use TemporaryDirectory + fresh `python -B` subprocess + pre/post archive tree check!
    head_tar_bytes = _export_git_head_tar_bytes(root, rev)
    node_cache: dict[str, tuple[bool, str, str]] = {}
    records: list[ConformanceEvidenceRecord] = []
    for spec in specs:
        art = str(spec["evidence_artifact"])
        if art not in node_cache:
            file_sha = verify_evidence_artifact(art, repo_root=root, verify_git_blob=True)
            ok, outcome = _run_unittest_node_live(
                art,
                repo_root=root,
                head_sha=rev,
                git_archive_tar_bytes=head_tar_bytes,
            )
            node_cache[art] = (ok, outcome, file_sha)
        ok, outcome, file_sha = node_cache[art]
        records.append(
            ConformanceEvidenceRecord(
                criterion_id=str(spec["criterion_id"]),
                attack_scenario=str(spec["attack_scenario"]),
                test_input=str(spec["test_input"]),
                expected_invariant=str(spec["expected_invariant"]),
                observed_outcome=outcome,
                evidence_artifact=art,
                evidence_sha256=file_sha,
                platform=plat,
                environment_limitations=str(spec["environment_limitations"]),
                passed=ok,
            )
        )

    # P1-2c: Re-verify clean worktree & unchanged HEAD AFTER execution (closes mid-run tampering!)
    post_head = verify_git_worktree_clean(root)
    if post_head != rev:
        raise ValueError(f"git_head_changed_during_execution: started at {rev}, finished at {post_head}")

    serialized = sorted((r.to_dict() for r in records), key=lambda r: r["criterion_id"])
    _validate_records_against_canonical_matrix(serialized, platform_name=plat)
    passed_count = sum(1 for r in serialized if r["passed"])
    body: dict[str, Any] = {
        "contract": "factory.w5.s3-conformance-report",
        "contract_version": 1,
        "generated_at": ts,
        "git_revision": rev,
        "platform": plat,
        "total_criteria": len(serialized),
        "passed_criteria": passed_count,
        "failed_criteria": len(serialized) - passed_count,
        "evidence_verified": True,
        "live_execution_verified": True,
        "all_passed": passed_count == 32 and len(serialized) == 32,
        "external_anti_rollback": False,
        "records": serialized,
    }
    report = dict(body)
    report["report_digest"] = jcs_sha256(body)
    return report
