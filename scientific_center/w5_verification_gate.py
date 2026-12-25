"""W5-S4-B: Independent Verification Gate, Isolated W5S4ReviewLedgerStore & S4-01..S4-28 Conformance Matrix.

Implements Stage B (final stage) of frozen `docs/W5_S4_INDEPENDENT_CRITIC_AND_VERIFIER_SPEC_2026-12-24.md`:
1. **Ed25519-Signed Frozen `VerificationAttestation v1` & `VerificationDecisionEnvelope v1`:**
   - Recomputes deterministic `subject_digest` and `evidence_digest` strictly per Section 4.2.
   - Enforces the four mutually exclusive Verification Gate outcomes:
     * Outcome 1 (`VERIFIED_PROPOSAL`): signed `VerificationAttestation v1 (verdict="VERIFIED")` +
       signed `VerificationDecisionEnvelope v1 (verdict="VERIFIED", proposed_transition="T08_CRITIC_REVIEWED_TO_VERIFIED")`.
     * Outcome 2 (`NON_VERIFICATION_AUDIT`): signed `VerificationAttestation v1 (verdict="REJECTED")` +
       signed `VerificationDecisionEnvelope v1 (verdict="REJECTED", proposed_transition="NONE_ORCHESTRATOR_T09_VIA_CRITIC_REPORT")`
       preserving exact `critic_recommendation` and distinct `epistemic_outcome`
       (`SCIENTIFIC_REJECT` | `SCIENTIFIC_CHALLENGE` | `SCIENTIFIC_ABSTAIN`).
     * Outcome 3A (`OPERATIONAL_VERIFICATION_REFUSAL`): Verifier trust context is valid, upstream input/DAG/Critic/v2
       fails -> emits NO `VerificationAttestation v1` (`attestation=None`) and ONLY a signed
       `VerificationDecisionEnvelope v1 (verdict="REFUSED", epistemic_outcome="UNINTERPRETABLE_OPERATIONAL_REFUSAL")`.
     * Outcome 3B (`UNAUTHENTICATED_LOCAL_REFUSAL`): Verifier trust bundle, root sig, monotonic watermark,
       Verifier key, or trusted clock fails -> aborts locally with `PermissionError`/`RuntimeError` and emits
       ZERO signed artifacts.
   - Zero caller-supplied timestamp/skew/raw-actor-ID bypasses on ANY public verification API.
   - Fail-closed `PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE` guard on `isolated_privileged_service` / `external_anti_rollback=True`.
2. **Optional Task Evidence v2 Gate (`evidence_mode="v2"`, `W5-C18`, `S4-26`):**
   - Default `evidence_mode == "v1"` remains completely offline and untouched.
   - Opt-in `evidence_mode == "v2"` requires a verified, fresh Task Evidence v2 context (either a
     `TrustedTaskEvidenceV2` coordinator output or an Ed25519-signed `TaskEvidenceV2Context v1` bound to
     a pinned `provenance_issuer` in `W5S4TrustBundle`) matching expected repository, commit SHA, workflow, job,
     and `verdict == "PASS"`. Any missing/stale/forged/mismatched context fails closed with
     `OPERATIONAL_VERIFICATION_REFUSAL` and ZERO silent fallback to `"v1"`.
3. **Persistent Non-Authoritative `W5S4ReviewLedgerStore` (`S4-24`, `S4-25`, `S4-27`):**
   - Cross-platform TOCTOU, symlink, NTFS junction & reparse-point defense covering DB file, parent directory chain,
     AND `-wal`/`-shm` sidecar files (POSIX `O_NOFOLLOW` + `(st_dev, st_ino)`; Windows `CreateFileW(FILE_FLAG_OPEN_REPARSE_POINT)`
     + `GetFileInformationByHandle` `(dwVolumeSerialNumber, nFileIndexHigh, nFileIndexLow)`).
   - Inspects `sqlite_master` on the exact open connection inside `BEGIN IMMEDIATE` BEFORE `PRAGMA journal_mode=WAL`
     or ANY DDL, rejecting authoritative UPKB (`0001–0006`) and World Intelligence tables with zero bytes modified.
   - Enforces append-only `w5_s4_critic_reviews`, `w5_s4_verification_decisions`, `w5_s4_idempotency_keys`,
     monotonic `w5_s4_trust_watermarks`, forbidden `EXECUTED -> VERIFIED` (`S4-22`), terminal `REJECTED -> VERIFIED`
     immutability (`S4-24`), and idempotent replay vs. conflicting digest rejection (`S4-25`).
4. **Live Isolated `S4-01`–`S4-28` Conformance Matrix Harness (`S4-28`):**
   - Executes every canonical `S4-01`–`S4-28` test node from committed Git `HEAD` blobs in fresh per-node
     `git -c core.autocrlf=false archive <HEAD>` directories inside isolated `python -B` subprocesses with
     pre/post `.py`/`.pyc` mutation snapshots and honest `external_anti_rollback=False`.

Strict W5-S4-B invariants preserved:
- ZERO edits to frozen `W5-S0` schemas, `state_transitions.json`, `W5-S1`, `W5-S2`, `W5-S3`,
  authoritative UPKB SQL Core (`0001–0006`), or `PipelineConfig.evidence_mode="v1"` default.
- ZERO writes to authoritative UPKB; `state_committed=False` on all Verification Gate outputs.
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from types import MappingProxyType
from typing import Any, Callable, Mapping

from .ed25519_pure import public_key_from_seed as _ed25519_public_key_from_seed
from .w5_execution_auth import (
    _domain_signing_bytes,
    _ed25519_sign_payload,
    _ed25519_verify_payload,
    _load_w5_contract_validator,
    _parse_iso_utc,
    _validate_exact_keys,
    _validate_finite_num,
    _validate_lower_hex,
    _validate_nonempty_trimmed,
    jcs_sha256,
    parse_strict_json,
    verify_execution_binding_manifest,
    verify_execution_receipt_dag,
)
from .w5_execution_supervisor import (
    _EVIDENCE_ARTIFACT_NODE_RE,
    _GIT_SHA40_RE,
    _SHA256_HEX_RE,
    _export_git_head_tar_bytes,
    _run_unittest_node_live,
    resolve_git_head_sha,
    verify_evidence_artifact,
    verify_git_worktree_clean,
)
from .w5_experiment_scheduler import ToolAllowlistRegistry
from .w5_independent_critic import (
    CANONICAL_CRITIC_CHECKS,
    CriticReviewVerifier,
    VerifiedCriticReviewResult,
    W5S4TrustBundle,
    _FORBIDDEN_PLACEHOLDER_IDS,
    _GIT_SHA40_LOWER_RE,
    _MAX_ALLOWED_CROSS_DOMAIN_SKEW_S,
    _MAX_ALLOWED_FUTURE_SKEW_S,
    _SHA256_LOWER_RE,
    _ED25519_SIG_LOWER_RE,
    _VALID_TRUST_TIERS,
    _deep_freeze,
    _freeze_root_key_map,
    _unfreeze_for_json,
    _utc_now_iso,
    _validate_positive_int,
    derive_key_id,
    validate_canonical_agent_id,
)

# ---------------------------------------------------------------------------
# Constants & Domain Separation Tags
# ---------------------------------------------------------------------------

DOMAIN_VERIFICATION_ATTESTATION_V1 = b"factory.w5.verification-attestation.v1"
DOMAIN_VERIFICATION_DECISION_ENVELOPE_V1 = b"factory.w5.verification-decision-envelope.v1"
DOMAIN_TASK_EVIDENCE_V2_CONTEXT_V1 = b"factory.w5.task-evidence-v2-context.v1"

_ATTESTATION_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9._:-]{1,119}$")
_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_S4_CRITERION_ID_RE = re.compile(r"^S4-(?:0[1-9]|1[0-9]|2[0-8])$")
ALL_28_S4_CRITERIA: frozenset[str] = frozenset(f"S4-{i:02d}" for i in range(1, 29))

_VALID_EVIDENCE_MODES: frozenset[str] = frozenset({"v1", "v2"})
_VALID_DECISION_KINDS: frozenset[str] = frozenset(
    {"VERIFIED_PROPOSAL", "NON_VERIFICATION_AUDIT", "OPERATIONAL_VERIFICATION_REFUSAL"}
)
_VALID_DECISION_VERDICTS: frozenset[str] = frozenset({"VERIFIED", "REJECTED", "REFUSED"})
_VALID_EPISTEMIC_OUTCOMES: frozenset[str] = frozenset(
    {
        "VERIFIED",
        "SCIENTIFIC_REJECT",
        "SCIENTIFIC_CHALLENGE",
        "SCIENTIFIC_ABSTAIN",
        "UNINTERPRETABLE_OPERATIONAL_REFUSAL",
    }
)
_VALID_PROPOSED_TRANSITIONS: frozenset[str] = frozenset(
    {
        "T08_CRITIC_REVIEWED_TO_VERIFIED",
        "NONE_ORCHESTRATOR_T09_VIA_CRITIC_REPORT",
        "NONE_VERIFICATION_REFUSED",
    }
)
_RECOMMENDATION_TO_EPISTEMIC: Mapping[str, str] = MappingProxyType(
    {
        "APPROVE_FOR_VERIFICATION": "VERIFIED",
        "REJECT": "SCIENTIFIC_REJECT",
        "CHALLENGE": "SCIENTIFIC_CHALLENGE",
        "ABSTAIN": "SCIENTIFIC_ABSTAIN",
    }
)

_DECISION_ENVELOPE_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "contract_version",
        "envelope_id",
        "project_id",
        "research_task_id",
        "hypothesis_id",
        "experiment_id",
        "execution_id",
        "critic_report_id",
        "verdict",
        "attestation_id",
        "attestation_jcs_sha256",
        "decision_kind",
        "epistemic_outcome",
        "critic_recommendation",
        "proposed_transition",
        "state_committed",
        "identity_disjointness_proof",
        "evidence_mode",
        "task_evidence_v2_checked",
        "task_evidence_v2_context_digest",
        "rejection_reasons",
        "gate_policy_digest",
        "trust_bundle_version",
        "trust_bundle_epoch",
        "revocation_snapshot_seq",
        "trust_tier",
        "external_anti_rollback",
        "decided_at",
        "verifier_agent_id",
        "verifier_key_id",
        "signature_algorithm",
        "signature",
    }
)

_V2_CONTEXT_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "contract_version",
        "repository",
        "commit_sha",
        "observer_run_id",
        "source_run_id",
        "source_workflow",
        "source_job_name",
        "source_job_id",
        "verdict",
        "observed_at",
        "context_payload_sha256",
        "context_job_logs_sha256",
        "issuer_agent_id",
        "signature_algorithm",
        "signature",
    }
)

# Authoritative UPKB SQL Core (0001-0006) & World Intelligence tables forbidden in W5S4ReviewLedgerStore
_AUTHORITATIVE_UPKB_TABLES: frozenset[str] = frozenset(
    {
        "projects",
        "research",
        "sources",
        "claims",
        "evidence",
        "experiments",
        "artifacts",
        "agents",
        "tasks",
        "task_events",
        "decisions",
        "checkpoints",
        "entity_links",
        "audit_log",
        "world_assertions",
        "world_events",
        "asset_nodes",
        "exploration_edges",
        "schema_migrations",
        "knowledge_write_proposals",
    }
)

_W5_S4_LEDGER_SCHEMA_VERSION = "w5-s4-review-ledger-v1"

_W5_S4_LEDGER_TABLES: frozenset[str] = frozenset(
    {
        "w5_s4_ledger_meta",
        "w5_s4_trust_watermarks",
        "w5_s4_execution_states",
        "w5_s4_critic_reviews",
        "w5_s4_verification_decisions",
        "w5_s4_idempotency_keys",
        "sqlite_sequence",
    }
)


def _normalize_sql(sql: str) -> str:
    return " ".join(sql.strip().split())


_EXPECTED_LEDGER_TABLE_DDL: Mapping[str, str] = MappingProxyType(
    {
        "w5_s4_ledger_meta": (
            "CREATE TABLE w5_s4_ledger_meta ("
            "singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1), "
            "schema_version TEXT NOT NULL, "
            "schema_sha256 TEXT NOT NULL, "
            "created_at TEXT NOT NULL)"
        ),
        "w5_s4_trust_watermarks": (
            "CREATE TABLE w5_s4_trust_watermarks ("
            "singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1), "
            "highest_bundle_epoch INTEGER NOT NULL CHECK (highest_bundle_epoch >= 1), "
            "highest_revocation_seq INTEGER NOT NULL CHECK (highest_revocation_seq >= 1), "
            "updated_at TEXT NOT NULL)"
        ),
        "w5_s4_execution_states": (
            "CREATE TABLE w5_s4_execution_states ("
            "execution_id TEXT PRIMARY KEY, "
            "project_id TEXT NOT NULL, "
            "research_task_id TEXT NOT NULL, "
            "state TEXT NOT NULL CHECK (state IN ('CRITIC_REVIEWED', 'VERIFIED', 'REJECTED')), "
            "critic_report_id TEXT NOT NULL, "
            "critic_recommendation TEXT NOT NULL, "
            "epistemic_outcome TEXT NOT NULL, "
            "decision_digest TEXT, "
            "attestation_id TEXT, "
            "updated_at TEXT NOT NULL)"
        ),
        "w5_s4_critic_reviews": (
            "CREATE TABLE w5_s4_critic_reviews ("
            "seq INTEGER PRIMARY KEY AUTOINCREMENT, "
            "idempotency_key TEXT NOT NULL UNIQUE, "
            "execution_id TEXT NOT NULL, "
            "project_id TEXT NOT NULL, "
            "research_task_id TEXT NOT NULL, "
            "critic_report_id TEXT NOT NULL, "
            "reviewer_identity TEXT NOT NULL, "
            "recommendation TEXT NOT NULL, "
            "epistemic_outcome TEXT NOT NULL, "
            "critic_report_jcs_sha256 TEXT NOT NULL, "
            "critic_review_envelope_digest TEXT NOT NULL, "
            "critic_report_json TEXT NOT NULL, "
            "critic_review_envelope_json TEXT NOT NULL, "
            "recorded_at TEXT NOT NULL)"
        ),
        "w5_s4_verification_decisions": (
            "CREATE TABLE w5_s4_verification_decisions ("
            "seq INTEGER PRIMARY KEY AUTOINCREMENT, "
            "record_kind TEXT NOT NULL CHECK (record_kind IN ('GATE_AUDIT', 'T08_VERIFIED', 'T09_REJECTED')), "
            "idempotency_key TEXT NOT NULL UNIQUE, "
            "execution_id TEXT NOT NULL, "
            "project_id TEXT NOT NULL, "
            "research_task_id TEXT NOT NULL, "
            "decision_kind TEXT NOT NULL, "
            "verdict TEXT NOT NULL, "
            "epistemic_outcome TEXT NOT NULL, "
            "critic_recommendation TEXT, "
            "proposed_transition TEXT NOT NULL, "
            "attestation_id TEXT, "
            "attestation_jcs_sha256 TEXT, "
            "decision_envelope_digest TEXT NOT NULL, "
            "decision_envelope_json TEXT NOT NULL, "
            "attestation_json TEXT, "
            "recorded_at TEXT NOT NULL)"
        ),
        "w5_s4_idempotency_keys": (
            "CREATE TABLE w5_s4_idempotency_keys ("
            "idempotency_key TEXT PRIMARY KEY, "
            "transition_id TEXT NOT NULL, "
            "execution_id TEXT NOT NULL, "
            "canonical_digest TEXT NOT NULL, "
            "response_json TEXT NOT NULL, "
            "recorded_at TEXT NOT NULL)"
        ),
    }
)

_EXPECTED_LEDGER_TRIGGER_DDL: Mapping[str, str] = MappingProxyType(
    {
        "trg_w5_s4_meta_no_update": (
            "CREATE TRIGGER trg_w5_s4_meta_no_update BEFORE UPDATE ON w5_s4_ledger_meta "
            "BEGIN SELECT RAISE(ABORT, 'w5_s4_ledger_meta is immutable'); END"
        ),
        "trg_w5_s4_meta_no_delete": (
            "CREATE TRIGGER trg_w5_s4_meta_no_delete BEFORE DELETE ON w5_s4_ledger_meta "
            "BEGIN SELECT RAISE(ABORT, 'w5_s4_ledger_meta is immutable'); END"
        ),
        "trg_w5_s4_watermarks_no_rollback": (
            "CREATE TRIGGER trg_w5_s4_watermarks_no_rollback BEFORE UPDATE ON w5_s4_trust_watermarks "
            "WHEN NEW.highest_bundle_epoch < OLD.highest_bundle_epoch "
            "OR NEW.highest_revocation_seq < OLD.highest_revocation_seq "
            "BEGIN SELECT RAISE(ABORT, 'TRUST_BUNDLE_ROLLBACK_DETECTED'); END"
        ),
        "trg_w5_s4_watermarks_no_delete": (
            "CREATE TRIGGER trg_w5_s4_watermarks_no_delete BEFORE DELETE ON w5_s4_trust_watermarks "
            "BEGIN SELECT RAISE(ABORT, 'w5_s4_trust_watermarks cannot be deleted'); END"
        ),
        "trg_w5_s4_exec_state_terminal_guard": (
            "CREATE TRIGGER trg_w5_s4_exec_state_terminal_guard BEFORE UPDATE ON w5_s4_execution_states "
            "WHEN OLD.state IN ('REJECTED', 'VERIFIED') "
            "BEGIN SELECT RAISE(ABORT, 'terminal_execution_state_immutable'); END"
        ),
        "trg_w5_s4_exec_state_no_delete": (
            "CREATE TRIGGER trg_w5_s4_exec_state_no_delete BEFORE DELETE ON w5_s4_execution_states "
            "BEGIN SELECT RAISE(ABORT, 'w5_s4_execution_states cannot be deleted'); END"
        ),
        "trg_w5_s4_critic_reviews_no_update": (
            "CREATE TRIGGER trg_w5_s4_critic_reviews_no_update BEFORE UPDATE ON w5_s4_critic_reviews "
            "BEGIN SELECT RAISE(ABORT, 'w5_s4_critic_reviews is append-only'); END"
        ),
        "trg_w5_s4_critic_reviews_no_delete": (
            "CREATE TRIGGER trg_w5_s4_critic_reviews_no_delete BEFORE DELETE ON w5_s4_critic_reviews "
            "BEGIN SELECT RAISE(ABORT, 'w5_s4_critic_reviews is append-only'); END"
        ),
        "trg_w5_s4_decisions_no_update": (
            "CREATE TRIGGER trg_w5_s4_decisions_no_update BEFORE UPDATE ON w5_s4_verification_decisions "
            "BEGIN SELECT RAISE(ABORT, 'w5_s4_verification_decisions is append-only'); END"
        ),
        "trg_w5_s4_decisions_no_delete": (
            "CREATE TRIGGER trg_w5_s4_decisions_no_delete BEFORE DELETE ON w5_s4_verification_decisions "
            "BEGIN SELECT RAISE(ABORT, 'w5_s4_verification_decisions is append-only'); END"
        ),
        "trg_w5_s4_idempotency_no_update": (
            "CREATE TRIGGER trg_w5_s4_idempotency_no_update BEFORE UPDATE ON w5_s4_idempotency_keys "
            "BEGIN SELECT RAISE(ABORT, 'w5_s4_idempotency_keys is append-only'); END"
        ),
        "trg_w5_s4_idempotency_no_delete": (
            "CREATE TRIGGER trg_w5_s4_idempotency_no_delete BEFORE DELETE ON w5_s4_idempotency_keys "
            "BEGIN SELECT RAISE(ABORT, 'w5_s4_idempotency_keys is append-only'); END"
        ),
    }
)

_EXPECTED_LEDGER_SCHEMA_SHA256: str = jcs_sha256(
    {
        "schema_version": _W5_S4_LEDGER_SCHEMA_VERSION,
        "tables": {k: _normalize_sql(v) for k, v in _EXPECTED_LEDGER_TABLE_DDL.items()},
        "triggers": {k: _normalize_sql(v) for k, v in _EXPECTED_LEDGER_TRIGGER_DDL.items()},
    }
)


# ---------------------------------------------------------------------------
# 1. Deterministic Digests & Idempotency Key Helpers
# ---------------------------------------------------------------------------


def compute_verification_subject_digest(
    *,
    project_id: str,
    research_task_id: str,
    hypothesis_id: str,
    experiment_id: str,
    execution_id: str,
    experiment_spec_digest: str,
    protocol_digest: str,
    execution_receipt_digest: str,
    critic_report_id: str,
    critic_report_jcs_sha256: str,
) -> str:
    """Compute exact Section 4.2 VerificationAttestation `subject_digest`."""
    payload = {
        "project_id": _validate_nonempty_trimmed(project_id, "project_id"),
        "research_task_id": _validate_nonempty_trimmed(research_task_id, "research_task_id"),
        "hypothesis_id": _validate_nonempty_trimmed(hypothesis_id, "hypothesis_id"),
        "experiment_id": _validate_nonempty_trimmed(experiment_id, "experiment_id"),
        "execution_id": _validate_nonempty_trimmed(execution_id, "execution_id"),
        "experiment_spec_digest": _validate_lower_hex(
            experiment_spec_digest, _SHA256_LOWER_RE, "experiment_spec_digest"
        ),
        "protocol_digest": _validate_lower_hex(protocol_digest, _SHA256_LOWER_RE, "protocol_digest"),
        "execution_receipt_digest": _validate_lower_hex(
            execution_receipt_digest, _SHA256_LOWER_RE, "execution_receipt_digest"
        ),
        "critic_report_id": _validate_nonempty_trimmed(critic_report_id, "critic_report_id"),
        "critic_report_jcs_sha256": _validate_lower_hex(
            critic_report_jcs_sha256, _SHA256_LOWER_RE, "critic_report_jcs_sha256"
        ),
    }
    return jcs_sha256(payload)


def compute_verification_evidence_digest(
    *,
    evidence_bundle_digest: str,
    evidence_bundle_provenance_digest: str,
    input_digest: str,
    output_digest: str,
    provenance_receipt_sha256: str,
    telemetry_envelope_digest: str,
    critic_review_envelope_digest: str,
    evidence_mode: str,
    task_evidence_v2_context_digest: str | None = None,
) -> str:
    """Compute exact Section 4.2 VerificationAttestation `evidence_digest`."""
    if evidence_mode not in _VALID_EVIDENCE_MODES:
        raise ValueError(f"invalid evidence_mode: {evidence_mode!r}")
    v2_dig: str | None = None
    if task_evidence_v2_context_digest is not None:
        v2_dig = _validate_lower_hex(
            task_evidence_v2_context_digest, _SHA256_LOWER_RE, "task_evidence_v2_context_digest"
        )
    if evidence_mode == "v2" and v2_dig is None:
        raise ValueError("task_evidence_v2_context_digest is required when evidence_mode == 'v2'")
    if evidence_mode == "v1" and v2_dig is not None:
        raise ValueError("task_evidence_v2_context_digest must be None when evidence_mode == 'v1'")
    payload = {
        "evidence_bundle_digest": _validate_lower_hex(
            evidence_bundle_digest, _SHA256_LOWER_RE, "evidence_bundle_digest"
        ),
        "evidence_bundle_provenance_digest": _validate_lower_hex(
            evidence_bundle_provenance_digest, _SHA256_LOWER_RE, "evidence_bundle_provenance_digest"
        ),
        "input_digest": _validate_lower_hex(input_digest, _SHA256_LOWER_RE, "input_digest"),
        "output_digest": _validate_lower_hex(output_digest, _SHA256_LOWER_RE, "output_digest"),
        "provenance_receipt_sha256": _validate_lower_hex(
            provenance_receipt_sha256, _SHA256_LOWER_RE, "provenance_receipt_sha256"
        ),
        "telemetry_envelope_digest": _validate_lower_hex(
            telemetry_envelope_digest, _SHA256_LOWER_RE, "telemetry_envelope_digest"
        ),
        "critic_review_envelope_digest": _validate_lower_hex(
            critic_review_envelope_digest, _SHA256_LOWER_RE, "critic_review_envelope_digest"
        ),
        "evidence_mode": evidence_mode,
        "task_evidence_v2_context_digest": v2_dig,
    }
    return jcs_sha256(payload)


def compute_w5_s4_idempotency_key(*, task_id: str, target_state: str, digest_hex: str) -> str:
    """Compute frozen `UPKB/SCHEMA/w5/state_transitions.json` idempotency key `sha256(task_id|STATE|digest)`."""
    clean_task = _validate_nonempty_trimmed(task_id, "task_id")
    if target_state not in {"CRITIC_REVIEWED", "VERIFIED", "REJECTED"}:
        raise ValueError(f"unsupported W5-S4 target_state for idempotency key: {target_state!r}")
    clean_dig = _validate_lower_hex(digest_hex, _SHA256_LOWER_RE, "digest_hex")
    raw = f"{clean_task}|{target_state}|{clean_dig}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# 2. Deeply Immutable VerificationGatePolicy
# ---------------------------------------------------------------------------


class VerificationGatePolicy:
    """Deeply immutable Verification Gate policy (default `evidence_mode='v1'`, fail-closed production guard)."""

    __slots__ = (
        "_policy_version",
        "_max_cross_domain_clock_skew_s",
        "_max_future_skew_s",
        "_max_attestation_age_s",
        "_evidence_mode",
        "_expected_v2_repository",
        "_expected_v2_source_workflow",
        "_expected_v2_source_job",
        "_max_v2_context_age_seconds",
        "_trust_tier",
        "_external_anti_rollback",
        "_digest",
    )

    def __init__(
        self,
        *,
        policy_version: str = "w5-s4-verification-gate-policy-v1",
        max_cross_domain_clock_skew_s: float = 0.0,
        max_future_skew_s: float = 300.0,
        max_attestation_age_s: float = 86400.0,
        evidence_mode: str = "v1",
        expected_v2_repository: str | None = None,
        expected_v2_source_workflow: str = ".github/workflows/factory-core-tests.yml",
        expected_v2_source_job: str = "core-tests",
        max_v2_context_age_seconds: float = 86400.0,
        trust_tier: str = "ci_same_host_supervisor",
        external_anti_rollback: bool = False,
    ) -> None:
        ver = _validate_nonempty_trimmed(policy_version, "policy_version")
        skew = _validate_finite_num(max_cross_domain_clock_skew_s, "max_cross_domain_clock_skew_s", allow_zero=True)
        if skew > _MAX_ALLOWED_CROSS_DOMAIN_SKEW_S:
            raise ValueError(
                f"max_cross_domain_clock_skew_s {skew} exceeds hard limit {_MAX_ALLOWED_CROSS_DOMAIN_SKEW_S}"
            )
        fskew = _validate_finite_num(max_future_skew_s, "max_future_skew_s", allow_zero=True)
        if fskew > _MAX_ALLOWED_FUTURE_SKEW_S:
            raise ValueError(f"max_future_skew_s {fskew} exceeds hard limit {_MAX_ALLOWED_FUTURE_SKEW_S}")
        att_age = _validate_finite_num(max_attestation_age_s, "max_attestation_age_s", allow_zero=False)
        if evidence_mode not in _VALID_EVIDENCE_MODES:
            raise ValueError(f"invalid evidence_mode: {evidence_mode!r}")
        v2_age = _validate_finite_num(max_v2_context_age_seconds, "max_v2_context_age_seconds", allow_zero=False)
        v2_repo: str | None = None
        if expected_v2_repository is not None:
            if not isinstance(expected_v2_repository, str) or not _REPOSITORY_RE.fullmatch(
                expected_v2_repository.strip()
            ):
                raise ValueError(f"invalid expected_v2_repository: {expected_v2_repository!r}")
            v2_repo = expected_v2_repository.strip()
        if evidence_mode == "v2" and v2_repo is None:
            raise ValueError("expected_v2_repository is required when evidence_mode == 'v2'")
        v2_wf = _validate_nonempty_trimmed(expected_v2_source_workflow, "expected_v2_source_workflow")
        v2_job = _validate_nonempty_trimmed(expected_v2_source_job, "expected_v2_source_job")
        if trust_tier not in _VALID_TRUST_TIERS:
            raise ValueError(f"invalid trust_tier: {trust_tier!r}")
        if not isinstance(external_anti_rollback, bool):
            raise ValueError("external_anti_rollback must be boolean")
        # Fail-closed guard: never permit unbacked production anti-rollback claims in W5-S4
        if trust_tier == "isolated_privileged_service" or external_anti_rollback is True:
            raise PermissionError(
                "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE: W5-S4-B does not implement an external "
                "monotonic anti-rollback service; trust_tier='isolated_privileged_service' and "
                "external_anti_rollback=True fail closed until external checkpoint integration"
            )

        body = {
            "contract": "factory.w5.verification-gate-policy",
            "contract_version": 1,
            "policy_version": ver,
            "max_cross_domain_clock_skew_s": skew,
            "max_future_skew_s": fskew,
            "max_attestation_age_s": att_age,
            "evidence_mode": evidence_mode,
            "expected_v2_repository": v2_repo,
            "expected_v2_source_workflow": v2_wf,
            "expected_v2_source_job": v2_job,
            "max_v2_context_age_seconds": v2_age,
            "trust_tier": trust_tier,
            "external_anti_rollback": external_anti_rollback,
        }
        digest = jcs_sha256(body)
        object.__setattr__(self, "_policy_version", ver)
        object.__setattr__(self, "_max_cross_domain_clock_skew_s", skew)
        object.__setattr__(self, "_max_future_skew_s", fskew)
        object.__setattr__(self, "_max_attestation_age_s", att_age)
        object.__setattr__(self, "_evidence_mode", evidence_mode)
        object.__setattr__(self, "_expected_v2_repository", v2_repo)
        object.__setattr__(self, "_expected_v2_source_workflow", v2_wf)
        object.__setattr__(self, "_expected_v2_source_job", v2_job)
        object.__setattr__(self, "_max_v2_context_age_seconds", v2_age)
        object.__setattr__(self, "_trust_tier", trust_tier)
        object.__setattr__(self, "_external_anti_rollback", external_anti_rollback)
        object.__setattr__(self, "_digest", digest)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"VerificationGatePolicy is immutable; cannot set attribute {name!r}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"VerificationGatePolicy is immutable; cannot delete attribute {name!r}")

    @property
    def policy_version(self) -> str:
        return self._policy_version

    @property
    def max_cross_domain_clock_skew_s(self) -> float:
        return self._max_cross_domain_clock_skew_s

    @property
    def max_future_skew_s(self) -> float:
        return self._max_future_skew_s

    @property
    def max_attestation_age_s(self) -> float:
        return self._max_attestation_age_s

    @property
    def evidence_mode(self) -> str:
        return self._evidence_mode

    @property
    def expected_v2_repository(self) -> str | None:
        return self._expected_v2_repository

    @property
    def expected_v2_source_workflow(self) -> str:
        return self._expected_v2_source_workflow

    @property
    def expected_v2_source_job(self) -> str:
        return self._expected_v2_source_job

    @property
    def max_v2_context_age_seconds(self) -> float:
        return self._max_v2_context_age_seconds

    @property
    def trust_tier(self) -> str:
        return self._trust_tier

    @property
    def external_anti_rollback(self) -> bool:
        return self._external_anti_rollback

    @property
    def digest(self) -> str:
        return self._digest


# ---------------------------------------------------------------------------
# 3. Signed Opt-In Task Evidence v2 Context (W5-C18, S4-26)
# ---------------------------------------------------------------------------


def sign_task_evidence_v2_context(
    *,
    repository: str,
    commit_sha: str,
    observer_run_id: int,
    source_run_id: int,
    source_workflow: str,
    source_job_name: str,
    source_job_id: int,
    verdict: str,
    observed_at: str,
    context_payload_sha256: str,
    context_job_logs_sha256: str,
    issuer_agent_id: str,
    issuer_private_key_seed_hex: str,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Create an Ed25519-signed `TaskEvidenceV2Context v1` attested by a pinned `provenance_issuer`."""
    if not isinstance(repository, str) or not _REPOSITORY_RE.fullmatch(repository.strip()):
        raise ValueError(f"invalid repository: {repository!r}")
    sha = _validate_lower_hex(commit_sha, _GIT_SHA40_LOWER_RE, "commit_sha")
    obs_run = _validate_positive_int(observer_run_id, "observer_run_id")
    src_run = _validate_positive_int(source_run_id, "source_run_id")
    src_wf = _validate_nonempty_trimmed(source_workflow, "source_workflow")
    src_job = _validate_nonempty_trimmed(source_job_name, "source_job_name")
    src_job_id = _validate_positive_int(source_job_id, "source_job_id")
    if verdict not in {"PASS", "FAIL"}:
        raise ValueError(f"invalid TaskEvidenceV2Context verdict: {verdict!r}")
    _parse_iso_utc(observed_at, "observed_at")
    payload_sha = _validate_lower_hex(context_payload_sha256, _SHA256_LOWER_RE, "context_payload_sha256")
    logs_sha = _validate_lower_hex(context_job_logs_sha256, _SHA256_LOWER_RE, "context_job_logs_sha256")
    issuer = validate_canonical_agent_id(issuer_agent_id, "issuer_agent_id", forbid_placeholders=True)
    seed = _validate_lower_hex(issuer_private_key_seed_hex, _SHA256_LOWER_RE, "issuer_private_key_seed_hex")

    unsigned = {
        "contract": "factory.w5.task-evidence-v2-context",
        "contract_version": 1,
        "repository": repository.strip(),
        "commit_sha": sha,
        "observer_run_id": obs_run,
        "source_run_id": src_run,
        "source_workflow": src_wf,
        "source_job_name": src_job,
        "source_job_id": src_job_id,
        "verdict": verdict,
        "observed_at": observed_at.strip(),
        "context_payload_sha256": payload_sha,
        "context_job_logs_sha256": logs_sha,
        "issuer_agent_id": issuer,
        "signature_algorithm": "Ed25519",
    }
    sig = _ed25519_sign_payload(
        seed,
        _domain_signing_bytes(DOMAIN_TASK_EVIDENCE_V2_CONTEXT_V1, unsigned),
        require_production_crypto=require_production_crypto,
    )
    signed = dict(unsigned)
    signed["signature"] = sig
    return signed


