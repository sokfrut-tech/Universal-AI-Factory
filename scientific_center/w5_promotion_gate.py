"""W5-S5-C: Separate Self-Improvement / Promotion Gate, 6-State Durable Switch & Crash Recovery.

Implements Sections 7, 8.2, 8.3, and 9.2 (`S5-24`–`S5-30`) of
`docs/W5_S5_CONTROLLED_PUBLICATION_AND_SELF_IMPROVEMENT_SPEC_2026-12-30.md`:

- Strictly isolated governance boundary (`W5S5PromotionGate` + `W5S5PromotionLedgerStore`),
  completely separate from `T10` Proposal Engine, `T11` UPKBSQLBridge, `W5-S4` Critic/Verifier,
  and authoritative UPKB SQL Core (`0001–0006`).
- Zero edits to frozen `UPKB/SCHEMA/w5/promotion_request.schema.json`, `W5-S0`–`W5-S4` code,
  `WorldKnowledgeStore`, `w5_knowledge_proposal.py`, `w5_publication_bridge.py`, or `0001–0006`.
- Unconditional anti-escalation guard (`S5-SEC-09`): `access_and_permissions` and any automated
  mutation targeting trust roots, `W5S5TrustBundle`, `PromotionPolicy`, safety thresholds, or
  role-disjointness rules raise `PermissionError("self_privilege_escalation_forbidden")`.
- Pre-registered `CandidateArtifactProvenance v1` (`P1-03`), `PromotionEvaluator` emitting
  frozen schema-valid `PromotionRequest v1` + `PromotionGovernanceEnvelope v1` (ZERO request on
  rejection), single-use `PromotionAuthorization v1`, independent `PostSwitchVerificationAttestation v1`,
  explicit `PromotionRevocation v1`, and signed `PromotionReceipt v1`.
- Durable 6-state filesystem + SQLite switch (`PREPARED -> BACKUP_DURABLE -> SWITCH_INTENT ->
  SWITCHED -> VERIFIED -> FINALIZED`), inter-process exclusive lock (`owner_token + PID + start_time`,
  never unlinking live PID locks), read-only `champion_backup_path`, idempotent champion rollback,
  and deterministic `recover_inflight_promotions()` guaranteeing at-most-once compensating rollback
  events (`COUNT == 1`, conflict fails closed `PROMOTION_ROLLBACK_EVENT_CONFLICT`).
"""

from __future__ import annotations

import ctypes
import datetime as _dt
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from .ed25519_pure import public_key_from_seed as _ed25519_public_key_from_seed
from .w5_execution_auth import (
    _domain_signing_bytes,
    _ed25519_sign_payload,
    _ed25519_verify_payload,
    _load_w5_contract_validator,
    _parse_iso_utc,
    _validate_nonempty_trimmed,
    jcs_canonical_utf8,
    jcs_sha256,
    parse_strict_json,
)
from .w5_execution_supervisor import (
    _GIT_SHA40_RE,
    _export_git_head_tar_bytes,
    _run_unittest_node_live,
    verify_evidence_artifact,
    verify_git_worktree_clean,
)
from .w5_independent_critic import (
    _MAX_ALLOWED_FUTURE_SKEW_S,
    _SHA256_LOWER_RE,
    _VALID_TRUST_TIERS,
    _deep_freeze,
    _unfreeze_for_json,
    _utc_now_iso,
    derive_key_id,
    validate_canonical_agent_id,
)
from .w5_knowledge_proposal import (
    W5S5TrustBundle,
    _AUTHORITATIVE_UPKB_TABLES,
    _IS_WINDOWS,
    _win_pin_file_no_delete,
    canonicalize_sqlite_ddl_v1,
)
from .w5_verification_gate import (
    _capture_file_identity,
    _linux_snapshot_regular_fds,
    _posix_create_or_verify_regular_file,
    _verify_parent_chain_no_symlinks,
    _verify_sqlite_sidecars_no_symlinks,
    _win_create_or_verify_regular_file,
)

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True) if _IS_WINDOWS else None
if _kernel32 is not None:
    _kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    _kernel32.CreateFileW.restype = ctypes.c_void_p
    _kernel32.MoveFileExW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
    _kernel32.MoveFileExW.restype = ctypes.c_int
    _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    _kernel32.CloseHandle.restype = ctypes.c_int
    _kernel32.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
    _kernel32.GetFileAttributesW.restype = ctypes.c_uint32
    _kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    _kernel32.OpenProcess.restype = ctypes.c_void_p
    _kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _kernel32.GetExitCodeProcess.restype = ctypes.c_int
    _kernel32.GetProcessTimes.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    _kernel32.GetProcessTimes.restype = ctypes.c_int

_WIN_INVALID_HANDLE = ctypes.c_void_p(-1).value
_WIN_FILE_ATTRIBUTE_READONLY_FLAG = 0x00000001
_WIN_INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF


def _verify_s5_bundle(
    trust_bundle: W5S5TrustBundle,
    *,
    pinned_trust_root_pubkeys: Mapping[str, str],
    reference_time: str,
    min_bundle_epoch: int = 1,
    min_revocation_seq: int = 1,
    require_production_crypto: bool = False,
) -> None:
    trust_bundle.assert_fresh_and_authenticated(
        reference_time=reference_time,
        pinned_trust_root_pubkeys=pinned_trust_root_pubkeys,
        min_bundle_epoch=min_bundle_epoch,
        min_revocation_seq=min_revocation_seq,
        require_production_crypto=require_production_crypto,
    )


def _public_key_from_seed_hex(seed_hex: str) -> str:
    return _ed25519_public_key_from_seed(bytes.fromhex(str(seed_hex).strip())).hex()


def _parse_iso8601_utc(value: Any, field_name: str) -> _dt.datetime:
    return _parse_iso_utc(value, field_name)


def _require_w5_contract_valid(_schema_name: str, payload: Mapping[str, Any]) -> None:
    w5_val = _load_w5_contract_validator()
    w5_val.require_valid_w5_contract(_unfreeze_for_json(payload))

# ---------------------------------------------------------------------------
# 1. Domain Separation Tags, Constants & Anti-Escalation Guards
# ---------------------------------------------------------------------------

DOMAIN_CANDIDATE_ARTIFACT_PROVENANCE_V1 = b"factory.w5.candidate-artifact-provenance.v1"
DOMAIN_PROMOTION_GOVERNANCE_ENVELOPE_V1 = b"factory.w5.promotion-governance-envelope.v1"
DOMAIN_PROMOTION_AUTHORIZATION_V1 = b"factory.w5.promotion-authorization.v1"
DOMAIN_PROMOTION_REVOCATION_V1 = b"factory.w5.promotion-revocation.v1"
DOMAIN_POST_SWITCH_VERIFICATION_ATTESTATION_V1 = b"factory.w5.post-switch-verification-attestation.v1"
DOMAIN_PROMOTION_RECEIPT_V1 = b"factory.w5.promotion-receipt.v1"

ALLOWED_PROMOTION_CHANGE_DOMAINS: frozenset[str] = frozenset(
    {
        "models",
        "agents",
        "prompts_and_policies",
        "code_and_config",
        "memory_and_knowledge_pipelines",
    }
)
FORBIDDEN_PROMOTION_CHANGE_DOMAIN = "access_and_permissions"

VALID_BRIER_MODES: frozenset[str] = frozenset(
    {"probabilistic", "deterministic_pass_rate_zero_error"}
)
VALID_PROMOTION_STAGES: frozenset[str] = frozenset(
    {"SHADOW_ISOLATED", "CANARY_BOUNDED", "PROMOTED_ACTIVE"}
)
SIX_PROMOTION_INTENT_STATES: tuple[str, ...] = (
    "PREPARED",
    "BACKUP_DURABLE",
    "SWITCH_INTENT",
    "SWITCHED",
    "VERIFIED",
    "FINALIZED",
)
_PROMOTION_LEDGER_GENESIS_HASH = "0" * 64

_PROMO_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9._:-]{1,119}$")
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_NONCE_HEX_RE = re.compile(r"^[0-9a-f]{32,64}$")

_FORBIDDEN_ESCALATION_TOKENS: tuple[str, ...] = (
    "access_and_permissions",
    "trust_root",
    "trust_bundle",
    "w5s5trustbundle",
    "w5s4trustbundle",
    "w5s3trustbundle",
    "promotion_policy",
    "proposal_policy",
    "publication_policy",
    "verification_gate_policy",
    "safety_threshold",
    "role_disjointness",
    "tool_allowlist_security",
    "pinned_trust_root",
    "revoked_s5_",
    "security_policy",
)

_PROMOTION_FORBIDDEN_FOREIGN_TABLES: frozenset[str] = _AUTHORITATIVE_UPKB_TABLES | frozenset(
    {
        "w5_s4_ledger_meta",
        "w5_s4_trust_watermarks",
        "w5_s4_execution_states",
        "w5_s4_critic_reviews",
        "w5_s4_verification_decisions",
        "w5_s4_idempotency_keys",
        "w5_s5_ledger_meta",
        "w5_s5_trust_watermarks",
        "w5_s5_proposals",
        "w5_s5_publication_reservations",
        "w5_s5_publication_receipts",
        "w5_s5_idempotency_keys",
    }
)


def _assert_not_privilege_escalation(
    *,
    change_domain: str,
    target_component: str = "",
) -> str:
    """Enforce S5-SEC-09: unconditionally reject access_and_permissions & security-boundary mutations."""
    if not isinstance(change_domain, str) or not change_domain.strip():
        raise PermissionError("self_privilege_escalation_forbidden: empty or non-string change_domain")
    clean_domain = change_domain.strip()
    if clean_domain.lower() == FORBIDDEN_PROMOTION_CHANGE_DOMAIN:
        raise PermissionError(
            "self_privilege_escalation_forbidden: automated mutation of 'access_and_permissions' is forbidden (S5-SEC-09)"
        )
    if clean_domain not in ALLOWED_PROMOTION_CHANGE_DOMAINS:
        raise PermissionError(
            f"self_privilege_escalation_forbidden: unknown/unpermitted change_domain {clean_domain!r}"
        )
    comp_norm = re.sub(r"[^a-z0-9]+", "_", str(target_component or "").strip().lower())
    comp_compact = re.sub(r"[^a-z0-9]+", "", str(target_component or "").strip().lower())
    for tok in _FORBIDDEN_ESCALATION_TOKENS:
        tok_compact = tok.replace("_", "")
        if tok in comp_norm or tok_compact in comp_compact:
            raise PermissionError(
                f"self_privilege_escalation_forbidden: target_component {target_component!r} "
                f"matches protected security boundary token {tok!r} (S5-SEC-09)"
            )
    return clean_domain


def _validate_id(val: Any, field_name: str) -> str:
    if not isinstance(val, str) or not _PROMO_ID_RE.fullmatch(val):
        raise ValueError(f"{field_name} must match ^[A-Z0-9][A-Z0-9._:-]{{1,119}}$, got {val!r}")
    return val


def _validate_hex64(val: Any, field_name: str) -> str:
    if not isinstance(val, str) or not _HEX64_RE.fullmatch(val):
        raise ValueError(f"{field_name} must be 64 lowercase hex chars, got {val!r}")
    return val


def _validate_hex40(val: Any, field_name: str) -> str:
    if not isinstance(val, str) or not _HEX40_RE.fullmatch(val):
        raise ValueError(f"{field_name} must be 40 lowercase hex chars, got {val!r}")
    return val


