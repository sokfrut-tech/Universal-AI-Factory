"""W5-S5-A: T10 Knowledge Proposal Engine, Root-Authenticated W5S5TrustBundle & Isolated W5S5PublicationStagingStore.

Implements Stage A of frozen `docs/W5_S5_CONTROLLED_PUBLICATION_AND_SELF_IMPROVEMENT_SPEC_2026-12-30.md`
(acceptance criteria `S5-01`–`S5-10`):
1. **Root-Authenticated, Recursively Deep-Frozen `W5S5TrustBundle` (`S5-01`, `S5-02`, `S5-03`):**
   - Composes frozen `W5S4TrustBundle` (zero edits to `w5_independent_critic.py`) with all seven S5 role key maps:
     `proposal_author`, `publication_authorizer`, `bridge_executor`, `candidate_author`,
     `promotion_evaluator`, `promotion_authorizer`, `post_switch_verifier`.
   - Enforces full pairwise cross-role canonical ASCII agent-ID disjointness (case-insensitive) and Ed25519
     public-key disjointness across ALL 13 roles (Trust Root + S3 + S4 + S5), intra-role pubkey uniqueness,
     monotonic `trust_bundle_epoch` / `revocation_snapshot_seq`, revocation sets, Trust-Root-pinned
     `upkb_ddl_manifest_jcs_sha256`, and Ed25519 root signature (`factory.w5.s5-trust-bundle.v1`).
2. **Immutable `ProposalPolicy` & Exclusive Trusted Clock (`S5-04`):**
   - Fail-closed `PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE` guard on `isolated_privileged_service` / `external_anti_rollback=True`.
   - Bounded skew caps (`max_cross_domain_clock_skew_s <= 5.0`, `max_future_skew_s <= 300.0`).
   - ZERO caller-supplied `reference_time`, `trusted_clock_dt`, or per-call skew overrides on any public `T10` API.
3. **`KnowledgeProposalEngine` & `ProposalEnvelopeVerifier` (`S5-05`, `S5-07`, `S5-08`, `S5-09`):**
   - Independently re-verifies upstream S4 `VERIFIED_PROPOSAL` via `VerificationDecisionVerifier` using exclusive
     internal clock; rejects `EXECUTED`, `CRITIC_REVIEWED`, `REJECTED`, `CHALLENGE`, `ABSTAIN`, `REFUSED`.
   - Emits schema-validated frozen `KnowledgeWriteProposal v1 (proposal_only=true)` paired with Ed25519-signed
     `KnowledgeProposalEnvelope v1` (`factory.w5.knowledge-proposal-envelope.v1`, `state_committed=False`,
     `authoritative_upkb_written=False`).
   - Enforces `W5-C13` project isolation, `W5-C15` epistemic non-escalation (`inferred` hypothesis cannot escalate
     to `fact`), strict 1-to-1 `source_lineage` binding to `EvidenceBundle.sources[]`, immutable versioning
     (`proposal_version` + `supersedes_proposal_id`), and exact `state_transitions.json` `T10` idempotency key.
4. **Isolated Non-Authoritative `W5S5PublicationStagingStore` (`S5-06`, `S5-08`, `S5-09`, `S5-10`):**
   - Inherits 100% of `W5S4ReviewLedgerStore` OS-level security (rejects authoritative UPKB `0001–0006` & World
     Intelligence DBs with 0 bytes modified, rejects symlinks/NTFS junctions/`-wal`/`-shm` sidecars, Linux
     `/proc/self/fd` opened-FD inode check preserving POSIX `fcntl` locks, Windows non-`FILE_SHARE_DELETE`
     handle pin, strict versioned table & trigger DDL verification via `canonicalize_sqlite_ddl_v1` before WAL/DDL).

Strict W5-S5-A boundaries preserved:
- ZERO `T11` authoritative UPKB publication, ZERO `S5-C` promotion execution.
- ZERO edits to frozen `W5-S0` schemas, `state_transitions.json`, `W5-S1`–`W5-S4`, authoritative UPKB SQL Core
  (`0001–0006`), `WorldKnowledgeStore`, or `PipelineConfig.evidence_mode="v1"` default.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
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
)
from .w5_execution_supervisor import (
    _GIT_SHA40_RE,
    _export_git_head_tar_bytes,
    _run_unittest_node_live,
    verify_evidence_artifact,
    verify_git_worktree_clean,
)
from .w5_independent_critic import (
    W5S4TrustBundle,
    _ED25519_SIG_LOWER_RE,
    _GIT_SHA40_LOWER_RE,
    _MAX_ALLOWED_CROSS_DOMAIN_SKEW_S,
    _MAX_ALLOWED_FUTURE_SKEW_S,
    _SHA256_LOWER_RE,
    _VALID_TRUST_TIERS,
    _deep_freeze,
    _freeze_root_key_map,
    _freeze_s4_role_key_map,
    _unfreeze_for_json,
    _utc_now_iso,
    _validate_positive_int,
    derive_key_id,
    validate_canonical_agent_id,
)
from .w5_verification_gate import (
    VerificationDecisionVerifier,
    VerificationGatePolicy,
    VerifiedVerificationDecisionResult,
    _AUTHORITATIVE_UPKB_TABLES,
    _IS_WINDOWS,
    _W5_S4_LEDGER_TABLES,
    _capture_file_identity,
    _linux_snapshot_regular_fds,
    _posix_create_or_verify_regular_file,
    _verify_parent_chain_no_symlinks,
    _verify_sqlite_sidecars_no_symlinks,
    _win_create_or_verify_regular_file,
)

if _IS_WINDOWS:
    import ctypes
    from .w5_verification_gate import (
        _WIN_BY_HANDLE_FILE_INFO_EXACT,
        _WIN_FILE_ATTRIBUTE_DIRECTORY,
        _WIN_FILE_ATTRIBUTE_REPARSE_POINT,
        _WIN_FILE_FLAG_OPEN_REPARSE_POINT,
        _WIN_INVALID_HANDLE_VALUE,
        _WIN_OPEN_EXISTING,
        _kernel32,
    )


def _win_pin_file_no_delete(path: Path) -> tuple[Any, tuple[int, int, int]]:
    """Open a Windows file handle with `FILE_READ_DATA | FILE_READ_ATTRIBUTES` and WITHOUT `FILE_SHARE_DELETE`.

    Requesting `FILE_READ_DATA` (0x0001) ensures the NTFS kernel actively enforces `dwShareMode`
    (`FILE_SHARE_READ | FILE_SHARE_WRITE`, excluding `FILE_SHARE_DELETE`), physically blocking any
    `os.replace`, `MoveFileExW`, or `DeleteFileW` A->B->A swap while `sqlite3.connect()` runs.
    """
    _WIN_FILE_READ_DATA_AND_ATTRS = 0x0001 | 0x0080
    _WIN_FILE_SHARE_RW_NO_DELETE = 0x00000001 | 0x00000002
    handle = _kernel32.CreateFileW(
        str(path),
        _WIN_FILE_READ_DATA_AND_ATTRS,
        _WIN_FILE_SHARE_RW_NO_DELETE,
        None,
        _WIN_OPEN_EXISTING,
        _WIN_FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if handle == _WIN_INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        raise PermissionError(
            f"windows_pin_handle_failed: cannot pin {str(path)!r} without FILE_SHARE_DELETE (winerr={err})"
        )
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

# ---------------------------------------------------------------------------
# 1. Constants, Domain Separation Tags & Lexer-Based SQL Canonicalizer (v1)
# ---------------------------------------------------------------------------

DOMAIN_S5_TRUST_BUNDLE_V1 = b"factory.w5.s5-trust-bundle.v1"
DOMAIN_KNOWLEDGE_PROPOSAL_ENVELOPE_V1 = b"factory.w5.knowledge-proposal-envelope.v1"

UPKB_DDL_MANIFEST_V0006_JCS_SHA256 = "262927319845890cde908893f01c475724861742fada3b5acde479e116abc5b4"

_PROPOSAL_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9._:-]{1,119}$")

VALID_OPERATION_KINDS: frozenset[str] = frozenset(
    {"ASSERT_NEW", "SUPERSEDE_REVISION", "COMPENSATE_RETRACT"}
)
VALID_RISK_TIERS: frozenset[str] = frozenset({"low", "medium", "high"})
VALID_WORLD_LAYERS: frozenset[str] = frozenset(
    {
        "physical",
        "chemical",
        "biological",
        "cognitive",
        "social",
        "technological",
        "ecological",
        "abstract",
    }
)
EPISTEMIC_STATUS_TO_CATEGORY: Mapping[str, str] = MappingProxyType(
    {
        "observed": "fact",
        "derived": "fact",
        "inferred": "hypothesis",
        "disputed": "hypothesis",
        "predicted": "prediction",
        "counterfactual": "prediction",
        "normative": "normative_rule",
        "retracted": "retracted",
    }
)
VALID_TARGET_STATUSES: frozenset[str] = frozenset(EPISTEMIC_STATUS_TO_CATEGORY.keys())
VALID_EMPIRICAL_BASES: frozenset[str] = frozenset(
    {"observed", "derived", "inferred", "disputed", "predicted", "counterfactual", "normative", "retracted", "none"}
)
_EMPIRICAL_FACT_BASES: frozenset[str] = frozenset({"observed", "derived"})

VALID_PROPOSAL_LIFECYCLE_STATUSES: frozenset[str] = frozenset(
    {"PROPOSAL_READY", "PROPOSAL_SUPERSEDED", "PROPOSAL_EXPIRED", "PROPOSAL_REVOKED"}
)
_CLOSED_PROPOSAL_STATUSES: frozenset[str] = frozenset(
    {"PROPOSAL_SUPERSEDED", "PROPOSAL_EXPIRED", "PROPOSAL_REVOKED"}
)

_ASSERTION_CANDIDATE_KEYS: frozenset[str] = frozenset(
    {
        "subject",
        "predicate",
        "object_value",
        "layer",
        "version",
        "confidence",
        "uncertainty",
        "valid_time",
        "observed_time",
        "supersedes_assertion_id",
    }
)
_ASSERTION_CANDIDATE_REQUIRED_KEYS: frozenset[str] = frozenset(
    {
        "subject",
        "predicate",
        "object_value",
        "layer",
        "version",
        "confidence",
        "uncertainty",
        "valid_time",
        "observed_time",
    }
)
_IMPACT_SCOPE_KEYS: frozenset[str] = frozenset(
    {"project_id", "layer", "subject", "predicate", "affects_downstream_rules"}
)
_PROPOSAL_ENVELOPE_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "contract_version",
        "envelope_id",
        "proposal_id",
        "proposal_jcs_sha256",
        "proposal_canonical_sha256",
        "proposal_version",
        "supersedes_proposal_id",
        "operation_kind",
        "expected_active_version",
        "expected_active_assertion_id",
        "reason",
        "risk_tier",
        "impact_scope",
        "required_approval_policy_digest",
        "proposal_policy_digest",
        "project_id",
        "research_task_id",
        "research_task_digest",
        "hypothesis_id",
        "hypothesis_set_digest",
        "evidence_bundle_id",
        "evidence_bundle_digest",
        "evidence_bundle_provenance_digest",
        "source_actor_provenance_digest",
        "experiment_spec_digest",
        "allowlisted_tool_id",
        "execution_id",
        "execution_receipt_digest",
        "provenance_receipt_sha256",
        "critic_report_id",
        "critic_report_jcs_sha256",
        "critic_review_envelope_digest",
        "attestation_id",
        "attestation_jcs_sha256",
        "verification_decision_envelope_digest",
        "evidence_digest",
        "empirical_epistemic_basis",
        "created_at",
        "expires_at",
        "max_age_seconds",
        "idempotency_key",
        "proposal_author_id",
        "proposal_author_key_id",
        "trust_bundle_version",
        "trust_bundle_epoch",
        "revocation_snapshot_seq",
        "trust_tier",
        "external_anti_rollback",
        "proposed_transition",
        "state_committed",
        "authoritative_upkb_written",
        "signature_algorithm",
        "signature",
    }
)

_FORBIDDEN_STAGING_TABLES: frozenset[str] = (
    _AUTHORITATIVE_UPKB_TABLES
    | (_W5_S4_LEDGER_TABLES - {"sqlite_sequence"})
    | frozenset({"sessions", "repositories", "project_repositories", "legacy_records", "access_audit_log"})
)


def canonicalize_sqlite_ddl_v1(sql: str) -> str:
    """Deterministic single-pass lexer SQLite DDL canonicalizer (spec Section 6.3.1).

    - Preserves single-quoted literals ('...' with '' escapes) and quoted identifiers
      ("..." with "" escapes, `...` with `` escapes, [...]) byte-for-byte verbatim.
    - Strips `--` line comments and `/* ... */` block comments outside literals/identifiers,
      replacing each comment with a single ASCII space (0x20) separator.
    - Collapses ASCII whitespace runs outside literals/identifiers to a single 0x20 space.
    - Preserves exact keyword/identifier case; strips outer whitespace and optional single trailing ';'.
    - Fails closed with ValueError on unterminated literals, quoted identifiers, or block comments.
    """
    if not isinstance(sql, str):
        raise ValueError("canonicalize_sqlite_ddl_v1 requires a str")
    out: list[str] = []
    i = 0
    n = len(sql)
    in_space = False

    def emit_space() -> None:
        nonlocal in_space
        if out and not in_space:
            out.append(" ")
            in_space = True

    while i < n:
        ch = sql[i]
        if ch in ("'", '"', "`"):
            quote = ch
            start = i
            i += 1
            while i < n:
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            else:
                raise ValueError(f"unterminated SQL {quote}-quoted token")
            out.append(sql[start:i])
            in_space = False
            continue
        if ch == "[":
            start = i
            end = sql.find("]", i + 1)
            if end == -1:
                raise ValueError("unterminated SQL bracket identifier")
            i = end + 1
            out.append(sql[start:i])
            in_space = False
            continue
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            emit_space()
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                raise ValueError("unterminated SQL block comment")
            i = end + 2
            emit_space()
            continue
        if ch in " \t\r\n\f\v":
            emit_space()
            i += 1
            continue
        out.append(ch)
        in_space = False
        i += 1

    res = "".join(out).strip()
    if res.endswith(";"):
        res = res[:-1].rstrip()
    return res


def compute_w5_t10_idempotency_key(*, research_task_id: str, proposal_canonical_sha256: str) -> str:
    """Compute normative `state_transitions.json` T10 idempotency key: sha256(task_id|PROPOSAL_READY|proposal_digest)."""
    task_id = _validate_nonempty_trimmed(research_task_id, "research_task_id")
    prop_sha = _validate_lower_hex(proposal_canonical_sha256, _SHA256_LOWER_RE, "proposal_canonical_sha256")
    return hashlib.sha256(f"{task_id}|PROPOSAL_READY|{prop_sha}".encode("utf-8")).hexdigest()


def compute_w5_t11_idempotency_key(*, research_task_id: str, proposal_id: str) -> str:
    """Compute normative `state_transitions.json` T11 idempotency key: sha256(task_id|PUBLISHED|proposal_id)."""
    task_id = _validate_nonempty_trimmed(research_task_id, "research_task_id")
    pid = _validate_nonempty_trimmed(proposal_id, "proposal_id")
    if not _PROPOSAL_ID_RE.fullmatch(pid):
        raise ValueError(f"invalid proposal_id: {proposal_id!r}")
    return hashlib.sha256(f"{task_id}|PUBLISHED|{pid}".encode("utf-8")).hexdigest()


def _require_non_empty_role_map(raw: Any, label: str) -> Mapping[str, Mapping[str, str]]:
    frozen = _freeze_s4_role_key_map(raw, label)
    if not frozen:
        raise ValueError(f"{label} must be non-empty")
    return frozen


# ---------------------------------------------------------------------------
# 2. Root-Authenticated, Recursively Deep-Frozen W5S5TrustBundle (S5-01..03)
# ---------------------------------------------------------------------------


def _build_unsigned_s5_trust_bundle_doc(
    *,
    s4_bundle_digest: str,
    trust_bundle_version: str,
    trust_bundle_epoch: int,
    issued_at: str,
    expires_at: str,
    max_age_seconds: float,
    revocation_snapshot_version: str,
    revocation_snapshot_seq: int,
    revocation_snapshot_observed_at: str,
    pinned_proposal_author_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_publication_authorizer_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_bridge_executor_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_candidate_author_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_promotion_evaluator_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_promotion_authorizer_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_post_switch_verifier_pubkeys: Mapping[str, Mapping[str, str]],
    revoked_s5_key_ids: frozenset[str],
    revoked_s5_pubkeys: frozenset[str],
    revoked_proposal_ids: frozenset[str],
    revoked_publication_auth_ids: frozenset[str],
    revoked_promotion_ids: frozenset[str],
    upkb_ddl_manifest_jcs_sha256: str,
    trust_root_id: str,
    trust_root_key_id: str,
) -> dict[str, Any]:
    return {
        "contract": "factory.w5.s5-trust-bundle",
        "contract_version": 1,
        "s4_trust_bundle_digest": s4_bundle_digest,
        "trust_bundle_version": trust_bundle_version,
        "trust_bundle_epoch": trust_bundle_epoch,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "max_age_seconds": max_age_seconds,
        "revocation_snapshot_version": revocation_snapshot_version,
        "revocation_snapshot_seq": revocation_snapshot_seq,
        "revocation_snapshot_observed_at": revocation_snapshot_observed_at,
        "pinned_proposal_author_pubkeys": {a: dict(km) for a, km in pinned_proposal_author_pubkeys.items()},
        "pinned_publication_authorizer_pubkeys": {
            a: dict(km) for a, km in pinned_publication_authorizer_pubkeys.items()
        },
        "pinned_bridge_executor_pubkeys": {a: dict(km) for a, km in pinned_bridge_executor_pubkeys.items()},
        "pinned_candidate_author_pubkeys": {a: dict(km) for a, km in pinned_candidate_author_pubkeys.items()},
        "pinned_promotion_evaluator_pubkeys": {
            a: dict(km) for a, km in pinned_promotion_evaluator_pubkeys.items()
        },
        "pinned_promotion_authorizer_pubkeys": {
            a: dict(km) for a, km in pinned_promotion_authorizer_pubkeys.items()
        },
        "pinned_post_switch_verifier_pubkeys": {
            a: dict(km) for a, km in pinned_post_switch_verifier_pubkeys.items()
        },
        "revoked_s5_key_ids": sorted(revoked_s5_key_ids),
        "revoked_s5_pubkeys": sorted(revoked_s5_pubkeys),
        "revoked_proposal_ids": sorted(revoked_proposal_ids),
        "revoked_publication_auth_ids": sorted(revoked_publication_auth_ids),
        "revoked_promotion_ids": sorted(revoked_promotion_ids),
        "upkb_ddl_manifest_jcs_sha256": upkb_ddl_manifest_jcs_sha256,
        "trust_root_id": trust_root_id,
        "trust_root_key_id": trust_root_key_id,
        "signature_algorithm": "Ed25519",
    }


def sign_w5_s5_trust_bundle(
    *,
    s4_trust_bundle: W5S4TrustBundle,
    trust_bundle_version: str,
    trust_bundle_epoch: int,
    issued_at: str,
    expires_at: str,
    max_age_seconds: float,
    revocation_snapshot_version: str,
    revocation_snapshot_seq: int,
    revocation_snapshot_observed_at: str,
    pinned_proposal_author_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_publication_authorizer_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_bridge_executor_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_candidate_author_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_promotion_evaluator_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_promotion_authorizer_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_post_switch_verifier_pubkeys: Mapping[str, Mapping[str, str]],
    trust_root_id: str,
    trust_root_private_key_seed_hex: str,
    revoked_s5_key_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
    revoked_s5_pubkeys: frozenset[str] | tuple[str, ...] | list[str] = (),
    revoked_proposal_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
    revoked_publication_auth_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
    revoked_promotion_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
    upkb_ddl_manifest_jcs_sha256: str = UPKB_DDL_MANIFEST_V0006_JCS_SHA256,
    require_production_crypto: bool = False,
) -> tuple[W5S5TrustBundle, Mapping[str, Mapping[str, str]]]:
    """Build and root-sign an immutable `W5S5TrustBundle`, returning `(bundle, pinned_trust_root_pubkeys)`."""
    if not isinstance(s4_trust_bundle, W5S4TrustBundle):
        raise TypeError("s4_trust_bundle must be a W5S4TrustBundle instance")
    root_id = validate_canonical_agent_id(trust_root_id, "trust_root_id", forbid_placeholders=True)
    seed_hex = _validate_lower_hex(trust_root_private_key_seed_hex, _SHA256_LOWER_RE, "trust_root_private_key_seed_hex")
    root_pub = _ed25519_public_key_from_seed(bytes.fromhex(seed_hex)).hex()
    root_kid = derive_key_id(root_pub)
    pinned_roots = MappingProxyType({root_id: MappingProxyType({root_kid: root_pub})})

    frozen_prop_authors = _require_non_empty_role_map(pinned_proposal_author_pubkeys, "pinned_proposal_author_pubkeys")
    frozen_pub_auths = _require_non_empty_role_map(
        pinned_publication_authorizer_pubkeys, "pinned_publication_authorizer_pubkeys"
    )
    frozen_bridge_execs = _require_non_empty_role_map(pinned_bridge_executor_pubkeys, "pinned_bridge_executor_pubkeys")
    frozen_cand_authors = _require_non_empty_role_map(
        pinned_candidate_author_pubkeys, "pinned_candidate_author_pubkeys"
    )
    frozen_promo_evals = _require_non_empty_role_map(
        pinned_promotion_evaluator_pubkeys, "pinned_promotion_evaluator_pubkeys"
    )
    frozen_promo_auths = _require_non_empty_role_map(
        pinned_promotion_authorizer_pubkeys, "pinned_promotion_authorizer_pubkeys"
    )
    frozen_post_switch = _require_non_empty_role_map(
        pinned_post_switch_verifier_pubkeys, "pinned_post_switch_verifier_pubkeys"
    )

    ver = _validate_nonempty_trimmed(trust_bundle_version, "trust_bundle_version")
    ep = _validate_positive_int(trust_bundle_epoch, "trust_bundle_epoch")
    rev_ver = _validate_nonempty_trimmed(revocation_snapshot_version, "revocation_snapshot_version")
    rev_seq = _validate_positive_int(revocation_snapshot_seq, "revocation_snapshot_seq")
    max_age = _validate_finite_num(max_age_seconds, "max_age_seconds")
    _parse_iso_utc(issued_at, "issued_at")
    _parse_iso_utc(expires_at, "expires_at")
    _parse_iso_utc(revocation_snapshot_observed_at, "revocation_snapshot_observed_at")
    ddl_manifest_sha = _validate_lower_hex(
        upkb_ddl_manifest_jcs_sha256, _SHA256_LOWER_RE, "upkb_ddl_manifest_jcs_sha256"
    )

    unsigned = _build_unsigned_s5_trust_bundle_doc(
        s4_bundle_digest=s4_trust_bundle.bundle_digest,
        trust_bundle_version=ver,
        trust_bundle_epoch=ep,
        issued_at=issued_at.strip(),
        expires_at=expires_at.strip(),
        max_age_seconds=max_age,
        revocation_snapshot_version=rev_ver,
        revocation_snapshot_seq=rev_seq,
        revocation_snapshot_observed_at=revocation_snapshot_observed_at.strip(),
        pinned_proposal_author_pubkeys=frozen_prop_authors,
        pinned_publication_authorizer_pubkeys=frozen_pub_auths,
        pinned_bridge_executor_pubkeys=frozen_bridge_execs,
        pinned_candidate_author_pubkeys=frozen_cand_authors,
        pinned_promotion_evaluator_pubkeys=frozen_promo_evals,
        pinned_promotion_authorizer_pubkeys=frozen_promo_auths,
        pinned_post_switch_verifier_pubkeys=frozen_post_switch,
        revoked_s5_key_ids=frozenset(
            _validate_lower_hex(k, _SHA256_LOWER_RE, "revoked_s5_key_id") for k in revoked_s5_key_ids
        ),
        revoked_s5_pubkeys=frozenset(
            _validate_lower_hex(p, _SHA256_LOWER_RE, "revoked_s5_pubkey") for p in revoked_s5_pubkeys
        ),
        revoked_proposal_ids=frozenset(
            _validate_nonempty_trimmed(r, "revoked_proposal_id") for r in revoked_proposal_ids
        ),
        revoked_publication_auth_ids=frozenset(
            _validate_nonempty_trimmed(a, "revoked_publication_auth_id") for a in revoked_publication_auth_ids
        ),
        revoked_promotion_ids=frozenset(
            _validate_nonempty_trimmed(p, "revoked_promotion_id") for p in revoked_promotion_ids
        ),
        upkb_ddl_manifest_jcs_sha256=ddl_manifest_sha,
        trust_root_id=root_id,
        trust_root_key_id=root_kid,
    )
    payload = _domain_signing_bytes(DOMAIN_S5_TRUST_BUNDLE_V1, unsigned)
    sig_hex = _ed25519_sign_payload(seed_hex, payload, require_production_crypto=require_production_crypto)

    bundle = W5S5TrustBundle(
        s4_trust_bundle=s4_trust_bundle,
        trust_bundle_version=ver,
        trust_bundle_epoch=ep,
        issued_at=issued_at.strip(),
        expires_at=expires_at.strip(),
        max_age_seconds=max_age,
        revocation_snapshot_version=rev_ver,
        revocation_snapshot_seq=rev_seq,
        revocation_snapshot_observed_at=revocation_snapshot_observed_at.strip(),
        pinned_proposal_author_pubkeys=frozen_prop_authors,
        pinned_publication_authorizer_pubkeys=frozen_pub_auths,
        pinned_bridge_executor_pubkeys=frozen_bridge_execs,
        pinned_candidate_author_pubkeys=frozen_cand_authors,
        pinned_promotion_evaluator_pubkeys=frozen_promo_evals,
        pinned_promotion_authorizer_pubkeys=frozen_promo_auths,
        pinned_post_switch_verifier_pubkeys=frozen_post_switch,
        revoked_s5_key_ids=revoked_s5_key_ids,
        revoked_s5_pubkeys=revoked_s5_pubkeys,
        revoked_proposal_ids=revoked_proposal_ids,
        revoked_publication_auth_ids=revoked_publication_auth_ids,
        revoked_promotion_ids=revoked_promotion_ids,
        upkb_ddl_manifest_jcs_sha256=ddl_manifest_sha,
        trust_root_id=root_id,
        trust_root_key_id=root_kid,
        signature=sig_hex,
        pinned_trust_root_pubkeys=pinned_roots,
        require_production_crypto=require_production_crypto,
    )
    return bundle, pinned_roots


class W5S5TrustBundle:
    """Root-authenticated, recursively deep-frozen trust bundle for W5-S5 (`S5-01`..`S5-03`)."""

    __slots__ = (
        "_s4_trust_bundle",
        "_trust_bundle_version",
        "_trust_bundle_epoch",
        "_issued_at",
        "_expires_at",
        "_max_age_seconds",
        "_revocation_snapshot_version",
        "_revocation_snapshot_seq",
        "_revocation_snapshot_observed_at",
        "_pinned_proposal_author_pubkeys",
        "_pinned_publication_authorizer_pubkeys",
        "_pinned_bridge_executor_pubkeys",
        "_pinned_candidate_author_pubkeys",
        "_pinned_promotion_evaluator_pubkeys",
        "_pinned_promotion_authorizer_pubkeys",
        "_pinned_post_switch_verifier_pubkeys",
        "_revoked_s5_key_ids",
        "_revoked_s5_pubkeys",
        "_revoked_proposal_ids",
        "_revoked_publication_auth_ids",
        "_revoked_promotion_ids",
        "_upkb_ddl_manifest_jcs_sha256",
        "_trust_root_id",
        "_trust_root_key_id",
        "_signature",
        "_unsigned_doc",
        "_bundle_digest",
    )

    def __init__(
        self,
        *,
        s4_trust_bundle: W5S4TrustBundle,
        trust_bundle_version: str,
        trust_bundle_epoch: int,
        issued_at: str,
        expires_at: str,
        max_age_seconds: float,
        revocation_snapshot_version: str,
        revocation_snapshot_seq: int,
        revocation_snapshot_observed_at: str,
        pinned_proposal_author_pubkeys: Mapping[str, Mapping[str, str]],
        pinned_publication_authorizer_pubkeys: Mapping[str, Mapping[str, str]],
        pinned_bridge_executor_pubkeys: Mapping[str, Mapping[str, str]],
        pinned_candidate_author_pubkeys: Mapping[str, Mapping[str, str]],
        pinned_promotion_evaluator_pubkeys: Mapping[str, Mapping[str, str]],
        pinned_promotion_authorizer_pubkeys: Mapping[str, Mapping[str, str]],
        pinned_post_switch_verifier_pubkeys: Mapping[str, Mapping[str, str]],
        trust_root_id: str,
        trust_root_key_id: str,
        signature: str,
        pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
        revoked_s5_key_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
        revoked_s5_pubkeys: frozenset[str] | tuple[str, ...] | list[str] = (),
        revoked_proposal_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
        revoked_publication_auth_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
        revoked_promotion_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
        upkb_ddl_manifest_jcs_sha256: str = UPKB_DDL_MANIFEST_V0006_JCS_SHA256,
        require_production_crypto: bool = False,
    ) -> None:
        if not isinstance(s4_trust_bundle, W5S4TrustBundle):
            raise TypeError("s4_trust_bundle must be a W5S4TrustBundle instance")
        ver = _validate_nonempty_trimmed(trust_bundle_version, "trust_bundle_version")
        ep = _validate_positive_int(trust_bundle_epoch, "trust_bundle_epoch")
        iss_dt = _parse_iso_utc(issued_at, "s5_trust_bundle.issued_at")
        exp_dt = _parse_iso_utc(expires_at, "s5_trust_bundle.expires_at")
        if exp_dt <= iss_dt:
            raise ValueError("s5_trust_bundle.expires_at must be strictly after issued_at")
        max_age = _validate_finite_num(max_age_seconds, "s5_trust_bundle.max_age_seconds")
        rev_ver = _validate_nonempty_trimmed(revocation_snapshot_version, "revocation_snapshot_version")
        rev_seq = _validate_positive_int(revocation_snapshot_seq, "revocation_snapshot_seq")
        _parse_iso_utc(revocation_snapshot_observed_at, "revocation_snapshot_observed_at")
        ddl_manifest_sha = _validate_lower_hex(
            upkb_ddl_manifest_jcs_sha256, _SHA256_LOWER_RE, "upkb_ddl_manifest_jcs_sha256"
        )

        frozen_prop_authors = _require_non_empty_role_map(
            pinned_proposal_author_pubkeys, "pinned_proposal_author_pubkeys"
        )
        frozen_pub_auths = _require_non_empty_role_map(
            pinned_publication_authorizer_pubkeys, "pinned_publication_authorizer_pubkeys"
        )
        frozen_bridge_execs = _require_non_empty_role_map(
            pinned_bridge_executor_pubkeys, "pinned_bridge_executor_pubkeys"
        )
        frozen_cand_authors = _require_non_empty_role_map(
            pinned_candidate_author_pubkeys, "pinned_candidate_author_pubkeys"
        )
        frozen_promo_evals = _require_non_empty_role_map(
            pinned_promotion_evaluator_pubkeys, "pinned_promotion_evaluator_pubkeys"
        )
        frozen_promo_auths = _require_non_empty_role_map(
            pinned_promotion_authorizer_pubkeys, "pinned_promotion_authorizer_pubkeys"
        )
        frozen_post_switch = _require_non_empty_role_map(
            pinned_post_switch_verifier_pubkeys, "pinned_post_switch_verifier_pubkeys"
        )
        frozen_roots = _freeze_root_key_map(pinned_trust_root_pubkeys, "pinned_trust_root_pubkeys")

        root_id = validate_canonical_agent_id(trust_root_id, "trust_root_id", forbid_placeholders=True)
        root_kid = _validate_lower_hex(trust_root_key_id, _SHA256_LOWER_RE, "trust_root_key_id")
        sig = _validate_lower_hex(signature, _ED25519_SIG_LOWER_RE, "s5_trust_bundle.signature")

        rev_kids = frozenset(_validate_lower_hex(k, _SHA256_LOWER_RE, "revoked_s5_key_id") for k in revoked_s5_key_ids)
        rev_pubs = frozenset(_validate_lower_hex(p, _SHA256_LOWER_RE, "revoked_s5_pubkey") for p in revoked_s5_pubkeys)
        rev_pids = frozenset(_validate_nonempty_trimmed(r, "revoked_proposal_id") for r in revoked_proposal_ids)
        rev_aids = frozenset(
            _validate_nonempty_trimmed(a, "revoked_publication_auth_id") for a in revoked_publication_auth_ids
        )
        rev_promos = frozenset(_validate_nonempty_trimmed(p, "revoked_promotion_id") for p in revoked_promotion_ids)

        s5_role_maps: tuple[tuple[str, Mapping[str, Mapping[str, str]]], ...] = (
            ("proposal_author", frozen_prop_authors),
            ("publication_authorizer", frozen_pub_auths),
            ("bridge_executor", frozen_bridge_execs),
            ("candidate_author", frozen_cand_authors),
            ("promotion_evaluator", frozen_promo_evals),
            ("promotion_authorizer", frozen_promo_auths),
            ("post_switch_verifier", frozen_post_switch),
        )

        # Intra-role pubkey uniqueness across all 7 S5 roles
        for role_label, role_map in s5_role_maps:
            pub_owner: dict[str, str] = {}
            for agent_id, km in role_map.items():
                for pub in km.values():
                    if pub in pub_owner and pub_owner[pub] != agent_id:
                        raise PermissionError(
                            f"intra_role_key_reuse: Ed25519 public key {pub[:16]}... shared between "
                            f"{role_label} agents {pub_owner[pub]!r} and {agent_id!r}"
                        )
                    pub_owner[pub] = agent_id

        # Full pairwise cross-role canonical ASCII agent-ID disjointness across ALL 13 roles (case-insensitive)
        s3 = s4_trust_bundle.s3_trust_bundle
        role_agent_ids: dict[str, set[str]] = {
            "trust_root": {
                validate_canonical_agent_id(a, "pinned_trust_root_pubkeys.agent_id", forbid_placeholders=True).lower()
                for a in frozen_roots
            },
            "authorizer": {
                validate_canonical_agent_id(a, "s3.authorizer", forbid_placeholders=True).lower()
                for a in s3.pinned_authorizer_pubkeys
            },
            "attestor": {
                validate_canonical_agent_id(a, "s3.attestor", forbid_placeholders=True).lower()
                for a in s3.pinned_attestor_pubkeys
            },
            "provenance_issuer": {
                validate_canonical_agent_id(a, "s3.provenance_issuer", forbid_placeholders=True).lower()
                for a in s3.pinned_provenance_issuer_pubkeys
            },
            "critic": {a.lower() for a in s4_trust_bundle.pinned_critic_pubkeys},
            "verifier": {a.lower() for a in s4_trust_bundle.pinned_verifier_pubkeys},
        }
        for role_label, role_map in s5_role_maps:
            role_agent_ids[role_label] = {a.lower() for a in role_map}

        seen_agent_to_role: dict[str, str] = {}
        for role_name, agent_set in role_agent_ids.items():
            for agent_low in sorted(agent_set):
                if agent_low in seen_agent_to_role:
                    raise PermissionError(
                        f"cross_role_agent_collision: canonical agent ID {agent_low!r} reused across roles "
                        f"{seen_agent_to_role[agent_low]!r} and {role_name!r}"
                    )
                seen_agent_to_role[agent_low] = role_name

        # Full pairwise cross-role Ed25519 pubkey disjointness across ALL 13 roles (including Trust Root!)
        role_pubkeys: dict[str, set[str]] = {
            "trust_root": {p for km in frozen_roots.values() for p in km.values()},
            "authorizer": {p for km in s3.pinned_authorizer_pubkeys.values() for p in km.values()},
            "attestor": {p for km in s3.pinned_attestor_pubkeys.values() for p in km.values()},
            "provenance_issuer": set(s3.pinned_provenance_issuer_pubkeys.values()),
            "critic": {p for km in s4_trust_bundle.pinned_critic_pubkeys.values() for p in km.values()},
            "verifier": {p for km in s4_trust_bundle.pinned_verifier_pubkeys.values() for p in km.values()},
        }
        for role_label, role_map in s5_role_maps:
            role_pubkeys[role_label] = {p for km in role_map.values() for p in km.values()}

        seen_pub_to_role: dict[str, str] = {}
        for role_name, pubs in role_pubkeys.items():
            for pub in pubs:
                if pub in seen_pub_to_role:
                    raise PermissionError(
                        f"cross_role_key_reuse: Ed25519 public key {pub[:16]}... reused across roles "
                        f"{seen_pub_to_role[pub]!r} and {role_name!r}"
                    )
                seen_pub_to_role[pub] = role_name

        # Verify embedded S4 bundle trust root is anchored in the same pinned_trust_root_pubkeys
        s4_root_keys = frozen_roots.get(s4_trust_bundle.trust_root_id)
        if s4_root_keys is None or s4_trust_bundle.trust_root_key_id not in s4_root_keys:
            raise PermissionError(
                f"TRUST_ANCHOR_UNAUTHENTICATED: embedded s4_trust_bundle root "
                f"{s4_trust_bundle.trust_root_id!r}/{s4_trust_bundle.trust_root_key_id!r} is not pinned"
            )

        # Verify Ed25519 root signature against external pinned_trust_root_pubkeys
        root_keys = frozen_roots.get(root_id)
        if root_keys is None or root_kid not in root_keys:
            raise PermissionError(
                f"TRUST_ANCHOR_UNAUTHENTICATED: trust_root {root_id!r}/{root_kid!r} is not pinned"
            )
        root_pub = root_keys[root_kid]
        unsigned = _build_unsigned_s5_trust_bundle_doc(
            s4_bundle_digest=s4_trust_bundle.bundle_digest,
            trust_bundle_version=ver,
            trust_bundle_epoch=ep,
            issued_at=issued_at.strip(),
            expires_at=expires_at.strip(),
            max_age_seconds=max_age,
            revocation_snapshot_version=rev_ver,
            revocation_snapshot_seq=rev_seq,
            revocation_snapshot_observed_at=revocation_snapshot_observed_at.strip(),
            pinned_proposal_author_pubkeys=frozen_prop_authors,
            pinned_publication_authorizer_pubkeys=frozen_pub_auths,
            pinned_bridge_executor_pubkeys=frozen_bridge_execs,
            pinned_candidate_author_pubkeys=frozen_cand_authors,
            pinned_promotion_evaluator_pubkeys=frozen_promo_evals,
            pinned_promotion_authorizer_pubkeys=frozen_promo_auths,
            pinned_post_switch_verifier_pubkeys=frozen_post_switch,
            revoked_s5_key_ids=rev_kids,
            revoked_s5_pubkeys=rev_pubs,
            revoked_proposal_ids=rev_pids,
            revoked_publication_auth_ids=rev_aids,
            revoked_promotion_ids=rev_promos,
            upkb_ddl_manifest_jcs_sha256=ddl_manifest_sha,
            trust_root_id=root_id,
            trust_root_key_id=root_kid,
        )
        payload = _domain_signing_bytes(DOMAIN_S5_TRUST_BUNDLE_V1, unsigned)
        if not _ed25519_verify_payload(root_pub, payload, sig, require_production_crypto=require_production_crypto):
            raise PermissionError(
                "TRUST_ANCHOR_UNAUTHENTICATED: W5S5TrustBundle Ed25519 root signature verification failed"
            )

        signed_doc = dict(unsigned)
        signed_doc["signature"] = sig
        bundle_digest = jcs_sha256(signed_doc)

        object.__setattr__(self, "_s4_trust_bundle", s4_trust_bundle)
        object.__setattr__(self, "_trust_bundle_version", ver)
        object.__setattr__(self, "_trust_bundle_epoch", ep)
        object.__setattr__(self, "_issued_at", issued_at.strip())
        object.__setattr__(self, "_expires_at", expires_at.strip())
        object.__setattr__(self, "_max_age_seconds", max_age)
        object.__setattr__(self, "_revocation_snapshot_version", rev_ver)
        object.__setattr__(self, "_revocation_snapshot_seq", rev_seq)
        object.__setattr__(self, "_revocation_snapshot_observed_at", revocation_snapshot_observed_at.strip())
        object.__setattr__(self, "_pinned_proposal_author_pubkeys", frozen_prop_authors)
        object.__setattr__(self, "_pinned_publication_authorizer_pubkeys", frozen_pub_auths)
        object.__setattr__(self, "_pinned_bridge_executor_pubkeys", frozen_bridge_execs)
        object.__setattr__(self, "_pinned_candidate_author_pubkeys", frozen_cand_authors)
        object.__setattr__(self, "_pinned_promotion_evaluator_pubkeys", frozen_promo_evals)
        object.__setattr__(self, "_pinned_promotion_authorizer_pubkeys", frozen_promo_auths)
        object.__setattr__(self, "_pinned_post_switch_verifier_pubkeys", frozen_post_switch)
        object.__setattr__(self, "_revoked_s5_key_ids", rev_kids)
        object.__setattr__(self, "_revoked_s5_pubkeys", rev_pubs)
        object.__setattr__(self, "_revoked_proposal_ids", rev_pids)
        object.__setattr__(self, "_revoked_publication_auth_ids", rev_aids)
        object.__setattr__(self, "_revoked_promotion_ids", rev_promos)
        object.__setattr__(self, "_upkb_ddl_manifest_jcs_sha256", ddl_manifest_sha)
        object.__setattr__(self, "_trust_root_id", root_id)
        object.__setattr__(self, "_trust_root_key_id", root_kid)
        object.__setattr__(self, "_signature", sig)
        object.__setattr__(self, "_unsigned_doc", _deep_freeze(unsigned))
        object.__setattr__(self, "_bundle_digest", bundle_digest)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"W5S5TrustBundle is immutable; cannot set attribute {name!r}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"W5S5TrustBundle is immutable; cannot delete attribute {name!r}")

    @property
    def s4_trust_bundle(self) -> W5S4TrustBundle:
        return self._s4_trust_bundle

    @property
    def trust_bundle_version(self) -> str:
        return self._trust_bundle_version

    @property
    def trust_bundle_epoch(self) -> int:
        return self._trust_bundle_epoch

    @property
    def issued_at(self) -> str:
        return self._issued_at

    @property
    def expires_at(self) -> str:
        return self._expires_at

    @property
    def max_age_seconds(self) -> float:
        return self._max_age_seconds

    @property
    def revocation_snapshot_version(self) -> str:
        return self._revocation_snapshot_version

    @property
    def revocation_snapshot_seq(self) -> int:
        return self._revocation_snapshot_seq

    @property
    def revocation_snapshot_observed_at(self) -> str:
        return self._revocation_snapshot_observed_at

    @property
    def pinned_proposal_author_pubkeys(self) -> Mapping[str, Mapping[str, str]]:
        return self._pinned_proposal_author_pubkeys

    @property
    def pinned_publication_authorizer_pubkeys(self) -> Mapping[str, Mapping[str, str]]:
        return self._pinned_publication_authorizer_pubkeys

    @property
    def pinned_bridge_executor_pubkeys(self) -> Mapping[str, Mapping[str, str]]:
        return self._pinned_bridge_executor_pubkeys

    @property
    def pinned_candidate_author_pubkeys(self) -> Mapping[str, Mapping[str, str]]:
        return self._pinned_candidate_author_pubkeys

    @property
    def pinned_promotion_evaluator_pubkeys(self) -> Mapping[str, Mapping[str, str]]:
        return self._pinned_promotion_evaluator_pubkeys

    @property
    def pinned_promotion_authorizer_pubkeys(self) -> Mapping[str, Mapping[str, str]]:
        return self._pinned_promotion_authorizer_pubkeys

    @property
    def pinned_post_switch_verifier_pubkeys(self) -> Mapping[str, Mapping[str, str]]:
        return self._pinned_post_switch_verifier_pubkeys

    @property
    def revoked_s5_key_ids(self) -> frozenset[str]:
        return self._revoked_s5_key_ids

    @property
    def revoked_s5_pubkeys(self) -> frozenset[str]:
        return self._revoked_s5_pubkeys

    @property
    def revoked_proposal_ids(self) -> frozenset[str]:
        return self._revoked_proposal_ids

    @property
    def revoked_publication_auth_ids(self) -> frozenset[str]:
        return self._revoked_publication_auth_ids

    @property
    def revoked_promotion_ids(self) -> frozenset[str]:
        return self._revoked_promotion_ids

    @property
    def upkb_ddl_manifest_jcs_sha256(self) -> str:
        return self._upkb_ddl_manifest_jcs_sha256

    @property
    def trust_root_id(self) -> str:
        return self._trust_root_id

    @property
    def trust_root_key_id(self) -> str:
        return self._trust_root_key_id

    @property
    def signature(self) -> str:
        return self._signature

    @property
    def bundle_digest(self) -> str:
        return self._bundle_digest

    def assert_fresh_and_authenticated(
        self,
        *,
        reference_time: str,
        pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
        min_bundle_epoch: int = 1,
        min_revocation_seq: int = 1,
        max_future_skew_seconds: float = _MAX_ALLOWED_FUTURE_SKEW_S,
        require_production_crypto: bool = False,
    ) -> datetime:
        """Re-verify root signature, embedded S4 bundle, freshness, and monotonic epoch/revocation watermarks."""
        ref_dt = _parse_iso_utc(reference_time, "reference_time")
        min_ep = _validate_positive_int(min_bundle_epoch, "min_bundle_epoch")
        min_seq = _validate_positive_int(min_revocation_seq, "min_revocation_seq")
        skew = _validate_finite_num(max_future_skew_seconds, "max_future_skew_seconds", allow_zero=True)
        if skew > _MAX_ALLOWED_FUTURE_SKEW_S:
            raise ValueError(f"max_future_skew_seconds {skew} exceeds cap {_MAX_ALLOWED_FUTURE_SKEW_S}")

        frozen_roots = _freeze_root_key_map(pinned_trust_root_pubkeys, "pinned_trust_root_pubkeys")

        # Verify embedded W5S4TrustBundle first against the same Trust Root and reference time
        self._s4_trust_bundle.assert_fresh_and_authenticated(
            reference_time=reference_time,
            pinned_trust_root_pubkeys=frozen_roots,
            min_bundle_epoch=1,
            min_revocation_seq=1,
            max_future_skew_seconds=skew,
            require_production_crypto=require_production_crypto,
        )

        # Re-verify W5S5TrustBundle Ed25519 root signature
        root_keys = frozen_roots.get(self._trust_root_id)
        if root_keys is None or self._trust_root_key_id not in root_keys:
            raise PermissionError(
                f"TRUST_ANCHOR_UNAUTHENTICATED: trust_root {self._trust_root_id!r}/{self._trust_root_key_id!r} not pinned"
            )
        root_pub = root_keys[self._trust_root_key_id]
        payload = _domain_signing_bytes(DOMAIN_S5_TRUST_BUNDLE_V1, _unfreeze_for_json(self._unsigned_doc))
        if not _ed25519_verify_payload(
            root_pub, payload, self._signature, require_production_crypto=require_production_crypto
        ):
            raise PermissionError(
                "TRUST_ANCHOR_UNAUTHENTICATED: W5S5TrustBundle root signature verification failed"
            )

        if self._trust_bundle_epoch < min_ep:
            raise PermissionError(
                f"trust_bundle_epoch_rollback: bundle epoch {self._trust_bundle_epoch} < watermark {min_ep}"
            )
        if self._revocation_snapshot_seq < min_seq:
            raise PermissionError(
                f"revocation_snapshot_rollback: seq {self._revocation_snapshot_seq} < watermark {min_seq}"
            )

        iss_dt = _parse_iso_utc(self._issued_at, "s5_trust_bundle.issued_at")
        exp_dt = _parse_iso_utc(self._expires_at, "s5_trust_bundle.expires_at")
        rev_obs_dt = _parse_iso_utc(self._revocation_snapshot_observed_at, "revocation_snapshot_observed_at")

        if (iss_dt - ref_dt).total_seconds() > skew:
            raise PermissionError("s5_trust_bundle_not_yet_valid: issued_at exceeds max_future_skew_seconds")
        if ref_dt > exp_dt:
            raise PermissionError("s5_trust_bundle_expired: reference_time exceeds expires_at")
        if (ref_dt - iss_dt).total_seconds() > self._max_age_seconds:
            raise PermissionError("s5_trust_bundle_stale: bundle age exceeds max_age_seconds")
        if (rev_obs_dt - ref_dt).total_seconds() > skew:
            raise PermissionError("revocation_snapshot_future_timestamp: observed_at exceeds max_future_skew_seconds")
        if (ref_dt - rev_obs_dt).total_seconds() > self._max_age_seconds:
            raise PermissionError("revocation_snapshot_stale: revocation snapshot exceeds max_age_seconds")
        return ref_dt

    def _resolve_role_pubkey(
        self,
        *,
        role_name: str,
        role_map: Mapping[str, Mapping[str, str]],
        agent_id: str,
        key_id: str,
    ) -> str:
        clean_id = validate_canonical_agent_id(agent_id, f"{role_name}.agent_id", forbid_placeholders=True)
        clean_kid = _validate_lower_hex(key_id, _SHA256_LOWER_RE, f"{role_name}.key_id")
        keys = role_map.get(clean_id)
        if keys is None or clean_kid not in keys:
            raise PermissionError(
                f"unpinned_{role_name}: {clean_id!r}/{clean_kid!r} is not externally pinned in W5S5TrustBundle"
            )
        pub = keys[clean_kid]
        if clean_kid in self._revoked_s5_key_ids or pub in self._revoked_s5_pubkeys:
            raise PermissionError(f"revoked_{role_name}_key: {clean_id!r}/{clean_kid!r} is revoked")
        return pub

    def assert_proposal_not_revoked(self, proposal_id: str) -> None:
        pid = _validate_nonempty_trimmed(proposal_id, "proposal_id")
        if pid in self._revoked_proposal_ids:
            raise PermissionError(f"revoked_proposal_id: proposal {pid!r} is revoked in W5S5TrustBundle")

    def assert_publication_auth_not_revoked(self, authorization_id: str) -> None:
        aid = _validate_nonempty_trimmed(authorization_id, "authorization_id")
        if aid in self._revoked_publication_auth_ids:
            raise PermissionError(f"revoked_publication_auth_id: authorization {aid!r} is revoked in W5S5TrustBundle")

    def assert_promotion_not_revoked(self, promotion_id: str) -> None:
        pid = _validate_nonempty_trimmed(promotion_id, "promotion_id")
        if pid in self._revoked_promotion_ids:
            raise PermissionError(f"revoked_promotion_id: promotion {pid!r} is revoked in W5S5TrustBundle")

    def resolve_proposal_author_pubkey(
        self, *, proposal_author_id: str, key_id: str, proposal_id: str | None = None
    ) -> str:
        if proposal_id is not None:
            self.assert_proposal_not_revoked(proposal_id)
        return self._resolve_role_pubkey(
            role_name="proposal_author",
            role_map=self._pinned_proposal_author_pubkeys,
            agent_id=proposal_author_id,
            key_id=key_id,
        )

    def resolve_publication_authorizer_pubkey(
        self, *, publication_authorizer_id: str, key_id: str, authorization_id: str | None = None
    ) -> str:
        if authorization_id is not None:
            self.assert_publication_auth_not_revoked(authorization_id)
        return self._resolve_role_pubkey(
            role_name="publication_authorizer",
            role_map=self._pinned_publication_authorizer_pubkeys,
            agent_id=publication_authorizer_id,
            key_id=key_id,
        )

    def resolve_bridge_executor_pubkey(self, *, bridge_executor_id: str, key_id: str) -> str:
        return self._resolve_role_pubkey(
            role_name="bridge_executor",
            role_map=self._pinned_bridge_executor_pubkeys,
            agent_id=bridge_executor_id,
            key_id=key_id,
        )

    def resolve_candidate_author_pubkey(self, *, candidate_author_id: str, key_id: str) -> str:
        return self._resolve_role_pubkey(
            role_name="candidate_author",
            role_map=self._pinned_candidate_author_pubkeys,
            agent_id=candidate_author_id,
            key_id=key_id,
        )

    def resolve_promotion_evaluator_pubkey(
        self, *, promotion_evaluator_id: str, key_id: str, promotion_id: str | None = None
    ) -> str:
        if promotion_id is not None:
            self.assert_promotion_not_revoked(promotion_id)
        return self._resolve_role_pubkey(
            role_name="promotion_evaluator",
            role_map=self._pinned_promotion_evaluator_pubkeys,
            agent_id=promotion_evaluator_id,
            key_id=key_id,
        )

    def resolve_promotion_authorizer_pubkey(
        self, *, promotion_authorizer_id: str, key_id: str, promotion_id: str | None = None
    ) -> str:
        if promotion_id is not None:
            self.assert_promotion_not_revoked(promotion_id)
        return self._resolve_role_pubkey(
            role_name="promotion_authorizer",
            role_map=self._pinned_promotion_authorizer_pubkeys,
            agent_id=promotion_authorizer_id,
            key_id=key_id,
        )

    def resolve_post_switch_verifier_pubkey(
        self, *, post_switch_verifier_id: str, key_id: str, promotion_id: str | None = None
    ) -> str:
        if promotion_id is not None:
            self.assert_promotion_not_revoked(promotion_id)
        return self._resolve_role_pubkey(
            role_name="post_switch_verifier",
            role_map=self._pinned_post_switch_verifier_pubkeys,
            agent_id=post_switch_verifier_id,
            key_id=key_id,
        )


# ---------------------------------------------------------------------------
# 3. Immutable ProposalPolicy (S5-04, S5-08)
# ---------------------------------------------------------------------------


class ProposalPolicy:
    """Immutable policy governing W5-S5-A `T10` KnowledgeWriteProposal emission and verification."""

    __slots__ = (
        "_policy_version",
        "_max_cross_domain_clock_skew_s",
        "_max_future_skew_s",
        "_max_proposal_age_s",
        "_allowed_target_statuses",
        "_require_empirical_observed_or_derived_for_fact",
        "_required_approval_policy_digest",
        "_trust_tier",
        "_external_anti_rollback",
        "_digest",
    )

    def __init__(
        self,
        *,
        required_approval_policy_digest: str,
        policy_version: str = "w5-s5-proposal-policy-v1",
        max_cross_domain_clock_skew_s: float = _MAX_ALLOWED_CROSS_DOMAIN_SKEW_S,
        max_future_skew_s: float = _MAX_ALLOWED_FUTURE_SKEW_S,
        max_proposal_age_s: float = 86400.0,
        allowed_target_statuses: frozenset[str] | tuple[str, ...] | list[str] = tuple(sorted(VALID_TARGET_STATUSES)),
        require_empirical_observed_or_derived_for_fact: bool = True,
        trust_tier: str = "ci_same_host_supervisor",
        external_anti_rollback: bool = False,
    ) -> None:
        if trust_tier not in _VALID_TRUST_TIERS:
            raise ValueError(f"invalid trust_tier: {trust_tier!r}")
        if not isinstance(external_anti_rollback, bool):
            raise TypeError("external_anti_rollback must be a bool")
        if trust_tier == "isolated_privileged_service" or external_anti_rollback:
            raise PermissionError(
                "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE: W5-S5-A runs without an external trusted "
                "checkpoint/anti-rollback service; trust_tier='isolated_privileged_service' and "
                "external_anti_rollback=True are rejected fail-closed"
            )
        if not isinstance(require_empirical_observed_or_derived_for_fact, bool):
            raise TypeError("require_empirical_observed_or_derived_for_fact must be a bool")
        if not require_empirical_observed_or_derived_for_fact:
            raise PermissionError(
                "W5-C15_POLICY_VIOLATION: require_empirical_observed_or_derived_for_fact cannot be disabled"
            )

        pv = _validate_nonempty_trimmed(policy_version, "policy_version")
        cross_skew = _validate_finite_num(
            max_cross_domain_clock_skew_s, "max_cross_domain_clock_skew_s", allow_zero=True
        )
        if cross_skew > _MAX_ALLOWED_CROSS_DOMAIN_SKEW_S:
            raise ValueError(
                f"max_cross_domain_clock_skew_s {cross_skew} exceeds cap {_MAX_ALLOWED_CROSS_DOMAIN_SKEW_S}"
            )
        fut_skew = _validate_finite_num(max_future_skew_s, "max_future_skew_s", allow_zero=True)
        if fut_skew > _MAX_ALLOWED_FUTURE_SKEW_S:
            raise ValueError(f"max_future_skew_s {fut_skew} exceeds cap {_MAX_ALLOWED_FUTURE_SKEW_S}")
        max_age = _validate_finite_num(max_proposal_age_s, "max_proposal_age_s", allow_zero=False)
        req_app_digest = _validate_lower_hex(
            required_approval_policy_digest, _SHA256_LOWER_RE, "required_approval_policy_digest"
        )

        statuses = frozenset(allowed_target_statuses)
        if not statuses or not statuses.issubset(VALID_TARGET_STATUSES):
            raise ValueError(f"allowed_target_statuses must be a non-empty subset of {sorted(VALID_TARGET_STATUSES)}")

        canonical = {
            "contract": "factory.w5.proposal-policy",
            "contract_version": 1,
            "policy_version": pv,
            "max_cross_domain_clock_skew_s": cross_skew,
            "max_future_skew_s": fut_skew,
            "max_proposal_age_s": max_age,
            "allowed_target_statuses": sorted(statuses),
            "require_empirical_observed_or_derived_for_fact": True,
            "required_approval_policy_digest": req_app_digest,
            "trust_tier": trust_tier,
            "external_anti_rollback": False,
        }
        digest = jcs_sha256(canonical)

        object.__setattr__(self, "_policy_version", pv)
        object.__setattr__(self, "_max_cross_domain_clock_skew_s", cross_skew)
        object.__setattr__(self, "_max_future_skew_s", fut_skew)
        object.__setattr__(self, "_max_proposal_age_s", max_age)
        object.__setattr__(self, "_allowed_target_statuses", statuses)
        object.__setattr__(self, "_require_empirical_observed_or_derived_for_fact", True)
        object.__setattr__(self, "_required_approval_policy_digest", req_app_digest)
        object.__setattr__(self, "_trust_tier", trust_tier)
        object.__setattr__(self, "_external_anti_rollback", False)
        object.__setattr__(self, "_digest", digest)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"ProposalPolicy is immutable; cannot set attribute {name!r}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"ProposalPolicy is immutable; cannot delete attribute {name!r}")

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
    def max_proposal_age_s(self) -> float:
        return self._max_proposal_age_s

    @property
    def allowed_target_statuses(self) -> frozenset[str]:
        return self._allowed_target_statuses

    @property
    def require_empirical_observed_or_derived_for_fact(self) -> bool:
        return self._require_empirical_observed_or_derived_for_fact

    @property
    def required_approval_policy_digest(self) -> str:
        return self._required_approval_policy_digest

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
# 4. Isolated Non-Authoritative W5S5PublicationStagingStore (S5-06, S5-08..10)
# ---------------------------------------------------------------------------

_W5_S5_STAGING_SCHEMA_VERSION = "w5-s5-publication-staging-v2"

_EXPECTED_STAGING_TABLE_DDL: Mapping[str, str] = MappingProxyType(
    {
        "w5_s5_ledger_meta": (
            "CREATE TABLE w5_s5_ledger_meta ("
            "singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1), "
            "schema_version TEXT NOT NULL, "
            "schema_sha256 TEXT NOT NULL, "
            "created_at TEXT NOT NULL)"
        ),
        "w5_s5_trust_watermarks": (
            "CREATE TABLE w5_s5_trust_watermarks ("
            "singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1), "
            "highest_bundle_epoch INTEGER NOT NULL CHECK (highest_bundle_epoch >= 1), "
            "highest_revocation_seq INTEGER NOT NULL CHECK (highest_revocation_seq >= 1), "
            "updated_at TEXT NOT NULL)"
        ),
        "w5_s5_proposals": (
            "CREATE TABLE w5_s5_proposals ("
            "seq INTEGER PRIMARY KEY AUTOINCREMENT, "
            "proposal_id TEXT NOT NULL UNIQUE, "
            "idempotency_key TEXT NOT NULL UNIQUE, "
            "project_id TEXT NOT NULL, "
            "research_task_id TEXT NOT NULL, "
            "execution_id TEXT NOT NULL, "
            "proposal_version INTEGER NOT NULL CHECK (proposal_version >= 1), "
            "supersedes_proposal_id TEXT, "
            "operation_kind TEXT NOT NULL CHECK (operation_kind IN ('ASSERT_NEW', 'SUPERSEDE_REVISION', 'COMPENSATE_RETRACT')), "
            "proposal_jcs_sha256 TEXT NOT NULL, "
            "proposal_canonical_sha256 TEXT NOT NULL, "
            "envelope_digest TEXT NOT NULL, "
            "proposal_json TEXT NOT NULL, "
            "envelope_json TEXT NOT NULL, "
            "created_at TEXT NOT NULL, "
            "expires_at TEXT NOT NULL, "
            "recorded_at TEXT NOT NULL, "
            "lifecycle_status TEXT NOT NULL CHECK (lifecycle_status IN ('PROPOSAL_READY', 'PROPOSAL_SUPERSEDED', 'PROPOSAL_EXPIRED', 'PROPOSAL_REVOKED')), "
            "closed_at TEXT, "
            "closed_by_proposal_id TEXT, "
            "close_reason TEXT)"
        ),
        "w5_s5_publication_reservations": (
            "CREATE TABLE w5_s5_publication_reservations ("
            "seq INTEGER PRIMARY KEY AUTOINCREMENT, "
            "authorization_id TEXT NOT NULL UNIQUE, "
            "nonce TEXT NOT NULL UNIQUE, "
            "t11_idempotency_key TEXT NOT NULL, "
            "proposal_id TEXT NOT NULL, "
            "project_id TEXT NOT NULL, "
            "canonical_publish_digest TEXT NOT NULL, "
            "status TEXT NOT NULL CHECK (status IN ('IN_FLIGHT_COMMITTING', 'PUBLISHED', 'BURNED_ABORTED')), "
            "reserved_at TEXT NOT NULL, "
            "finalized_at TEXT, "
            "final_reason TEXT)"
        ),
        "w5_s5_publication_receipts": (
            "CREATE TABLE w5_s5_publication_receipts ("
            "seq INTEGER PRIMARY KEY AUTOINCREMENT, "
            "receipt_id TEXT NOT NULL UNIQUE, "
            "t11_idempotency_key TEXT NOT NULL UNIQUE, "
            "proposal_id TEXT NOT NULL, "
            "authorization_id TEXT NOT NULL UNIQUE, "
            "project_id TEXT NOT NULL, "
            "receipt_digest TEXT NOT NULL, "
            "receipt_json TEXT NOT NULL, "
            "recorded_at TEXT NOT NULL)"
        ),
        "w5_s5_idempotency_keys": (
            "CREATE TABLE w5_s5_idempotency_keys ("
            "idempotency_key TEXT PRIMARY KEY, "
            "scope TEXT NOT NULL CHECK (scope IN ('T10_PROPOSAL', 'T11_PUBLICATION')), "
            "target_id TEXT NOT NULL, "
            "canonical_digest TEXT NOT NULL, "
            "recorded_at TEXT NOT NULL)"
        ),
    }
)

_EXPECTED_STAGING_TRIGGER_DDL: Mapping[str, str] = MappingProxyType(
    {
        "w5_s5_ledger_meta_no_update": (
            "CREATE TRIGGER w5_s5_ledger_meta_no_update BEFORE UPDATE ON w5_s5_ledger_meta "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_ledger_meta is immutable'); END"
        ),
        "w5_s5_ledger_meta_no_delete": (
            "CREATE TRIGGER w5_s5_ledger_meta_no_delete BEFORE DELETE ON w5_s5_ledger_meta "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_ledger_meta is immutable'); END"
        ),
        "w5_s5_trust_watermarks_no_delete": (
            "CREATE TRIGGER w5_s5_trust_watermarks_no_delete BEFORE DELETE ON w5_s5_trust_watermarks "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_trust_watermarks cannot be deleted'); END"
        ),
        "w5_s5_trust_watermarks_no_rollback": (
            "CREATE TRIGGER w5_s5_trust_watermarks_no_rollback BEFORE UPDATE ON w5_s5_trust_watermarks "
            "WHEN NEW.singleton_id != OLD.singleton_id "
            "OR NEW.highest_bundle_epoch < OLD.highest_bundle_epoch "
            "OR NEW.highest_revocation_seq < OLD.highest_revocation_seq "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_trust_watermarks cannot decrease'); END"
        ),
        "w5_s5_proposals_no_delete": (
            "CREATE TRIGGER w5_s5_proposals_no_delete BEFORE DELETE ON w5_s5_proposals "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_proposals is append-only'); END"
        ),
        "w5_s5_proposals_only_oneway_closure": (
            "CREATE TRIGGER w5_s5_proposals_only_oneway_closure BEFORE UPDATE ON w5_s5_proposals "
            "WHEN OLD.lifecycle_status != 'PROPOSAL_READY' "
            "OR NEW.lifecycle_status NOT IN ('PROPOSAL_SUPERSEDED', 'PROPOSAL_EXPIRED', 'PROPOSAL_REVOKED') "
            "OR NEW.seq != OLD.seq "
            "OR NEW.proposal_id != OLD.proposal_id "
            "OR NEW.idempotency_key != OLD.idempotency_key "
            "OR NEW.project_id != OLD.project_id "
            "OR NEW.research_task_id != OLD.research_task_id "
            "OR NEW.execution_id != OLD.execution_id "
            "OR NEW.proposal_version != OLD.proposal_version "
            "OR NEW.supersedes_proposal_id IS NOT OLD.supersedes_proposal_id "
            "OR NEW.operation_kind != OLD.operation_kind "
            "OR NEW.proposal_jcs_sha256 != OLD.proposal_jcs_sha256 "
            "OR NEW.proposal_canonical_sha256 != OLD.proposal_canonical_sha256 "
            "OR NEW.envelope_digest != OLD.envelope_digest "
            "OR NEW.proposal_json != OLD.proposal_json "
            "OR NEW.envelope_json != OLD.envelope_json "
            "OR NEW.created_at != OLD.created_at "
            "OR NEW.expires_at != OLD.expires_at "
            "OR NEW.recorded_at != OLD.recorded_at "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_proposals allows only one-way lifecycle closure'); END"
        ),
        "w5_s5_publication_reservations_no_delete": (
            "CREATE TRIGGER w5_s5_publication_reservations_no_delete BEFORE DELETE ON w5_s5_publication_reservations "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_publication_reservations is append-only'); END"
        ),
        "w5_s5_publication_reservations_only_oneway_finalize": (
            "CREATE TRIGGER w5_s5_publication_reservations_only_oneway_finalize BEFORE UPDATE ON w5_s5_publication_reservations "
            "WHEN OLD.status != 'IN_FLIGHT_COMMITTING' "
            "OR NEW.status NOT IN ('PUBLISHED', 'BURNED_ABORTED') "
            "OR NEW.seq != OLD.seq "
            "OR NEW.authorization_id != OLD.authorization_id "
            "OR NEW.nonce != OLD.nonce "
            "OR NEW.t11_idempotency_key != OLD.t11_idempotency_key "
            "OR NEW.proposal_id != OLD.proposal_id "
            "OR NEW.project_id != OLD.project_id "
            "OR NEW.canonical_publish_digest != OLD.canonical_publish_digest "
            "OR NEW.reserved_at != OLD.reserved_at "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_publication_reservations allows only one-way finalization'); END"
        ),
        "w5_s5_publication_receipts_no_update": (
            "CREATE TRIGGER w5_s5_publication_receipts_no_update BEFORE UPDATE ON w5_s5_publication_receipts "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_publication_receipts is immutable'); END"
        ),
        "w5_s5_publication_receipts_no_delete": (
            "CREATE TRIGGER w5_s5_publication_receipts_no_delete BEFORE DELETE ON w5_s5_publication_receipts "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_publication_receipts is immutable'); END"
        ),
        "w5_s5_idempotency_keys_no_update": (
            "CREATE TRIGGER w5_s5_idempotency_keys_no_update BEFORE UPDATE ON w5_s5_idempotency_keys "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_idempotency_keys is immutable'); END"
        ),
        "w5_s5_idempotency_keys_no_delete": (
            "CREATE TRIGGER w5_s5_idempotency_keys_no_delete BEFORE DELETE ON w5_s5_idempotency_keys "
            "BEGIN SELECT RAISE(ABORT, 'w5_s5_idempotency_keys is immutable'); END"
        ),
    }
)

_EXPECTED_STAGING_SCHEMA_SHA256 = jcs_sha256(
    {
        "schema_version": _W5_S5_STAGING_SCHEMA_VERSION,
        "tables": {k: canonicalize_sqlite_ddl_v1(v) for k, v in sorted(_EXPECTED_STAGING_TABLE_DDL.items())},
        "triggers": {k: canonicalize_sqlite_ddl_v1(v) for k, v in sorted(_EXPECTED_STAGING_TRIGGER_DDL.items())},
    }
)


def _verify_existing_staging_schema_strict(conn: sqlite3.Connection) -> None:
    """Strictly verify all 6 tables, all 12 protective triggers, and `w5_s5_ledger_meta` on open staging DB."""
    rows = conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    ).fetchall()
    tables_found: dict[str, str] = {}
    triggers_found: dict[str, str] = {}
    for obj_type, obj_name, obj_sql in rows:
        t = str(obj_type)
        n = str(obj_name)
        raw_sql = str(obj_sql or "")
        try:
            s = canonicalize_sqlite_ddl_v1(raw_sql)
        except ValueError as exc:
            raise PermissionError(f"staging_schema_or_trigger_tampered: invalid DDL on {t}:{n}: {exc}") from exc
        if t == "table":
            if n in _FORBIDDEN_STAGING_TABLES:
                raise PermissionError(
                    f"authoritative_upkb_database_rejected: W5S5PublicationStagingStore refuses table {n!r}"
                )
            tables_found[n] = s
        elif t == "trigger":
            triggers_found[n] = s
        elif t == "index":
            # Only SQLite-internal autoindexes (sql IS NULL) are permitted on staging tables
            if raw_sql.strip():
                raise PermissionError(
                    f"staging_schema_or_trigger_tampered: unexpected user index {n!r}"
                )
        else:
            raise PermissionError(
                f"staging_schema_or_trigger_tampered: unexpected sqlite_master object type={t!r} name={n!r}"
            )

    expected_tables = set(_EXPECTED_STAGING_TABLE_DDL.keys())
    if set(tables_found.keys()) != expected_tables:
        missing = sorted(expected_tables - set(tables_found.keys()))
        extra = sorted(set(tables_found.keys()) - expected_tables)
        if any(e in _FORBIDDEN_STAGING_TABLES for e in extra):
            raise PermissionError(f"authoritative_upkb_database_rejected: tables {extra!r}")
        raise PermissionError(
            f"staging_schema_or_trigger_tampered: table set mismatch (missing={missing!r}, extra={extra!r})"
        )
    for tname, expected_sql in _EXPECTED_STAGING_TABLE_DDL.items():
        if tables_found[tname] != canonicalize_sqlite_ddl_v1(expected_sql):
            raise PermissionError(f"staging_schema_or_trigger_tampered: table {tname!r} DDL mismatch")

    expected_triggers = set(_EXPECTED_STAGING_TRIGGER_DDL.keys())
    if set(triggers_found.keys()) != expected_triggers:
        missing = sorted(expected_triggers - set(triggers_found.keys()))
        extra = sorted(set(triggers_found.keys()) - expected_triggers)
        raise PermissionError(
            f"staging_schema_or_trigger_tampered: trigger set mismatch (missing={missing!r}, extra={extra!r})"
        )
    for trg_name, expected_sql in _EXPECTED_STAGING_TRIGGER_DDL.items():
        if triggers_found[trg_name] != canonicalize_sqlite_ddl_v1(expected_sql):
            raise PermissionError(f"staging_schema_or_trigger_tampered: trigger {trg_name!r} DDL mismatch")

    meta_rows = conn.execute(
        "SELECT singleton_id, schema_version, schema_sha256 FROM w5_s5_ledger_meta"
    ).fetchall()
    if len(meta_rows) != 1:
        raise PermissionError("staging_schema_or_trigger_tampered: missing or duplicate w5_s5_ledger_meta row")
    sid, ver, sha = meta_rows[0]
    if (
        int(sid) != 1
        or str(ver) != _W5_S5_STAGING_SCHEMA_VERSION
        or str(sha) != _EXPECTED_STAGING_SCHEMA_SHA256
    ):
        raise PermissionError(
            f"staging_schema_or_trigger_tampered: schema version/hash mismatch ({ver!r}, {sha!r})"
        )
    wm_rows = conn.execute("SELECT singleton_id FROM w5_s5_trust_watermarks").fetchall()
    if len(wm_rows) != 1 or int(wm_rows[0][0]) != 1:
        raise PermissionError("staging_schema_or_trigger_tampered: missing or invalid w5_s5_trust_watermarks singleton")


class W5S5PublicationStagingStore:
    """Isolated, non-authoritative SQLite staging store for W5-S5 `T10` proposals (`S5-06`, `S5-08`..`S5-10`).

    Security invariants:
    - Strictly isolated from authoritative UPKB SQL Core (`0001–0006`), World Intelligence DBs, and `W5-S4` ledgers;
      rejects them BEFORE `WAL` or any DDL with 0 bytes modified.
    - Rejects symlinks, NTFS junctions, and reparse points along parent chain, DB path, and `-wal`/`-shm` sidecars.
    - Closes A->B->A TOCTOU swap races via Linux `/proc/self/fd` `os.fstat(fd)` (zero extra open/close while
      SQLite is open, preserving POSIX `fcntl` locks) and Windows non-`FILE_SHARE_DELETE` handle pinning.
    - Verifies exact canonicalized DDL for all 6 tables, all 12 protective triggers, and `w5_s5_ledger_meta`
      BEFORE enabling `WAL` or executing any write.
    """

    def __init__(self, db_path: str | Path) -> None:
        raw_str = str(db_path)
        if not raw_str or raw_str == ":memory:" or raw_str.startswith("file:"):
            raise ValueError("W5S5PublicationStagingStore requires a regular filesystem path (no :memory: or URI)")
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
        """Open SQLite connection with OS-level opened FD/handle identity proof (closes A->B->A TOCTOU)."""
        _verify_parent_chain_no_symlinks(self._db_path)
        _verify_sqlite_sidecars_no_symlinks(self._db_path, open_check=True)

        win_pin_handle: Any = None
        linux_pre_fds: set[tuple[int, int, int]] | None = None

        try:
            if _IS_WINDOWS:
                win_pin_handle, pre_id = _win_pin_file_no_delete(self._db_path)
                if pre_id != self._file_identity:
                    raise PermissionError("toctou_file_identity_changed: staging DB file identity changed")
            else:
                pre_id = _capture_file_identity(self._db_path, open_check=True)
                if pre_id != self._file_identity:
                    raise PermissionError("toctou_file_identity_changed: staging DB file identity changed")
                if Path("/proc/self/fd").is_dir():
                    linux_pre_fds = _linux_snapshot_regular_fds()

            conn = sqlite3.connect(str(self._db_path), timeout=30.0, isolation_level=None)
            try:
                conn.execute("PRAGMA busy_timeout = 30000;")
                conn.execute("PRAGMA foreign_keys = ON;")
                # Force SQLite to open the underlying OS file descriptor immediately
                conn.execute("SELECT name FROM sqlite_master LIMIT 1;").fetchall()

                if not _IS_WINDOWS and linux_pre_fds is not None:
                    post_fds = _linux_snapshot_regular_fds()
                    new_fds = post_fds - linux_pre_fds
                    expected_dev, expected_ino = int(self._file_identity[0]), int(self._file_identity[1])
                    if not any(dev == expected_dev and ino == expected_ino for _, dev, ino in new_fds):
                        raise PermissionError(
                            "toctou_opened_fd_identity_mismatch: SQLite opened an unexpected inode (A->B->A swap detected)"
                        )

                post_id = _capture_file_identity(self._db_path, open_check=False)
                if post_id != self._file_identity:
                    raise PermissionError(
                        "toctou_file_identity_changed: staging DB file identity changed during connect"
                    )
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
            conn.execute("BEGIN IMMEDIATE;")
            try:
                existing_rows = conn.execute(
                    "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                ).fetchall()
                if existing_rows:
                    # Strictly inspect BEFORE PRAGMA journal_mode=WAL or ANY DDL -> 0 bytes modified on rejection!
                    _verify_existing_staging_schema_strict(conn)
                    conn.execute("COMMIT;")
                else:
                    # Fresh empty DB: initialize exact 6 tables, 12 triggers, meta row, and initial watermarks
                    for ddl in _EXPECTED_STAGING_TABLE_DDL.values():
                        conn.execute(ddl)
                    for trg_ddl in _EXPECTED_STAGING_TRIGGER_DDL.values():
                        conn.execute(trg_ddl)
                    now_ts = _utc_now_iso()
                    conn.execute(
                        "INSERT INTO w5_s5_ledger_meta (singleton_id, schema_version, schema_sha256, created_at) "
                        "VALUES (1, ?, ?, ?)",
                        (_W5_S5_STAGING_SCHEMA_VERSION, _EXPECTED_STAGING_SCHEMA_SHA256, now_ts),
                    )
                    conn.execute(
                        "INSERT INTO w5_s5_trust_watermarks "
                        "(singleton_id, highest_bundle_epoch, highest_revocation_seq, updated_at) "
                        "VALUES (1, 1, 1, ?)",
                        (now_ts,),
                    )
                    _verify_existing_staging_schema_strict(conn)
                    conn.execute("COMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise

            # Safe to enable WAL/FULL synchronous ONLY AFTER strict schema verification passed
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = FULL;")
            _verify_sqlite_sidecars_no_symlinks(self._db_path, open_check=False)
        finally:
            conn.close()

    def get_trust_watermarks(self) -> tuple[int, int]:
        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                _verify_existing_staging_schema_strict(conn)
                row = conn.execute(
                    "SELECT highest_bundle_epoch, highest_revocation_seq "
                    "FROM w5_s5_trust_watermarks WHERE singleton_id = 1"
                ).fetchone()
                conn.execute("COMMIT;")
                if row is None:
                    raise PermissionError("staging_watermark_missing: w5_s5_trust_watermarks singleton row missing")
                return int(row[0]), int(row[1])
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
        finally:
            conn.close()

    def advance_trust_watermarks(self, *, bundle_epoch: int, revocation_seq: int, updated_at: str) -> tuple[int, int]:
        ep = _validate_positive_int(bundle_epoch, "bundle_epoch")
        seq = _validate_positive_int(revocation_seq, "revocation_seq")
        _parse_iso_utc(updated_at, "updated_at")
        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                _verify_existing_staging_schema_strict(conn)
                row = conn.execute(
                    "SELECT highest_bundle_epoch, highest_revocation_seq "
                    "FROM w5_s5_trust_watermarks WHERE singleton_id = 1"
                ).fetchone()
                if row is None:
                    raise PermissionError("staging_watermark_missing")
                cur_ep, cur_seq = int(row[0]), int(row[1])
                if ep < cur_ep:
                    raise PermissionError(f"trust_bundle_epoch_rollback: {ep} < persisted {cur_ep}")
                if seq < cur_seq:
                    raise PermissionError(f"revocation_snapshot_rollback: {seq} < persisted {cur_seq}")
                new_ep = max(cur_ep, ep)
                new_seq = max(cur_seq, seq)
                if new_ep > cur_ep or new_seq > cur_seq:
                    conn.execute(
                        "UPDATE w5_s5_trust_watermarks "
                        "SET highest_bundle_epoch = ?, highest_revocation_seq = ?, updated_at = ? "
                        "WHERE singleton_id = 1",
                        (new_ep, new_seq, updated_at.strip()),
                    )
                conn.execute("COMMIT;")
                return new_ep, new_seq
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
        finally:
            conn.close()

    def record_proposal(
        self,
        *,
        proposal: Mapping[str, Any],
        envelope: Mapping[str, Any],
        recorded_at: str,
        bundle_epoch: int,
        revocation_seq: int,
    ) -> tuple[Mapping[str, Any], Mapping[str, Any], bool]:
        """Atomically persist immutable `T10` proposal & envelope in staging.

        Returns `(stored_proposal, stored_envelope, replayed)`:
        - Identical `(idempotency_key, canonical_digest)` replay returns the stored immutable records
          with `replayed=True` and ZERO duplicate rows.
        - Conflicting digest under the same `idempotency_key` or `proposal_id` fails closed (`PermissionError`).
        - If `proposal_version > 1`, atomically verifies `supersedes_proposal_id` and transitions the prior
          proposal `PROPOSAL_READY -> PROPOSAL_SUPERSEDED` without mutating any immutable column.
        """
        prop_plain = _unfreeze_for_json(proposal)
        env_plain = _unfreeze_for_json(envelope)
        _parse_iso_utc(recorded_at, "recorded_at")
        ep = _validate_positive_int(bundle_epoch, "bundle_epoch")
        seq = _validate_positive_int(revocation_seq, "revocation_seq")

        proposal_id = str(env_plain["proposal_id"])
        idempotency_key = str(env_plain["idempotency_key"])
        project_id = str(env_plain["project_id"])
        research_task_id = str(env_plain["research_task_id"])
        execution_id = str(env_plain["execution_id"])
        proposal_version = int(env_plain["proposal_version"])
        supersedes_id = env_plain["supersedes_proposal_id"]
        operation_kind = str(env_plain["operation_kind"])
        prop_jcs = str(env_plain["proposal_jcs_sha256"])
        prop_canon = str(env_plain["proposal_canonical_sha256"])
        env_digest = jcs_sha256(env_plain)
        canonical_record_digest = jcs_sha256(
            {
                "proposal_id": proposal_id,
                "proposal_jcs_sha256": prop_jcs,
                "proposal_canonical_sha256": prop_canon,
                "envelope_digest": env_digest,
            }
        )
        prop_json = json.dumps(prop_plain, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        env_json = json.dumps(env_plain, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                _verify_existing_staging_schema_strict(conn)

                # Monotonic watermark guard
                wm = conn.execute(
                    "SELECT highest_bundle_epoch, highest_revocation_seq "
                    "FROM w5_s5_trust_watermarks WHERE singleton_id = 1"
                ).fetchone()
                if wm is None:
                    raise PermissionError("staging_watermark_missing")
                cur_ep, cur_seq = int(wm[0]), int(wm[1])
                if ep < cur_ep:
                    raise PermissionError(f"trust_bundle_epoch_rollback: {ep} < persisted {cur_ep}")
                if seq < cur_seq:
                    raise PermissionError(f"revocation_snapshot_rollback: {seq} < persisted {cur_seq}")

                # 1. Check idempotency key first
                idem_row = conn.execute(
                    "SELECT scope, target_id, canonical_digest FROM w5_s5_idempotency_keys WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if idem_row is not None:
                    scope, target_id, stored_digest = str(idem_row[0]), str(idem_row[1]), str(idem_row[2])
                    if scope != "T10_PROPOSAL" or target_id != proposal_id or stored_digest != canonical_record_digest:
                        raise PermissionError(
                            f"idempotency_conflict: T10 idempotency_key {idempotency_key!r} already bound to "
                            f"different proposal/digest (existing target={target_id!r})"
                        )
                    p_row = conn.execute(
                        "SELECT proposal_json, envelope_json FROM w5_s5_proposals WHERE proposal_id = ?",
                        (proposal_id,),
                    ).fetchone()
                    if p_row is None:
                        raise PermissionError("staging_corrupted: idempotency key present without proposal row")
                    conn.execute("COMMIT;")
                    return (
                        _deep_freeze(parse_strict_json(str(p_row[0]))),
                        _deep_freeze(parse_strict_json(str(p_row[1]))),
                        True,
                    )

                # 2. Check proposal_id collision (different idempotency key reusing same proposal_id!)
                existing_pid = conn.execute(
                    "SELECT idempotency_key, envelope_digest FROM w5_s5_proposals WHERE proposal_id = ?",
                    (proposal_id,),
                ).fetchone()
                if existing_pid is not None:
                    raise PermissionError(
                        f"proposal_id_conflict: immutable proposal_id {proposal_id!r} already exists with "
                        f"different idempotency_key/envelope (mutating an existing proposal is forbidden; "
                        f"emit a new proposal_id with incremented proposal_version and supersedes_proposal_id)"
                    )

                # 3. Handle immutable versioning / supersession
                if proposal_version == 1:
                    if supersedes_id is not None:
                        raise PermissionError("proposal_version_1_cannot_supersede")
                else:
                    if not isinstance(supersedes_id, str) or not supersedes_id.strip():
                        raise PermissionError(
                            f"missing_supersedes_proposal_id: proposal_version {proposal_version} requires supersedes_proposal_id"
                        )
                    prior = conn.execute(
                        "SELECT project_id, proposal_version, lifecycle_status "
                        "FROM w5_s5_proposals WHERE proposal_id = ?",
                        (supersedes_id,),
                    ).fetchone()
                    if prior is None:
                        raise PermissionError(
                            f"unknown_superseded_proposal: supersedes_proposal_id {supersedes_id!r} not found in staging"
                        )
                    prior_proj, prior_ver, prior_status = str(prior[0]), int(prior[1]), str(prior[2])
                    if prior_proj != project_id:
                        raise PermissionError(
                            f"cross_project_supersession_forbidden: prior project {prior_proj!r} != {project_id!r}"
                        )
                    if prior_ver != proposal_version - 1:
                        raise PermissionError(
                            f"proposal_version_gap: expected prior version {proposal_version - 1}, got {prior_ver}"
                        )
                    if prior_status != "PROPOSAL_READY":
                        raise PermissionError(
                            f"cannot_supersede_closed_proposal: prior proposal {supersedes_id!r} is in state {prior_status!r}"
                        )
                    # Allowed one-way closure of prior proposal (immutable columns strictly untouched!)
                    conn.execute(
                        "UPDATE w5_s5_proposals "
                        "SET lifecycle_status = 'PROPOSAL_SUPERSEDED', "
                        "    closed_at = ?, "
                        "    closed_by_proposal_id = ?, "
                        "    close_reason = ? "
                        "WHERE proposal_id = ?",
                        (
                            recorded_at.strip(),
                            proposal_id,
                            f"superseded_by:{proposal_id}:v{proposal_version}",
                            supersedes_id,
                        ),
                    )

                # 4. Insert new immutable proposal & idempotency record + advance watermarks
                conn.execute(
                    "INSERT INTO w5_s5_proposals ("
                    "proposal_id, idempotency_key, project_id, research_task_id, execution_id, "
                    "proposal_version, supersedes_proposal_id, operation_kind, "
                    "proposal_jcs_sha256, proposal_canonical_sha256, envelope_digest, "
                    "proposal_json, envelope_json, created_at, expires_at, recorded_at, "
                    "lifecycle_status, closed_at, closed_by_proposal_id, close_reason"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PROPOSAL_READY', NULL, NULL, NULL)",
                    (
                        proposal_id,
                        idempotency_key,
                        project_id,
                        research_task_id,
                        execution_id,
                        proposal_version,
                        supersedes_id,
                        operation_kind,
                        prop_jcs,
                        prop_canon,
                        env_digest,
                        prop_json,
                        env_json,
                        str(env_plain["created_at"]),
                        str(env_plain["expires_at"]),
                        recorded_at.strip(),
                    ),
                )
                conn.execute(
                    "INSERT INTO w5_s5_idempotency_keys "
                    "(idempotency_key, scope, target_id, canonical_digest, recorded_at) "
                    "VALUES (?, 'T10_PROPOSAL', ?, ?, ?)",
                    (idempotency_key, proposal_id, canonical_record_digest, recorded_at.strip()),
                )
                if ep > cur_ep or seq > cur_seq:
                    conn.execute(
                        "UPDATE w5_s5_trust_watermarks "
                        "SET highest_bundle_epoch = ?, highest_revocation_seq = ?, updated_at = ? "
                        "WHERE singleton_id = 1",
                        (max(cur_ep, ep), max(cur_seq, seq), recorded_at.strip()),
                    )
                conn.execute("COMMIT;")
                return _deep_freeze(prop_plain), _deep_freeze(env_plain), False
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
        finally:
            conn.close()

    def close_proposal(
        self,
        *,
        proposal_id: str,
        new_status: str,
        closed_at: str,
        reason: str,
    ) -> None:
        """Transition a `PROPOSAL_READY` proposal to non-authoritative `PROPOSAL_EXPIRED` or `PROPOSAL_REVOKED`."""
        pid = _validate_nonempty_trimmed(proposal_id, "proposal_id")
        if new_status not in {"PROPOSAL_EXPIRED", "PROPOSAL_REVOKED"}:
            raise ValueError(f"new_status must be PROPOSAL_EXPIRED or PROPOSAL_REVOKED, got {new_status!r}")
        _parse_iso_utc(closed_at, "closed_at")
        clean_reason = _validate_nonempty_trimmed(reason, "reason")

        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                _verify_existing_staging_schema_strict(conn)
                row = conn.execute(
                    "SELECT lifecycle_status FROM w5_s5_proposals WHERE proposal_id = ?",
                    (pid,),
                ).fetchone()
                if row is None:
                    raise PermissionError(f"unknown_proposal: {pid!r}")
                if str(row[0]) != "PROPOSAL_READY":
                    raise PermissionError(
                        f"proposal_already_closed: {pid!r} is already in terminal staging status {row[0]!r}"
                    )
                conn.execute(
                    "UPDATE w5_s5_proposals "
                    "SET lifecycle_status = ?, closed_at = ?, close_reason = ? "
                    "WHERE proposal_id = ?",
                    (new_status, closed_at.strip(), clean_reason, pid),
                )
                conn.execute("COMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
        finally:
            conn.close()

    def get_proposal(self, proposal_id: str) -> Mapping[str, Any] | None:
        pid = _validate_nonempty_trimmed(proposal_id, "proposal_id")
        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                _verify_existing_staging_schema_strict(conn)
                row = conn.execute(
                    "SELECT proposal_id, idempotency_key, project_id, research_task_id, execution_id, "
                    "proposal_version, supersedes_proposal_id, operation_kind, "
                    "proposal_jcs_sha256, proposal_canonical_sha256, envelope_digest, "
                    "proposal_json, envelope_json, created_at, expires_at, recorded_at, "
                    "lifecycle_status, closed_at, closed_by_proposal_id, close_reason "
                    "FROM w5_s5_proposals WHERE proposal_id = ?",
                    (pid,),
                ).fetchone()
                conn.execute("COMMIT;")
                if row is None:
                    return None
                return _deep_freeze(
                    {
                        "proposal_id": str(row[0]),
                        "idempotency_key": str(row[1]),
                        "project_id": str(row[2]),
                        "research_task_id": str(row[3]),
                        "execution_id": str(row[4]),
                        "proposal_version": int(row[5]),
                        "supersedes_proposal_id": row[6],
                        "operation_kind": str(row[7]),
                        "proposal_jcs_sha256": str(row[8]),
                        "proposal_canonical_sha256": str(row[9]),
                        "envelope_digest": str(row[10]),
                        "proposal": parse_strict_json(str(row[11])),
                        "envelope": parse_strict_json(str(row[12])),
                        "created_at": str(row[13]),
                        "expires_at": str(row[14]),
                        "recorded_at": str(row[15]),
                        "lifecycle_status": str(row[16]),
                        "closed_at": row[17],
                        "closed_by_proposal_id": row[18],
                        "close_reason": row[19],
                    }
                )
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
        finally:
            conn.close()

    def count_proposals(self) -> int:
        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                _verify_existing_staging_schema_strict(conn)
                cnt = int(conn.execute("SELECT COUNT(*) FROM w5_s5_proposals").fetchone()[0])
                conn.execute("COMMIT;")
                return cnt
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
        finally:
            conn.close()

    def reserve_publication_inflight(
        self,
        *,
        authorization_id: str,
        nonce: str,
        t11_idempotency_key: str,
        proposal_id: str,
        project_id: str,
        canonical_publish_digest: str,
        reserved_at: str,
        bundle_epoch: int,
        revocation_seq: int,
    ) -> tuple[str, Mapping[str, Any] | None]:
        """Phase 1 (BEGIN IMMEDIATE): reserve single-use T11 grant or return idempotently replayed receipt.

        Returns:
        - `("RESERVED", None)` when a fresh `IN_FLIGHT_COMMITTING` reservation was atomically created.
        - `("REPLAYED_PUBLISHED", stored_receipt)` when `t11_idempotency_key` is already `PUBLISHED` with
          an identical `canonical_publish_digest` (under a fresh non-replayed `authorization_id`/`nonce`).
        Raises `PermissionError` fail-closed on:
        - reused `authorization_id` or `nonce` (`authorization_replay_detected`),
        - conflicting `canonical_publish_digest` (`publication_idempotency_conflict`),
        - concurrent `IN_FLIGHT_COMMITTING` reservation (`publication_already_in_flight`),
        - unknown or non-`PROPOSAL_READY` proposal, or watermark rollback.
        """
        auth_id = _validate_nonempty_trimmed(authorization_id, "authorization_id")
        clean_nonce = _validate_nonempty_trimmed(nonce, "nonce")
        idem_key = _validate_lower_hex(t11_idempotency_key, _SHA256_LOWER_RE, "t11_idempotency_key")
        pid = _validate_nonempty_trimmed(proposal_id, "proposal_id")
        proj = _validate_nonempty_trimmed(project_id, "project_id")
        pub_dig = _validate_lower_hex(canonical_publish_digest, _SHA256_LOWER_RE, "canonical_publish_digest")
        _parse_iso_utc(reserved_at, "reserved_at")
        ep = _validate_positive_int(bundle_epoch, "bundle_epoch")
        seq = _validate_positive_int(revocation_seq, "revocation_seq")

        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                _verify_existing_staging_schema_strict(conn)

                # Monotonic watermark guard
                wm = conn.execute(
                    "SELECT highest_bundle_epoch, highest_revocation_seq "
                    "FROM w5_s5_trust_watermarks WHERE singleton_id = 1"
                ).fetchone()
                if wm is None:
                    raise PermissionError("staging_watermark_missing")
                cur_ep, cur_seq = int(wm[0]), int(wm[1])
                if ep < cur_ep:
                    raise PermissionError(f"trust_bundle_epoch_rollback: {ep} < persisted {cur_ep}")
                if seq < cur_seq:
                    raise PermissionError(f"revocation_snapshot_rollback: {seq} < persisted {cur_seq}")

                # 1. Strict single-use authorization_id & nonce anti-replay check
                replay_row = conn.execute(
                    "SELECT authorization_id, nonce, status FROM w5_s5_publication_reservations "
                    "WHERE authorization_id = ? OR nonce = ? LIMIT 1",
                    (auth_id, clean_nonce),
                ).fetchone()
                if replay_row is not None:
                    raise PermissionError(
                        f"authorization_replay_detected: authorization_id/nonce already used "
                        f"(existing auth={replay_row[0]!r}, status={replay_row[2]!r})"
                    )

                # 2. Check existing committed or in-flight T11 reservations for this t11_idempotency_key
                existing_idem = conn.execute(
                    "SELECT scope, target_id, canonical_digest FROM w5_s5_idempotency_keys WHERE idempotency_key = ?",
                    (idem_key,),
                ).fetchone()
                if existing_idem is not None:
                    scope, target_id, stored_dig = str(existing_idem[0]), str(existing_idem[1]), str(existing_idem[2])
                    if scope != "T11_PUBLICATION" or target_id != pid or stored_dig != pub_dig:
                        raise PermissionError(
                            f"publication_idempotency_conflict: t11_idempotency_key {idem_key!r} already committed "
                            f"with different digest/target"
                        )
                    rec_row = conn.execute(
                        "SELECT receipt_json FROM w5_s5_publication_receipts WHERE t11_idempotency_key = ?",
                        (idem_key,),
                    ).fetchone()
                    if rec_row is None:
                        raise PermissionError("staging_corrupted: T11 idempotency key without receipt")
                    conn.execute("COMMIT;")
                    return "REPLAYED_PUBLISHED", _deep_freeze(parse_strict_json(str(rec_row[0])))

                inflight_row = conn.execute(
                    "SELECT authorization_id, status, canonical_publish_digest FROM w5_s5_publication_reservations "
                    "WHERE (t11_idempotency_key = ? OR proposal_id = ?) AND status = 'IN_FLIGHT_COMMITTING' LIMIT 1",
                    (idem_key, pid),
                ).fetchone()
                if inflight_row is not None:
                    raise PermissionError(
                        f"publication_already_in_flight: proposal {pid!r} already reserved by auth {inflight_row[0]!r}"
                    )

                # 3. Verify proposal exists in staging and is PROPOSAL_READY for this project
                p_row = conn.execute(
                    "SELECT project_id, lifecycle_status FROM w5_s5_proposals WHERE proposal_id = ?",
                    (pid,),
                ).fetchone()
                if p_row is None:
                    raise PermissionError(f"proposal_not_in_staging: {pid!r}")
                if str(p_row[0]) != proj:
                    raise PermissionError(
                        f"cross_project_publication_rejected: proposal project {p_row[0]!r} != {proj!r}"
                    )
                if str(p_row[1]) != "PROPOSAL_READY":
                    raise PermissionError(
                        f"proposal_not_ready: {pid!r} is in staging status {p_row[1]!r}"
                    )

                # 4. Insert IN_FLIGHT_COMMITTING reservation & advance watermarks
                conn.execute(
                    "INSERT INTO w5_s5_publication_reservations ("
                    "authorization_id, nonce, t11_idempotency_key, proposal_id, project_id, "
                    "canonical_publish_digest, status, reserved_at, finalized_at, final_reason"
                    ") VALUES (?, ?, ?, ?, ?, ?, 'IN_FLIGHT_COMMITTING', ?, NULL, NULL)",
                    (auth_id, clean_nonce, idem_key, pid, proj, pub_dig, reserved_at.strip()),
                )
                if ep > cur_ep or seq > cur_seq:
                    conn.execute(
                        "UPDATE w5_s5_trust_watermarks "
                        "SET highest_bundle_epoch = ?, highest_revocation_seq = ?, updated_at = ? "
                        "WHERE singleton_id = 1",
                        (max(cur_ep, ep), max(cur_seq, seq), reserved_at.strip()),
                    )
                conn.execute("COMMIT;")
                return "RESERVED", None
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
        finally:
            conn.close()

    def finalize_publication_published(
        self,
        *,
        authorization_id: str,
        t11_idempotency_key: str,
        proposal_id: str,
        project_id: str,
        canonical_publish_digest: str,
        receipt: Mapping[str, Any],
        finalized_at: str,
        reason: str = "authoritative_upkb_committed",
    ) -> Mapping[str, Any]:
        """Phase 3 (BEGIN IMMEDIATE): transition IN_FLIGHT_COMMITTING -> PUBLISHED and store signed receipt."""
        auth_id = _validate_nonempty_trimmed(authorization_id, "authorization_id")
        idem_key = _validate_lower_hex(t11_idempotency_key, _SHA256_LOWER_RE, "t11_idempotency_key")
        pid = _validate_nonempty_trimmed(proposal_id, "proposal_id")
        proj = _validate_nonempty_trimmed(project_id, "project_id")
        pub_dig = _validate_lower_hex(canonical_publish_digest, _SHA256_LOWER_RE, "canonical_publish_digest")
        _parse_iso_utc(finalized_at, "finalized_at")
        clean_reason = _validate_nonempty_trimmed(reason, "reason")
        rec_plain = _unfreeze_for_json(receipt)
        rec_id = _validate_nonempty_trimmed(rec_plain["receipt_id"], "receipt.receipt_id")
        rec_dig = jcs_sha256(rec_plain)
        rec_json = json.dumps(rec_plain, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                _verify_existing_staging_schema_strict(conn)
                res_row = conn.execute(
                    "SELECT status, t11_idempotency_key, proposal_id, project_id, canonical_publish_digest "
                    "FROM w5_s5_publication_reservations WHERE authorization_id = ?",
                    (auth_id,),
                ).fetchone()
                if res_row is None:
                    raise PermissionError(f"unknown_publication_reservation: {auth_id!r}")
                st, r_idem, r_pid, r_proj, r_dig = (
                    str(res_row[0]),
                    str(res_row[1]),
                    str(res_row[2]),
                    str(res_row[3]),
                    str(res_row[4]),
                )
                if r_idem != idem_key or r_pid != pid or r_proj != proj or r_dig != pub_dig:
                    raise PermissionError("publication_reservation_binding_mismatch")
                if st == "PUBLISHED":
                    existing = conn.execute(
                        "SELECT receipt_json FROM w5_s5_publication_receipts WHERE authorization_id = ?",
                        (auth_id,),
                    ).fetchone()
                    conn.execute("COMMIT;")
                    if existing is None:
                        raise PermissionError("staging_corrupted: PUBLISHED reservation missing receipt")
                    return _deep_freeze(parse_strict_json(str(existing[0])))
                if st != "IN_FLIGHT_COMMITTING":
                    raise PermissionError(f"cannot_finalize_publication: reservation is {st!r}")

                conn.execute(
                    "UPDATE w5_s5_publication_reservations "
                    "SET status = 'PUBLISHED', finalized_at = ?, final_reason = ? "
                    "WHERE authorization_id = ?",
                    (finalized_at.strip(), clean_reason, auth_id),
                )
                conn.execute(
                    "INSERT INTO w5_s5_publication_receipts ("
                    "receipt_id, t11_idempotency_key, proposal_id, authorization_id, project_id, "
                    "receipt_digest, receipt_json, recorded_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (rec_id, idem_key, pid, auth_id, proj, rec_dig, rec_json, finalized_at.strip()),
                )
                conn.execute(
                    "INSERT INTO w5_s5_idempotency_keys "
                    "(idempotency_key, scope, target_id, canonical_digest, recorded_at) "
                    "VALUES (?, 'T11_PUBLICATION', ?, ?, ?)",
                    (idem_key, pid, pub_dig, finalized_at.strip()),
                )
                conn.execute("COMMIT;")
                return _deep_freeze(rec_plain)
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
        finally:
            conn.close()

    def finalize_publication_aborted(
        self,
        *,
        authorization_id: str,
        finalized_at: str,
        reason: str,
    ) -> None:
        """Transition an `IN_FLIGHT_COMMITTING` reservation to `BURNED_ABORTED` (burning the single-use grant)."""
        auth_id = _validate_nonempty_trimmed(authorization_id, "authorization_id")
        _parse_iso_utc(finalized_at, "finalized_at")
        clean_reason = _validate_nonempty_trimmed(reason, "reason")

        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                _verify_existing_staging_schema_strict(conn)
                row = conn.execute(
                    "SELECT status FROM w5_s5_publication_reservations WHERE authorization_id = ?",
                    (auth_id,),
                ).fetchone()
                if row is None:
                    raise PermissionError(f"unknown_publication_reservation: {auth_id!r}")
                if str(row[0]) == "BURNED_ABORTED":
                    conn.execute("COMMIT;")
                    return
                if str(row[0]) != "IN_FLIGHT_COMMITTING":
                    raise PermissionError(f"cannot_abort_reservation: reservation is {row[0]!r}")
                conn.execute(
                    "UPDATE w5_s5_publication_reservations "
                    "SET status = 'BURNED_ABORTED', finalized_at = ?, final_reason = ? "
                    "WHERE authorization_id = ?",
                    (finalized_at.strip(), clean_reason, auth_id),
                )
                conn.execute("COMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
        finally:
            conn.close()

    def list_inflight_publications(self) -> tuple[Mapping[str, Any], ...]:
        """Return all `IN_FLIGHT_COMMITTING` reservations for deterministic crash recovery."""
        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                _verify_existing_staging_schema_strict(conn)
                rows = conn.execute(
                    "SELECT authorization_id, nonce, t11_idempotency_key, proposal_id, project_id, "
                    "canonical_publish_digest, status, reserved_at "
                    "FROM w5_s5_publication_reservations WHERE status = 'IN_FLIGHT_COMMITTING' ORDER BY seq ASC"
                ).fetchall()
                conn.execute("COMMIT;")
                return tuple(
                    _deep_freeze(
                        {
                            "authorization_id": str(r[0]),
                            "nonce": str(r[1]),
                            "t11_idempotency_key": str(r[2]),
                            "proposal_id": str(r[3]),
                            "project_id": str(r[4]),
                            "canonical_publish_digest": str(r[5]),
                            "status": str(r[6]),
                            "reserved_at": str(r[7]),
                        }
                    )
                    for r in rows
                )
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
        finally:
            conn.close()

    def get_publication_reservation(self, authorization_id: str) -> Mapping[str, Any] | None:
        auth_id = _validate_nonempty_trimmed(authorization_id, "authorization_id")
        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                _verify_existing_staging_schema_strict(conn)
                r = conn.execute(
                    "SELECT authorization_id, nonce, t11_idempotency_key, proposal_id, project_id, "
                    "canonical_publish_digest, status, reserved_at, finalized_at, final_reason "
                    "FROM w5_s5_publication_reservations WHERE authorization_id = ?",
                    (auth_id,),
                ).fetchone()
                conn.execute("COMMIT;")
                if r is None:
                    return None
                return _deep_freeze(
                    {
                        "authorization_id": str(r[0]),
                        "nonce": str(r[1]),
                        "t11_idempotency_key": str(r[2]),
                        "proposal_id": str(r[3]),
                        "project_id": str(r[4]),
                        "canonical_publish_digest": str(r[5]),
                        "status": str(r[6]),
                        "reserved_at": str(r[7]),
                        "finalized_at": r[8],
                        "final_reason": r[9],
                    }
                )
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
        finally:
            conn.close()

    def get_publication_receipt(self, t11_idempotency_key: str) -> Mapping[str, Any] | None:
        idem_key = _validate_lower_hex(t11_idempotency_key, _SHA256_LOWER_RE, "t11_idempotency_key")
        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                _verify_existing_staging_schema_strict(conn)
                r = conn.execute(
                    "SELECT receipt_json FROM w5_s5_publication_receipts WHERE t11_idempotency_key = ?",
                    (idem_key,),
                ).fetchone()
                conn.execute("COMMIT;")
                if r is None:
                    return None
                return _deep_freeze(parse_strict_json(str(r[0])))
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# 5. Result Dataclasses & Validation Helpers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class KnowledgeProposalResult:
    """Recursively deep-frozen result of `KnowledgeProposalEngine.create_proposal()`."""

    proposal_id: str
    proposal_version: int
    supersedes_proposal_id: str | None
    idempotency_key: str
    operation_kind: str
    proposal_jcs_sha256: str
    proposal_canonical_sha256: str
    envelope_digest: str
    knowledge_write_proposal: Mapping[str, Any]
    proposal_envelope: Mapping[str, Any]
    proposed_transition: str
    state_committed: bool
    authoritative_upkb_written: bool
    replayed: bool


@dataclass(frozen=True)
class VerifiedKnowledgeProposalResult:
    """Recursively deep-frozen result of `ProposalEnvelopeVerifier.verify()`."""

    proposal_id: str
    proposal_version: int
    supersedes_proposal_id: str | None
    project_id: str
    research_task_id: str
    execution_id: str
    operation_kind: str
    expected_active_version: int
    expected_active_assertion_id: str | None
    target_status: str
    target_category: str
    idempotency_key: str
    proposal_jcs_sha256: str
    proposal_canonical_sha256: str
    envelope_digest: str
    proposal_author_id: str
    proposal_author_key_id: str
    attestation_id: str
    critic_report_id: str
    evidence_digest: str
    created_at: str
    expires_at: str
    knowledge_write_proposal: Mapping[str, Any]
    proposal_envelope: Mapping[str, Any]
    state_committed: bool
    authoritative_upkb_written: bool


def _validate_assertion_candidate_and_operation(
    *,
    assertion_candidate: Any,
    operation_kind: str,
    expected_active_version: int,
    expected_active_assertion_id: str | None,
    target_status: str,
    target_category: str,
) -> dict[str, Any]:
    if operation_kind not in VALID_OPERATION_KINDS:
        raise PermissionError(
            f"unallowlisted_operation_kind: {operation_kind!r} not in {sorted(VALID_OPERATION_KINDS)}"
        )
    if isinstance(expected_active_version, bool) or not isinstance(expected_active_version, int) or expected_active_version < 0:
        raise ValueError(f"expected_active_version must be int >= 0, got {expected_active_version!r}")

    if not isinstance(assertion_candidate, Mapping):
        raise ValueError("assertion_candidate must be a JSON object")
    cand = _unfreeze_for_json(assertion_candidate)
    extra_keys = set(cand.keys()) - _ASSERTION_CANDIDATE_KEYS
    missing_keys = _ASSERTION_CANDIDATE_REQUIRED_KEYS - set(cand.keys())
    if extra_keys or missing_keys:
        raise ValueError(
            f"assertion_candidate key mismatch (missing={sorted(missing_keys)}, extra={sorted(extra_keys)})"
        )

    subject = _validate_nonempty_trimmed(cand["subject"], "assertion_candidate.subject")
    predicate = _validate_nonempty_trimmed(cand["predicate"], "assertion_candidate.predicate")
    object_value = _validate_nonempty_trimmed(cand["object_value"], "assertion_candidate.object_value")
    layer = str(cand["layer"])
    if layer not in VALID_WORLD_LAYERS:
        raise ValueError(f"invalid assertion_candidate.layer: {layer!r}")
    version = _validate_positive_int(cand["version"], "assertion_candidate.version")
    confidence = _validate_finite_num(cand["confidence"], "assertion_candidate.confidence", allow_zero=True)
    uncertainty = _validate_finite_num(cand["uncertainty"], "assertion_candidate.uncertainty", allow_zero=True)
    if not (0.0 <= confidence <= 1.0) or not (0.0 <= uncertainty <= 1.0):
        raise ValueError("assertion_candidate.confidence and uncertainty must be within [0.0, 1.0]")
    _parse_iso_utc(cand["valid_time"], "assertion_candidate.valid_time")
    _parse_iso_utc(cand["observed_time"], "assertion_candidate.observed_time")

    supersedes_assertion_id = cand.get("supersedes_assertion_id")
    if supersedes_assertion_id is not None:
        supersedes_assertion_id = _validate_nonempty_trimmed(
            supersedes_assertion_id, "assertion_candidate.supersedes_assertion_id"
        )

    if target_status not in VALID_TARGET_STATUSES:
        raise ValueError(f"invalid target_status: {target_status!r}")
    expected_cat = EPISTEMIC_STATUS_TO_CATEGORY[target_status]
    if target_category != expected_cat:
        raise PermissionError(
            f"epistemic_category_mismatch: target_status={target_status!r} requires "
            f"target_category={expected_cat!r}, got {target_category!r}"
        )

    if operation_kind == "ASSERT_NEW":
        if expected_active_version != 0 or expected_active_assertion_id is not None:
            raise ValueError("ASSERT_NEW requires expected_active_version==0 and expected_active_assertion_id=None")
        if version != 1:
            raise ValueError("ASSERT_NEW requires assertion_candidate.version == 1")
        if supersedes_assertion_id is not None:
            raise ValueError("ASSERT_NEW forbids assertion_candidate.supersedes_assertion_id")
        if target_status == "retracted":
            raise PermissionError("ASSERT_NEW cannot target status='retracted'")
    elif operation_kind == "SUPERSEDE_REVISION":
        if expected_active_version < 1 or expected_active_assertion_id is None:
            raise ValueError(
                "SUPERSEDE_REVISION requires expected_active_version >= 1 and non-empty expected_active_assertion_id"
            )
        exp_aid = _validate_nonempty_trimmed(expected_active_assertion_id, "expected_active_assertion_id")
        if version != expected_active_version + 1:
            raise ValueError(
                f"SUPERSEDE_REVISION requires version == expected_active_version + 1 "
                f"({expected_active_version + 1}), got {version}"
            )
        if supersedes_assertion_id != exp_aid:
            raise ValueError(
                f"SUPERSEDE_REVISION requires assertion_candidate.supersedes_assertion_id == "
                f"expected_active_assertion_id ({exp_aid!r}), got {supersedes_assertion_id!r}"
            )
        if target_status == "retracted":
            raise PermissionError("SUPERSEDE_REVISION cannot target status='retracted' (use COMPENSATE_RETRACT)")
    elif operation_kind == "COMPENSATE_RETRACT":
        if expected_active_version < 1 or expected_active_assertion_id is None:
            raise ValueError(
                "COMPENSATE_RETRACT requires expected_active_version >= 1 and non-empty expected_active_assertion_id"
            )
        exp_aid = _validate_nonempty_trimmed(expected_active_assertion_id, "expected_active_assertion_id")
        if version != expected_active_version + 1:
            raise ValueError(
                f"COMPENSATE_RETRACT requires version == expected_active_version + 1 "
                f"({expected_active_version + 1}), got {version}"
            )
        if supersedes_assertion_id != exp_aid:
            raise ValueError(
                f"COMPENSATE_RETRACT requires assertion_candidate.supersedes_assertion_id == "
                f"expected_active_assertion_id ({exp_aid!r}), got {supersedes_assertion_id!r}"
            )
        if target_status != "retracted" or target_category != "retracted":
            raise PermissionError("COMPENSATE_RETRACT requires target_status='retracted' and target_category='retracted'")

    clean_cand: dict[str, Any] = {
        "subject": subject,
        "predicate": predicate,
        "object_value": object_value,
        "layer": layer,
        "version": version,
        "confidence": float(confidence),
        "uncertainty": float(uncertainty),
        "valid_time": str(cand["valid_time"]).strip(),
        "observed_time": str(cand["observed_time"]).strip(),
    }
    if "supersedes_assertion_id" in cand:
        clean_cand["supersedes_assertion_id"] = supersedes_assertion_id
    return clean_cand


def _extract_verified_empirical_basis(
    *,
    output_artifacts: Mapping[str, bytes] | None,
    source_epistemic_basis: str | None,
) -> str:
    """Resolve empirical epistemic basis from verified output artifacts (`metrics_output.json`) and/or caller basis.

    If `metrics_output.json` is present in verified `output_artifacts` and contains `claimed_epistemic_status`,
    any caller-provided `source_epistemic_basis` MUST agree with it (fail-closed on escalation mismatch).
    """
    artifact_basis: str | None = None
    if output_artifacts is not None:
        for fname in ("experiment_metrics_output.json", "metrics_output.json", "metrics.json"):
            if fname in output_artifacts:
                try:
                    parsed = parse_strict_json(output_artifacts[fname].decode("utf-8"))
                except Exception:
                    parsed = None
                if isinstance(parsed, Mapping) and isinstance(parsed.get("claimed_epistemic_status"), str):
                    raw_b = str(parsed["claimed_epistemic_status"]).strip()
                    if raw_b == "fact":
                        raw_b = "observed"
                    if raw_b in VALID_EMPIRICAL_BASES:
                        artifact_basis = raw_b
                        break

    if source_epistemic_basis is not None:
        clean_caller = _validate_nonempty_trimmed(source_epistemic_basis, "source_epistemic_basis")
        if clean_caller not in VALID_EMPIRICAL_BASES:
            raise ValueError(f"invalid source_epistemic_basis: {source_epistemic_basis!r}")
        if artifact_basis is not None and clean_caller != artifact_basis:
            raise PermissionError(
                f"epistemic_basis_mismatch: caller claimed source_epistemic_basis={clean_caller!r} "
                f"but verified output artifact recorded {artifact_basis!r}"
            )
        return clean_caller

    if artifact_basis is not None:
        return artifact_basis
    return "inferred"


def _validate_source_lineage_exact(
    *, source_lineage: list[str] | tuple[str, ...], evidence_bundle: Mapping[str, Any]
) -> list[str]:
    if not isinstance(source_lineage, (list, tuple)) or not source_lineage:
        raise ValueError("source_lineage must be a non-empty list/tuple of source IDs")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in source_lineage:
        sid = _validate_nonempty_trimmed(item, "source_lineage item")
        if sid in seen:
            raise ValueError(f"duplicate source_lineage entry: {sid!r}")
        seen.add(sid)
        cleaned.append(sid)

    bundle_sources = evidence_bundle.get("sources")
    if not isinstance(bundle_sources, (list, tuple)) or not bundle_sources:
        raise PermissionError("evidence_bundle_missing_sources")
    expected_ids = sorted(
        _validate_nonempty_trimmed(src["source_id"], "evidence_bundle.sources[].source_id")
        for src in bundle_sources
        if isinstance(src, Mapping)
    )
    if sorted(cleaned) != expected_ids:
        raise PermissionError(
            f"source_lineage_mismatch: proposal source_lineage {sorted(cleaned)!r} != "
            f"EvidenceBundle.sources[] {expected_ids!r}"
        )
    return sorted(cleaned)


# ---------------------------------------------------------------------------
# 6. KnowledgeProposalEngine (T10 — Exclusive Trusted Clock, Proposal-Only)
# ---------------------------------------------------------------------------


class KnowledgeProposalEngine:
    """W5-S5-A `T10` Proposal Engine emitting proposal-only `KnowledgeWriteProposal v1` + signed `KnowledgeProposalEnvelope v1`.

    Hard invariants:
    - Exclusive internal trusted clock (`self._clock()` ONLY; ZERO caller-supplied timestamp/skew overrides).
    - Independently re-verifies upstream `W5-S4` `VERIFIED_PROPOSAL` before emitting any proposal.
    - Enforces `proposal_only=True`, `state_committed=False`, `authoritative_upkb_written=False`.
    - NEVER writes to authoritative UPKB SQL Core (`0001–0006`).
    """

    def __init__(
        self,
        *,
        proposal_author_id: str,
        proposal_author_private_key_seed_hex: str,
        trust_bundle: W5S5TrustBundle,
        pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
        policy: ProposalPolicy,
        verification_gate_policy: VerificationGatePolicy,
        expected_critic_policy_digest: str,
        expected_critic_code_revision: str,
        expected_evaluator_config_digest: str,
        staging_store: W5S5PublicationStagingStore,
        clock: Callable[[], str] = _utc_now_iso,
        min_bundle_epoch: int = 1,
        min_revocation_seq: int = 1,
        require_production_crypto: bool = False,
    ) -> None:
        self._proposal_author_id = validate_canonical_agent_id(
            proposal_author_id, "proposal_author_id", forbid_placeholders=True
        )
        self._seed_hex = _validate_lower_hex(
            proposal_author_private_key_seed_hex, _SHA256_LOWER_RE, "proposal_author_private_key_seed_hex"
        )
        self._pubkey_hex = _ed25519_public_key_from_seed(bytes.fromhex(self._seed_hex)).hex()
        self._proposal_author_key_id = derive_key_id(self._pubkey_hex)

        if not isinstance(trust_bundle, W5S5TrustBundle):
            raise TypeError("trust_bundle must be a W5S5TrustBundle")
        if not isinstance(policy, ProposalPolicy):
            raise TypeError("policy must be a ProposalPolicy")
        if not isinstance(verification_gate_policy, VerificationGatePolicy):
            raise TypeError("verification_gate_policy must be a VerificationGatePolicy")
        if not callable(clock):
            raise TypeError("clock must be callable")
        if not isinstance(staging_store, W5S5PublicationStagingStore):
            raise TypeError(
                "staging_store is mandatory for T10 KnowledgeProposalEngine and must be a W5S5PublicationStagingStore"
            )

        self._trust_bundle = trust_bundle
        self._pinned_roots = _freeze_root_key_map(pinned_trust_root_pubkeys, "pinned_trust_root_pubkeys")
        self._policy = policy
        self._verification_gate_policy = verification_gate_policy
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
        self._staging_store = staging_store
        self._require_production_crypto = bool(require_production_crypto)
        self._last_clock_dt: datetime | None = None

    @property
    def proposal_author_id(self) -> str:
        return self._proposal_author_id

    @property
    def proposal_author_key_id(self) -> str:
        return self._proposal_author_key_id

    @property
    def policy(self) -> ProposalPolicy:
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
                f"clock_regression: proposal engine clock moved backwards from "
                f"{self._last_clock_dt.isoformat()} to {dt.isoformat()}"
            )
        self._last_clock_dt = dt
        return raw.strip(), dt

    def _assert_local_trust(self, *, proposal_id: str | None = None) -> tuple[str, datetime]:
        now_ts, now_dt = self._read_trusted_clock()
        st_ep, st_seq = self._staging_store.get_trust_watermarks()
        min_ep = max(self._min_bundle_epoch, st_ep)
        min_seq = max(self._min_revocation_seq, st_seq)

        self._trust_bundle.assert_fresh_and_authenticated(
            reference_time=now_ts,
            pinned_trust_root_pubkeys=self._pinned_roots,
            min_bundle_epoch=min_ep,
            min_revocation_seq=min_seq,
            max_future_skew_seconds=self._policy.max_future_skew_s,
            require_production_crypto=self._require_production_crypto,
        )
        pinned_pub = self._trust_bundle.resolve_proposal_author_pubkey(
            proposal_author_id=self._proposal_author_id,
            key_id=self._proposal_author_key_id,
            proposal_id=proposal_id,
        )
        if pinned_pub != self._pubkey_hex:
            raise PermissionError(
                "TRUST_ANCHOR_UNAUTHENTICATED: proposal_author private key does not match externally pinned pubkey"
            )
        return now_ts, now_dt

    def create_proposal(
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
        assertion_candidate: Mapping[str, Any],
        target_status: str,
        target_category: str,
        source_lineage: list[str] | tuple[str, ...],
        operation_kind: str = "ASSERT_NEW",
        expected_active_version: int = 0,
        expected_active_assertion_id: str | None = None,
        proposal_version: int = 1,
        supersedes_proposal_id: str | None = None,
        reason: str = "Verified W5-S4 scientific outcome staged as T10 proposal",
        risk_tier: str = "low",
        affects_downstream_rules: bool = False,
        ttl_seconds: float | None = None,
        proposal_id: str | None = None,
        source_epistemic_basis: str | None = None,
        input_artifacts: Mapping[str, bytes] | None = None,
        output_artifacts: Mapping[str, bytes] | None = None,
        expected_prebound_critic_id: str | None = None,
        extra_upstream_participant_ids: tuple[str, ...] | list[str] | frozenset[str] = (),
        task_evidence_v2_context: Any = None,
    ) -> KnowledgeProposalResult:
        """Independently verify S4 `VERIFIED` execution and emit signed `T10` proposal in isolated staging.

        Accepts ZERO caller-supplied `reference_time`, `trusted_clock_dt`, or skew overrides.
        """
        # Step 0: Local trust, monotonic clock & watermark verification (unauthenticated local abort on failure)
        now_ts, now_dt = self._assert_local_trust()

        # Step 1: Full independent S4 verification using exclusive internal clock snapshot
        s4_verifier = VerificationDecisionVerifier(
            trust_bundle=self._trust_bundle.s4_trust_bundle,
            pinned_trust_root_pubkeys=self._pinned_roots,
            policy=self._verification_gate_policy,
            expected_critic_policy_digest=self._expected_critic_policy_digest,
            expected_critic_code_revision=self._expected_critic_code_revision,
            expected_evaluator_config_digest=self._expected_evaluator_config_digest,
            clock=lambda: now_ts,
            min_bundle_epoch=1,
            min_revocation_seq=1,
            require_production_crypto=self._require_production_crypto,
        )
        verified_s4: VerifiedVerificationDecisionResult = s4_verifier.verify(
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

        # Step 2: Strict S4 VERIFIED_PROPOSAL gate (S5-07 — reject REJECTED/CHALLENGE/ABSTAIN/REFUSED)
        if (
            verified_s4.decision_kind != "VERIFIED_PROPOSAL"
            or verified_s4.verdict != "VERIFIED"
            or verified_s4.epistemic_outcome != "VERIFIED"
            or verified_s4.critic_recommendation != "APPROVE_FOR_VERIFICATION"
            or verified_s4.verification_attestation is None
            or verified_s4.attestation_id is None
            or verified_s4.critic_report_id is None
            or verified_s4.verified_at is None
        ):
            raise PermissionError(
                f"s4_not_verified: T10 proposal requires S4 VERIFIED_PROPOSAL; "
                f"got decision_kind={verified_s4.decision_kind!r}, verdict={verified_s4.verdict!r}, "
                f"epistemic_outcome={verified_s4.epistemic_outcome!r}, "
                f"critic_recommendation={verified_s4.critic_recommendation!r}"
            )

        att = _unfreeze_for_json(verified_s4.verification_attestation)
        dec_env = _unfreeze_for_json(verified_s4.decision_envelope)
        if att.get("verdict") != "VERIFIED":
            raise PermissionError(f"s4_attestation_not_verified: verdict={att.get('verdict')!r}")

        # Step 3: Cross-role identity disjointness of proposal_author_id against S3/S4 runtime identities
        pa_low = self._proposal_author_id.lower()
        id_proof = dec_env.get("identity_disjointness_proof") or {}
        runtime_other_ids: list[tuple[str, str]] = [
            ("verifier_agent_id", str(att["verifier_agent_id"])),
            ("critic_id", str((critic_review_envelope or {}).get("reviewer_identity", ""))),
            ("execution_receipt.executor_id", str(execution_receipt.get("executor_id", ""))),
            ("manifest.attestor_id", str(manifest.get("attestor_id", ""))),
            ("recording_provenance.recording_actor_id", str(recording_provenance.get("recording_actor_id", ""))),
        ]
        if isinstance(id_proof, Mapping):
            for k in (
                "verifier_agent_id",
                "critic_agent_id",
                "executor_agent_id",
                "attestor_agent_id",
                "provenance_issuer_id",
                "recording_actor_id",
            ):
                if isinstance(id_proof.get(k), str):
                    runtime_other_ids.append((f"id_proof.{k}", str(id_proof[k])))
            for i, sa in enumerate(id_proof.get("source_actor_ids", ()) or ()):
                if isinstance(sa, str):
                    runtime_other_ids.append((f"id_proof.source_actor_ids[{i}]", sa))
        for i, extra_id in enumerate(extra_upstream_participant_ids):
            if isinstance(extra_id, str):
                runtime_other_ids.append((f"extra_upstream[{i}]", extra_id))
        for label, other_id in runtime_other_ids:
            if other_id.strip() and pa_low == other_id.strip().lower():
                raise PermissionError(
                    f"proposal_author_role_collision: proposal_author_id {self._proposal_author_id!r} "
                    f"collides with {label}={other_id!r}"
                )

        # Step 4: Project isolation, policy checks, epistemic W5-C15 guard & source_lineage binding
        project_id = str(verified_s4.project_id)
        research_task_id = str(verified_s4.research_task_id)
        if str(research_task["project_id"]) != project_id or str(evidence_bundle["project_id"]) != project_id:
            raise PermissionError("cross_project_proposal_rejected: project_id mismatch across upstream contracts")

        if target_status not in self._policy.allowed_target_statuses:
            raise PermissionError(
                f"target_status_disallowed_by_policy: {target_status!r} not in allowed_target_statuses"
            )
        clean_cand = _validate_assertion_candidate_and_operation(
            assertion_candidate=assertion_candidate,
            operation_kind=operation_kind,
            expected_active_version=expected_active_version,
            expected_active_assertion_id=expected_active_assertion_id,
            target_status=target_status,
            target_category=target_category,
        )

        # W5-C15 epistemic non-escalation guard
        empirical_basis = _extract_verified_empirical_basis(
            output_artifacts=output_artifacts,
            source_epistemic_basis=source_epistemic_basis,
        )
        if target_category == "fact" and empirical_basis not in _EMPIRICAL_FACT_BASES:
            raise PermissionError(
                f"epistemic_escalation_forbidden: W5-C15 forbids promoting empirical basis "
                f"{empirical_basis!r} to target_category='fact' (target_status={target_status!r}); "
                f"empirical basis must be in {sorted(_EMPIRICAL_FACT_BASES)}"
            )

        clean_lineage = _validate_source_lineage_exact(
            source_lineage=source_lineage,
            evidence_bundle=evidence_bundle,
        )

        prop_ver = _validate_positive_int(proposal_version, "proposal_version")
        if prop_ver == 1:
            if supersedes_proposal_id is not None:
                raise ValueError("proposal_version == 1 must have supersedes_proposal_id=None")
            clean_supersedes_pid: str | None = None
        else:
            clean_supersedes_pid = _validate_nonempty_trimmed(supersedes_proposal_id, "supersedes_proposal_id")
            if not _PROPOSAL_ID_RE.fullmatch(clean_supersedes_pid):
                raise ValueError(f"invalid supersedes_proposal_id: {clean_supersedes_pid!r}")

        clean_reason = _validate_nonempty_trimmed(reason, "reason")
        if risk_tier not in VALID_RISK_TIERS:
            raise ValueError(f"invalid risk_tier: {risk_tier!r}")
        if not isinstance(affects_downstream_rules, bool):
            raise TypeError("affects_downstream_rules must be a bool")

        eff_ttl = (
            self._policy.max_proposal_age_s
            if ttl_seconds is None
            else _validate_finite_num(ttl_seconds, "ttl_seconds", allow_zero=False)
        )
        if eff_ttl > self._policy.max_proposal_age_s:
            raise ValueError(
                f"ttl_seconds {eff_ttl} exceeds policy.max_proposal_age_s {self._policy.max_proposal_age_s}"
            )

        # Causal timestamp guard: proposal created_at cannot predate attestation.verified_at beyond skew
        verified_dt = _parse_iso_utc(verified_s4.verified_at, "attestation.verified_at")
        if (verified_dt - now_dt).total_seconds() > self._policy.max_cross_domain_clock_skew_s:
            raise PermissionError(
                f"causal_timestamp_violation: proposal clock {now_ts} precedes attestation.verified_at {verified_s4.verified_at}"
            )

        # Step 5: Deterministic or validated proposal_id, then pre-sign trust & revocation re-check
        evidence_digest = str(att["evidence_digest"])
        if proposal_id is None:
            pid_seed = jcs_sha256(
                {
                    "project_id": project_id,
                    "research_task_id": research_task_id,
                    "execution_id": verified_s4.execution_id,
                    "attestation_id": verified_s4.attestation_id,
                    "operation_kind": operation_kind,
                    "proposal_version": prop_ver,
                    "supersedes_proposal_id": clean_supersedes_pid,
                    "assertion_candidate": clean_cand,
                    "target_status": target_status,
                    "target_category": target_category,
                    "source_lineage": clean_lineage,
                }
            )
            clean_pid = f"KP-{pid_seed[:16].upper()}"
        else:
            clean_pid = _validate_nonempty_trimmed(proposal_id, "proposal_id")
            if not _PROPOSAL_ID_RE.fullmatch(clean_pid):
                raise ValueError(f"invalid proposal_id: {clean_pid!r}")
        if clean_supersedes_pid is not None and clean_pid == clean_supersedes_pid:
            raise ValueError("proposal_id cannot equal supersedes_proposal_id")

        # Atomic pre-sign trust, watermark & revocation re-check (including checking proposal_id revocation!)
        sign_ts, sign_dt = self._assert_local_trust(proposal_id=clean_pid)
        expires_dt = sign_dt + timedelta(seconds=eff_ttl)
        expires_at = expires_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")

        # Step 6: Build & strictly validate frozen KnowledgeWriteProposal v1 (proposal_only=True)
        proposal_doc: dict[str, Any] = {
            "contract": "factory.w5.knowledge-write-proposal",
            "contract_version": 1,
            "proposal_id": clean_pid,
            "project_id": project_id,
            "proposal_only": True,
            "assertion_candidate": clean_cand,
            "target_status": target_status,
            "target_category": target_category,
            "source_lineage": clean_lineage,
            "evidence_digest": evidence_digest,
            "critic_report_id": verified_s4.critic_report_id,
            "attestation_id": verified_s4.attestation_id,
            "created_at": sign_ts,
        }
        w5_val = _load_w5_contract_validator()
        w5_val.require_valid_w5_contract(proposal_doc)

        proposal_jcs_sha = jcs_sha256(proposal_doc)
        proposal_canonical_sha = str(w5_val.canonical_contract_digest(proposal_doc))
        t10_idem_key = compute_w5_t10_idempotency_key(
            research_task_id=research_task_id,
            proposal_canonical_sha256=proposal_canonical_sha,
        )

        # Upstream digests
        rt_plain = _unfreeze_for_json(research_task)
        hs_plain = _unfreeze_for_json(hypothesis_set)
        eb_plain = _unfreeze_for_json(evidence_bundle)
        es_plain = _unfreeze_for_json(experiment_spec)
        er_plain = _unfreeze_for_json(execution_receipt)
        cr_plain = _unfreeze_for_json(critic_report)
        cre_plain = _unfreeze_for_json(critic_review_envelope)
        sap_plain = _unfreeze_for_json(source_actor_provenance)

        impact_scope = {
            "project_id": project_id,
            "layer": clean_cand["layer"],
            "subject": clean_cand["subject"],
            "predicate": clean_cand["predicate"],
            "affects_downstream_rules": affects_downstream_rules,
        }
        env_id_seed = jcs_sha256(
            {
                "proposal_id": clean_pid,
                "idempotency_key": t10_idem_key,
                "proposal_author_id": self._proposal_author_id,
                "created_at": sign_ts,
            }
        )
        unsigned_envelope: dict[str, Any] = {
            "contract": "factory.w5.knowledge-proposal-envelope",
            "contract_version": 1,
            "envelope_id": f"KPE-{env_id_seed[:16].upper()}",
            "proposal_id": clean_pid,
            "proposal_jcs_sha256": proposal_jcs_sha,
            "proposal_canonical_sha256": proposal_canonical_sha,
            "proposal_version": prop_ver,
            "supersedes_proposal_id": clean_supersedes_pid,
            "operation_kind": operation_kind,
            "expected_active_version": expected_active_version,
            "expected_active_assertion_id": (
                None if expected_active_assertion_id is None else expected_active_assertion_id.strip()
            ),
            "reason": clean_reason,
            "risk_tier": risk_tier,
            "impact_scope": impact_scope,
            "required_approval_policy_digest": self._policy.required_approval_policy_digest,
            "proposal_policy_digest": self._policy.digest,
            "project_id": project_id,
            "research_task_id": research_task_id,
            "research_task_digest": jcs_sha256(rt_plain),
            "hypothesis_id": str(eb_plain["hypothesis_id"]),
            "hypothesis_set_digest": jcs_sha256(hs_plain),
            "evidence_bundle_id": str(eb_plain["bundle_id"]),
            "evidence_bundle_digest": jcs_sha256(eb_plain),
            "evidence_bundle_provenance_digest": str(eb_plain["provenance_digest"]),
            "source_actor_provenance_digest": jcs_sha256(sap_plain),
            "experiment_spec_digest": jcs_sha256(es_plain),
            "allowlisted_tool_id": str(es_plain["allowlisted_tool_id"]),
            "execution_id": verified_s4.execution_id,
            "execution_receipt_digest": jcs_sha256(er_plain),
            "provenance_receipt_sha256": str(att["provenance_receipt_sha256"]),
            "critic_report_id": verified_s4.critic_report_id,
            "critic_report_jcs_sha256": jcs_sha256(cr_plain),
            "critic_review_envelope_digest": jcs_sha256(cre_plain),
            "attestation_id": verified_s4.attestation_id,
            "attestation_jcs_sha256": jcs_sha256(att),
            "verification_decision_envelope_digest": jcs_sha256(dec_env),
            "evidence_digest": evidence_digest,
            "empirical_epistemic_basis": empirical_basis,
            "created_at": sign_ts,
            "expires_at": expires_at,
            "max_age_seconds": eff_ttl,
            "idempotency_key": t10_idem_key,
            "proposal_author_id": self._proposal_author_id,
            "proposal_author_key_id": self._proposal_author_key_id,
            "trust_bundle_version": self._trust_bundle.trust_bundle_version,
            "trust_bundle_epoch": self._trust_bundle.trust_bundle_epoch,
            "revocation_snapshot_seq": self._trust_bundle.revocation_snapshot_seq,
            "trust_tier": self._policy.trust_tier,
            "external_anti_rollback": False,
            "proposed_transition": "T10_VERIFIED_TO_PROPOSAL_READY",
            "state_committed": False,
            "authoritative_upkb_written": False,
            "signature_algorithm": "Ed25519",
        }
        sig = _ed25519_sign_payload(
            self._seed_hex,
            _domain_signing_bytes(DOMAIN_KNOWLEDGE_PROPOSAL_ENVELOPE_V1, unsigned_envelope),
            require_production_crypto=self._require_production_crypto,
        )
        signed_envelope = dict(unsigned_envelope)
        signed_envelope["signature"] = sig

        # Mandatory isolated staging persistence (P2: zero unpersisted T10 proposals)
        stored_prop, stored_env, replayed = self._staging_store.record_proposal(
            proposal=proposal_doc,
            envelope=signed_envelope,
            recorded_at=sign_ts,
            bundle_epoch=self._trust_bundle.trust_bundle_epoch,
            revocation_seq=self._trust_bundle.revocation_snapshot_seq,
        )
        env_digest = jcs_sha256(_unfreeze_for_json(stored_env))
        return KnowledgeProposalResult(
            proposal_id=str(stored_env["proposal_id"]),
            proposal_version=int(stored_env["proposal_version"]),
            supersedes_proposal_id=stored_env["supersedes_proposal_id"],
            idempotency_key=str(stored_env["idempotency_key"]),
            operation_kind=str(stored_env["operation_kind"]),
            proposal_jcs_sha256=str(stored_env["proposal_jcs_sha256"]),
            proposal_canonical_sha256=str(stored_env["proposal_canonical_sha256"]),
            envelope_digest=env_digest,
            knowledge_write_proposal=stored_prop,
            proposal_envelope=stored_env,
            proposed_transition="T10_VERIFIED_TO_PROPOSAL_READY",
            state_committed=False,
            authoritative_upkb_written=False,
            replayed=replayed,
        )


# ---------------------------------------------------------------------------
# 7. Independent ProposalEnvelopeVerifier (T10 Guard — Exclusive Trusted Clock)
# ---------------------------------------------------------------------------


class ProposalEnvelopeVerifier:
    """Independent verifier for frozen `KnowledgeWriteProposal v1` + signed `KnowledgeProposalEnvelope v1`.

    Uses ONLY its constructor-bound internal `self._clock()`. Accepts ZERO caller-supplied
    `reference_time`, `trusted_clock_dt`, or per-call skew overrides.
    """

    def __init__(
        self,
        *,
        trust_bundle: W5S5TrustBundle,
        pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
        policy: ProposalPolicy,
        staging_store: W5S5PublicationStagingStore,
        clock: Callable[[], str] = _utc_now_iso,
        min_bundle_epoch: int = 1,
        min_revocation_seq: int = 1,
        require_production_crypto: bool = False,
    ) -> None:
        if not isinstance(trust_bundle, W5S5TrustBundle):
            raise TypeError("trust_bundle must be a W5S5TrustBundle")
        if not isinstance(policy, ProposalPolicy):
            raise TypeError("policy must be a ProposalPolicy")
        if not callable(clock):
            raise TypeError("clock must be callable")
        if not isinstance(staging_store, W5S5PublicationStagingStore):
            raise TypeError(
                "staging_store is mandatory for ProposalEnvelopeVerifier and must be a W5S5PublicationStagingStore"
            )
        self._trust_bundle = trust_bundle
        self._pinned_roots = _freeze_root_key_map(pinned_trust_root_pubkeys, "pinned_trust_root_pubkeys")
        self._policy = policy
        self._clock = clock
        self._min_bundle_epoch = _validate_positive_int(min_bundle_epoch, "min_bundle_epoch")
        self._min_revocation_seq = _validate_positive_int(min_revocation_seq, "min_revocation_seq")
        self._staging_store = staging_store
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
                f"clock_regression: verifier clock moved backwards from "
                f"{self._last_clock_dt.isoformat()} to {dt.isoformat()}"
            )
        self._last_clock_dt = dt
        return raw.strip(), dt

    def verify(
        self,
        *,
        knowledge_write_proposal: Mapping[str, Any],
        proposal_envelope: Mapping[str, Any],
        evidence_bundle: Mapping[str, Any] | None = None,
        verification_attestation: Mapping[str, Any] | None = None,
        allow_closed_audit_only: bool = False,
    ) -> VerifiedKnowledgeProposalResult:
        """Independently verify `KnowledgeWriteProposal v1` + `KnowledgeProposalEnvelope v1` (no caller time/skew!).

        Mandatory staging enforcement (P2): the proposal MUST exist in `self._staging_store` with matching
        `envelope_digest`, and MUST be active (`PROPOSAL_READY`) unless `allow_closed_audit_only=True` is
        explicitly requested for read-only historical inspection.
        """
        now_ts, now_dt = self._read_trusted_clock()
        st_ep, st_seq = self._staging_store.get_trust_watermarks()
        min_ep = max(self._min_bundle_epoch, st_ep)
        min_seq = max(self._min_revocation_seq, st_seq)

        self._trust_bundle.assert_fresh_and_authenticated(
            reference_time=now_ts,
            pinned_trust_root_pubkeys=self._pinned_roots,
            min_bundle_epoch=min_ep,
            min_revocation_seq=min_seq,
            max_future_skew_seconds=self._policy.max_future_skew_s,
            require_production_crypto=self._require_production_crypto,
        )

        if not isinstance(knowledge_write_proposal, Mapping):
            raise PermissionError("knowledge_write_proposal must be a JSON object")
        if not isinstance(proposal_envelope, Mapping):
            raise PermissionError("proposal_envelope must be a JSON object")

        prop = _unfreeze_for_json(knowledge_write_proposal)
        env = _unfreeze_for_json(proposal_envelope)

        # 1. Strict schema validation on frozen KnowledgeWriteProposal v1
        w5_val = _load_w5_contract_validator()
        try:
            w5_val.require_valid_w5_contract(prop)
        except Exception as exc:
            raise PermissionError(f"invalid_knowledge_write_proposal_schema: {exc}") from exc
        if prop.get("contract") != "factory.w5.knowledge-write-proposal" or prop.get("contract_version") != 1:
            raise PermissionError("wrong contract for knowledge_write_proposal")
        if prop.get("proposal_only") is not True:
            raise PermissionError("proposal_only must be strictly True")

        # 2. Strict key & field checks on KnowledgeProposalEnvelope v1
        try:
            _validate_exact_keys(env, _PROPOSAL_ENVELOPE_KEYS, "proposal_envelope")
        except ValueError as exc:
            raise PermissionError(f"invalid_proposal_envelope_keys: {exc}") from exc
        if (
            env["contract"] != "factory.w5.knowledge-proposal-envelope"
            or env["contract_version"] != 1
            or env["signature_algorithm"] != "Ed25519"
        ):
            raise PermissionError("invalid proposal_envelope contract/version/signature_algorithm")
        if env["proposed_transition"] != "T10_VERIFIED_TO_PROPOSAL_READY":
            raise PermissionError(f"invalid proposed_transition: {env['proposed_transition']!r}")
        if env["state_committed"] is not False or env["authoritative_upkb_written"] is not False:
            raise PermissionError("proposal_envelope must have state_committed=False and authoritative_upkb_written=False")
        if env["trust_tier"] != self._policy.trust_tier or env["external_anti_rollback"] is not False:
            raise PermissionError("proposal_envelope trust_tier / external_anti_rollback mismatch")
        if env["proposal_policy_digest"] != self._policy.digest:
            raise PermissionError("proposal_policy_digest mismatch")
        if env["required_approval_policy_digest"] != self._policy.required_approval_policy_digest:
            raise PermissionError("required_approval_policy_digest mismatch")

        # 3. Check revocations & verify Ed25519 signature of proposal_author
        proposal_id = str(prop["proposal_id"])
        if env["proposal_id"] != proposal_id:
            raise PermissionError("proposal_id mismatch between proposal and envelope")
        self._trust_bundle.assert_proposal_not_revoked(proposal_id)

        critic_report_id = str(prop["critic_report_id"])
        attestation_id = str(prop["attestation_id"])
        if critic_report_id in self._trust_bundle.s4_trust_bundle.revoked_critic_report_ids:
            raise PermissionError(f"revoked_critic_report_id: {critic_report_id!r}")
        if attestation_id in self._trust_bundle.s4_trust_bundle.revoked_attestation_ids:
            raise PermissionError(f"revoked_attestation_id: {attestation_id!r}")

        author_id = validate_canonical_agent_id(env["proposal_author_id"], "proposal_author_id", forbid_placeholders=True)
        author_kid = _validate_lower_hex(env["proposal_author_key_id"], _SHA256_LOWER_RE, "proposal_author_key_id")
        sig = _validate_lower_hex(env["signature"], _ED25519_SIG_LOWER_RE, "proposal_envelope.signature")
        author_pub = self._trust_bundle.resolve_proposal_author_pubkey(
            proposal_author_id=author_id,
            key_id=author_kid,
            proposal_id=proposal_id,
        )
        unsigned_env = {k: v for k, v in env.items() if k != "signature"}
        if not _ed25519_verify_payload(
            author_pub,
            _domain_signing_bytes(DOMAIN_KNOWLEDGE_PROPOSAL_ENVELOPE_V1, unsigned_env),
            sig,
            require_production_crypto=self._require_production_crypto,
        ):
            raise PermissionError("invalid_proposal_author_signature: Ed25519 verification failed")

        # 4. Recompute & check exact JCS digest, canonical contract digest, and T10 idempotency key
        prop_jcs = jcs_sha256(prop)
        prop_canon = str(w5_val.canonical_contract_digest(prop))
        if env["proposal_jcs_sha256"] != prop_jcs:
            raise PermissionError("proposal_jcs_sha256 mismatch")
        if env["proposal_canonical_sha256"] != prop_canon:
            raise PermissionError("proposal_canonical_sha256 mismatch")
        expected_idem = compute_w5_t10_idempotency_key(
            research_task_id=str(env["research_task_id"]),
            proposal_canonical_sha256=prop_canon,
        )
        if env["idempotency_key"] != expected_idem:
            raise PermissionError("t10_idempotency_key mismatch")

        # 5. Consistency between proposal & envelope fields + typed operation + W5-C15 epistemic guard
        if (
            env["project_id"] != prop["project_id"]
            or env["evidence_digest"] != prop["evidence_digest"]
            or env["critic_report_id"] != critic_report_id
            or env["attestation_id"] != attestation_id
            or env["created_at"] != prop["created_at"]
        ):
            raise PermissionError("proposal/envelope binding field mismatch")

        if prop["target_status"] not in self._policy.allowed_target_statuses:
            raise PermissionError(f"target_status_disallowed_by_policy: {prop['target_status']!r}")
        _validate_assertion_candidate_and_operation(
            assertion_candidate=prop["assertion_candidate"],
            operation_kind=str(env["operation_kind"]),
            expected_active_version=int(env["expected_active_version"]),
            expected_active_assertion_id=env["expected_active_assertion_id"],
            target_status=str(prop["target_status"]),
            target_category=str(prop["target_category"]),
        )
        emp_basis = str(env["empirical_epistemic_basis"])
        if emp_basis not in VALID_EMPIRICAL_BASES:
            raise PermissionError(f"invalid empirical_epistemic_basis: {emp_basis!r}")
        if prop["target_category"] == "fact" and emp_basis not in _EMPIRICAL_FACT_BASES:
            raise PermissionError(
                f"epistemic_escalation_forbidden: W5-C15 rejects empirical basis {emp_basis!r} for fact"
            )

        imp = env["impact_scope"]
        if not isinstance(imp, Mapping):
            raise PermissionError("invalid impact_scope")
        try:
            _validate_exact_keys(imp, _IMPACT_SCOPE_KEYS, "impact_scope")
        except ValueError as exc:
            raise PermissionError(f"invalid_impact_scope: {exc}") from exc
        if (
            imp["project_id"] != prop["project_id"]
            or imp["layer"] != prop["assertion_candidate"]["layer"]
            or imp["subject"] != prop["assertion_candidate"]["subject"]
            or imp["predicate"] != prop["assertion_candidate"]["predicate"]
            or not isinstance(imp["affects_downstream_rules"], bool)
        ):
            raise PermissionError("impact_scope mismatch with assertion_candidate")

        prop_ver = _validate_positive_int(env["proposal_version"], "proposal_version")
        sup_pid = env["supersedes_proposal_id"]
        if prop_ver == 1 and sup_pid is not None:
            raise PermissionError("proposal_version_1_cannot_supersede")
        if prop_ver > 1 and (not isinstance(sup_pid, str) or not _PROPOSAL_ID_RE.fullmatch(sup_pid)):
            raise PermissionError("proposal_version > 1 requires valid supersedes_proposal_id")

        # 6. Freshness & expiry checks against exclusive internal clock
        created_dt = _parse_iso_utc(str(env["created_at"]), "proposal.created_at")
        expires_dt = _parse_iso_utc(str(env["expires_at"]), "proposal.expires_at")
        if expires_dt <= created_dt:
            raise PermissionError("proposal_invalid_expiry: expires_at <= created_at")
        if (created_dt - now_dt).total_seconds() > self._policy.max_future_skew_s:
            raise PermissionError("proposal_future_timestamp: created_at exceeds max_future_skew_s")
        if now_dt > expires_dt:
            raise PermissionError("proposal_expired: current trusted clock exceeds expires_at")
        env_max_age = _validate_finite_num(env["max_age_seconds"], "proposal_envelope.max_age_seconds", allow_zero=False)
        eff_max_age = min(env_max_age, self._policy.max_proposal_age_s)
        if (now_dt - created_dt).total_seconds() > eff_max_age:
            raise PermissionError("proposal_stale: proposal age exceeds effective max_age_seconds")

        # 7. Optional upstream cross-checks (EvidenceBundle & VerificationAttestation)
        if evidence_bundle is not None:
            eb_plain = _unfreeze_for_json(evidence_bundle)
            if jcs_sha256(eb_plain) != env["evidence_bundle_digest"]:
                raise PermissionError("evidence_bundle_digest mismatch")
            _validate_source_lineage_exact(source_lineage=prop["source_lineage"], evidence_bundle=eb_plain)
        if verification_attestation is not None:
            att_plain = _unfreeze_for_json(verification_attestation)
            if jcs_sha256(att_plain) != env["attestation_jcs_sha256"]:
                raise PermissionError("attestation_jcs_sha256 mismatch")
            if att_plain.get("verdict") != "VERIFIED" or att_plain.get("evidence_digest") != prop["evidence_digest"]:
                raise PermissionError("attestation verdict or evidence_digest mismatch")
            if str(att_plain.get("verifier_agent_id", "")).strip().lower() == author_id.lower():
                raise PermissionError("proposal_author_role_collision: proposal_author cannot equal verifier_agent_id")

        # 8. Mandatory staging membership, digest & active lifecycle verification (P2)
        if not isinstance(allow_closed_audit_only, bool):
            raise TypeError("allow_closed_audit_only must be a bool")
        stored = self._staging_store.get_proposal(proposal_id)
        if stored is None:
            raise PermissionError(f"proposal_not_in_staging: {proposal_id!r} is not registered in staging store")
        if stored["envelope_digest"] != jcs_sha256(env):
            raise PermissionError("staging_envelope_digest_mismatch")
        if not allow_closed_audit_only and stored["lifecycle_status"] != "PROPOSAL_READY":
            raise PermissionError(
                f"proposal_not_ready: {proposal_id!r} is in staging status {stored['lifecycle_status']!r}"
            )

        return VerifiedKnowledgeProposalResult(
            proposal_id=proposal_id,
            proposal_version=prop_ver,
            supersedes_proposal_id=sup_pid,
            project_id=str(prop["project_id"]),
            research_task_id=str(env["research_task_id"]),
            execution_id=str(env["execution_id"]),
            operation_kind=str(env["operation_kind"]),
            expected_active_version=int(env["expected_active_version"]),
            expected_active_assertion_id=env["expected_active_assertion_id"],
            target_status=str(prop["target_status"]),
            target_category=str(prop["target_category"]),
            idempotency_key=expected_idem,
            proposal_jcs_sha256=prop_jcs,
            proposal_canonical_sha256=prop_canon,
            envelope_digest=jcs_sha256(env),
            proposal_author_id=author_id,
            proposal_author_key_id=author_kid,
            attestation_id=attestation_id,
            critic_report_id=critic_report_id,
            evidence_digest=str(prop["evidence_digest"]),
            created_at=str(env["created_at"]),
            expires_at=str(env["expires_at"]),
            knowledge_write_proposal=_deep_freeze(prop),
            proposal_envelope=_deep_freeze(env),
            state_committed=False,
            authoritative_upkb_written=False,
        )


def verify_knowledge_proposal(
    *,
    knowledge_write_proposal: Mapping[str, Any],
    proposal_envelope: Mapping[str, Any],
    trust_bundle: W5S5TrustBundle,
    pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
    policy: ProposalPolicy,
    staging_store: W5S5PublicationStagingStore,
    evidence_bundle: Mapping[str, Any] | None = None,
    verification_attestation: Mapping[str, Any] | None = None,
    min_bundle_epoch: int = 1,
    min_revocation_seq: int = 1,
    allow_closed_audit_only: bool = False,
    require_production_crypto: bool = False,
) -> VerifiedKnowledgeProposalResult:
    """One-shot independent verification helper using the live internal UTC clock & mandatory staging store."""
    verifier = ProposalEnvelopeVerifier(
        trust_bundle=trust_bundle,
        pinned_trust_root_pubkeys=pinned_trust_root_pubkeys,
        policy=policy,
        staging_store=staging_store,
        clock=_utc_now_iso,
        min_bundle_epoch=min_bundle_epoch,
        min_revocation_seq=min_revocation_seq,
        require_production_crypto=require_production_crypto,
    )
    return verifier.verify(
        knowledge_write_proposal=knowledge_write_proposal,
        proposal_envelope=proposal_envelope,
        evidence_bundle=evidence_bundle,
        verification_attestation=verification_attestation,
        allow_closed_audit_only=allow_closed_audit_only,
    )


# ---------------------------------------------------------------------------
# 8. Live Isolated Section 9.2 Conformance Matrix Harness (S5-01..S5-10)
# ---------------------------------------------------------------------------

ALL_10_S5A_CRITERIA: frozenset[str] = frozenset(f"S5-{i:02d}" for i in range(1, 11))


@dataclass(frozen=True)
class W5S5AConformanceRecord:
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


def build_default_s5a_criterion_specs(platform_name: str | None = None) -> tuple[dict[str, str], ...]:
    """Return the canonical 1-to-1 Section 9.2 mapping for W5-S5-A criteria `S5-01`–`S5-10` (10 unique nodes)."""
    _ = platform_name
    base = "tests/test_w5_s5a_knowledge_proposal.py::TestW5S5AKnowledgeProposalConformance."
    return (
        {
            "criterion_id": "S5-01",
            "attack_scenario": "Valid root-signed W5S5TrustBundle (all 7 S5 role maps incl. candidate_author), ProposalPolicy & deep-freeze",
            "expected_invariant": "S5-SEC-06,S5-SEC-12",
            "evidence_artifact": f"{base}test_s5_01_valid_root_signed_s5_trust_bundle_and_deep_freeze",
        },
        {
            "criterion_id": "S5-02",
            "attack_scenario": "Cross-role agent ID or Ed25519 pubkey reuse across all 13 roles (incl. candidate_author, case aliases, non-ASCII)",
            "expected_invariant": "S5-SEC-04,S5-SEC-05",
            "evidence_artifact": f"{base}test_s5_02_cross_role_agent_id_and_pubkey_disjointness",
        },
        {
            "criterion_id": "S5-03",
            "attack_scenario": "Forged W5S5TrustBundle, revoked keys/proposal/auth/promotion IDs, and epoch/revocation rollback",
            "expected_invariant": "S5-SEC-06,S5-SEC-10",
            "evidence_artifact": f"{base}test_s5_03_forged_revoked_and_rollback_s5_trust_bundle",
        },
        {
            "criterion_id": "S5-04",
            "attack_scenario": "Caller-supplied time/skew override attempt, clock regression, clock outage & PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE",
            "expected_invariant": "S5-SEC-10",
            "evidence_artifact": f"{base}test_s5_04_exclusive_trusted_clock_and_production_anti_rollback_guard",
        },
        {
            "criterion_id": "S5-05",
            "attack_scenario": "Valid S4 VERIFIED_PROPOSAL emits T10 KnowledgeWriteProposal v1 (proposal_only=true) in mandatory staging ONLY",
            "expected_invariant": "S5-SEC-01,S5-SEC-12",
            "evidence_artifact": f"{base}test_s5_05_valid_verified_s4_emits_t10_proposal_in_staging_only",
        },
        {
            "criterion_id": "S5-06",
            "attack_scenario": "Authoritative UPKB (0001-0006), WorldKnowledgeStore & W5S4ReviewLedgerStore DBs rejected with 0 bytes modified",
            "expected_invariant": "S5-SEC-01",
            "evidence_artifact": f"{base}test_s5_06_staging_store_rejects_authoritative_upkb_and_world_db_zero_bytes",
        },
        {
            "criterion_id": "S5-07",
            "attack_scenario": "Reject T10 proposal emission from REJECT, CHALLENGE, ABSTAIN (OOD), REFUSED, or missing Critic/Verifier",
            "expected_invariant": "S5-SEC-01,S5-SEC-06",
            "evidence_artifact": f"{base}test_s5_07_rejects_non_verified_s4_outcomes_for_t10",
        },
        {
            "criterion_id": "S5-08",
            "attack_scenario": "Immutable proposal versioning v1->v2, W5-C15 inferred->fact anti-escalation, source_lineage & raw SQL rejection",
            "expected_invariant": "S5-SEC-08,S5-SEC-12",
            "evidence_artifact": f"{base}test_s5_08_proposal_immutability_versioning_epistemic_and_lineage_guards",
        },
        {
            "criterion_id": "S5-09",
            "attack_scenario": "T10 idempotent replay vs. digest/ID conflict, expired/revoked/unstaged rejection & 4-process OS race",
            "expected_invariant": "S5-SEC-07,S5-SEC-10",
            "evidence_artifact": f"{base}test_s5_09_t10_idempotent_replay_conflict_expiry_and_revocation",
        },
        {
            "criterion_id": "S5-10",
            "attack_scenario": "Staging store OS symlink/NTFS junction, -wal sidecar, A->B->A TOCTOU & pre-seeded no-op trigger defense",
            "expected_invariant": "S5-SEC-01,S5-SEC-10",
            "evidence_artifact": f"{base}test_s5_10_staging_store_os_symlink_junction_toctou_and_tampered_trigger_defense",
        },
    )


def execute_w5_s5a_conformance_matrix(
    *,
    repo_root: Path | str,
    generated_at: str | None = None,
    git_revision: str | None = None,
    platform: str | None = None,
    criterion_specs: tuple[Mapping[str, str], ...] | list[Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    """Execute Section 9.2 `S5-01`–`S5-10` criteria live from committed Git `HEAD` blobs in 10 isolated `python -B` subprocesses.

    Uses `git -c core.autocrlf=false archive <HEAD>` per node with pre/post `.py`/`.pyc` mutation snapshots,
    enforcing 1-to-1 bijection (`unique_test_nodes == 10`) and honest `external_anti_rollback == False`.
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

    canonical_specs = build_default_s5a_criterion_specs(plat)
    canonical_map = {s["criterion_id"]: s["evidence_artifact"] for s in canonical_specs}

    if criterion_specs is not None:
        supplied_map: dict[str, str] = {}
        for s in criterion_specs:
            cid = str(s.get("criterion_id", ""))
            art = str(s.get("evidence_artifact", ""))
            if cid in supplied_map:
                raise ValueError(f"duplicate criterion_id in criterion_specs: {cid!r}")
            supplied_map[cid] = art
        if set(supplied_map.keys()) != ALL_10_S5A_CRITERIA:
            missing = sorted(ALL_10_S5A_CRITERIA - set(supplied_map.keys()))
            extra = sorted(set(supplied_map.keys()) - ALL_10_S5A_CRITERIA)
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
    records: list[W5S5AConformanceRecord] = []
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
            W5S5AConformanceRecord(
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
    body: dict[str, Any] = {
        "contract": "factory.w5.s5a-conformance-report",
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
        "all_passed": passed_count == 10 and len(serialized) == 10 and len(node_cache) == 10,
        "external_anti_rollback": False,
        "records": serialized,
    }
    report = dict(body)
    report["report_digest"] = jcs_sha256(body)
    return report