def _verify_task_evidence_v2_gate_at(
    *,
    task_evidence_v2_context: Any,
    policy: VerificationGatePolicy,
    trust_bundle: W5S4TrustBundle,
    expected_commit_sha: str,
    trusted_clock_dt: datetime,
    require_production_crypto: bool = False,
) -> str:
    """Verify opt-in Task Evidence v2 context strictly via Ed25519 signature against Gate's trusted clock & policy.

    P1-1: Accepts ONLY a cryptographically signed `factory.w5.task-evidence-v2-context@1` mapping signed by a
    pinned, non-revoked `provenance_issuer` in `trust_bundle.s3_trust_bundle`. Arbitrary objects or manually
    constructed dataclasses without a valid Ed25519 signature are rejected fail-closed!
    Never falls back to `v1`; returns canonical 64-hex context digest on PASS or raises `PermissionError`.
    """
    if task_evidence_v2_context is None:
        raise PermissionError("task_evidence_v2_missing: evidence_mode='v2' requires signed Task Evidence v2 context")
    clean_sha = _validate_lower_hex(expected_commit_sha, _GIT_SHA40_LOWER_RE, "expected_commit_sha")

    if not isinstance(task_evidence_v2_context, Mapping):
        raise PermissionError(
            "task_evidence_v2_unauthenticated_object_rejected: opt-in v2 gate accepts only "
            "Ed25519-signed factory.w5.task-evidence-v2-context@1 mappings"
        )
    ctx = _unfreeze_for_json(task_evidence_v2_context)
    try:
        _validate_exact_keys(ctx, _V2_CONTEXT_KEYS, "task_evidence_v2_context")
    except ValueError as exc:
        raise PermissionError(f"task_evidence_v2_invalid: {exc}") from exc
    if (
        ctx["contract"] != "factory.w5.task-evidence-v2-context"
        or ctx["contract_version"] != 1
    ):
        raise PermissionError("task_evidence_v2_invalid: wrong contract or contract_version")
    if ctx["signature_algorithm"] != "Ed25519":
        raise PermissionError("task_evidence_v2_invalid: unsupported signature_algorithm")

    issuer = validate_canonical_agent_id(
        ctx["issuer_agent_id"], "task_evidence_v2.issuer_agent_id", forbid_placeholders=True
    )
    pinned_pub = trust_bundle.s3_trust_bundle.resolve_provenance_issuer_pubkey(agent_id=issuer)

    sig = _validate_lower_hex(ctx["signature"], _ED25519_SIG_LOWER_RE, "signature")
    unsigned = {k: v for k, v in ctx.items() if k != "signature"}
    if not _ed25519_verify_payload(
        pinned_pub,
        _domain_signing_bytes(DOMAIN_TASK_EVIDENCE_V2_CONTEXT_V1, unsigned),
        sig,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError("task_evidence_v2_invalid_signature: Ed25519 verification failed")

    if ctx["repository"] != policy.expected_v2_repository:
        raise PermissionError(
            f"task_evidence_v2_repo_mismatch: expected {policy.expected_v2_repository!r}, "
            f"got {ctx['repository']!r}"
        )
    if ctx["commit_sha"] != clean_sha:
        raise PermissionError(
            f"task_evidence_v2_commit_mismatch: expected manifest commit {clean_sha!r}, got {ctx['commit_sha']!r}"
        )
    if ctx["source_workflow"] != policy.expected_v2_source_workflow:
        raise PermissionError(
            f"task_evidence_v2_workflow_mismatch: expected {policy.expected_v2_source_workflow!r}, "
            f"got {ctx['source_workflow']!r}"
        )
    if ctx["source_job_name"] != policy.expected_v2_source_job:
        raise PermissionError(
            f"task_evidence_v2_job_mismatch: expected {policy.expected_v2_source_job!r}, "
            f"got {ctx['source_job_name']!r}"
        )
    _validate_positive_int(ctx["observer_run_id"], "observer_run_id")
    _validate_positive_int(ctx["source_run_id"], "source_run_id")
    _validate_positive_int(ctx["source_job_id"], "source_job_id")
    _validate_lower_hex(ctx["context_payload_sha256"], _SHA256_LOWER_RE, "context_payload_sha256")
    _validate_lower_hex(ctx["context_job_logs_sha256"], _SHA256_LOWER_RE, "context_job_logs_sha256")
    if ctx["verdict"] != "PASS":
        raise PermissionError(f"task_evidence_v2_failed_verdict: {ctx['verdict']!r}")

    obs_dt = _parse_iso_utc(ctx["observed_at"], "task_evidence_v2.observed_at")
    if (obs_dt - trusted_clock_dt).total_seconds() > policy.max_future_skew_s:
        raise PermissionError("task_evidence_v2_future_timestamp: observed_at exceeds max_future_skew_s")
    age_s = (trusted_clock_dt - obs_dt).total_seconds()
    if age_s > policy.max_v2_context_age_seconds:
        raise PermissionError(
            f"task_evidence_v2_stale: age {age_s:.1f}s exceeds max_v2_context_age_seconds "
            f"{policy.max_v2_context_age_seconds:.1f}s"
        )
    return jcs_sha256(ctx)


# ---------------------------------------------------------------------------
# 4. Cross-Platform Symlink / NTFS Junction / Reparse Point & File-Identity Helpers
# ---------------------------------------------------------------------------

_IS_WINDOWS = sys.platform == "win32"

if _IS_WINDOWS:
    from ctypes import wintypes

    _WIN_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    _WIN_FILE_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004
    _WIN_OPEN_EXISTING = 3
    _WIN_CREATE_NEW = 1
    _WIN_GENERIC_WRITE = 0x40000000
    _WIN_GENERIC_READ = 0x80000000
    _WIN_FILE_ATTRIBUTE_DIRECTORY = 0x00000010
    _WIN_FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
    _WIN_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    _WIN_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    _WIN_ERROR_FILE_NOT_FOUND = 2
    _WIN_ERROR_PATH_NOT_FOUND = 3
    _WIN_ERROR_FILE_EXISTS = 80
    _WIN_ERROR_ALREADY_EXISTS = 183

    class _WIN_FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _WIN_BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", _WIN_FILETIME),
            ("ftLastAccessTime", _WIN_FILETIME),
            ("ftLastWriteTime", _WIN_FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    # Correct field layout for BY_HANDLE_FILE_INFORMATION (nFileSizeLow & nNumberOfLinks before nFileIndexHigh!)
    class _WIN_BY_HANDLE_FILE_INFO_EXACT(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", _WIN_FILETIME),
            ("ftLastAccessTime", _WIN_FILETIME),
            ("ftLastWriteTime", _WIN_FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _kernel32.CreateFileW.restype = wintypes.HANDLE
    _kernel32.GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_WIN_BY_HANDLE_FILE_INFO_EXACT),
    ]
    _kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL


def _win_inspect_path_no_follow(path: Path, *, allow_missing: bool = False) -> tuple[int, int, int, int] | None:
    """Inspect a Windows path without following symlinks/junctions via `FILE_FLAG_OPEN_REPARSE_POINT`.

    Returns `(dwVolumeSerialNumber, nFileIndexHigh, nFileIndexLow, dwFileAttributes)` or `None` if missing
    (when `allow_missing=True`). Raises `PermissionError` immediately on any reparse point!
    """
    handle = _kernel32.CreateFileW(
        str(path),
        0,  # metadata query only (works on directories and files without needing write access)
        _WIN_FILE_SHARE_ALL,
        None,
        _WIN_OPEN_EXISTING,
        _WIN_FILE_FLAG_OPEN_REPARSE_POINT | _WIN_FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if handle == _WIN_INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        if allow_missing and err in (_WIN_ERROR_FILE_NOT_FOUND, _WIN_ERROR_PATH_NOT_FOUND):
            return None
        raise PermissionError(f"windows_handle_open_failed: cannot inspect {str(path)!r} (winerr={err})")
    try:
        info = _WIN_BY_HANDLE_FILE_INFO_EXACT()
        if not _kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
            err = ctypes.get_last_error()
            raise PermissionError(f"windows_file_info_failed: cannot query handle for {str(path)!r} (winerr={err})")
        if (info.dwFileAttributes & _WIN_FILE_ATTRIBUTE_REPARSE_POINT) != 0:
            raise PermissionError(
                f"reparse_point_or_junction_rejected: path {str(path)!r} is a Windows symlink/junction/reparse point"
            )
        return (
            int(info.dwVolumeSerialNumber),
            int(info.nFileIndexHigh),
            int(info.nFileIndexLow),
            int(info.dwFileAttributes),
        )
    finally:
        _kernel32.CloseHandle(handle)


def _win_create_or_verify_regular_file(path: Path) -> tuple[int, int, int]:
    """Atomically create `path` with `CREATE_NEW` or verify existing file without following reparse points."""
    existing = _win_inspect_path_no_follow(path, allow_missing=True)
    if existing is not None:
        vol, idx_hi, idx_lo, attrs = existing
        if (attrs & _WIN_FILE_ATTRIBUTE_DIRECTORY) != 0:
            raise PermissionError(f"db_path_is_directory: {str(path)!r}")
        return (vol, idx_hi, idx_lo)

    handle = _kernel32.CreateFileW(
        str(path),
        _WIN_GENERIC_READ | _WIN_GENERIC_WRITE,
        _WIN_FILE_SHARE_ALL,
        None,
        _WIN_CREATE_NEW,
        _WIN_FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if handle != _WIN_INVALID_HANDLE_VALUE:
        try:
            info = _WIN_BY_HANDLE_FILE_INFO_EXACT()
            if not _kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
                err = ctypes.get_last_error()
                raise PermissionError(f"windows_file_info_failed on newly created {str(path)!r} (winerr={err})")
            if (info.dwFileAttributes & _WIN_FILE_ATTRIBUTE_REPARSE_POINT) != 0:
                raise PermissionError(f"reparse_point_or_junction_rejected: {str(path)!r}")
            if (info.dwFileAttributes & _WIN_FILE_ATTRIBUTE_DIRECTORY) != 0:
                raise PermissionError(f"db_path_is_directory: {str(path)!r}")
            return (int(info.dwVolumeSerialNumber), int(info.nFileIndexHigh), int(info.nFileIndexLow))
        finally:
            _kernel32.CloseHandle(handle)

    err = ctypes.get_last_error()
    if err not in (_WIN_ERROR_FILE_EXISTS, _WIN_ERROR_ALREADY_EXISTS):
        raise PermissionError(f"windows_atomic_create_failed: {str(path)!r} (winerr={err})")

    inspected = _win_inspect_path_no_follow(path, allow_missing=False)
    assert inspected is not None
    vol, idx_hi, idx_lo, attrs = inspected
    if (attrs & _WIN_FILE_ATTRIBUTE_DIRECTORY) != 0:
        raise PermissionError(f"db_path_is_directory: {str(path)!r}")
    return (vol, idx_hi, idx_lo)


def _posix_inspect_path_no_follow(path: Path, *, allow_missing: bool = False) -> tuple[int, int, int] | None:
    """Inspect a POSIX path without following symlinks via `lstat` + `O_NOFOLLOW` + `fstat`.

    Returns `(st_dev, st_ino, st_mode)` or `None` if missing (when `allow_missing=True`).
    """
    try:
        lst = os.lstat(path)
    except FileNotFoundError:
        if allow_missing:
            return None
        raise PermissionError(f"path_missing: {str(path)!r}") from None
    if stat.S_ISLNK(lst.st_mode):
        raise PermissionError(f"symlink_rejected: path {str(path)!r} is a symbolic link")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        raise PermissionError(f"symlink_or_open_rejected: cannot safely open {str(path)!r}: {exc}") from exc
    try:
        fst = os.fstat(fd)
        if fst.st_dev != lst.st_dev or fst.st_ino != lst.st_ino:
            raise PermissionError(f"toctou_identity_mismatch: path {str(path)!r} changed during open")
        return (int(fst.st_dev), int(fst.st_ino), int(fst.st_mode))
    finally:
        os.close(fd)


def _posix_create_or_verify_regular_file(path: Path) -> tuple[int, int]:
    """Atomically create `path` with `O_CREAT | O_EXCL | O_NOFOLLOW` or verify existing regular file."""
    create_flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), create_flags, 0o600)
    except FileExistsError:
        inspected = _posix_inspect_path_no_follow(path, allow_missing=False)
        assert inspected is not None
        dev, ino, mode = inspected
        if not stat.S_ISREG(mode):
            raise PermissionError(f"non_regular_db_file_rejected: {str(path)!r}")
        return (dev, ino)
    except OSError as exc:
        raise PermissionError(f"atomic_create_failed: cannot safely create {str(path)!r}: {exc}") from exc
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise PermissionError(f"non_regular_db_file_rejected: {str(path)!r}")
        return (int(fst.st_dev), int(fst.st_ino))
    finally:
        os.close(fd)


def _verify_parent_chain_no_symlinks(db_path: Path) -> Path:
    """Verify every existing ancestor component of `db_path.parent` contains zero symlinks/junctions."""
    # Never call .resolve() before inspecting raw segments, or symlinks would be silently dereferenced!
    raw_abs = Path(os.path.abspath(str(db_path)))
    parent = raw_abs.parent
    ancestors: list[Path] = []
    cur = parent
    while True:
        ancestors.append(cur)
        if cur.parent == cur:
            break
        cur = cur.parent
    ancestors.reverse()

    # Check every ancestor from filesystem root down to parent; create missing leaf parents safely.
    for anc in ancestors:
        if _IS_WINDOWS:
            # Drive root (e.g. 'C:\\') is always a volume root, check all subdirectories below it
            if anc == anc.parent:
                continue
            insp = _win_inspect_path_no_follow(anc, allow_missing=True)
            if insp is None:
                anc.mkdir(exist_ok=False)
                insp = _win_inspect_path_no_follow(anc, allow_missing=False)
            assert insp is not None
            if (insp[3] & _WIN_FILE_ATTRIBUTE_DIRECTORY) == 0:
                raise PermissionError(f"parent_not_directory: {str(anc)!r}")
        else:
            if anc == anc.parent:
                continue
            insp = _posix_inspect_path_no_follow(anc, allow_missing=True)
            if insp is None:
                os.mkdir(str(anc), 0o700)
                insp = _posix_inspect_path_no_follow(anc, allow_missing=False)
            assert insp is not None
            if not stat.S_ISDIR(insp[2]):
                raise PermissionError(f"parent_not_directory: {str(anc)!r}")
    return raw_abs


def _verify_sqlite_sidecars_no_symlinks(db_abs: Path, *, open_check: bool = True) -> None:
    """Fail closed if SQLite `-wal` or `-shm` companion paths are symlinks, junctions, reparse points, or non-files.

    Note: on POSIX, when an SQLite connection is ALREADY open, pass `open_check=False` (lstat-only) to avoid
    opening+closing a second FD on the `-shm`/`-wal` inode, which would drop SQLite's POSIX fcntl locks!
    """
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{db_abs}{suffix}")
        if _IS_WINDOWS:
            insp = _win_inspect_path_no_follow(sidecar, allow_missing=True)
            if insp is not None and (insp[3] & _WIN_FILE_ATTRIBUTE_DIRECTORY) != 0:
                raise PermissionError(f"sqlite_sidecar_is_directory: {str(sidecar)!r}")
        else:
            if open_check:
                insp = _posix_inspect_path_no_follow(sidecar, allow_missing=True)
                if insp is not None and not stat.S_ISREG(insp[2]):
                    raise PermissionError(f"sqlite_sidecar_not_regular_file: {str(sidecar)!r}")
            else:
                try:
                    lst = os.lstat(sidecar)
                except FileNotFoundError:
                    continue
                if stat.S_ISLNK(lst.st_mode):
                    raise PermissionError(f"symlink_rejected: path {str(sidecar)!r} is a symbolic link")
                if not stat.S_ISREG(lst.st_mode):
                    raise PermissionError(f"sqlite_sidecar_not_regular_file: {str(sidecar)!r}")


def _capture_file_identity(path: Path, *, open_check: bool = True) -> tuple[int, ...]:
    """Capture non-following OS file identity `(st_dev, st_ino)` or `(vol_serial, idx_hi, idx_lo)`."""
    if _IS_WINDOWS:
        insp = _win_inspect_path_no_follow(path, allow_missing=False)
        assert insp is not None
        if (insp[3] & _WIN_FILE_ATTRIBUTE_DIRECTORY) != 0:
            raise PermissionError(f"db_path_is_directory: {str(path)!r}")
        return (insp[0], insp[1], insp[2])
    if open_check:
        insp = _posix_inspect_path_no_follow(path, allow_missing=False)
        assert insp is not None
        if not stat.S_ISREG(insp[2]):
            raise PermissionError(f"non_regular_db_file_rejected: {str(path)!r}")
        return (insp[0], insp[1])
    lst = os.lstat(path)
    if stat.S_ISLNK(lst.st_mode):
        raise PermissionError(f"symlink_rejected: path {str(path)!r} is a symbolic link")
    if not stat.S_ISREG(lst.st_mode):
        raise PermissionError(f"non_regular_db_file_rejected: {str(path)!r}")
    return (int(lst.st_dev), int(lst.st_ino))


def inspected_ok(val: Any) -> bool:
    return val is not None


# ---------------------------------------------------------------------------
# 5. Isolated Non-Authoritative W5S4ReviewLedgerStore (S4-22, S4-24, S4-25, S4-27)
# ---------------------------------------------------------------------------


def _linux_snapshot_regular_fds() -> set[tuple[int, int, int]]:
    """Snapshot `(fd, st_dev, st_ino)` for every open regular file in `/proc/self/fd` (Linux TOCTOU check)."""
    out: set[tuple[int, int, int]] = set()
    proc_fd = Path("/proc/self/fd")
    if not proc_fd.is_dir():
        return out
    for name in os.listdir(proc_fd):
        try:
            fd = int(name)
            st = os.fstat(fd)
            if stat.S_ISREG(st.st_mode):
                out.add((fd, int(st.st_dev), int(st.st_ino)))
        except OSError:
            pass
    return out


def _win_open_non_delete_share_handle(path: Path) -> tuple[Any, tuple[int, int, int]]:
    """Open a non-following Windows handle WITHOUT `FILE_SHARE_DELETE`, blocking OS rename/replace/unlink during connect."""
    _WIN_FILE_READ_ATTRIBUTES = 0x0080
    _WIN_FILE_SHARE_RW_NO_DELETE = 0x00000001 | 0x00000002
    handle = _kernel32.CreateFileW(
        str(path),
        _WIN_FILE_READ_ATTRIBUTES,
        _WIN_FILE_SHARE_RW_NO_DELETE,
        None,
        _WIN_OPEN_EXISTING,
        _WIN_FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if handle == _WIN_INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        raise PermissionError(f"windows_pin_handle_failed: cannot lock {str(path)!r} without FILE_SHARE_DELETE (winerr={err})")
    try:
        info = _WIN_BY_HANDLE_FILE_INFO_EXACT()
        if not _kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
            err = ctypes.get_last_error()
            raise PermissionError(f"windows_file_info_failed: cannot query pinned handle {str(path)!r} (winerr={err})")
        if (info.dwFileAttributes & _WIN_FILE_ATTRIBUTE_REPARSE_POINT) != 0:
            raise PermissionError(f"reparse_point_or_junction_rejected: {str(path)!r}")
        if (info.dwFileAttributes & _WIN_FILE_ATTRIBUTE_DIRECTORY) != 0:
            raise PermissionError(f"db_path_is_directory: {str(path)!r}")
        return handle, (int(info.dwVolumeSerialNumber), int(info.nFileIndexHigh), int(info.nFileIndexLow))
    except Exception:
        _kernel32.CloseHandle(handle)
        raise


def _verify_existing_ledger_schema_strict(conn: sqlite3.Connection) -> None:
    """Strictly verify every table DDL, every protective trigger DDL, and schema metadata version on open DB (P1-4)."""
    rows = conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    ).fetchall()
    tables_found: dict[str, str] = {}
    triggers_found: dict[str, str] = {}
    for obj_type, obj_name, obj_sql in rows:
        t = str(obj_type)
        n = str(obj_name)
        s = _normalize_sql(str(obj_sql or ""))
        if t == "table":
            if n in _AUTHORITATIVE_UPKB_TABLES:
                raise PermissionError(
                    f"authoritative_upkb_database_rejected: W5S4ReviewLedgerStore refuses authoritative table {n!r}"
                )
            tables_found[n] = s
        elif t == "trigger":
            triggers_found[n] = s
        elif t == "index":
            # Allow only SQLite-managed automatic/unique indexes on expected tables
            continue
        else:
            raise PermissionError(
                f"ledger_schema_or_trigger_tampered: unexpected sqlite_master object type={t!r} name={n!r}"
            )

    expected_table_names = set(_EXPECTED_LEDGER_TABLE_DDL.keys())
    if set(tables_found.keys()) != expected_table_names:
        missing = sorted(expected_table_names - set(tables_found.keys()))
        extra = sorted(set(tables_found.keys()) - expected_table_names)
        if any(e in _AUTHORITATIVE_UPKB_TABLES for e in extra):
            raise PermissionError(f"authoritative_upkb_database_rejected: tables {extra!r}")
        raise PermissionError(
            f"ledger_schema_or_trigger_tampered: table set mismatch (missing={missing!r}, extra={extra!r})"
        )
    for tname, expected_sql in _EXPECTED_LEDGER_TABLE_DDL.items():
        if tables_found[tname] != _normalize_sql(expected_sql):
            raise PermissionError(
                f"ledger_schema_or_trigger_tampered: table {tname!r} DDL mismatch"
            )

    expected_trigger_names = set(_EXPECTED_LEDGER_TRIGGER_DDL.keys())
    if set(triggers_found.keys()) != expected_trigger_names:
        missing = sorted(expected_trigger_names - set(triggers_found.keys()))
        extra = sorted(set(triggers_found.keys()) - expected_trigger_names)
        raise PermissionError(
            f"ledger_schema_or_trigger_tampered: trigger set mismatch (missing={missing!r}, extra={extra!r})"
        )
    for trg_name, expected_sql in _EXPECTED_LEDGER_TRIGGER_DDL.items():
        if triggers_found[trg_name] != _normalize_sql(expected_sql):
            raise PermissionError(
                f"ledger_schema_or_trigger_tampered: trigger {trg_name!r} DDL mismatch"
            )

    meta_rows = conn.execute(
        "SELECT singleton_id, schema_version, schema_sha256 FROM w5_s4_ledger_meta"
    ).fetchall()
    if len(meta_rows) != 1:
        raise PermissionError("ledger_schema_or_trigger_tampered: missing or duplicate w5_s4_ledger_meta row")
    sid, ver, sha = meta_rows[0]
    if (
        int(sid) != 1
        or str(ver) != _W5_S4_LEDGER_SCHEMA_VERSION
        or str(sha) != _EXPECTED_LEDGER_SCHEMA_SHA256
    ):
        raise PermissionError(
            f"ledger_schema_or_trigger_tampered: schema version/hash mismatch ({ver!r}, {sha!r})"
        )


class W5S4ReviewLedgerStore:
    """Persistent, isolated, non-authoritative SQLite ledger for W5-S4 reviews, decisions, watermarks & idempotency.

    Security invariants:
    - Strictly separate from authoritative UPKB SQL Core (`0001–0006`) and World Intelligence tables.
    - Rejects symlinks, NTFS junctions, and reparse points along parent directories, DB path, AND `-wal`/`-shm`
      sidecars both before AND after opening SQLite.
    - Closes A->B->A TOCTOU swap races (P1-3):
      * On Linux: inspects `/proc/self/fd` via `os.fstat(fd)` on the actual OS file descriptor(s) opened by
        `sqlite3.connect()` and verifies exact `(st_dev, st_ino)` match with `self._file_identity`.
      * On Windows: holds an open non-following Win32 handle WITHOUT `FILE_SHARE_DELETE` across `sqlite3.connect()`
        and `sqlite_master` open, physically blocking OS rename/replace/unlink during open.
    - Strictly verifies versioned schema DDL, all 12 protective triggers, and `w5_s4_ledger_meta` BEFORE `WAL`
      or any DDL (P1-4); never silently accepts tampered tables or no-op triggers via `IF NOT EXISTS`.
    """

    def __init__(self, db_path: str | Path) -> None:
        raw_str = str(db_path)
        if not raw_str or raw_str == ":memory:" or raw_str.startswith("file:"):
            raise ValueError("W5S4ReviewLedgerStore requires a regular filesystem path (no :memory: or URI)")
        self._db_path = _verify_parent_chain_no_symlinks(Path(raw_str))
        _verify_sqlite_sidecars_no_symlinks(self._db_path)

        # Capture/create exact OS file identity atomically without following symlinks/junctions
        if _IS_WINDOWS:
            self._file_identity: tuple[int, ...] = _win_create_or_verify_regular_file(self._db_path)
        else:
            self._file_identity = _posix_create_or_verify_regular_file(self._db_path)

        self._initialize_and_verify_schema()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _connect_verified(self) -> sqlite3.Connection:
        """Open SQLite connection with OS-level opened FD/handle file-identity proof (closes A->B->A TOCTOU, P1-3).

        POSIX fcntl-lock safety: NEVER close a second `os.open()` FD on the DB or `-wal`/`-shm` inode while
        an SQLite connection is open in this process (doing so would release SQLite's POSIX fcntl locks).
        Pre-open `O_NOFOLLOW` inspection closes strictly BEFORE `sqlite3.connect()`; post-open verification
        inspects `/proc/self/fd` via `os.fstat(fd)` (zero extra open/close) + `os.lstat()`.
        """
        _verify_parent_chain_no_symlinks(self._db_path)
        _verify_sqlite_sidecars_no_symlinks(self._db_path, open_check=True)

        win_pin_handle: Any = None
        linux_pre_fds: set[tuple[int, int, int]] | None = None

        try:
            if _IS_WINDOWS:
                # Hold non-following handle WITHOUT FILE_SHARE_DELETE: Windows NTFS kernel blocks rename/replace/unlink!
                win_pin_handle, pre_id = _win_open_non_delete_share_handle(self._db_path)
                if pre_id != self._file_identity:
                    raise PermissionError("toctou_file_identity_changed: ledger DB file identity changed")
            else:
                # Pre-open non-following check closed strictly BEFORE sqlite3.connect() to preserve POSIX fcntl locks!
                pre_id = _capture_file_identity(self._db_path, open_check=True)
                if pre_id != self._file_identity:
                    raise PermissionError("toctou_file_identity_changed: ledger DB file identity changed")
                if Path("/proc/self/fd").is_dir():
                    linux_pre_fds = _linux_snapshot_regular_fds()

            conn = sqlite3.connect(str(self._db_path), timeout=30.0, isolation_level=None)
            try:
                conn.execute("PRAGMA busy_timeout = 30000")
                # Force SQLite to actually open the underlying OS file descriptor (0 bytes written!)
                conn.execute("SELECT count(1) FROM sqlite_master").fetchall()

                # P1-3 Linux kernel FD verification: inspect the ACTUAL OS FD(s) opened by sqlite3.connect()!
                if linux_pre_fds is not None:
                    allowed_ids: set[tuple[int, int]] = {(int(self._file_identity[0]), int(self._file_identity[1]))}
                    for suffix in ("-wal", "-shm"):
                        sc = Path(f"{self._db_path}{suffix}")
                        try:
                            lst = os.lstat(sc)
                        except FileNotFoundError:
                            continue
                        if stat.S_ISLNK(lst.st_mode):
                            raise PermissionError(f"symlink_rejected: path {str(sc)!r} is a symbolic link")
                        if not stat.S_ISREG(lst.st_mode):
                            raise PermissionError(f"sqlite_sidecar_not_regular_file: {str(sc)!r}")
                        allowed_ids.add((int(lst.st_dev), int(lst.st_ino)))
                    post_fds = _linux_snapshot_regular_fds() - linux_pre_fds
                    opened_ids = {(dev, ino) for _, dev, ino in post_fds}
                    if (int(self._file_identity[0]), int(self._file_identity[1])) not in opened_ids:
                        raise PermissionError(
                            "toctou_opened_fd_identity_mismatch: SQLite did not open the verified OS file identity"
                        )
                    unexpected = opened_ids - allowed_ids
                    if unexpected:
                        raise PermissionError(
                            f"toctou_opened_fd_identity_mismatch: SQLite opened unexpected file identity {unexpected!r}"
                        )

                rows = conn.execute("PRAGMA database_list").fetchall()
                main_paths = [r[2] for r in rows if len(r) >= 3 and r[1] == "main"]
                if len(main_paths) != 1 or not main_paths[0]:
                    raise PermissionError("sqlite_database_list_invalid: main database path missing")
                post_path = Path(main_paths[0])
                post_id = _capture_file_identity(post_path, open_check=False)
                if post_id != self._file_identity:
                    raise PermissionError(
                        "toctou_file_identity_mismatch: opened SQLite file identity does not match verified path"
                    )
                _verify_sqlite_sidecars_no_symlinks(post_path, open_check=False)
                return conn
            except Exception:
                conn.close()
                raise
        finally:
            if win_pin_handle is not None:
                _kernel32.CloseHandle(win_pin_handle)

    def _initialize_and_verify_schema(self) -> None:
        conn = self._connect_verified()
        try:
            # Step 1: Inspect sqlite_master inside BEGIN IMMEDIATE BEFORE WAL pragma or ANY DDL!
            # Guarantees ZERO bytes modified if an authoritative UPKB, foreign, or tampered DB is passed (P1-4).
            conn.execute("BEGIN IMMEDIATE")
            is_empty = False
            try:
                rows = conn.execute(
                    "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                ).fetchall()
                if len(rows) == 0:
                    is_empty = True
                else:
                    # Existing non-empty DB: strictly verify exact tables, triggers & schema_version (ZERO IF NOT EXISTS!)
                    _verify_existing_ledger_schema_strict(conn)
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            conn.execute("COMMIT")

            if not is_empty:
                # Re-verify WAL/synchronous settings safely on already-verified ledger
                conn.execute("PRAGMA synchronous = FULL")
                conn.execute("PRAGMA foreign_keys = ON")
                _verify_sqlite_sidecars_no_symlinks(self._db_path, open_check=False)
                return

            # Step 2: Brand-new empty DB -> enable WAL + synchronous=FULL and create exact schema WITHOUT IF NOT EXISTS
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = FULL")
            conn.execute("PRAGMA foreign_keys = ON")
            _verify_sqlite_sidecars_no_symlinks(self._db_path, open_check=False)

            conn.execute("BEGIN IMMEDIATE")
            try:
                # Re-check inside BEGIN IMMEDIATE in case a concurrent process initialized the empty DB first
                rows_after = conn.execute(
                    "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                ).fetchall()
                if len(rows_after) == 0:
                    now_ts = _utc_now_iso()
                    for tname in (
                        "w5_s4_ledger_meta",
                        "w5_s4_trust_watermarks",
                        "w5_s4_execution_states",
                        "w5_s4_critic_reviews",
                        "w5_s4_verification_decisions",
                        "w5_s4_idempotency_keys",
                    ):
                        conn.execute(_EXPECTED_LEDGER_TABLE_DDL[tname])
                    for trg_name, trg_sql in _EXPECTED_LEDGER_TRIGGER_DDL.items():
                        conn.execute(trg_sql)
                    conn.execute(
                        """
                        INSERT INTO w5_s4_ledger_meta (singleton_id, schema_version, schema_sha256, created_at)
                        VALUES (1, ?, ?, ?)
                        """,
                        (_W5_S4_LEDGER_SCHEMA_VERSION, _EXPECTED_LEDGER_SCHEMA_SHA256, now_ts),
                    )
                    conn.execute(
                        """
                        INSERT INTO w5_s4_trust_watermarks
                        (singleton_id, highest_bundle_epoch, highest_revocation_seq, updated_at)
                        VALUES (1, 1, 1, ?)
                        """,
                        (now_ts,),
                    )
                # Always verify final schema + triggers strictly before committing
                _verify_existing_ledger_schema_strict(conn)
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            _verify_sqlite_sidecars_no_symlinks(self._db_path, open_check=False)
        finally:
            conn.close()

    def get_trust_watermarks(self) -> tuple[int, int]:
        """Return persisted `(highest_bundle_epoch, highest_revocation_seq)` monotonic watermarks."""
        conn = self._connect_verified()
        try:
            row = conn.execute(
                "SELECT highest_bundle_epoch, highest_revocation_seq FROM w5_s4_trust_watermarks WHERE singleton_id = 1"
            ).fetchone()
            if row is None:
                return (1, 1)
            return (int(row[0]), int(row[1]))
        finally:
            conn.close()

    def advance_trust_watermarks(
        self,
        *,
        bundle_epoch: int,
        revocation_seq: int,
        updated_at: str | None = None,
    ) -> tuple[int, int]:
        """Atomically advance monotonic trust watermarks; fail closed on any rollback attempt."""
        ep = _validate_positive_int(bundle_epoch, "bundle_epoch")
        seq = _validate_positive_int(revocation_seq, "revocation_seq")
        ts = updated_at.strip() if isinstance(updated_at, str) and updated_at.strip() else _utc_now_iso()
        _parse_iso_utc(ts, "updated_at")

        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT highest_bundle_epoch, highest_revocation_seq FROM w5_s4_trust_watermarks WHERE singleton_id = 1"
                ).fetchone()
                cur_ep, cur_seq = (int(row[0]), int(row[1])) if row is not None else (1, 1)
                if ep < cur_ep or seq < cur_seq:
                    raise PermissionError(
                        f"TRUST_BUNDLE_ROLLBACK_DETECTED: attempted ({ep}, {seq}) < persisted ({cur_ep}, {cur_seq})"
                    )
                if ep > cur_ep or seq > cur_seq:
                    conn.execute(
                        """
                        UPDATE w5_s4_trust_watermarks
                        SET highest_bundle_epoch = ?, highest_revocation_seq = ?, updated_at = ?
                        WHERE singleton_id = 1
                        """,
                        (ep, seq, ts),
                    )
                conn.execute("COMMIT")
                return (ep, seq)
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def _check_idempotency_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        idempotency_key: str,
        expected_transition_id: str,
        canonical_digest: str,
    ) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT transition_id, canonical_digest, response_json
            FROM w5_s4_idempotency_keys
            WHERE idempotency_key = ?
            """,
            (idempotency_key,),
        ).fetchone()
        if row is None:
            return None
        stored_trans, stored_dig, resp_json = str(row[0]), str(row[1]), str(row[2])
        if stored_trans != expected_transition_id or stored_dig != canonical_digest:
            raise PermissionError(
                f"idempotency_conflict: key {idempotency_key!r} already bound to "
                f"({stored_trans!r}, {stored_dig!r}), cannot bind ({expected_transition_id!r}, {canonical_digest!r})"
            )
        parsed = json.loads(resp_json)
        parsed["replayed"] = True
        return parsed

    def record_t07_critic_reviewed(
        self,
        *,
        verified_critic: VerifiedCriticReviewResult,
        research_task_id: str,
        critic_report: Mapping[str, Any],
        critic_review_envelope: Mapping[str, Any],
        recorded_at: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Atomically record verified `T07_EXECUTED_TO_CRITIC_REVIEWED` with idempotency (`W5-C12`)."""
        if not isinstance(verified_critic, VerifiedCriticReviewResult):
            raise TypeError("verified_critic must be a VerifiedCriticReviewResult")
        if jcs_sha256(critic_report) != verified_critic.critic_report_jcs_sha256:
            raise PermissionError("t07_critic_report_digest_mismatch_with_verified_result")
        if jcs_sha256(critic_review_envelope) != verified_critic.critic_review_envelope_digest:
            raise PermissionError("t07_critic_envelope_digest_mismatch_with_verified_result")
        task_id = _validate_nonempty_trimmed(research_task_id, "research_task_id")
        ts = recorded_at.strip() if isinstance(recorded_at, str) and recorded_at.strip() else _utc_now_iso()
        _parse_iso_utc(ts, "recorded_at")
        epistemic = _RECOMMENDATION_TO_EPISTEMIC[verified_critic.recommendation]

        idem_key = (
            _validate_lower_hex(idempotency_key, _SHA256_LOWER_RE, "idempotency_key")
            if idempotency_key is not None
            else compute_w5_s4_idempotency_key(
                task_id=task_id,
                target_state="CRITIC_REVIEWED",
                digest_hex=verified_critic.critic_report_canonical_sha256,
            )
        )
        canonical_digest = jcs_sha256(
            {
                "execution_id": verified_critic.execution_id,
                "critic_report_id": verified_critic.critic_report_id,
                "critic_report_jcs_sha256": verified_critic.critic_report_jcs_sha256,
                "critic_review_envelope_digest": verified_critic.critic_review_envelope_digest,
                "recommendation": verified_critic.recommendation,
            }
        )

        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = self._check_idempotency_in_tx(
                    conn,
                    idempotency_key=idem_key,
                    expected_transition_id="T07_EXECUTED_TO_CRITIC_REVIEWED",
                    canonical_digest=canonical_digest,
                )
                if existing is not None:
                    conn.execute("COMMIT")
                    return existing

                state_row = conn.execute(
                    "SELECT state, critic_report_id FROM w5_s4_execution_states WHERE execution_id = ?",
                    (verified_critic.execution_id,),
                ).fetchone()
                if state_row is not None:
                    raise PermissionError(
                        f"t07_execution_already_transitioned: execution {verified_critic.execution_id!r} "
                        f"already in state {state_row[0]!r}"
                    )

                conn.execute(
                    """
                    INSERT INTO w5_s4_execution_states
                    (execution_id, project_id, research_task_id, state, critic_report_id,
                     critic_recommendation, epistemic_outcome, decision_digest, attestation_id, updated_at)
                    VALUES (?, ?, ?, 'CRITIC_REVIEWED', ?, ?, ?, NULL, NULL, ?)
                    """,
                    (
                        verified_critic.execution_id,
                        verified_critic.project_id,
                        task_id,
                        verified_critic.critic_report_id,
                        verified_critic.recommendation,
                        epistemic,
                        ts,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO w5_s4_critic_reviews
                    (idempotency_key, execution_id, project_id, research_task_id, critic_report_id,
                     reviewer_identity, recommendation, epistemic_outcome, critic_report_jcs_sha256,
                     critic_review_envelope_digest, critic_report_json, critic_review_envelope_json, recorded_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        idem_key,
                        verified_critic.execution_id,
                        verified_critic.project_id,
                        task_id,
                        verified_critic.critic_report_id,
                        verified_critic.reviewer_identity,
                        verified_critic.recommendation,
                        epistemic,
                        verified_critic.critic_report_jcs_sha256,
                        verified_critic.critic_review_envelope_digest,
                        json.dumps(dict(critic_report), sort_keys=True, separators=(",", ":")),
                        json.dumps(dict(critic_review_envelope), sort_keys=True, separators=(",", ":")),
                        ts,
                    ),
                )
                response = {
                    "transition_id": "T07_EXECUTED_TO_CRITIC_REVIEWED",
                    "execution_id": verified_critic.execution_id,
                    "state": "CRITIC_REVIEWED",
                    "critic_report_id": verified_critic.critic_report_id,
                    "critic_recommendation": verified_critic.recommendation,
                    "epistemic_outcome": epistemic,
                    "idempotency_key": idem_key,
                    "canonical_digest": canonical_digest,
                    "replayed": False,
                }
                conn.execute(
                    """
                    INSERT INTO w5_s4_idempotency_keys
                    (idempotency_key, transition_id, execution_id, canonical_digest, response_json, recorded_at)
                    VALUES (?, 'T07_EXECUTED_TO_CRITIC_REVIEWED', ?, ?, ?, ?)
                    """,
                    (
                        idem_key,
                        verified_critic.execution_id,
                        canonical_digest,
                        json.dumps(response, sort_keys=True, separators=(",", ":")),
                        ts,
                    ),
                )
                conn.execute("COMMIT")
                return response
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def record_t08_verified(
        self,
        *,
        verified_decision: VerifiedVerificationDecisionResult,
        research_task_id: str,
        recorded_at: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Atomically record Orchestrator `T08_CRITIC_REVIEWED_TO_VERIFIED` in the non-authoritative review ledger.

        Fail-closed guards:
        - Blocks `EXECUTED -> VERIFIED` (`S4-22`): execution MUST already be in `CRITIC_REVIEWED`.
        - Blocks `REJECTED -> VERIFIED` (`S4-24`): terminal `REJECTED` state is permanently immutable.
        - Requires `verified_decision.decision_kind == 'VERIFIED_PROPOSAL'` and `verdict == 'VERIFIED'`.
        - Enforces idempotency (`S4-25`): identical replay returns stored record; conflicting digest fails closed.
        """
        if not isinstance(verified_decision, VerifiedVerificationDecisionResult):
            raise TypeError("verified_decision must be a VerifiedVerificationDecisionResult")
        if (
            verified_decision.decision_kind != "VERIFIED_PROPOSAL"
            or verified_decision.verdict != "VERIFIED"
            or verified_decision.proposed_transition != "T08_CRITIC_REVIEWED_TO_VERIFIED"
            or verified_decision.attestation_id is None
            or verified_decision.attestation_jcs_sha256 is None
            or verified_decision.verification_attestation is None
        ):
            raise PermissionError(
                f"t08_requires_verified_proposal: cannot commit T08 from decision_kind={verified_decision.decision_kind!r}, "
                f"verdict={verified_decision.verdict!r}"
            )
        task_id = _validate_nonempty_trimmed(research_task_id, "research_task_id")
        if task_id != verified_decision.research_task_id:
            raise PermissionError("t08_task_id_mismatch")
        ts = recorded_at.strip() if isinstance(recorded_at, str) and recorded_at.strip() else _utc_now_iso()
        _parse_iso_utc(ts, "recorded_at")

        idem_key = (
            _validate_lower_hex(idempotency_key, _SHA256_LOWER_RE, "idempotency_key")
            if idempotency_key is not None
            else compute_w5_s4_idempotency_key(
                task_id=task_id,
                target_state="VERIFIED",
                digest_hex=verified_decision.attestation_jcs_sha256,
            )
        )
        canonical_digest = jcs_sha256(
            {
                "execution_id": verified_decision.execution_id,
                "attestation_id": verified_decision.attestation_id,
                "attestation_jcs_sha256": verified_decision.attestation_jcs_sha256,
                "decision_envelope_digest": verified_decision.decision_envelope_digest,
                "verdict": "VERIFIED",
            }
        )

        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = self._check_idempotency_in_tx(
                    conn,
                    idempotency_key=idem_key,
                    expected_transition_id="T08_CRITIC_REVIEWED_TO_VERIFIED",
                    canonical_digest=canonical_digest,
                )
                if existing is not None:
                    conn.execute("COMMIT")
                    return existing

                state_row = conn.execute(
                    "SELECT state, critic_report_id, critic_recommendation FROM w5_s4_execution_states WHERE execution_id = ?",
                    (verified_decision.execution_id,),
                ).fetchone()
                if state_row is None:
                    raise PermissionError(
                        f"forbidden_transition_executed_to_verified: execution {verified_decision.execution_id!r} "
                        "has no recorded T07 CRITIC_REVIEWED state (S4-22)"
                    )
                cur_state, stored_cr_id, stored_rec = str(state_row[0]), str(state_row[1]), str(state_row[2])
                if cur_state == "REJECTED":
                    raise PermissionError(
                        f"forbidden_transition_rejected_to_verified: execution {verified_decision.execution_id!r} "
                        "is permanently terminal REJECTED (S4-24)"
                    )
                if cur_state != "CRITIC_REVIEWED":
                    raise PermissionError(
                        f"forbidden_transition_to_verified: execution {verified_decision.execution_id!r} "
                        f"is in state {cur_state!r}"
                    )
                if stored_cr_id != verified_decision.critic_report_id:
                    raise PermissionError("t08_critic_report_id_mismatch_with_t07_ledger")
                if stored_rec != "APPROVE_FOR_VERIFICATION":
                    raise PermissionError(
                        f"t08_forbidden_non_approving_critic: ledger T07 recommendation is {stored_rec!r}"
                    )

                conn.execute(
                    """
                    UPDATE w5_s4_execution_states
                    SET state = 'VERIFIED', epistemic_outcome = 'VERIFIED',
                        decision_digest = ?, attestation_id = ?, updated_at = ?
                    WHERE execution_id = ?
                    """,
                    (
                        verified_decision.decision_envelope_digest,
                        verified_decision.attestation_id,
                        ts,
                        verified_decision.execution_id,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO w5_s4_verification_decisions
                    (record_kind, idempotency_key, execution_id, project_id, research_task_id,
                     decision_kind, verdict, epistemic_outcome, critic_recommendation, proposed_transition,
                     attestation_id, attestation_jcs_sha256, decision_envelope_digest,
                     decision_envelope_json, attestation_json, recorded_at)
                    VALUES ('T08_VERIFIED', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        idem_key,
                        verified_decision.execution_id,
                        verified_decision.project_id,
                        task_id,
                        verified_decision.decision_kind,
                        verified_decision.verdict,
                        verified_decision.epistemic_outcome,
                        verified_decision.critic_recommendation,
                        verified_decision.proposed_transition,
                        verified_decision.attestation_id,
                        verified_decision.attestation_jcs_sha256,
                        verified_decision.decision_envelope_digest,
                        json.dumps(
                            _unfreeze_for_json(verified_decision.decision_envelope),
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                        json.dumps(
                            _unfreeze_for_json(verified_decision.verification_attestation),
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                        ts,
                    ),
                )
                response = {
                    "transition_id": "T08_CRITIC_REVIEWED_TO_VERIFIED",
                    "execution_id": verified_decision.execution_id,
                    "state": "VERIFIED",
                    "epistemic_outcome": "VERIFIED",
                    "attestation_id": verified_decision.attestation_id,
                    "attestation_jcs_sha256": verified_decision.attestation_jcs_sha256,
                    "decision_envelope_digest": verified_decision.decision_envelope_digest,
                    "idempotency_key": idem_key,
                    "canonical_digest": canonical_digest,
                    "authoritative_upkb_written": False,
                    "replayed": False,
                }
                conn.execute(
                    """
                    INSERT INTO w5_s4_idempotency_keys
                    (idempotency_key, transition_id, execution_id, canonical_digest, response_json, recorded_at)
                    VALUES (?, 'T08_CRITIC_REVIEWED_TO_VERIFIED', ?, ?, ?, ?)
                    """,
                    (
                        idem_key,
                        verified_decision.execution_id,
                        canonical_digest,
                        json.dumps(response, sort_keys=True, separators=(",", ":")),
                        ts,
                    ),
                )
                conn.execute("COMMIT")
                return response
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def record_t09_rejected(
        self,
        *,
        verified_critic: VerifiedCriticReviewResult,
        research_task_id: str,
        critic_report: Mapping[str, Any],
        critic_review_envelope: Mapping[str, Any],
        non_verification_audit: VerifiedVerificationDecisionResult | None = None,
        recorded_at: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Atomically record Orchestrator `T09_CRITIC_REVIEWED_TO_REJECTED` using frozen `CriticReport v1` (`S4-23`).

        Preserves the exact distinct `critic_recommendation` (`REJECT` | `CHALLENGE` | `ABSTAIN`) and
        `epistemic_outcome` (`SCIENTIFIC_REJECT` | `SCIENTIFIC_CHALLENGE` | `SCIENTIFIC_ABSTAIN`) separately.
        """
        if not isinstance(verified_critic, VerifiedCriticReviewResult):
            raise TypeError("verified_critic must be a VerifiedCriticReviewResult")
        if jcs_sha256(critic_report) != verified_critic.critic_report_jcs_sha256:
            raise PermissionError("t09_critic_report_digest_mismatch_with_verified_result")
        if jcs_sha256(critic_review_envelope) != verified_critic.critic_review_envelope_digest:
            raise PermissionError("t09_critic_envelope_digest_mismatch_with_verified_result")
        if verified_critic.recommendation not in {"REJECT", "CHALLENGE", "ABSTAIN"}:
            raise PermissionError(
                f"t09_requires_non_approving_critic: cannot execute T09 for recommendation={verified_critic.recommendation!r}"
            )
        task_id = _validate_nonempty_trimmed(research_task_id, "research_task_id")
        ts = recorded_at.strip() if isinstance(recorded_at, str) and recorded_at.strip() else _utc_now_iso()
        _parse_iso_utc(ts, "recorded_at")
        epistemic = _RECOMMENDATION_TO_EPISTEMIC[verified_critic.recommendation]

        if non_verification_audit is not None:
            if not isinstance(non_verification_audit, VerifiedVerificationDecisionResult):
                raise TypeError("non_verification_audit must be a VerifiedVerificationDecisionResult")
            if (
                non_verification_audit.decision_kind != "NON_VERIFICATION_AUDIT"
                or non_verification_audit.execution_id != verified_critic.execution_id
                or non_verification_audit.critic_report_id != verified_critic.critic_report_id
                or non_verification_audit.critic_recommendation != verified_critic.recommendation
                or non_verification_audit.epistemic_outcome != epistemic
            ):
                raise PermissionError("t09_non_verification_audit_mismatch_with_critic_report")

        rejection_digest = jcs_sha256(
            {
                "execution_id": verified_critic.execution_id,
                "critic_report_id": verified_critic.critic_report_id,
                "critic_report_canonical_sha256": verified_critic.critic_report_canonical_sha256,
                "critic_review_envelope_digest": verified_critic.critic_review_envelope_digest,
                "critic_recommendation": verified_critic.recommendation,
                "epistemic_outcome": epistemic,
                "non_verification_audit_digest": (
                    non_verification_audit.decision_envelope_digest if non_verification_audit is not None else None
                ),
            }
        )
        idem_key = (
            _validate_lower_hex(idempotency_key, _SHA256_LOWER_RE, "idempotency_key")
            if idempotency_key is not None
            else compute_w5_s4_idempotency_key(
                task_id=task_id,
                target_state="REJECTED",
                digest_hex=rejection_digest,
            )
        )

        audit_env_json = (
            json.dumps(
                _unfreeze_for_json(non_verification_audit.decision_envelope),
                sort_keys=True,
                separators=(",", ":"),
            )
            if non_verification_audit is not None
            else json.dumps(
                {
                    "required_contract": "factory.w5.critic-report",
                    "critic_report_id": verified_critic.critic_report_id,
                    "critic_report_jcs_sha256": verified_critic.critic_report_jcs_sha256,
                    "critic_review_envelope_digest": verified_critic.critic_review_envelope_digest,
                    "critic_recommendation": verified_critic.recommendation,
                    "epistemic_outcome": epistemic,
                },
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        att_json = (
            json.dumps(
                _unfreeze_for_json(non_verification_audit.verification_attestation),
                sort_keys=True,
                separators=(",", ":"),
            )
            if (non_verification_audit is not None and non_verification_audit.verification_attestation is not None)
            else None
        )

        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = self._check_idempotency_in_tx(
                    conn,
                    idempotency_key=idem_key,
                    expected_transition_id="T09_CRITIC_REVIEWED_TO_REJECTED",
                    canonical_digest=rejection_digest,
                )
                if existing is not None:
                    conn.execute("COMMIT")
                    return existing

                state_row = conn.execute(
                    "SELECT state, critic_report_id FROM w5_s4_execution_states WHERE execution_id = ?",
                    (verified_critic.execution_id,),
                ).fetchone()
                if state_row is None:
                    raise PermissionError(
                        f"t09_requires_t07_critic_reviewed: execution {verified_critic.execution_id!r} not in CRITIC_REVIEWED"
                    )
                cur_state, stored_cr_id = str(state_row[0]), str(state_row[1])
                if cur_state != "CRITIC_REVIEWED":
                    raise PermissionError(
                        f"t09_invalid_source_state: execution {verified_critic.execution_id!r} is in state {cur_state!r}"
                    )
                if stored_cr_id != verified_critic.critic_report_id:
                    raise PermissionError("t09_critic_report_id_mismatch_with_t07_ledger")

                conn.execute(
                    """
                    UPDATE w5_s4_execution_states
                    SET state = 'REJECTED', critic_recommendation = ?, epistemic_outcome = ?,
                        decision_digest = ?, attestation_id = ?, updated_at = ?
                    WHERE execution_id = ?
                    """,
                    (
                        verified_critic.recommendation,
                        epistemic,
                        rejection_digest,
                        non_verification_audit.attestation_id if non_verification_audit is not None else None,
                        ts,
                        verified_critic.execution_id,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO w5_s4_verification_decisions
                    (record_kind, idempotency_key, execution_id, project_id, research_task_id,
                     decision_kind, verdict, epistemic_outcome, critic_recommendation, proposed_transition,
                     attestation_id, attestation_jcs_sha256, decision_envelope_digest,
                     decision_envelope_json, attestation_json, recorded_at)
                    VALUES ('T09_REJECTED', ?, ?, ?, ?, ?, 'REJECTED', ?, ?, 'T09_CRITIC_REVIEWED_TO_REJECTED', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        idem_key,
                        verified_critic.execution_id,
                        verified_critic.project_id,
                        task_id,
                        "NON_VERIFICATION_AUDIT",
                        epistemic,
                        verified_critic.recommendation,
                        non_verification_audit.attestation_id if non_verification_audit is not None else None,
                        non_verification_audit.attestation_jcs_sha256 if non_verification_audit is not None else None,
                        (
                            non_verification_audit.decision_envelope_digest
                            if non_verification_audit is not None
                            else rejection_digest
                        ),
                        audit_env_json,
                        att_json,
                        ts,
                    ),
                )
                response = {
                    "transition_id": "T09_CRITIC_REVIEWED_TO_REJECTED",
                    "required_contract": "factory.w5.critic-report",
                    "execution_id": verified_critic.execution_id,
                    "state": "REJECTED",
                    "critic_report_id": verified_critic.critic_report_id,
                    "critic_recommendation": verified_critic.recommendation,
                    "epistemic_outcome": epistemic,
                    "rejection_digest": rejection_digest,
                    "idempotency_key": idem_key,
                    "authoritative_upkb_written": False,
                    "replayed": False,
                }
                conn.execute(
                    """
                    INSERT INTO w5_s4_idempotency_keys
                    (idempotency_key, transition_id, execution_id, canonical_digest, response_json, recorded_at)
                    VALUES (?, 'T09_CRITIC_REVIEWED_TO_REJECTED', ?, ?, ?, ?)
                    """,
                    (
                        idem_key,
                        verified_critic.execution_id,
                        rejection_digest,
                        json.dumps(response, sort_keys=True, separators=(",", ":")),
                        ts,
                    ),
                )
                conn.execute("COMMIT")
                return response
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def record_gate_audit_envelope(
        self,
        *,
        decision_envelope: Mapping[str, Any],
        verification_attestation: Mapping[str, Any] | None = None,
        recorded_at: str | None = None,
    ) -> dict[str, Any]:
        """Record an auditable Verification Gate output (including `OPERATIONAL_VERIFICATION_REFUSAL`) without state commit."""
        plain_env = _unfreeze_for_json(decision_envelope)
        plain_att = _unfreeze_for_json(verification_attestation) if verification_attestation is not None else None
        _validate_exact_keys(plain_env, _DECISION_ENVELOPE_KEYS, "decision_envelope")
        if plain_env["state_committed"] is not False:
            raise PermissionError("state_committed must be False on all Verification Gate envelopes")
        ts = recorded_at.strip() if isinstance(recorded_at, str) and recorded_at.strip() else _utc_now_iso()
        _parse_iso_utc(ts, "recorded_at")
        env_digest = jcs_sha256(plain_env)
        idem_key = hashlib.sha256(
            f"GATE_AUDIT|{plain_env['execution_id']}|{env_digest}".encode("utf-8")
        ).hexdigest()

        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = self._check_idempotency_in_tx(
                    conn,
                    idempotency_key=idem_key,
                    expected_transition_id="GATE_AUDIT",
                    canonical_digest=env_digest,
                )
                if existing is not None:
                    conn.execute("COMMIT")
                    return existing
                conn.execute(
                    """
                    INSERT INTO w5_s4_verification_decisions
                    (record_kind, idempotency_key, execution_id, project_id, research_task_id,
                     decision_kind, verdict, epistemic_outcome, critic_recommendation, proposed_transition,
                     attestation_id, attestation_jcs_sha256, decision_envelope_digest,
                     decision_envelope_json, attestation_json, recorded_at)
                    VALUES ('GATE_AUDIT', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        idem_key,
                        str(decision_envelope["execution_id"]),
                        str(decision_envelope["project_id"]),
                        str(decision_envelope["research_task_id"]),
                        str(decision_envelope["decision_kind"]),
                        str(decision_envelope["verdict"]),
                        str(decision_envelope["epistemic_outcome"]),
                        decision_envelope["critic_recommendation"],
                        str(decision_envelope["proposed_transition"]),
                        decision_envelope["attestation_id"],
                        decision_envelope["attestation_jcs_sha256"],
                        env_digest,
                        json.dumps(plain_env, sort_keys=True, separators=(",", ":")),
                        (
                            json.dumps(plain_att, sort_keys=True, separators=(",", ":"))
                            if plain_att is not None
                            else None
                        ),
                        ts,
                    ),
                )
                response = {
                    "record_kind": "GATE_AUDIT",
                    "execution_id": str(decision_envelope["execution_id"]),
                    "decision_kind": str(decision_envelope["decision_kind"]),
                    "verdict": str(decision_envelope["verdict"]),
                    "epistemic_outcome": str(decision_envelope["epistemic_outcome"]),
                    "decision_envelope_digest": env_digest,
                    "state_committed": False,
                    "replayed": False,
                }
                conn.execute(
                    """
                    INSERT INTO w5_s4_idempotency_keys
                    (idempotency_key, transition_id, execution_id, canonical_digest, response_json, recorded_at)
                    VALUES (?, 'GATE_AUDIT', ?, ?, ?, ?)
                    """,
                    (
                        idem_key,
                        str(decision_envelope["execution_id"]),
                        env_digest,
                        json.dumps(response, sort_keys=True, separators=(",", ":")),
                        ts,
                    ),
                )
                conn.execute("COMMIT")
                return response
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def get_execution_state(self, execution_id: str) -> dict[str, Any] | None:
        conn = self._connect_verified()
        try:
            row = conn.execute(
                """
                SELECT execution_id, project_id, research_task_id, state, critic_report_id,
                       critic_recommendation, epistemic_outcome, decision_digest, attestation_id, updated_at
                FROM w5_s4_execution_states
                WHERE execution_id = ?
                """,
                (execution_id,),
            ).fetchone()
            if row is None:
                return None
            return {
                "execution_id": str(row[0]),
                "project_id": str(row[1]),
                "research_task_id": str(row[2]),
                "state": str(row[3]),
                "critic_report_id": str(row[4]),
                "critic_recommendation": str(row[5]),
                "epistemic_outcome": str(row[6]),
                "decision_digest": row[7],
                "attestation_id": row[8],
                "updated_at": str(row[9]),
            }
        finally:
            conn.close()

    def list_critic_reviews(self) -> list[dict[str, Any]]:
        conn = self._connect_verified()
        try:
            rows = conn.execute(
                """
                SELECT seq, idempotency_key, execution_id, project_id, research_task_id,
                       critic_report_id, reviewer_identity, recommendation, epistemic_outcome,
                       critic_report_jcs_sha256, critic_review_envelope_digest, recorded_at
                FROM w5_s4_critic_reviews ORDER BY seq ASC
                """
            ).fetchall()
            return [
                {
                    "seq": int(r[0]),
                    "idempotency_key": str(r[1]),
                    "execution_id": str(r[2]),
                    "project_id": str(r[3]),
                    "research_task_id": str(r[4]),
                    "critic_report_id": str(r[5]),
                    "reviewer_identity": str(r[6]),
                    "recommendation": str(r[7]),
                    "epistemic_outcome": str(r[8]),
                    "critic_report_jcs_sha256": str(r[9]),
                    "critic_review_envelope_digest": str(r[10]),
                    "recorded_at": str(r[11]),
                }
                for r in rows
            ]
        finally:
            conn.close()

    def list_verification_decisions(self) -> list[dict[str, Any]]:
        conn = self._connect_verified()
        try:
            rows = conn.execute(
                """
                SELECT seq, record_kind, idempotency_key, execution_id, project_id, research_task_id,
                       decision_kind, verdict, epistemic_outcome, critic_recommendation,
                       proposed_transition, attestation_id, attestation_jcs_sha256,
                       decision_envelope_digest, recorded_at
                FROM w5_s4_verification_decisions ORDER BY seq ASC
                """
            ).fetchall()
            return [
                {
                    "seq": int(r[0]),
                    "record_kind": str(r[1]),
                    "idempotency_key": str(r[2]),
                    "execution_id": str(r[3]),
                    "project_id": str(r[4]),
                    "research_task_id": str(r[5]),
                    "decision_kind": str(r[6]),
                    "verdict": str(r[7]),
                    "epistemic_outcome": str(r[8]),
                    "critic_recommendation": r[9],
                    "proposed_transition": str(r[10]),
                    "attestation_id": r[11],
                    "attestation_jcs_sha256": r[12],
                    "decision_envelope_digest": str(r[13]),
                    "recorded_at": str(r[14]),
                }
                for r in rows
            ]
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# 6. Verification Gate Result Dataclasses & Identity Disjointness Proof
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VerificationGateResult:
    """Output of `IndependentVerificationGate.verify_reviewed_execution()` (always `state_committed=False`)."""

    decision_kind: str
    verdict: str
    epistemic_outcome: str
    critic_recommendation: str | None
    proposed_transition: str
    state_committed: bool
    verification_attestation: Mapping[str, Any] | None
    decision_envelope: Mapping[str, Any]
    attestation_jcs_sha256: str | None
    decision_envelope_digest: str
    rejection_reasons: tuple[str, ...]
    evidence_mode: str
    task_evidence_v2_checked: bool
    task_evidence_v2_context_digest: str | None


@dataclass(frozen=True)
class VerifiedVerificationDecisionResult:
    """Independent Orchestrator-side verification output for `T08` or audit consumers."""

    decision_kind: str
    verdict: str
    epistemic_outcome: str
    critic_recommendation: str | None
    proposed_transition: str
    state_committed: bool
    project_id: str
    research_task_id: str
    hypothesis_id: str
    experiment_id: str
    execution_id: str
    critic_report_id: str | None
    verifier_agent_id: str
    verifier_key_id: str
    attestation_id: str | None
    attestation_jcs_sha256: str | None
    decision_envelope_digest: str
    verification_attestation: Mapping[str, Any] | None
    decision_envelope: Mapping[str, Any]
    evidence_mode: str
    task_evidence_v2_checked: bool
    rejection_reasons: tuple[str, ...]
    decided_at: str
    verified_at: str | None
    trust_tier: str
    external_anti_rollback: bool


def _derive_and_check_verifier_disjointness(
    *,
    verifier_agent_id: str,
    critic_id: str,
    research_task: Mapping[str, Any],
    hypothesis_set: Mapping[str, Any],
    evidence_bundle: Mapping[str, Any],
    manifest: Mapping[str, Any],
    authorization: Mapping[str, Any] | None,
    execution_receipt: Mapping[str, Any],
    telemetry_envelope: Mapping[str, Any],
    prov_doc: Mapping[str, Any],
    recording_actor_id: str,
    source_actor_ids: tuple[str, ...] | list[str],
    trust_bundle: W5S4TrustBundle,
    pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
    extra_upstream_participant_ids: tuple[str, ...] | list[str] | frozenset[str] = (),
) -> dict[str, Any]:
    """Verify Verifier is strictly pairwise disjoint (case-insensitive) from ALL other roles & return audit proof."""
    ver_id = validate_canonical_agent_id(verifier_agent_id, "verifier_agent_id", forbid_placeholders=True)
    ver_low = ver_id.lower()

    role_map: dict[str, str] = {
        "critic.reviewer_identity": validate_canonical_agent_id(critic_id, "critic_id", forbid_placeholders=True),
        "research_task.created_by": validate_canonical_agent_id(
            research_task["created_by"], "research_task.created_by", forbid_placeholders=False
        ),
        "hypothesis_set.author_id": validate_canonical_agent_id(
            hypothesis_set["author_id"], "hypothesis_set.author_id", forbid_placeholders=False
        ),
        "execution_receipt.executor_id": validate_canonical_agent_id(
            execution_receipt["executor_id"], "execution_receipt.executor_id", forbid_placeholders=False
        ),
        "telemetry_envelope.executor_id": validate_canonical_agent_id(
            telemetry_envelope.get("executor_id"), "telemetry_envelope.executor_id", forbid_placeholders=False
        ),
        "telemetry_envelope.attestor_id": validate_canonical_agent_id(
            telemetry_envelope.get("attestor_id"), "telemetry_envelope.attestor_id", forbid_placeholders=False
        ),
        "manifest.attestor_id": validate_canonical_agent_id(
            manifest.get("attestor_id"), "manifest.attestor_id", forbid_placeholders=False
        ),
        "recording_provenance.recording_actor_id": validate_canonical_agent_id(
            recording_actor_id, "recording_actor_id", forbid_placeholders=True
        ),
    }
    if authorization is not None and isinstance(authorization.get("issued_by"), str):
        role_map["authorization.issued_by"] = validate_canonical_agent_id(
            authorization["issued_by"], "authorization.issued_by", forbid_placeholders=False
        )
    for pfield in ("author_id", "executor_id", "issuer_agent_id"):
        pval = prov_doc.get(pfield)
        if not isinstance(pval, str) or not pval.strip():
            raise PermissionError(f"upstream_dag_mismatch: provenance receipt missing {pfield!r}")
        role_map[f"provenance.{pfield}"] = validate_canonical_agent_id(
            pval, f"provenance.{pfield}", forbid_placeholders=False
        )
    for i, sa in enumerate(source_actor_ids):
        role_map[f"source_actor_provenance[{i}]"] = validate_canonical_agent_id(
            sa, f"source_actor_ids[{i}]", forbid_placeholders=True
        )
    for i, src in enumerate(evidence_bundle.get("sources", ())):
        if isinstance(src, Mapping) and isinstance(src.get("source_id"), str) and src["source_id"].strip():
            role_map[f"evidence_bundle.sources[{i}].source_id"] = src["source_id"].strip()
    for root_id in pinned_trust_root_pubkeys:
        role_map[f"trust_bundle.trust_root.{root_id}"] = root_id
    for auth_id in trust_bundle.s3_trust_bundle.pinned_authorizer_pubkeys:
        role_map[f"trust_bundle.authorizer.{auth_id}"] = auth_id
    for att_id in trust_bundle.s3_trust_bundle.pinned_attestor_pubkeys:
        role_map[f"trust_bundle.attestor.{att_id}"] = att_id
    for pi_id in trust_bundle.s3_trust_bundle.pinned_provenance_issuer_pubkeys:
        role_map[f"trust_bundle.provenance_issuer.{pi_id}"] = pi_id
    for cid in trust_bundle.pinned_critic_pubkeys:
        role_map[f"trust_bundle.critic.{cid}"] = cid
    for i, extra_id in enumerate(extra_upstream_participant_ids):
        role_map[f"extra_upstream[{i}]"] = validate_canonical_agent_id(
            extra_id, f"extra_upstream_participant_ids[{i}]", forbid_placeholders=False
        )

    for label, other in role_map.items():
        if ver_low == other.lower():
            raise PermissionError(
                f"verifier_identity_collision: verifier {ver_id!r} collides with {label}={other!r}"
            )

    return {
        "verifier_agent_id": ver_id,
        "critic_agent_id": role_map["critic.reviewer_identity"],
        "executor_agent_id": role_map["execution_receipt.executor_id"],
        "author_agent_id": role_map["hypothesis_set.author_id"],
        "planner_agent_id": role_map["research_task.created_by"],
        "attestor_agent_id": role_map["manifest.attestor_id"],
        "provenance_issuer_id": role_map["provenance.issuer_agent_id"],
        "recording_actor_id": role_map["recording_provenance.recording_actor_id"],
        "source_actor_ids": sorted(set(str(s) for s in source_actor_ids)),
        "pairwise_disjoint": True,
        "cross_role_keys_disjoint": True,
    }


# ---------------------------------------------------------------------------
# 7. IndependentVerificationGate (Four Mutually Exclusive Outcomes)
# ---------------------------------------------------------------------------


class IndependentVerificationGate:
    """Independent Verification Gate emitting Ed25519-signed `VerificationAttestation v1` & `VerificationDecisionEnvelope v1`.

    Hard invariants:
    - Exclusive internal trusted clock (`self._clock()` ONLY; ZERO caller-supplied timestamp/skew overrides).
    - Re-verifies `W5S4TrustBundle`, root Ed25519 signature, monotonic watermarks, and Verifier key revocation
      immediately before signing.
    - Strictly enforces the 4 mutually exclusive outcomes:
      1. `VERIFIED_PROPOSAL` (`verdict="VERIFIED"`): Attestation + DecisionEnvelope (`T08` proposal).
      2. `NON_VERIFICATION_AUDIT` (`verdict="REJECTED"`): Attestation + DecisionEnvelope (never substitutes for `CriticReport` in `T09`).
      3. `OPERATIONAL_VERIFICATION_REFUSAL` (`verdict="REFUSED"`): NO Attestation (`None`) + signed DecisionEnvelope.
      4. `UNAUTHENTICATED_LOCAL_REFUSAL`: raises `PermissionError`/`RuntimeError` and emits ZERO signed artifacts.
    - Always emits `state_committed=False` and NEVER writes to authoritative UPKB.
    """

    def __init__(
        self,
        *,
        verifier_agent_id: str,
        verifier_private_key_seed_hex: str,
        trust_bundle: W5S4TrustBundle,
        pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
        policy: VerificationGatePolicy,
        expected_critic_policy_digest: str,
        expected_critic_code_revision: str,
        expected_evaluator_config_digest: str,
        clock: Callable[[], str] = _utc_now_iso,
        min_bundle_epoch: int = 1,
        min_revocation_seq: int = 1,
        ledger_store: W5S4ReviewLedgerStore | None = None,
        require_production_crypto: bool = False,
    ) -> None:
        self._verifier_agent_id = validate_canonical_agent_id(
            verifier_agent_id, "verifier_agent_id", forbid_placeholders=True
        )
        self._seed_hex = _validate_lower_hex(
            verifier_private_key_seed_hex, _SHA256_LOWER_RE, "verifier_private_key_seed_hex"
        )
        self._pubkey_hex = _ed25519_public_key_from_seed(bytes.fromhex(self._seed_hex)).hex()
        self._verifier_key_id = derive_key_id(self._pubkey_hex)
        if not isinstance(trust_bundle, W5S4TrustBundle):
            raise TypeError("trust_bundle must be a W5S4TrustBundle")
        if not isinstance(policy, VerificationGatePolicy):
            raise TypeError("policy must be a VerificationGatePolicy")
        if not callable(clock):
            raise TypeError("clock must be callable")
        if ledger_store is not None and not isinstance(ledger_store, W5S4ReviewLedgerStore):
            raise TypeError("ledger_store must be a W5S4ReviewLedgerStore or None")

        self._trust_bundle = trust_bundle
        self._pinned_roots = _freeze_root_key_map(pinned_trust_root_pubkeys, "pinned_trust_root_pubkeys")
        self._policy = policy
        self._expected_critic_policy_digest = _validate_lower_hex(
            expected_critic_policy_digest, _SHA256_LOWER_RE, "expected_critic_policy_digest"
        )
        self._expected_critic_code_revision = _validate_lower_hex(
            expected_critic_code_revision, _GIT_SHA40_LOWER_RE, "expected_critic_code_revision"
        )
        self._expected_evaluator_config_digest = _validate_lower_hex(
            expected_evaluator_config_digest, _SHA256_LOWER_RE, "expected_evaluator_config_digest"
        )
        self._clock = clock
        self._min_bundle_epoch = _validate_positive_int(min_bundle_epoch, "min_bundle_epoch")
        self._min_revocation_seq = _validate_positive_int(min_revocation_seq, "min_revocation_seq")
        self._ledger_store = ledger_store
        self._require_production_crypto = bool(require_production_crypto)
        self._last_clock_dt: datetime | None = None

    @property
    def verifier_agent_id(self) -> str:
        return self._verifier_agent_id

    @property
    def verifier_key_id(self) -> str:
        return self._verifier_key_id

    @property
    def policy(self) -> VerificationGatePolicy:
        return self._policy

    def _read_trusted_clock(self) -> tuple[str, datetime]:
        try:
            raw = self._clock()
        except Exception as exc:
            raise RuntimeError(f"trusted_clock_unavailable: clock callback failed: {exc}") from exc
        if not isinstance(raw, str) or not raw.strip():
            raise RuntimeError("trusted_clock_unavailable: clock returned empty/non-string timestamp")
        try:
            dt = _parse_iso_utc(raw.strip(), "trusted_clock")
        except Exception as exc:
            raise RuntimeError(f"trusted_clock_unavailable: invalid timestamp {raw!r}: {exc}") from exc
        if self._last_clock_dt is not None and dt < self._last_clock_dt:
            raise PermissionError(
                f"clock_regression: trusted clock moved backwards from {self._last_clock_dt.isoformat()} to {dt.isoformat()}"
            )
        self._last_clock_dt = dt
        return raw.strip(), dt

    def _assert_local_verifier_trust(self, *, attestation_id: str | None = None) -> tuple[str, datetime]:
        """Step 0 / pre-sign Outcome 3B check: verify clock, trust bundle, watermarks, and Verifier key pin/revocation."""
        now_ts, now_dt = self._read_trusted_clock()
        min_ep = self._min_bundle_epoch
        min_seq = self._min_revocation_seq
        if self._ledger_store is not None:
            led_ep, led_seq = self._ledger_store.get_trust_watermarks()
            min_ep = max(min_ep, led_ep)
            min_seq = max(min_seq, led_seq)

        self._trust_bundle.assert_fresh_and_authenticated(
            reference_time=now_ts,
            pinned_trust_root_pubkeys=self._pinned_roots,
            min_bundle_epoch=min_ep,
            min_revocation_seq=min_seq,
            max_future_skew_seconds=self._policy.max_future_skew_s,
            require_production_crypto=self._require_production_crypto,
        )
        pinned_pub = self._trust_bundle.resolve_verifier_pubkey(
            verifier_agent_id=self._verifier_agent_id,
            key_id=self._verifier_key_id,
            attestation_id=attestation_id,
        )
        if pinned_pub != self._pubkey_hex:
            raise PermissionError("TRUST_ANCHOR_UNAUTHENTICATED: verifier private key does not match pinned pubkey")
        return now_ts, now_dt

    def _sign_decision_envelope(
        self,
        *,
        project_id: str,
        research_task_id: str,
        hypothesis_id: str,
        experiment_id: str,
        execution_id: str,
        critic_report_id: str | None,
        verdict: str,
        attestation_id: str | None,
        attestation_jcs_sha256: str | None,
        decision_kind: str,
        epistemic_outcome: str,
        critic_recommendation: str | None,
        proposed_transition: str,
        identity_disjointness_proof: Mapping[str, Any] | None,
        task_evidence_v2_checked: bool,
        task_evidence_v2_context_digest: str | None,
        rejection_reasons: list[str],
        decided_at: str,
    ) -> dict[str, Any]:
        env_seed = jcs_sha256(
            {
                "execution_id": execution_id,
                "decision_kind": decision_kind,
                "verdict": verdict,
                "attestation_id": attestation_id,
                "decided_at": decided_at,
                "verifier_agent_id": self._verifier_agent_id,
            }
        )
        unsigned: dict[str, Any] = {
            "contract": "factory.w5.verification-decision-envelope",
            "contract_version": 1,
            "envelope_id": f"VDE-{env_seed[:16].upper()}",
            "project_id": project_id,
            "research_task_id": research_task_id,
            "hypothesis_id": hypothesis_id,
            "experiment_id": experiment_id,
            "execution_id": execution_id,
            "critic_report_id": critic_report_id,
            "verdict": verdict,
            "attestation_id": attestation_id,
            "attestation_jcs_sha256": attestation_jcs_sha256,
            "decision_kind": decision_kind,
            "epistemic_outcome": epistemic_outcome,
            "critic_recommendation": critic_recommendation,
            "proposed_transition": proposed_transition,
            "state_committed": False,
            "identity_disjointness_proof": (
                dict(identity_disjointness_proof) if identity_disjointness_proof is not None else None
            ),
            "evidence_mode": self._policy.evidence_mode,
            "task_evidence_v2_checked": bool(task_evidence_v2_checked),
            "task_evidence_v2_context_digest": task_evidence_v2_context_digest,
            "rejection_reasons": list(rejection_reasons),
            "gate_policy_digest": self._policy.digest,
            "trust_bundle_version": self._trust_bundle.trust_bundle_version,
            "trust_bundle_epoch": self._trust_bundle.trust_bundle_epoch,
            "revocation_snapshot_seq": self._trust_bundle.revocation_snapshot_seq,
            "trust_tier": self._policy.trust_tier,
            "external_anti_rollback": self._policy.external_anti_rollback,
            "decided_at": decided_at,
            "verifier_agent_id": self._verifier_agent_id,
            "verifier_key_id": self._verifier_key_id,
            "signature_algorithm": "Ed25519",
        }
        sig = _ed25519_sign_payload(
            self._seed_hex,
            _domain_signing_bytes(DOMAIN_VERIFICATION_DECISION_ENVELOPE_V1, unsigned),
            require_production_crypto=self._require_production_crypto,
        )
        signed = dict(unsigned)
        signed["signature"] = sig
        return signed

    def _emit_operational_refusal(
        self,
        *,
        project_id: str,
        research_task_id: str,
        hypothesis_id: str,
        experiment_id: str,
        execution_id: str,
        critic_report_id: str | None,
        critic_recommendation: str | None,
        identity_disjointness_proof: Mapping[str, Any] | None,
        task_evidence_v2_checked: bool,
        task_evidence_v2_context_digest: str | None,
        reasons: list[str],
    ) -> VerificationGateResult:
        # Pre-sign Outcome 3B re-check: if local Verifier trust failed, abort with ZERO signed artifacts!
        decided_at, _ = self._assert_local_verifier_trust(attestation_id=None)
        if self._ledger_store is not None:
            self._ledger_store.advance_trust_watermarks(
                bundle_epoch=self._trust_bundle.trust_bundle_epoch,
                revocation_seq=self._trust_bundle.revocation_snapshot_seq,
                updated_at=decided_at,
            )
        envelope = self._sign_decision_envelope(
            project_id=project_id,
            research_task_id=research_task_id,
            hypothesis_id=hypothesis_id,
            experiment_id=experiment_id,
            execution_id=execution_id,
            critic_report_id=critic_report_id,
            verdict="REFUSED",
            attestation_id=None,
            attestation_jcs_sha256=None,
            decision_kind="OPERATIONAL_VERIFICATION_REFUSAL",
            epistemic_outcome="UNINTERPRETABLE_OPERATIONAL_REFUSAL",
            critic_recommendation=critic_recommendation,
            proposed_transition="NONE_VERIFICATION_REFUSED",
            identity_disjointness_proof=identity_disjointness_proof,
            task_evidence_v2_checked=task_evidence_v2_checked,
            task_evidence_v2_context_digest=task_evidence_v2_context_digest,
            rejection_reasons=reasons,
            decided_at=decided_at,
        )
        return VerificationGateResult(
            decision_kind="OPERATIONAL_VERIFICATION_REFUSAL",
            verdict="REFUSED",
            epistemic_outcome="UNINTERPRETABLE_OPERATIONAL_REFUSAL",
            critic_recommendation=critic_recommendation,
            proposed_transition="NONE_VERIFICATION_REFUSED",
            state_committed=False,
            verification_attestation=None,
            decision_envelope=_deep_freeze(envelope),
            attestation_jcs_sha256=None,
            decision_envelope_digest=jcs_sha256(envelope),
            rejection_reasons=tuple(reasons),
            evidence_mode=self._policy.evidence_mode,
            task_evidence_v2_checked=task_evidence_v2_checked,
            task_evidence_v2_context_digest=task_evidence_v2_context_digest,
        )

    def verify_reviewed_execution(
        self,
        *,
        research_task: Mapping[str, Any],
        hypothesis_set: Mapping[str, Any],
        evidence_bundle: Mapping[str, Any],
        experiment_spec: Mapping[str, Any],
        tool_registry: ToolAllowlistRegistry,
        manifest: Mapping[str, Any],
        authorization: Mapping[str, Any],
        execution_receipt: Mapping[str, Any],
        raw_provenance_receipt: str,
        telemetry_envelope: Mapping[str, Any],
        input_artifacts: Mapping[str, bytes],
        output_artifacts: Mapping[str, bytes],
        source_actor_provenance: Mapping[str, Any],
        recording_provenance: Mapping[str, Any],
        critic_report: Mapping[str, Any] | None,
        critic_review_envelope: Mapping[str, Any] | None,
        expected_executor_id: str,
        expected_attestor_id: str,
        expected_provenance_issuer_id: str,
        expected_sandbox_policy_digest: str,
        expected_resource_policy_digest: str,
        expected_attestor_policy_digest: str,
        expected_dataset_manifest_digest: str | None = None,
        expected_prebound_critic_id: str | None = None,
        extra_upstream_participant_ids: tuple[str, ...] | list[str] | frozenset[str] = (),
        task_evidence_v2_context: Any = None,
    ) -> VerificationGateResult:
        """Independently verify reviewed W5-S3/S4-A execution and emit one of 4 mutually exclusive Gate outcomes.

        Accepts ZERO caller-supplied timestamp/skew overrides or raw actor IDs.
        """
        # Step 0 (Outcome 3B): Verify local Verifier trust anchor, root sig, watermarks, key & trusted clock FIRST.
        # Any failure raises PermissionError/RuntimeError with ZERO signed artifacts emitted!
        now_ts, now_dt = self._assert_local_verifier_trust(attestation_id=None)

        # Extract safe identifiers for operational refusal audit envelopes
        safe_project = str(
            (execution_receipt.get("project_id") if isinstance(execution_receipt, Mapping) else None)
            or (research_task.get("project_id") if isinstance(research_task, Mapping) else None)
            or "UNKNOWN-PROJECT"
        )
        safe_task = str(
            (research_task.get("task_id") if isinstance(research_task, Mapping) else None)
            or (manifest.get("research_task_id") if isinstance(manifest, Mapping) else None)
            or "UNKNOWN-TASK"
        )
        safe_hyp = str(
            (evidence_bundle.get("hypothesis_id") if isinstance(evidence_bundle, Mapping) else None)
            or (manifest.get("hypothesis_id") if isinstance(manifest, Mapping) else None)
            or "UNKNOWN-HYPOTHESIS"
        )
        safe_exp = str(
            (execution_receipt.get("experiment_id") if isinstance(execution_receipt, Mapping) else None)
            or (experiment_spec.get("experiment_id") if isinstance(experiment_spec, Mapping) else None)
            or "UNKNOWN-EXPERIMENT"
        )
        safe_exec = str(
            (execution_receipt.get("execution_id") if isinstance(execution_receipt, Mapping) else None)
            or "UNKNOWN-EXECUTION"
        )
        safe_cr_id = (
            str(critic_report["critic_report_id"])
            if isinstance(critic_report, Mapping) and isinstance(critic_report.get("critic_report_id"), str)
            else None
        )

        # Step 1: Reject EXECUTED -> VERIFIED bypass when CriticReport or signed CriticReviewEnvelope is missing (S4-22)
        if critic_report is None or critic_review_envelope is None:
            return self._emit_operational_refusal(
                project_id=safe_project,
                research_task_id=safe_task,
                hypothesis_id=safe_hyp,
                experiment_id=safe_exp,
                execution_id=safe_exec,
                critic_report_id=safe_cr_id,
                critic_recommendation=None,
                identity_disjointness_proof=None,
                task_evidence_v2_checked=False,
                task_evidence_v2_context_digest=None,
                reasons=["forbidden_bypass_executed_to_verified: CriticReport v1 and signed CriticReviewEnvelope v1 are mandatory"],
            )

        # Step 2: Independently re-verify ExecutionBindingManifest + full W5-S3 acyclic Receipt DAG + artifact bytes (S4-13)
        w5_val = _load_w5_contract_validator()
        try:
            spec_digest = w5_val.require_valid_w5_contract(experiment_spec)
            bundle_digest = w5_val.require_valid_w5_contract(evidence_bundle)
            receipt_digest = w5_val.require_valid_w5_contract(execution_receipt)
            verify_execution_binding_manifest(
                manifest=manifest,
                experiment_spec=experiment_spec,
                tool_registry=tool_registry,
                expected_dataset_manifest_digest=expected_dataset_manifest_digest,
                expected_sandbox_policy_digest=expected_sandbox_policy_digest,
                expected_resource_policy_digest=expected_resource_policy_digest,
                expected_attestor_policy_digest=expected_attestor_policy_digest,
            )
            auth_digest = jcs_sha256(authorization)
            telem_digest = jcs_sha256(telemetry_envelope)
            dag_res = verify_execution_receipt_dag(
                execution_receipt=execution_receipt,
                raw_provenance_receipt=raw_provenance_receipt,
                telemetry_envelope=telemetry_envelope,
                trust_bundle=self._trust_bundle.s3_trust_bundle,
                reference_time=now_ts,
                expected_project_id=str(execution_receipt["project_id"]),
                expected_experiment_id=str(execution_receipt["experiment_id"]),
                expected_executor_id=expected_executor_id,
                expected_attestor_id=expected_attestor_id,
                expected_provenance_issuer_id=expected_provenance_issuer_id,
                expected_experiment_spec_digest=spec_digest,
                expected_protocol_digest=str(experiment_spec["protocol"]["protocol_digest"]),
                expected_tool_registry_digest=str(manifest["tool_registry_digest"]),
                expected_authorization_digest=auth_digest,
                expected_input_digest=str(manifest["dataset_fingerprint"]),
                expected_input_artifacts=input_artifacts,
                expected_output_artifacts=output_artifacts,
                require_production_crypto=self._require_production_crypto,
            )
        except Exception as exc:
            return self._emit_operational_refusal(
                project_id=safe_project,
                research_task_id=safe_task,
                hypothesis_id=safe_hyp,
                experiment_id=safe_exp,
                execution_id=safe_exec,
                critic_report_id=safe_cr_id,
                critic_recommendation=None,
                identity_disjointness_proof=None,
                task_evidence_v2_checked=False,
                task_evidence_v2_context_digest=None,
                reasons=[f"s3_receipt_dag_verification_failed: {exc}"],
            )

        # Step 3: Verify execution actually completed cleanly (zero false VERIFIED/REJECTED on crashed/timed-out runs)
        if (
            dag_res.execution_succeeded is not True
            or dag_res.exit_status != 0
            or dag_res.termination_reason != "COMPLETED"
        ):
            return self._emit_operational_refusal(
                project_id=safe_project,
                research_task_id=safe_task,
                hypothesis_id=safe_hyp,
                experiment_id=safe_exp,
                execution_id=safe_exec,
                critic_report_id=safe_cr_id,
                critic_recommendation=None,
                identity_disjointness_proof=None,
                task_evidence_v2_checked=False,
                task_evidence_v2_context_digest=None,
                reasons=[
                    f"non_interpretable_execution: succeeded={dag_res.execution_succeeded!r}, "
                    f"exit_status={dag_res.exit_status!r}, termination_reason={dag_res.termination_reason!r}"
                ],
            )

        # Step 4: Independently verify CriticReport v1 + Ed25519 CriticReviewEnvelope v1 + signed actor provenance
        # Use a fixed-snapshot clock pinned to this Gate's already-verified trusted clock reading `now_ts`
        verified_input_digest = str(execution_receipt["input_digest"])
        verified_output_digest = str(execution_receipt["output_digest"])
        try:
            critic_verifier = CriticReviewVerifier(
                trust_bundle=self._trust_bundle,
                pinned_trust_root_pubkeys=self._pinned_roots,
                clock=lambda: now_ts,
                min_bundle_epoch=self._min_bundle_epoch,
                min_revocation_seq=self._min_revocation_seq,
                max_cross_domain_clock_skew_s=self._policy.max_cross_domain_clock_skew_s,
                max_future_skew_s=self._policy.max_future_skew_s,
                require_production_crypto=self._require_production_crypto,
            )
            verified_critic = critic_verifier.verify(
                critic_report=critic_report,
                critic_review_envelope=critic_review_envelope,
                research_task=research_task,
                hypothesis_set=hypothesis_set,
                evidence_bundle=evidence_bundle,
                manifest=manifest,
                execution_receipt=execution_receipt,
                raw_provenance_receipt=raw_provenance_receipt,
                telemetry_envelope=telemetry_envelope,
                source_actor_provenance=source_actor_provenance,
                recording_provenance=recording_provenance,
                expected_project_id=str(execution_receipt["project_id"]),
                expected_experiment_id=str(execution_receipt["experiment_id"]),
                expected_execution_id=str(execution_receipt["execution_id"]),
                expected_experiment_spec_digest=spec_digest,
                expected_protocol_digest=str(experiment_spec["protocol"]["protocol_digest"]),
                expected_evidence_bundle_digest=bundle_digest,
                expected_execution_receipt_digest=receipt_digest,
                expected_provenance_receipt_sha256=dag_res.provenance_receipt_sha256,
                expected_telemetry_envelope_digest=telem_digest,
                expected_input_digest=verified_input_digest,
                expected_output_digest=verified_output_digest,
                expected_finished_at=str(execution_receipt["finished_at"]),
                expected_critic_policy_digest=self._expected_critic_policy_digest,
                expected_critic_code_revision=self._expected_critic_code_revision,
                expected_evaluator_config_digest=self._expected_evaluator_config_digest,
                expected_research_task_id=str(research_task["task_id"]),
                expected_hypothesis_id=str(evidence_bundle["hypothesis_id"]),
                expected_prebound_critic_id=expected_prebound_critic_id,
                extra_upstream_participant_ids=extra_upstream_participant_ids,
            )
        except Exception as exc:
            return self._emit_operational_refusal(
                project_id=safe_project,
                research_task_id=safe_task,
                hypothesis_id=safe_hyp,
                experiment_id=safe_exp,
                execution_id=safe_exec,
                critic_report_id=safe_cr_id,
                critic_recommendation=None,
                identity_disjointness_proof=None,
                task_evidence_v2_checked=False,
                task_evidence_v2_context_digest=None,
                reasons=[f"critic_review_verification_failed: {exc}"],
            )

        # Step 5: Verify full pairwise Verifier identity disjointness across ALL roles (including Critic!) (S4-03)
        prov_doc = parse_strict_json(raw_provenance_receipt)
        assert isinstance(prov_doc, Mapping)
        try:
            id_proof = _derive_and_check_verifier_disjointness(
                verifier_agent_id=self._verifier_agent_id,
                critic_id=verified_critic.reviewer_identity,
                research_task=research_task,
                hypothesis_set=hypothesis_set,
                evidence_bundle=evidence_bundle,
                manifest=manifest,
                authorization=authorization,
                execution_receipt=execution_receipt,
                telemetry_envelope=telemetry_envelope,
                prov_doc=prov_doc,
                recording_actor_id=str(critic_review_envelope["recording_actor_id"]),
                source_actor_ids=list(critic_review_envelope["source_actor_ids"]),
                trust_bundle=self._trust_bundle,
                pinned_trust_root_pubkeys=self._pinned_roots,
                extra_upstream_participant_ids=extra_upstream_participant_ids,
            )
            id_proof["critic_policy_digest"] = self._expected_critic_policy_digest
            id_proof["critic_code_revision"] = self._expected_critic_code_revision
            id_proof["evaluator_config_digest"] = self._expected_evaluator_config_digest
        except Exception as exc:
            return self._emit_operational_refusal(
                project_id=verified_critic.project_id,
                research_task_id=str(research_task["task_id"]),
                hypothesis_id=str(evidence_bundle["hypothesis_id"]),
                experiment_id=str(execution_receipt["experiment_id"]),
                execution_id=verified_critic.execution_id,
                critic_report_id=verified_critic.critic_report_id,
                critic_recommendation=verified_critic.recommendation,
                identity_disjointness_proof=None,
                task_evidence_v2_checked=False,
                task_evidence_v2_context_digest=None,
                reasons=[f"verifier_identity_disjointness_failed: {exc}"],
            )

        # Step 6: Optional Task Evidence v2 Gate (W5-C18, S4-26) — ZERO silent fallback to v1!
        # P1-2: Commit SHA is ALWAYS strictly derived from the cryptographically verified manifest['tool_code_revision']!
        v2_checked = False
        v2_digest: str | None = None
        if self._policy.evidence_mode == "v2":
            v2_checked = True
            commit_sha_target = str(manifest["tool_code_revision"])
            try:
                v2_digest = _verify_task_evidence_v2_gate_at(
                    task_evidence_v2_context=task_evidence_v2_context,
                    policy=self._policy,
                    trust_bundle=self._trust_bundle,
                    expected_commit_sha=commit_sha_target,
                    trusted_clock_dt=now_dt,
                    require_production_crypto=self._require_production_crypto,
                )
            except Exception as exc:
                return self._emit_operational_refusal(
                    project_id=verified_critic.project_id,
                    research_task_id=str(research_task["task_id"]),
                    hypothesis_id=str(evidence_bundle["hypothesis_id"]),
                    experiment_id=str(execution_receipt["experiment_id"]),
                    execution_id=verified_critic.execution_id,
                    critic_report_id=verified_critic.critic_report_id,
                    critic_recommendation=verified_critic.recommendation,
                    identity_disjointness_proof=id_proof,
                    task_evidence_v2_checked=True,
                    task_evidence_v2_context_digest=None,
                    reasons=[f"task_evidence_v2_gate_failed: {exc}"],
                )

        # Step 7: Compute deterministic Section 4.2 subject_digest & evidence_digest, then re-verify trust pre-sign!
        subject_digest = compute_verification_subject_digest(
            project_id=verified_critic.project_id,
            research_task_id=str(research_task["task_id"]),
            hypothesis_id=str(evidence_bundle["hypothesis_id"]),
            experiment_id=str(execution_receipt["experiment_id"]),
            execution_id=verified_critic.execution_id,
            experiment_spec_digest=spec_digest,
            protocol_digest=str(experiment_spec["protocol"]["protocol_digest"]),
            execution_receipt_digest=receipt_digest,
            critic_report_id=verified_critic.critic_report_id,
            critic_report_jcs_sha256=verified_critic.critic_report_jcs_sha256,
        )
        evidence_digest = compute_verification_evidence_digest(
            evidence_bundle_digest=bundle_digest,
            evidence_bundle_provenance_digest=str(evidence_bundle["provenance_digest"]),
            input_digest=verified_input_digest,
            output_digest=verified_output_digest,
            provenance_receipt_sha256=dag_res.provenance_receipt_sha256,
            telemetry_envelope_digest=telem_digest,
            critic_review_envelope_digest=verified_critic.critic_review_envelope_digest,
            evidence_mode=self._policy.evidence_mode,
            task_evidence_v2_context_digest=v2_digest,
        )

        # Deterministic attestation_id bound to exact subject+evidence+verifier
        att_seed = jcs_sha256(
            {
                "subject_digest": subject_digest,
                "evidence_digest": evidence_digest,
                "verifier_agent_id": self._verifier_agent_id,
                "recommendation": verified_critic.recommendation,
            }
        )
        attestation_id = f"VA-{att_seed[:16].upper()}"

        # Atomic pre-sign Outcome 3B re-check (including checking if this attestation_id is revoked!)
        verified_at, verified_dt = self._assert_local_verifier_trust(attestation_id=attestation_id)

        # Causal timestamp guard: verified_at MUST NOT predate critic.reviewed_at beyond max_cross_domain_clock_skew_s
        reviewed_dt = _parse_iso_utc(verified_critic.reviewed_at, "critic_report.reviewed_at")
        if (reviewed_dt - verified_dt).total_seconds() > self._policy.max_cross_domain_clock_skew_s:
            return self._emit_operational_refusal(
                project_id=verified_critic.project_id,
                research_task_id=str(research_task["task_id"]),
                hypothesis_id=str(evidence_bundle["hypothesis_id"]),
                experiment_id=str(execution_receipt["experiment_id"]),
                execution_id=verified_critic.execution_id,
                critic_report_id=verified_critic.critic_report_id,
                critic_recommendation=verified_critic.recommendation,
                identity_disjointness_proof=id_proof,
                task_evidence_v2_checked=v2_checked,
                task_evidence_v2_context_digest=v2_digest,
                reasons=[
                    f"causal_timestamp_violation: verified_at {verified_at} precedes critic.reviewed_at {verified_critic.reviewed_at}"
                ],
            )

        rec = verified_critic.recommendation
        if rec == "APPROVE_FOR_VERIFICATION":
            # Outcome 1 — VERIFIED (`T08` proposal)
            att_verdict = "VERIFIED"
            dec_kind = "VERIFIED_PROPOSAL"
            epistemic = "VERIFIED"
            proposed_trans = "T08_CRITIC_REVIEWED_TO_VERIFIED"
            reasons: list[str] = []
        elif rec in {"REJECT", "CHALLENGE", "ABSTAIN"}:
            # Outcome 2 — NON_VERIFICATION_AUDIT (preserves exact REJECT/CHALLENGE/ABSTAIN; Orchestrator runs T09)
            att_verdict = "REJECTED"
            dec_kind = "NON_VERIFICATION_AUDIT"
            epistemic = _RECOMMENDATION_TO_EPISTEMIC[rec]
            proposed_trans = "NONE_ORCHESTRATOR_T09_VIA_CRITIC_REPORT"
            reasons = [
                f"critic_non_approval:{rec}:epistemic_outcome={epistemic}",
                f"failed_checks={list(verified_critic.failed_check_ids)}",
                f"abstained_checks={list(verified_critic.abstained_check_ids)}",
            ]
        else:
            raise ValueError(f"unsupported critic recommendation: {rec!r}")

        unsigned_attestation: dict[str, Any] = {
            "contract": "factory.w5.verification-attestation",
            "contract_version": 1,
            "attestation_id": attestation_id,
            "project_id": verified_critic.project_id,
            "subject_digest": subject_digest,
            "evidence_digest": evidence_digest,
            "provenance_receipt_sha256": dag_res.provenance_receipt_sha256,
            "verifier_agent_id": self._verifier_agent_id,
            "verifier_key_id": self._verifier_key_id,
            "verdict": att_verdict,
            "signature_algorithm": "Ed25519",
            "verified_at": verified_at,
            "max_age_seconds": self._policy.max_attestation_age_s,
            "revocation_check": {
                "checked_at": verified_at,
                "external_pin_verified": True,
                "key_revoked": False,
            },
        }
        att_sig = _ed25519_sign_payload(
            self._seed_hex,
            _domain_signing_bytes(DOMAIN_VERIFICATION_ATTESTATION_V1, unsigned_attestation),
            require_production_crypto=self._require_production_crypto,
        )
        signed_attestation = dict(unsigned_attestation)
        signed_attestation["signature"] = att_sig
        # Strictly validate against frozen UPKB/SCHEMA/w5/verification_attestation.schema.json
        w5_val.require_valid_w5_contract(signed_attestation)
        att_jcs_sha = jcs_sha256(signed_attestation)

        decision_envelope = self._sign_decision_envelope(
            project_id=verified_critic.project_id,
            research_task_id=str(research_task["task_id"]),
            hypothesis_id=str(evidence_bundle["hypothesis_id"]),
            experiment_id=str(execution_receipt["experiment_id"]),
            execution_id=verified_critic.execution_id,
            critic_report_id=verified_critic.critic_report_id,
            verdict=att_verdict,
            attestation_id=attestation_id,
            attestation_jcs_sha256=att_jcs_sha,
            decision_kind=dec_kind,
            epistemic_outcome=epistemic,
            critic_recommendation=rec,
            proposed_transition=proposed_trans,
            identity_disjointness_proof=id_proof,
            task_evidence_v2_checked=v2_checked,
            task_evidence_v2_context_digest=v2_digest,
            rejection_reasons=reasons,
            decided_at=verified_at,
        )
        if self._ledger_store is not None:
            self._ledger_store.advance_trust_watermarks(
                bundle_epoch=self._trust_bundle.trust_bundle_epoch,
                revocation_seq=self._trust_bundle.revocation_snapshot_seq,
                updated_at=verified_at,
            )

        return VerificationGateResult(
            decision_kind=dec_kind,
            verdict=att_verdict,
            epistemic_outcome=epistemic,
            critic_recommendation=rec,
            proposed_transition=proposed_trans,
            state_committed=False,
            verification_attestation=_deep_freeze(signed_attestation),
            decision_envelope=_deep_freeze(decision_envelope),
            attestation_jcs_sha256=att_jcs_sha,
            decision_envelope_digest=jcs_sha256(decision_envelope),
            rejection_reasons=tuple(reasons),
            evidence_mode=self._policy.evidence_mode,
            task_evidence_v2_checked=v2_checked,
            task_evidence_v2_context_digest=v2_digest,
        )


# ---------------------------------------------------------------------------
# 8. Independent VerificationDecisionVerifier (Orchestrator T08 Guard)
# ---------------------------------------------------------------------------


def _verify_attestation_at(
    *,
    verification_attestation: Mapping[str, Any],
    trust_bundle: W5S4TrustBundle,
    policy: VerificationGatePolicy,
    expected_project_id: str,
    expected_subject_digest: str,
    expected_evidence_digest: str,
    expected_provenance_receipt_sha256: str,
    expected_reviewed_at: str,
    trusted_clock_dt: datetime,
    require_production_crypto: bool = False,
) -> tuple[str, str, str]:
    """Verify frozen `VerificationAttestation v1` schema, Ed25519 sig, digests, revocation_check & age bounds.

    Returns `(verifier_agent_id, verifier_key_id, attestation_jcs_sha256)`.
    Accepts optional `max_age_seconds` omitted (falling back to `policy.max_attestation_age_s`) or present
    (`effective_max_age_s = min(att.max_age_seconds, policy.max_attestation_age_s)`).
    """
    if not isinstance(verification_attestation, Mapping):
        raise PermissionError("verification_attestation must be a JSON object")
    verification_attestation = _unfreeze_for_json(verification_attestation)
    w5_val = _load_w5_contract_validator()
    try:
        w5_val.require_valid_w5_contract(verification_attestation)
    except Exception as exc:
        raise PermissionError(f"invalid_verification_attestation_schema: {exc}") from exc

    if verification_attestation.get("contract") != "factory.w5.verification-attestation":
        raise PermissionError("wrong contract for verification_attestation")
    att_id = str(verification_attestation["attestation_id"])
    if not _ATTESTATION_ID_RE.fullmatch(att_id):
        raise PermissionError(f"invalid attestation_id: {att_id!r}")
    if str(verification_attestation["project_id"]) != expected_project_id:
        raise PermissionError("attestation project_id mismatch")
    if str(verification_attestation["subject_digest"]) != expected_subject_digest:
        raise PermissionError("attestation subject_digest mismatch")
    if str(verification_attestation["evidence_digest"]) != expected_evidence_digest:
        raise PermissionError("attestation evidence_digest mismatch")

    verdict = str(verification_attestation["verdict"])
    prov_in_att = verification_attestation.get("provenance_receipt_sha256")
    if verdict == "VERIFIED":
        if prov_in_att != expected_provenance_receipt_sha256:
            raise PermissionError("VERIFIED attestation missing or mismatched provenance_receipt_sha256")
    elif prov_in_att is not None and prov_in_att != expected_provenance_receipt_sha256:
        raise PermissionError("attestation provenance_receipt_sha256 mismatch")

    rev_chk = verification_attestation["revocation_check"]
    if not isinstance(rev_chk, Mapping):
        raise PermissionError("attestation revocation_check invalid")
    if rev_chk.get("external_pin_verified") is not True or rev_chk.get("key_revoked") is not False:
        raise PermissionError(
            "attestation_revocation_check_failed: external_pin_verified must be True and key_revoked must be False"
        )

    ver_id = validate_canonical_agent_id(
        verification_attestation["verifier_agent_id"], "verifier_agent_id", forbid_placeholders=True
    )
    ver_kid = _validate_lower_hex(verification_attestation["verifier_key_id"], _SHA256_LOWER_RE, "verifier_key_id")
    sig = _validate_lower_hex(verification_attestation["signature"], _ED25519_SIG_LOWER_RE, "signature")
    ver_pub = trust_bundle.resolve_verifier_pubkey(
        verifier_agent_id=ver_id,
        key_id=ver_kid,
        attestation_id=att_id,
    )
    unsigned_att = {k: v for k, v in verification_attestation.items() if k != "signature"}
    if not _ed25519_verify_payload(
        ver_pub,
        _domain_signing_bytes(DOMAIN_VERIFICATION_ATTESTATION_V1, unsigned_att),
        sig,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError("invalid_verifier_signature: VerificationAttestation Ed25519 verification failed")

    # Freshness & causal timestamp checks (supports optional `max_age_seconds` per Section 3 & S4-14)
    verified_dt = _parse_iso_utc(str(verification_attestation["verified_at"]), "attestation.verified_at")
    checked_dt = _parse_iso_utc(str(rev_chk["checked_at"]), "attestation.revocation_check.checked_at")
    reviewed_dt = _parse_iso_utc(expected_reviewed_at, "expected_reviewed_at")

    if (reviewed_dt - verified_dt).total_seconds() > policy.max_cross_domain_clock_skew_s:
        raise PermissionError("causal_timestamp_violation: attestation.verified_at precedes critic.reviewed_at")
    if (verified_dt - trusted_clock_dt).total_seconds() > policy.max_future_skew_s:
        raise PermissionError("attestation_future_timestamp: verified_at exceeds max_future_skew_s")
    if (checked_dt - trusted_clock_dt).total_seconds() > policy.max_future_skew_s:
        raise PermissionError("attestation_future_timestamp: revocation_check.checked_at exceeds max_future_skew_s")

    att_max_age_raw = verification_attestation.get("max_age_seconds")
    if att_max_age_raw is not None:
        att_max_age = _validate_finite_num(att_max_age_raw, "attestation.max_age_seconds", allow_zero=False)
        effective_max_age = min(att_max_age, policy.max_attestation_age_s)
    else:
        effective_max_age = policy.max_attestation_age_s

    age_s = (trusted_clock_dt - verified_dt).total_seconds()
    if age_s > effective_max_age:
        raise PermissionError(
            f"attestation_expired: age {age_s:.1f}s exceeds effective_max_age {effective_max_age:.1f}s"
        )
    rev_age_s = (trusted_clock_dt - checked_dt).total_seconds()
    if rev_age_s > effective_max_age:
        raise PermissionError(
            f"revocation_check_expired: age {rev_age_s:.1f}s exceeds effective_max_age {effective_max_age:.1f}s"
        )
    return ver_id, ver_kid, jcs_sha256(verification_attestation)


class VerificationDecisionVerifier:
    """Independent Orchestrator-side `T08` / audit verifier with exclusive internal trusted clock.

    Accepts ZERO caller-supplied `reference_time`, `trusted_clock_dt`, or per-call skew overrides.
    """

    def __init__(
        self,
        *,
        trust_bundle: W5S4TrustBundle,
        pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
        policy: VerificationGatePolicy,
        expected_critic_policy_digest: str,
        expected_critic_code_revision: str,
        expected_evaluator_config_digest: str,
        clock: Callable[[], str] = _utc_now_iso,
        min_bundle_epoch: int = 1,
        min_revocation_seq: int = 1,
        require_production_crypto: bool = False,
    ) -> None:
        if not isinstance(trust_bundle, W5S4TrustBundle):
            raise TypeError("trust_bundle must be a W5S4TrustBundle")
        if not isinstance(policy, VerificationGatePolicy):
            raise TypeError("policy must be a VerificationGatePolicy")
        if not callable(clock):
            raise TypeError("clock must be callable")
        self._trust_bundle = trust_bundle
        self._pinned_roots = _freeze_root_key_map(pinned_trust_root_pubkeys, "pinned_trust_root_pubkeys")
        self._policy = policy
        self._expected_critic_policy_digest = _validate_lower_hex(
            expected_critic_policy_digest, _SHA256_LOWER_RE, "expected_critic_policy_digest"
        )
        self._expected_critic_code_revision = _validate_lower_hex(
            expected_critic_code_revision, _GIT_SHA40_LOWER_RE, "expected_critic_code_revision"
        )
        self._expected_evaluator_config_digest = _validate_lower_hex(
            expected_evaluator_config_digest, _SHA256_LOWER_RE, "expected_evaluator_config_digest"
        )
        self._clock = clock
        self._min_bundle_epoch = _validate_positive_int(min_bundle_epoch, "min_bundle_epoch")
        self._min_revocation_seq = _validate_positive_int(min_revocation_seq, "min_revocation_seq")
        self._require_production_crypto = bool(require_production_crypto)
        self._last_clock_dt: datetime | None = None

    def _read_trusted_clock(self) -> tuple[str, datetime]:
        try:
            raw = self._clock()
        except Exception as exc:
            raise RuntimeError(f"trusted_clock_unavailable: clock callback failed: {exc}") from exc
        if not isinstance(raw, str) or not raw.strip():
            raise RuntimeError("trusted_clock_unavailable: clock returned empty/non-string timestamp")
        try:
            dt = _parse_iso_utc(raw.strip(), "trusted_clock")
        except Exception as exc:
            raise RuntimeError(f"trusted_clock_unavailable: invalid timestamp {raw!r}: {exc}") from exc
        if self._last_clock_dt is not None and dt < self._last_clock_dt:
            raise PermissionError(
                f"clock_regression: verifier clock moved backwards from {self._last_clock_dt.isoformat()} to {dt.isoformat()}"
            )
        self._last_clock_dt = dt
        return raw.strip(), dt

    def verify(
        self,
        *,
        decision_envelope: Mapping[str, Any],
        verification_attestation: Mapping[str, Any] | None,
        research_task: Mapping[str, Any],
        hypothesis_set: Mapping[str, Any],
        evidence_bundle: Mapping[str, Any],
        experiment_spec: Mapping[str, Any],
        manifest: Mapping[str, Any],
        execution_receipt: Mapping[str, Any],
        raw_provenance_receipt: str,
        telemetry_envelope: Mapping[str, Any],
        source_actor_provenance: Mapping[str, Any],
        recording_provenance: Mapping[str, Any],
        critic_report: Mapping[str, Any] | None,
        critic_review_envelope: Mapping[str, Any] | None,
        expected_input_digest: str,
        expected_output_digest: str,
        input_artifacts: Mapping[str, bytes] | None = None,
        output_artifacts: Mapping[str, bytes] | None = None,
        expected_prebound_critic_id: str | None = None,
        extra_upstream_participant_ids: tuple[str, ...] | list[str] | frozenset[str] = (),
        task_evidence_v2_context: Any = None,
    ) -> VerifiedVerificationDecisionResult:
        """Independently verify `VerificationDecisionEnvelope v1` + optional `VerificationAttestation v1` (no caller time/skew!)."""
        now_ts, _ = self._read_trusted_clock()
        now_dt = self._trust_bundle.assert_fresh_and_authenticated(
            reference_time=now_ts,
            pinned_trust_root_pubkeys=self._pinned_roots,
            min_bundle_epoch=self._min_bundle_epoch,
            min_revocation_seq=self._min_revocation_seq,
            max_future_skew_seconds=self._policy.max_future_skew_s,
            require_production_crypto=self._require_production_crypto,
        )

        if not isinstance(decision_envelope, Mapping):
            raise PermissionError("decision_envelope must be a JSON object")
        decision_envelope = _unfreeze_for_json(decision_envelope)
        if verification_attestation is not None:
            if not isinstance(verification_attestation, Mapping):
                raise PermissionError("verification_attestation must be a JSON object or None")
            verification_attestation = _unfreeze_for_json(verification_attestation)
        _validate_exact_keys(decision_envelope, _DECISION_ENVELOPE_KEYS, "decision_envelope")
        if (
            decision_envelope["contract"] != "factory.w5.verification-decision-envelope"
            or decision_envelope["contract_version"] != 1
        ):
            raise PermissionError("invalid decision_envelope contract/version")
        if decision_envelope["state_committed"] is not False:
            raise PermissionError("decision_envelope.state_committed must be strictly False")
        if decision_envelope["signature_algorithm"] != "Ed25519":
            raise PermissionError("invalid decision_envelope signature_algorithm")
        if decision_envelope["trust_tier"] not in _VALID_TRUST_TIERS:
            raise ValueError(f"invalid trust_tier: {decision_envelope['trust_tier']!r}")
        if not isinstance(decision_envelope["external_anti_rollback"], bool):
            raise ValueError("external_anti_rollback must be boolean")
        if (
            decision_envelope["trust_tier"] == "isolated_privileged_service"
            or decision_envelope["external_anti_rollback"] is True
        ):
            raise PermissionError(
                "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE: rejects decision envelope claiming "
                "isolated_privileged_service or external_anti_rollback=True"
            )
        if decision_envelope["gate_policy_digest"] != self._policy.digest:
            raise PermissionError("decision_envelope gate_policy_digest mismatch")
        if (
            decision_envelope["trust_bundle_version"] != self._trust_bundle.trust_bundle_version
            or decision_envelope["trust_bundle_epoch"] != self._trust_bundle.trust_bundle_epoch
            or decision_envelope["revocation_snapshot_seq"] != self._trust_bundle.revocation_snapshot_seq
        ):
            raise PermissionError("decision_envelope trust_bundle metadata mismatch")

        ver_id = validate_canonical_agent_id(
            decision_envelope["verifier_agent_id"], "verifier_agent_id", forbid_placeholders=True
        )
        ver_kid = _validate_lower_hex(decision_envelope["verifier_key_id"], _SHA256_LOWER_RE, "verifier_key_id")
        env_sig = _validate_lower_hex(decision_envelope["signature"], _ED25519_SIG_LOWER_RE, "signature")
        ver_pub = self._trust_bundle.resolve_verifier_pubkey(
            verifier_agent_id=ver_id,
            key_id=ver_kid,
            attestation_id=decision_envelope["attestation_id"],
        )
        unsigned_env = {k: v for k, v in decision_envelope.items() if k != "signature"}
        if not _ed25519_verify_payload(
            ver_pub,
            _domain_signing_bytes(DOMAIN_VERIFICATION_DECISION_ENVELOPE_V1, unsigned_env),
            env_sig,
            require_production_crypto=self._require_production_crypto,
        ):
            raise PermissionError("invalid_verifier_signature: VerificationDecisionEnvelope Ed25519 verification failed")

        dec_kind = str(decision_envelope["decision_kind"])
        verdict = str(decision_envelope["verdict"])
        epistemic = str(decision_envelope["epistemic_outcome"])
        proposed_trans = str(decision_envelope["proposed_transition"])
        reasons = decision_envelope["rejection_reasons"]
        if dec_kind not in _VALID_DECISION_KINDS or verdict not in _VALID_DECISION_VERDICTS:
            raise PermissionError(f"invalid decision_kind={dec_kind!r} or verdict={verdict!r}")
        if epistemic not in _VALID_EPISTEMIC_OUTCOMES or proposed_trans not in _VALID_PROPOSED_TRANSITIONS:
            raise PermissionError(f"invalid epistemic_outcome={epistemic!r} or proposed_transition={proposed_trans!r}")
        if not isinstance(reasons, list) or not all(isinstance(r, str) and r.strip() for r in reasons):
            raise ValueError("rejection_reasons must be a list of non-empty strings")
        if decision_envelope["evidence_mode"] != self._policy.evidence_mode:
            raise PermissionError("decision_envelope evidence_mode mismatch with policy")

        decided_dt = _parse_iso_utc(str(decision_envelope["decided_at"]), "decision_envelope.decided_at")
        if (decided_dt - now_dt).total_seconds() > self._policy.max_future_skew_s:
            raise PermissionError("decision_envelope.decided_at exceeds max_future_skew_s")

        # Case 3A: Authenticated Operational Refusal — MUST have NO VerificationAttestation v1
        if dec_kind == "OPERATIONAL_VERIFICATION_REFUSAL":
            if (
                verdict != "REFUSED"
                or epistemic != "UNINTERPRETABLE_OPERATIONAL_REFUSAL"
                or proposed_trans != "NONE_VERIFICATION_REFUSED"
                or decision_envelope["attestation_id"] is not None
                or decision_envelope["attestation_jcs_sha256"] is not None
                or verification_attestation is not None
                or not reasons
            ):
                raise PermissionError("invalid OPERATIONAL_VERIFICATION_REFUSAL envelope/attestation invariant")
            return VerifiedVerificationDecisionResult(
                decision_kind=dec_kind,
                verdict=verdict,
                epistemic_outcome=epistemic,
                critic_recommendation=decision_envelope["critic_recommendation"],
                proposed_transition=proposed_trans,
                state_committed=False,
                project_id=str(decision_envelope["project_id"]),
                research_task_id=str(decision_envelope["research_task_id"]),
                hypothesis_id=str(decision_envelope["hypothesis_id"]),
                experiment_id=str(decision_envelope["experiment_id"]),
                execution_id=str(decision_envelope["execution_id"]),
                critic_report_id=decision_envelope["critic_report_id"],
                verifier_agent_id=ver_id,
                verifier_key_id=ver_kid,
                attestation_id=None,
                attestation_jcs_sha256=None,
                decision_envelope_digest=jcs_sha256(decision_envelope),
                verification_attestation=None,
                decision_envelope=_deep_freeze(decision_envelope),
                evidence_mode=self._policy.evidence_mode,
                task_evidence_v2_checked=bool(decision_envelope["task_evidence_v2_checked"]),
                rejection_reasons=tuple(reasons),
                decided_at=str(decision_envelope["decided_at"]),
                verified_at=None,
                trust_tier=str(decision_envelope["trust_tier"]),
                external_anti_rollback=bool(decision_envelope["external_anti_rollback"]),
            )

        # Cases 1 & 2 (`VERIFIED_PROPOSAL` / `NON_VERIFICATION_AUDIT`):
        # Independently verify CriticReview + S3 DAG bindings + Verifier disjointness + Attestation!
        if critic_report is None or critic_review_envelope is None or verification_attestation is None:
            raise PermissionError(
                f"{dec_kind} requires CriticReport v1, signed CriticReviewEnvelope v1, and signed VerificationAttestation v1"
            )
        w5_val = _load_w5_contract_validator()
        spec_digest = w5_val.require_valid_w5_contract(experiment_spec)
        bundle_digest = w5_val.require_valid_w5_contract(evidence_bundle)
        receipt_digest = w5_val.require_valid_w5_contract(execution_receipt)
        telem_digest = jcs_sha256(telemetry_envelope)
        prov_sha = hashlib.sha256(raw_provenance_receipt.encode("utf-8")).hexdigest()

        # Independently verify S3 Receipt DAG Ed25519 signatures (provenance receipt + telemetry envelope) & artifact bytes!
        dag_res = verify_execution_receipt_dag(
            execution_receipt=execution_receipt,
            raw_provenance_receipt=raw_provenance_receipt,
            telemetry_envelope=telemetry_envelope,
            trust_bundle=self._trust_bundle.s3_trust_bundle,
            reference_time=now_ts,
            expected_project_id=str(execution_receipt["project_id"]),
            expected_experiment_id=str(execution_receipt["experiment_id"]),
            expected_executor_id=str(execution_receipt["executor_id"]),
            expected_attestor_id=str(manifest["attestor_id"]),
            expected_experiment_spec_digest=spec_digest,
            expected_protocol_digest=str(experiment_spec["protocol"]["protocol_digest"]),
            expected_tool_registry_digest=str(manifest["tool_registry_digest"]),
            expected_authorization_digest=str(telemetry_envelope["authorization_digest"]),
            expected_input_digest=expected_input_digest,
            expected_input_artifacts=input_artifacts,
            expected_output_artifacts=output_artifacts,
            require_production_crypto=self._require_production_crypto,
        )
        if (
            dag_res.execution_succeeded is not True
            or dag_res.exit_status != 0
            or dag_res.termination_reason != "COMPLETED"
            or str(execution_receipt["output_digest"]) != expected_output_digest
        ):
            raise PermissionError("s3_execution_outcome_or_output_digest_invalid_for_t08")

        critic_verifier = CriticReviewVerifier(
            trust_bundle=self._trust_bundle,
            pinned_trust_root_pubkeys=self._pinned_roots,
            clock=lambda: now_ts,
            min_bundle_epoch=self._min_bundle_epoch,
            min_revocation_seq=self._min_revocation_seq,
            max_cross_domain_clock_skew_s=self._policy.max_cross_domain_clock_skew_s,
            max_future_skew_s=self._policy.max_future_skew_s,
            require_production_crypto=self._require_production_crypto,
        )
        verified_critic = critic_verifier.verify(
            critic_report=critic_report,
            critic_review_envelope=critic_review_envelope,
            research_task=research_task,
            hypothesis_set=hypothesis_set,
            evidence_bundle=evidence_bundle,
            manifest=manifest,
            execution_receipt=execution_receipt,
            raw_provenance_receipt=raw_provenance_receipt,
            telemetry_envelope=telemetry_envelope,
            source_actor_provenance=source_actor_provenance,
            recording_provenance=recording_provenance,
            expected_project_id=str(execution_receipt["project_id"]),
            expected_experiment_id=str(execution_receipt["experiment_id"]),
            expected_execution_id=str(execution_receipt["execution_id"]),
            expected_experiment_spec_digest=spec_digest,
            expected_protocol_digest=str(experiment_spec["protocol"]["protocol_digest"]),
            expected_evidence_bundle_digest=bundle_digest,
            expected_execution_receipt_digest=receipt_digest,
            expected_provenance_receipt_sha256=prov_sha,
            expected_telemetry_envelope_digest=telem_digest,
            expected_input_digest=expected_input_digest,
            expected_output_digest=expected_output_digest,
            expected_finished_at=str(execution_receipt["finished_at"]),
            expected_critic_policy_digest=self._expected_critic_policy_digest,
            expected_critic_code_revision=self._expected_critic_code_revision,
            expected_evaluator_config_digest=self._expected_evaluator_config_digest,
            expected_research_task_id=str(research_task["task_id"]),
            expected_hypothesis_id=str(evidence_bundle["hypothesis_id"]),
            expected_prebound_critic_id=expected_prebound_critic_id,
            extra_upstream_participant_ids=extra_upstream_participant_ids,
        )

        prov_doc = parse_strict_json(raw_provenance_receipt)
        assert isinstance(prov_doc, Mapping)
        _derive_and_check_verifier_disjointness(
            verifier_agent_id=ver_id,
            critic_id=verified_critic.reviewer_identity,
            research_task=research_task,
            hypothesis_set=hypothesis_set,
            evidence_bundle=evidence_bundle,
            manifest=manifest,
            authorization=None,
            execution_receipt=execution_receipt,
            telemetry_envelope=telemetry_envelope,
            prov_doc=prov_doc,
            recording_actor_id=str(critic_review_envelope["recording_actor_id"]),
            source_actor_ids=list(critic_review_envelope["source_actor_ids"]),
            trust_bundle=self._trust_bundle,
            pinned_trust_root_pubkeys=self._pinned_roots,
            extra_upstream_participant_ids=extra_upstream_participant_ids,
        )

        # Re-verify optional Task Evidence v2 context when policy.evidence_mode == "v2" (P1-2: strict manifest commit!)
        v2_digest: str | None = None
        if self._policy.evidence_mode == "v2":
            if decision_envelope["task_evidence_v2_checked"] is not True:
                raise PermissionError("evidence_mode='v2' requires task_evidence_v2_checked=True")
            commit_sha_target = str(manifest["tool_code_revision"])
            v2_digest = _verify_task_evidence_v2_gate_at(
                task_evidence_v2_context=task_evidence_v2_context,
                policy=self._policy,
                trust_bundle=self._trust_bundle,
                expected_commit_sha=commit_sha_target,
                trusted_clock_dt=now_dt,
                require_production_crypto=self._require_production_crypto,
            )
            if decision_envelope["task_evidence_v2_context_digest"] != v2_digest:
                raise PermissionError("decision_envelope task_evidence_v2_context_digest mismatch")
        else:
            if decision_envelope["task_evidence_v2_checked"] is not False or decision_envelope["task_evidence_v2_context_digest"] is not None:
                raise PermissionError("evidence_mode='v1' requires task_evidence_v2_checked=False and digest=None")

        # Independently recompute subject_digest & evidence_digest and verify frozen VerificationAttestation v1
        expected_subj = compute_verification_subject_digest(
            project_id=verified_critic.project_id,
            research_task_id=str(research_task["task_id"]),
            hypothesis_id=str(evidence_bundle["hypothesis_id"]),
            experiment_id=str(execution_receipt["experiment_id"]),
            execution_id=verified_critic.execution_id,
            experiment_spec_digest=spec_digest,
            protocol_digest=str(experiment_spec["protocol"]["protocol_digest"]),
            execution_receipt_digest=receipt_digest,
            critic_report_id=verified_critic.critic_report_id,
            critic_report_jcs_sha256=verified_critic.critic_report_jcs_sha256,
        )
        expected_ev = compute_verification_evidence_digest(
            evidence_bundle_digest=bundle_digest,
            evidence_bundle_provenance_digest=str(evidence_bundle["provenance_digest"]),
            input_digest=expected_input_digest,
            output_digest=expected_output_digest,
            provenance_receipt_sha256=prov_sha,
            telemetry_envelope_digest=telem_digest,
            critic_review_envelope_digest=verified_critic.critic_review_envelope_digest,
            evidence_mode=self._policy.evidence_mode,
            task_evidence_v2_context_digest=v2_digest,
        )
        att_ver_id, att_ver_kid, att_jcs_sha = _verify_attestation_at(
            verification_attestation=verification_attestation,
            trust_bundle=self._trust_bundle,
            policy=self._policy,
            expected_project_id=verified_critic.project_id,
            expected_subject_digest=expected_subj,
            expected_evidence_digest=expected_ev,
            expected_provenance_receipt_sha256=prov_sha,
            expected_reviewed_at=verified_critic.reviewed_at,
            trusted_clock_dt=now_dt,
            require_production_crypto=self._require_production_crypto,
        )
        if att_ver_id != ver_id or att_ver_kid != ver_kid:
            raise PermissionError("verifier identity/key mismatch between VerificationAttestation and DecisionEnvelope")
        if (
            decision_envelope["attestation_id"] != verification_attestation["attestation_id"]
            or decision_envelope["attestation_jcs_sha256"] != att_jcs_sha
            or decision_envelope["verdict"] != verification_attestation["verdict"]
        ):
            raise PermissionError("attestation_id, digest, or verdict mismatch between Attestation and DecisionEnvelope")

        # Scope cross-check
        if (
            decision_envelope["project_id"] != verified_critic.project_id
            or decision_envelope["research_task_id"] != str(research_task["task_id"])
            or decision_envelope["hypothesis_id"] != str(evidence_bundle["hypothesis_id"])
            or decision_envelope["experiment_id"] != str(execution_receipt["experiment_id"])
            or decision_envelope["execution_id"] != verified_critic.execution_id
            or decision_envelope["critic_report_id"] != verified_critic.critic_report_id
            or decision_envelope["critic_recommendation"] != verified_critic.recommendation
        ):
            raise PermissionError("decision_envelope scope or critic_recommendation mismatch")

        # Causal ordering: attestation.verified_at <= decision_envelope.decided_at (within skew)
        att_verified_dt = _parse_iso_utc(str(verification_attestation["verified_at"]), "attestation.verified_at")
        if (att_verified_dt - decided_dt).total_seconds() > self._policy.max_cross_domain_clock_skew_s:
            raise PermissionError("causal_timestamp_violation: decided_at precedes attestation.verified_at")

        # Enforce exact outcome semantics
        if dec_kind == "VERIFIED_PROPOSAL":
            if (
                verdict != "VERIFIED"
                or epistemic != "VERIFIED"
                or proposed_trans != "T08_CRITIC_REVIEWED_TO_VERIFIED"
                or verified_critic.recommendation != "APPROVE_FOR_VERIFICATION"
                or bool(reasons)
            ):
                raise PermissionError("invalid VERIFIED_PROPOSAL semantics or non-approving critic")
        elif dec_kind == "NON_VERIFICATION_AUDIT":
            expected_ep = _RECOMMENDATION_TO_EPISTEMIC.get(verified_critic.recommendation)
            if (
                verdict != "REJECTED"
                or verified_critic.recommendation not in {"REJECT", "CHALLENGE", "ABSTAIN"}
                or epistemic != expected_ep
                or proposed_trans != "NONE_ORCHESTRATOR_T09_VIA_CRITIC_REPORT"
                or not reasons
            ):
                raise PermissionError("invalid NON_VERIFICATION_AUDIT semantics or epistemic_outcome mismatch")

        return VerifiedVerificationDecisionResult(
            decision_kind=dec_kind,
            verdict=verdict,
            epistemic_outcome=epistemic,
            critic_recommendation=verified_critic.recommendation,
            proposed_transition=proposed_trans,
            state_committed=False,
            project_id=verified_critic.project_id,
            research_task_id=str(research_task["task_id"]),
            hypothesis_id=str(evidence_bundle["hypothesis_id"]),
            experiment_id=str(execution_receipt["experiment_id"]),
            execution_id=verified_critic.execution_id,
            critic_report_id=verified_critic.critic_report_id,
            verifier_agent_id=ver_id,
            verifier_key_id=ver_kid,
            attestation_id=str(verification_attestation["attestation_id"]),
            attestation_jcs_sha256=att_jcs_sha,
            decision_envelope_digest=jcs_sha256(decision_envelope),
            verification_attestation=_deep_freeze(verification_attestation),
            decision_envelope=_deep_freeze(decision_envelope),
            evidence_mode=self._policy.evidence_mode,
            task_evidence_v2_checked=bool(decision_envelope["task_evidence_v2_checked"]),
            rejection_reasons=tuple(reasons),
            decided_at=str(decision_envelope["decided_at"]),
            verified_at=str(verification_attestation["verified_at"]),
            trust_tier=str(decision_envelope["trust_tier"]),
            external_anti_rollback=bool(decision_envelope["external_anti_rollback"]),
        )


def verify_verification_decision(
    *,
    decision_envelope: Mapping[str, Any],
    verification_attestation: Mapping[str, Any] | None,
    trust_bundle: W5S4TrustBundle,
    pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
    policy: VerificationGatePolicy,
    research_task: Mapping[str, Any],
    hypothesis_set: Mapping[str, Any],
    evidence_bundle: Mapping[str, Any],
    experiment_spec: Mapping[str, Any],
    manifest: Mapping[str, Any],
    execution_receipt: Mapping[str, Any],
    raw_provenance_receipt: str,
    telemetry_envelope: Mapping[str, Any],
    source_actor_provenance: Mapping[str, Any],
    recording_provenance: Mapping[str, Any],
    critic_report: Mapping[str, Any] | None,
    critic_review_envelope: Mapping[str, Any] | None,
    expected_input_digest: str,
    expected_output_digest: str,
    expected_critic_policy_digest: str,
    expected_critic_code_revision: str,
    expected_evaluator_config_digest: str,
    input_artifacts: Mapping[str, bytes] | None = None,
    output_artifacts: Mapping[str, bytes] | None = None,
    expected_prebound_critic_id: str | None = None,
    extra_upstream_participant_ids: tuple[str, ...] | list[str] | frozenset[str] = (),
    task_evidence_v2_context: Any = None,
    min_bundle_epoch: int = 1,
    min_revocation_seq: int = 1,
    require_production_crypto: bool = False,
) -> VerifiedVerificationDecisionResult:
    """Stateless convenience T08 guard strictly using system UTC clock (zero caller time/skew bypass!)."""
    verifier = VerificationDecisionVerifier(
        trust_bundle=trust_bundle,
        pinned_trust_root_pubkeys=pinned_trust_root_pubkeys,
        policy=policy,
        expected_critic_policy_digest=expected_critic_policy_digest,
        expected_critic_code_revision=expected_critic_code_revision,
        expected_evaluator_config_digest=expected_evaluator_config_digest,
        clock=_utc_now_iso,
        min_bundle_epoch=min_bundle_epoch,
        min_revocation_seq=min_revocation_seq,
        require_production_crypto=require_production_crypto,
    )
    return verifier.verify(
        decision_envelope=decision_envelope,
        verification_attestation=verification_attestation,
        research_task=research_task,
        hypothesis_set=hypothesis_set,
        evidence_bundle=evidence_bundle,
        experiment_spec=experiment_spec,
        manifest=manifest,
        execution_receipt=execution_receipt,
        raw_provenance_receipt=raw_provenance_receipt,
        telemetry_envelope=telemetry_envelope,
        source_actor_provenance=source_actor_provenance,
        recording_provenance=recording_provenance,
        critic_report=critic_report,
        critic_review_envelope=critic_review_envelope,
        expected_input_digest=expected_input_digest,
        expected_output_digest=expected_output_digest,
        input_artifacts=input_artifacts,
        output_artifacts=output_artifacts,
        expected_prebound_critic_id=expected_prebound_critic_id,
        extra_upstream_participant_ids=extra_upstream_participant_ids,
        task_evidence_v2_context=task_evidence_v2_context,
    )


def verify_verification_attestation(
    *,
    verification_attestation: Mapping[str, Any],
    trust_bundle: W5S4TrustBundle,
    pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
    policy: VerificationGatePolicy,
    expected_project_id: str,
    expected_subject_digest: str,
    expected_evidence_digest: str,
    expected_provenance_receipt_sha256: str,
    expected_reviewed_at: str,
    min_bundle_epoch: int = 1,
    min_revocation_seq: int = 1,
    require_production_crypto: bool = False,
) -> tuple[str, str, str]:
    """Stateless verification of a standalone frozen `VerificationAttestation v1` strictly using system UTC clock."""
    now_ts = _utc_now_iso()
    now_dt = trust_bundle.assert_fresh_and_authenticated(
        reference_time=now_ts,
        pinned_trust_root_pubkeys=pinned_trust_root_pubkeys,
        min_bundle_epoch=min_bundle_epoch,
        min_revocation_seq=min_revocation_seq,
        max_future_skew_seconds=policy.max_future_skew_s,
        require_production_crypto=require_production_crypto,
    )
    return _verify_attestation_at(
        verification_attestation=verification_attestation,
        trust_bundle=trust_bundle,
        policy=policy,
        expected_project_id=expected_project_id,
        expected_subject_digest=expected_subject_digest,
        expected_evidence_digest=expected_evidence_digest,
        expected_provenance_receipt_sha256=expected_provenance_receipt_sha256,
        expected_reviewed_at=expected_reviewed_at,
        trusted_clock_dt=now_dt,
        require_production_crypto=require_production_crypto,
    )


# ---------------------------------------------------------------------------
# 9. Live Isolated S4-01..S4-28 Conformance Matrix Harness (S4-28)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class W5S4ConformanceRecord:
    """Single mandatory Section 7 W5-S4 conformance test evidence record (`S4-01`–`S4-28`)."""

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
        if not isinstance(self.criterion_id, str) or not _S4_CRITERION_ID_RE.fullmatch(self.criterion_id):
            raise ValueError(f"invalid S4 criterion_id: {self.criterion_id!r}")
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
                raise ValueError(f"W5S4ConformanceRecord.{attr} must be a non-empty string")
        if _EVIDENCE_ARTIFACT_NODE_RE.fullmatch(self.evidence_artifact.strip()) is None:
            raise ValueError(
                f"W5S4ConformanceRecord.evidence_artifact must match '<rel_path.py>::<ClassName>.<method_name>', "
                f"got {self.evidence_artifact!r}"
            )
        if not isinstance(self.evidence_sha256, str) or not _SHA256_HEX_RE.fullmatch(self.evidence_sha256):
            raise ValueError(
                f"W5S4ConformanceRecord.evidence_sha256 must be 64-char lowercase hex, got {self.evidence_sha256!r}"
            )
        if not isinstance(self.passed, bool):
            raise ValueError("W5S4ConformanceRecord.passed must be boolean")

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


def build_default_s4_criterion_specs(platform_name: str | None = None) -> tuple[dict[str, str], ...]:
    """Return the frozen canonical Section 7 `S4-01`–`S4-28` mapping to real unittest nodes."""
    plat = (platform_name or ("windows" if sys.platform == "win32" else sys.platform)).strip().lower()
    s4a_trust = "tests/test_w5_s4a_independent_critic.py::TestW5S4ATrustPolicyAndCanonicalIdentity"
    s4a_critic = "tests/test_w5_s4a_independent_critic.py::TestW5S4AIndependentCriticAndT07Guard"
    s4b_gate = "tests/test_w5_s4b_verification_gate.py::TestW5S4BVerificationGateAndAttestation"
    s4b_ledger = "tests/test_w5_s4b_verification_gate.py::TestW5S4BReviewLedgerIsolationAndIdempotency"
    s4b_e2e = "tests/test_w5_s4b_verification_gate.py::TestW5S4BEndToEndSandboxAndConformance"

    default_lim = (
        f"platform={plat}; ci_same_host_supervisor trust tier; "
        "local SQLite watermarks without external anti-rollback service (external_anti_rollback=False)"
    )
    os_lim = (
        "Windows AppContainer + Win32 Job Object under ci_same_host_supervisor trust tier; external_anti_rollback=False"
        if plat in {"windows", "win32"}
        else "Linux bubblewrap mount/net/pid/ipc/uts namespaces under ci_same_host_supervisor trust tier; external_anti_rollback=False"
    )

    rows: list[tuple[str, str, str, str, str, str]] = [
        ("S4-01", "Valid root-signed W5S4TrustBundle + distinct Critic & Verifier keys + pinned policy/evaluator", "Valid S3 DAG + Critic review + Verification Gate run", "Review and VERIFIED proposal accepted with state_committed=False", f"{s4b_gate}.test_s4_01_happy_path_verified_proposal_and_orchestrator_t08_guard", default_lim),
        ("S4-02", "Critic identity collides with Executor/Author/Authorizer/Attestor/Issuer/Source or non-ASCII/case alias", "Colliding or Unicode-confusable Critic identity", "Fail-closed PermissionError reject (W5-C08)", f"{s4a_critic}.test_s4_02_critic_identity_collisions_including_case_aliases_and_sources", default_lim),
        ("S4-03", "Verifier identity collides with Critic/Executor/Author/Authorizer/Attestor/Issuer/Recording/Source", "Verifier ID colliding with any upstream role including case aliases", "Fail-closed OPERATIONAL_VERIFICATION_REFUSAL & T08 reject (W5-C07/C09)", f"{s4b_gate}.test_s4_03_verifier_identity_collisions_with_all_roles_fail_closed", default_lim),
        ("S4-04", "Public key reused across roles (including trust root) or post-construction TrustBundle mutation", "Duplicate pubkeys across roles and dict mutation after construction", "Fail-closed reject and deep-freeze immutability verified", f"{s4a_trust}.test_s4_04_trust_bundle_cross_role_and_intra_role_key_and_id_disjointness_and_deep_freeze", default_lim),
        ("S4-05", "Unsigned/forged W5S4TrustBundle or unknown/unpinned Critic or Verifier key", "Forged root signature or unpinned Verifier key", "Unauthenticated local refusal with ZERO signed artifacts (W5-C09)", f"{s4b_gate}.test_s4_05_unpinned_key_and_forged_root_trust_anchor_refused", default_lim),
        ("S4-06", "Revoked Critic/Verifier key_id, pubkey, attestation_id, or rolled-back bundle epoch/revocation seq", "Revoked Verifier key/attestation or watermark rollback", "Unauthenticated local refusal with ZERO signed artifacts (W5-C09)", f"{s4b_gate}.test_s4_06_revoked_verifier_key_attestation_and_watermark_rollback_refused", default_lim),
        ("S4-07", "Expired, future-skewed, or stale W5S4TrustBundle or revocation snapshot (including pre-sign)", "Expired/stale W5S4TrustBundle or revocation snapshot", "Unauthenticated local refusal with ZERO signed artifacts", f"{s4b_gate}.test_s4_07_expired_stale_and_presign_expiring_trust_bundle_refused", default_lim),
        ("S4-08", "Attempt to pass caller reference_time/verified_at override or trusted clock regression/outage", "Caller timestamp kwarg + regressing/failing clock callback", "TypeError for absent override; PermissionError/RuntimeError on clock fault", f"{s4b_gate}.test_s4_08_exclusive_trusted_clock_no_override_regression_outage_and_prod_guard", default_lim),
        ("S4-09", "Placeholder Critic ID (W5-CRITIC-PENDING), mismatched prebound critic_id, or policy/evaluator digest", "Mismatched critic_policy_digest / evaluator_config_digest / prebound critic", "Fail-closed reject / OPERATIONAL_VERIFICATION_REFUSAL", f"{s4a_critic}.test_s4_09_prebound_critic_id_and_policy_code_evaluator_pinning", default_lim),
        ("S4-10", "Single-field mutation of CriticReport v1 or CriticReviewEnvelope v1 or unsigned standalone CriticReport", "Mutated CriticReport/Envelope and unsigned CriticReport for T07", "Digest / Ed25519 verification fails closed (W5-C10)", f"{s4a_critic}.test_s4_10_12_13_14_tampering_unsigned_report_and_s3_dag_refusal", default_lim),
        ("S4-11", "Single-field mutation of VerificationAttestation v1 or VerificationDecisionEnvelope v1", "Mutated subject_digest, evidence_digest, verdict, verified_at, signature", "Ed25519 / digest verification fails closed (W5-C10)", f"{s4b_gate}.test_s4_11_single_field_mutation_on_attestation_and_decision_envelope", default_lim),
        ("S4-12", "CriticReport / CriticReviewEnvelope bound to mismatched execution_id, project_id, or provenance_receipt_sha256", "Cross-execution / cross-project Critic binding mismatch", "Fail-closed OPERATIONAL_VERIFICATION_REFUSAL", f"{s4b_gate}.test_s4_12_critic_report_bound_to_mismatched_execution_refused", default_lim),
        ("S4-13", "Tampered W5-S3 Receipt DAG or output artifact bytes passed to Critic or Verification Gate", "Mutated artifact byte or forged S3 provenance receipt", "Gate emits OPERATIONAL_VERIFICATION_REFUSAL with attestation=None (never false REJECTED science)", f"{s4b_gate}.test_s4_13_tampered_s3_dag_or_artifact_bytes_refused_without_attestation", default_lim),
        ("S4-14", "Causal timestamp violation, expired max_age_seconds, or omitted optional max_age_seconds exceeding policy", "Attestation with present/omitted max_age_seconds and causal skew violation", "Accepts omitted max_age_seconds within policy; fails closed when expired or predating review", f"{s4b_gate}.test_s4_14_causal_timestamp_expiry_and_optional_max_age_seconds", default_lim),
        ("S4-15", "VERIFIED attestation missing provenance_receipt_sha256 or external_pin_verified=false / key_revoked=true", "Schema-invalid or revoked VERIFIED attestation", "Schema & runtime fail-closed reject", f"{s4b_gate}.test_s4_15_verified_attestation_mandatory_provenance_and_pin_invariants", default_lim),
        ("S4-16", "Failed or incomplete sandbox execution (execution_succeeded=False, TIMEOUT, CRASH, exit_status!=0)", "Failed/timed-out S3 execution passed to IndependentCritic", "CRITIC_CHK_02 aborts with CRITIC_REVIEW_REFUSED (no CriticReport)", f"{s4a_critic}.test_s4_16_failed_or_timed_out_sandbox_execution_refused_without_critic_report", default_lim),
        ("S4-17", "Valid SHA-256 digest over output missing primary metric, containing NaN/Infinity, or bad direction", "Malformed/NaN ExperimentMetricsOutput with intact SHA-256", "CRITIC_CHK_03/04 = FAIL; Critic rejects (W5-C19)", f"{s4a_critic}.test_s4_17_18_directional_gain_all_three_directions_gte_lte_eq_and_conjunctive_and", default_lim),
        ("S4-18", "Missing primary metric, secondary criterion, missing negative_control, unit mismatch, or gain <= margin", "Vacuous pass attempts across gte/lte/eq and unit mismatches", "CRITIC_CHK_03/04 = FAIL; Critic emits CHALLENGE/REJECT (W5-C19)", f"{s4a_critic}.test_s4_18_vacuous_pass_attempts_missing_negative_control_secondary_criterion_and_unit_mismatch", default_lim),
        ("S4-19", "Primary metric fails success_criteria (gte/lte/eq beyond eq_tolerance) or hypothesis claimed as fact", "Threshold failure and fact overclaim", "CRITIC_CHK_07 = FAIL; Critic rejects (W5-C15, W5-C19)", f"{s4a_critic}.test_s4_19_20_21_confounders_overclaim_fact_ood_abstain_and_incomplete_check_guard", default_lim),
        ("S4-20", "Out-of-distribution domain/entity or degenerate holdout support", "OOD evaluation output through Critic and Verification Gate", "CRITIC_CHK_06 = ABSTAIN; Gate emits NON_VERIFICATION_AUDIT (SCIENTIFIC_ABSTAIN, never VERIFIED, W5-C20)", f"{s4b_gate}.test_s4_20_ood_and_unsupported_domain_abstain_never_verified", default_lim),
        ("S4-21", "Partial checks_executed (6/7), duplicate check ID, inconsistent check_results, or APPROVE with findings", "Incomplete/inconsistent CriticReviewEnvelope passed to Gate & Verifier", "Schema & Gate fail-closed OPERATIONAL_VERIFICATION_REFUSAL", f"{s4b_gate}.test_s4_21_incomplete_critic_checks_and_inconsistent_envelope_rejected_by_gate", default_lim),
        ("S4-22", "Attempt to verify directly from EXECUTED without CriticReport (EXECUTED -> VERIFIED)", "Gate called with critic_report=None & Ledger T08 without T07", "Gate emits OPERATIONAL_VERIFICATION_REFUSAL; Ledger T08 raises PermissionError", f"{s4b_ledger}.test_s4_22_executed_to_verified_bypass_blocked_at_gate_and_ledger", default_lim),
        ("S4-23", "Critic recommends CHALLENGE, REJECT, or ABSTAIN", "All three non-approving Critic recommendations through Gate + Orchestrator T09", "Gate emits NON_VERIFICATION_AUDIT; Orchestrator T09 uses frozen CriticReport v1 preserving distinct epistemic_outcome", f"{s4b_ledger}.test_s4_23_non_approving_critic_non_verification_audit_and_t09_epistemic_preservation", default_lim),
        ("S4-24", "Terminal REJECTED run re-submitted for VERIFIED (REJECTED -> VERIFIED)", "T08 attempted on execution already in terminal REJECTED state", "Strictly forbidden PermissionError; ledger state unchanged", f"{s4b_ledger}.test_s4_24_terminal_rejected_to_verified_permanently_blocked", default_lim),
        ("S4-25", "Idempotent replay of identical T07/T08/T09 vs conflicting digest replay & multiprocess concurrency", "Sequential replay, conflicting digest, concurrent OS subprocesses & crash recovery", "Identical replay returns stored record (0 duplicates); conflicting digest fails closed", f"{s4b_ledger}.test_s4_25_idempotency_conflict_multiprocess_race_and_crash_recovery", default_lim),
        ("S4-26", "Opt-in evidence_mode='v2' with missing, stale, forged, wrong-commit, unauthenticated-object, or wrong-job v2 context (W5-C18)", "Valid signed v2 context passes; missing/stale/wrong-job/wrong-commit/forged/unauthenticated-object fails closed; default v1 offline", "Fail-closed OPERATIONAL_VERIFICATION_REFUSAL with ZERO fallback to v1; v1 default unaffected", f"{s4b_gate}.test_s4_26_opt_in_task_evidence_v2_gate_and_zero_fallback_to_v1", default_lim),
        ("S4-27", "Authoritative UPKB (0001-0006) / World Intelligence DB, symlink/junction/sidecar, A->B->A TOCTOU, or tampered schema/trigger passed to W5S4ReviewLedgerStore", "UPKB SQLite DB, symlink/junction DB/parent/-wal/-shm sidecars, A->B->A TOCTOU swap, and tampered trigger/table DB", "Zero bytes modified; fail-closed PermissionError; state_committed=False", f"{s4b_ledger}.test_s4_27_authoritative_upkb_db_symlinks_junctions_toctou_and_schema_tamper_rejected", default_lim),
        ("S4-28", "End-to-end W5-S1 -> S2 -> S3 -> S4 verified run on real OS sandbox (Linux bwrap & Windows AppContainer)", "Live OS sandbox execution into IndependentCritic -> IndependentVerificationGate -> VerificationDecisionVerifier -> Ledger", "Full verified CriticReport v1 + CriticReviewEnvelope v1 + VerificationAttestation v1 (state_committed=False)", f"{s4b_e2e}.test_s4_28_live_e2e_w5_s1_s2_s3_os_sandbox_into_critic_gate_and_ledger", os_lim),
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


def _canonical_s4_artifact_map(platform_name: str) -> dict[str, str]:
    return {
        spec["criterion_id"]: spec["evidence_artifact"]
        for spec in build_default_s4_criterion_specs(platform_name)
    }


def _validate_s4_records_against_canonical_matrix(
    records: list[dict[str, Any]],
    *,
    platform_name: str,
) -> str:
    expected_map = _canonical_s4_artifact_map(platform_name)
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


def build_w5_s4_conformance_report(
    records: tuple[W5S4ConformanceRecord, ...] | list[W5S4ConformanceRecord],
    *,
    generated_at: str,
    git_revision: str,
    platform: str,
    repo_root: Path | str | None = None,
    require_complete_matrix: bool = True,
) -> dict[str, Any]:
    """Assemble and validate a Section 7 W5-S4 conformance report from caller-supplied records.

    NEVER sets `live_execution_verified=True` or `all_passed=True` (solely `execute_w5_s4_conformance_matrix` can).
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
                f"git_revision_mismatch: report git_revision {rev_clean!r} != actual HEAD {actual_head!r}"
            )

    for rec in records:
        if not isinstance(rec, W5S4ConformanceRecord):
            raise TypeError("records must contain W5S4ConformanceRecord instances")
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
        _validate_s4_records_against_canonical_matrix(serialized, platform_name=plat_clean)

    missing = sorted(ALL_28_S4_CRITERIA - seen)
    if require_complete_matrix and missing:
        raise ValueError(f"incomplete_conformance_matrix: missing criteria {missing!r}")

    passed_count = sum(1 for r in serialized if r["passed"])
    body: dict[str, Any] = {
        "contract": "factory.w5.s4-conformance-report",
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


def execute_w5_s4_conformance_matrix(
    *,
    repo_root: Path | str,
    generated_at: str | None = None,
    git_revision: str | None = None,
    platform: str | None = None,
    criterion_specs: tuple[Mapping[str, str], ...] | list[Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    """Execute the frozen canonical Section 7 `S4-01`–`S4-28` test matrix live from committed Git `HEAD` blobs.

    Reuses W5-S3-D's clean-worktree `git -c core.autocrlf=false archive <HEAD>` per-node isolated `python -B`
    subprocess runner with pre/post `.py`/`.pyc` mutation snapshots.
    Sole code path emitting `live_execution_verified=True` and `all_passed=True` (iff 28/28 live PASS).
    """
    root = Path(repo_root).resolve()
    plat = (platform or ("windows" if sys.platform == "win32" else sys.platform)).strip()
    ts = generated_at.strip() if isinstance(generated_at, str) and generated_at.strip() else _utc_now_iso()
    _parse_iso_utc(ts, "generated_at")

    actual_head = verify_git_worktree_clean(root)
    if git_revision is not None:
        if not isinstance(git_revision, str) or not _GIT_SHA40_RE.fullmatch(git_revision.strip()):
            raise ValueError(f"git_revision must be a 40-char lowercase hex SHA, got {git_revision!r}")
        if git_revision.strip() != actual_head:
            raise ValueError(
                f"git_revision_mismatch: supplied git_revision {git_revision.strip()!r} != actual HEAD {actual_head!r}"
            )
    rev = actual_head

    canonical_specs = build_default_s4_criterion_specs(plat)
    canonical_map = {s["criterion_id"]: s["evidence_artifact"] for s in canonical_specs}

    if criterion_specs is not None:
        supplied_map: dict[str, str] = {}
        for s in criterion_specs:
            cid = str(s.get("criterion_id", ""))
            art = str(s.get("evidence_artifact", ""))
            if cid in supplied_map:
                raise ValueError(f"duplicate criterion_id in criterion_specs: {cid!r}")
            supplied_map[cid] = art
        if set(supplied_map.keys()) != ALL_28_S4_CRITERIA:
            missing = sorted(ALL_28_S4_CRITERIA - set(supplied_map.keys()))
            extra = sorted(set(supplied_map.keys()) - ALL_28_S4_CRITERIA)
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

    head_tar_bytes = _export_git_head_tar_bytes(root, rev)
    node_cache: dict[str, tuple[bool, str, str]] = {}
    records: list[W5S4ConformanceRecord] = []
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
            W5S4ConformanceRecord(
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

    post_head = verify_git_worktree_clean(root)
    if post_head != rev:
        raise ValueError(f"git_head_changed_during_execution: started at {rev}, finished at {post_head}")

    serialized = sorted((r.to_dict() for r in records), key=lambda r: r["criterion_id"])
    _validate_s4_records_against_canonical_matrix(serialized, platform_name=plat)
    passed_count = sum(1 for r in serialized if r["passed"])
    body: dict[str, Any] = {
        "contract": "factory.w5.s4-conformance-report",
        "contract_version": 1,
        "generated_at": ts,
        "git_revision": rev,
        "platform": plat,
        "total_criteria": len(serialized),
        "unique_test_nodes": len(node_cache),
        "passed_criteria": passed_count,
        "failed_criteria": len(serialized) - passed_count,
        "evidence_verified": True,
        "live_execution_verified": True,
        "all_passed": passed_count == 28 and len(serialized) == 28 and len(node_cache) == 28,
        "external_anti_rollback": False,
        "records": serialized,
    }
    report = dict(body)
    report["report_digest"] = jcs_sha256(body)
    return report