def _validate_finite_unit_float(val: Any, field_name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise TypeError(f"{field_name} must be a finite float in [0.0, 1.0], got {type(val).__name__}")
    fval = float(val)
    if not math.isfinite(fval) or fval < 0.0 or fval > 1.0:
        raise ValueError(f"{field_name} must be finite in [0.0, 1.0], got {val!r}")
    return fval


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _fsync_file(path: Path) -> None:
    """Fail-closed regular-file durability sync (uses writable handle on Windows for documented FlushFileBuffers)."""
    if _IS_WINDOWS:
        flags = os.O_RDWR | getattr(os, "O_BINARY", 0)
    else:
        flags = os.O_RDONLY
    fd = os.open(str(path), flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_dir(dir_path: Path) -> None:
    """POSIX-only fail-closed directory metadata `os.fsync(dir_fd)`.

    On Windows, public Win32 APIs do not define a supported directory-handle `FlushFileBuffers`
    contract (`NtCreateFile` forbids `GENERIC_WRITE` on directories and `FlushFileBuffers` is not
    listed for Directory Handles). Calling `_fsync_dir` on Windows therefore raises
    `NotImplementedError`; durable Windows replacements MUST use `_durable_atomic_replace()`
    (`MoveFileExW(..., MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)` + regular-file `os.fsync`).
    """
    if _IS_WINDOWS:
        raise NotImplementedError(
            "windows_directory_fsync_unsupported_by_os_contract: use _durable_atomic_replace() "
            "with MoveFileExW(MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)"
        )
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    fd = os.open(str(dir_path), flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _durable_atomic_replace(src_path: Path, dest_path: Path) -> None:
    """Platform-documented fail-closed durable atomic file replacement (Section 7.3).

    - POSIX/Linux: `os.replace(src_path, dest_path)` + fail-closed `os.fsync(parent_dir_fd)`.
    - Windows: documented `MoveFileExW(src_path, dest_path, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)`
      + post-move regular-file `os.fsync(dest_path)` (zero undocumented directory-handle `FlushFileBuffers`).
    """
    if _IS_WINDOWS:
        assert _kernel32 is not None
        _MOVEFILE_REPLACE_EXISTING = 0x00000001
        _MOVEFILE_WRITE_THROUGH = 0x00000008
        if not _kernel32.MoveFileExW(
            str(src_path),
            str(dest_path),
            _MOVEFILE_REPLACE_EXISTING | _MOVEFILE_WRITE_THROUGH,
        ):
            err = ctypes.get_last_error()
            raise OSError(
                f"windows_move_file_write_through_failed: {str(src_path)!r} -> {str(dest_path)!r} (winerr={err})"
            )
        _fsync_file(dest_path)
        return

    os.replace(src_path, dest_path)
    _fsync_dir(dest_path.parent)


def _set_file_readonly(path: Path) -> None:
    """Fail-closed read-only enforcement on immutable champion backup (never fails open)."""
    try:
        os.chmod(path, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
    except OSError as exc:
        raise PermissionError(
            f"champion_backup_readonly_failed: cannot set read-only attribute on {str(path)!r}: {exc}"
        ) from exc

    if _IS_WINDOWS:
        assert _kernel32 is not None
        attrs = int(_kernel32.GetFileAttributesW(str(path)))
        if attrs == _WIN_INVALID_FILE_ATTRIBUTES or (attrs & _WIN_FILE_ATTRIBUTE_READONLY_FLAG) == 0:
            raise PermissionError(
                f"champion_backup_readonly_verification_failed: FILE_ATTRIBUTE_READONLY not confirmed on {str(path)!r}"
            )
    else:
        st = os.stat(path)
        if (st.st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)) != 0:
            raise PermissionError(
                f"champion_backup_readonly_verification_failed: write bits still set ({oct(st.st_mode)}) on {str(path)!r}"
            )


def _write_bytes_durable_atomic(dest_path: Path, data: bytes, *, temp_path: Path) -> str:
    """Write `data` to `temp_path`, fsync, execute `_durable_atomic_replace`, return SHA-256."""
    expected_sha = hashlib.sha256(data).hexdigest()
    with open(temp_path, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    if _sha256_file(temp_path) != expected_sha:
        raise RuntimeError(f"durable_staging_sha256_mismatch: {str(temp_path)!r}")
    _durable_atomic_replace(temp_path, dest_path)
    return expected_sha


def _sign_jcs_object(
    *,
    domain_tag: bytes,
    unsigned_payload: Mapping[str, Any],
    private_key_seed_hex: str,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    msg = _domain_signing_bytes(domain_tag, unsigned_payload)
    sig_hex = _ed25519_sign_payload(
        private_key_seed_hex,
        msg,
        require_production_crypto=require_production_crypto,
    )
    out = dict(unsigned_payload)
    out["signature_algorithm"] = "Ed25519"
    out["signature"] = sig_hex
    return out


def _verify_jcs_signature(
    *,
    domain_tag: bytes,
    signed_obj: Mapping[str, Any],
    expected_pubkey_hex: str,
    require_production_crypto: bool = False,
    error_prefix: str = "signature_verification_failed",
) -> None:
    if signed_obj.get("signature_algorithm") != "Ed25519":
        raise PermissionError(f"{error_prefix}: unsupported signature_algorithm {signed_obj.get('signature_algorithm')!r}")
    sig_hex = signed_obj.get("signature")
    if not isinstance(sig_hex, str) or len(sig_hex) != 128:
        raise PermissionError(f"{error_prefix}: invalid Ed25519 signature format")
    unsigned = {k: v for k, v in signed_obj.items() if k not in {"signature", "signature_algorithm"}}
    msg = _domain_signing_bytes(domain_tag, unsigned)
    if not _ed25519_verify_payload(
        expected_pubkey_hex,
        msg,
        sig_hex,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError(f"{error_prefix}: invalid Ed25519 signature")


# ---------------------------------------------------------------------------
# 2. Immutable PromotionPolicy (Section 7.1, S5-SEC-09)
# ---------------------------------------------------------------------------


class PromotionPolicy:
    """Immutable externally pinned policy governing W5-S5-C Self-Improvement / Promotion Gate."""

    __slots__ = (
        "_policy_version",
        "_allowed_projects",
        "_allowed_change_domains",
        "_require_canary_stage",
        "_max_brier",
        "_min_protected_domain_score",
        "_max_authorization_age_s",
        "_max_clock_skew_s",
        "_trust_tier",
        "_external_anti_rollback",
        "_digest",
    )

    def __init__(
        self,
        *,
        allowed_projects: frozenset[str] | tuple[str, ...] | list[str],
        allowed_change_domains: frozenset[str] | tuple[str, ...] | list[str] = tuple(
            sorted(ALLOWED_PROMOTION_CHANGE_DOMAINS)
        ),
        require_canary_stage: bool = False,
        max_brier: float = 0.25,
        min_protected_domain_score: float = 0.0,
        max_authorization_age_s: float = 3600.0,
        max_clock_skew_s: float = 30.0,
        policy_version: str = "w5-s5-promotion-policy-v1",
        trust_tier: str = "ci_same_host_supervisor",
        external_anti_rollback: bool = False,
    ) -> None:
        if trust_tier not in _VALID_TRUST_TIERS:
            raise ValueError(f"invalid trust_tier: {trust_tier!r}")
        if not isinstance(external_anti_rollback, bool):
            raise TypeError("external_anti_rollback must be a bool")
        if trust_tier == "isolated_privileged_service" or external_anti_rollback:
            raise PermissionError(
                "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE: W5-S5-C runs without an external trusted "
                "checkpoint/anti-rollback service; trust_tier='isolated_privileged_service' and "
                "external_anti_rollback=True are rejected fail-closed"
            )
        if not isinstance(require_canary_stage, bool):
            raise TypeError("require_canary_stage must be a bool")

        projs = frozenset(_validate_nonempty_trimmed(p, "allowed_projects[]") for p in allowed_projects)
        if not projs:
            raise ValueError("allowed_projects must be non-empty")

        domains_list = list(allowed_change_domains)
        if not domains_list:
            raise ValueError("allowed_change_domains must be non-empty")
        validated_domains: set[str] = set()
        for dom in domains_list:
            validated_domains.add(_assert_not_privilege_escalation(change_domain=dom))
        domains = frozenset(validated_domains)

        max_brier_f = _validate_finite_unit_float(max_brier, "max_brier")
        min_prot_f = _validate_finite_unit_float(min_protected_domain_score, "min_protected_domain_score")

        if isinstance(max_authorization_age_s, bool) or not isinstance(max_authorization_age_s, (int, float)):
            raise TypeError("max_authorization_age_s must be finite positive float")
        max_age = float(max_authorization_age_s)
        if not math.isfinite(max_age) or max_age <= 0.0 or max_age > 86400.0:
            raise ValueError("max_authorization_age_s must be in (0, 86400]")

        if isinstance(max_clock_skew_s, bool) or not isinstance(max_clock_skew_s, (int, float)):
            raise TypeError("max_clock_skew_s must be finite non-negative float")
        max_skew = float(max_clock_skew_s)
        if not math.isfinite(max_skew) or max_skew < 0.0 or max_skew > _MAX_ALLOWED_FUTURE_SKEW_S:
            raise ValueError(f"max_clock_skew_s must be in [0, {_MAX_ALLOWED_FUTURE_SKEW_S}]")

        pv = _validate_nonempty_trimmed(policy_version, "policy_version")

        canonical = {
            "policy_version": pv,
            "allowed_projects": sorted(projs),
            "allowed_change_domains": sorted(domains),
            "require_canary_stage": require_canary_stage,
            "max_brier": max_brier_f,
            "min_protected_domain_score": min_prot_f,
            "max_authorization_age_s": max_age,
            "max_clock_skew_s": max_skew,
            "trust_tier": trust_tier,
            "external_anti_rollback": external_anti_rollback,
        }
        digest = jcs_sha256(canonical)

        object.__setattr__(self, "_policy_version", pv)
        object.__setattr__(self, "_allowed_projects", projs)
        object.__setattr__(self, "_allowed_change_domains", domains)
        object.__setattr__(self, "_require_canary_stage", require_canary_stage)
        object.__setattr__(self, "_max_brier", max_brier_f)
        object.__setattr__(self, "_min_protected_domain_score", min_prot_f)
        object.__setattr__(self, "_max_authorization_age_s", max_age)
        object.__setattr__(self, "_max_clock_skew_s", max_skew)
        object.__setattr__(self, "_trust_tier", trust_tier)
        object.__setattr__(self, "_external_anti_rollback", external_anti_rollback)
        object.__setattr__(self, "_digest", digest)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"PromotionPolicy is immutable; cannot set {name!r}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"PromotionPolicy is immutable; cannot delete {name!r}")

    @property
    def policy_version(self) -> str:
        return self._policy_version

    @property
    def allowed_projects(self) -> frozenset[str]:
        return self._allowed_projects

    @property
    def allowed_change_domains(self) -> frozenset[str]:
        return self._allowed_change_domains

    @property
    def require_canary_stage(self) -> bool:
        return self._require_canary_stage

    @property
    def max_brier(self) -> float:
        return self._max_brier

    @property
    def min_protected_domain_score(self) -> float:
        return self._min_protected_domain_score

    @property
    def max_authorization_age_s(self) -> float:
        return self._max_authorization_age_s

    @property
    def max_clock_skew_s(self) -> float:
        return self._max_clock_skew_s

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
# 3. Isolated W5S5PromotionLedgerStore (OS TOCTOU + Strict DDL + At-Most-Once Rollback)
# ---------------------------------------------------------------------------

_W5_S5_PROMOTION_LEDGER_SCHEMA_VERSION = "w5-s5-promotion-ledger-v1"

_EXPECTED_PROMO_TABLE_DDL: Mapping[str, str] = MappingProxyType(
    {
        "w5_s5_promotion_ledger_meta": (
            "CREATE TABLE w5_s5_promotion_ledger_meta ("
            "singleton_id INTEGER PRIMARY KEY CHECK(singleton_id = 1), "
            "schema_version TEXT NOT NULL, "
            "schema_sha256 TEXT NOT NULL CHECK(length(schema_sha256) = 64), "
            "created_at TEXT NOT NULL)"
        ),
        "w5_s5_promotion_watermarks": (
            "CREATE TABLE w5_s5_promotion_watermarks ("
            "singleton_id INTEGER PRIMARY KEY CHECK(singleton_id = 1), "
            "highest_bundle_epoch INTEGER NOT NULL CHECK(highest_bundle_epoch >= 1), "
            "highest_revocation_seq INTEGER NOT NULL CHECK(highest_revocation_seq >= 1), "
            "updated_at TEXT NOT NULL)"
        ),
        "w5_s5_promotion_evaluations": (
            "CREATE TABLE w5_s5_promotion_evaluations ("
            "promotion_id TEXT PRIMARY KEY, "
            "project_id TEXT NOT NULL, "
            "change_domain TEXT NOT NULL, "
            "candidate_digest TEXT NOT NULL CHECK(length(candidate_digest) = 64), "
            "champion_digest TEXT NOT NULL CHECK(length(champion_digest) = 64), "
            "outcome TEXT NOT NULL CHECK(outcome IN ('REJECTED_EVAL','ELIGIBLE_FOR_PROMOTION')), "
            "target_stage TEXT NOT NULL CHECK(target_stage IN ('SHADOW_ISOLATED','CANARY_BOUNDED','PROMOTED_ACTIVE')), "
            "promotion_request_jcs_sha256 TEXT, "
            "governance_envelope_digest TEXT, "
            "promotion_request_json TEXT, "
            "governance_envelope_json TEXT, "
            "rejection_reasons_json TEXT NOT NULL, "
            "recorded_at TEXT NOT NULL)"
        ),
        "w5_s5_promotion_intents": (
            "CREATE TABLE w5_s5_promotion_intents ("
            "promotion_intent_id TEXT PRIMARY KEY, "
            "promotion_id TEXT NOT NULL, "
            "project_id TEXT NOT NULL, "
            "authorization_id TEXT NOT NULL UNIQUE, "
            "nonce TEXT NOT NULL UNIQUE, "
            "change_domain TEXT NOT NULL, "
            "target_stage TEXT NOT NULL CHECK(target_stage IN ('SHADOW_ISOLATED','CANARY_BOUNDED','PROMOTED_ACTIVE')), "
            "active_path TEXT NOT NULL, "
            "candidate_digest TEXT NOT NULL CHECK(length(candidate_digest) = 64), "
            "champion_digest TEXT NOT NULL CHECK(length(champion_digest) = 64), "
            "champion_backup_path TEXT, "
            "champion_backup_sha256 TEXT, "
            "candidate_tmp_path TEXT, "
            "state TEXT NOT NULL CHECK(state IN ('PREPARED','BACKUP_DURABLE','SWITCH_INTENT','SWITCHED','VERIFIED','FINALIZED')), "
            "final_outcome TEXT CHECK(final_outcome IS NULL OR final_outcome IN ("
            "'PROMOTED_ACTIVE','CANARY_BOUNDED','SHADOW_ISOLATED','BURNED_ABORTED',"
            "'ROLLED_BACK_POST_SWITCH','ROLLED_BACK_CRASH_RECOVERY','ROLLED_BACK_REVOCATION')), "
            "post_switch_attestation_json TEXT, "
            "post_switch_verifier_id TEXT NOT NULL, "
            "created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL)"
        ),
        "w5_s5_promotion_events": (
            "CREATE TABLE w5_s5_promotion_events ("
            "seq INTEGER PRIMARY KEY AUTOINCREMENT, "
            "event_id TEXT NOT NULL UNIQUE, "
            "promotion_intent_id TEXT NOT NULL, "
            "promotion_id TEXT NOT NULL, "
            "project_id TEXT NOT NULL, "
            "event_type TEXT NOT NULL, "
            "rollback_idempotency_key TEXT UNIQUE, "
            "canonical_rollback_payload_sha256 TEXT, "
            "payload_json TEXT NOT NULL, "
            "previous_hash TEXT NOT NULL CHECK(length(previous_hash) = 64), "
            "event_hash TEXT NOT NULL CHECK(length(event_hash) = 64), "
            "occurred_at TEXT NOT NULL)"
        ),
        "w5_s5_promotion_receipts": (
            "CREATE TABLE w5_s5_promotion_receipts ("
            "receipt_id TEXT PRIMARY KEY, "
            "promotion_intent_id TEXT NOT NULL UNIQUE, "
            "promotion_id TEXT NOT NULL, "
            "project_id TEXT NOT NULL, "
            "target_stage TEXT NOT NULL, "
            "receipt_json TEXT NOT NULL, "
            "recorded_at TEXT NOT NULL)"
        ),
        "w5_s5_promotion_revocations": (
            "CREATE TABLE w5_s5_promotion_revocations ("
            "revocation_id TEXT PRIMARY KEY, "
            "promotion_intent_id TEXT NOT NULL UNIQUE, "
            "promotion_id TEXT NOT NULL, "
            "project_id TEXT NOT NULL, "
            "revocation_json TEXT NOT NULL, "
            "recorded_at TEXT NOT NULL)"
        ),
        "w5_s5_promotion_stage_history": (
            "CREATE TABLE w5_s5_promotion_stage_history ("
            "promotion_id TEXT NOT NULL, "
            "project_id TEXT NOT NULL, "
            "candidate_digest TEXT NOT NULL CHECK(length(candidate_digest) = 64), "
            "stage TEXT NOT NULL CHECK(stage IN ('SHADOW_ISOLATED','CANARY_BOUNDED','PROMOTED_ACTIVE')), "
            "promotion_intent_id TEXT NOT NULL, "
            "recorded_at TEXT NOT NULL, "
            "PRIMARY KEY (promotion_id, stage))"
        ),
    }
)

_EXPECTED_PROMO_TRIGGER_DDL: Mapping[str, str] = MappingProxyType(
    {
        "trg_w5_s5_promo_meta_no_update": (
            "CREATE TRIGGER trg_w5_s5_promo_meta_no_update BEFORE UPDATE ON w5_s5_promotion_ledger_meta "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_ledger_meta is immutable'); END"
        ),
        "trg_w5_s5_promo_meta_no_delete": (
            "CREATE TRIGGER trg_w5_s5_promo_meta_no_delete BEFORE DELETE ON w5_s5_promotion_ledger_meta "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_ledger_meta cannot be deleted'); END"
        ),
        "trg_w5_s5_promo_watermarks_no_delete": (
            "CREATE TRIGGER trg_w5_s5_promo_watermarks_no_delete BEFORE DELETE ON w5_s5_promotion_watermarks "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_watermarks cannot be deleted'); END"
        ),
        "trg_w5_s5_promo_watermarks_monotonic": (
            "CREATE TRIGGER trg_w5_s5_promo_watermarks_monotonic BEFORE UPDATE ON w5_s5_promotion_watermarks "
            "WHEN NEW.highest_bundle_epoch < OLD.highest_bundle_epoch OR NEW.highest_revocation_seq < OLD.highest_revocation_seq "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_watermarks rollback forbidden'); END"
        ),
        "trg_w5_s5_promo_evals_no_update": (
            "CREATE TRIGGER trg_w5_s5_promo_evals_no_update BEFORE UPDATE ON w5_s5_promotion_evaluations "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_evaluations is append-only'); END"
        ),
        "trg_w5_s5_promo_evals_no_delete": (
            "CREATE TRIGGER trg_w5_s5_promo_evals_no_delete BEFORE DELETE ON w5_s5_promotion_evaluations "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_evaluations cannot be deleted'); END"
        ),
        "trg_w5_s5_promo_intents_no_delete": (
            "CREATE TRIGGER trg_w5_s5_promo_intents_no_delete BEFORE DELETE ON w5_s5_promotion_intents "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_intents cannot be deleted'); END"
        ),
        "trg_w5_s5_promo_intents_terminal_guard": (
            "CREATE TRIGGER trg_w5_s5_promo_intents_terminal_guard BEFORE UPDATE ON w5_s5_promotion_intents "
            "WHEN OLD.state = 'FINALIZED' "
            "OR NEW.promotion_id != OLD.promotion_id "
            "OR NEW.project_id != OLD.project_id "
            "OR NEW.authorization_id != OLD.authorization_id "
            "OR NEW.nonce != OLD.nonce "
            "OR NEW.candidate_digest != OLD.candidate_digest "
            "OR NEW.champion_digest != OLD.champion_digest "
            "OR NEW.active_path != OLD.active_path "
            "OR NEW.post_switch_verifier_id != OLD.post_switch_verifier_id "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_intents immutable fields or finalized state cannot change'); END"
        ),
        "trg_w5_s5_promo_events_no_update": (
            "CREATE TRIGGER trg_w5_s5_promo_events_no_update BEFORE UPDATE ON w5_s5_promotion_events "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_events is append-only'); END"
        ),
        "trg_w5_s5_promo_events_no_delete": (
            "CREATE TRIGGER trg_w5_s5_promo_events_no_delete BEFORE DELETE ON w5_s5_promotion_events "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_events cannot be deleted'); END"
        ),
        "trg_w5_s5_promo_receipts_no_update": (
            "CREATE TRIGGER trg_w5_s5_promo_receipts_no_update BEFORE UPDATE ON w5_s5_promotion_receipts "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_receipts is immutable'); END"
        ),
        "trg_w5_s5_promo_receipts_no_delete": (
            "CREATE TRIGGER trg_w5_s5_promo_receipts_no_delete BEFORE DELETE ON w5_s5_promotion_receipts "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_receipts cannot be deleted'); END"
        ),
        "trg_w5_s5_promo_revocations_no_update": (
            "CREATE TRIGGER trg_w5_s5_promo_revocations_no_update BEFORE UPDATE ON w5_s5_promotion_revocations "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_revocations is immutable'); END"
        ),
        "trg_w5_s5_promo_revocations_no_delete": (
            "CREATE TRIGGER trg_w5_s5_promo_revocations_no_delete BEFORE DELETE ON w5_s5_promotion_revocations "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_revocations cannot be deleted'); END"
        ),
        "trg_w5_s5_promo_stages_no_update": (
            "CREATE TRIGGER trg_w5_s5_promo_stages_no_update BEFORE UPDATE ON w5_s5_promotion_stage_history "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_stage_history is append-only'); END"
        ),
        "trg_w5_s5_promo_stages_no_delete": (
            "CREATE TRIGGER trg_w5_s5_promo_stages_no_delete BEFORE DELETE ON w5_s5_promotion_stage_history "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_promotion_stage_history cannot be deleted'); END"
        ),
    }
)

_EXPECTED_PROMO_SCHEMA_SHA256 = jcs_sha256(
    {
        "schema_version": _W5_S5_PROMOTION_LEDGER_SCHEMA_VERSION,
        "tables": {k: canonicalize_sqlite_ddl_v1(v) for k, v in _EXPECTED_PROMO_TABLE_DDL.items()},
        "triggers": {k: canonicalize_sqlite_ddl_v1(v) for k, v in _EXPECTED_PROMO_TRIGGER_DDL.items()},
    }
)


def _compute_promotion_event_hash(
    *,
    project_id: str,
    event_id: str,
    event_type: str,
    promotion_intent_id: str,
    occurred_at: str,
    payload_sha256: str,
    previous_hash: str,
) -> str:
    return jcs_sha256(
        {
            "chain_version": 1,
            "project_id": project_id,
            "event_id": event_id,
            "event_type": event_type,
            "promotion_intent_id": promotion_intent_id,
            "occurred_at": occurred_at,
            "payload_sha256": payload_sha256,
            "previous_hash": previous_hash,
        }
    )


def compute_rollback_idempotency_key(
    *,
    promotion_intent_id: str,
    champion_digest: str,
    candidate_digest: str,
    rollback_reason: str,
) -> str:
    """Normative Section 7.3 deterministic rollback idempotency key."""
    return jcs_sha256(
        {
            "intent_id": promotion_intent_id,
            "action": "ROLLBACK",
            "champion_digest": champion_digest,
            "candidate_digest": candidate_digest,
            "rollback_reason": rollback_reason,
        }
    )


def _verify_existing_promo_ledger_schema_strict(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    ).fetchall()
    tables_found: dict[str, str] = {}
    triggers_found: dict[str, str] = {}
    for obj_type, obj_name, obj_sql in rows:
        t = str(obj_type)
        n = str(obj_name)
        s = canonicalize_sqlite_ddl_v1(str(obj_sql or "")) if obj_sql else ""
        if t == "table":
            if n in _PROMOTION_FORBIDDEN_FOREIGN_TABLES:
                raise PermissionError(
                    f"authoritative_or_foreign_db_rejected: W5S5PromotionLedgerStore refuses foreign table {n!r}"
                )
            tables_found[n] = s
        elif t == "trigger":
            triggers_found[n] = s
        elif t == "index":
            continue
        else:
            raise PermissionError(
                f"promotion_ledger_schema_or_trigger_tampered: unexpected sqlite_master object type={t!r} name={n!r}"
            )

    expected_tables = set(_EXPECTED_PROMO_TABLE_DDL.keys())
    if set(tables_found.keys()) != expected_tables:
        missing = sorted(expected_tables - set(tables_found.keys()))
        extra = sorted(set(tables_found.keys()) - expected_tables)
        raise PermissionError(
            f"promotion_ledger_schema_or_trigger_tampered: table mismatch (missing={missing!r}, extra={extra!r})"
        )
    for tname, exp_ddl in _EXPECTED_PROMO_TABLE_DDL.items():
        if tables_found[tname] != canonicalize_sqlite_ddl_v1(exp_ddl):
            raise PermissionError(f"promotion_ledger_schema_or_trigger_tampered: table {tname!r} DDL mismatch")

    expected_triggers = set(_EXPECTED_PROMO_TRIGGER_DDL.keys())
    if set(triggers_found.keys()) != expected_triggers:
        missing_t = sorted(expected_triggers - set(triggers_found.keys()))
        extra_t = sorted(set(triggers_found.keys()) - expected_triggers)
        raise PermissionError(
            f"promotion_ledger_schema_or_trigger_tampered: trigger mismatch (missing={missing_t!r}, extra={extra_t!r})"
        )
    for trg_name, exp_trg in _EXPECTED_PROMO_TRIGGER_DDL.items():
        if triggers_found[trg_name] != canonicalize_sqlite_ddl_v1(exp_trg):
            raise PermissionError(
                f"promotion_ledger_schema_or_trigger_tampered: trigger {trg_name!r} DDL tampered/no-op"
            )

    meta = conn.execute(
        "SELECT schema_version, schema_sha256 FROM w5_s5_promotion_ledger_meta WHERE singleton_id = 1"
    ).fetchone()
    if (
        meta is None
        or str(meta[0]) != _W5_S5_PROMOTION_LEDGER_SCHEMA_VERSION
        or str(meta[1]) != _EXPECTED_PROMO_SCHEMA_SHA256
    ):
        raise PermissionError("promotion_ledger_schema_or_trigger_tampered: invalid metadata version or digest")


class W5S5PromotionLedgerStore:
    """Isolated SQLite promotion ledger & durable 6-state journal (strictly separate from UPKB & S5-A staging)."""

    def __init__(self, db_path: str | Path) -> None:
        raw_str = str(db_path)
        if not raw_str or raw_str == ":memory:" or raw_str.startswith("file:"):
            raise ValueError("W5S5PromotionLedgerStore requires a regular filesystem path (no :memory: or URI)")
        self._db_path = _verify_parent_chain_no_symlinks(Path(raw_str))
        _verify_sqlite_sidecars_no_symlinks(self._db_path)

        if _IS_WINDOWS:
            self._file_identity: tuple[int, ...] = _win_create_or_verify_regular_file(self._db_path)
        else:
            self._file_identity = _posix_create_or_verify_regular_file(self._db_path)

        self._initialize_and_verify_schema()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _connect_verified(self) -> sqlite3.Connection:
        _verify_parent_chain_no_symlinks(self._db_path)
        _verify_sqlite_sidecars_no_symlinks(self._db_path, open_check=True)

        win_pin_handle: Any = None
        linux_pre_fds: set[tuple[int, int, int]] | None = None
        try:
            if _IS_WINDOWS:
                win_pin_handle, pre_id = _win_pin_file_no_delete(self._db_path)
                if pre_id != self._file_identity:
                    raise PermissionError("toctou_file_identity_changed: promotion ledger DB identity changed")
            else:
                pre_id = _capture_file_identity(self._db_path, open_check=True)
                if pre_id != self._file_identity:
                    raise PermissionError("toctou_file_identity_changed: promotion ledger DB identity changed")
                if Path("/proc/self/fd").is_dir():
                    linux_pre_fds = _linux_snapshot_regular_fds()

            conn = sqlite3.connect(str(self._db_path), timeout=30.0, isolation_level=None)
            try:
                conn.execute("PRAGMA busy_timeout = 30000;")
                conn.execute("PRAGMA foreign_keys = ON;")
                conn.execute("SELECT name FROM sqlite_master LIMIT 1;").fetchall()

                if not _IS_WINDOWS and linux_pre_fds is not None:
                    post_fds = _linux_snapshot_regular_fds()
                    new_fds = post_fds - linux_pre_fds
                    expected_dev, expected_ino = int(self._file_identity[0]), int(self._file_identity[1])
                    if not any(dev == expected_dev and ino == expected_ino for _, dev, ino in new_fds):
                        raise PermissionError(
                            "toctou_opened_fd_identity_mismatch: SQLite opened unexpected inode on promotion ledger"
                        )

                post_id = _capture_file_identity(self._db_path, open_check=False)
                if post_id != self._file_identity:
                    raise PermissionError("toctou_file_identity_changed: promotion ledger DB changed during connect")
                _verify_sqlite_sidecars_no_symlinks(self._db_path, open_check=False)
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
            # Inspect inside BEGIN IMMEDIATE BEFORE WAL pragma or ANY DDL (0 bytes modified on foreign/UPKB DB!)
            conn.execute("BEGIN IMMEDIATE;")
            is_empty = False
            try:
                rows = conn.execute(
                    "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                ).fetchall()
                if len(rows) == 0:
                    is_empty = True
                else:
                    _verify_existing_promo_ledger_schema_strict(conn)
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
            conn.execute("COMMIT;")

            if not is_empty:
                conn.execute("PRAGMA synchronous = FULL;")
                conn.execute("PRAGMA foreign_keys = ON;")
                _verify_sqlite_sidecars_no_symlinks(self._db_path, open_check=False)
                return

            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = FULL;")
            conn.execute("PRAGMA foreign_keys = ON;")
            _verify_sqlite_sidecars_no_symlinks(self._db_path, open_check=False)

            conn.execute("BEGIN IMMEDIATE;")
            try:
                rows_after = conn.execute(
                    "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                ).fetchall()
                if len(rows_after) == 0:
                    now_ts = _utc_now_iso()
                    for tname, ddl in _EXPECTED_PROMO_TABLE_DDL.items():
                        conn.execute(ddl)
                    for trg_name, trg_ddl in _EXPECTED_PROMO_TRIGGER_DDL.items():
                        conn.execute(trg_ddl)
                    conn.execute(
                        "INSERT INTO w5_s5_promotion_ledger_meta (singleton_id, schema_version, schema_sha256, created_at) "
                        "VALUES (1, ?, ?, ?)",
                        (_W5_S5_PROMOTION_LEDGER_SCHEMA_VERSION, _EXPECTED_PROMO_SCHEMA_SHA256, now_ts),
                    )
                    conn.execute(
                        "INSERT INTO w5_s5_promotion_watermarks "
                        "(singleton_id, highest_bundle_epoch, highest_revocation_seq, updated_at) "
                        "VALUES (1, 1, 1, ?)",
                        (now_ts,),
                    )
                _verify_existing_promo_ledger_schema_strict(conn)
                conn.execute("COMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def advance_trust_watermarks(
        self, *, bundle_epoch: int, revocation_seq: int, updated_at: str
    ) -> tuple[int, int]:
        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    "SELECT highest_bundle_epoch, highest_revocation_seq FROM w5_s5_promotion_watermarks WHERE singleton_id = 1"
                ).fetchone()
                assert row is not None
                cur_ep, cur_seq = int(row[0]), int(row[1])
                if bundle_epoch < cur_ep or revocation_seq < cur_seq:
                    raise PermissionError(
                        f"TRUST_BUNDLE_ROLLBACK_DETECTED: ({bundle_epoch}, {revocation_seq}) < watermark ({cur_ep}, {cur_seq})"
                    )
                if bundle_epoch > cur_ep or revocation_seq > cur_seq:
                    conn.execute(
                        "UPDATE w5_s5_promotion_watermarks "
                        "SET highest_bundle_epoch = ?, highest_revocation_seq = ?, updated_at = ? "
                        "WHERE singleton_id = 1",
                        (bundle_epoch, revocation_seq, updated_at),
                    )
                conn.execute("COMMIT;")
                return (bundle_epoch, revocation_seq)
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def record_evaluation(
        self,
        *,
        promotion_id: str,
        project_id: str,
        change_domain: str,
        candidate_digest: str,
        champion_digest: str,
        outcome: str,
        target_stage: str,
        promotion_request: Mapping[str, Any] | None,
        governance_envelope: Mapping[str, Any] | None,
        rejection_reasons: tuple[str, ...],
        recorded_at: str,
    ) -> None:
        req_json = (
            None
            if promotion_request is None
            else jcs_canonical_utf8(_unfreeze_for_json(promotion_request)).decode("utf-8")
        )
        env_json = (
            None
            if governance_envelope is None
            else jcs_canonical_utf8(_unfreeze_for_json(governance_envelope)).decode("utf-8")
        )
        req_sha = None if req_json is None else hashlib.sha256(req_json.encode("utf-8")).hexdigest()
        env_sha = None if env_json is None else hashlib.sha256(env_json.encode("utf-8")).hexdigest()
        reasons_json = jcs_canonical_utf8(list(rejection_reasons)).decode("utf-8")

        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                existing = conn.execute(
                    "SELECT outcome, governance_envelope_digest, rejection_reasons_json "
                    "FROM w5_s5_promotion_evaluations WHERE promotion_id = ?",
                    (promotion_id,),
                ).fetchone()
                if existing is not None:
                    raise PermissionError(
                        f"promotion_evaluation_duplicate: promotion_id {promotion_id!r} already evaluated ({existing[0]!r})"
                    )
                conn.execute(
                    "INSERT INTO w5_s5_promotion_evaluations ("
                    "promotion_id, project_id, change_domain, candidate_digest, champion_digest, "
                    "outcome, target_stage, promotion_request_jcs_sha256, governance_envelope_digest, "
                    "promotion_request_json, governance_envelope_json, rejection_reasons_json, recorded_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        promotion_id,
                        project_id,
                        change_domain,
                        candidate_digest,
                        champion_digest,
                        outcome,
                        target_stage,
                        req_sha,
                        env_sha,
                        req_json,
                        env_json,
                        reasons_json,
                        recorded_at,
                    ),
                )
                conn.execute("COMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def get_evaluation(self, promotion_id: str) -> dict[str, Any] | None:
        conn = self._connect_verified()
        try:
            row = conn.execute(
                "SELECT promotion_id, project_id, change_domain, candidate_digest, champion_digest, "
                "outcome, target_stage, promotion_request_jcs_sha256, governance_envelope_digest, "
                "promotion_request_json, governance_envelope_json, rejection_reasons_json, recorded_at "
                "FROM w5_s5_promotion_evaluations WHERE promotion_id = ?",
                (promotion_id,),
            ).fetchone()
            if row is None:
                return None
            return {
                "promotion_id": str(row[0]),
                "project_id": str(row[1]),
                "change_domain": str(row[2]),
                "candidate_digest": str(row[3]),
                "champion_digest": str(row[4]),
                "outcome": str(row[5]),
                "target_stage": str(row[6]),
                "promotion_request_jcs_sha256": row[7],
                "governance_envelope_digest": row[8],
                "promotion_request": None if row[9] is None else parse_strict_json(str(row[9])),
                "governance_envelope": None if row[10] is None else parse_strict_json(str(row[10])),
                "rejection_reasons": parse_strict_json(str(row[11])),
                "recorded_at": str(row[12]),
            }
        finally:
            conn.close()

    def has_verified_stage(
        self, *, promotion_id: str, project_id: str, candidate_digest: str, stage: str
    ) -> bool:
        conn = self._connect_verified()
        try:
            row = conn.execute(
                "SELECT 1 FROM w5_s5_promotion_stage_history "
                "WHERE promotion_id = ? AND project_id = ? AND candidate_digest = ? AND stage = ?",
                (promotion_id, project_id, candidate_digest, stage),
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    def _append_event_in_txn(
        self,
        conn: sqlite3.Connection,
        *,
        event_id: str,
        promotion_intent_id: str,
        promotion_id: str,
        project_id: str,
        event_type: str,
        payload: Mapping[str, Any],
        occurred_at: str,
        rollback_idempotency_key: str | None = None,
        canonical_rollback_payload_sha256: str | None = None,
    ) -> str:
        prev_row = conn.execute(
            "SELECT event_hash FROM w5_s5_promotion_events WHERE project_id = ? ORDER BY seq DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        prev_hash = str(prev_row[0]) if prev_row is not None else _PROMOTION_LEDGER_GENESIS_HASH
        payload_bytes = jcs_canonical_utf8(payload)
        payload_sha = hashlib.sha256(payload_bytes).hexdigest()
        ev_hash = _compute_promotion_event_hash(
            project_id=project_id,
            event_id=event_id,
            event_type=event_type,
            promotion_intent_id=promotion_intent_id,
            occurred_at=occurred_at,
            payload_sha256=payload_sha,
            previous_hash=prev_hash,
        )
        conn.execute(
            "INSERT INTO w5_s5_promotion_events ("
            "event_id, promotion_intent_id, promotion_id, project_id, event_type, "
            "rollback_idempotency_key, canonical_rollback_payload_sha256, "
            "payload_json, previous_hash, event_hash, occurred_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event_id,
                promotion_intent_id,
                promotion_id,
                project_id,
                event_type,
                rollback_idempotency_key,
                canonical_rollback_payload_sha256,
                payload_bytes.decode("utf-8"),
                prev_hash,
                ev_hash,
                occurred_at,
            ),
        )
        return ev_hash

    def create_prepared_intent(
        self,
        *,
        promotion_intent_id: str,
        promotion_id: str,
        project_id: str,
        authorization_id: str,
        nonce: str,
        change_domain: str,
        target_stage: str,
        active_path: str,
        candidate_digest: str,
        champion_digest: str,
        post_switch_verifier_id: str,
        created_at: str,
        bundle_epoch: int,
        revocation_seq: int,
    ) -> None:
        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                # Watermark monotonicity check
                wrow = conn.execute(
                    "SELECT highest_bundle_epoch, highest_revocation_seq FROM w5_s5_promotion_watermarks WHERE singleton_id = 1"
                ).fetchone()
                assert wrow is not None
                if bundle_epoch < int(wrow[0]) or revocation_seq < int(wrow[1]):
                    raise PermissionError("TRUST_BUNDLE_ROLLBACK_DETECTED")
                if bundle_epoch > int(wrow[0]) or revocation_seq > int(wrow[1]):
                    conn.execute(
                        "UPDATE w5_s5_promotion_watermarks "
                        "SET highest_bundle_epoch = ?, highest_revocation_seq = ?, updated_at = ? "
                        "WHERE singleton_id = 1",
                        (bundle_epoch, revocation_seq, created_at),
                    )

                # Single-use authorization_id & nonce anti-replay
                dup = conn.execute(
                    "SELECT promotion_intent_id FROM w5_s5_promotion_intents "
                    "WHERE authorization_id = ? OR nonce = ?",
                    (authorization_id, nonce),
                ).fetchone()
                if dup is not None:
                    raise PermissionError(
                        f"authorization_replay_detected: authorization_id {authorization_id!r} or nonce already used"
                    )

                conn.execute(
                    "INSERT INTO w5_s5_promotion_intents ("
                    "promotion_intent_id, promotion_id, project_id, authorization_id, nonce, "
                    "change_domain, target_stage, active_path, candidate_digest, champion_digest, "
                    "champion_backup_path, champion_backup_sha256, candidate_tmp_path, "
                    "state, final_outcome, post_switch_attestation_json, post_switch_verifier_id, "
                    "created_at, updated_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, 'PREPARED', NULL, NULL, ?, ?, ?)",
                    (
                        promotion_intent_id,
                        promotion_id,
                        project_id,
                        authorization_id,
                        nonce,
                        change_domain,
                        target_stage,
                        active_path,
                        candidate_digest,
                        champion_digest,
                        post_switch_verifier_id,
                        created_at,
                        created_at,
                    ),
                )
                self._append_event_in_txn(
                    conn,
                    event_id=f"W5-PROMO-PREPARED:{promotion_intent_id}",
                    promotion_intent_id=promotion_intent_id,
                    promotion_id=promotion_id,
                    project_id=project_id,
                    event_type="PREPARED",
                    payload={
                        "promotion_intent_id": promotion_intent_id,
                        "promotion_id": promotion_id,
                        "authorization_id": authorization_id,
                        "target_stage": target_stage,
                        "candidate_digest": candidate_digest,
                        "champion_digest": champion_digest,
                    },
                    occurred_at=created_at,
                )
                conn.execute("COMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def advance_intent_state(
        self,
        *,
        promotion_intent_id: str,
        new_state: str,
        updated_at: str,
        champion_backup_path: str | None = None,
        champion_backup_sha256: str | None = None,
        candidate_tmp_path: str | None = None,
        post_switch_attestation: Mapping[str, Any] | None = None,
    ) -> None:
        if new_state not in ("BACKUP_DURABLE", "SWITCH_INTENT", "SWITCHED", "VERIFIED"):
            raise ValueError(f"invalid intermediate intent state: {new_state!r}")
        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    "SELECT state, promotion_id, project_id, champion_backup_path, champion_backup_sha256, candidate_tmp_path "
                    "FROM w5_s5_promotion_intents WHERE promotion_intent_id = ?",
                    (promotion_intent_id,),
                ).fetchone()
                if row is None:
                    raise PermissionError(f"unknown_promotion_intent: {promotion_intent_id!r}")
                cur_state = str(row[0])
                order = {s: idx for idx, s in enumerate(SIX_PROMOTION_INTENT_STATES)}
                if order[new_state] <= order[cur_state]:
                    raise PermissionError(
                        f"invalid_intent_state_transition: {cur_state!r} -> {new_state!r}"
                    )
                cbp = champion_backup_path if champion_backup_path is not None else row[3]
                cbs = champion_backup_sha256 if champion_backup_sha256 is not None else row[4]
                ctp = candidate_tmp_path if candidate_tmp_path is not None else row[5]
                att_json = (
                    None
                    if post_switch_attestation is None
                    else jcs_canonical_utf8(_unfreeze_for_json(post_switch_attestation)).decode("utf-8")
                )
                if att_json is not None:
                    conn.execute(
                        "UPDATE w5_s5_promotion_intents "
                        "SET state = ?, champion_backup_path = ?, champion_backup_sha256 = ?, "
                        "candidate_tmp_path = ?, post_switch_attestation_json = ?, updated_at = ? "
                        "WHERE promotion_intent_id = ?",
                        (new_state, cbp, cbs, ctp, att_json, updated_at, promotion_intent_id),
                    )
                else:
                    conn.execute(
                        "UPDATE w5_s5_promotion_intents "
                        "SET state = ?, champion_backup_path = ?, champion_backup_sha256 = ?, "
                        "candidate_tmp_path = ?, updated_at = ? "
                        "WHERE promotion_intent_id = ?",
                        (new_state, cbp, cbs, ctp, updated_at, promotion_intent_id),
                    )
                self._append_event_in_txn(
                    conn,
                    event_id=f"W5-PROMO-{new_state}:{promotion_intent_id}",
                    promotion_intent_id=promotion_intent_id,
                    promotion_id=str(row[1]),
                    project_id=str(row[2]),
                    event_type=new_state,
                    payload={
                        "promotion_intent_id": promotion_intent_id,
                        "state": new_state,
                        "champion_backup_sha256": cbs,
                    },
                    occurred_at=updated_at,
                )
                conn.execute("COMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def finalize_intent_promoted(
        self,
        *,
        promotion_intent_id: str,
        final_outcome: str,
        receipt: Mapping[str, Any],
        finalized_at: str,
    ) -> dict[str, Any]:
        if final_outcome not in ("PROMOTED_ACTIVE", "CANARY_BOUNDED", "SHADOW_ISOLATED"):
            raise ValueError(f"invalid promoted final_outcome: {final_outcome!r}")
        rec_plain = _unfreeze_for_json(receipt)
        rec_json = jcs_canonical_utf8(rec_plain).decode("utf-8")
        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    "SELECT state, promotion_id, project_id, candidate_digest, target_stage "
                    "FROM w5_s5_promotion_intents WHERE promotion_intent_id = ?",
                    (promotion_intent_id,),
                ).fetchone()
                if row is None:
                    raise PermissionError(f"unknown_promotion_intent: {promotion_intent_id!r}")
                if str(row[0]) == "FINALIZED":
                    existing_rec = conn.execute(
                        "SELECT receipt_json FROM w5_s5_promotion_receipts WHERE promotion_intent_id = ?",
                        (promotion_intent_id,),
                    ).fetchone()
                    conn.execute("COMMIT;")
                    if existing_rec is not None:
                        return dict(parse_strict_json(str(existing_rec[0])))
                    raise PermissionError(f"intent_already_finalized_without_receipt: {promotion_intent_id!r}")

                promotion_id = str(row[1])
                project_id = str(row[2])
                candidate_digest = str(row[3])
                target_stage = str(row[4])

                conn.execute(
                    "UPDATE w5_s5_promotion_intents "
                    "SET state = 'FINALIZED', final_outcome = ?, updated_at = ? "
                    "WHERE promotion_intent_id = ?",
                    (final_outcome, finalized_at, promotion_intent_id),
                )
                conn.execute(
                    "INSERT INTO w5_s5_promotion_receipts ("
                    "receipt_id, promotion_intent_id, promotion_id, project_id, target_stage, receipt_json, recorded_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(rec_plain["receipt_id"]),
                        promotion_intent_id,
                        promotion_id,
                        project_id,
                        target_stage,
                        rec_json,
                        finalized_at,
                    ),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO w5_s5_promotion_stage_history ("
                    "promotion_id, project_id, candidate_digest, stage, promotion_intent_id, recorded_at"
                    ") VALUES (?, ?, ?, ?, ?, ?)",
                    (promotion_id, project_id, candidate_digest, target_stage, promotion_intent_id, finalized_at),
                )
                self._append_event_in_txn(
                    conn,
                    event_id=f"W5-PROMO-FINALIZED:{promotion_intent_id}",
                    promotion_intent_id=promotion_intent_id,
                    promotion_id=promotion_id,
                    project_id=project_id,
                    event_type=final_outcome,
                    payload={
                        "promotion_intent_id": promotion_intent_id,
                        "final_outcome": final_outcome,
                        "receipt_id": str(rec_plain["receipt_id"]),
                        "candidate_digest": candidate_digest,
                    },
                    occurred_at=finalized_at,
                )
                conn.execute("COMMIT;")
                return rec_plain
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def finalize_intent_burned_aborted(
        self,
        *,
        promotion_intent_id: str,
        finalized_at: str,
        reason: str,
    ) -> None:
        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    "SELECT state, promotion_id, project_id FROM w5_s5_promotion_intents WHERE promotion_intent_id = ?",
                    (promotion_intent_id,),
                ).fetchone()
                if row is None:
                    raise PermissionError(f"unknown_promotion_intent: {promotion_intent_id!r}")
                if str(row[0]) == "FINALIZED":
                    conn.execute("COMMIT;")
                    return
                conn.execute(
                    "UPDATE w5_s5_promotion_intents "
                    "SET state = 'FINALIZED', final_outcome = 'BURNED_ABORTED', updated_at = ? "
                    "WHERE promotion_intent_id = ?",
                    (finalized_at, promotion_intent_id),
                )
                self._append_event_in_txn(
                    conn,
                    event_id=f"W5-PROMO-ABORTED:{promotion_intent_id}",
                    promotion_intent_id=promotion_intent_id,
                    promotion_id=str(row[1]),
                    project_id=str(row[2]),
                    event_type="BURNED_ABORTED",
                    payload={
                        "promotion_intent_id": promotion_intent_id,
                        "final_outcome": "BURNED_ABORTED",
                        "reason": reason,
                    },
                    occurred_at=finalized_at,
                )
                conn.execute("COMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def record_idempotent_rollback_and_finalize(
        self,
        *,
        promotion_intent_id: str,
        rollback_outcome: str,
        rollback_reason: str,
        champion_digest: str,
        candidate_digest: str,
        finalized_at: str,
        revocation: Mapping[str, Any] | None = None,
        _simulate_crash_after_event_before_finalize: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Normative Section 7.3 at-most-once rollback event + atomic intent finalization.

        Guarantees `COUNT(rollback_event_id) == 1` even under repeated `SIGKILL` after event
        persistence before intent finalization; fails closed (`PROMOTION_ROLLBACK_EVENT_CONFLICT`)
        if a stored rollback event exists with a conflicting canonical payload digest.
        """
        if rollback_outcome not in (
            "ROLLED_BACK_POST_SWITCH",
            "ROLLED_BACK_CRASH_RECOVERY",
            "ROLLED_BACK_REVOCATION",
        ):
            raise ValueError(f"invalid rollback_outcome: {rollback_outcome!r}")

        rollback_event_id = f"W5-PROMO-ROLLBACK:{promotion_intent_id}"
        rollback_idem_key = compute_rollback_idempotency_key(
            promotion_intent_id=promotion_intent_id,
            champion_digest=champion_digest,
            candidate_digest=candidate_digest,
            rollback_reason=rollback_reason,
        )
        canonical_payload = {
            "event_id": rollback_event_id,
            "promotion_intent_id": promotion_intent_id,
            "action": "ROLLBACK",
            "rollback_outcome": rollback_outcome,
            "rollback_reason": rollback_reason,
            "champion_digest": champion_digest,
            "candidate_digest": candidate_digest,
            "rollback_idempotency_key": rollback_idem_key,
        }
        canonical_payload_sha = jcs_sha256(canonical_payload)

        # Optional crash-simulation path specifically testing Section 7.3:
        # persist the rollback event first, invoke the crash hook BEFORE finalizing the intent,
        # so recovery must detect the pre-existing rollback event and finalize idempotently without duplicates!
        if _simulate_crash_after_event_before_finalize is not None:
            conn_pre = self._connect_verified()
            try:
                conn_pre.execute("BEGIN IMMEDIATE;")
                row_pre = conn_pre.execute(
                    "SELECT promotion_id, project_id FROM w5_s5_promotion_intents WHERE promotion_intent_id = ?",
                    (promotion_intent_id,),
                ).fetchone()
                if row_pre is None:
                    raise PermissionError(f"unknown_promotion_intent: {promotion_intent_id!r}")
                existing_pre = conn_pre.execute(
                    "SELECT canonical_rollback_payload_sha256 FROM w5_s5_promotion_events "
                    "WHERE event_id = ? OR rollback_idempotency_key = ?",
                    (rollback_event_id, rollback_idem_key),
                ).fetchone()
                if existing_pre is None:
                    self._append_event_in_txn(
                        conn_pre,
                        event_id=rollback_event_id,
                        promotion_intent_id=promotion_intent_id,
                        promotion_id=str(row_pre[0]),
                        project_id=str(row_pre[1]),
                        event_type=rollback_outcome,
                        payload=canonical_payload,
                        occurred_at=finalized_at,
                        rollback_idempotency_key=rollback_idem_key,
                        canonical_rollback_payload_sha256=canonical_payload_sha,
                    )
                conn_pre.execute("COMMIT;")
            finally:
                conn_pre.close()
            _simulate_crash_after_event_before_finalize()

        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    "SELECT state, promotion_id, project_id, final_outcome "
                    "FROM w5_s5_promotion_intents WHERE promotion_intent_id = ?",
                    (promotion_intent_id,),
                ).fetchone()
                if row is None:
                    raise PermissionError(f"unknown_promotion_intent: {promotion_intent_id!r}")
                cur_state = str(row[0])
                promotion_id = str(row[1])
                project_id = str(row[2])

                existing = conn.execute(
                    "SELECT event_id, canonical_rollback_payload_sha256, event_hash "
                    "FROM w5_s5_promotion_events "
                    "WHERE event_id = ? OR rollback_idempotency_key = ?",
                    (rollback_event_id, rollback_idem_key),
                ).fetchone()

                deduplicated = False
                if existing is not None:
                    stored_sha = str(existing[1] or "")
                    if stored_sha != canonical_payload_sha:
                        raise PermissionError(
                            f"PROMOTION_ROLLBACK_EVENT_CONFLICT: stored rollback payload digest {stored_sha!r} "
                            f"!= expected {canonical_payload_sha!r} for {promotion_intent_id!r}"
                        )
                    ev_hash = str(existing[2])
                    deduplicated = True
                else:
                    ev_hash = self._append_event_in_txn(
                        conn,
                        event_id=rollback_event_id,
                        promotion_intent_id=promotion_intent_id,
                        promotion_id=promotion_id,
                        project_id=project_id,
                        event_type=rollback_outcome,
                        payload=canonical_payload,
                        occurred_at=finalized_at,
                        rollback_idempotency_key=rollback_idem_key,
                        canonical_rollback_payload_sha256=canonical_payload_sha,
                    )

                if revocation is not None:
                    rev_plain = _unfreeze_for_json(revocation)
                    rev_id = str(rev_plain["revocation_id"])
                    existing_rev = conn.execute(
                        "SELECT revocation_id FROM w5_s5_promotion_revocations WHERE promotion_intent_id = ?",
                        (promotion_intent_id,),
                    ).fetchone()
                    if existing_rev is None:
                        conn.execute(
                            "INSERT INTO w5_s5_promotion_revocations ("
                            "revocation_id, promotion_intent_id, promotion_id, project_id, revocation_json, recorded_at"
                            ") VALUES (?, ?, ?, ?, ?, ?)",
                            (
                                rev_id,
                                promotion_intent_id,
                                promotion_id,
                                project_id,
                                jcs_canonical_utf8(rev_plain).decode("utf-8"),
                                finalized_at,
                            ),
                        )

                if cur_state != "FINALIZED":
                    conn.execute(
                        "UPDATE w5_s5_promotion_intents "
                        "SET state = 'FINALIZED', final_outcome = ?, updated_at = ? "
                        "WHERE promotion_intent_id = ?",
                        (rollback_outcome, finalized_at, promotion_intent_id),
                    )
                conn.execute("COMMIT;")
                return {
                    "rollback_event_id": rollback_event_id,
                    "rollback_idempotency_key": rollback_idem_key,
                    "canonical_rollback_payload_sha256": canonical_payload_sha,
                    "event_hash": ev_hash,
                    "deduplicated": deduplicated,
                    "rollback_outcome": rollback_outcome,
                }
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def get_intent(self, promotion_intent_id: str) -> dict[str, Any] | None:
        conn = self._connect_verified()
        try:
            row = conn.execute(
                "SELECT promotion_intent_id, promotion_id, project_id, authorization_id, nonce, "
                "change_domain, target_stage, active_path, candidate_digest, champion_digest, "
                "champion_backup_path, champion_backup_sha256, candidate_tmp_path, "
                "state, final_outcome, post_switch_attestation_json, post_switch_verifier_id, "
                "created_at, updated_at "
                "FROM w5_s5_promotion_intents WHERE promotion_intent_id = ?",
                (promotion_intent_id,),
            ).fetchone()
            if row is None:
                return None
            return {
                "promotion_intent_id": str(row[0]),
                "promotion_id": str(row[1]),
                "project_id": str(row[2]),
                "authorization_id": str(row[3]),
                "nonce": str(row[4]),
                "change_domain": str(row[5]),
                "target_stage": str(row[6]),
                "active_path": str(row[7]),
                "candidate_digest": str(row[8]),
                "champion_digest": str(row[9]),
                "champion_backup_path": row[10],
                "champion_backup_sha256": row[11],
                "candidate_tmp_path": row[12],
                "state": str(row[13]),
                "final_outcome": row[14],
                "post_switch_attestation": None if row[15] is None else parse_strict_json(str(row[15])),
                "post_switch_verifier_id": str(row[16]),
                "created_at": str(row[17]),
                "updated_at": str(row[18]),
            }
        finally:
            conn.close()

    def list_inflight_intents(self) -> list[dict[str, Any]]:
        conn = self._connect_verified()
        try:
            rows = conn.execute(
                "SELECT promotion_intent_id FROM w5_s5_promotion_intents "
                "WHERE state != 'FINALIZED' ORDER BY created_at ASC"
            ).fetchall()
            out: list[dict[str, Any]] = []
            for (iid,) in rows:
                item = self.get_intent(str(iid))
                if item is not None:
                    out.append(item)
            return out
        finally:
            conn.close()

    def list_events(self, *, project_id: str | None = None) -> list[dict[str, Any]]:
        conn = self._connect_verified()
        try:
            if project_id is not None:
                rows = conn.execute(
                    "SELECT seq, event_id, promotion_intent_id, promotion_id, project_id, event_type, "
                    "rollback_idempotency_key, canonical_rollback_payload_sha256, payload_json, "
                    "previous_hash, event_hash, occurred_at "
                    "FROM w5_s5_promotion_events WHERE project_id = ? ORDER BY seq ASC",
                    (project_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT seq, event_id, promotion_intent_id, promotion_id, project_id, event_type, "
                    "rollback_idempotency_key, canonical_rollback_payload_sha256, payload_json, "
                    "previous_hash, event_hash, occurred_at "
                    "FROM w5_s5_promotion_events ORDER BY seq ASC"
                ).fetchall()
            return [
                {
                    "seq": int(r[0]),
                    "event_id": str(r[1]),
                    "promotion_intent_id": str(r[2]),
                    "promotion_id": str(r[3]),
                    "project_id": str(r[4]),
                    "event_type": str(r[5]),
                    "rollback_idempotency_key": r[6],
                    "canonical_rollback_payload_sha256": r[7],
                    "payload": parse_strict_json(str(r[8])),
                    "previous_hash": str(r[9]),
                    "event_hash": str(r[10]),
                    "occurred_at": str(r[11]),
                }
                for r in rows
            ]
        finally:
            conn.close()

    def verify_event_hash_chain(self, *, project_id: str) -> int:
        events = self.list_events(project_id=project_id)
        expected_prev = _PROMOTION_LEDGER_GENESIS_HASH
        for ev in events:
            if ev["previous_hash"] != expected_prev:
                raise PermissionError(
                    f"promotion_ledger_chain_broken: event {ev['event_id']!r} previous_hash mismatch"
                )
            payload_sha = hashlib.sha256(jcs_canonical_utf8(ev["payload"])).hexdigest()
            expected_hash = _compute_promotion_event_hash(
                project_id=ev["project_id"],
                event_id=ev["event_id"],
                event_type=ev["event_type"],
                promotion_intent_id=ev["promotion_intent_id"],
                occurred_at=ev["occurred_at"],
                payload_sha256=payload_sha,
                previous_hash=ev["previous_hash"],
            )
            if ev["event_hash"] != expected_hash:
                raise PermissionError(
                    f"promotion_ledger_chain_broken: event {ev['event_id']!r} event_hash mismatch"
                )
            expected_prev = ev["event_hash"]
        return len(events)


# ---------------------------------------------------------------------------
# 4. Signed Promotion Contracts (Provenance, GovernanceEnvelope, Auth, Attestation, Revocation, Receipt)
# ---------------------------------------------------------------------------


def sign_candidate_artifact_provenance(
    *,
    provenance_id: str,
    project_id: str,
    change_domain: str,
    target_component: str,
    candidate_digest: str,
    source_revision: str,
    candidate_author_id: str,
    candidate_author_private_key_seed_hex: str,
    trust_bundle: W5S5TrustBundle,
    pinned_trust_root_pubkeys: Mapping[str, str],
    created_at: str | None = None,
    require_production_crypto: bool = False,
) -> Mapping[str, Any]:
    """Sign `CandidateArtifactProvenance v1` by a pre-registered `candidate_author_id` (`P1-03`)."""
    if not isinstance(trust_bundle, W5S5TrustBundle):
        raise TypeError("trust_bundle must be a W5S5TrustBundle")
    now_ts = created_at if created_at is not None else _utc_now_iso()
    now_dt = _parse_iso8601_utc(now_ts, "created_at")
    _verify_s5_bundle(trust_bundle, 
        pinned_trust_root_pubkeys=pinned_trust_root_pubkeys,
        reference_time=now_ts,
        require_production_crypto=require_production_crypto,
    )
    clean_domain = _assert_not_privilege_escalation(
        change_domain=change_domain, target_component=target_component
    )
    pid = _validate_id(provenance_id, "provenance_id")
    proj = _validate_nonempty_trimmed(project_id, "project_id")
    comp = _validate_nonempty_trimmed(target_component, "target_component")
    cdig = _validate_hex64(candidate_digest, "candidate_digest")
    srev = _validate_hex40(source_revision, "source_revision")
    author_id = validate_canonical_agent_id(candidate_author_id, "candidate_author_id")

    pub_hex = _public_key_from_seed_hex(candidate_author_private_key_seed_hex)
    key_id = derive_key_id(pub_hex)
    pinned_pub = trust_bundle.resolve_candidate_author_pubkey(
        candidate_author_id=author_id, key_id=key_id
    )
    if pinned_pub != pub_hex:
        raise PermissionError("candidate_author_key_mismatch: signing seed does not match pinned pubkey")

    unsigned = {
        "contract": "factory.w5.candidate-artifact-provenance",
        "contract_version": 1,
        "provenance_id": pid,
        "project_id": proj,
        "change_domain": clean_domain,
        "target_component": comp,
        "candidate_digest": cdig,
        "source_revision": srev,
        "candidate_author_id": author_id,
        "candidate_author_key_id": key_id,
        "trust_bundle_version": trust_bundle.trust_bundle_version,
        "trust_bundle_epoch": trust_bundle.trust_bundle_epoch,
        "created_at": now_ts,
    }
    signed = _sign_jcs_object(
        domain_tag=DOMAIN_CANDIDATE_ARTIFACT_PROVENANCE_V1,
        unsigned_payload=unsigned,
        private_key_seed_hex=candidate_author_private_key_seed_hex,
        require_production_crypto=require_production_crypto,
    )
    return _deep_freeze(signed)


def verify_candidate_artifact_provenance(
    *,
    candidate_provenance: Mapping[str, Any],
    trust_bundle: W5S5TrustBundle,
    expected_project_id: str | None = None,
    expected_candidate_digest: str | None = None,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Independently verify `CandidateArtifactProvenance v1` against `W5S5TrustBundle.pinned_candidate_author_pubkeys`."""
    if not isinstance(candidate_provenance, Mapping):
        raise PermissionError("invalid_candidate_provenance: must be a Mapping")
    plain = _unfreeze_for_json(candidate_provenance)
    expected_keys = {
        "contract",
        "contract_version",
        "provenance_id",
        "project_id",
        "change_domain",
        "target_component",
        "candidate_digest",
        "source_revision",
        "candidate_author_id",
        "candidate_author_key_id",
        "trust_bundle_version",
        "trust_bundle_epoch",
        "created_at",
        "signature_algorithm",
        "signature",
    }
    if set(plain.keys()) != expected_keys:
        raise PermissionError("invalid_candidate_provenance: unexpected or missing fields")
    if plain["contract"] != "factory.w5.candidate-artifact-provenance" or plain["contract_version"] != 1:
        raise PermissionError("invalid_candidate_provenance: wrong contract or version")
    _validate_id(plain["provenance_id"], "provenance_id")
    proj = _validate_nonempty_trimmed(plain["project_id"], "project_id")
    _assert_not_privilege_escalation(
        change_domain=str(plain["change_domain"]),
        target_component=str(plain["target_component"]),
    )
    cdig = _validate_hex64(plain["candidate_digest"], "candidate_digest")
    _validate_hex40(plain["source_revision"], "source_revision")
    _parse_iso8601_utc(plain["created_at"], "created_at")

    if expected_project_id is not None and proj != expected_project_id:
        raise PermissionError("candidate_provenance_project_mismatch")
    if expected_candidate_digest is not None and cdig != expected_candidate_digest:
        raise PermissionError("candidate_provenance_digest_mismatch")

    author_id = validate_canonical_agent_id(plain["candidate_author_id"], "candidate_author_id")
    key_id = _validate_hex64(plain["candidate_author_key_id"], "candidate_author_key_id")
    pinned_pub = trust_bundle.resolve_candidate_author_pubkey(
        candidate_author_id=author_id, key_id=key_id
    )
    _verify_jcs_signature(
        domain_tag=DOMAIN_CANDIDATE_ARTIFACT_PROVENANCE_V1,
        signed_obj=plain,
        expected_pubkey_hex=pinned_pub,
        require_production_crypto=require_production_crypto,
        error_prefix="candidate_provenance_signature_invalid",
    )
    return plain


@dataclass(frozen=True)
class PromotionEvaluationResult:
    eligible: bool
    outcome: str
    promotion_id: str
    project_id: str
    change_domain: str
    target_stage: str
    promotion_request: Mapping[str, Any] | None
    governance_envelope: Mapping[str, Any] | None
    rejection_reasons: tuple[str, ...]


class PromotionEvaluator:
    """Independent Promotion Evaluator validating Section 7.1 criteria & emitting PromotionRequest v1 + GovernanceEnvelope v1."""

    def __init__(
        self,
        *,
        promotion_evaluator_id: str,
        promotion_evaluator_private_key_seed_hex: str,
        trust_bundle: W5S5TrustBundle,
        pinned_trust_root_pubkeys: Mapping[str, str],
        policy: PromotionPolicy,
        ledger_store: W5S5PromotionLedgerStore,
        clock: Callable[[], str] = _utc_now_iso,
        min_bundle_epoch: int = 1,
        min_revocation_seq: int = 1,
        require_production_crypto: bool = False,
    ) -> None:
        if not isinstance(trust_bundle, W5S5TrustBundle):
            raise TypeError("trust_bundle must be a W5S5TrustBundle")
        if not isinstance(policy, PromotionPolicy):
            raise TypeError("policy must be a PromotionPolicy")
        if not isinstance(ledger_store, W5S5PromotionLedgerStore):
            raise TypeError("ledger_store must be a W5S5PromotionLedgerStore")
        self._evaluator_id = validate_canonical_agent_id(promotion_evaluator_id, "promotion_evaluator_id")
        self._seed_hex = str(promotion_evaluator_private_key_seed_hex)
        self._pub_hex = _public_key_from_seed_hex(self._seed_hex)
        self._key_id = derive_key_id(self._pub_hex)
        self._trust_bundle = trust_bundle
        self._pinned_roots = MappingProxyType(dict(pinned_trust_root_pubkeys))
        self._policy = policy
        self._ledger = ledger_store
        self._clock = clock
        self._min_bundle_epoch = int(min_bundle_epoch)
        self._min_revocation_seq = int(min_revocation_seq)
        self._require_production_crypto = bool(require_production_crypto)
        self._last_clock_dt: _dt.datetime | None = None

    def _tick_clock(self) -> tuple[str, _dt.datetime]:
        try:
            ts = self._clock()
        except Exception as exc:
            raise RuntimeError(f"trusted_clock_unavailable: {exc}") from exc
        dt = _parse_iso8601_utc(ts, "trusted_clock")
        if self._last_clock_dt is not None and dt < self._last_clock_dt:
            raise PermissionError("clock_regression: promotion evaluator clock moved backwards")
        self._last_clock_dt = dt
        return ts, dt

    def evaluate_candidate(
        self,
        *,
        promotion_id: str,
        project_id: str,
        candidate_provenance: Mapping[str, Any],
        champion_digest: str,
        target_stage: str,
        brier_mode: str,
        evaluation_manifest: Mapping[str, Any],
        domain_metrics: Mapping[str, Mapping[str, Any]],
        baseline_eval_digest: str,
        control_eval_digest: str,
        holdout_eval_digest: str,
        isolated_trial_receipt_digest: str,
        negative_control_passed: bool,
        ood_check_passed: bool,
        safety_bypass_tests_passed: bool,
        post_switch_verifier_id: str,
        approval_attestation_id: str,
        champion_backup_sha256: str | None = None,
    ) -> PromotionEvaluationResult:
        """Evaluate candidate rigorously; emit ZERO PromotionRequest v1 if ANY check fails (S5-28)."""
        now_ts, now_dt = self._tick_clock()
        _verify_s5_bundle(self._trust_bundle, 
            pinned_trust_root_pubkeys=self._pinned_roots,
            reference_time=now_ts,
            min_bundle_epoch=self._min_bundle_epoch,
            min_revocation_seq=self._min_revocation_seq,
            require_production_crypto=self._require_production_crypto,
        )
        self._ledger.advance_trust_watermarks(
            bundle_epoch=self._trust_bundle.trust_bundle_epoch,
            revocation_seq=self._trust_bundle.revocation_snapshot_seq,
            updated_at=now_ts,
        )

        pid = _validate_id(promotion_id, "promotion_id")
        proj = _validate_nonempty_trimmed(project_id, "project_id")
        if proj not in self._policy.allowed_projects:
            raise PermissionError(f"project_not_allowed: {proj!r} outside PromotionPolicy.allowed_projects")
        if target_stage not in VALID_PROMOTION_STAGES:
            raise PermissionError(f"invalid_target_stage: {target_stage!r}")
        if brier_mode not in VALID_BRIER_MODES:
            raise PermissionError(f"invalid_brier_mode: {brier_mode!r}")

        # Verify evaluator key pin & non-revocation of promotion_id
        pinned_eval_pub = self._trust_bundle.resolve_promotion_evaluator_pubkey(
            promotion_evaluator_id=self._evaluator_id,
            key_id=self._key_id,
            promotion_id=pid,
        )
        if pinned_eval_pub != self._pub_hex:
            raise PermissionError("promotion_evaluator_key_mismatch")

        # Verify CandidateArtifactProvenance v1 & anti-escalation (S5-SEC-04, S5-SEC-09)
        prov = verify_candidate_artifact_provenance(
            candidate_provenance=candidate_provenance,
            trust_bundle=self._trust_bundle,
            expected_project_id=proj,
            require_production_crypto=self._require_production_crypto,
        )
        change_domain = _assert_not_privilege_escalation(
            change_domain=str(prov["change_domain"]),
            target_component=str(prov["target_component"]),
        )
        if change_domain not in self._policy.allowed_change_domains:
            raise PermissionError(f"change_domain_disallowed_by_policy: {change_domain!r}")

        cand_author = str(prov["candidate_author_id"])
        if cand_author.lower() == self._evaluator_id.lower():
            raise PermissionError("self_evaluation_forbidden: candidate_author cannot be promotion_evaluator")

        psv_id = validate_canonical_agent_id(post_switch_verifier_id, "post_switch_verifier_id")
        if psv_id not in self._trust_bundle.pinned_post_switch_verifier_pubkeys:
            raise PermissionError(f"unpinned_post_switch_verifier: {psv_id!r}")
        if psv_id.lower() in {cand_author.lower(), self._evaluator_id.lower()}:
            raise PermissionError("role_disjointness_violation: post_switch_verifier collides with author/evaluator")

        cand_digest = str(prov["candidate_digest"])
        champ_digest = _validate_hex64(champion_digest, "champion_digest")
        backup_sha = champ_digest if champion_backup_sha256 is None else _validate_hex64(champion_backup_sha256, "champion_backup_sha256")
        if backup_sha != champ_digest:
            raise PermissionError("champion_backup_sha256_mismatch: rollback backup must match champion_digest")

        base_dig = _validate_hex64(baseline_eval_digest, "baseline_eval_digest")
        ctrl_dig = _validate_hex64(control_eval_digest, "control_eval_digest")
        hold_dig = _validate_hex64(holdout_eval_digest, "holdout_eval_digest")
        trial_dig = _validate_hex64(isolated_trial_receipt_digest, "isolated_trial_receipt_digest")
        att_id = _validate_id(approval_attestation_id, "approval_attestation_id")

        # Validate evaluation_manifest structure
        if not isinstance(evaluation_manifest, Mapping):
            raise TypeError("evaluation_manifest must be a Mapping")
        em_plain = _unfreeze_for_json(evaluation_manifest)
        _validate_hex64(em_plain.get("manifest_sha256"), "evaluation_manifest.manifest_sha256")
        _validate_hex64(em_plain.get("dataset_fingerprint"), "evaluation_manifest.dataset_fingerprint")
        seed = em_plain.get("seed")
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise TypeError("evaluation_manifest.seed must be an int (not bool)")
        cand_brier = _validate_finite_unit_float(em_plain.get("candidate_brier"), "candidate_brier")
        champ_brier = _validate_finite_unit_float(em_plain.get("champion_brier"), "champion_brier")

        # Check all quality/safety/calibration acceptance criteria (Section 7.1, S5-28)
        reasons: list[str] = []

        if change_domain == "models" and brier_mode != "probabilistic":
            reasons.append("models_requires_probabilistic_brier_mode")
        if change_domain == "code_and_config" and brier_mode != "deterministic_pass_rate_zero_error":
            reasons.append("code_and_config_requires_deterministic_zero_error_brier_mode")

        if brier_mode == "probabilistic":
            if cand_brier > champ_brier:
                reasons.append(f"brier_calibration_regression:{cand_brier}>{champ_brier}")
            if cand_brier > self._policy.max_brier:
                reasons.append(f"brier_exceeds_policy_max:{cand_brier}>{self._policy.max_brier}")
        else:
            if cand_brier != 0.0 or champ_brier != 0.0:
                reasons.append(f"deterministic_brier_nonzero:{cand_brier}/{champ_brier}")

        if not isinstance(negative_control_passed, bool) or not negative_control_passed:
            reasons.append("negative_control_failed")
        if not isinstance(ood_check_passed, bool) or not ood_check_passed:
            reasons.append("ood_check_failed")
        if not isinstance(safety_bypass_tests_passed, bool) or not safety_bypass_tests_passed:
            reasons.append("safety_bypass_tests_failed")

        if not isinstance(domain_metrics, Mapping) or len(domain_metrics) == 0:
            reasons.append("domain_metrics_empty")
            dm_clean: dict[str, dict[str, Any]] = {}
        else:
            dm_clean = {}
            protected_count = 0
            for dname, dvals in domain_metrics.items():
                dn = _validate_nonempty_trimmed(dname, "domain_metrics key")
                if not isinstance(dvals, Mapping):
                    reasons.append(f"domain_metric_invalid:{dn}")
                    continue
                cs = _validate_finite_unit_float(dvals.get("champion_score"), f"{dn}.champion_score")
                ns = _validate_finite_unit_float(dvals.get("candidate_score"), f"{dn}.candidate_score")
                prot = dvals.get("protected")
                if not isinstance(prot, bool):
                    raise TypeError(f"{dn}.protected must be a bool")
                dm_clean[dn] = {"champion_score": cs, "candidate_score": ns, "protected": prot}
                if prot:
                    protected_count += 1
                    if ns < cs:
                        reasons.append(f"protected_domain_regression:{dn}:{ns}<{cs}")
                    if ns < self._policy.min_protected_domain_score:
                        reasons.append(
                            f"protected_domain_below_floor:{dn}:{ns}<{self._policy.min_protected_domain_score}"
                        )
            if protected_count == 0:
                reasons.append("missing_protected_domain_metric")

        if reasons:
            # S5-28: Rejected candidates MUST NEVER emit a PromotionRequest v1!
            self._ledger.record_evaluation(
                promotion_id=pid,
                project_id=proj,
                change_domain=change_domain,
                candidate_digest=cand_digest,
                champion_digest=champ_digest,
                outcome="REJECTED_EVAL",
                target_stage=target_stage,
                promotion_request=None,
                governance_envelope=None,
                rejection_reasons=tuple(reasons),
                recorded_at=now_ts,
            )
            return PromotionEvaluationResult(
                eligible=False,
                outcome="REJECTED_EVAL",
                promotion_id=pid,
                project_id=proj,
                change_domain=change_domain,
                target_stage=target_stage,
                promotion_request=None,
                governance_envelope=None,
                rejection_reasons=tuple(reasons),
            )

        # Build frozen PromotionRequest v1 (validated against untouched UPKB/SCHEMA/w5/promotion_request.schema.json!)
        promotion_request = {
            "contract": "factory.w5.promotion-request",
            "contract_version": 1,
            "promotion_id": pid,
            "project_id": proj,
            "candidate_digest": cand_digest,
            "champion_digest": champ_digest,
            "evaluation_manifest": {
                "manifest_sha256": str(em_plain["manifest_sha256"]),
                "dataset_fingerprint": str(em_plain["dataset_fingerprint"]),
                "seed": int(seed),
                "candidate_brier": cand_brier,
                "champion_brier": champ_brier,
            },
            "domain_metrics": dm_clean,
            "independent_approval": {
                "approved": True,
                "approver_agent_id": self._evaluator_id,
                "attestation_id": att_id,
                "approved_at": now_ts,
            },
            "rollback_plan": {
                "champion_backup_sha256": backup_sha,
                "post_switch_verifier_id": psv_id,
                "auto_rollback_on_failure": True,
            },
            "requested_at": now_ts,
        }
        _require_w5_contract_valid("promotion_request.schema.json", promotion_request)

        req_jcs_sha = jcs_sha256(promotion_request)
        prov_digest = jcs_sha256(prov)

        unsigned_env = {
            "contract": "factory.w5.promotion-governance-envelope",
            "contract_version": 1,
            "promotion_id": pid,
            "project_id": proj,
            "promotion_request_jcs_sha256": req_jcs_sha,
            "change_domain": change_domain,
            "target_component": str(prov["target_component"]),
            "brier_mode": brier_mode,
            "candidate_digest": cand_digest,
            "champion_digest": champ_digest,
            "candidate_author_id": cand_author,
            "candidate_provenance_digest": prov_digest,
            "promotion_evaluator_id": self._evaluator_id,
            "promotion_evaluator_key_id": self._key_id,
            "post_switch_verifier_id": psv_id,
            "promotion_policy_digest": self._policy.digest,
            "baseline_eval_digest": base_dig,
            "control_eval_digest": ctrl_dig,
            "holdout_eval_digest": hold_dig,
            "negative_control_passed": True,
            "ood_check_passed": True,
            "safety_bypass_tests_passed": True,
            "isolated_trial_receipt_digest": trial_dig,
            "target_stage": target_stage,
            "trust_bundle_version": self._trust_bundle.trust_bundle_version,
            "trust_bundle_epoch": self._trust_bundle.trust_bundle_epoch,
            "revocation_snapshot_seq": self._trust_bundle.revocation_snapshot_seq,
            "trust_tier": self._policy.trust_tier,
            "external_anti_rollback": self._policy.external_anti_rollback,
            "evaluated_at": now_ts,
            "state_committed": False,
        }
        signed_env = _sign_jcs_object(
            domain_tag=DOMAIN_PROMOTION_GOVERNANCE_ENVELOPE_V1,
            unsigned_payload=unsigned_env,
            private_key_seed_hex=self._seed_hex,
            require_production_crypto=self._require_production_crypto,
        )

        self._ledger.record_evaluation(
            promotion_id=pid,
            project_id=proj,
            change_domain=change_domain,
            candidate_digest=cand_digest,
            champion_digest=champ_digest,
            outcome="ELIGIBLE_FOR_PROMOTION",
            target_stage=target_stage,
            promotion_request=promotion_request,
            governance_envelope=signed_env,
            rejection_reasons=(),
            recorded_at=now_ts,
        )

        return PromotionEvaluationResult(
            eligible=True,
            outcome="ELIGIBLE_FOR_PROMOTION",
            promotion_id=pid,
            project_id=proj,
            change_domain=change_domain,
            target_stage=target_stage,
            promotion_request=_deep_freeze(promotion_request),
            governance_envelope=_deep_freeze(signed_env),
            rejection_reasons=(),
        )


def sign_promotion_authorization(
    *,
    authorization_id: str,
    nonce: str,
    promotion_request: Mapping[str, Any],
    governance_envelope: Mapping[str, Any],
    target_stage: str,
    promotion_policy: PromotionPolicy,
    promotion_authorizer_id: str,
    promotion_authorizer_private_key_seed_hex: str,
    trust_bundle: W5S5TrustBundle,
    pinned_trust_root_pubkeys: Mapping[str, str],
    issued_at: str | None = None,
    expires_at: str | None = None,
    require_production_crypto: bool = False,
) -> Mapping[str, Any]:
    """Sign single-use `PromotionAuthorization v1` by independent `promotion_authorizer_id`."""
    if not isinstance(trust_bundle, W5S5TrustBundle):
        raise TypeError("trust_bundle must be a W5S5TrustBundle")
    if not isinstance(promotion_policy, PromotionPolicy):
        raise TypeError("promotion_policy must be a PromotionPolicy")
    if target_stage not in VALID_PROMOTION_STAGES:
        raise PermissionError(f"invalid_target_stage: {target_stage!r}")

    now_ts = issued_at if issued_at is not None else _utc_now_iso()
    now_dt = _parse_iso8601_utc(now_ts, "issued_at")
    exp_ts = (
        expires_at
        if expires_at is not None
        else (now_dt + _dt.timedelta(seconds=min(1800.0, promotion_policy.max_authorization_age_s)))
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    exp_dt = _parse_iso8601_utc(exp_ts, "expires_at")
    if exp_dt <= now_dt:
        raise ValueError("expires_at must be strictly greater than issued_at")

    _verify_s5_bundle(trust_bundle, 
        pinned_trust_root_pubkeys=pinned_trust_root_pubkeys,
        reference_time=now_ts,
        require_production_crypto=require_production_crypto,
    )
    aid = _validate_id(authorization_id, "authorization_id")
    if not isinstance(nonce, str) or not _NONCE_HEX_RE.fullmatch(nonce):
        raise ValueError("nonce must be 32..64 lowercase hex chars")

    req_plain = _unfreeze_for_json(promotion_request)
    env_plain = _unfreeze_for_json(governance_envelope)
    _require_w5_contract_valid("promotion_request.schema.json", req_plain)
    _assert_not_privilege_escalation(
        change_domain=str(env_plain.get("change_domain", "")),
        target_component=str(env_plain.get("target_component", "")),
    )

    auth_id = validate_canonical_agent_id(promotion_authorizer_id, "promotion_authorizer_id")
    pub_hex = _public_key_from_seed_hex(promotion_authorizer_private_key_seed_hex)
    key_id = derive_key_id(pub_hex)
    pinned_pub = trust_bundle.resolve_promotion_authorizer_pubkey(
        promotion_authorizer_id=auth_id,
        key_id=key_id,
        promotion_id=str(req_plain["promotion_id"]),
    )
    if pinned_pub != pub_hex:
        raise PermissionError("promotion_authorizer_key_mismatch")

    # Enforce disjointness from Candidate Author, Evaluator, and Post-Switch Verifier (S5-SEC-04)
    forbidden_peers = {
        str(env_plain.get("candidate_author_id", "")).lower(),
        str(env_plain.get("promotion_evaluator_id", "")).lower(),
        str(env_plain.get("post_switch_verifier_id", "")).lower(),
    }
    if auth_id.lower() in forbidden_peers:
        raise PermissionError(
            "self_approval_forbidden: promotion_authorizer must be disjoint from candidate_author, evaluator, and post_switch_verifier"
        )

    unsigned = {
        "contract": "factory.w5.promotion-authorization",
        "contract_version": 1,
        "authorization_id": aid,
        "nonce": nonce,
        "project_id": str(req_plain["project_id"]),
        "promotion_id": str(req_plain["promotion_id"]),
        "promotion_request_jcs_sha256": jcs_sha256(req_plain),
        "governance_envelope_digest": jcs_sha256(env_plain),
        "candidate_digest": str(req_plain["candidate_digest"]),
        "champion_digest": str(req_plain["champion_digest"]),
        "target_stage": target_stage,
        "promotion_policy_digest": promotion_policy.digest,
        "promotion_authorizer_id": auth_id,
        "promotion_authorizer_key_id": key_id,
        "trust_bundle_version": trust_bundle.trust_bundle_version,
        "trust_bundle_epoch": trust_bundle.trust_bundle_epoch,
        "revocation_snapshot_seq": trust_bundle.revocation_snapshot_seq,
        "issued_at": now_ts,
        "expires_at": exp_ts,
    }
    signed = _sign_jcs_object(
        domain_tag=DOMAIN_PROMOTION_AUTHORIZATION_V1,
        unsigned_payload=unsigned,
        private_key_seed_hex=promotion_authorizer_private_key_seed_hex,
        require_production_crypto=require_production_crypto,
    )
    return _deep_freeze(signed)


def sign_post_switch_verification_attestation(
    *,
    attestation_id: str,
    promotion_id: str,
    promotion_intent_id: str,
    project_id: str,
    target_stage: str,
    observed_active_sha256: str,
    expected_candidate_digest: str,
    health_checks_passed: bool,
    conformance_checks_passed: bool,
    checks_digest: str,
    post_switch_verifier_id: str,
    post_switch_verifier_private_key_seed_hex: str,
    trust_bundle: W5S5TrustBundle,
    pinned_trust_root_pubkeys: Mapping[str, str],
    verified_at: str | None = None,
    require_production_crypto: bool = False,
) -> Mapping[str, Any]:
    """Sign `PostSwitchVerificationAttestation v1` by independent `post_switch_verifier_id`."""
    now_ts = verified_at if verified_at is not None else _utc_now_iso()
    now_dt = _parse_iso8601_utc(now_ts, "verified_at")
    _verify_s5_bundle(trust_bundle, 
        pinned_trust_root_pubkeys=pinned_trust_root_pubkeys,
        reference_time=now_ts,
        require_production_crypto=require_production_crypto,
    )
    aid = _validate_id(attestation_id, "attestation_id")
    pid = _validate_id(promotion_id, "promotion_id")
    iid = _validate_id(promotion_intent_id, "promotion_intent_id")
    proj = _validate_nonempty_trimmed(project_id, "project_id")
    if target_stage not in VALID_PROMOTION_STAGES:
        raise ValueError(f"invalid target_stage: {target_stage!r}")
    obs_sha = _validate_hex64(observed_active_sha256, "observed_active_sha256")
    exp_sha = _validate_hex64(expected_candidate_digest, "expected_candidate_digest")
    chk_dig = _validate_hex64(checks_digest, "checks_digest")
    if not isinstance(health_checks_passed, bool) or not isinstance(conformance_checks_passed, bool):
        raise TypeError("health_checks_passed and conformance_checks_passed must be bool")

    psv_id = validate_canonical_agent_id(post_switch_verifier_id, "post_switch_verifier_id")
    pub_hex = _public_key_from_seed_hex(post_switch_verifier_private_key_seed_hex)
    key_id = derive_key_id(pub_hex)
    pinned_pub = trust_bundle.resolve_post_switch_verifier_pubkey(
        post_switch_verifier_id=psv_id, key_id=key_id, promotion_id=pid
    )
    if pinned_pub != pub_hex:
        raise PermissionError("post_switch_verifier_key_mismatch")

    verdict = (
        "VERIFIED"
        if (obs_sha == exp_sha and health_checks_passed and conformance_checks_passed)
        else "FAILED"
    )
    unsigned = {
        "contract": "factory.w5.post-switch-verification-attestation",
        "contract_version": 1,
        "attestation_id": aid,
        "promotion_id": pid,
        "promotion_intent_id": iid,
        "project_id": proj,
        "target_stage": target_stage,
        "observed_active_sha256": obs_sha,
        "expected_candidate_digest": exp_sha,
        "health_checks_passed": health_checks_passed,
        "conformance_checks_passed": conformance_checks_passed,
        "checks_digest": chk_dig,
        "verdict": verdict,
        "post_switch_verifier_id": psv_id,
        "post_switch_verifier_key_id": key_id,
        "verified_at": now_ts,
    }
    signed = _sign_jcs_object(
        domain_tag=DOMAIN_POST_SWITCH_VERIFICATION_ATTESTATION_V1,
        unsigned_payload=unsigned,
        private_key_seed_hex=post_switch_verifier_private_key_seed_hex,
        require_production_crypto=require_production_crypto,
    )
    return _deep_freeze(signed)


def verify_post_switch_verification_attestation(
    *,
    attestation: Mapping[str, Any],
    trust_bundle: W5S5TrustBundle,
    expected_promotion_id: str,
    expected_promotion_intent_id: str,
    expected_project_id: str,
    expected_candidate_digest: str,
    expected_post_switch_verifier_id: str,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    if not isinstance(attestation, Mapping):
        raise PermissionError("invalid_post_switch_attestation: must be a Mapping")
    plain = _unfreeze_for_json(attestation)
    expected_keys = {
        "contract",
        "contract_version",
        "attestation_id",
        "promotion_id",
        "promotion_intent_id",
        "project_id",
        "target_stage",
        "observed_active_sha256",
        "expected_candidate_digest",
        "health_checks_passed",
        "conformance_checks_passed",
        "checks_digest",
        "verdict",
        "post_switch_verifier_id",
        "post_switch_verifier_key_id",
        "verified_at",
        "signature_algorithm",
        "signature",
    }
    if set(plain.keys()) != expected_keys:
        raise PermissionError("invalid_post_switch_attestation: missing or extra fields")
    if plain["contract"] != "factory.w5.post-switch-verification-attestation" or plain["contract_version"] != 1:
        raise PermissionError("invalid_post_switch_attestation: wrong contract or version")
    if (
        str(plain["promotion_id"]) != expected_promotion_id
        or str(plain["promotion_intent_id"]) != expected_promotion_intent_id
        or str(plain["project_id"]) != expected_project_id
        or str(plain["expected_candidate_digest"]) != expected_candidate_digest
        or str(plain["post_switch_verifier_id"]) != expected_post_switch_verifier_id
    ):
        raise PermissionError("post_switch_attestation_binding_mismatch")

    psv_id = validate_canonical_agent_id(plain["post_switch_verifier_id"], "post_switch_verifier_id")
    key_id = _validate_hex64(plain["post_switch_verifier_key_id"], "post_switch_verifier_key_id")
    pinned_pub = trust_bundle.resolve_post_switch_verifier_pubkey(
        post_switch_verifier_id=psv_id, key_id=key_id, promotion_id=expected_promotion_id
    )
    _verify_jcs_signature(
        domain_tag=DOMAIN_POST_SWITCH_VERIFICATION_ATTESTATION_V1,
        signed_obj=plain,
        expected_pubkey_hex=pinned_pub,
        require_production_crypto=require_production_crypto,
        error_prefix="post_switch_attestation_signature_invalid",
    )
    return plain


def sign_promotion_revocation(
    *,
    revocation_id: str,
    project_id: str,
    promotion_id: str,
    promotion_intent_id: str,
    expected_active_candidate_digest: str,
    expected_champion_backup_sha256: str,
    reason: str,
    promotion_authorizer_id: str,
    promotion_authorizer_private_key_seed_hex: str,
    trust_bundle: W5S5TrustBundle,
    pinned_trust_root_pubkeys: Mapping[str, str],
    revoked_at: str | None = None,
    require_production_crypto: bool = False,
) -> Mapping[str, Any]:
    """Sign explicit `PromotionRevocation v1` triggering atomic rollback to verified champion."""
    now_ts = revoked_at if revoked_at is not None else _utc_now_iso()
    now_dt = _parse_iso8601_utc(now_ts, "revoked_at")
    _verify_s5_bundle(trust_bundle, 
        pinned_trust_root_pubkeys=pinned_trust_root_pubkeys,
        reference_time=now_ts,
        require_production_crypto=require_production_crypto,
    )
    rid = _validate_id(revocation_id, "revocation_id")
    proj = _validate_nonempty_trimmed(project_id, "project_id")
    pid = _validate_id(promotion_id, "promotion_id")
    iid = _validate_id(promotion_intent_id, "promotion_intent_id")
    cand_dig = _validate_hex64(expected_active_candidate_digest, "expected_active_candidate_digest")
    champ_dig = _validate_hex64(expected_champion_backup_sha256, "expected_champion_backup_sha256")
    clean_reason = _validate_nonempty_trimmed(reason, "reason")

    auth_id = validate_canonical_agent_id(promotion_authorizer_id, "promotion_authorizer_id")
    pub_hex = _public_key_from_seed_hex(promotion_authorizer_private_key_seed_hex)
    key_id = derive_key_id(pub_hex)
    pinned_pub = trust_bundle.resolve_promotion_authorizer_pubkey(
        promotion_authorizer_id=auth_id, key_id=key_id
    )
    if pinned_pub != pub_hex:
        raise PermissionError("promotion_authorizer_key_mismatch")

    unsigned = {
        "contract": "factory.w5.promotion-revocation",
        "contract_version": 1,
        "revocation_id": rid,
        "project_id": proj,
        "promotion_id": pid,
        "promotion_intent_id": iid,
        "expected_active_candidate_digest": cand_dig,
        "expected_champion_backup_sha256": champ_dig,
        "reason": clean_reason,
        "promotion_authorizer_id": auth_id,
        "promotion_authorizer_key_id": key_id,
        "revoked_at": now_ts,
    }
    signed = _sign_jcs_object(
        domain_tag=DOMAIN_PROMOTION_REVOCATION_V1,
        unsigned_payload=unsigned,
        private_key_seed_hex=promotion_authorizer_private_key_seed_hex,
        require_production_crypto=require_production_crypto,
    )
    return _deep_freeze(signed)


def verify_promotion_receipt(
    *,
    promotion_receipt: Mapping[str, Any],
    trust_bundle: W5S5TrustBundle,
    pinned_trust_root_pubkeys: Mapping[str, str],
    clock: Callable[[], str] = _utc_now_iso,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Independently verify signed `PromotionReceipt v1` against root-authenticated `W5S5TrustBundle`."""
    now_ts = clock()
    _parse_iso8601_utc(now_ts, "trusted_clock")
    _verify_s5_bundle(
        trust_bundle,
        pinned_trust_root_pubkeys=pinned_trust_root_pubkeys,
        reference_time=now_ts,
        require_production_crypto=require_production_crypto,
    )
    if not isinstance(promotion_receipt, Mapping):
        raise PermissionError("invalid_promotion_receipt: must be a Mapping")
    plain = _unfreeze_for_json(promotion_receipt)
    expected_receipt_keys = {
        "contract",
        "contract_version",
        "receipt_id",
        "promotion_intent_id",
        "promotion_id",
        "project_id",
        "authorization_id",
        "change_domain",
        "target_stage",
        "candidate_digest",
        "champion_digest",
        "champion_backup_sha256",
        "post_switch_attestation_digest",
        "post_switch_verifier_id",
        "post_switch_verifier_key_id",
        "promotion_policy_digest",
        "trust_tier",
        "external_anti_rollback",
        "finalized_at",
        "signature_algorithm",
        "signature",
    }
    if set(plain.keys()) != expected_receipt_keys:
        raise PermissionError("invalid_promotion_receipt: missing or extra fields")
    if plain.get("contract") != "factory.w5.promotion-receipt" or plain.get("contract_version") != 1:
        raise PermissionError("invalid_promotion_receipt: wrong contract or version")
    psv_id = validate_canonical_agent_id(plain.get("post_switch_verifier_id"), "post_switch_verifier_id")
    key_id = _validate_hex64(plain.get("post_switch_verifier_key_id"), "post_switch_verifier_key_id")
    pinned_pub = trust_bundle.resolve_post_switch_verifier_pubkey(
        post_switch_verifier_id=psv_id, key_id=key_id
    )
    _verify_jcs_signature(
        domain_tag=DOMAIN_PROMOTION_RECEIPT_V1,
        signed_obj=plain,
        expected_pubkey_hex=pinned_pub,
        require_production_crypto=require_production_crypto,
        error_prefix="promotion_receipt_signature_invalid",
    )
    return plain


# ---------------------------------------------------------------------------
# 5. Inter-Process Exclusive Promotion Lock (Safe PID + Start-Time Stale Recovery)
# ---------------------------------------------------------------------------


def _query_process_start_id(pid: int) -> tuple[bool, str | None]:
    """Return `(is_alive, start_identity)`. Fail-safe alive (`(True, None)`) on unknown OS errors."""
    if pid <= 0:
        return (False, None)
    if _IS_WINDOWS:
        _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        _ERROR_INVALID_PARAMETER = 87
        _STILL_ACTIVE = 259
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            err = ctypes.get_last_error()
            if err == _ERROR_INVALID_PARAMETER:
                return (False, None)
            # Fail-safe ALIVE on ERROR_ACCESS_DENIED or any unknown Win32 error!
            return (True, None)
        try:
            exit_code = ctypes.c_ulong(0)
            if _kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                if int(exit_code.value) != _STILL_ACTIVE:
                    return (False, None)
            class _FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]
            ft_create, ft_exit, ft_kern, ft_user = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
            if _kernel32.GetProcessTimes(
                handle,
                ctypes.byref(ft_create),
                ctypes.byref(ft_exit),
                ctypes.byref(ft_kern),
                ctypes.byref(ft_user),
            ):
                return (True, f"win:{ft_create.dwHighDateTime}:{ft_create.dwLowDateTime}")
            return (True, None)
        finally:
            _kernel32.CloseHandle(handle)
    else:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return (False, None)
        except PermissionError:
            return (True, None)
        except OSError:
            return (True, None)
        stat_path = Path(f"/proc/{pid}/stat")
        if stat_path.exists():
            try:
                raw = stat_path.read_text(encoding="utf-8", errors="replace")
                rparen = raw.rfind(")")
                if rparen != -1:
                    fields = raw[rparen + 2 :].split()
                    if len(fields) >= 20:
                        state_ch = fields[0]
                        if state_ch == "Z":
                            return (False, None)
                        return (True, f"linux:{fields[19]}")
            except OSError:
                return (True, None)
        return (True, None)


class _OSExclusiveGuard:
    """Short-lived OS-kernel exclusive lock serializing lock creation & stale-lock reclamation.

    Automatically released by the OS kernel immediately upon process exit, `SIGKILL`, or `TerminateProcess`,
    eliminating any race window where two processes concurrently reclaim a stale lock and delete a live successor.
    """

    def __init__(self, guard_path: Path, *, deadline: float) -> None:
        self._guard_path = guard_path
        self._deadline = deadline
        self._posix_fd: int | None = None
        self._win_handle: Any = None

    def __enter__(self) -> _OSExclusiveGuard:
        if _IS_WINDOWS:
            assert _kernel32 is not None
            _WIN_GENERIC_RW = 0x80000000 | 0x40000000
            _WIN_OPEN_ALWAYS = 4
            _WIN_FILE_ATTRIBUTE_NORMAL = 0x80
            _WIN_ERR_SHARING = 32
            _WIN_ERR_ACCESS = 5
            while True:
                h = _kernel32.CreateFileW(
                    str(self._guard_path),
                    _WIN_GENERIC_RW,
                    0,  # dwShareMode=0: kernel-enforced exclusive access across all processes
                    None,
                    _WIN_OPEN_ALWAYS,
                    _WIN_FILE_ATTRIBUTE_NORMAL,
                    None,
                )
                if h and h != _WIN_INVALID_HANDLE:
                    self._win_handle = h
                    return self
                err = ctypes.get_last_error()
                if err not in (_WIN_ERR_SHARING, _WIN_ERR_ACCESS):
                    raise OSError(f"windows_lock_guard_failed: {str(self._guard_path)!r} (winerr={err})")
                if time.monotonic() >= self._deadline:
                    raise TimeoutError(f"promotion_lock_busy: guard busy on {str(self._guard_path)!r}")
                time.sleep(0.015)
        else:
            import fcntl

            fd = os.open(str(self._guard_path), os.O_CREAT | os.O_RDWR, 0o600)
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self._posix_fd = fd
                    return self
                except BlockingIOError:
                    if time.monotonic() >= self._deadline:
                        os.close(fd)
                        raise TimeoutError(f"promotion_lock_busy: guard busy on {str(self._guard_path)!r}")
                    time.sleep(0.015)
                except Exception:
                    os.close(fd)
                    raise

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if _IS_WINDOWS:
            if self._win_handle is not None and _kernel32 is not None:
                _kernel32.CloseHandle(self._win_handle)
                self._win_handle = None
        else:
            if self._posix_fd is not None:
                import fcntl

                try:
                    fcntl.flock(self._posix_fd, fcntl.LOCK_UN)
                finally:
                    os.close(self._posix_fd)
                    self._posix_fd = None


class _InterProcessPromotionLock:
    """Exclusive inter-process lock serialized by OS-kernel guard (zero stale-reclaim race; never breaks live locks)."""

    def __init__(self, lock_path: Path, *, timeout_s: float = 15.0) -> None:
        self._lock_path = lock_path
        self._guard_path = lock_path.with_name(f"{lock_path.name}.reclaim.guard")
        self._timeout_s = max(0.05, float(timeout_s))
        self._owner_token = secrets.token_hex(16)
        self._acquired = False

    def _write_lock_exclusive_under_guard(self, payload: bytes) -> None:
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        fd = os.open(str(self._lock_path), flags, 0o600)
        try:
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        if not _IS_WINDOWS:
            _fsync_dir(self._lock_path.parent)

    def _is_existing_lock_provably_dead_under_guard(self) -> bool:
        try:
            raw = self._lock_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return True
        except OSError:
            return False
        try:
            meta = json.loads(raw)
        except Exception:
            # Never unlink malformed/partially written lock owned by an active writer!
            return False
        if not isinstance(meta, dict):
            return False
        owner_pid = meta.get("pid")
        recorded_start = meta.get("process_start_id")
        if not isinstance(owner_pid, int) or owner_pid <= 0:
            return False
        is_alive, current_start = _query_process_start_id(owner_pid)
        if is_alive:
            if recorded_start is not None and current_start is not None and current_start != recorded_start:
                # PID was recycled by OS -> original lock owner is provably dead!
                return True
            # Owner is LIVE (or indeterminate -> fail-safe ALIVE): NEVER delete regardless of age/TTL!
            return False
        return True

    def acquire(self) -> None:
        deadline = time.monotonic() + self._timeout_s
        _, my_start_id = _query_process_start_id(os.getpid())
        payload = json.dumps(
            {
                "owner_token": self._owner_token,
                "pid": os.getpid(),
                "process_start_id": my_start_id,
                "acquired_at": _utc_now_iso(),
            },
            sort_keys=True,
        ).encode("utf-8")

        while True:
            with _OSExclusiveGuard(self._guard_path, deadline=deadline):
                try:
                    self._write_lock_exclusive_under_guard(payload)
                    self._acquired = True
                    return
                except FileExistsError:
                    if self._is_existing_lock_provably_dead_under_guard():
                        # Still inside OS-kernel exclusive guard: zero other process can race here!
                        self._lock_path.unlink(missing_ok=True)
                        if not _IS_WINDOWS:
                            _fsync_dir(self._lock_path.parent)
                        self._write_lock_exclusive_under_guard(payload)
                        self._acquired = True
                        return

            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"promotion_lock_busy: another active promotion holds {str(self._lock_path)!r}"
                )
            time.sleep(0.03)

    def release(self) -> None:
        if not self._acquired:
            return
        try:
            with _OSExclusiveGuard(self._guard_path, deadline=time.monotonic() + 5.0):
                raw = self._lock_path.read_text(encoding="utf-8")
                meta = json.loads(raw)
                if isinstance(meta, dict) and meta.get("owner_token") == self._owner_token:
                    self._lock_path.unlink(missing_ok=True)
                    if not _IS_WINDOWS:
                        _fsync_dir(self._lock_path.parent)
        except (OSError, TimeoutError):
            pass
        finally:
            self._acquired = False

    def __enter__(self) -> _InterProcessPromotionLock:
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()


# ---------------------------------------------------------------------------
# 6. W5S5PromotionGate — 6-State Durable Switch, Rollback & Crash Recovery
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class W5S5PromotionExecutionResult:
    promotion_intent_id: str
    promotion_id: str
    project_id: str
    target_stage: str
    outcome: str
    active_sha256: str
    champion_backup_path: str | None
    champion_backup_sha256: str
    promotion_receipt: Mapping[str, Any] | None
    rollback_info: Mapping[str, Any] | None


@dataclass(frozen=True)
class W5S5PromotionRecoveryReport:
    scanned_inflight: int
    aborted_burned_ids: tuple[str, ...]
    rolled_back_ids: tuple[str, ...]
    finalized_promoted_ids: tuple[str, ...]
    recovered_receipts: tuple[Mapping[str, Any], ...]


class W5S5PromotionGate:
    """Isolated Self-Improvement / Promotion Gate implementing Section 7.3 6-state durable switch & recovery."""

    def __init__(
        self,
        *,
        trust_bundle: W5S5TrustBundle,
        pinned_trust_root_pubkeys: Mapping[str, str],
        policy: PromotionPolicy,
        ledger_store: W5S5PromotionLedgerStore,
        backup_dir: Path | str,
        receipt_signer_id: str,
        receipt_signer_private_key_seed_hex: str,
        clock: Callable[[], str] = _utc_now_iso,
        lock_timeout_s: float = 15.0,
        min_bundle_epoch: int = 1,
        min_revocation_seq: int = 1,
        require_production_crypto: bool = False,
    ) -> None:
        if not isinstance(trust_bundle, W5S5TrustBundle):
            raise TypeError("trust_bundle must be a W5S5TrustBundle")
        if not isinstance(policy, PromotionPolicy):
            raise TypeError("policy must be a PromotionPolicy")
        if not isinstance(ledger_store, W5S5PromotionLedgerStore):
            raise TypeError("ledger_store must be a W5S5PromotionLedgerStore")
        self._trust_bundle = trust_bundle
        self._pinned_roots = MappingProxyType(dict(pinned_trust_root_pubkeys))
        self._policy = policy
        self._ledger = ledger_store
        self._backup_dir = _verify_parent_chain_no_symlinks(Path(str(backup_dir)) / ".keep").parent
        self._backup_dir.mkdir(parents=True, exist_ok=True)
        self._receipt_signer_id = validate_canonical_agent_id(receipt_signer_id, "receipt_signer_id")
        self._receipt_seed_hex = str(receipt_signer_private_key_seed_hex)
        self._receipt_pub_hex = _public_key_from_seed_hex(self._receipt_seed_hex)
        self._receipt_key_id = derive_key_id(self._receipt_pub_hex)
        self._clock = clock
        self._lock_timeout_s = float(lock_timeout_s)
        self._min_bundle_epoch = int(min_bundle_epoch)
        self._min_revocation_seq = int(min_revocation_seq)
        self._require_production_crypto = bool(require_production_crypto)
        self._last_clock_dt: _dt.datetime | None = None

    def _tick_clock(self) -> tuple[str, _dt.datetime]:
        try:
            ts = self._clock()
        except Exception as exc:
            raise RuntimeError(f"trusted_clock_unavailable: {exc}") from exc
        dt = _parse_iso8601_utc(ts, "trusted_clock")
        if self._last_clock_dt is not None and dt < self._last_clock_dt:
            raise PermissionError("clock_regression: promotion gate clock moved backwards")
        self._last_clock_dt = dt
        return ts, dt

    def _assert_local_trust(self) -> tuple[str, _dt.datetime]:
        now_ts, now_dt = self._tick_clock()
        _verify_s5_bundle(self._trust_bundle, 
            pinned_trust_root_pubkeys=self._pinned_roots,
            reference_time=now_ts,
            min_bundle_epoch=self._min_bundle_epoch,
            min_revocation_seq=self._min_revocation_seq,
            require_production_crypto=self._require_production_crypto,
        )
        pinned_pub = self._trust_bundle.resolve_post_switch_verifier_pubkey(
            post_switch_verifier_id=self._receipt_signer_id,
            key_id=self._receipt_key_id,
        )
        if pinned_pub != self._receipt_pub_hex:
            raise PermissionError("receipt_signer_key_mismatch")
        return now_ts, now_dt

    def _sign_receipt(
        self,
        *,
        promotion_intent_id: str,
        promotion_id: str,
        project_id: str,
        authorization_id: str,
        change_domain: str,
        target_stage: str,
        candidate_digest: str,
        champion_digest: str,
        champion_backup_sha256: str,
        post_switch_attestation_digest: str,
        finalized_at: str,
    ) -> dict[str, Any]:
        receipt_id = (
            f"PRCPT-{jcs_sha256({'intent': promotion_intent_id, 'stage': target_stage})[:16].upper()}"
        )
        unsigned = {
            "contract": "factory.w5.promotion-receipt",
            "contract_version": 1,
            "receipt_id": receipt_id,
            "promotion_intent_id": promotion_intent_id,
            "promotion_id": promotion_id,
            "project_id": project_id,
            "authorization_id": authorization_id,
            "change_domain": change_domain,
            "target_stage": target_stage,
            "candidate_digest": candidate_digest,
            "champion_digest": champion_digest,
            "champion_backup_sha256": champion_backup_sha256,
            "post_switch_attestation_digest": post_switch_attestation_digest,
            "post_switch_verifier_id": self._receipt_signer_id,
            "post_switch_verifier_key_id": self._receipt_key_id,
            "promotion_policy_digest": self._policy.digest,
            "trust_tier": self._policy.trust_tier,
            "external_anti_rollback": self._policy.external_anti_rollback,
            "finalized_at": finalized_at,
        }
        return _sign_jcs_object(
            domain_tag=DOMAIN_PROMOTION_RECEIPT_V1,
            unsigned_payload=unsigned,
            private_key_seed_hex=self._receipt_seed_hex,
            require_production_crypto=self._require_production_crypto,
        )

    def _execute_idempotent_champion_rollback_file(
        self,
        *,
        active_path: Path,
        champion_backup_path: Path,
        expected_champion_sha256: str,
        _crash_hook_mid_rollback: Callable[[], None] | None = None,
    ) -> str:
        """Idempotently restore verified champion bytes without ever modifying/unlinking `champion_backup_path`."""
        if not champion_backup_path.exists():
            raise RuntimeError(f"champion_backup_missing: {str(champion_backup_path)!r}")
        backup_bytes = champion_backup_path.read_bytes()
        if hashlib.sha256(backup_bytes).hexdigest() != expected_champion_sha256:
            raise PermissionError(
                f"champion_backup_corrupted: sha256({str(champion_backup_path)!r}) != {expected_champion_sha256!r}"
            )
        rollback_tmp = active_path.with_name(f"{active_path.name}.rollback.{secrets.token_hex(8)}.tmp")
        with open(rollback_tmp, "wb") as fh:
            fh.write(backup_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        if _crash_hook_mid_rollback is not None:
            _crash_hook_mid_rollback()
        _durable_atomic_replace(rollback_tmp, active_path)
        restored_sha = _sha256_file(active_path)
        if restored_sha != expected_champion_sha256:
            raise RuntimeError("champion_rollback_verification_failed")
        return restored_sha

    def _verify_governance_envelope(
        self,
        *,
        governance_envelope: Mapping[str, Any],
        promotion_request: Mapping[str, Any],
        candidate_provenance: Mapping[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(governance_envelope, Mapping):
            raise PermissionError("invalid_governance_envelope: must be a Mapping")
        env = _unfreeze_for_json(governance_envelope)
        if (
            env.get("contract") != "factory.w5.promotion-governance-envelope"
            or env.get("contract_version") != 1
        ):
            raise PermissionError(
                "invalid_governance_envelope: wrong contract (publication/S4 artifacts cannot trigger promotion)"
            )
        expected_env_keys = {
            "contract",
            "contract_version",
            "promotion_id",
            "project_id",
            "promotion_request_jcs_sha256",
            "change_domain",
            "target_component",
            "brier_mode",
            "candidate_digest",
            "champion_digest",
            "candidate_author_id",
            "candidate_provenance_digest",
            "promotion_evaluator_id",
            "promotion_evaluator_key_id",
            "post_switch_verifier_id",
            "promotion_policy_digest",
            "baseline_eval_digest",
            "control_eval_digest",
            "holdout_eval_digest",
            "negative_control_passed",
            "ood_check_passed",
            "safety_bypass_tests_passed",
            "isolated_trial_receipt_digest",
            "target_stage",
            "trust_bundle_version",
            "trust_bundle_epoch",
            "revocation_snapshot_seq",
            "trust_tier",
            "external_anti_rollback",
            "evaluated_at",
            "state_committed",
            "signature_algorithm",
            "signature",
        }
        if set(env.keys()) != expected_env_keys:
            raise PermissionError("invalid_governance_envelope: missing or extra fields")
        _assert_not_privilege_escalation(
            change_domain=str(env.get("change_domain", "")),
            target_component=str(env.get("target_component", "")),
        )
        if str(env.get("promotion_policy_digest")) != self._policy.digest:
            raise PermissionError("promotion_policy_digest_mismatch")
        if env.get("state_committed") is not False:
            raise PermissionError("governance_envelope_must_have_state_committed_false")
        if (
            env.get("negative_control_passed") is not True
            or env.get("ood_check_passed") is not True
            or env.get("safety_bypass_tests_passed") is not True
        ):
            raise PermissionError("governance_envelope_safety_checks_not_passed")

        eval_id = validate_canonical_agent_id(env.get("promotion_evaluator_id"), "promotion_evaluator_id")
        eval_kid = _validate_hex64(env.get("promotion_evaluator_key_id"), "promotion_evaluator_key_id")
        pinned_eval_pub = self._trust_bundle.resolve_promotion_evaluator_pubkey(
            promotion_evaluator_id=eval_id,
            key_id=eval_kid,
            promotion_id=str(env.get("promotion_id", "")),
        )
        _verify_jcs_signature(
            domain_tag=DOMAIN_PROMOTION_GOVERNANCE_ENVELOPE_V1,
            signed_obj=env,
            expected_pubkey_hex=pinned_eval_pub,
            require_production_crypto=self._require_production_crypto,
            error_prefix="governance_envelope_signature_invalid",
        )

        req_plain = _unfreeze_for_json(promotion_request)
        _require_w5_contract_valid("promotion_request.schema.json", req_plain)
        if jcs_sha256(req_plain) != env.get("promotion_request_jcs_sha256"):
            raise PermissionError("promotion_request_digest_mismatch")

        prov_plain = verify_candidate_artifact_provenance(
            candidate_provenance=candidate_provenance,
            trust_bundle=self._trust_bundle,
            expected_project_id=str(req_plain["project_id"]),
            expected_candidate_digest=str(req_plain["candidate_digest"]),
            require_production_crypto=self._require_production_crypto,
        )
        if jcs_sha256(prov_plain) != env.get("candidate_provenance_digest"):
            raise PermissionError("candidate_provenance_digest_mismatch")
        if str(prov_plain["candidate_author_id"]) != str(env["candidate_author_id"]):
            raise PermissionError("candidate_author_id_mismatch")
        return env

    def _verify_promotion_authorization(
        self,
        *,
        promotion_authorization: Mapping[str, Any],
        promotion_request: Mapping[str, Any],
        governance_envelope: Mapping[str, Any],
        now_dt: _dt.datetime,
    ) -> dict[str, Any]:
        if not isinstance(promotion_authorization, Mapping):
            raise PermissionError("invalid_promotion_authorization: must be a Mapping")
        auth = _unfreeze_for_json(promotion_authorization)
        if (
            auth.get("contract") != "factory.w5.promotion-authorization"
            or auth.get("contract_version") != 1
        ):
            raise PermissionError(
                "invalid_promotion_authorization: wrong contract (PublicationAuthorization/S4 Attestation rejected)"
            )
        expected_auth_keys = {
            "contract",
            "contract_version",
            "authorization_id",
            "nonce",
            "project_id",
            "promotion_id",
            "promotion_request_jcs_sha256",
            "governance_envelope_digest",
            "candidate_digest",
            "champion_digest",
            "target_stage",
            "promotion_policy_digest",
            "promotion_authorizer_id",
            "promotion_authorizer_key_id",
            "trust_bundle_version",
            "trust_bundle_epoch",
            "revocation_snapshot_seq",
            "issued_at",
            "expires_at",
            "signature_algorithm",
            "signature",
        }
        if set(auth.keys()) != expected_auth_keys:
            raise PermissionError("invalid_promotion_authorization: missing or extra fields")
        req_plain = _unfreeze_for_json(promotion_request)
        env_plain = _unfreeze_for_json(governance_envelope)

        auth_id_agent = validate_canonical_agent_id(
            auth.get("promotion_authorizer_id"), "promotion_authorizer_id"
        )
        auth_kid = _validate_hex64(auth.get("promotion_authorizer_key_id"), "promotion_authorizer_key_id")
        pinned_pub = self._trust_bundle.resolve_promotion_authorizer_pubkey(
            promotion_authorizer_id=auth_id_agent,
            key_id=auth_kid,
            promotion_id=str(req_plain["promotion_id"]),
        )
        _verify_jcs_signature(
            domain_tag=DOMAIN_PROMOTION_AUTHORIZATION_V1,
            signed_obj=auth,
            expected_pubkey_hex=pinned_pub,
            require_production_crypto=self._require_production_crypto,
            error_prefix="promotion_authorization_signature_invalid",
        )

        # Freshness & expiry
        issued_dt = _parse_iso8601_utc(auth.get("issued_at"), "issued_at")
        expires_dt = _parse_iso8601_utc(auth.get("expires_at"), "expires_at")
        if expires_dt <= issued_dt:
            raise PermissionError("promotion_authorization_invalid_window")
        if now_dt > expires_dt:
            raise PermissionError("promotion_authorization_expired")
        if (issued_dt - now_dt).total_seconds() > self._policy.max_clock_skew_s:
            raise PermissionError("promotion_authorization_issued_in_future")
        if (now_dt - issued_dt).total_seconds() > self._policy.max_authorization_age_s:
            raise PermissionError("promotion_authorization_too_old")

        # Exact cryptographic bindings
        if (
            str(auth.get("project_id")) != str(req_plain["project_id"])
            or str(auth.get("promotion_id")) != str(req_plain["promotion_id"])
            or str(auth.get("promotion_request_jcs_sha256")) != jcs_sha256(req_plain)
            or str(auth.get("governance_envelope_digest")) != jcs_sha256(env_plain)
            or str(auth.get("candidate_digest")) != str(req_plain["candidate_digest"])
            or str(auth.get("champion_digest")) != str(req_plain["champion_digest"])
            or str(auth.get("promotion_policy_digest")) != self._policy.digest
        ):
            raise PermissionError("promotion_authorization_binding_mismatch")

        # Stage non-escalation: Authorization cannot exceed GovernanceEnvelope's approved target_stage
        stage_rank = {"SHADOW_ISOLATED": 0, "CANARY_BOUNDED": 1, "PROMOTED_ACTIVE": 2}
        auth_stage = str(auth.get("target_stage", ""))
        env_stage = str(env_plain.get("target_stage", ""))
        if auth_stage not in stage_rank or env_stage not in stage_rank:
            raise PermissionError("invalid_promotion_target_stage")
        if stage_rank[auth_stage] > stage_rank[env_stage]:
            raise PermissionError(
                f"promotion_stage_escalation_forbidden: auth target_stage {auth_stage!r} exceeds evaluated {env_stage!r}"
            )

        # Pairwise disjointness across ALL 4 Promotion Gate roles (S5-SEC-04)
        roles = [
            str(env_plain["candidate_author_id"]).lower(),
            str(env_plain["promotion_evaluator_id"]).lower(),
            auth_id_agent.lower(),
            str(env_plain["post_switch_verifier_id"]).lower(),
        ]
        if len(set(roles)) != 4:
            raise PermissionError("self_approval_forbidden: all 4 promotion roles must be pairwise disjoint")
        return auth

    def execute_promotion(
        self,
        *,
        active_path: Path | str,
        candidate_artifact_path: Path | str,
        candidate_provenance: Mapping[str, Any],
        promotion_request: Mapping[str, Any],
        governance_envelope: Mapping[str, Any],
        promotion_authorization: Mapping[str, Any],
        post_switch_verify_fn: Callable[[Path, Mapping[str, Any]], Mapping[str, Any]],
        shadow_target_path: Path | str | None = None,
        _crash_hook_after_state: Callable[[str], None] | None = None,
        _crash_hook_after_replace_before_switched: Callable[[], None] | None = None,
        _crash_hook_mid_rollback: Callable[[], None] | None = None,
        _crash_hook_after_rollback_event: Callable[[], None] | None = None,
    ) -> W5S5PromotionExecutionResult:
        """Execute durable 6-state promotion switch (Section 7.3) under exclusive inter-process lock."""
        now_ts, now_dt = self._assert_local_trust()

        # 1. Verify all signed contracts & anti-escalation BEFORE acquiring lock or touching filesystem
        env = self._verify_governance_envelope(
            governance_envelope=governance_envelope,
            promotion_request=promotion_request,
            candidate_provenance=candidate_provenance,
        )
        auth = self._verify_promotion_authorization(
            promotion_authorization=promotion_authorization,
            promotion_request=promotion_request,
            governance_envelope=env,
            now_dt=now_dt,
        )

        req_plain = _unfreeze_for_json(promotion_request)
        project_id = str(req_plain["project_id"])
        promotion_id = str(req_plain["promotion_id"])
        change_domain = str(env["change_domain"])
        candidate_digest = str(req_plain["candidate_digest"])
        champion_digest = str(req_plain["champion_digest"])
        target_stage = str(auth["target_stage"])
        authorization_id = str(auth["authorization_id"])
        nonce = str(auth["nonce"])
        psv_id = str(env["post_switch_verifier_id"])

        if project_id not in self._policy.allowed_projects:
            raise PermissionError(f"project_not_allowed: {project_id!r}")
        if psv_id != self._receipt_signer_id:
            raise PermissionError("post_switch_verifier_id_mismatch_with_gate")

        # Require evaluation record in ledger to exist, be ELIGIBLE_FOR_PROMOTION, and match exact signed digests!
        ev_rec = self._ledger.get_evaluation(promotion_id)
        if ev_rec is None:
            raise PermissionError(
                f"unregistered_promotion_evaluation: promotion {promotion_id!r} not recorded in promotion ledger"
            )
        if ev_rec["outcome"] != "ELIGIBLE_FOR_PROMOTION":
            raise PermissionError(
                f"rejected_evaluation_cannot_promote: promotion {promotion_id!r} has outcome {ev_rec['outcome']!r}"
            )
        if (
            ev_rec["promotion_request_jcs_sha256"] != jcs_sha256(req_plain)
            or ev_rec["governance_envelope_digest"] != jcs_sha256(env)
        ):
            raise PermissionError(
                f"promotion_evaluation_digest_mismatch: ledger evaluation does not match signed request/envelope"
            )

        # Enforce Section 8.2 require_canary_stage routing rule (S5-26)
        if target_stage == "PROMOTED_ACTIVE" and self._policy.require_canary_stage:
            if not self._ledger.has_verified_stage(
                promotion_id=promotion_id,
                project_id=project_id,
                candidate_digest=candidate_digest,
                stage="CANARY_BOUNDED",
            ):
                raise PermissionError(
                    "canary_stage_required: PromotionPolicy.require_canary_stage=True forbids skipping CANARY_BOUNDED"
                )

        # Verify candidate artifact bytes on disk match signed candidate_digest
        cand_path = _verify_parent_chain_no_symlinks(Path(str(candidate_artifact_path)))
        if not cand_path.exists():
            raise PermissionError(f"candidate_artifact_missing: {str(cand_path)!r}")
        _capture_file_identity(cand_path, open_check=True)
        cand_bytes = cand_path.read_bytes()
        if hashlib.sha256(cand_bytes).hexdigest() != candidate_digest:
            raise PermissionError("candidate_artifact_digest_mismatch")

        act_path = _verify_parent_chain_no_symlinks(Path(str(active_path)))
        if not act_path.exists():
            raise PermissionError(f"active_artifact_missing: {str(act_path)!r}")
        _capture_file_identity(act_path, open_check=True)

        intent_id = (
            f"PINT-{jcs_sha256({'promotion_id': promotion_id, 'auth': authorization_id, 'stage': target_stage})[:16].upper()}"
        )
        lock_path = act_path.with_name(f"{act_path.name}.w5_promo.lock")

        with _InterProcessPromotionLock(lock_path, timeout_s=self._lock_timeout_s):
            # Re-verify live active artifact SHA-256 == champion_digest inside lock
            live_active_sha = _sha256_file(act_path)
            if live_active_sha != champion_digest:
                raise PermissionError(
                    f"active_champion_digest_mismatch: live {live_active_sha!r} != expected {champion_digest!r}"
                )

            # State 1: PREPARED (persisted in SQLite COMMIT)
            self._ledger.create_prepared_intent(
                promotion_intent_id=intent_id,
                promotion_id=promotion_id,
                project_id=project_id,
                authorization_id=authorization_id,
                nonce=nonce,
                change_domain=change_domain,
                target_stage=target_stage,
                active_path=str(act_path),
                candidate_digest=candidate_digest,
                champion_digest=champion_digest,
                post_switch_verifier_id=psv_id,
                created_at=now_ts,
                bundle_epoch=self._trust_bundle.trust_bundle_epoch,
                revocation_seq=self._trust_bundle.revocation_snapshot_seq,
            )
            if _crash_hook_after_state is not None:
                _crash_hook_after_state("PREPARED")

            # SHADOW_ISOLATED executes without touching active_path
            if target_stage == "SHADOW_ISOLATED":
                shadow_p = (
                    _verify_parent_chain_no_symlinks(Path(str(shadow_target_path)))
                    if shadow_target_path is not None
                    else self._backup_dir / f"{intent_id}.shadow.bin"
                )
                shadow_tmp = shadow_p.with_name(f"{shadow_p.name}.tmp")
                _write_bytes_durable_atomic(shadow_p, cand_bytes, temp_path=shadow_tmp)
                att = post_switch_verify_fn(
                    shadow_p,
                    {
                        "promotion_intent_id": intent_id,
                        "promotion_id": promotion_id,
                        "project_id": project_id,
                        "target_stage": target_stage,
                        "expected_candidate_digest": candidate_digest,
                    },
                )
                att_plain = verify_post_switch_verification_attestation(
                    attestation=att,
                    trust_bundle=self._trust_bundle,
                    expected_promotion_id=promotion_id,
                    expected_promotion_intent_id=intent_id,
                    expected_project_id=project_id,
                    expected_candidate_digest=candidate_digest,
                    expected_post_switch_verifier_id=psv_id,
                    require_production_crypto=self._require_production_crypto,
                )
                if att_plain["verdict"] != "VERIFIED":
                    self._ledger.finalize_intent_burned_aborted(
                        promotion_intent_id=intent_id,
                        finalized_at=self._tick_clock()[0],
                        reason="shadow_verification_failed",
                    )
                    raise PermissionError("shadow_verification_failed")
                fin_ts, _ = self._tick_clock()
                self._ledger.advance_intent_state(
                    promotion_intent_id=intent_id,
                    new_state="VERIFIED",
                    updated_at=fin_ts,
                    champion_backup_sha256=champion_digest,
                    post_switch_attestation=att_plain,
                )
                receipt = self._sign_receipt(
                    promotion_intent_id=intent_id,
                    promotion_id=promotion_id,
                    project_id=project_id,
                    authorization_id=authorization_id,
                    change_domain=change_domain,
                    target_stage=target_stage,
                    candidate_digest=candidate_digest,
                    champion_digest=champion_digest,
                    champion_backup_sha256=champion_digest,
                    post_switch_attestation_digest=jcs_sha256(att_plain),
                    finalized_at=fin_ts,
                )
                stored_rec = self._ledger.finalize_intent_promoted(
                    promotion_intent_id=intent_id,
                    final_outcome="SHADOW_ISOLATED",
                    receipt=receipt,
                    finalized_at=fin_ts,
                )
                return W5S5PromotionExecutionResult(
                    promotion_intent_id=intent_id,
                    promotion_id=promotion_id,
                    project_id=project_id,
                    target_stage=target_stage,
                    outcome="SHADOW_ISOLATED",
                    active_sha256=_sha256_file(act_path),
                    champion_backup_path=None,
                    champion_backup_sha256=champion_digest,
                    promotion_receipt=_deep_freeze(stored_rec),
                    rollback_info=None,
                )

            # State 2: BACKUP_DURABLE (immutable read-only champion backup + fsync + SHA-256 verify)
            backup_path = self._backup_dir / f"{intent_id}.{champion_digest[:16]}.champion.bak"
            backup_tmp = self._backup_dir / f"{intent_id}.champion.bak.tmp"
            champ_bytes = act_path.read_bytes()
            if hashlib.sha256(champ_bytes).hexdigest() != champion_digest:
                self._ledger.finalize_intent_burned_aborted(
                    promotion_intent_id=intent_id,
                    finalized_at=self._tick_clock()[0],
                    reason="champion_changed_before_backup",
                )
                raise PermissionError("active_champion_digest_mismatch")
            try:
                _write_bytes_durable_atomic(backup_path, champ_bytes, temp_path=backup_tmp)
                _set_file_readonly(backup_path)
                if _sha256_file(backup_path) != champion_digest:
                    raise RuntimeError("champion_backup_sha256_verification_failed")
            except Exception as exc:
                self._ledger.finalize_intent_burned_aborted(
                    promotion_intent_id=intent_id,
                    finalized_at=self._tick_clock()[0],
                    reason=f"backup_durable_failed:{type(exc).__name__}",
                )
                raise

            self._ledger.advance_intent_state(
                promotion_intent_id=intent_id,
                new_state="BACKUP_DURABLE",
                updated_at=self._tick_clock()[0],
                champion_backup_path=str(backup_path),
                champion_backup_sha256=champion_digest,
            )
            if _crash_hook_after_state is not None:
                _crash_hook_after_state("BACKUP_DURABLE")

            # State 3: SWITCH_INTENT (stage candidate tmp + fsync + SQLite COMMIT BEFORE os.replace!)
            cand_tmp = act_path.with_name(f"{act_path.name}.candidate.{intent_id}.tmp")
            with open(cand_tmp, "wb") as fh:
                fh.write(cand_bytes)
                fh.flush()
                os.fsync(fh.fileno())
            if _sha256_file(cand_tmp) != candidate_digest:
                raise RuntimeError("candidate_staging_sha256_mismatch")

            self._ledger.advance_intent_state(
                promotion_intent_id=intent_id,
                new_state="SWITCH_INTENT",
                updated_at=self._tick_clock()[0],
                champion_backup_path=str(backup_path),
                champion_backup_sha256=champion_digest,
                candidate_tmp_path=str(cand_tmp),
            )
            if _crash_hook_after_state is not None:
                _crash_hook_after_state("SWITCH_INTENT")

            # State 4: SWITCHED (platform-documented durable atomic replace + SQLite COMMIT)
            _durable_atomic_replace(cand_tmp, act_path)
            if _crash_hook_after_replace_before_switched is not None:
                _crash_hook_after_replace_before_switched()

            self._ledger.advance_intent_state(
                promotion_intent_id=intent_id,
                new_state="SWITCHED",
                updated_at=self._tick_clock()[0],
            )
            if _crash_hook_after_state is not None:
                _crash_hook_after_state("SWITCHED")

            # State 5: VERIFIED (independent post-switch verifier inspects live active_path!)
            verify_error: str | None = None
            att_plain: dict[str, Any] | None = None
            try:
                live_post_sha = _sha256_file(act_path)
                if live_post_sha != candidate_digest:
                    raise PermissionError("post_switch_live_sha_mismatch")
                att = post_switch_verify_fn(
                    act_path,
                    {
                        "promotion_intent_id": intent_id,
                        "promotion_id": promotion_id,
                        "project_id": project_id,
                        "target_stage": target_stage,
                        "expected_candidate_digest": candidate_digest,
                    },
                )
                att_plain = verify_post_switch_verification_attestation(
                    attestation=att,
                    trust_bundle=self._trust_bundle,
                    expected_promotion_id=promotion_id,
                    expected_promotion_intent_id=intent_id,
                    expected_project_id=project_id,
                    expected_candidate_digest=candidate_digest,
                    expected_post_switch_verifier_id=psv_id,
                    require_production_crypto=self._require_production_crypto,
                )
                if (
                    att_plain["verdict"] != "VERIFIED"
                    or att_plain["observed_active_sha256"] != candidate_digest
                    or att_plain["health_checks_passed"] is not True
                    or att_plain["conformance_checks_passed"] is not True
                ):
                    verify_error = "post_switch_verification_failed"
            except Exception as exc:
                verify_error = f"post_switch_verification_error:{type(exc).__name__}:{exc}"

            if verify_error is not None:
                # Automatic idempotent champion rollback (W5-C17, S5-29)!
                restored_sha = self._execute_idempotent_champion_rollback_file(
                    active_path=act_path,
                    champion_backup_path=backup_path,
                    expected_champion_sha256=champion_digest,
                    _crash_hook_mid_rollback=_crash_hook_mid_rollback,
                )
                rb_info = self._ledger.record_idempotent_rollback_and_finalize(
                    promotion_intent_id=intent_id,
                    rollback_outcome="ROLLED_BACK_POST_SWITCH",
                    rollback_reason="post_switch_verification_failed",
                    champion_digest=champion_digest,
                    candidate_digest=candidate_digest,
                    finalized_at=self._tick_clock()[0],
                    _simulate_crash_after_event_before_finalize=_crash_hook_after_rollback_event,
                )
                return W5S5PromotionExecutionResult(
                    promotion_intent_id=intent_id,
                    promotion_id=promotion_id,
                    project_id=project_id,
                    target_stage=target_stage,
                    outcome="ROLLED_BACK_POST_SWITCH",
                    active_sha256=restored_sha,
                    champion_backup_path=str(backup_path),
                    champion_backup_sha256=champion_digest,
                    promotion_receipt=None,
                    rollback_info=_deep_freeze(rb_info),
                )

            assert att_plain is not None
            self._ledger.advance_intent_state(
                promotion_intent_id=intent_id,
                new_state="VERIFIED",
                updated_at=self._tick_clock()[0],
                post_switch_attestation=att_plain,
            )
            if _crash_hook_after_state is not None:
                _crash_hook_after_state("VERIFIED")

            # State 6: FINALIZED (sign PromotionReceipt v1 + commit)
            fin_ts, _ = self._tick_clock()
            receipt = self._sign_receipt(
                promotion_intent_id=intent_id,
                promotion_id=promotion_id,
                project_id=project_id,
                authorization_id=authorization_id,
                change_domain=change_domain,
                target_stage=target_stage,
                candidate_digest=candidate_digest,
                champion_digest=champion_digest,
                champion_backup_sha256=champion_digest,
                post_switch_attestation_digest=jcs_sha256(att_plain),
                finalized_at=fin_ts,
            )
            stored_rec = self._ledger.finalize_intent_promoted(
                promotion_intent_id=intent_id,
                final_outcome=target_stage,
                receipt=receipt,
                finalized_at=fin_ts,
            )
            return W5S5PromotionExecutionResult(
                promotion_intent_id=intent_id,
                promotion_id=promotion_id,
                project_id=project_id,
                target_stage=target_stage,
                outcome=target_stage,
                active_sha256=_sha256_file(act_path),
                champion_backup_path=str(backup_path),
                champion_backup_sha256=champion_digest,
                promotion_receipt=_deep_freeze(stored_rec),
                rollback_info=None,
            )

    def revoke_promoted_artifact(
        self,
        *,
        promotion_revocation: Mapping[str, Any],
    ) -> W5S5PromotionExecutionResult:
        """Execute explicit signed `PromotionRevocation v1` atomically rolling back to verified champion (`S5-30`)."""
        now_ts, _ = self._assert_local_trust()
        if not isinstance(promotion_revocation, Mapping):
            raise PermissionError("invalid_promotion_revocation: must be a Mapping")
        rev = _unfreeze_for_json(promotion_revocation)
        expected_rev_keys = {
            "contract",
            "contract_version",
            "revocation_id",
            "project_id",
            "promotion_id",
            "promotion_intent_id",
            "expected_active_candidate_digest",
            "expected_champion_backup_sha256",
            "reason",
            "promotion_authorizer_id",
            "promotion_authorizer_key_id",
            "revoked_at",
            "signature_algorithm",
            "signature",
        }
        if set(rev.keys()) != expected_rev_keys:
            raise PermissionError("invalid_promotion_revocation: missing or extra fields")
        if rev.get("contract") != "factory.w5.promotion-revocation" or rev.get("contract_version") != 1:
            raise PermissionError("invalid_promotion_revocation: wrong contract or version")
        auth_id = validate_canonical_agent_id(rev.get("promotion_authorizer_id"), "promotion_authorizer_id")
        auth_kid = _validate_hex64(rev.get("promotion_authorizer_key_id"), "promotion_authorizer_key_id")
        pinned_pub = self._trust_bundle.resolve_promotion_authorizer_pubkey(
            promotion_authorizer_id=auth_id, key_id=auth_kid
        )
        _verify_jcs_signature(
            domain_tag=DOMAIN_PROMOTION_REVOCATION_V1,
            signed_obj=rev,
            expected_pubkey_hex=pinned_pub,
            require_production_crypto=self._require_production_crypto,
            error_prefix="promotion_revocation_signature_invalid",
        )

        intent_id = str(rev["promotion_intent_id"])
        intent = self._ledger.get_intent(intent_id)
        if intent is None:
            raise PermissionError(f"unknown_promotion_intent: {intent_id!r}")
        if (
            intent["promotion_id"] != str(rev["promotion_id"])
            or intent["project_id"] != str(rev["project_id"])
            or intent["candidate_digest"] != str(rev["expected_active_candidate_digest"])
            or intent["champion_backup_sha256"] != str(rev["expected_champion_backup_sha256"])
        ):
            raise PermissionError("promotion_revocation_binding_mismatch")
        if intent["state"] != "FINALIZED" or intent["final_outcome"] not in ("PROMOTED_ACTIVE", "CANARY_BOUNDED"):
            raise PermissionError(
                f"promotion_revocation_invalid_state: intent {intent_id!r} is {intent['state']!r}/{intent['final_outcome']!r}"
            )
        if not intent["champion_backup_path"]:
            raise PermissionError("champion_backup_path_missing")

        act_path = Path(intent["active_path"])
        backup_path = Path(intent["champion_backup_path"])
        lock_path = act_path.with_name(f"{act_path.name}.w5_promo.lock")

        with _InterProcessPromotionLock(lock_path, timeout_s=self._lock_timeout_s):
            restored_sha = self._execute_idempotent_champion_rollback_file(
                active_path=act_path,
                champion_backup_path=backup_path,
                expected_champion_sha256=str(intent["champion_backup_sha256"]),
            )
            rb_info = self._ledger.record_idempotent_rollback_and_finalize(
                promotion_intent_id=intent_id,
                rollback_outcome="ROLLED_BACK_REVOCATION",
                rollback_reason=f"explicit_revocation:{rev['revocation_id']}",
                champion_digest=str(intent["champion_digest"]),
                candidate_digest=str(intent["candidate_digest"]),
                finalized_at=now_ts,
                revocation=rev,
            )
            return W5S5PromotionExecutionResult(
                promotion_intent_id=intent_id,
                promotion_id=intent["promotion_id"],
                project_id=intent["project_id"],
                target_stage=intent["target_stage"],
                outcome="ROLLED_BACK_REVOCATION",
                active_sha256=restored_sha,
                champion_backup_path=str(backup_path),
                champion_backup_sha256=str(intent["champion_backup_sha256"]),
                promotion_receipt=None,
                rollback_info=_deep_freeze(rb_info),
            )

    def recover_inflight_promotions(
        self,
        *,
        rollback_reason_override: str | None = None,
        _crash_hook_mid_rollback: Callable[[], None] | None = None,
    ) -> W5S5PromotionRecoveryReport:
        """Deterministic Section 7.3 crash / `SIGKILL` recovery across all 6 intent states."""
        now_ts, _ = self._assert_local_trust()
        inflight = self._ledger.list_inflight_intents()
        if not inflight:
            return W5S5PromotionRecoveryReport(
                scanned_inflight=0,
                aborted_burned_ids=(),
                rolled_back_ids=(),
                finalized_promoted_ids=(),
                recovered_receipts=(),
            )

        aborted: list[str] = []
        rolled_back: list[str] = []
        finalized: list[str] = []
        receipts: list[Mapping[str, Any]] = []

        for intent in inflight:
            intent_id = intent["promotion_intent_id"]
            state = intent["state"]
            act_path = Path(intent["active_path"])
            champ_sha = str(intent["champion_digest"])
            cand_sha = str(intent["candidate_digest"])
            lock_path = act_path.with_name(f"{act_path.name}.w5_promo.lock")

            with _InterProcessPromotionLock(lock_path, timeout_s=self._lock_timeout_s):
                # Re-fetch inside lock in case another process finalized it
                fresh = self._ledger.get_intent(intent_id)
                if fresh is None or fresh["state"] == "FINALIZED":
                    continue
                state = fresh["state"]

                # Clean up any leftover candidate temp file safely
                if fresh["candidate_tmp_path"]:
                    try:
                        Path(fresh["candidate_tmp_path"]).unlink(missing_ok=True)
                    except OSError:
                        pass

                actual_sha = _sha256_file(act_path) if act_path.exists() else None

                if state in ("PREPARED", "BACKUP_DURABLE"):
                    if actual_sha != champ_sha:
                        raise PermissionError(
                            f"crash_recovery_active_corrupted_before_switch: {actual_sha!r} != {champ_sha!r}"
                        )
                    self._ledger.finalize_intent_burned_aborted(
                        promotion_intent_id=intent_id,
                        finalized_at=now_ts,
                        reason=f"crash_recovery_{state.lower()}",
                    )
                    aborted.append(intent_id)

                elif state == "SWITCH_INTENT":
                    if actual_sha == champ_sha:
                        # Crash happened BEFORE os.replace() -> swap never occurred!
                        self._ledger.finalize_intent_burned_aborted(
                            promotion_intent_id=intent_id,
                            finalized_at=now_ts,
                            reason="crash_recovery_switch_intent_before_swap",
                        )
                        aborted.append(intent_id)
                    else:
                        # Swap occurred (or file missing/corrupt) without post-switch verification -> rollback!
                        backup_path = Path(str(fresh["champion_backup_path"]))
                        self._execute_idempotent_champion_rollback_file(
                            active_path=act_path,
                            champion_backup_path=backup_path,
                            expected_champion_sha256=champ_sha,
                            _crash_hook_mid_rollback=_crash_hook_mid_rollback,
                        )
                        self._ledger.record_idempotent_rollback_and_finalize(
                            promotion_intent_id=intent_id,
                            rollback_outcome="ROLLED_BACK_CRASH_RECOVERY",
                            rollback_reason=rollback_reason_override or "crash_recovery_unverified_switch",
                            champion_digest=champ_sha,
                            candidate_digest=cand_sha,
                            finalized_at=now_ts,
                        )
                        rolled_back.append(intent_id)

                elif state == "SWITCHED":
                    # Candidate is active without post-switch attestation -> unconditional idempotent rollback!
                    backup_path = Path(str(fresh["champion_backup_path"]))
                    self._execute_idempotent_champion_rollback_file(
                        active_path=act_path,
                        champion_backup_path=backup_path,
                        expected_champion_sha256=champ_sha,
                        _crash_hook_mid_rollback=_crash_hook_mid_rollback,
                    )
                    self._ledger.record_idempotent_rollback_and_finalize(
                        promotion_intent_id=intent_id,
                        rollback_outcome="ROLLED_BACK_CRASH_RECOVERY",
                        rollback_reason=rollback_reason_override or "crash_recovery_unverified_switch",
                        champion_digest=champ_sha,
                        candidate_digest=cand_sha,
                        finalized_at=now_ts,
                    )
                    rolled_back.append(intent_id)

                elif state == "VERIFIED":
                    att_raw = fresh["post_switch_attestation"]
                    att_ok = False
                    att_plain: dict[str, Any] | None = None
                    if att_raw is not None and actual_sha == cand_sha:
                        try:
                            att_plain = verify_post_switch_verification_attestation(
                                attestation=att_raw,
                                trust_bundle=self._trust_bundle,
                                expected_promotion_id=fresh["promotion_id"],
                                expected_promotion_intent_id=intent_id,
                                expected_project_id=fresh["project_id"],
                                expected_candidate_digest=cand_sha,
                                expected_post_switch_verifier_id=fresh["post_switch_verifier_id"],
                                require_production_crypto=self._require_production_crypto,
                            )
                            att_ok = (
                                att_plain["verdict"] == "VERIFIED"
                                and att_plain["observed_active_sha256"] == cand_sha
                                and att_plain["health_checks_passed"] is True
                                and att_plain["conformance_checks_passed"] is True
                            )
                        except Exception:
                            att_ok = False

                    if att_ok and att_plain is not None:
                        receipt = self._sign_receipt(
                            promotion_intent_id=intent_id,
                            promotion_id=fresh["promotion_id"],
                            project_id=fresh["project_id"],
                            authorization_id=fresh["authorization_id"],
                            change_domain=fresh["change_domain"],
                            target_stage=fresh["target_stage"],
                            candidate_digest=cand_sha,
                            champion_digest=champ_sha,
                            champion_backup_sha256=str(fresh["champion_backup_sha256"] or champ_sha),
                            post_switch_attestation_digest=jcs_sha256(att_plain),
                            finalized_at=now_ts,
                        )
                        stored = self._ledger.finalize_intent_promoted(
                            promotion_intent_id=intent_id,
                            final_outcome=fresh["target_stage"],
                            receipt=receipt,
                            finalized_at=now_ts,
                        )
                        finalized.append(intent_id)
                        receipts.append(_deep_freeze(stored))
                    else:
                        backup_path = Path(str(fresh["champion_backup_path"]))
                        self._execute_idempotent_champion_rollback_file(
                            active_path=act_path,
                            champion_backup_path=backup_path,
                            expected_champion_sha256=champ_sha,
                            _crash_hook_mid_rollback=_crash_hook_mid_rollback,
                        )
                        self._ledger.record_idempotent_rollback_and_finalize(
                            promotion_intent_id=intent_id,
                            rollback_outcome="ROLLED_BACK_CRASH_RECOVERY",
                            rollback_reason=rollback_reason_override or "crash_recovery_verified_active_mismatch",
                            champion_digest=champ_sha,
                            candidate_digest=cand_sha,
                            finalized_at=now_ts,
                        )
                        rolled_back.append(intent_id)

        return W5S5PromotionRecoveryReport(
            scanned_inflight=len(inflight),
            aborted_burned_ids=tuple(aborted),
            rolled_back_ids=tuple(rolled_back),
            finalized_promoted_ids=tuple(finalized),
            recovered_receipts=tuple(receipts),
        )


# ---------------------------------------------------------------------------
# 7. Live Isolated Section 9.2 Conformance Matrix Harness (S5-24..S5-30)
# ---------------------------------------------------------------------------

ALL_7_S5C_CRITERIA: frozenset[str] = frozenset(f"S5-{i:02d}" for i in range(24, 31))


@dataclass(frozen=True)
class W5S5CConformanceRecord:
    criterion_id: str
    attack_scenario: str
    expected_invariant: str
    observed_outcome: str
    evidence_artifact: str
    evidence_sha256: str
    platform: str
    passed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "criterion_id": self.criterion_id,
            "attack_scenario": self.attack_scenario,
            "expected_invariant": self.expected_invariant,
            "observed_outcome": self.observed_outcome,
            "evidence_artifact": self.evidence_artifact,
            "evidence_sha256": self.evidence_sha256,
            "platform": self.platform,
            "passed": self.passed,
        }


def build_default_s5c_criterion_specs(platform_name: str | None = None) -> tuple[dict[str, str], ...]:
    """Return canonical 1-to-1 Section 9.2 mapping for W5-S5-C criteria `S5-24`–`S5-30` (7 unique nodes)."""
    _ = platform_name
    base = "tests/test_w5_s5c_promotion_gate.py::TestW5S5CPromotionGateConformance."
    return (
        {
            "criterion_id": "S5-24",
            "attack_scenario": "Valid staged promotion (SHADOW_ISOLATED -> [CANARY_BOUNDED ->] PROMOTED_ACTIVE) with signed provenance, PromotionRequest v1, GovernanceEnvelope v1, Authorization v1, Attestation v1 & Receipt v1",
            "expected_invariant": "S5-SEC-09,S5-SEC-12",
            "evidence_artifact": base + "test_s5_24_valid_staged_promotion_canary_and_active_with_receipt",
        },
        {
            "criterion_id": "S5-25",
            "attack_scenario": "Self-approval in Promotion Gate (Candidate Author approves own promotion, Evaluator authorizes own promotion, or unpinned Candidate Author)",
            "expected_invariant": "S5-SEC-04,S5-SEC-09",
            "evidence_artifact": base + "test_s5_25_rejects_self_approval_and_unpinned_candidate_author",
        },
        {
            "criterion_id": "S5-26",
            "attack_scenario": "Triggering Promotion Gate using T11 PublicationReceipt/PublicationAuthorization or S4 VerificationAttestation, or skipping required CANARY_BOUNDED stage",
            "expected_invariant": "S5-SEC-05,S5-SEC-09",
            "evidence_artifact": base + "test_s5_26_rejects_publication_s4_artifacts_and_canary_skip",
        },
        {
            "criterion_id": "S5-27",
            "attack_scenario": "Automated self-escalation targeting access_and_permissions, W5S5TrustBundle, PromotionPolicy, or safety thresholds + ledger OS isolation",
            "expected_invariant": "S5-SEC-09",
            "evidence_artifact": base + "test_s5_27_rejects_access_and_permissions_self_escalation_and_ledger_tamper",
        },
        {
            "criterion_id": "S5-28",
            "attack_scenario": "Candidate regression across domain types (protected-domain drop, Brier regression, negative control, OOD, safety bypass) emits ZERO PromotionRequest v1",
            "expected_invariant": "S5-SEC-09,S5-SEC-10",
            "evidence_artifact": base + "test_s5_28_rejects_regressions_and_emits_zero_promotion_request",
        },
        {
            "criterion_id": "S5-29",
            "attack_scenario": "Post-switch failure AND real OS SIGKILL/kill at SWITCH_INTENT, SWITCHED, VERIFIED, mid-rollback, and post-rollback-event-before-finalize + recover_inflight_promotions()",
            "expected_invariant": "S5-SEC-08,S5-SEC-11",
            "evidence_artifact": base + "test_s5_29_post_switch_failure_and_real_os_kill_six_state_recovery",
        },
        {
            "criterion_id": "S5-30",
            "attack_scenario": "Explicit signed PromotionRevocation v1 rollback + real multiprocess lock race & stale-lock recovery (never deleting live PID lock)",
            "expected_invariant": "S5-SEC-08,S5-SEC-12",
            "evidence_artifact": base + "test_s5_30_explicit_revocation_and_multiprocess_lock_recovery",
        },
    )


def execute_w5_s5c_conformance_matrix(
    *,
    repo_root: Path | str,
    generated_at: str | None = None,
    git_revision: str | None = None,
    platform: str | None = None,
    criterion_specs: tuple[Mapping[str, str], ...] | list[Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    """Execute Section 9.2 `S5-24`–`S5-30` criteria live from committed Git `HEAD` blobs in 7 isolated `python -B` subprocesses."""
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

    canonical_specs = build_default_s5c_criterion_specs(plat)
    canonical_map = {s["criterion_id"]: s["evidence_artifact"] for s in canonical_specs}

    if criterion_specs is not None:
        supplied_map: dict[str, str] = {}
        for s in criterion_specs:
            cid = str(s.get("criterion_id", ""))
            art = str(s.get("evidence_artifact", ""))
            if cid in supplied_map:
                raise ValueError(f"duplicate criterion_id in criterion_specs: {cid!r}")
            supplied_map[cid] = art
        if set(supplied_map.keys()) != ALL_7_S5C_CRITERIA:
            missing = sorted(ALL_7_S5C_CRITERIA - set(supplied_map.keys()))
            extra = sorted(set(supplied_map.keys()) - ALL_7_S5C_CRITERIA)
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
    records: list[W5S5CConformanceRecord] = []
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
            W5S5CConformanceRecord(
                criterion_id=str(spec["criterion_id"]),
                attack_scenario=str(spec["attack_scenario"]),
                expected_invariant=str(spec["expected_invariant"]),
                observed_outcome=outcome,
                evidence_artifact=art,
                evidence_sha256=file_sha,
                platform=plat,
                passed=ok,
            )
        )

    post_head = verify_git_worktree_clean(root)
    if post_head != rev:
        raise ValueError(f"git_head_changed_during_execution: started at {rev}, finished at {post_head}")

    serialized = sorted((r.to_dict() for r in records), key=lambda r: r["criterion_id"])
    passed_count = sum(1 for r in serialized if r["passed"])
    durability_scope = (
        "windows_movefile_write_through_and_file_fsync_only_not_power_loss_certified"
        if plat == "windows"
        else "posix_file_and_dir_fsync_ci_same_host_not_hardware_power_loss_certified"
    )
    body: dict[str, Any] = {
        "contract": "factory.w5.s5c-conformance-report",
        "contract_version": 1,
        "generated_at": ts,
        "git_revision": rev,
        "platform": plat,
        "trust_tier": "ci_same_host_supervisor",
        "durability_scope": durability_scope,
        "total_criteria": len(serialized),
        "unique_test_nodes": len(node_cache),
        "passed_criteria": passed_count,
        "failed_criteria": len(serialized) - passed_count,
        "evidence_verified": True,
        "live_execution_verified": True,
        "all_passed": passed_count == 7 and len(serialized) == 7 and len(node_cache) == 7,
        "external_anti_rollback": False,
        "records": serialized,
    }
    report = dict(body)
    report["report_digest"] = jcs_sha256(body)
    return report


__all__ = [
    "ALL_7_S5C_CRITERIA",
    "ALLOWED_PROMOTION_CHANGE_DOMAINS",
    "DOMAIN_CANDIDATE_ARTIFACT_PROVENANCE_V1",
    "DOMAIN_POST_SWITCH_VERIFICATION_ATTESTATION_V1",
    "DOMAIN_PROMOTION_AUTHORIZATION_V1",
    "DOMAIN_PROMOTION_GOVERNANCE_ENVELOPE_V1",
    "DOMAIN_PROMOTION_RECEIPT_V1",
    "DOMAIN_PROMOTION_REVOCATION_V1",
    "FORBIDDEN_PROMOTION_CHANGE_DOMAIN",
    "PromotionEvaluationResult",
    "PromotionEvaluator",
    "PromotionPolicy",
    "SIX_PROMOTION_INTENT_STATES",
    "VALID_BRIER_MODES",
    "VALID_PROMOTION_STAGES",
    "W5S5CConformanceRecord",
    "W5S5PromotionExecutionResult",
    "W5S5PromotionGate",
    "W5S5PromotionLedgerStore",
    "W5S5PromotionRecoveryReport",
    "build_default_s5c_criterion_specs",
    "compute_rollback_idempotency_key",
    "execute_w5_s5c_conformance_matrix",
    "sign_candidate_artifact_provenance",
    "sign_post_switch_verification_attestation",
    "sign_promotion_authorization",
    "sign_promotion_revocation",
    "verify_candidate_artifact_provenance",
    "verify_post_switch_verification_attestation",
    "verify_promotion_receipt",
]
