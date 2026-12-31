"""W7-B: Cross-Layer Recovery Witness, Re-Entry Authorization, Governor & Independent Auditor.

Implements Stage B (PR 3 of 5, `W7-07`–`W7-12`) of frozen
`docs/W7_0_CROSS_LAYER_INTEGRATION_AND_RECOVERY_ASSURANCE_SPEC_2026-12-31.md`:
1. **Closed Draft 2020-12 Contract Validation (`validate_w7b_contract`):**
   - `factory.w7.recovery-witness-bundle` v1 (`UPKB/SCHEMA/w7/recovery_witness_bundle.schema.json`)
   - `factory.w7.recovery-reentry-authorization` v1 (`UPKB/SCHEMA/w7/recovery_reentry_authorization.schema.json`)
   - `factory.w7.recovery-receipt` v1 (`UPKB/SCHEMA/w7/recovery_receipt.schema.json`)
2. **Strictly Read-Only Two-Pass `W7RecoveryWitness` (`W7-07`):**
   - Captures `pre_read_tip` and `post_read_tip` across all configured layers strictly via public
     read-only APIs (`snapshot_scope="full_chain_tip"` vs `"scoped_entity_public_api"`).
   - NEVER queries internal `w5_s3_*` tables; uses authentic `ExecutionLedgerStore.get_grant_state`
     and `is_experiment_locked` ONLY.
   - Any mid-witness mutation forces `NON_ATOMIC_SNAPSHOT`; any corrupt/unavailable store forces
     `SOURCE_UNAVAILABLE_OR_CORRUPT`, blocking all mutating recovery actions fail-closed.
3. **Role-Separated Single-Use `W7RecoveryAuthorizer` (`W7-08`):**
   - Signed strictly by distinct `recovery_authorizer` role in `W7TrustBundle`, TTL <= 3600s,
     bound to `QUIESCENT_CONSISTENT` witness digest & exact `expected_source_tips`.
   - Enforces the full Section 8.4 deterministic recovery decision table across all four frozen
     `W5-S3` grant states (`RESERVED`, `STARTED`, `CONSUMED`, `BURNED`).
4. **Dedicated Public Read-Only `verify_promotion_revocation_readonly(...)` (`W7-11`, Section 4.1.3 Case 4c):**
   - Composed strictly from frozen public exports (`DOMAIN_PROMOTION_REVOCATION_V1`,
     `jcs_canonical_utf8`, `W5S5TrustBundle.assert_fresh_and_authenticated`,
     `W5S5TrustBundle.resolve_promotion_authorizer_pubkey`) + RFC 8032 Ed25519 verification.
   - NEVER calls private `_verify_jcs_signature` and NEVER invokes mutating `revoke_promoted_artifact()`.
5. **`W7RecoveryGovernor` (`W7-08`–`W7-12`):**
   - Sole authorized holder of the internal `W7CoordinationStore` recovery capability (`L10`–`L16`, `L13b`).
   - Enforces pre-exec fresh witness tip corroboration (`W7-09`), atomic `BEGIN IMMEDIATE` single-use
     `(authorization_id, nonce)` consumption (`W7-08`), exact 4-state `W5-S3` & `L04b` staged receipt
     continuity (`W7-10`), conjunctive `T11` + `T12` (Cases 4a/4b/4c) compensation completeness +
     W6 4-slot honesty (`W7-11`), and independent `W7RecoveryAuditor` `AUDIT_PASS` gating (`W7-12`).
   - Honestly reports `full_store_rollback_protected=False`, `external_anti_rollback=False`,
     `trust_tier="ci_same_host_supervisor"`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import secrets
import sqlite3
from typing import Any, Callable, Mapping

from factory_runner.task_ledger import (
    LedgerError,
    LedgerIntegrityError,
    append_event as task_ledger_append_event,
    read_ledger as task_ledger_read_ledger,
)
from .ed25519_pure import public_key_from_seed as _ed25519_public_key_from_seed
from .w5_execution_auth import (
    ExecutionLedgerStore,
    TELEMETRY_DOMAIN_TAG,
    TrustBundle,
    _ed25519_verify_payload,
    _load_w5_contract_validator,
    _parse_iso_utc,
    _validate_lower_hex,
    _validate_nonempty_trimmed,
    jcs_canonical_utf8,
    jcs_sha256,
    verify_execution_receipt_dag,
)
from .w5_experiment_scheduler import ToolAllowlistRegistry
from .w5_handler_v2 import HANDLER_V2_TOOL_ID, verify_handler_v2_evidence_diagnostics
from .w5_independent_critic import (
    _ED25519_SIG_LOWER_RE,
    _SHA256_LOWER_RE,
    _unfreeze_for_json,
    _utc_now_iso,
    derive_key_id,
    validate_canonical_agent_id,
)
from .w5_knowledge_proposal import (
    UPKB_DDL_MANIFEST_V0006_JCS_SHA256,
    W5S5PublicationStagingStore,
    W5S5TrustBundle,
)
from .w5_promotion_gate import (
    DOMAIN_PROMOTION_REVOCATION_V1,
    W5S5PromotionGate,
    W5S5PromotionLedgerStore,
)
from .w5_publication_bridge import (
    PublicationReceiptVerifier,
    verify_upkb_world_integrity,
)
from .w5_verification_gate import W5S4ReviewLedgerStore
from .w6_episode_graph import (
    CognitiveEpisodeManager,
    W6ExperienceStore,
    W6TrustBundle,
    verify_cognitive_episode,
)
from .w6_experience_memory import ContradictionEngine, W6MemoryStore
from .w7_coordination import (
    CANONICAL_W7_AUDIT_CHECKS,
    DOMAIN_W7_RECOVERY_RECEIPT_V1,
    DOMAIN_W7_RECOVERY_WITNESS_V1,
    DOMAIN_W7_REENTRY_AUTH_V1,
    GENESIS_W7_EVENT_HASH,
    W7_COMMON_IDENTITY_SCHEMA_VERSION,
    W7CoordinationStore,
    W7TrustBundle,
    _assert_authentic_w5_s3_ledger_instance,
    _bind_w7_recovery_governor_capability,
    _validate_no_nonfinite_values,
    _validate_task_id,
    _validate_w7_id,
    _w7_sign_obj,
    _w7_verify_obj,
    sign_cross_layer_audit_verdict,
    sign_cross_layer_lineage_envelope,
    verify_cross_layer_audit_verdict,
    verify_cross_layer_lineage_envelope,
)

_HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None
_W7B_SCHEMA_DIR = Path(__file__).resolve().parents[1] / "UPKB" / "SCHEMA" / "w7"
_W7B_SCHEMA_CACHE: dict[str, dict[str, Any]] = {}

_NONCE32_LOWER_RE = re.compile(r"^[0-9a-f]{32}$")
MAX_W7_REENTRY_AUTH_TTL_SECONDS = 3600

VALID_W7_SOURCE_KINDS: tuple[str, ...] = (
    "task_ledger",
    "w5_s3_ledger",
    "w5_s4_ledger",
    "w5_s5_staging",
    "w5_s5_promotion",
    "w6_experience",
    "w6_memory",
    "upkb_target",
    "w7_coordination",
)
VALID_W7_WITNESS_CONSISTENCY: frozenset[str] = frozenset(
    {"QUIESCENT_CONSISTENT", "NON_ATOMIC_SNAPSHOT", "SOURCE_UNAVAILABLE_OR_CORRUPT"}
)
VALID_W7_RECOVERY_ACTIONS: frozenset[str] = frozenset(
    {
        "RECONCILE_FORWARD",
        "COMPENSATE_ABORT",
        "AUTHORIZED_NEW_REENTRY_EPISODE",
        "QUARANTINE_ESCALATE",
    }
)
VALID_W7_RECOVERY_OUTCOMES: frozenset[str] = frozenset(
    {"RECOVERED_TO_LIFECYCLE", "ABORTED_CONFIRMED", "QUARANTINED"}
)
EXPECTED_PROMOTION_REVOCATION_KEYS: frozenset[str] = frozenset(
    {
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
)


class W7RecoveryQuarantinedError(PermissionError):
    """Fail-closed exception raised when W7RecoveryGovernor forces terminal `QUARANTINED` containment."""

    def __init__(self, reason: str, *, envelope: Mapping[str, Any] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.envelope = dict(envelope) if envelope is not None else None


# ---------------------------------------------------------------------------
# 1. Closed Draft 2020-12 W7-B Schema Validation
# ---------------------------------------------------------------------------


def _load_w7b_schema(schema_name: str) -> dict[str, Any]:
    allowed = {
        "recovery_witness_bundle",
        "recovery_reentry_authorization",
        "recovery_receipt",
    }
    if schema_name not in allowed:
        raise ValueError(f"unknown_w7b_schema: {schema_name!r} (allowed: {sorted(allowed)})")
    if schema_name not in _W7B_SCHEMA_CACHE:
        path = _W7B_SCHEMA_DIR / f"{schema_name}.schema.json"
        if not path.is_file():
            raise FileNotFoundError(f"W7-B schema file missing: {path}")
        _W7B_SCHEMA_CACHE[schema_name] = json.loads(path.read_text(encoding="utf-8"))
    return _W7B_SCHEMA_CACHE[schema_name]


def validate_w7b_contract(schema_name: str, payload: Mapping[str, Any]) -> None:
    """Strictly validate a W7-B payload against its closed Draft 2020-12 JSON Schema."""
    if not isinstance(payload, Mapping):
        raise ValueError(f"{schema_name}: payload must be a JSON object")
    plain = _unfreeze_for_json(payload)
    _validate_no_nonfinite_values(plain)
    schema = _load_w7b_schema(schema_name)
    if _HAS_JSONSCHEMA:
        from jsonschema import Draft202012Validator, FormatChecker

        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        errs = sorted(validator.iter_errors(plain), key=lambda e: list(map(str, e.absolute_path)))
        if errs:
            first = errs[0]
            loc = ".".join(str(p) for p in first.absolute_path) or "<root>"
            raise ValueError(f"{schema_name}:{loc}: {first.message}")
    else:
        req = set(schema.get("required", ()))
        keys = set(plain.keys())
        if keys != req:
            raise ValueError(f"{schema_name}: keys mismatch missing={sorted(req - keys)} extra={sorted(keys - req)}")


def _sha256_file_readonly(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# 2. Dedicated Public Read-Only PromotionRevocation Verifier (Section 4.1.3 Case 4c)
# ---------------------------------------------------------------------------


def verify_promotion_revocation_readonly(
    promotion_revocation: Mapping[str, Any],
    *,
    trust_bundle: W5S5TrustBundle,
    pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
    now_iso: str,
    min_bundle_epoch: int = 1,
    min_revocation_seq: int = 1,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Strictly read-only verifier for frozen `factory.w5.promotion-revocation` v1 (Section 4.1.3 Case 4c).

    Composed strictly from frozen public exports (`DOMAIN_PROMOTION_REVOCATION_V1`, `jcs_canonical_utf8`,
    `W5S5TrustBundle.assert_fresh_and_authenticated`, `W5S5TrustBundle.resolve_promotion_authorizer_pubkey`)
    plus independent RFC 8032 Ed25519 signature verification. NEVER calls private `_verify_jcs_signature`
    and NEVER invokes mutating `revoke_promoted_artifact()`.
    """
    if not isinstance(promotion_revocation, Mapping):
        raise PermissionError("w7_promotion_revocation_invalid: must be a Mapping")
    if not isinstance(trust_bundle, W5S5TrustBundle):
        raise PermissionError("w7_promotion_revocation_trust_bundle_required")

    rev = _unfreeze_for_json(promotion_revocation)
    _validate_no_nonfinite_values(rev)
    if not isinstance(rev, dict) or set(rev.keys()) != EXPECTED_PROMOTION_REVOCATION_KEYS:
        raise PermissionError("w7_promotion_revocation_invalid_schema: exact 14 keys required")
    if rev.get("contract") != "factory.w5.promotion-revocation" or rev.get("contract_version") != 1:
        raise PermissionError("w7_promotion_revocation_wrong_contract")
    if rev.get("signature_algorithm") != "Ed25519":
        raise PermissionError(f"w7_promotion_revocation_unsupported_algorithm: {rev.get('signature_algorithm')!r}")

    _validate_nonempty_trimmed(rev["revocation_id"], "revocation_id")
    _validate_nonempty_trimmed(rev["project_id"], "project_id")
    _validate_nonempty_trimmed(rev["promotion_id"], "promotion_id")
    _validate_nonempty_trimmed(rev["promotion_intent_id"], "promotion_intent_id")
    _validate_lower_hex(rev["expected_active_candidate_digest"], _SHA256_LOWER_RE, "expected_active_candidate_digest")
    _validate_lower_hex(rev["expected_champion_backup_sha256"], _SHA256_LOWER_RE, "expected_champion_backup_sha256")
    _validate_nonempty_trimmed(rev["reason"], "reason")
    auth_id = validate_canonical_agent_id(rev["promotion_authorizer_id"], "promotion_authorizer_id")
    auth_kid = _validate_lower_hex(rev["promotion_authorizer_key_id"], _SHA256_LOWER_RE, "promotion_authorizer_key_id")
    _parse_iso_utc(rev["revoked_at"], "revoked_at")
    _parse_iso_utc(now_iso, "now_iso")
    sig_hex = _validate_lower_hex(rev["signature"], _ED25519_SIG_LOWER_RE, "signature")

    # Authenticate & check freshness/watermarks of W5S5TrustBundle against pinned trust roots
    trust_bundle.assert_fresh_and_authenticated(
        reference_time=now_iso,
        pinned_trust_root_pubkeys=pinned_trust_root_pubkeys,
        min_bundle_epoch=min_bundle_epoch,
        min_revocation_seq=min_revocation_seq,
        require_production_crypto=require_production_crypto,
    )
    pinned_pub = trust_bundle.resolve_promotion_authorizer_pubkey(
        promotion_authorizer_id=auth_id,
        key_id=auth_kid,
        promotion_id=str(rev["promotion_id"]),
    )
    unsigned = {k: v for k, v in rev.items() if k not in {"signature", "signature_algorithm"}}
    signing_bytes = DOMAIN_PROMOTION_REVOCATION_V1 + b"\x00" + hashlib.sha256(jcs_canonical_utf8(unsigned)).digest()
    if not _ed25519_verify_payload(
        pinned_pub,
        signing_bytes,
        sig_hex,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError("w7_promotion_revocation_signature_invalid")
    return rev


# ---------------------------------------------------------------------------
# 3. Signing & Verification of the 3 W7-B Contracts
# ---------------------------------------------------------------------------


def sign_recovery_witness_bundle(
    *,
    witness_bundle_id: str,
    coordination_id: str,
    project_id: str,
    task_id: str,
    observed_started_at: str,
    observed_finished_at: str,
    consistency_status: str,
    source_snapshots: list[dict[str, Any]],
    witness_id: str,
    witness_private_key_seed_hex: str,
    trust_bundle: W7TrustBundle,
    now_iso: str | None = None,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Sign a `RecoveryWitnessBundle v1` strictly with a pinned `recovery_witness` key."""
    if not isinstance(trust_bundle, W7TrustBundle):
        raise PermissionError("w7_trust_bundle_required")
    wid = _validate_w7_id(witness_bundle_id, "witness_bundle_id")
    cid = _validate_w7_id(coordination_id, "coordination_id")
    proj = _validate_w7_id(project_id, "project_id")
    tid = _validate_task_id(task_id, "task_id")
    start_dt = _parse_iso_utc(observed_started_at, "observed_started_at")
    end_dt = _parse_iso_utc(observed_finished_at, "observed_finished_at")
    if end_dt < start_dt:
        raise ValueError("observed_finished_at must be >= observed_started_at")
    if consistency_status not in VALID_W7_WITNESS_CONSISTENCY:
        raise ValueError(f"invalid consistency_status: {consistency_status!r}")
    if not source_snapshots:
        raise ValueError("source_snapshots must be non-empty")

    sorted_snaps = sorted((_unfreeze_for_json(s) for s in source_snapshots), key=lambda s: str(s.get("source_kind", "")))
    seen_kinds: set[str] = set()
    any_concurrent = False
    for snap in sorted_snaps:
        sk = str(snap.get("source_kind", ""))
        if sk in seen_kinds:
            raise ValueError(f"duplicate source_kind in witness bundle: {sk!r}")
        seen_kinds.add(sk)
        if snap.get("concurrent_write_detected") is True:
            any_concurrent = True
        if jcs_sha256(snap["observed_state"]) != snap["snapshot_digest"]:
            raise ValueError(f"snapshot_digest mismatch for {sk!r}")
    if consistency_status == "QUIESCENT_CONSISTENT" and any_concurrent:
        raise PermissionError("w7_witness_cannot_claim_quiescent_with_concurrent_write")
    if consistency_status == "QUIESCENT_CONSISTENT" and seen_kinds != set(VALID_W7_SOURCE_KINDS):
        missing = sorted(set(VALID_W7_SOURCE_KINDS) - seen_kinds)
        raise PermissionError(f"w7_witness_incomplete_sources_cannot_be_quiescent: missing={missing}")

    w_agent = validate_canonical_agent_id(witness_id, "witness_id")
    pub_hex = _ed25519_public_key_from_seed(bytes.fromhex(witness_private_key_seed_hex)).hex()
    kid = derive_key_id(pub_hex)
    ref_now = now_iso or observed_finished_at
    pinned_pub = trust_bundle.resolve_role_pubkey(
        role="recovery_witness",
        agent_id=w_agent,
        key_id=kid,
        now_iso=ref_now,
    )
    if pinned_pub != pub_hex:
        raise PermissionError("w7_recovery_witness_key_mismatch")

    unsigned = {
        "contract": "factory.w7.recovery-witness-bundle",
        "contract_version": 1,
        "witness_bundle_id": wid,
        "coordination_id": cid,
        "project_id": proj,
        "task_id": tid,
        "observed_started_at": observed_started_at,
        "observed_finished_at": observed_finished_at,
        "consistency_status": consistency_status,
        "source_snapshots": sorted_snaps,
        "witness_id": w_agent,
        "witness_key_id": kid,
    }
    digest = jcs_sha256(unsigned)
    sig = _w7_sign_obj(
        DOMAIN_W7_RECOVERY_WITNESS_V1,
        {"witness_bundle_digest": digest},
        witness_private_key_seed_hex,
        require_production_crypto=require_production_crypto,
    )
    doc = {**unsigned, "witness_bundle_digest": digest, "signature": sig}
    validate_w7b_contract("recovery_witness_bundle", doc)
    return doc


def verify_recovery_witness_bundle(
    bundle: Mapping[str, Any],
    *,
    trust_bundle: W7TrustBundle,
    now_iso: str,
    expected_project_id: str | None = None,
    expected_coordination_id: str | None = None,
    expected_task_id: str | None = None,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Verify schema, timestamps, snapshot digests, consistency invariants, and Ed25519 signature."""
    if not isinstance(trust_bundle, W7TrustBundle):
        raise PermissionError("w7_trust_bundle_required")
    validate_w7b_contract("recovery_witness_bundle", bundle)
    plain = _unfreeze_for_json(bundle)
    if expected_project_id is not None and plain["project_id"] != expected_project_id:
        raise PermissionError("w7_witness_bundle_cross_project_violation")
    if expected_coordination_id is not None and plain["coordination_id"] != expected_coordination_id:
        raise PermissionError("w7_witness_bundle_coordination_mismatch")
    if expected_task_id is not None and plain["task_id"] != expected_task_id:
        raise PermissionError("w7_witness_bundle_task_mismatch")

    start_dt = _parse_iso_utc(plain["observed_started_at"], "observed_started_at")
    end_dt = _parse_iso_utc(plain["observed_finished_at"], "observed_finished_at")
    if end_dt < start_dt:
        raise PermissionError("w7_witness_bundle_invalid_timestamps")

    snaps = plain["source_snapshots"]
    kinds = [str(s["source_kind"]) for s in snaps]
    if kinds != sorted(kinds) or len(kinds) != len(set(kinds)):
        raise PermissionError("w7_witness_bundle_unsorted_or_duplicate_sources")
    if plain["consistency_status"] == "QUIESCENT_CONSISTENT" and set(kinds) != set(VALID_W7_SOURCE_KINDS):
        missing = sorted(set(VALID_W7_SOURCE_KINDS) - set(kinds))
        raise PermissionError(f"w7_witness_incomplete_sources_cannot_be_quiescent: missing={missing}")
    for snap in snaps:
        if jcs_sha256(snap["observed_state"]) != snap["snapshot_digest"]:
            raise PermissionError(f"w7_witness_snapshot_digest_mismatch: {snap['source_kind']}")
        if snap["pre_read_tip"] != snap["post_read_tip"] and not snap["concurrent_write_detected"]:
            raise PermissionError(f"w7_witness_hidden_concurrent_write: {snap['source_kind']}")
        if plain["consistency_status"] == "QUIESCENT_CONSISTENT" and (
            snap["concurrent_write_detected"] or snap["pre_read_tip"] != snap["post_read_tip"]
        ):
            raise PermissionError("w7_witness_quiescent_invariant_violated")

    unsigned = {k: v for k, v in plain.items() if k not in {"witness_bundle_digest", "signature"}}
    if jcs_sha256(unsigned) != plain["witness_bundle_digest"]:
        raise PermissionError("w7_witness_bundle_digest_mismatch")

    pub = trust_bundle.resolve_role_pubkey(
        role="recovery_witness",
        agent_id=plain["witness_id"],
        key_id=plain["witness_key_id"],
        now_iso=now_iso,
    )
    if not _w7_verify_obj(
        DOMAIN_W7_RECOVERY_WITNESS_V1,
        {"witness_bundle_digest": plain["witness_bundle_digest"]},
        plain["signature"],
        pub,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError("w7_witness_bundle_invalid_signature")
    return plain


def sign_recovery_reentry_authorization(
    *,
    authorization_id: str,
    nonce: str,
    coordination_id: str,
    project_id: str,
    task_id: str,
    expected_witness_bundle_id: str,
    expected_witness_bundle_digest: str,
    expected_source_tips: Mapping[str, str],
    recovery_checkpoint_ref: str | None,
    authorized_action: str,
    target_stage: str,
    forbidden_replay_targets: list[str],
    rationale: str,
    issued_at: str,
    expires_at: str,
    authorizer_id: str,
    authorizer_private_key_seed_hex: str,
    trust_bundle: W7TrustBundle,
    now_iso: str | None = None,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Sign a single-use, time-bounded (<= 3600s) `RecoveryReentryAuthorization v1`."""
    if not isinstance(trust_bundle, W7TrustBundle):
        raise PermissionError("w7_trust_bundle_required")
    aid = _validate_w7_id(authorization_id, "authorization_id")
    n32 = _validate_lower_hex(nonce, _NONCE32_LOWER_RE, "nonce")
    cid = _validate_w7_id(coordination_id, "coordination_id")
    proj = _validate_w7_id(project_id, "project_id")
    tid = _validate_task_id(task_id, "task_id")
    ewid = _validate_w7_id(expected_witness_bundle_id, "expected_witness_bundle_id")
    ewdig = _validate_lower_hex(expected_witness_bundle_digest, _SHA256_LOWER_RE, "expected_witness_bundle_digest")
    if recovery_checkpoint_ref is not None:
        _validate_lower_hex(recovery_checkpoint_ref, _SHA256_LOWER_RE, "recovery_checkpoint_ref")
    if authorized_action not in VALID_W7_RECOVERY_ACTIONS:
        raise ValueError(f"invalid authorized_action: {authorized_action!r}")

    iss_dt = _parse_iso_utc(issued_at, "issued_at")
    exp_dt = _parse_iso_utc(expires_at, "expires_at")
    ttl_s = (exp_dt - iss_dt).total_seconds()
    if ttl_s <= 0.0:
        raise PermissionError("w7_reentry_authorization_non_positive_ttl")
    if ttl_s > float(MAX_W7_REENTRY_AUTH_TTL_SECONDS):
        raise PermissionError(f"w7_reentry_authorization_ttl_exceeded: {ttl_s}s > {MAX_W7_REENTRY_AUTH_TTL_SECONDS}s")

    tips_clean: dict[str, str] = {}
    for k, v in sorted(expected_source_tips.items()):
        if k not in VALID_W7_SOURCE_KINDS:
            raise ValueError(f"unknown source_kind in expected_source_tips: {k!r}")
        tips_clean[k] = _validate_lower_hex(v, _SHA256_LOWER_RE, f"expected_source_tips.{k}")
    if not tips_clean:
        raise ValueError("expected_source_tips must be non-empty")

    dedup_forbidden = sorted(set(str(x).strip() for x in forbidden_replay_targets if str(x).strip()))
    clean_rationale = _validate_nonempty_trimmed(rationale, "rationale")
    auth_agent = validate_canonical_agent_id(authorizer_id, "authorizer_id")
    pub_hex = _ed25519_public_key_from_seed(bytes.fromhex(authorizer_private_key_seed_hex)).hex()
    kid = derive_key_id(pub_hex)
    ref_now = now_iso or issued_at
    pinned_pub = trust_bundle.resolve_role_pubkey(
        role="recovery_authorizer",
        agent_id=auth_agent,
        key_id=kid,
        now_iso=ref_now,
    )
    if pinned_pub != pub_hex:
        raise PermissionError("w7_recovery_authorizer_key_mismatch")

    unsigned = {
        "contract": "factory.w7.recovery-reentry-authorization",
        "contract_version": 1,
        "authorization_id": aid,
        "nonce": n32,
        "coordination_id": cid,
        "project_id": proj,
        "task_id": tid,
        "expected_witness_bundle_id": ewid,
        "expected_witness_bundle_digest": ewdig,
        "expected_source_tips": tips_clean,
        "recovery_checkpoint_ref": recovery_checkpoint_ref,
        "authorized_action": authorized_action,
        "target_stage": target_stage,
        "forbidden_replay_targets": dedup_forbidden,
        "rationale": clean_rationale,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "authorizer_id": auth_agent,
        "authorizer_key_id": kid,
    }
    digest = jcs_sha256(unsigned)
    sig = _w7_sign_obj(
        DOMAIN_W7_REENTRY_AUTH_V1,
        {"authorization_digest": digest},
        authorizer_private_key_seed_hex,
        require_production_crypto=require_production_crypto,
    )
    doc = {**unsigned, "authorization_digest": digest, "signature": sig}
    validate_w7b_contract("recovery_reentry_authorization", doc)
    return doc


def verify_recovery_reentry_authorization(
    auth: Mapping[str, Any],
    *,
    trust_bundle: W7TrustBundle,
    now_iso: str,
    expected_project_id: str | None = None,
    expected_coordination_id: str | None = None,
    expected_task_id: str | None = None,
    check_expiry: bool = True,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Verify schema, TTL <= 3600s, expiry against `now_iso`, digest, and `recovery_authorizer` Ed25519 signature."""
    if not isinstance(trust_bundle, W7TrustBundle):
        raise PermissionError("w7_trust_bundle_required")
    validate_w7b_contract("recovery_reentry_authorization", auth)
    plain = _unfreeze_for_json(auth)
    if expected_project_id is not None and plain["project_id"] != expected_project_id:
        raise PermissionError("w7_reentry_authorization_cross_project_violation")
    if expected_coordination_id is not None and plain["coordination_id"] != expected_coordination_id:
        raise PermissionError("w7_reentry_authorization_coordination_mismatch")
    if expected_task_id is not None and plain["task_id"] != expected_task_id:
        raise PermissionError("w7_reentry_authorization_task_mismatch")

    iss_dt = _parse_iso_utc(plain["issued_at"], "issued_at")
    exp_dt = _parse_iso_utc(plain["expires_at"], "expires_at")
    now_dt = _parse_iso_utc(now_iso, "now_iso")
    ttl_s = (exp_dt - iss_dt).total_seconds()
    if ttl_s <= 0.0 or ttl_s > float(MAX_W7_REENTRY_AUTH_TTL_SECONDS):
        raise PermissionError(f"w7_reentry_authorization_invalid_ttl: {ttl_s}s")
    if check_expiry:
        if now_dt < iss_dt:
            raise PermissionError("w7_reentry_authorization_not_yet_valid")
        if now_dt > exp_dt:
            raise PermissionError("w7_reentry_authorization_expired")

    unsigned = {k: v for k, v in plain.items() if k not in {"authorization_digest", "signature"}}
    if jcs_sha256(unsigned) != plain["authorization_digest"]:
        raise PermissionError("w7_reentry_authorization_digest_mismatch")

    pub = trust_bundle.resolve_role_pubkey(
        role="recovery_authorizer",
        agent_id=plain["authorizer_id"],
        key_id=plain["authorizer_key_id"],
        now_iso=now_iso,
    )
    if not _w7_verify_obj(
        DOMAIN_W7_REENTRY_AUTH_V1,
        {"authorization_digest": plain["authorization_digest"]},
        plain["signature"],
        pub,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError("w7_reentry_authorization_invalid_signature")
    return plain


def sign_recovery_receipt(
    *,
    recovery_receipt_id: str,
    coordination_id: str,
    project_id: str,
    task_id: str,
    authorization_id: str,
    authorization_digest: str,
    pre_witness_bundle_digest: str,
    post_witness_bundle_digest: str,
    executed_action: str,
    recovery_outcome: str,
    resumed_to_lifecycle_state: str | None,
    w6_episode_slots_verified_on_w6_store: bool,
    w6_reentry_episode_id: str | None,
    downstream_receipt_digests: list[str],
    w7_coordination_record_digest: str,
    recorded_at: str,
    coordinator_id: str,
    coordinator_private_key_seed_hex: str,
    trust_bundle: W7TrustBundle,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Sign a `RecoveryReceipt v1` with honest rollback metadata (`full_store_rollback_protected=False`)."""
    if not isinstance(trust_bundle, W7TrustBundle):
        raise PermissionError("w7_trust_bundle_required")
    rrid = _validate_w7_id(recovery_receipt_id, "recovery_receipt_id")
    cid = _validate_w7_id(coordination_id, "coordination_id")
    proj = _validate_w7_id(project_id, "project_id")
    tid = _validate_task_id(task_id, "task_id")
    aid = _validate_w7_id(authorization_id, "authorization_id")
    adig = _validate_lower_hex(authorization_digest, _SHA256_LOWER_RE, "authorization_digest")
    pre_dig = _validate_lower_hex(pre_witness_bundle_digest, _SHA256_LOWER_RE, "pre_witness_bundle_digest")
    post_dig = _validate_lower_hex(post_witness_bundle_digest, _SHA256_LOWER_RE, "post_witness_bundle_digest")
    rec_dig = _validate_lower_hex(w7_coordination_record_digest, _SHA256_LOWER_RE, "w7_coordination_record_digest")
    _parse_iso_utc(recorded_at, "recorded_at")
    if executed_action not in VALID_W7_RECOVERY_ACTIONS:
        raise ValueError(f"invalid executed_action: {executed_action!r}")
    if recovery_outcome not in VALID_W7_RECOVERY_OUTCOMES:
        raise ValueError(f"invalid recovery_outcome: {recovery_outcome!r}")
    if not isinstance(w6_episode_slots_verified_on_w6_store, bool):
        raise ValueError("w6_episode_slots_verified_on_w6_store must be bool")
    if w6_reentry_episode_id is not None:
        _validate_w7_id(w6_reentry_episode_id, "w6_reentry_episode_id")
    if w6_episode_slots_verified_on_w6_store and w6_reentry_episode_id is None:
        raise ValueError("w6_reentry_episode_id required when w6_episode_slots_verified_on_w6_store is True")

    clean_digests = [
        _validate_lower_hex(d, _SHA256_LOWER_RE, f"downstream_receipt_digests[{i}]")
        for i, d in enumerate(downstream_receipt_digests)
    ]
    coord_agent = validate_canonical_agent_id(coordinator_id, "coordinator_id")
    pub_hex = _ed25519_public_key_from_seed(bytes.fromhex(coordinator_private_key_seed_hex)).hex()
    kid = derive_key_id(pub_hex)
    pinned_pub = trust_bundle.resolve_role_pubkey(
        role="lifecycle_coordinator",
        agent_id=coord_agent,
        key_id=kid,
        now_iso=recorded_at,
    )
    if pinned_pub != pub_hex:
        raise PermissionError("w7_lifecycle_coordinator_key_mismatch")

    unsigned = {
        "contract": "factory.w7.recovery-receipt",
        "contract_version": 1,
        "recovery_receipt_id": rrid,
        "coordination_id": cid,
        "project_id": proj,
        "task_id": tid,
        "authorization_id": aid,
        "authorization_digest": adig,
        "pre_witness_bundle_digest": pre_dig,
        "post_witness_bundle_digest": post_dig,
        "executed_action": executed_action,
        "recovery_outcome": recovery_outcome,
        "resumed_to_lifecycle_state": resumed_to_lifecycle_state,
        "w6_episode_slots_verified_on_w6_store": w6_episode_slots_verified_on_w6_store,
        "w6_reentry_episode_id": w6_reentry_episode_id,
        "downstream_receipt_digests": clean_digests,
        "w7_coordination_record_digest": rec_dig,
        "full_store_rollback_protected": False,
        "external_anti_rollback": False,
        "trust_tier": "ci_same_host_supervisor",
        "recorded_at": recorded_at,
        "coordinator_id": coord_agent,
        "coordinator_key_id": kid,
    }
    digest = jcs_sha256(unsigned)
    sig = _w7_sign_obj(
        DOMAIN_W7_RECOVERY_RECEIPT_V1,
        {"receipt_digest": digest},
        coordinator_private_key_seed_hex,
        require_production_crypto=require_production_crypto,
    )
    doc = {**unsigned, "receipt_digest": digest, "signature": sig}
    validate_w7b_contract("recovery_receipt", doc)
    return doc


def verify_recovery_receipt(
    receipt: Mapping[str, Any],
    *,
    trust_bundle: W7TrustBundle,
    now_iso: str,
    expected_project_id: str | None = None,
    expected_coordination_id: str | None = None,
    expected_task_id: str | None = None,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Verify schema, honest durability flags, JCS digest, and `lifecycle_coordinator` Ed25519 signature."""
    if not isinstance(trust_bundle, W7TrustBundle):
        raise PermissionError("w7_trust_bundle_required")
    validate_w7b_contract("recovery_receipt", receipt)
    plain = _unfreeze_for_json(receipt)
    if expected_project_id is not None and plain["project_id"] != expected_project_id:
        raise PermissionError("w7_recovery_receipt_cross_project_violation")
    if expected_coordination_id is not None and plain["coordination_id"] != expected_coordination_id:
        raise PermissionError("w7_recovery_receipt_coordination_mismatch")
    if expected_task_id is not None and plain["task_id"] != expected_task_id:
        raise PermissionError("w7_recovery_receipt_task_mismatch")
    if plain["full_store_rollback_protected"] is not False or plain["external_anti_rollback"] is not False:
        raise PermissionError("w7_recovery_receipt_dishonest_rollback_flags")
    if plain["trust_tier"] != "ci_same_host_supervisor":
        raise PermissionError("w7_recovery_receipt_invalid_trust_tier")

    unsigned = {k: v for k, v in plain.items() if k not in {"receipt_digest", "signature"}}
    if jcs_sha256(unsigned) != plain["receipt_digest"]:
        raise PermissionError("w7_recovery_receipt_digest_mismatch")

    pub = trust_bundle.resolve_role_pubkey(
        role="lifecycle_coordinator",
        agent_id=plain["coordinator_id"],
        key_id=plain["coordinator_key_id"],
        now_iso=now_iso,
    )
    if not _w7_verify_obj(
        DOMAIN_W7_RECOVERY_RECEIPT_V1,
        {"receipt_digest": plain["receipt_digest"]},
        plain["signature"],
        pub,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError("w7_recovery_receipt_invalid_signature")
    return plain


# ---------------------------------------------------------------------------
# 4. Strictly Read-Only Two-Pass W7RecoveryWitness (`W7-07`)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class W7WitnessTargetBundle:
    """Explicit read-only target handles/paths observed by `W7RecoveryWitness` via public APIs ONLY."""

    w7_store: W7CoordinationStore
    task_ledger_path: Path | str | None = None
    w5_s3_ledger: ExecutionLedgerStore | None = None
    w5_s3_authorization_id: str | None = None
    w5_s3_experiment_id: str | None = None
    w5_s3_execution_id: str | None = None
    w5_s4_store: W5S4ReviewLedgerStore | None = None
    w5_s5_staging_store: W5S5PublicationStagingStore | None = None
    w5_s5_proposal_id: str | None = None
    w5_s5_t11_idempotency_key: str | None = None
    w5_s5_publication_authorization_id: str | None = None
    w5_s5_promotion_store: W5S5PromotionLedgerStore | None = None
    w5_s5_promotion_intent_id: str | None = None
    w6_experience_store: W6ExperienceStore | None = None
    w6_episode_id: str | None = None
    w6_memory_store: W6MemoryStore | None = None
    upkb_db_path: Path | str | None = None
    w5_s5_trust_bundle: W5S5TrustBundle | None = None


def _fingerprint_source_identity(label: str, path_or_id: Path | str) -> str:
    raw = str(Path(path_or_id).resolve()) if isinstance(path_or_id, Path) else str(path_or_id)
    return f"{label}:{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]}"


class W7RecoveryWitness:
    """Strictly read-only two-pass cross-layer witness (`W7-07`).

    NEVER mutates any store, NEVER queries internal `w5_s3_*` SQLite tables, and NEVER
    fabricates global chain tips for entity-scoped APIs (`snapshot_scope="scoped_entity_public_api"`).
    """

    def __init__(
        self,
        *,
        w7_trust_bundle: W7TrustBundle,
        allowed_projects: frozenset[str],
        witness_id: str,
        witness_private_key_seed_hex: str,
        clock: Callable[[], str] | None = None,
        require_production_crypto: bool = False,
    ) -> None:
        if not isinstance(w7_trust_bundle, W7TrustBundle):
            raise PermissionError("w7_trust_bundle_required")
        if not isinstance(allowed_projects, frozenset) or not allowed_projects:
            raise ValueError("allowed_projects must be a non-empty frozenset")
        self._trust_bundle = w7_trust_bundle
        self._allowed_projects = allowed_projects
        self._witness_id = validate_canonical_agent_id(witness_id, "witness_id")
        self._witness_priv = witness_private_key_seed_hex
        self._clock = clock or _utc_now_iso
        self._require_production_crypto = bool(require_production_crypto)

    def _assert_project_allowed(self, project_id: str) -> str:
        proj = _validate_w7_id(project_id, "project_id")
        if proj not in self._allowed_projects:
            raise PermissionError(f"w7_cross_project_violation: {proj!r} not in allowed_projects")
        return proj

    def _observe_once(
        self,
        *,
        project_id: str,
        coordination_id: str,
        task_id: str,
        targets: W7WitnessTargetBundle,
        now_iso: str,
    ) -> tuple[dict[str, tuple[str, str, str, str, dict[str, Any], str]], bool]:
        """Single read-only pass across all configured targets.

        Returns `(observations_by_kind, any_corrupt_or_unavailable)` where each entry is:
        `(source_identity, schema_or_git_version, snapshot_scope, read_only_method, observed_state, tip_hex)`.
        """
        obs: dict[str, tuple[str, str, str, str, dict[str, Any], str]] = {}
        corrupt = False

        # 1. w7_coordination (always observed — full_chain_tip)
        try:
            rep_w7 = targets.w7_store.verify_integrity(
                project_id=project_id,
                w7_trust_bundle=self._trust_bundle,
                now_iso=now_iso,
            )
            lin = targets.w7_store.get_lineage(project_id=project_id, coordination_id=coordination_id)
            if lin is None:
                corrupt = True
                w7_state = {
                    "coordination_id": coordination_id,
                    "lifecycle_state": "MISSING",
                    "lineage_digest": GENESIS_W7_EVENT_HASH,
                    "staged_receipt_present": False,
                    "integrity_ok": False,
                    "verified_events_count": int(rep_w7.verified_events_count),
                }
                w7_tip = GENESIS_W7_EVENT_HASH
            else:
                exec_id = targets.w5_s3_execution_id or lin["layer_bindings"].get("execution_id")
                staged_present = (
                    targets.w7_store.get_staged_execution_evidence(
                        project_id=project_id,
                        coordination_id=coordination_id,
                        execution_id=str(exec_id),
                    )
                    is not None
                    if exec_id
                    else False
                )
                if not rep_w7.ok:
                    corrupt = True
                w7_state = {
                    "coordination_id": coordination_id,
                    "lifecycle_state": str(lin["lifecycle_state"]),
                    "lineage_digest": str(lin["lineage_digest"]),
                    "staged_receipt_present": bool(staged_present),
                    "integrity_ok": bool(rep_w7.ok),
                    "verified_events_count": int(rep_w7.verified_events_count),
                }
                w7_tip = str(rep_w7.chain_tip_hash)
            obs["w7_coordination"] = (
                _fingerprint_source_identity("w7_coordination", targets.w7_store.db_path),
                "w7-b-1.0.0",
                "full_chain_tip",
                "w7_store_ro",
                w7_state,
                w7_tip,
            )
        except Exception:
            corrupt = True
            w7_err_state = {
                "coordination_id": coordination_id,
                "lifecycle_state": "UNAVAILABLE",
                "lineage_digest": GENESIS_W7_EVENT_HASH,
                "staged_receipt_present": False,
                "integrity_ok": False,
                "verified_events_count": 0,
            }
            obs["w7_coordination"] = (
                _fingerprint_source_identity("w7_coordination", targets.w7_store.db_path),
                "w7-b-1.0.0",
                "full_chain_tip",
                "w7_store_ro",
                w7_err_state,
                jcs_sha256(w7_err_state),
            )

        # 2. task_ledger (full_chain_tip via public factory_runner.task_ledger.read_ledger)
        if targets.task_ledger_path is not None:
            tl_path = Path(targets.task_ledger_path)
            try:
                snap = task_ledger_read_ledger(tl_path, task_id)
                seq_num = len(snap.events)
                exists = seq_num > 0
                tl_head = str(snap.head_hash) if snap.head_hash else GENESIS_W7_EVENT_HASH
                tl_state = {
                    "task_id": task_id,
                    "status": snap.status,
                    "sequence": seq_num,
                    "head_hash": tl_head,
                    "exists": bool(exists),
                }
                tl_tip = tl_head
            except (LedgerIntegrityError, LedgerError, OSError, ValueError):
                corrupt = True
                tl_state = {
                    "task_id": task_id,
                    "status": None,
                    "sequence": 0,
                    "head_hash": GENESIS_W7_EVENT_HASH,
                    "exists": False,
                }
                tl_tip = jcs_sha256(tl_state)
            obs["task_ledger"] = (
                _fingerprint_source_identity("task_ledger", tl_path),
                "task-ledger-v1",
                "full_chain_tip",
                "task_ledger_read_ledger",
                tl_state,
                tl_tip,
            )

        # 3. w5_s3_ledger (STRICTLY scoped_entity_public_api: get_grant_state & is_experiment_locked ONLY!)
        if targets.w5_s3_ledger is not None:
            try:
                s3_path = _assert_authentic_w5_s3_ledger_instance(targets.w5_s3_ledger)
                fresh_s3 = ExecutionLedgerStore(s3_path)
                grant_state = (
                    ExecutionLedgerStore.get_grant_state(fresh_s3, targets.w5_s3_authorization_id)
                    if targets.w5_s3_authorization_id
                    else None
                )
                exp_locked = (
                    bool(ExecutionLedgerStore.is_experiment_locked(fresh_s3, targets.w5_s3_experiment_id))
                    if targets.w5_s3_experiment_id
                    else None
                )
                staged_in_w7 = bool(obs["w7_coordination"][4]["staged_receipt_present"])
                s3_state = {
                    "authorization_id": targets.w5_s3_authorization_id,
                    "experiment_id": targets.w5_s3_experiment_id,
                    "grant_state": grant_state,
                    "experiment_locked": exp_locked,
                    "staged_receipt_present_in_w7": staged_in_w7,
                }
                s3_tip = jcs_sha256(s3_state)
                s3_ident = _fingerprint_source_identity("w5_s3_ledger", s3_path)
            except Exception:
                corrupt = True
                s3_state = {
                    "authorization_id": targets.w5_s3_authorization_id,
                    "experiment_id": targets.w5_s3_experiment_id,
                    "grant_state": None,
                    "experiment_locked": None,
                    "staged_receipt_present_in_w7": False,
                }
                s3_tip = jcs_sha256(s3_state)
                s3_ident = "w5_s3_ledger:unavailable"
            obs["w5_s3_ledger"] = (
                s3_ident,
                "w5-s3-public-api",
                "scoped_entity_public_api",
                "w5_s3_public_api",
                s3_state,
                s3_tip,
            )

        # 4. w5_s4_ledger (scoped_entity_public_api)
        if targets.w5_s4_store is not None:
            try:
                exec_id = targets.w5_s3_execution_id
                ex_state_row = targets.w5_s4_store.get_execution_state(exec_id) if exec_id else None
                critic_revs = targets.w5_s4_store.list_critic_reviews()
                ver_decs = targets.w5_s4_store.list_verification_decisions()
                wm_ep, wm_rs = targets.w5_s4_store.get_trust_watermarks()
                scoped_critics = [r for r in critic_revs if exec_id is None or r.get("execution_id") == exec_id]
                scoped_decs = [d for d in ver_decs if exec_id is None or d.get("execution_id") == exec_id]
                latest_verdict = str(scoped_decs[-1]["verdict"]) if scoped_decs else None
                exec_state_str = str(ex_state_row.get("state") or ex_state_row.get("status")) if isinstance(ex_state_row, Mapping) else None
                s4_state = {
                    "execution_id": exec_id,
                    "execution_state": exec_state_str,
                    "critic_reviews_count": len(scoped_critics),
                    "verification_decisions_count": len(scoped_decs),
                    "latest_verdict": latest_verdict,
                    "trust_watermark_epoch": int(wm_ep),
                    "trust_watermark_revocation_seq": int(wm_rs),
                }
                s4_tip = jcs_sha256(s4_state)
                s4_ident = _fingerprint_source_identity("w5_s4_ledger", getattr(targets.w5_s4_store, "db_path", "w5_s4"))
            except Exception:
                corrupt = True
                s4_state = {
                    "execution_id": targets.w5_s3_execution_id,
                    "execution_state": None,
                    "critic_reviews_count": 0,
                    "verification_decisions_count": 0,
                    "latest_verdict": None,
                    "trust_watermark_epoch": 0,
                    "trust_watermark_revocation_seq": 0,
                }
                s4_tip = jcs_sha256(s4_state)
                s4_ident = "w5_s4_ledger:unavailable"
            obs["w5_s4_ledger"] = (
                s4_ident,
                "w5-s4-public-api",
                "scoped_entity_public_api",
                "w5_s4_public_api",
                s4_state,
                s4_tip,
            )

        # 5. w5_s5_staging (scoped_entity_public_api)
        if targets.w5_s5_staging_store is not None:
            try:
                prop = (
                    targets.w5_s5_staging_store.get_proposal(targets.w5_s5_proposal_id)
                    if targets.w5_s5_proposal_id
                    else None
                )
                res = (
                    targets.w5_s5_staging_store.get_publication_reservation(targets.w5_s5_publication_authorization_id)
                    if targets.w5_s5_publication_authorization_id
                    else None
                )
                pub_rcpt = (
                    targets.w5_s5_staging_store.get_publication_receipt(targets.w5_s5_t11_idempotency_key)
                    if targets.w5_s5_t11_idempotency_key
                    else None
                )
                inflight = targets.w5_s5_staging_store.list_inflight_publications()
                pub_dig = jcs_sha256(_unfreeze_for_json(pub_rcpt)) if pub_rcpt is not None else None
                s5s_state = {
                    "proposal_id": targets.w5_s5_proposal_id,
                    "proposal_status": str(prop.get("status")) if isinstance(prop, Mapping) and prop.get("status") is not None else None,
                    "reservation_status": str(res.get("status")) if isinstance(res, Mapping) and res.get("status") is not None else None,
                    "publication_receipt_present": pub_rcpt is not None,
                    "publication_receipt_digest": pub_dig,
                    "inflight_publications_count": len(inflight),
                }
                s5s_tip = jcs_sha256(s5s_state)
                s5s_ident = _fingerprint_source_identity("w5_s5_staging", getattr(targets.w5_s5_staging_store, "db_path", "w5_s5_staging"))
            except Exception:
                corrupt = True
                s5s_state = {
                    "proposal_id": targets.w5_s5_proposal_id,
                    "proposal_status": None,
                    "reservation_status": None,
                    "publication_receipt_present": False,
                    "publication_receipt_digest": None,
                    "inflight_publications_count": 0,
                }
                s5s_tip = jcs_sha256(s5s_state)
                s5s_ident = "w5_s5_staging:unavailable"
            obs["w5_s5_staging"] = (
                s5s_ident,
                "w5-s5-staging-public-api",
                "scoped_entity_public_api",
                "w5_s5_public_api",
                s5s_state,
                s5s_tip,
            )

        # 6. w5_s5_promotion (full_chain_tip)
        if targets.w5_s5_promotion_store is not None:
            try:
                intent = (
                    targets.w5_s5_promotion_store.get_intent(targets.w5_s5_promotion_intent_id)
                    if targets.w5_s5_promotion_intent_id
                    else None
                )
                inflight_intents = targets.w5_s5_promotion_store.list_inflight_intents()
                promo_events = targets.w5_s5_promotion_store.list_events(project_id=project_id)
                chain_valid = True
                try:
                    targets.w5_s5_promotion_store.verify_event_hash_chain(project_id=project_id)
                except Exception:
                    chain_valid = False
                    corrupt = True
                s5p_state = {
                    "promotion_intent_id": targets.w5_s5_promotion_intent_id,
                    "intent_state": str(intent["state"]) if isinstance(intent, Mapping) and intent.get("state") is not None else None,
                    "final_outcome": str(intent["final_outcome"]) if isinstance(intent, Mapping) and intent.get("final_outcome") is not None else None,
                    "inflight_intents_count": len(inflight_intents),
                    "events_count": len(promo_events),
                    "hash_chain_valid": chain_valid,
                }
                s5p_tip = str(promo_events[-1]["event_hash"]) if promo_events else GENESIS_W7_EVENT_HASH
                s5p_ident = _fingerprint_source_identity("w5_s5_promotion", getattr(targets.w5_s5_promotion_store, "db_path", "w5_s5_promo"))
            except Exception:
                corrupt = True
                s5p_state = {
                    "promotion_intent_id": targets.w5_s5_promotion_intent_id,
                    "intent_state": None,
                    "final_outcome": None,
                    "inflight_intents_count": 0,
                    "events_count": 0,
                    "hash_chain_valid": False,
                }
                s5p_tip = jcs_sha256(s5p_state)
                s5p_ident = "w5_s5_promotion:unavailable"
            obs["w5_s5_promotion"] = (
                s5p_ident,
                "w5-s5-promotion-v1",
                "full_chain_tip",
                "w5_s5_public_api",
                s5p_state,
                s5p_tip,
            )

        # 7. w6_experience (full_chain_tip)
        if targets.w6_experience_store is not None:
            try:
                w6_rep = targets.w6_experience_store.verify_integrity(project_id=project_id)
                if not w6_rep.ok:
                    corrupt = True
                ep = (
                    targets.w6_experience_store.get_episode(project_id=project_id, episode_id=targets.w6_episode_id)
                    if targets.w6_episode_id
                    else None
                )
                w6e_state = {
                    "episode_id": targets.w6_episode_id,
                    "episode_state": str(ep["state"]) if isinstance(ep, Mapping) and ep.get("state") is not None else None,
                    "episode_digest": str(ep["episode_digest"]) if isinstance(ep, Mapping) and ep.get("episode_digest") is not None else None,
                    "integrity_ok": bool(w6_rep.ok),
                    "events_count": int(getattr(w6_rep, "verified_events_count", getattr(w6_rep, "events_verified", 0))),
                }
                w6e_tip = str(getattr(w6_rep, "chain_tip_hash", getattr(w6_rep, "head_event_hash", None)) or jcs_sha256(w6e_state))
                if not _SHA256_LOWER_RE.fullmatch(w6e_tip):
                    w6e_tip = jcs_sha256(w6e_state)
                w6e_ident = _fingerprint_source_identity("w6_experience", getattr(targets.w6_experience_store, "db_path", "w6_exp"))
            except Exception:
                corrupt = True
                w6e_state = {
                    "episode_id": targets.w6_episode_id,
                    "episode_state": None,
                    "episode_digest": None,
                    "integrity_ok": False,
                    "events_count": 0,
                }
                w6e_tip = jcs_sha256(w6e_state)
                w6e_ident = "w6_experience:unavailable"
            obs["w6_experience"] = (
                w6e_ident,
                "w6-experience-v1",
                "full_chain_tip",
                "w6_public_api",
                w6e_state,
                w6e_tip,
            )

        # 8. w6_memory (full_chain_tip)
        if targets.w6_memory_store is not None:
            try:
                w6m_rep = targets.w6_memory_store.verify_integrity(project_id=project_id)
                if not w6m_rep.ok:
                    corrupt = True
                pending_sync = int(getattr(w6m_rep, "pending_graph_sync_count", 0))
                w6m_state = {
                    "integrity_ok": bool(w6m_rep.ok),
                    "events_count": int(getattr(w6m_rep, "verified_events_count", getattr(w6m_rep, "events_verified", 0))),
                    "pending_graph_sync_count": pending_sync,
                }
                w6m_tip = str(getattr(w6m_rep, "chain_tip_hash", getattr(w6m_rep, "head_event_hash", None)) or jcs_sha256(w6m_state))
                if not _SHA256_LOWER_RE.fullmatch(w6m_tip):
                    w6m_tip = jcs_sha256(w6m_state)
                w6m_ident = _fingerprint_source_identity("w6_memory", getattr(targets.w6_memory_store, "db_path", "w6_mem"))
            except Exception:
                corrupt = True
                w6m_state = {
                    "integrity_ok": False,
                    "events_count": 0,
                    "pending_graph_sync_count": 0,
                }
                w6m_tip = jcs_sha256(w6m_state)
                w6m_ident = "w6_memory:unavailable"
            obs["w6_memory"] = (
                w6m_ident,
                "w6-memory-v1",
                "full_chain_tip",
                "w6_public_api",
                w6m_state,
                w6m_tip,
            )

        # 9. upkb_target (full_chain_tip strictly read-only via verify_upkb_world_integrity)
        if targets.upkb_db_path is not None:
            upkb_p = Path(targets.upkb_db_path)
            try:
                upkb_rep = verify_upkb_world_integrity(
                    upkb_p,
                    project_id=project_id,
                    trust_bundle=targets.w5_s5_trust_bundle,
                )
                if not upkb_rep.ok or str(upkb_rep.ddl_manifest_jcs_sha256) != UPKB_DDL_MANIFEST_V0006_JCS_SHA256:
                    corrupt = True
                head_ev = str(upkb_rep.head_event_hash) if upkb_rep.head_event_hash and _SHA256_LOWER_RE.fullmatch(str(upkb_rep.head_event_hash)) else GENESIS_W7_EVENT_HASH
                upkb_state = {
                    "integrity_ok": bool(upkb_rep.ok),
                    "ddl_manifest_jcs_sha256": str(upkb_rep.ddl_manifest_jcs_sha256),
                    "world_events_count": int(upkb_rep.world_events_count),
                    "world_assertions_count": int(upkb_rep.world_assertions_count),
                    "head_event_hash": head_ev,
                }
                upkb_tip = head_ev
            except Exception:
                corrupt = True
                upkb_state = {
                    "integrity_ok": False,
                    "ddl_manifest_jcs_sha256": GENESIS_W7_EVENT_HASH,
                    "world_events_count": 0,
                    "world_assertions_count": 0,
                    "head_event_hash": GENESIS_W7_EVENT_HASH,
                }
                upkb_tip = jcs_sha256(upkb_state)
            obs["upkb_target"] = (
                _fingerprint_source_identity("upkb_target", upkb_p),
                UPKB_DDL_MANIFEST_V0006_JCS_SHA256,
                "full_chain_tip",
                "upkb_verify_world_integrity_ro",
                upkb_state,
                upkb_tip,
            )

        return obs, corrupt

    def capture_witness_bundle(
        self,
        *,
        witness_bundle_id: str,
        project_id: str,
        coordination_id: str,
        task_id: str,
        targets: W7WitnessTargetBundle,
        between_passes_hook: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Perform strictly read-only two-pass stability inspection across all targets and sign `RecoveryWitnessBundle v1`."""
        proj = self._assert_project_allowed(project_id)
        cid = _validate_w7_id(coordination_id, "coordination_id")
        tid = _validate_task_id(task_id, "task_id")

        started_at = self._clock()
        pass1, corrupt1 = self._observe_once(
            project_id=proj,
            coordination_id=cid,
            task_id=tid,
            targets=targets,
            now_iso=started_at,
        )
        if between_passes_hook is not None:
            between_passes_hook()
        finished_at = self._clock()
        if _parse_iso_utc(finished_at, "observed_finished_at") < _parse_iso_utc(started_at, "observed_started_at"):
            finished_at = started_at
        pass2, corrupt2 = self._observe_once(
            project_id=proj,
            coordination_id=cid,
            task_id=tid,
            targets=targets,
            now_iso=finished_at,
        )

        snapshots: list[dict[str, Any]] = []
        any_concurrent = False
        for sk in sorted(set(pass1.keys()) | set(pass2.keys())):
            s1 = pass1.get(sk)
            s2 = pass2.get(sk)
            if s1 is None or s2 is None:
                corrupt2 = True
                continue
            ident, ver, scope, method, state1, tip1 = s1
            _, _, _, _, state2, tip2 = s2
            dig1 = jcs_sha256(state1)
            dig2 = jcs_sha256(state2)
            conc = (tip1 != tip2) or (dig1 != dig2)
            if conc:
                any_concurrent = True
            snapshots.append(
                {
                    "source_kind": sk,
                    "source_identity": ident,
                    "observed_at": finished_at,
                    "schema_or_git_version": ver,
                    "snapshot_scope": scope,
                    "pre_read_tip": tip1,
                    "post_read_tip": tip2,
                    "observed_state": state2,
                    "snapshot_digest": dig2,
                    "read_only_method": method,
                    "concurrent_write_detected": conc,
                }
            )

        observed_kinds = set(pass1.keys()) & set(pass2.keys())
        missing_sources = set(VALID_W7_SOURCE_KINDS) - observed_kinds
        if corrupt1 or corrupt2 or bool(missing_sources):
            status = "SOURCE_UNAVAILABLE_OR_CORRUPT"
        elif any_concurrent:
            status = "NON_ATOMIC_SNAPSHOT"
        else:
            status = "QUIESCENT_CONSISTENT"

        return sign_recovery_witness_bundle(
            witness_bundle_id=witness_bundle_id,
            coordination_id=cid,
            project_id=proj,
            task_id=tid,
            observed_started_at=started_at,
            observed_finished_at=finished_at,
            consistency_status=status,
            source_snapshots=snapshots,
            witness_id=self._witness_id,
            witness_private_key_seed_hex=self._witness_priv,
            trust_bundle=self._trust_bundle,
            now_iso=finished_at,
            require_production_crypto=self._require_production_crypto,
        )


# ---------------------------------------------------------------------------
# 5. Deterministic Section 8.4 Policy Evaluation & W7RecoveryAuthorizer (`W7-08`)
# ---------------------------------------------------------------------------


def _snapshots_by_kind(witness_bundle: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(s["source_kind"]): dict(s) for s in witness_bundle["source_snapshots"]}


def _validate_section_8_4_action_legality(
    *,
    witness_bundle: Mapping[str, Any],
    authorized_action: str,
    target_stage: str,
    forbidden_replay_targets: list[str],
) -> None:
    """Enforce Section 8.4 deterministic recovery decision table fail-closed."""
    consistency = str(witness_bundle["consistency_status"])
    if consistency != "QUIESCENT_CONSISTENT":
        if authorized_action != "QUARANTINE_ESCALATE":
            raise PermissionError(
                f"w7_non_quiescent_witness_blocks_mutating_recovery: status={consistency!r} action={authorized_action!r}"
            )
        return

    by_kind = _snapshots_by_kind(witness_bundle)
    missing_sources = set(VALID_W7_SOURCE_KINDS) - set(by_kind.keys())
    if missing_sources and authorized_action != "QUARANTINE_ESCALATE":
        raise PermissionError(
            f"w7_witness_incomplete_sources_blocks_mutating_recovery: missing={sorted(missing_sources)}"
        )
    s3_snap = by_kind.get("w5_s3_ledger")
    s4_snap = by_kind.get("w5_s4_ledger")
    s5_stg_snap = by_kind.get("w5_s5_staging")
    s5_promo_snap = by_kind.get("w5_s5_promotion")

    if s3_snap is not None:
        s3 = s3_snap["observed_state"]
        gstate = s3.get("grant_state")
        s3_auth_id = s3.get("authorization_id")
        staged_present = bool(s3.get("staged_receipt_present_in_w7"))
        s4_reviewed = bool(
            s4_snap is not None
            and (
                int(s4_snap["observed_state"].get("critic_reviews_count", 0)) > 0
                or int(s4_snap["observed_state"].get("verification_decisions_count", 0)) > 0
            )
        )

        if gstate in {"RESERVED", "STARTED"}:
            if authorized_action != "QUARANTINE_ESCALATE":
                raise PermissionError(
                    f"w7_w5_s3_non_terminal_grant_requires_quarantine: grant_state={gstate!r}"
                )
        elif gstate == "CONSUMED":
            if not staged_present and not s4_reviewed and authorized_action == "RECONCILE_FORWARD":
                raise PermissionError("w7_w5_s3_receipt_unrecoverable_lost_response")
            if authorized_action == "AUTHORIZED_NEW_REENTRY_EPISODE":
                raise PermissionError("w7_w5_s3_consumed_grant_cannot_reenter_new_episode")
        elif gstate == "BURNED":
            if authorized_action == "COMPENSATE_ABORT":
                raise PermissionError("w7_w5_s3_burned_cannot_compensate_abort")
            if authorized_action == "RECONCILE_FORWARD":
                raise PermissionError("w7_w5_s3_burned_cannot_reconcile_forward")
            if authorized_action == "AUTHORIZED_NEW_REENTRY_EPISODE":
                if s3.get("experiment_locked") is not False:
                    raise PermissionError("w7_w5_s3_burned_experiment_still_locked")
                if s3_auth_id and str(s3_auth_id) not in forbidden_replay_targets:
                    raise PermissionError("w7_w5_s3_burned_auth_must_be_in_forbidden_replay_targets")
                if s5_stg_snap is not None:
                    stg = s5_stg_snap["observed_state"]
                    if stg.get("publication_receipt_present") or stg.get("proposal_status") is not None:
                        raise PermissionError("w7_w5_s3_burned_reentry_blocked_by_downstream_s5_staging")
                if s5_promo_snap is not None:
                    pr = s5_promo_snap["observed_state"]
                    if pr.get("intent_state") is not None or int(pr.get("inflight_intents_count", 0)) > 0:
                        raise PermissionError("w7_w5_s3_burned_reentry_blocked_by_downstream_s5_promotion")

    if authorized_action == "COMPENSATE_ABORT" and target_stage != "ABORTED":
        raise PermissionError("w7_compensate_abort_requires_aborted_target_stage")
    if authorized_action == "QUARANTINE_ESCALATE" and target_stage != "QUARANTINED":
        raise PermissionError("w7_quarantine_escalate_requires_quarantined_target_stage")


class W7RecoveryAuthorizer:
    """Role-separated issuer of single-use, time-bounded `RecoveryReentryAuthorization v1` (`W7-08`)."""

    def __init__(
        self,
        *,
        w7_trust_bundle: W7TrustBundle,
        allowed_projects: frozenset[str],
        authorizer_id: str,
        authorizer_private_key_seed_hex: str,
        clock: Callable[[], str] | None = None,
        require_production_crypto: bool = False,
    ) -> None:
        if not isinstance(w7_trust_bundle, W7TrustBundle):
            raise PermissionError("w7_trust_bundle_required")
        if not isinstance(allowed_projects, frozenset) or not allowed_projects:
            raise ValueError("allowed_projects must be a non-empty frozenset")
        self._trust_bundle = w7_trust_bundle
        self._allowed_projects = allowed_projects
        self._authorizer_id = validate_canonical_agent_id(authorizer_id, "authorizer_id")
        self._authorizer_priv = authorizer_private_key_seed_hex
        self._clock = clock or _utc_now_iso
        self._require_production_crypto = bool(require_production_crypto)

    def issue_reentry_authorization(
        self,
        *,
        authorization_id: str,
        witness_bundle: Mapping[str, Any],
        authorized_action: str,
        target_stage: str,
        rationale: str,
        ttl_seconds: int = 900,
        recovery_checkpoint_ref: str | None = None,
        forbidden_replay_targets: list[str] | None = None,
        nonce: str | None = None,
    ) -> dict[str, Any]:
        """Inspect a verified witness bundle, enforce Section 8.4 legality, and sign a single-use authorization."""
        now_iso = self._clock()
        wb = verify_recovery_witness_bundle(
            witness_bundle,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            require_production_crypto=self._require_production_crypto,
        )
        proj = str(wb["project_id"])
        if proj not in self._allowed_projects:
            raise PermissionError(f"w7_cross_project_violation: {proj!r} not in allowed_projects")
        if wb["witness_id"] == self._authorizer_id:
            raise PermissionError("w7_role_separation_violation: witness cannot authorize recovery")
        if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or ttl_seconds <= 0:
            raise PermissionError("w7_reentry_authorization_invalid_ttl")
        if ttl_seconds > MAX_W7_REENTRY_AUTH_TTL_SECONDS:
            raise PermissionError(
                f"w7_reentry_authorization_ttl_exceeded: {ttl_seconds}s > {MAX_W7_REENTRY_AUTH_TTL_SECONDS}s"
            )

        forbidden = list(forbidden_replay_targets or [])
        by_kind = _snapshots_by_kind(wb)
        s3_snap = by_kind.get("w5_s3_ledger")
        if s3_snap is not None:
            s3_aid = s3_snap["observed_state"].get("authorization_id")
            s3_gs = s3_snap["observed_state"].get("grant_state")
            if s3_aid and s3_gs in {"RESERVED", "STARTED", "CONSUMED", "BURNED"} and str(s3_aid) not in forbidden:
                forbidden.append(str(s3_aid))
        s5s_snap = by_kind.get("w5_s5_staging")
        if s5s_snap is not None:
            if s5s_snap["observed_state"].get("publication_receipt_present") and s5s_snap["observed_state"].get("proposal_id"):
                pid = str(s5s_snap["observed_state"]["proposal_id"])
                if pid not in forbidden:
                    forbidden.append(pid)

        _validate_section_8_4_action_legality(
            witness_bundle=wb,
            authorized_action=authorized_action,
            target_stage=target_stage,
            forbidden_replay_targets=forbidden,
        )

        expected_tips = {str(s["source_kind"]): str(s["post_read_tip"]) for s in wb["source_snapshots"]}
        iss_dt = _parse_iso_utc(now_iso, "issued_at")
        exp_iso = (iss_dt + timedelta(seconds=ttl_seconds)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        actual_nonce = nonce if nonce is not None else secrets.token_hex(16)

        return sign_recovery_reentry_authorization(
            authorization_id=authorization_id,
            nonce=actual_nonce,
            coordination_id=str(wb["coordination_id"]),
            project_id=proj,
            task_id=str(wb["task_id"]),
            expected_witness_bundle_id=str(wb["witness_bundle_id"]),
            expected_witness_bundle_digest=str(wb["witness_bundle_digest"]),
            expected_source_tips=expected_tips,
            recovery_checkpoint_ref=recovery_checkpoint_ref,
            authorized_action=authorized_action,
            target_stage=target_stage,
            forbidden_replay_targets=forbidden,
            rationale=rationale,
            issued_at=now_iso,
            expires_at=exp_iso,
            authorizer_id=self._authorizer_id,
            authorizer_private_key_seed_hex=self._authorizer_priv,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            require_production_crypto=self._require_production_crypto,
        )


# ---------------------------------------------------------------------------
# 6. Independent W7RecoveryAuditor (`W7-12`)
# ---------------------------------------------------------------------------


class W7RecoveryAuditor:
    """Independent distinct `recovery_auditor` verifying recovery receipts before `RECOVERED`/`ABORTED` (`W7-12`)."""

    def __init__(
        self,
        *,
        w7_trust_bundle: W7TrustBundle,
        allowed_projects: frozenset[str],
        auditor_id: str,
        auditor_private_key_seed_hex: str,
        clock: Callable[[], str] | None = None,
        require_production_crypto: bool = False,
    ) -> None:
        if not isinstance(w7_trust_bundle, W7TrustBundle):
            raise PermissionError("w7_trust_bundle_required")
        if not isinstance(allowed_projects, frozenset) or not allowed_projects:
            raise ValueError("allowed_projects must be a non-empty frozenset")
        self._trust_bundle = w7_trust_bundle
        self._allowed_projects = allowed_projects
        self._auditor_id = validate_canonical_agent_id(auditor_id, "auditor_id")
        self._auditor_priv = auditor_private_key_seed_hex
        self._clock = clock or _utc_now_iso
        self._require_production_crypto = bool(require_production_crypto)

    def audit_recovery(
        self,
        *,
        audit_verdict_id: str,
        store: W7CoordinationStore,
        target_envelope: Mapping[str, Any],
        pre_witness_bundle: Mapping[str, Any],
        post_witness_bundle: Mapping[str, Any],
        reentry_authorization: Mapping[str, Any],
        recovery_receipt: Mapping[str, Any],
        w6_experience_store: W6ExperienceStore | None = None,
        w6_trust_bundle: W6TrustBundle | None = None,
        compensation_evidence: W7CompensationEvidenceBundle | None = None,
        compensation_now_iso: str | None = None,
    ) -> dict[str, Any]:
        """Independently verify all 6 canonical audit checks and sign `CrossLayerAuditVerdict v1`."""
        now_iso = self._clock()
        findings: list[str] = []

        # Enforce distinct recovery_auditor role binding immediately (blocks coordinator self-audit!)
        aud_pub = _ed25519_public_key_from_seed(bytes.fromhex(self._auditor_priv)).hex()
        aud_kid = derive_key_id(aud_pub)
        pinned_aud_pub = self._trust_bundle.resolve_role_pubkey(
            role="recovery_auditor",
            agent_id=self._auditor_id,
            key_id=aud_kid,
            now_iso=now_iso,
        )
        if pinned_aud_pub != aud_pub:
            raise PermissionError("w7_recovery_auditor_key_mismatch")

        # Verify target envelope first to establish canonical IDs
        env = verify_cross_layer_lineage_envelope(
            target_envelope,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            require_production_crypto=self._require_production_crypto,
        )
        proj = str(env["project_id"])
        cid = str(env["coordination_id"])
        tid = str(env["task_id"])
        if proj not in self._allowed_projects:
            raise PermissionError(f"w7_cross_project_violation: {proj!r} not in allowed_projects")

        # 1. lineage_chain_intact
        lineage_ok = True
        rep = store.verify_integrity(project_id=proj, w7_trust_bundle=self._trust_bundle, now_iso=now_iso)
        if not rep.ok or not rep.signature_reverification_performed:
            lineage_ok = False
            findings.append(f"store_integrity_failed:{rep.failure_reason}")

        # 2. witness_consistency_valid
        witness_ok = True
        pre_wb: dict[str, Any] | None = None
        post_wb: dict[str, Any] | None = None
        try:
            pre_wb = verify_recovery_witness_bundle(
                pre_witness_bundle,
                trust_bundle=self._trust_bundle,
                now_iso=now_iso,
                expected_project_id=proj,
                expected_coordination_id=cid,
                expected_task_id=tid,
                require_production_crypto=self._require_production_crypto,
            )
            if pre_wb["consistency_status"] != "QUIESCENT_CONSISTENT":
                witness_ok = False
                findings.append(f"pre_witness_not_quiescent:{pre_wb['consistency_status']}")
        except Exception as exc:
            witness_ok = False
            findings.append(f"pre_witness_invalid:{exc}")

        try:
            post_wb = verify_recovery_witness_bundle(
                post_witness_bundle,
                trust_bundle=self._trust_bundle,
                now_iso=now_iso,
                expected_project_id=proj,
                expected_coordination_id=cid,
                expected_task_id=tid,
                require_production_crypto=self._require_production_crypto,
            )
            if post_wb["consistency_status"] != "QUIESCENT_CONSISTENT":
                witness_ok = False
                findings.append(f"post_witness_not_quiescent:{post_wb['consistency_status']}")
        except Exception as exc:
            witness_ok = False
            findings.append(f"post_witness_invalid:{exc}")

        # 3. authorization_and_role_separation_valid
        auth_ok = True
        auth_doc: dict[str, Any] | None = None
        rcpt_doc: dict[str, Any] | None = None
        try:
            auth_doc = verify_recovery_reentry_authorization(
                reentry_authorization,
                trust_bundle=self._trust_bundle,
                now_iso=now_iso,
                expected_project_id=proj,
                expected_coordination_id=cid,
                expected_task_id=tid,
                check_expiry=False,  # authorization may have been consumed before audit completes
                require_production_crypto=self._require_production_crypto,
            )
            if not store.is_authorization_consumed(
                project_id=proj,
                authorization_id=auth_doc["authorization_id"],
                nonce=auth_doc["nonce"],
            ):
                auth_ok = False
                findings.append("authorization_not_consumed_in_store")
        except Exception as exc:
            auth_ok = False
            findings.append(f"authorization_invalid:{exc}")

        try:
            rcpt_doc = verify_recovery_receipt(
                recovery_receipt,
                trust_bundle=self._trust_bundle,
                now_iso=now_iso,
                expected_project_id=proj,
                expected_coordination_id=cid,
                expected_task_id=tid,
                require_production_crypto=self._require_production_crypto,
            )
        except Exception as exc:
            auth_ok = False
            findings.append(f"recovery_receipt_invalid:{exc}")

        if auth_doc is not None and rcpt_doc is not None and pre_wb is not None:
            actors = {
                rcpt_doc["coordinator_id"],
                pre_wb["witness_id"],
                auth_doc["authorizer_id"],
                self._auditor_id,
            }
            if len(actors) != 4:
                auth_ok = False
                findings.append("w7_role_separation_violation_across_recovery_actors")
            if rcpt_doc["authorization_id"] != auth_doc["authorization_id"] or rcpt_doc["authorization_digest"] != auth_doc["authorization_digest"]:
                auth_ok = False
                findings.append("receipt_authorization_binding_mismatch")
            if rcpt_doc["pre_witness_bundle_digest"] != pre_wb["witness_bundle_digest"]:
                witness_ok = False
                findings.append("receipt_pre_witness_digest_mismatch")
        if post_wb is not None and rcpt_doc is not None:
            if rcpt_doc["post_witness_bundle_digest"] != post_wb["witness_bundle_digest"]:
                witness_ok = False
                findings.append("receipt_post_witness_digest_mismatch")

        # 4. no_blind_replay_verified
        no_replay_ok = True
        if auth_doc is not None and rcpt_doc is not None:
            if rcpt_doc["executed_action"] != auth_doc["authorized_action"]:
                no_replay_ok = False
                findings.append("executed_action_mismatch_with_authorization")
            if rcpt_doc["recovery_outcome"] == "RECOVERED_TO_LIFECYCLE":
                if rcpt_doc["resumed_to_lifecycle_state"] != auth_doc["target_stage"]:
                    no_replay_ok = False
                    findings.append("resumed_state_mismatch_with_authorization_target_stage")
            if rcpt_doc["recovery_outcome"] == "ABORTED_CONFIRMED":
                if auth_doc["authorized_action"] != "COMPENSATE_ABORT":
                    no_replay_ok = False
                    findings.append("aborted_confirmed_without_compensate_abort_action")
                elif compensation_evidence is None or pre_wb is None:
                    no_replay_ok = False
                    findings.append("aborted_confirmed_missing_compensation_evidence_for_independent_audit")
                else:
                    try:
                        verified_proofs = verify_conjunctive_compensation_proofs(
                            project_id=proj,
                            pre_witness_bundle=pre_wb,
                            evidence=compensation_evidence,
                            now_iso=compensation_now_iso or now_iso,
                            require_production_crypto=self._require_production_crypto,
                        )
                        rcpt_digests = set(rcpt_doc["downstream_receipt_digests"])
                        if not set(verified_proofs).issubset(rcpt_digests):
                            no_replay_ok = False
                            findings.append("aborted_confirmed_receipt_missing_verified_compensation_proof_digests")
                    except Exception as exc:
                        no_replay_ok = False
                        findings.append(f"aborted_confirmed_compensation_audit_failed:{exc}")
        else:
            no_replay_ok = False

        # 5. authority_boundaries_intact (including W6 4-slot honesty check!)
        boundaries_ok = True
        if rcpt_doc is not None:
            if (
                rcpt_doc["full_store_rollback_protected"] is not False
                or rcpt_doc["external_anti_rollback"] is not False
                or rcpt_doc["trust_tier"] != "ci_same_host_supervisor"
            ):
                boundaries_ok = False
                findings.append("dishonest_durability_or_rollback_flags")
            if rcpt_doc["w6_episode_slots_verified_on_w6_store"] is True:
                if w6_experience_store is None or w6_trust_bundle is None or auth_doc is None or pre_wb is None:
                    boundaries_ok = False
                    findings.append("w6_slots_claimed_true_without_verifiable_w6_store")
                else:
                    try:
                        verified_slots = verify_w6_four_slots_on_store(
                            w6_experience_store=w6_experience_store,
                            w6_trust_bundle=w6_trust_bundle,
                            project_id=proj,
                            episode_id=str(rcpt_doc["w6_reentry_episode_id"]),
                            expected_recovery_checkpoint_ref=auth_doc["recovery_checkpoint_ref"],
                            expected_reentry_authorization_digest=auth_doc["authorization_digest"],
                            expected_witness_bundle_digest=pre_wb["witness_bundle_digest"],
                            now_iso=now_iso,
                        )
                        if not verified_slots:
                            boundaries_ok = False
                            findings.append("w6_episode_slots_not_present_on_w6_store")
                    except Exception as exc:
                        boundaries_ok = False
                        findings.append(f"w6_slots_verification_failed:{exc}")
        else:
            boundaries_ok = False

        # 6. frozen_contracts_untouched
        frozen_ok = True
        if rcpt_doc is None or auth_doc is None:
            frozen_ok = False
            findings.append("missing_verified_w7b_contracts")

        checks = {
            "lineage_chain_intact": lineage_ok,
            "witness_consistency_valid": witness_ok,
            "authorization_and_role_separation_valid": auth_ok,
            "no_blind_replay_verified": no_replay_ok,
            "authority_boundaries_intact": boundaries_ok,
            "frozen_contracts_untouched": frozen_ok,
        }
        verdict = "AUDIT_PASS" if all(checks.values()) and not findings else "AUDIT_FAIL"
        rcpt_digest = str(rcpt_doc["receipt_digest"]) if rcpt_doc is not None else None

        return sign_cross_layer_audit_verdict(
            audit_verdict_id=audit_verdict_id,
            coordination_id=cid,
            project_id=proj,
            task_id=tid,
            lineage_digest=str(env["lineage_digest"]),
            recovery_receipt_digest=rcpt_digest,
            checks=checks,
            verdict=verdict,
            findings=findings,
            audited_at=now_iso,
            auditor_id=self._auditor_id,
            auditor_private_key_seed_hex=self._auditor_priv,
            require_production_crypto=self._require_production_crypto,
        )


# ---------------------------------------------------------------------------
# 7. Section 3 W6 4-Slot Verification, Section 4.1.1 BURNED Isolation & Section 4.1.3 Compensation
# ---------------------------------------------------------------------------


def verify_w6_four_slots_on_store(
    *,
    w6_experience_store: W6ExperienceStore,
    w6_trust_bundle: W6TrustBundle,
    project_id: str,
    episode_id: str,
    expected_recovery_checkpoint_ref: str | None,
    expected_reentry_authorization_digest: str,
    expected_witness_bundle_digest: str,
    now_iso: str,
) -> bool:
    """Re-read a W6 episode via frozen public API, verify `episode_digest`, and check all 4 W6 slots (Section 3)."""
    ep = w6_experience_store.get_episode(project_id=project_id, episode_id=episode_id)
    if ep is None:
        raise PermissionError(f"w7_w6_reentry_episode_not_found: {project_id}/{episode_id}")
    if ep.get("project_id") != project_id:
        raise PermissionError("w7_cross_project_violation")
    verify_cognitive_episode(ep, trust_bundle=w6_trust_bundle, now_iso=now_iso)

    slots = (
        ep.get("recovery_checkpoint_ref"),
        ep.get("fra182_reentry_authorization_digest"),
        ep.get("fra182_witness_evidence_digest"),
        ep.get("common_identity_schema_version"),
    )
    if all(s is None for s in slots):
        return False
    if (
        expected_recovery_checkpoint_ref is None
        or ep.get("recovery_checkpoint_ref") != expected_recovery_checkpoint_ref
        or ep.get("fra182_reentry_authorization_digest") != expected_reentry_authorization_digest
        or ep.get("fra182_witness_evidence_digest") != expected_witness_bundle_digest
        or ep.get("common_identity_schema_version") != W7_COMMON_IDENTITY_SCHEMA_VERSION
    ):
        raise PermissionError("w7_w6_episode_four_slots_mismatch")
    return True


def verify_w5_s3_burned_isolation_preconditions(
    *,
    old_authorization_id: str,
    old_experiment_id: str,
    old_execution_id: str,
    new_authorization_id: str,
    new_experiment_id: str,
    new_execution_id: str,
    old_w6_episode_id: str | None,
    new_w6_episode_id: str,
    reentry_authorization: Mapping[str, Any],
    pre_witness_bundle: Mapping[str, Any],
    w5_s3_ledger: ExecutionLedgerStore,
    telemetry_envelope: Mapping[str, Any] | None,
    s3_trust_bundle: TrustBundle,
    expected_attestor_id: str,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Enforce ALL 4 Section 4.1.1 isolation preconditions (including Ed25519 telemetry auth) before `AUTHORIZED_NEW_REENTRY_EPISODE` on `W5-S3 BURNED`."""
    # Precondition 1: Cryptographically signed ExecutionTelemetryEnvelope v2 proves isolated_tempdir + network denial + RO input + execution_succeeded==False
    if not isinstance(telemetry_envelope, Mapping):
        raise PermissionError("w7_burned_reentry_missing_telemetry_envelope")
    if not isinstance(s3_trust_bundle, TrustBundle):
        raise PermissionError("w7_burned_reentry_s3_trust_bundle_required")
    tel = _unfreeze_for_json(telemetry_envelope)
    if (
        tel.get("contract") != "factory.w5.execution-telemetry-envelope"
        or tel.get("contract_version") != 2
        or tel.get("signature_algorithm") != "Ed25519"
    ):
        raise PermissionError("w7_burned_reentry_invalid_telemetry_contract")
    telem_attestor = _validate_nonempty_trimmed(tel.get("attestor_id"), "telemetry.attestor_id")
    if telem_attestor != expected_attestor_id:
        raise PermissionError(f"w7_burned_reentry_telemetry_attestor_mismatch: {telem_attestor!r}")
    telem_key_id = _validate_nonempty_trimmed(tel.get("key_id"), "telemetry.key_id")
    telem_sig = _validate_lower_hex(tel.get("signature"), _ED25519_SIG_LOWER_RE, "telemetry.signature")
    telem_pub = s3_trust_bundle.resolve_attestor_pubkey(agent_id=telem_attestor, key_id=telem_key_id)
    telem_unsigned = {k: v for k, v in tel.items() if k != "signature"}
    telem_msg = TELEMETRY_DOMAIN_TAG + b"\x00" + hashlib.sha256(jcs_canonical_utf8(telem_unsigned)).digest()
    if not _ed25519_verify_payload(
        telem_pub,
        telem_msg,
        telem_sig,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError("w7_burned_reentry_invalid_telemetry_signature")

    if tel.get("execution_succeeded") is not False:
        raise PermissionError("w7_burned_reentry_telemetry_not_failed_execution")
    if tel.get("execution_id") != old_execution_id:
        raise PermissionError("w7_burned_reentry_telemetry_execution_id_mismatch")
    if tel.get("sandbox_mode") != "isolated_tempdir":
        raise PermissionError(f"w7_burned_reentry_non_isolated_sandbox_mode: {tel.get('sandbox_mode')!r}")
    cap = tel.get("sandbox_capability_report")
    if not isinstance(cap, Mapping):
        raise PermissionError("w7_burned_reentry_missing_sandbox_capability_report")
    if (
        cap.get("network_isolation_enforced") is not True
        or cap.get("readonly_input_enforced") is not True
        or cap.get("ephemeral_output_isolated") is not True
    ):
        raise PermissionError("w7_burned_reentry_sandbox_isolation_not_enforced")

    # Precondition 2: Authentic ExecutionLedgerStore confirms BURNED + experiment unlocked
    s3_path = _assert_authentic_w5_s3_ledger_instance(w5_s3_ledger)
    fresh_s3 = ExecutionLedgerStore(s3_path)
    gstate = ExecutionLedgerStore.get_grant_state(fresh_s3, old_authorization_id)
    if gstate != "BURNED":
        raise PermissionError(f"w7_burned_reentry_grant_not_burned: {gstate!r}")
    if ExecutionLedgerStore.is_experiment_locked(fresh_s3, old_experiment_id):
        raise PermissionError("w7_burned_reentry_experiment_still_locked")

    # Precondition 3: Witness confirms 0 downstream rows in W5-S5 staging, promotion, and 0 authoritative mutations
    by_kind = _snapshots_by_kind(pre_witness_bundle)
    if "w5_s5_staging" in by_kind:
        stg = by_kind["w5_s5_staging"]["observed_state"]
        if stg.get("publication_receipt_present") or stg.get("proposal_status") is not None:
            raise PermissionError("w7_burned_reentry_downstream_s5_staging_non_empty")
    if "w5_s5_promotion" in by_kind:
        pr = by_kind["w5_s5_promotion"]["observed_state"]
        if pr.get("intent_state") is not None or int(pr.get("inflight_intents_count", 0)) > 0:
            raise PermissionError("w7_burned_reentry_downstream_s5_promotion_non_empty")

    # Precondition 4: Brand-new W6 episode & W5 grant/experiment/execution IDs + old_auth_id in forbidden_replay_targets
    if old_authorization_id == new_authorization_id:
        raise PermissionError("w7_burned_reentry_reused_authorization_id")
    if old_experiment_id == new_experiment_id:
        raise PermissionError("w7_burned_reentry_reused_experiment_id")
    if old_execution_id == new_execution_id:
        raise PermissionError("w7_burned_reentry_reused_execution_id")
    if old_w6_episode_id is not None and old_w6_episode_id == new_w6_episode_id:
        raise PermissionError("w7_burned_reentry_reused_w6_episode_id")
    if old_authorization_id not in set(reentry_authorization.get("forbidden_replay_targets", ())):
        raise PermissionError("w7_burned_reentry_old_auth_missing_from_forbidden_replay_targets")

    return {
        "old_authorization_id": old_authorization_id,
        "new_authorization_id": new_authorization_id,
        "new_w6_episode_id": new_w6_episode_id,
        "telemetry_digest": jcs_sha256(tel),
    }


@dataclass(frozen=True)
class W7CompensationEvidenceBundle:
    """Conjunctive compensation evidence bundle verified by `verify_conjunctive_compensation_proofs` (Section 4.1.3)."""

    w5_s3_ledger: ExecutionLedgerStore | None = None
    w5_s3_authorization_id: str | None = None
    w5_s3_experiment_id: str | None = None
    w5_s5_staging_store: W5S5PublicationStagingStore | None = None
    w5_s5_proposal_id: str | None = None
    t11_published: bool = False
    t11_retraction_receipt: Mapping[str, Any] | None = None
    t11_publication_receipt_verifier: PublicationReceiptVerifier | None = None
    upkb_db_path: Path | str | None = None
    w5_s5_trust_bundle: W5S5TrustBundle | None = None
    w5_s5_upkb_trust_bundle: W5S5TrustBundle | None = None
    pinned_s5_trust_root_pubkeys: Mapping[str, Mapping[str, str]] | None = None
    w5_s5_promotion_store: W5S5PromotionLedgerStore | None = None
    w5_s5_promotion_intent_id: str | None = None
    t12_active_artifact_path: Path | str | None = None
    t12_promotion_revocation: Mapping[str, Any] | None = None


def _inspect_upkb_world_assertions_readonly(
    upkb_db_path: Path,
    *,
    project_id: str,
) -> tuple[list[tuple[str, str, str, str, str, str | None]], set[tuple[str, str]]]:
    """Strictly read-only SQLite inspection of `world_assertions` and `world_events` (NEVER mutates UPKB)."""
    resolved = upkb_db_path.resolve()
    if not resolved.is_file():
        raise PermissionError(f"w7_l14_upkb_db_missing: {resolved}")
    uri = f"{resolved.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.execute("PRAGMA query_only = ON;")
        assertions = [
            (
                str(r[0]),
                str(r[1]),
                str(r[2]),
                str(r[3]),
                str(r[4]),
                str(r[5]) if r[5] is not None else None,
            )
            for r in conn.execute(
                "SELECT assertion_id, subject, predicate, status, knowledge_category, superseded_by "
                "FROM world_assertions WHERE project_id = ? ORDER BY seq ASC",
                (project_id,),
            ).fetchall()
        ]
        events = {
            (str(r[0]), str(r[1]))
            for r in conn.execute(
                "SELECT event_id, event_hash FROM world_events WHERE project_id = ?",
                (project_id,),
            ).fetchall()
        }
        return assertions, events
    finally:
        conn.close()


def verify_conjunctive_compensation_proofs(
    *,
    project_id: str,
    pre_witness_bundle: Mapping[str, Any],
    evidence: W7CompensationEvidenceBundle,
    now_iso: str,
    require_production_crypto: bool = False,
) -> list[str]:
    """Verify ALL applicable Section 4.1.3 compensation obligations conjunctively for `L14` (`ABORTED_CONFIRMED`).

    Returns the list of verified 64-hex compensation proof digests; raises `PermissionError` on ANY missing,
    partial, unverified, or forged proof (never accepting missing W5-S3 or UPKB evidence, never accepting
    `W5-S3 BURNED`, never accepting `T10 close_proposal` as a substitute for `T11`/`T12`, and never accepting
    `T12`-only revert or omitted staging receipts when committed `world_assertions` remain unretracted).
    """
    proof_digests: list[str] = []
    by_kind = _snapshots_by_kind(pre_witness_bundle)

    # 1. Mandatory W5-S3 Eligibility Check (`None` or `"CONSUMED"` ONLY; fail-closed if evidence missing!)
    if "w5_s3_ledger" not in by_kind or evidence.w5_s3_ledger is None:
        raise PermissionError("w7_l14_missing_w5_s3_eligibility_evidence")
    s3_obs = by_kind["w5_s3_ledger"]["observed_state"]
    observed_s3_state = s3_obs.get("grant_state")
    if observed_s3_state not in {None, "CONSUMED"}:
        raise PermissionError(
            f"w7_l14_w5_s3_grant_ineligible_for_compensate_abort: observed_grant_state={observed_s3_state!r}"
        )
    if s3_obs.get("experiment_locked") is True:
        raise PermissionError("w7_l14_w5_s3_experiment_still_locked_in_witness")

    s3_path = _assert_authentic_w5_s3_ledger_instance(evidence.w5_s3_ledger)
    fresh_s3 = ExecutionLedgerStore(s3_path)
    s3_auth_id = evidence.w5_s3_authorization_id or s3_obs.get("authorization_id")
    s3_exp_id = evidence.w5_s3_experiment_id or s3_obs.get("experiment_id")
    live_s3_state: str | None = None
    if s3_auth_id is not None:
        live_s3_state = ExecutionLedgerStore.get_grant_state(fresh_s3, str(s3_auth_id))
        if live_s3_state not in {None, "CONSUMED"}:
            raise PermissionError(
                f"w7_l14_w5_s3_grant_ineligible_for_compensate_abort: grant_state={live_s3_state!r}"
            )
    if s3_exp_id is not None and (live_s3_state == "CONSUMED" or observed_s3_state == "CONSUMED"):
        if ExecutionLedgerStore.is_experiment_locked(fresh_s3, str(s3_exp_id)):
            raise PermissionError("w7_l14_w5_s3_experiment_still_locked")

    # 2. Mandatory Authoritative UPKB Read-Only Inspection (NEVER trust caller flag or staging alone!)
    if "upkb_target" not in by_kind or evidence.upkb_db_path is None:
        raise PermissionError("w7_l14_missing_authoritative_upkb_evidence")
    upkb_path = Path(evidence.upkb_db_path)
    upkb_rep = verify_upkb_world_integrity(
        upkb_path,
        project_id=project_id,
        trust_bundle=evidence.w5_s5_upkb_trust_bundle or evidence.w5_s5_trust_bundle,
    )
    if not upkb_rep.ok or str(upkb_rep.ddl_manifest_jcs_sha256) != UPKB_DDL_MANIFEST_V0006_JCS_SHA256:
        raise PermissionError("w7_l14_upkb_world_integrity_failed")
    upkb_assertions, upkb_events = _inspect_upkb_world_assertions_readonly(upkb_path, project_id=project_id)
    active_assertions = [
        row for row in upkb_assertions if row[3] != "retracted" or row[4] != "retracted"
    ]

    # Detect whether T11 actually published from ANY of: caller flag, staging witness, pre-witness UPKB count,
    # live UPKB world_assertions count, or live read-only world_assertions table!
    t11_was_published = bool(evidence.t11_published)
    if "w5_s5_staging" in by_kind and by_kind["w5_s5_staging"]["observed_state"].get("publication_receipt_present"):
        t11_was_published = True
    if int(by_kind["upkb_target"]["observed_state"].get("world_assertions_count", 0)) > 0:
        t11_was_published = True
    if int(upkb_rep.world_assertions_count) > 0 or len(upkb_assertions) > 0 or len(active_assertions) > 0:
        t11_was_published = True

    # 3. W5-S5 T10 Staging Obligation (if staged & unpublished, verify closed)
    if evidence.w5_s5_staging_store is not None and evidence.w5_s5_proposal_id is not None and not t11_was_published:
        prop = evidence.w5_s5_staging_store.get_proposal(evidence.w5_s5_proposal_id)
        if prop is not None:
            st = str(prop.get("status", ""))
            if st == "PROPOSAL_READY":
                raise PermissionError("w7_l14_t10_open_proposal_not_closed")
            proof_digests.append(jcs_sha256({"t10_closed_proposal_id": evidence.w5_s5_proposal_id, "status": st}))

    # 4. W5-S5 T11 UPKB Obligation (MANDATORY whenever T11 published or ANY world_assertions exist!)
    if t11_was_published:
        if evidence.t11_retraction_receipt is None or evidence.t11_publication_receipt_verifier is None:
            raise PermissionError("w7_l14_missing_t11_compensate_retract_proof")
        verified_retract = _unfreeze_for_json(
            evidence.t11_publication_receipt_verifier.verify(receipt=evidence.t11_retraction_receipt)
        )
        if verified_retract.get("project_id") != project_id:
            raise PermissionError("w7_l14_t11_retraction_project_mismatch")
        op = str(verified_retract.get("operation_kind", ""))
        if op != "COMPENSATE_RETRACT":
            raise PermissionError(f"w7_l14_t11_receipt_not_compensate_retract: {op!r}")

        # Independently verify against the live read-only UPKB database that the retraction actually committed
        # and ZERO active unretracted world_assertions remain for this project.
        retract_aid = str(verified_retract["published_assertion_id"])
        superseded_aid = verified_retract.get("superseded_assertion_id")
        by_aid = {row[0]: row for row in upkb_assertions}
        retract_row = by_aid.get(retract_aid)
        if retract_row is None or retract_row[3] != "retracted" or retract_row[4] != "retracted":
            raise PermissionError("w7_l14_t11_retraction_assertion_not_committed_in_upkb")
        if superseded_aid is not None:
            prior_row = by_aid.get(str(superseded_aid))
            if (
                prior_row is None
                or prior_row[3] != "retracted"
                or prior_row[4] != "retracted"
                or prior_row[5] != retract_aid
            ):
                raise PermissionError("w7_l14_t11_superseded_assertion_not_retracted_in_upkb")
        ev_pair = (str(verified_retract["upkb_world_event_id"]), str(verified_retract["upkb_world_event_hash"]))
        if ev_pair not in upkb_events:
            raise PermissionError("w7_l14_t11_retraction_world_event_missing_from_upkb")
        if active_assertions:
            raise PermissionError(
                f"w7_l14_unretracted_active_world_assertions_remain: count={len(active_assertions)}"
            )
        proof_digests.append(jcs_sha256(verified_retract))

    # 4. W5-S5 T12 Promotion Obligation — Exact 3-Case Frozen W5S5PromotionGate Evidence Model
    t12_intent_id = evidence.w5_s5_promotion_intent_id
    if t12_intent_id is None and "w5_s5_promotion" in by_kind:
        t12_intent_id = by_kind["w5_s5_promotion"]["observed_state"].get("promotion_intent_id")
    t12_ran = t12_intent_id is not None and (
        evidence.w5_s5_promotion_store is not None
        or ("w5_s5_promotion" in by_kind and by_kind["w5_s5_promotion"]["observed_state"].get("intent_state") is not None)
    )
    if t12_ran:
        if evidence.w5_s5_promotion_store is None or evidence.t12_active_artifact_path is None:
            raise PermissionError("w7_l14_t12_missing_promotion_store_or_active_artifact_path")
        promo_store = evidence.w5_s5_promotion_store
        # Verify event hash-chain integrity FIRST
        promo_store.verify_event_hash_chain(project_id=project_id)
        inflight_ids = {str(x["promotion_intent_id"]) for x in promo_store.list_inflight_intents()}
        if t12_intent_id in inflight_ids:
            raise PermissionError(f"w7_l14_t12_intent_still_inflight: {t12_intent_id!r}")
        intent = promo_store.get_intent(str(t12_intent_id))
        if intent is None:
            raise PermissionError(f"w7_l14_t12_intent_not_found: {t12_intent_id!r}")
        if str(intent.get("project_id")) != project_id:
            raise PermissionError("w7_l14_t12_intent_project_mismatch")
        if str(intent.get("state")) != "FINALIZED":
            raise PermissionError(f"w7_l14_t12_intent_not_finalized: {intent.get('state')!r}")

        final_outcome = str(intent.get("final_outcome") or "")
        champ_digest = str(intent["champion_digest"])
        active_path = Path(evidence.t12_active_artifact_path)
        if not active_path.is_file():
            raise PermissionError("w7_l14_t12_active_artifact_missing")
        actual_active_sha = _sha256_file_readonly(active_path)
        if actual_active_sha != champ_digest:
            raise PermissionError(
                f"w7_l14_t12_active_artifact_not_champion: expected={champ_digest} actual={actual_active_sha}"
            )
        events = promo_store.list_events(project_id=project_id)
        intent_events = [e for e in events if str(e.get("promotion_intent_id")) == str(t12_intent_id)]

        if final_outcome == "BURNED_ABORTED":
            # Case 4a: In-flight pre-switch intent finalized as BURNED_ABORTED
            proof_digests.append(
                jcs_sha256({"t12_case": "4a", "promotion_intent_id": t12_intent_id, "final_outcome": "BURNED_ABORTED", "champion_digest": champ_digest})
            )
        elif final_outcome == "ROLLED_BACK_CRASH_RECOVERY":
            # Case 4b: In-flight post-switch crash recovered to champion
            has_crash_rb = any(
                str(e.get("event_type")) == "ROLLED_BACK_CRASH_RECOVERY"
                or (isinstance(e.get("payload"), Mapping) and e["payload"].get("rollback_outcome") == "ROLLED_BACK_CRASH_RECOVERY")
                for e in intent_events
            )
            if not has_crash_rb:
                raise PermissionError("w7_l14_t12_case_4b_missing_crash_rollback_event")
            proof_digests.append(
                jcs_sha256({"t12_case": "4b", "promotion_intent_id": t12_intent_id, "final_outcome": "ROLLED_BACK_CRASH_RECOVERY", "champion_digest": champ_digest})
            )
        elif final_outcome == "ROLLED_BACK_REVOCATION" or (
            final_outcome in {"PROMOTED_ACTIVE", "CANARY_BOUNDED"}
            and any(str(e.get("event_type")) == "ROLLED_BACK_REVOCATION" for e in intent_events)
        ):
            # Case 4c: ALL 5 independent read-only checks (hash-chain alone NEVER substitutes for signature verification!).
            # Note: Frozen `w5_promotion_gate.py:1707` preserves `final_outcome` on an already-`FINALIZED` intent row and
            # records explicit post-activation revocation via the append-only `ROLLED_BACK_REVOCATION` ledger event.
            if (
                evidence.t12_promotion_revocation is None
                or evidence.w5_s5_trust_bundle is None
                or evidence.pinned_s5_trust_root_pubkeys is None
            ):
                raise PermissionError("w7_l14_t12_case_4c_missing_revocation_or_trust_roots")
            # Check (i): Independent read-only PromotionRevocation v1 Ed25519 signature & exact intent binding
            verified_rev = verify_promotion_revocation_readonly(
                evidence.t12_promotion_revocation,
                trust_bundle=evidence.w5_s5_trust_bundle,
                pinned_trust_root_pubkeys=evidence.pinned_s5_trust_root_pubkeys,
                now_iso=now_iso,
                require_production_crypto=require_production_crypto,
            )
            if (
                verified_rev["project_id"] != project_id
                or verified_rev["promotion_id"] != str(intent["promotion_id"])
                or verified_rev["promotion_intent_id"] != str(t12_intent_id)
                or verified_rev["expected_active_candidate_digest"] != str(intent["candidate_digest"])
                or verified_rev["expected_champion_backup_sha256"] != champ_digest
            ):
                raise PermissionError("w7_l14_t12_case_4c_revocation_intent_binding_mismatch")
            # Check (ii) hash-chain + Check (iii) FINALIZED + Check (v) on-disk champion_digest already verified above
            # Check (iv): Rollback event in append-only ledger carries exact revocation_id and ROLLED_BACK_REVOCATION
            rev_id = str(verified_rev["revocation_id"])
            has_rev_ev = False
            for ev in intent_events:
                pl = ev.get("payload")
                if isinstance(pl, str):
                    try:
                        pl = json.loads(pl)
                    except Exception:
                        pl = {}
                if (
                    str(ev.get("event_type")) == "ROLLED_BACK_REVOCATION"
                    or (isinstance(pl, Mapping) and pl.get("rollback_outcome") == "ROLLED_BACK_REVOCATION")
                ):
                    if isinstance(pl, Mapping) and (
                        pl.get("revocation_id") == rev_id
                        or pl.get("rollback_reason") == f"explicit_revocation:{rev_id}"
                    ):
                        has_rev_ev = True
                        break
            if not has_rev_ev:
                raise PermissionError("w7_l14_t12_case_4c_missing_revocation_rollback_event")
            proof_digests.append(jcs_sha256(verified_rev))
        else:
            raise PermissionError(f"w7_l14_t12_uncompensated_final_outcome: {final_outcome!r}")

    return proof_digests


# ---------------------------------------------------------------------------
# 8. W7RecoveryGovernor (`W7-08`–`W7-12`)
# ---------------------------------------------------------------------------


class W7RecoveryGovernor:
    """Exclusive governor for W7-B recovery transitions (`L10`–`L16`, `L13b`).

    Holds the private capability token bound strictly to `W7RecoveryGovernor`, enforces
    pre-execution fresh witness tip corroboration (`W7-09`), atomic single-use authorization
    consumption (`W7-08`), exact 4-state `W5-S3` & `L04b` continuity (`W7-10`), conjunctive
    `T11`/`T12` compensation & W6 4-slot honesty (`W7-11`), and independent `W7RecoveryAuditor`
    `AUDIT_PASS` gating (`W7-12`).
    """

    def __init__(
        self,
        *,
        store: W7CoordinationStore,
        w7_trust_bundle: W7TrustBundle,
        allowed_projects: frozenset[str],
        coordinator_id: str,
        coordinator_private_key_seed_hex: str,
        clock: Callable[[], str] | None = None,
        require_production_crypto: bool = False,
    ) -> None:
        if not isinstance(store, W7CoordinationStore):
            raise TypeError("store must be a W7CoordinationStore instance")
        if not isinstance(w7_trust_bundle, W7TrustBundle):
            raise PermissionError("w7_trust_bundle_required")
        if not isinstance(allowed_projects, frozenset) or not allowed_projects:
            raise ValueError("allowed_projects must be a non-empty frozenset")
        self._store = store
        self._trust_bundle = w7_trust_bundle
        self._allowed_projects = allowed_projects
        self._coordinator_id = validate_canonical_agent_id(coordinator_id, "coordinator_id")
        self._coordinator_priv = coordinator_private_key_seed_hex
        self._clock = clock or _utc_now_iso
        self._require_production_crypto = bool(require_production_crypto)

    def _assert_project_allowed(self, project_id: str) -> str:
        proj = _validate_w7_id(project_id, "project_id")
        if proj not in self._allowed_projects:
            raise PermissionError(f"w7_cross_project_violation: {proj!r} not in allowed_projects")
        return proj

    def _require_lineage(self, project_id: str, coordination_id: str) -> dict[str, Any]:
        env = self._store.get_lineage(project_id=project_id, coordination_id=coordination_id)
        if env is None:
            raise PermissionError(f"w7_unknown_lineage: {project_id}/{coordination_id}")
        return env

    def _build_next_envelope(
        self,
        *,
        current_envelope: Mapping[str, Any],
        new_lifecycle_state: str,
        updated_at: str,
        task_ledger_head_hash: str | None = None,
        task_ledger_sequence: int | None = None,
        layer_binding_updates: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        bindings = dict(current_envelope["layer_bindings"])
        if layer_binding_updates:
            bindings.update(layer_binding_updates)
        return sign_cross_layer_lineage_envelope(
            coordination_id=str(current_envelope["coordination_id"]),
            project_id=str(current_envelope["project_id"]),
            task_id=str(current_envelope["task_id"]),
            lifecycle_state=new_lifecycle_state,
            evidence_mode=str(current_envelope["evidence_mode"]),
            task_ledger_head_hash=task_ledger_head_hash or str(current_envelope["task_ledger_head_hash"]),
            task_ledger_sequence=(
                int(task_ledger_sequence)
                if task_ledger_sequence is not None
                else int(current_envelope["task_ledger_sequence"])
            ),
            layer_bindings=bindings,
            updated_at=updated_at,
            coordinator_id=self._coordinator_id,
            coordinator_private_key_seed_hex=self._coordinator_priv,
            require_production_crypto=self._require_production_crypto,
        )

    def record_witness_l10(
        self,
        *,
        project_id: str,
        coordination_id: str,
        witness_bundle: Mapping[str, Any],
    ) -> dict[str, Any]:
        """`L10`: `OUTCOME_UNKNOWN / RECOVERY_PENDING -> RECOVERY_PENDING` with verified `RecoveryWitnessBundle v1`."""
        proj = self._assert_project_allowed(project_id)
        cid = _validate_w7_id(coordination_id, "coordination_id")
        now_iso = self._clock()
        cur = self._require_lineage(proj, cid)
        wb = verify_recovery_witness_bundle(
            witness_bundle,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            expected_project_id=proj,
            expected_coordination_id=cid,
            expected_task_id=str(cur["task_id"]),
            require_production_crypto=self._require_production_crypto,
        )
        next_env = self._build_next_envelope(
            current_envelope=cur,
            new_lifecycle_state="RECOVERY_PENDING",
            updated_at=now_iso,
        )
        self._store._governor_record_recovery_transition(
            capability=_GOVERNOR_CAPABILITY,
            transition_id="L10",
            envelope=next_env,
            w7_trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            witness_bundle=wb,
            require_production_crypto=self._require_production_crypto,
        )
        return next_env

    def record_authorization_l11(
        self,
        *,
        project_id: str,
        coordination_id: str,
        reentry_authorization: Mapping[str, Any],
    ) -> dict[str, Any]:
        """`L11`: `RECOVERY_PENDING -> RECOVERY_AUTHORIZED` bound to a stored `QUIESCENT_CONSISTENT` witness."""
        proj = self._assert_project_allowed(project_id)
        cid = _validate_w7_id(coordination_id, "coordination_id")
        now_iso = self._clock()
        cur = self._require_lineage(proj, cid)
        auth = verify_recovery_reentry_authorization(
            reentry_authorization,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            expected_project_id=proj,
            expected_coordination_id=cid,
            expected_task_id=str(cur["task_id"]),
            check_expiry=True,
            require_production_crypto=self._require_production_crypto,
        )
        stored_wb = self._store.get_witness_bundle(
            project_id=proj,
            witness_bundle_id=str(auth["expected_witness_bundle_id"]),
        )
        if stored_wb is None:
            raise PermissionError("w7_l11_referenced_witness_not_found")
        wb = verify_recovery_witness_bundle(
            stored_wb,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            expected_project_id=proj,
            expected_coordination_id=cid,
            expected_task_id=str(cur["task_id"]),
            require_production_crypto=self._require_production_crypto,
        )
        if wb["witness_bundle_digest"] != auth["expected_witness_bundle_digest"]:
            raise PermissionError("w7_l11_witness_digest_mismatch")
        _validate_section_8_4_action_legality(
            witness_bundle=wb,
            authorized_action=str(auth["authorized_action"]),
            target_stage=str(auth["target_stage"]),
            forbidden_replay_targets=list(auth["forbidden_replay_targets"]),
        )
        next_env = self._build_next_envelope(
            current_envelope=cur,
            new_lifecycle_state="RECOVERY_AUTHORIZED",
            updated_at=now_iso,
        )
        self._store._governor_record_recovery_transition(
            capability=_GOVERNOR_CAPABILITY,
            transition_id="L11",
            envelope=next_env,
            w7_trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            reentry_authorization=auth,
            require_production_crypto=self._require_production_crypto,
        )
        return next_env

    def quarantine_l15(
        self,
        *,
        project_id: str,
        coordination_id: str,
        reason: str,
        witness_bundle: Mapping[str, Any] | None = None,
        audit_verdict: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """`L15`: `RECOVERY_PENDING -> QUARANTINED` terminal fail-closed containment."""
        proj = self._assert_project_allowed(project_id)
        cid = _validate_w7_id(coordination_id, "coordination_id")
        now_iso = self._clock()
        cur = self._require_lineage(proj, cid)
        next_env = self._build_next_envelope(
            current_envelope=cur,
            new_lifecycle_state="QUARANTINED",
            updated_at=now_iso,
        )
        self._store._governor_record_recovery_transition(
            capability=_GOVERNOR_CAPABILITY,
            transition_id="L15",
            envelope=next_env,
            w7_trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            witness_bundle=witness_bundle,
            audit_verdict=audit_verdict,
            extra_metadata={"quarantine_reason": _validate_nonempty_trimmed(reason, "reason")},
            require_production_crypto=self._require_production_crypto,
        )
        return next_env

    def quarantine_l16(
        self,
        *,
        project_id: str,
        coordination_id: str,
        reason: str,
        witness_bundle: Mapping[str, Any] | None = None,
        recovery_receipt: Mapping[str, Any] | None = None,
        audit_verdict: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """`L16`: `RECOVERY_AUTHORIZED / RECONCILING / RECOVERED -> QUARANTINED` terminal fail-closed containment."""
        proj = self._assert_project_allowed(project_id)
        cid = _validate_w7_id(coordination_id, "coordination_id")
        now_iso = self._clock()
        cur = self._require_lineage(proj, cid)
        next_env = self._build_next_envelope(
            current_envelope=cur,
            new_lifecycle_state="QUARANTINED",
            updated_at=now_iso,
        )
        self._store._governor_record_recovery_transition(
            capability=_GOVERNOR_CAPABILITY,
            transition_id="L16",
            envelope=next_env,
            w7_trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            witness_bundle=witness_bundle,
            recovery_receipt=recovery_receipt,
            audit_verdict=audit_verdict,
            extra_metadata={"quarantine_reason": _validate_nonempty_trimmed(reason, "reason")},
            require_production_crypto=self._require_production_crypto,
        )
        return next_env

    def begin_reconciling_l12(
        self,
        *,
        project_id: str,
        coordination_id: str,
        reentry_authorization: Mapping[str, Any],
        fresh_pre_exec_witness: Mapping[str, Any],
    ) -> dict[str, Any]:
        """`L12`: `RECOVERY_AUTHORIZED -> RECONCILING` with mandatory pre-exec tip corroboration (`W7-09`) & atomic consumption (`W7-08`).

        If ANY observed source tip differs from `expected_source_tips` (concurrent drift or `W7CoordinationStore`
        backup rollback!) OR `fresh_pre_exec_witness` is not `QUIESCENT_CONSISTENT`, immediately forces `L16`
        (`QUARANTINED`) with ZERO downstream mutations and raises `W7RecoveryQuarantinedError`.
        """
        proj = self._assert_project_allowed(project_id)
        cid = _validate_w7_id(coordination_id, "coordination_id")
        now_iso = self._clock()
        cur = self._require_lineage(proj, cid)
        auth = verify_recovery_reentry_authorization(
            reentry_authorization,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            expected_project_id=proj,
            expected_coordination_id=cid,
            expected_task_id=str(cur["task_id"]),
            check_expiry=True,
            require_production_crypto=self._require_production_crypto,
        )
        fresh_wb = verify_recovery_witness_bundle(
            fresh_pre_exec_witness,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            expected_project_id=proj,
            expected_coordination_id=cid,
            expected_task_id=str(cur["task_id"]),
            require_production_crypto=self._require_production_crypto,
        )

        # Replay check BEFORE quarantine-on-drift so already-consumed auths ALWAYS raise w7_reentry_authorization_replay!
        if self._store.is_authorization_consumed(
            project_id=proj,
            authorization_id=str(auth["authorization_id"]),
            nonce=str(auth["nonce"]),
        ):
            raise PermissionError(
                f"w7_reentry_authorization_replay: authorization_id={auth['authorization_id']!r} or nonce already consumed"
            )

        if fresh_wb["consistency_status"] != "QUIESCENT_CONSISTENT":
            q_env = self.quarantine_l16(
                project_id=proj,
                coordination_id=cid,
                reason=f"w7_l12_pre_exec_witness_not_quiescent:{fresh_wb['consistency_status']}",
                witness_bundle=fresh_wb,
            )
            raise W7RecoveryQuarantinedError(
                f"w7_l12_pre_exec_witness_not_quiescent:{fresh_wb['consistency_status']}",
                envelope=q_env,
            )

        # Compare EVERY expected source tip against fresh pre-exec witness tips (for w7_coordination, which
        # legitimately advanced from RECOVERY_PENDING -> RECOVERY_AUTHORIZED during L11, verify presence,
        # integrity_ok=True, and lifecycle_state=="RECOVERY_AUTHORIZED").
        fresh_by_kind = _snapshots_by_kind(fresh_wb)
        fresh_tips = {sk: str(s["post_read_tip"]) for sk, s in fresh_by_kind.items()}
        drifted: list[str] = []
        for sk, exp_tip in sorted(auth["expected_source_tips"].items()):
            if sk == "w7_coordination":
                w7_snap = fresh_by_kind.get("w7_coordination")
                if (
                    w7_snap is None
                    or w7_snap["observed_state"].get("integrity_ok") is not True
                    or w7_snap["observed_state"].get("lifecycle_state") != "RECOVERY_AUTHORIZED"
                ):
                    drifted.append("w7_coordination:invalid_pre_exec_state")
                continue
            got_tip = fresh_tips.get(sk)
            if got_tip != exp_tip:
                drifted.append(f"{sk}:expected={exp_tip[:12]}..got={str(got_tip)[:12]}..")
        if drifted:
            reason = f"w7_cross_layer_drift_or_store_rollback_detected: {','.join(drifted)}"
            q_env = self.quarantine_l16(
                project_id=proj,
                coordination_id=cid,
                reason=reason,
                witness_bundle=fresh_wb,
            )
            raise W7RecoveryQuarantinedError(reason, envelope=q_env)

        next_env = self._build_next_envelope(
            current_envelope=cur,
            new_lifecycle_state="RECONCILING",
            updated_at=now_iso,
        )
        self._store._governor_record_recovery_transition(
            capability=_GOVERNOR_CAPABILITY,
            transition_id="L12",
            envelope=next_env,
            w7_trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            witness_bundle=fresh_wb,
            reentry_authorization=auth,
            consume_authorization=True,
            require_production_crypto=self._require_production_crypto,
        )
        return next_env

    def reconcile_staged_w5_s3_receipt_forward(
        self,
        *,
        project_id: str,
        coordination_id: str,
        execution_id: str,
        w5_s3_ledger: ExecutionLedgerStore,
        s3_trust_bundle: TrustBundle,
        experiment_spec: Mapping[str, Any],
        execution_authorization: Mapping[str, Any],
        tool_registry: ToolAllowlistRegistry,
        expected_executor_id: str,
        expected_attestor_id: str,
        expected_input_digest: str,
        output_artifacts: Mapping[str, bytes],
        input_artifacts: Mapping[str, bytes] | None = None,
        research_task: Mapping[str, Any] | None = None,
        expected_provenance_issuer_id: str | None = None,
    ) -> dict[str, Any]:
        """Re-verify `L04b` staged `W5-S3` receipt bundle for `RECONCILE_FORWARD` with ZERO new sandbox runs (`W7-10`)."""
        proj = self._assert_project_allowed(project_id)
        cid = _validate_w7_id(coordination_id, "coordination_id")
        now_iso = self._clock()
        s3_path = _assert_authentic_w5_s3_ledger_instance(w5_s3_ledger)
        fresh_s3 = ExecutionLedgerStore(s3_path)
        auth_plain = _unfreeze_for_json(execution_authorization)
        spec_plain = _unfreeze_for_json(experiment_spec)
        auth_id = str(auth_plain["authorization_id"])
        gstate = ExecutionLedgerStore.get_grant_state(fresh_s3, auth_id)
        if gstate != "CONSUMED":
            raise PermissionError(f"w7_reconcile_forward_s3_grant_not_consumed: {gstate!r}")

        staged = self._store.get_staged_execution_evidence(
            project_id=proj,
            coordination_id=cid,
            execution_id=execution_id,
        )
        if staged is None:
            raise PermissionError("w7_w5_s3_receipt_unrecoverable_lost_response")

        out_artifacts = {str(k): bytes(v) for k, v in output_artifacts.items()}
        expected_out_hashes = staged.get("output_artifacts_sha256")
        if not isinstance(expected_out_hashes, Mapping) or set(out_artifacts.keys()) != set(expected_out_hashes.keys()):
            raise PermissionError("w7_reconcile_forward_staged_output_artifacts_mismatch")
        for art_name, art_bytes in out_artifacts.items():
            if hashlib.sha256(art_bytes).hexdigest() != str(expected_out_hashes[art_name]):
                raise PermissionError(f"w7_reconcile_forward_staged_output_sha256_mismatch: {art_name!r}")
        spec_digest = _load_w5_contract_validator().require_valid_w5_contract(spec_plain)
        protocol_digest = str(spec_plain.get("protocol", {}).get("protocol_digest", ""))
        auth_digest = jcs_sha256(auth_plain)
        verify_execution_receipt_dag(
            execution_receipt=staged["execution_receipt"],
            raw_provenance_receipt=str(staged["raw_provenance_receipt"]),
            telemetry_envelope=staged["telemetry_envelope"],
            trust_bundle=s3_trust_bundle,
            reference_time=now_iso,
            expected_project_id=proj,
            expected_experiment_id=str(spec_plain["experiment_id"]),
            expected_executor_id=expected_executor_id,
            expected_attestor_id=expected_attestor_id,
            expected_experiment_spec_digest=spec_digest,
            expected_protocol_digest=protocol_digest,
            expected_tool_registry_digest=tool_registry.registry_digest,
            expected_authorization_digest=auth_digest,
            expected_input_digest=expected_input_digest,
            expected_provenance_issuer_id=expected_provenance_issuer_id,
            expected_input_artifacts=input_artifacts,
            expected_output_artifacts=out_artifacts,
            require_production_crypto=self._require_production_crypto,
        )
        spec_tool_id = str(spec_plain.get("allowlisted_tool_id") or spec_plain.get("tool_id") or "")
        if spec_tool_id == HANDLER_V2_TOOL_ID or research_task is not None:
            if research_task is None or input_artifacts is None:
                raise PermissionError("w7_reconcile_forward_handler_v2_inputs_required")
            verify_handler_v2_evidence_diagnostics(
                research_task=_unfreeze_for_json(research_task),
                experiment_spec=spec_plain,
                input_artifacts={str(k): bytes(v) for k, v in input_artifacts.items()},
                output_artifacts=out_artifacts,
                execution_receipt=staged["execution_receipt"],
            )
        return staged

    def reconcile_w5_s5_inflight_promotions(
        self,
        *,
        promotion_gate: W5S5PromotionGate,
        rollback_reason_override: str | None = None,
    ) -> Any:
        """Reconcile in-flight `W5-S5-C` promotion intents strictly via frozen `W5S5PromotionGate.recover_inflight_promotions()` (`W7-12`)."""
        if not isinstance(promotion_gate, W5S5PromotionGate):
            raise PermissionError("w7_t12_recovery_requires_frozen_w5s5_promotion_gate")
        return promotion_gate.recover_inflight_promotions(rollback_reason_override=rollback_reason_override)

    def reconcile_w6_inplace_recovery(
        self,
        *,
        project_id: str,
        episode_id: str,
        episode_manager: CognitiveEpisodeManager,
        contradiction_engine: ContradictionEngine | None = None,
    ) -> dict[str, Any]:
        """In-place W6 recovery via frozen public APIs (preserves `null` slots -> `w6_episode_slots_verified_on_w6_store=False`)."""
        proj = self._assert_project_allowed(project_id)
        rec_res = episode_manager.recover_episode(project_id=proj, episode_id=episode_id)
        sync_rep = (
            contradiction_engine.reconcile_pending_graph_sync(project_id=proj)
            if contradiction_engine is not None
            else None
        )
        return {
            "w6_recovery_result": rec_res,
            "w6_graph_sync_report": sync_rep,
            "w6_episode_slots_verified_on_w6_store": False,
        }

    def complete_reconcile_to_recovered_l13(
        self,
        *,
        project_id: str,
        coordination_id: str,
        recovery_receipt_id: str,
        audit_verdict_id: str,
        reentry_authorization: Mapping[str, Any],
        pre_witness_bundle: Mapping[str, Any],
        post_witness_bundle: Mapping[str, Any],
        auditor: W7RecoveryAuditor,
        downstream_receipt_digests: list[str],
        w6_experience_store: W6ExperienceStore | None = None,
        w6_trust_bundle: W6TrustBundle | None = None,
        w6_reentry_episode_id: str | None = None,
        claim_w6_episode_slots_verified: bool = False,
        layer_binding_updates: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        """`L13`: `RECONCILING -> RECOVERED` with verified `RecoveryReceipt v1` + independent `W7RecoveryAuditor` `AUDIT_PASS` (`W7-12`)."""
        proj = self._assert_project_allowed(project_id)
        cid = _validate_w7_id(coordination_id, "coordination_id")
        now_iso = self._clock()
        cur = self._require_lineage(proj, cid)
        if str(cur["lifecycle_state"]) != "RECONCILING":
            raise PermissionError(f"w7_l13_requires_reconciling_state: got {cur['lifecycle_state']!r}")

        auth = verify_recovery_reentry_authorization(
            reentry_authorization,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            expected_project_id=proj,
            expected_coordination_id=cid,
            expected_task_id=str(cur["task_id"]),
            check_expiry=False,
            require_production_crypto=self._require_production_crypto,
        )
        if auth["authorized_action"] not in {"RECONCILE_FORWARD", "AUTHORIZED_NEW_REENTRY_EPISODE"}:
            raise PermissionError(f"w7_l13_invalid_action: {auth['authorized_action']!r}")
        pre_wb = verify_recovery_witness_bundle(
            pre_witness_bundle,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            expected_project_id=proj,
            expected_coordination_id=cid,
            expected_task_id=str(cur["task_id"]),
            require_production_crypto=self._require_production_crypto,
        )
        post_wb = verify_recovery_witness_bundle(
            post_witness_bundle,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            expected_project_id=proj,
            expected_coordination_id=cid,
            expected_task_id=str(cur["task_id"]),
            require_production_crypto=self._require_production_crypto,
        )
        if post_wb["consistency_status"] != "QUIESCENT_CONSISTENT":
            q_env = self.quarantine_l16(
                project_id=proj,
                coordination_id=cid,
                reason=f"w7_l13_post_witness_not_quiescent:{post_wb['consistency_status']}",
                witness_bundle=post_wb,
            )
            raise W7RecoveryQuarantinedError(
                f"w7_l13_post_witness_not_quiescent:{post_wb['consistency_status']}",
                envelope=q_env,
            )

        # Verify W6 4-slot honesty (Guardrail F) — NEVER allow claiming True without verified W6 store readback!
        slots_verified = False
        if claim_w6_episode_slots_verified or auth["authorized_action"] == "AUTHORIZED_NEW_REENTRY_EPISODE":
            if w6_experience_store is None or w6_trust_bundle is None or w6_reentry_episode_id is None:
                q_env = self.quarantine_l16(
                    project_id=proj,
                    coordination_id=cid,
                    reason="w7_l13_w6_reentry_episode_verification_inputs_missing",
                    witness_bundle=post_wb,
                )
                raise W7RecoveryQuarantinedError("w7_l13_w6_reentry_episode_verification_inputs_missing", envelope=q_env)
            try:
                slots_verified = verify_w6_four_slots_on_store(
                    w6_experience_store=w6_experience_store,
                    w6_trust_bundle=w6_trust_bundle,
                    project_id=proj,
                    episode_id=w6_reentry_episode_id,
                    expected_recovery_checkpoint_ref=auth["recovery_checkpoint_ref"],
                    expected_reentry_authorization_digest=auth["authorization_digest"],
                    expected_witness_bundle_digest=pre_wb["witness_bundle_digest"],
                    now_iso=now_iso,
                )
            except Exception as exc:
                q_env = self.quarantine_l16(
                    project_id=proj,
                    coordination_id=cid,
                    reason=f"w7_w6_reentry_episode_open_rejected:{exc}",
                    witness_bundle=post_wb,
                )
                raise W7RecoveryQuarantinedError(f"w7_w6_reentry_episode_open_rejected:{exc}", envelope=q_env) from exc
            if not slots_verified:
                q_env = self.quarantine_l16(
                    project_id=proj,
                    coordination_id=cid,
                    reason="w7_l13_claimed_w6_slots_true_on_null_slot_episode",
                    witness_bundle=post_wb,
                )
                raise W7RecoveryQuarantinedError("w7_l13_claimed_w6_slots_true_on_null_slot_episode", envelope=q_env)

        next_env = self._build_next_envelope(
            current_envelope=cur,
            new_lifecycle_state="RECOVERED",
            updated_at=now_iso,
            layer_binding_updates=layer_binding_updates,
        )
        coord_rec_digest = jcs_sha256(
            {
                "coordination_id": cid,
                "project_id": proj,
                "authorization_digest": auth["authorization_digest"],
                "pre_witness_bundle_digest": pre_wb["witness_bundle_digest"],
                "post_witness_bundle_digest": post_wb["witness_bundle_digest"],
                "target_lineage_digest": next_env["lineage_digest"],
            }
        )
        rcpt = sign_recovery_receipt(
            recovery_receipt_id=recovery_receipt_id,
            coordination_id=cid,
            project_id=proj,
            task_id=str(cur["task_id"]),
            authorization_id=str(auth["authorization_id"]),
            authorization_digest=str(auth["authorization_digest"]),
            pre_witness_bundle_digest=str(pre_wb["witness_bundle_digest"]),
            post_witness_bundle_digest=str(post_wb["witness_bundle_digest"]),
            executed_action=str(auth["authorized_action"]),
            recovery_outcome="RECOVERED_TO_LIFECYCLE",
            resumed_to_lifecycle_state=str(auth["target_stage"]),
            w6_episode_slots_verified_on_w6_store=slots_verified,
            w6_reentry_episode_id=w6_reentry_episode_id,
            downstream_receipt_digests=downstream_receipt_digests,
            w7_coordination_record_digest=coord_rec_digest,
            recorded_at=now_iso,
            coordinator_id=self._coordinator_id,
            coordinator_private_key_seed_hex=self._coordinator_priv,
            trust_bundle=self._trust_bundle,
            require_production_crypto=self._require_production_crypto,
        )
        if not isinstance(auditor, W7RecoveryAuditor):
            raise PermissionError("w7_l13_requires_independent_w7_recovery_auditor")
        verdict_doc = auditor.audit_recovery(
            audit_verdict_id=audit_verdict_id,
            store=self._store,
            target_envelope=next_env,
            pre_witness_bundle=pre_wb,
            post_witness_bundle=post_wb,
            reentry_authorization=auth,
            recovery_receipt=rcpt,
            w6_experience_store=w6_experience_store,
            w6_trust_bundle=w6_trust_bundle,
        )
        if verdict_doc["verdict"] != "AUDIT_PASS":
            q_env = self.quarantine_l16(
                project_id=proj,
                coordination_id=cid,
                reason=f"w7_l13_audit_failed:{verdict_doc['findings']}",
                witness_bundle=post_wb,
                audit_verdict=verdict_doc,
            )
            raise W7RecoveryQuarantinedError(f"w7_l13_audit_failed:{verdict_doc['findings']}", envelope=q_env)

        self._store._governor_record_recovery_transition(
            capability=_GOVERNOR_CAPABILITY,
            transition_id="L13",
            envelope=next_env,
            w7_trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            witness_bundle=post_wb,
            recovery_receipt=rcpt,
            audit_verdict=verdict_doc,
            require_production_crypto=self._require_production_crypto,
        )
        return next_env, rcpt, verdict_doc

    def resume_from_recovered_l13b(
        self,
        *,
        project_id: str,
        coordination_id: str,
        recovery_receipt: Mapping[str, Any],
        audit_verdict: Mapping[str, Any],
        task_ledger_path: Path | str | None = None,
        layer_binding_updates: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """`L13b`: `RECOVERED -> <resumed_to_lifecycle_state>` strictly after verified `RecoveryReceipt` + `AUDIT_PASS`."""
        proj = self._assert_project_allowed(project_id)
        cid = _validate_w7_id(coordination_id, "coordination_id")
        now_iso = self._clock()
        cur = self._require_lineage(proj, cid)
        if str(cur["lifecycle_state"]) != "RECOVERED":
            raise PermissionError(f"w7_l13b_requires_recovered_state: got {cur['lifecycle_state']!r}")

        rcpt = verify_recovery_receipt(
            recovery_receipt,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            expected_project_id=proj,
            expected_coordination_id=cid,
            expected_task_id=str(cur["task_id"]),
            require_production_crypto=self._require_production_crypto,
        )
        av = verify_cross_layer_audit_verdict(
            audit_verdict,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            expected_project_id=proj,
            require_production_crypto=self._require_production_crypto,
        )
        if rcpt["recovery_outcome"] != "RECOVERED_TO_LIFECYCLE" or rcpt["resumed_to_lifecycle_state"] is None:
            raise PermissionError("w7_l13b_receipt_not_recovered_to_lifecycle")
        if av["verdict"] != "AUDIT_PASS" or av["recovery_receipt_digest"] != rcpt["receipt_digest"]:
            raise PermissionError("w7_l13b_requires_matching_audit_pass")

        target_state = str(rcpt["resumed_to_lifecycle_state"])
        tl_head = str(cur["task_ledger_head_hash"])
        tl_seq = int(cur["task_ledger_sequence"])

        if task_ledger_path is not None:
            tl_p = Path(task_ledger_path)
            snap = task_ledger_read_ledger(tl_p, str(cur["task_id"]))
            if snap.status == "blocked":
                snap = task_ledger_append_event(
                    tl_p,
                    task_id=str(cur["task_id"]),
                    actor=self._coordinator_id,
                    event_type="task.resumed",
                    payload={"coordination_id": cid, "recovery_receipt_id": rcpt["recovery_receipt_id"]},
                    expected_head=snap.head_hash,
                    event_id=f"W7-L13B-RESUMED-{cid}-{rcpt['recovery_receipt_id']}",
                    timestamp=now_iso,
                )
                if target_state not in {"INTAKE", "COMMITTED_DELIVERED"}:
                    snap = task_ledger_append_event(
                        tl_p,
                        task_id=str(cur["task_id"]),
                        actor=self._coordinator_id,
                        event_type="task.started",
                        payload={"coordination_id": cid, "resumed_to": target_state},
                        expected_head=snap.head_hash,
                        event_id=f"W7-L13B-STARTED-{cid}-{rcpt['recovery_receipt_id']}",
                        timestamp=now_iso,
                    )
            tl_head = str(snap.head_hash) if snap.head_hash else tl_head
            tl_seq = len(snap.events)

        next_env = self._build_next_envelope(
            current_envelope=cur,
            new_lifecycle_state=target_state,
            updated_at=now_iso,
            task_ledger_head_hash=tl_head,
            task_ledger_sequence=tl_seq,
            layer_binding_updates=layer_binding_updates,
        )
        self._store._governor_record_recovery_transition(
            capability=_GOVERNOR_CAPABILITY,
            transition_id="L13b",
            envelope=next_env,
            w7_trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            recovery_receipt=rcpt,
            audit_verdict=av,
            require_production_crypto=self._require_production_crypto,
        )
        return next_env

    def complete_compensate_abort_l14(
        self,
        *,
        project_id: str,
        coordination_id: str,
        recovery_receipt_id: str,
        audit_verdict_id: str,
        reentry_authorization: Mapping[str, Any],
        pre_witness_bundle: Mapping[str, Any],
        post_witness_bundle: Mapping[str, Any],
        compensation_evidence: W7CompensationEvidenceBundle,
        auditor: W7RecoveryAuditor,
        task_ledger_path: Path | str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        """`L14`: `RECONCILING -> ABORTED` ONLY after conjunctive Section 4.1.3 compensation + `AUDIT_PASS` (`W7-11`)."""
        proj = self._assert_project_allowed(project_id)
        cid = _validate_w7_id(coordination_id, "coordination_id")
        now_iso = self._clock()
        cur = self._require_lineage(proj, cid)
        if str(cur["lifecycle_state"]) != "RECONCILING":
            raise PermissionError(f"w7_l14_requires_reconciling_state: got {cur['lifecycle_state']!r}")

        auth = verify_recovery_reentry_authorization(
            reentry_authorization,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            expected_project_id=proj,
            expected_coordination_id=cid,
            expected_task_id=str(cur["task_id"]),
            check_expiry=False,
            require_production_crypto=self._require_production_crypto,
        )
        if auth["authorized_action"] != "COMPENSATE_ABORT":
            raise PermissionError(f"w7_l14_requires_compensate_abort_action: {auth['authorized_action']!r}")
        pre_wb = verify_recovery_witness_bundle(
            pre_witness_bundle,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            expected_project_id=proj,
            expected_coordination_id=cid,
            expected_task_id=str(cur["task_id"]),
            require_production_crypto=self._require_production_crypto,
        )
        post_wb = verify_recovery_witness_bundle(
            post_witness_bundle,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            expected_project_id=proj,
            expected_coordination_id=cid,
            expected_task_id=str(cur["task_id"]),
            require_production_crypto=self._require_production_crypto,
        )
        if post_wb["consistency_status"] != "QUIESCENT_CONSISTENT":
            q_env = self.quarantine_l16(
                project_id=proj,
                coordination_id=cid,
                reason=f"w7_l14_post_witness_not_quiescent:{post_wb['consistency_status']}",
                witness_bundle=post_wb,
            )
            raise W7RecoveryQuarantinedError(
                f"w7_l14_post_witness_not_quiescent:{post_wb['consistency_status']}",
                envelope=q_env,
            )

        # Conjunctive Section 4.1.3 compensation verification — ANY missing/forged proof -> QUARANTINED!
        try:
            proof_digests = verify_conjunctive_compensation_proofs(
                project_id=proj,
                pre_witness_bundle=pre_wb,
                evidence=compensation_evidence,
                now_iso=now_iso,
                require_production_crypto=self._require_production_crypto,
            )
        except Exception as exc:
            q_env = self.quarantine_l16(
                project_id=proj,
                coordination_id=cid,
                reason=f"w7_l14_compensation_incomplete_or_unverified:{exc}",
                witness_bundle=post_wb,
            )
            raise W7RecoveryQuarantinedError(
                f"w7_l14_compensation_incomplete_or_unverified:{exc}",
                envelope=q_env,
            ) from exc

        tl_head = str(cur["task_ledger_head_hash"])
        tl_seq = int(cur["task_ledger_sequence"])
        if task_ledger_path is not None:
            tl_p = Path(task_ledger_path)
            snap = task_ledger_read_ledger(tl_p, str(cur["task_id"]))
            if snap.status in {"claimed", "running", "verified"}:
                snap = task_ledger_append_event(
                    tl_p,
                    task_id=str(cur["task_id"]),
                    actor=self._coordinator_id,
                    event_type="task.failed",
                    payload={"coordination_id": cid, "recovery_outcome": "ABORTED_CONFIRMED"},
                    expected_head=snap.head_hash,
                    event_id=f"W7-L14-FAILED-{cid}-{recovery_receipt_id}",
                    timestamp=now_iso,
                )
            tl_head = str(snap.head_hash) if snap.head_hash else tl_head
            tl_seq = len(snap.events)

        next_env = self._build_next_envelope(
            current_envelope=cur,
            new_lifecycle_state="ABORTED",
            updated_at=now_iso,
            task_ledger_head_hash=tl_head,
            task_ledger_sequence=tl_seq,
        )
        coord_rec_digest = jcs_sha256(
            {
                "coordination_id": cid,
                "project_id": proj,
                "authorization_digest": auth["authorization_digest"],
                "pre_witness_bundle_digest": pre_wb["witness_bundle_digest"],
                "post_witness_bundle_digest": post_wb["witness_bundle_digest"],
                "target_lineage_digest": next_env["lineage_digest"],
                "proof_digests": proof_digests,
            }
        )
        rcpt = sign_recovery_receipt(
            recovery_receipt_id=recovery_receipt_id,
            coordination_id=cid,
            project_id=proj,
            task_id=str(cur["task_id"]),
            authorization_id=str(auth["authorization_id"]),
            authorization_digest=str(auth["authorization_digest"]),
            pre_witness_bundle_digest=str(pre_wb["witness_bundle_digest"]),
            post_witness_bundle_digest=str(post_wb["witness_bundle_digest"]),
            executed_action="COMPENSATE_ABORT",
            recovery_outcome="ABORTED_CONFIRMED",
            resumed_to_lifecycle_state=None,
            w6_episode_slots_verified_on_w6_store=False,
            w6_reentry_episode_id=None,
            downstream_receipt_digests=proof_digests,
            w7_coordination_record_digest=coord_rec_digest,
            recorded_at=now_iso,
            coordinator_id=self._coordinator_id,
            coordinator_private_key_seed_hex=self._coordinator_priv,
            trust_bundle=self._trust_bundle,
            require_production_crypto=self._require_production_crypto,
        )
        if not isinstance(auditor, W7RecoveryAuditor):
            raise PermissionError("w7_l14_requires_independent_w7_recovery_auditor")
        verdict_doc = auditor.audit_recovery(
            audit_verdict_id=audit_verdict_id,
            store=self._store,
            target_envelope=next_env,
            pre_witness_bundle=pre_wb,
            post_witness_bundle=post_wb,
            reentry_authorization=auth,
            recovery_receipt=rcpt,
            compensation_evidence=compensation_evidence,
            compensation_now_iso=now_iso,
        )
        if verdict_doc["verdict"] != "AUDIT_PASS":
            q_env = self.quarantine_l16(
                project_id=proj,
                coordination_id=cid,
                reason=f"w7_l14_audit_failed:{verdict_doc['findings']}",
                witness_bundle=post_wb,
                audit_verdict=verdict_doc,
            )
            raise W7RecoveryQuarantinedError(f"w7_l14_audit_failed:{verdict_doc['findings']}", envelope=q_env)

        self._store._governor_record_recovery_transition(
            capability=_GOVERNOR_CAPABILITY,
            transition_id="L14",
            envelope=next_env,
            w7_trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            witness_bundle=post_wb,
            recovery_receipt=rcpt,
            audit_verdict=verdict_doc,
            require_production_crypto=self._require_production_crypto,
        )
        return next_env, rcpt, verdict_doc


# Single-shot module-private binding of the internal W7CoordinationStore recovery capability
# strictly to the authentic loaded `W7RecoveryGovernor` class (never exposed as a class attribute
# or exported in `__all__`).
_GOVERNOR_CAPABILITY = _bind_w7_recovery_governor_capability(W7RecoveryGovernor)


__all__ = [
    "EXPECTED_PROMOTION_REVOCATION_KEYS",
    "MAX_W7_REENTRY_AUTH_TTL_SECONDS",
    "VALID_W7_RECOVERY_ACTIONS",
    "VALID_W7_RECOVERY_OUTCOMES",
    "VALID_W7_SOURCE_KINDS",
    "VALID_W7_WITNESS_CONSISTENCY",
    "W7CompensationEvidenceBundle",
    "W7RecoveryAuditor",
    "W7RecoveryAuthorizer",
    "W7RecoveryGovernor",
    "W7RecoveryQuarantinedError",
    "W7RecoveryWitness",
    "W7WitnessTargetBundle",
    "sign_recovery_receipt",
    "sign_recovery_reentry_authorization",
    "sign_recovery_witness_bundle",
    "validate_w7b_contract",
    "verify_conjunctive_compensation_proofs",
    "verify_promotion_revocation_readonly",
    "verify_recovery_receipt",
    "verify_recovery_reentry_authorization",
    "verify_recovery_witness_bundle",
    "verify_w5_s3_burned_isolation_preconditions",
    "verify_w6_four_slots_on_store",
]
