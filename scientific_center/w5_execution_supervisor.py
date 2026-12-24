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

import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import hashlib
import os
from pathlib import Path
import re
import secrets
import sys
from typing import Any, Callable, Mapping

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
_ALL_32_CRITERIA: frozenset[str] = frozenset(f"S3-{i:02d}" for i in range(1, 33))


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# 1. Cross-Platform Safe OS PID Liveness Check (Never Steals Live Locks)
# ---------------------------------------------------------------------------


def is_os_pid_alive(pid: int) -> bool:
    """Return True if OS process `pid` is alive or inaccessible (fail-safe: never steal a live lock!)."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        ERROR_ACCESS_DENIED = 5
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
            # Access denied means the process EXISTS under another privilege context -> treat as ALIVE!
            return err == ERROR_ACCESS_DENIED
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
    ) -> None:
        if not isinstance(ledger, ExecutionLedgerStore):
            raise TypeError("ledger must be an ExecutionLedgerStore")
        if not isinstance(trust_bundle, TrustBundle):
            raise TypeError("trust_bundle must be a TrustBundle")
        if not isinstance(tool_registry, ToolAllowlistRegistry):
            raise TypeError("tool_registry must be a ToolAllowlistRegistry")
        if not isinstance(platform_policy, PlatformResourcePolicy):
            raise TypeError("platform_policy must be a PlatformResourcePolicy")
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
        reference_time: str,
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
        reference_time: str,
        probe_id: str,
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
        reference_time: str,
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
            reference_time=reference_time,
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
            reserved_at=reference_time,
        )

        grant_finalized = False
        try:
            # 3a. Mandatory second timestamp + revocation check immediately before spawn (Section 3.2)
            spawn_check_ts = (
                pre_spawn_reference_time
                if isinstance(pre_spawn_reference_time, str) and pre_spawn_reference_time.strip()
                else reference_time
            )
            spawn_dt = self.trust_bundle.assert_fresh(reference_time=spawn_check_ts)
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
                reference_time=reference_time,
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


@dataclass(frozen=True)
class ConformanceEvidenceRecord:
    """Single mandatory Section 9 conformance test evidence record."""

    criterion_id: str
    attack_scenario: str
    test_input: str
    expected_invariant: str
    observed_outcome: str
    evidence_artifact: str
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
            "platform": self.platform,
            "environment_limitations": self.environment_limitations,
            "passed": self.passed,
        }


def build_conformance_evidence_report(
    records: tuple[ConformanceEvidenceRecord, ...] | list[ConformanceEvidenceRecord],
    *,
    generated_at: str,
    git_revision: str,
    platform: str,
    require_complete_matrix: bool = True,
) -> dict[str, Any]:
    """Assemble and JCS-hash a complete Section 9 W5-S3 conformance evidence report (S3-01..S3-32)."""
    if not isinstance(generated_at, str) or not generated_at.strip():
        raise ValueError("generated_at must be a non-empty RFC 3339 UTC timestamp")
    _parse_iso_utc(generated_at.strip(), "generated_at")
    if not isinstance(git_revision, str) or not _GIT_SHA40_RE.fullmatch(git_revision.strip()):
        raise ValueError(f"git_revision must be a 40-char lowercase hex SHA, got {git_revision!r}")
    if not isinstance(platform, str) or not platform.strip():
        raise ValueError("platform must be a non-empty string")
    seen: set[str] = set()
    serialized: list[dict[str, Any]] = []
    for rec in records:
        if not isinstance(rec, ConformanceEvidenceRecord):
            raise TypeError("records must contain ConformanceEvidenceRecord instances")
        if rec.criterion_id in seen:
            raise ValueError(f"duplicate criterion_id in conformance report: {rec.criterion_id!r}")
        seen.add(rec.criterion_id)
        serialized.append(rec.to_dict())
    serialized.sort(key=lambda r: r["criterion_id"])

    missing = sorted(_ALL_32_CRITERIA - seen)
    if require_complete_matrix and missing:
        raise ValueError(f"incomplete_conformance_matrix: missing criteria {missing!r}")

    passed_count = sum(1 for r in serialized if r["passed"])
    body: dict[str, Any] = {
        "contract": "factory.w5.s3-conformance-report",
        "contract_version": 1,
        "generated_at": generated_at,
        "git_revision": git_revision,
        "platform": platform,
        "total_criteria": len(serialized),
        "passed_criteria": passed_count,
        "failed_criteria": len(serialized) - passed_count,
        "all_passed": passed_count == len(serialized) and len(missing) == 0,
        "external_anti_rollback": False,
        "records": serialized,
    }
    report = dict(body)
    report["report_digest"] = jcs_sha256(body)
    return report
