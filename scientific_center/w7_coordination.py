"""W7-A: Cross-Layer Coordination Store, W7TrustBundle, Lineage Envelopes & Lifecycle FSM.

Implements Stage A (PR 2 of 5) of frozen `docs/W7_0_CROSS_LAYER_INTEGRATION_AND_RECOVERY_ASSURANCE_SPEC_2026-12-31.md`
and Stage-Boundary Addendum (`Issue #16 #issuecomment-8248168019`):
1. **Strict Draft 2020-12 Contract Validation (`W7-01`):**
   - Validates `factory.w7.cross-layer-lineage-envelope` v1 and
     `factory.w7.cross-layer-audit-verdict` v1 against closed `UPKB/SCHEMA/w7/*.schema.json`.
   - Zero edits to frozen `UPKB/SCHEMA/w5/*`, `UPKB/SCHEMA/w6/*`, or existing 33 schemas.
2. **Isolated Non-Authoritative `W7CoordinationStore` (`W7-02`, `W7-06`):**
   - Cross-platform symlink / NTFS junction / reparse-point & TOCTOU defense.
   - Read-only `sqlite_master` inspection BEFORE `PRAGMA journal_mode=WAL` or any DDL,
     rejecting authoritative UPKB (`0001–0006`) and foreign W5/W6 DBs with ZERO bytes modified.
   - Atomic `O_CREAT | O_EXCL` multiprocess coordination lock with PID/owner-token tracking:
     live PID NEVER loses its lock solely due to TTL; dead-PID stale-lock recovery uses atomic CAS.
   - Append-only `w7_coordination_events` hash-chain protected by SQLite `BEFORE UPDATE`/`BEFORE DELETE`
     triggers, full event-replay reconciliation against materialized tables, and Ed25519 signature
     re-verification (detecting unkeyed chain rewrites).
   - Honest durability disclosure: `full_store_rollback_protected=False`, `external_anti_rollback=False`,
     `trust_tier="ci_same_host_supervisor"`.
3. **Root-Authenticated `W7TrustBundle` (`W7-03`):**
   - Deeply frozen (`__slots__`, `MappingProxyType`), Ed25519 root-signed, bound to
     `W5S5TrustBundle.bundle_digest` and `W6TrustBundle.bundle_digest`.
   - Enforces 4-way role disjointness (`lifecycle_coordinator`, `recovery_witness`,
     `recovery_authorizer`, `recovery_auditor`) AND cross-layer disjointness from W5/W6 keys & IDs.
4. **Signed `CrossLayerLineageEnvelope v1` & `CrossLayerAuditVerdict v1` (`W7-04`):**
   - RFC 8785 JCS canonical digests, domain-separated Ed25519 signatures, strict `project_id` isolation.
5. **`W7LifecycleCoordinator` FSM (`W7-05` + Stage-Boundary Addendum):**
   - Positively enforces nominal transitions `L01`–`L08` (including `L04b` write-ahead receipt staging),
     `L09` (`OUTCOME_UNKNOWN` + full Section 8.2 `factory_runner/task_ledger.py` compatibility table),
     clean nominal non-publication closure `L17` (ZERO `RecoveryReceipt`/`ABORTED_CONFIRMED`), and
     fail-closed `L18` bypass rejection.
   - Recognizes recovery transitions `L10`–`L16` in the canonical FSM registry and unconditionally
     blocks them fail-closed with `PermissionError("w7_recovery_transition_requires_w7_b_governor")`
     (ZERO `W7-B` `W7RecoveryGovernor` or recovery schema implementation in `W7-A`).

Frozen boundaries preserved: ZERO edits to `factory_runner/task_ledger.py`, `UPKB/SQL/migrations/0001–0006`,
`W5`, `W6`, `world_intelligence.py`, `cognitive_system.py`, `pipeline.py`, or `docs/W7_0_*.md`.
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import time
from types import MappingProxyType
from typing import Any, Callable, Mapping

from factory_runner.task_ledger import (
    LedgerError,
    LedgerIntegrityError,
    LedgerSnapshot,
    VerificationContext,
    VerificationContextV2,
    append_event as task_ledger_append_event,
    read_ledger as task_ledger_read_ledger,
)
from .ed25519_pure import public_key_from_seed as _ed25519_public_key_from_seed
from .w5_execution_auth import (
    ExecutionLedgerStore,
    PlatformResourcePolicy,
    TrustBundle,
    _domain_signing_bytes,
    _ed25519_sign_payload,
    _ed25519_verify_payload,
    _load_w5_contract_validator,
    _parse_iso_utc,
    _validate_finite_num,
    _validate_lower_hex,
    _validate_nonempty_trimmed,
    jcs_sha256,
    parse_strict_json,
    verify_execution_authorization,
    verify_execution_binding_manifest,
    verify_execution_receipt_dag,
)
from .w5_experiment_scheduler import ToolAllowlistRegistry
from .w5_handler_v2 import (
    HANDLER_V2_TOOL_ID,
    PINNED_HANDLER_V2_SOURCE_SHA256,
    verify_handler_v2_evidence_diagnostics,
    verify_handler_v2_source_pin,
)
from .w5_independent_critic import (
    W5S4TrustBundle,
    _ED25519_SIG_LOWER_RE,
    _SHA256_LOWER_RE,
    _deep_freeze,
    _freeze_root_key_map,
    _freeze_s4_role_key_map,
    _unfreeze_for_json,
    _utc_now_iso,
    _validate_positive_int,
    derive_key_id,
    validate_canonical_agent_id,
)
from .w5_knowledge_proposal import (
    UPKB_DDL_MANIFEST_V0006_JCS_SHA256,
    W5S5PublicationStagingStore,
    W5S5TrustBundle,
)
from .w5_linux_sandbox import (
    PINNED_LINUX_WORKER_ENTRYPOINT_SHA256,
    _verify_linux_worker_entrypoint_bytes,
    probe_linux_sandbox_capabilities,
)
from .w5_promotion_gate import W5S5PromotionLedgerStore
from .w5_publication_bridge import (
    UPKB_DDL_MANIFEST_V0006,
    verify_upkb_world_integrity,
)
from .w5_verification_gate import (
    DOMAIN_VERIFICATION_DECISION_ENVELOPE_V1,
    _capture_file_identity,
    _posix_create_or_verify_regular_file,
    _verify_parent_chain_no_symlinks,
    _verify_sqlite_sidecars_no_symlinks,
    _win_create_or_verify_regular_file,
)
from .w5_windows_sandbox import (
    PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256,
    _verify_windows_worker_entrypoint_bytes,
    probe_windows_sandbox_capabilities,
)
from .w6_episode_graph import W6TrustBundle, verify_cognitive_episode
from .world_intelligence import _reject_upkb_sql_core_connection

_IS_WINDOWS = sys.platform == "win32"
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True) if _IS_WINDOWS else None
if _IS_WINDOWS:
    import msvcrt as _msvcrt  # type: ignore[import-not-found]
    _fcntl = None
else:
    import fcntl as _fcntl  # type: ignore[import-not-found]
    _msvcrt = None
_HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None

_SCHEMA_DIR = Path(__file__).resolve().parents[1] / "UPKB" / "SCHEMA" / "w7"
_SCHEMA_CACHE: dict[str, dict[str, Any]] = {}

# ---------------------------------------------------------------------------
# Constants, Domain Separation Tags & Canonical FSM Registry
# ---------------------------------------------------------------------------

W7_COMMON_IDENTITY_SCHEMA_VERSION = "1.0.0"
GENESIS_W7_EVENT_HASH = "0" * 64

DOMAIN_W7_TRUST_BUNDLE_V1 = b"FACTORY_W7_TRUST_BUNDLE_V1:"
DOMAIN_W7_LINEAGE_ENVELOPE_V1 = b"FACTORY_W7_LINEAGE_ENVELOPE_V1:"
DOMAIN_W7_AUDIT_VERDICT_V1 = b"FACTORY_W7_AUDIT_VERDICT_V1:"
DOMAIN_W7_RECOVERY_WITNESS_V1 = b"FACTORY_W7_RECOVERY_WITNESS_V1:"
DOMAIN_W7_REENTRY_AUTH_V1 = b"FACTORY_W7_REENTRY_AUTH_V1:"
DOMAIN_W7_RECOVERY_RECEIPT_V1 = b"FACTORY_W7_RECOVERY_RECEIPT_V1:"
DOMAIN_W7_COORDINATION_EVENT_V1 = b"FACTORY_W7_COORDINATION_EVENT_V1:"
DOMAIN_W7_LEDGER_BINDING_V1 = b"FACTORY_W7_LEDGER_BINDING_V1:"

VALID_W7_ROLES: frozenset[str] = frozenset(
    {
        "lifecycle_coordinator",
        "recovery_witness",
        "recovery_authorizer",
        "recovery_auditor",
    }
)
VALID_W7_EVIDENCE_MODES: frozenset[str] = frozenset({"v1", "v2"})
VALID_W7_AUDIT_VERDICTS: frozenset[str] = frozenset({"AUDIT_PASS", "AUDIT_FAIL", "AUDIT_QUARANTINE"})

VALID_W7_LIFECYCLE_STATES: frozenset[str] = frozenset(
    {
        "INTAKE",
        "PLANNED",
        "PREREGISTERED",
        "EXECUTING",
        "RECEIPT_CAPTURED",
        "CRITIC_VERIFIED",
        "EXPERIENCE_LEARNED",
        "PROPOSAL_STAGED",
        "OUTCOME_UNKNOWN",
        "RECOVERY_PENDING",
        "RECOVERY_AUTHORIZED",
        "RECONCILING",
        "RECOVERED",
        "COMMITTED_DELIVERED",
        "ABORTED",
        "QUARANTINED",
    }
)
TERMINAL_W7_LIFECYCLE_STATES: frozenset[str] = frozenset(
    {"COMMITTED_DELIVERED", "ABORTED", "QUARANTINED"}
)
RECOVERY_W7_TRANSITION_IDS: frozenset[str] = frozenset(
    {"L10", "L11", "L12", "L13", "L13b", "L14", "L15", "L16"}
)
CANONICAL_W7_TRANSITION_IDS: frozenset[str] = frozenset(
    {
        "L01",
        "L02",
        "L03",
        "L04a",
        "L04b",
        "L05",
        "L06",
        "L07",
        "L08",
        "L09",
        "L10",
        "L11",
        "L12",
        "L13",
        "L13b",
        "L14",
        "L15",
        "L16",
        "L17",
        "L18",
    }
)
W7A_ACTIVE_TRANSITION_IDS: frozenset[str] = frozenset(
    {
        "L01",
        "L02",
        "L03",
        "L04a",
        "L04b",
        "L05",
        "L06",
        "L07",
        "L08",
        "L09",
        "L17",
    }
)
CANONICAL_W7_AUDIT_CHECKS: tuple[str, ...] = (
    "lineage_chain_intact",
    "witness_consistency_valid",
    "authorization_and_role_separation_valid",
    "no_blind_replay_verified",
    "authority_boundaries_intact",
    "frozen_contracts_untouched",
)
CANONICAL_W7_LAYER_BINDING_KEYS: tuple[str, ...] = (
    "research_task_digest",
    "hypothesis_set_digest",
    "evidence_bundle_digest",
    "experiment_spec_digest",
    "execution_id",
    "execution_authorization_id",
    "execution_receipt_digest",
    "telemetry_envelope_digest",
    "staged_execution_evidence_digest",
    "critic_report_digest",
    "verification_decision_digest",
    "verification_attestation_digest",
    "w6_episode_id",
    "w6_episode_digest",
    "w6_candidate_lesson_digest",
    "w5_proposal_id",
    "w5_proposal_digest",
    "w5_publication_receipt_digest",
    "w5_promotion_receipt_digest",
    "task_evidence_v2_context_digest",
)

_W7_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9._:-]{1,119}$")
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_EXT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{1,127}$")
_SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")

_W7_OWNED_TABLES: frozenset[str] = frozenset(
    {
        "w7_coordination_meta",
        "w7_coordination_events",
        "w7_lineages",
        "w7_staged_execution_evidence",
        "w7_audit_verdicts",
        "w7_trust_watermarks",
        "w7_witness_bundles",
        "w7_recovery_authorizations",
        "w7_consumed_authorizations",
        "w7_recovery_receipts",
    }
)
_FOREIGN_FORBIDDEN_TABLE_PREFIXES: tuple[str, ...] = (
    "w5_s3_",
    "w5_s4_",
    "w5_s5_",
    "w6_",
)
_FOREIGN_FORBIDDEN_TABLES: frozenset[str] = frozenset(
    {
        "schema_migrations",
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
        "world_assertions",
        "world_events",
        "asset_nodes",
        "exploration_edges",
    }
)

_WIN_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_WIN_INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF
_WIN_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WIN_ERROR_ACCESS_DENIED = 5
_WIN_STILL_ACTIVE = 259


# ---------------------------------------------------------------------------
# Internal Helpers & Schema Validation (`W7-01`)
# ---------------------------------------------------------------------------


def _w7_sign_obj(
    domain_tag: bytes,
    unsigned_obj: Mapping[str, Any],
    private_key_seed_hex: str,
    *,
    require_production_crypto: bool = False,
) -> str:
    msg = _domain_signing_bytes(domain_tag, unsigned_obj)
    return _ed25519_sign_payload(
        private_key_seed_hex,
        msg,
        require_production_crypto=require_production_crypto,
    )


def _w7_verify_obj(
    domain_tag: bytes,
    unsigned_obj: Mapping[str, Any],
    signature_hex: str,
    pubkey_hex: str,
    *,
    require_production_crypto: bool = False,
) -> bool:
    msg = _domain_signing_bytes(domain_tag, unsigned_obj)
    return _ed25519_verify_payload(
        pubkey_hex,
        msg,
        signature_hex,
        require_production_crypto=require_production_crypto,
    )


def _validate_w7_id(val: Any, label: str) -> str:
    if not isinstance(val, str) or not _W7_ID_RE.fullmatch(val):
        raise ValueError(f"{label} must match ^[A-Z0-9][A-Z0-9._:-]{{1,119}}$, got {val!r}")
    return val


def _validate_task_id(val: Any, label: str = "task_id") -> str:
    if not isinstance(val, str) or not _TASK_ID_RE.fullmatch(val):
        raise ValueError(f"{label} must match ^[A-Za-z0-9][A-Za-z0-9._:-]{{0,127}}$, got {val!r}")
    return val


def _validate_ext_id_opt(val: Any, label: str) -> str | None:
    if val is None:
        return None
    if not isinstance(val, str) or not _EXT_ID_RE.fullmatch(val):
        raise ValueError(f"{label} must be null or match ^[A-Za-z0-9][A-Za-z0-9._:-]{{1,127}}$, got {val!r}")
    return val


def _validate_hex64_opt(val: Any, label: str) -> str | None:
    if val is None:
        return None
    return _validate_lower_hex(val, _SHA256_LOWER_RE, label)


def _validate_no_nonfinite_values(obj: Any, path: str = "$") -> None:
    if isinstance(obj, bool) or obj is None or isinstance(obj, str):
        return
    if isinstance(obj, int):
        return
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError(f"non-finite float at {path}: {obj!r}")
        return
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if not isinstance(k, str):
                raise ValueError(f"non-string object key at {path}: {k!r}")
            _validate_no_nonfinite_values(v, f"{path}.{k}")
        return
    if isinstance(obj, (list, tuple)):
        for i, item in enumerate(obj):
            _validate_no_nonfinite_values(item, f"{path}[{i}]")
        return
    raise ValueError(f"unsupported JSON value type at {path}: {type(obj).__name__}")


def _load_w7a_schema(schema_name: str) -> dict[str, Any]:
    allowed = {"cross_layer_lineage_envelope", "cross_layer_audit_verdict"}
    if schema_name not in allowed:
        raise ValueError(f"unknown_w7a_schema: {schema_name!r} (allowed: {sorted(allowed)})")
    if schema_name not in _SCHEMA_CACHE:
        path = _SCHEMA_DIR / f"{schema_name}.schema.json"
        if not path.is_file():
            raise FileNotFoundError(f"W7-A schema file missing: {path}")
        _SCHEMA_CACHE[schema_name] = json.loads(path.read_text(encoding="utf-8"))
    return _SCHEMA_CACHE[schema_name]


def validate_w7a_contract(schema_name: str, payload: Mapping[str, Any]) -> None:
    """Strictly validate a W7-A payload against its closed Draft 2020-12 JSON Schema (`W7-01`)."""
    if not isinstance(payload, Mapping):
        raise ValueError(f"{schema_name}: payload must be a JSON object")
    plain = _unfreeze_for_json(payload)
    _validate_no_nonfinite_values(plain)
    schema = _load_w7a_schema(schema_name)

    if _HAS_JSONSCHEMA:
        from jsonschema import Draft202012Validator, FormatChecker

        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        errors = sorted(validator.iter_errors(plain), key=lambda e: list(map(str, e.absolute_path)))
        if errors:
            first = errors[0]
            loc = ".".join(str(p) for p in first.absolute_path) or "<root>"
            raise ValueError(f"w7a_schema_validation_failed ({schema_name} at {loc}): {first.message}")

    # Enforce strict structural invariants even in minimal non-jsonschema environments
    if schema_name == "cross_layer_lineage_envelope":
        expected_keys = set(schema["required"])
        if set(plain.keys()) != expected_keys:
            raise ValueError(f"w7a_schema_validation_failed ({schema_name}): unexpected/missing keys")
        if plain["contract"] != "factory.w7.cross-layer-lineage-envelope" or type(plain["contract_version"]) is not int or plain["contract_version"] != 1:
            raise ValueError(f"w7a_schema_validation_failed ({schema_name}): invalid contract/version")
        if not isinstance(plain["common_identity_schema_version"], str) or not _SEMVER_RE.fullmatch(plain["common_identity_schema_version"]):
            raise ValueError(f"w7a_schema_validation_failed ({schema_name}): invalid semver")
        _validate_w7_id(plain["coordination_id"], "coordination_id")
        _validate_w7_id(plain["project_id"], "project_id")
        _validate_task_id(plain["task_id"], "task_id")
        if plain["lifecycle_state"] not in VALID_W7_LIFECYCLE_STATES:
            raise ValueError(f"w7a_schema_validation_failed ({schema_name}): invalid lifecycle_state")
        if plain["evidence_mode"] not in VALID_W7_EVIDENCE_MODES:
            raise ValueError(f"w7a_schema_validation_failed ({schema_name}): invalid evidence_mode")
        _validate_lower_hex(plain["task_ledger_head_hash"], _SHA256_LOWER_RE, "task_ledger_head_hash")
        if type(plain["task_ledger_sequence"]) is not int or plain["task_ledger_sequence"] < 0:
            raise ValueError(f"w7a_schema_validation_failed ({schema_name}): invalid task_ledger_sequence")
        lb = plain["layer_bindings"]
        if not isinstance(lb, dict) or set(lb.keys()) != set(CANONICAL_W7_LAYER_BINDING_KEYS):
            raise ValueError(f"w7a_schema_validation_failed ({schema_name}): invalid layer_bindings keys")
        _parse_iso_utc(plain["updated_at"], "updated_at")
        _validate_w7_id(plain["coordinator_id"], "coordinator_id")
        _validate_lower_hex(plain["coordinator_key_id"], _SHA256_LOWER_RE, "coordinator_key_id")
        _validate_lower_hex(plain["lineage_digest"], _SHA256_LOWER_RE, "lineage_digest")
        _validate_lower_hex(plain["signature"], _ED25519_SIG_LOWER_RE, "signature")
    elif schema_name == "cross_layer_audit_verdict":
        expected_keys = set(schema["required"])
        if set(plain.keys()) != expected_keys:
            raise ValueError(f"w7a_schema_validation_failed ({schema_name}): unexpected/missing keys")
        if plain["contract"] != "factory.w7.cross-layer-audit-verdict" or type(plain["contract_version"]) is not int or plain["contract_version"] != 1:
            raise ValueError(f"w7a_schema_validation_failed ({schema_name}): invalid contract/version")
        _validate_w7_id(plain["audit_verdict_id"], "audit_verdict_id")
        _validate_w7_id(plain["coordination_id"], "coordination_id")
        _validate_w7_id(plain["project_id"], "project_id")
        _validate_task_id(plain["task_id"], "task_id")
        _validate_lower_hex(plain["lineage_digest"], _SHA256_LOWER_RE, "lineage_digest")
        _validate_hex64_opt(plain["recovery_receipt_digest"], "recovery_receipt_digest")
        chk = plain["checks"]
        if not isinstance(chk, dict) or set(chk.keys()) != set(CANONICAL_W7_AUDIT_CHECKS):
            raise ValueError(f"w7a_schema_validation_failed ({schema_name}): invalid checks keys")
        for ck in CANONICAL_W7_AUDIT_CHECKS:
            if type(chk[ck]) is not bool:
                raise ValueError(f"w7a_schema_validation_failed ({schema_name}): checks.{ck} must be bool")
        if plain["verdict"] not in VALID_W7_AUDIT_VERDICTS:
            raise ValueError(f"w7a_schema_validation_failed ({schema_name}): invalid verdict")
        if plain["verdict"] == "AUDIT_PASS" and not all(chk[ck] is True for ck in CANONICAL_W7_AUDIT_CHECKS):
            raise ValueError(f"w7a_schema_validation_failed ({schema_name}): AUDIT_PASS requires all 6 checks true")
        if not isinstance(plain["findings"], list) or any(not isinstance(f, str) or not f for f in plain["findings"]):
            raise ValueError(f"w7a_schema_validation_failed ({schema_name}): invalid findings")
        _parse_iso_utc(plain["audited_at"], "audited_at")
        _validate_w7_id(plain["auditor_id"], "auditor_id")
        _validate_lower_hex(plain["auditor_key_id"], _SHA256_LOWER_RE, "auditor_key_id")
        _validate_lower_hex(plain["verdict_digest"], _SHA256_LOWER_RE, "verdict_digest")
        _validate_lower_hex(plain["signature"], _ED25519_SIG_LOWER_RE, "signature")


def empty_w7_layer_bindings() -> dict[str, str | None]:
    """Return a clean nullable 20-field `layer_bindings` template."""
    return {k: None for k in CANONICAL_W7_LAYER_BINDING_KEYS}


# ---------------------------------------------------------------------------
# W7TrustBundle & 4-Role + Cross-Layer Disjointness (`W7-03`)
# ---------------------------------------------------------------------------


def _collect_w5_identities_and_keys(s5_tb: W5S5TrustBundle) -> tuple[set[str], set[str], set[str]]:
    """Collect all agent IDs, key IDs, and pubkeys pinned anywhere inside a frozen W5S5TrustBundle."""
    ids: set[str] = {s5_tb.trust_root_id}
    kids: set[str] = {s5_tb.trust_root_key_id}
    pubs: set[str] = set()

    s5_maps = (
        s5_tb.pinned_proposal_author_pubkeys,
        s5_tb.pinned_publication_authorizer_pubkeys,
        s5_tb.pinned_bridge_executor_pubkeys,
        s5_tb.pinned_candidate_author_pubkeys,
        s5_tb.pinned_promotion_evaluator_pubkeys,
        s5_tb.pinned_promotion_authorizer_pubkeys,
        s5_tb.pinned_post_switch_verifier_pubkeys,
    )
    for mp in s5_maps:
        for aid, kmap in mp.items():
            ids.add(str(aid))
            for kid, pub in kmap.items():
                kids.add(str(kid))
                pubs.add(str(pub).lower())

    s4_tb = s5_tb.s4_trust_bundle
    if s4_tb is not None:
        if getattr(s4_tb, "trust_root_id", None):
            ids.add(str(s4_tb.trust_root_id))
        if getattr(s4_tb, "trust_root_key_id", None):
            kids.add(str(s4_tb.trust_root_key_id))
        for attr in ("pinned_critic_pubkeys", "pinned_verifier_pubkeys"):
            mp = getattr(s4_tb, attr, None)
            if isinstance(mp, Mapping):
                for aid, kmap in mp.items():
                    ids.add(str(aid))
                    for kid, pub in kmap.items():
                        kids.add(str(kid))
                        pubs.add(str(pub).lower())
        s3_tb = getattr(s4_tb, "s3_trust_bundle", None)
        if s3_tb is not None:
            for attr in ("authorizer_pubkeys", "attestor_pubkeys", "provenance_issuer_pubkeys"):
                mp = getattr(s3_tb, attr, None)
                if isinstance(mp, Mapping):
                    for aid, val in mp.items():
                        ids.add(str(aid))
                        if isinstance(val, Mapping):
                            for kid, pub in val.items():
                                kids.add(str(kid))
                                pubs.add(str(pub).lower())
                        elif isinstance(val, str):
                            pubs.add(val.lower())
    return ids, kids, pubs


def _collect_w6_identities_and_keys(w6_tb: W6TrustBundle) -> tuple[set[str], set[str], set[str]]:
    """Collect all agent IDs, key IDs, and pubkeys pinned inside a frozen W6TrustBundle."""
    ids: set[str] = {str(getattr(w6_tb, "_trust_root_id", ""))}
    kids: set[str] = {str(getattr(w6_tb, "_trust_root_key_id", ""))}
    pubs: set[str] = set()
    ids.discard("")
    kids.discard("")
    for role in ("episode_author", "experience_synthesizer", "learning_critic", "learning_verifier"):
        rmap = w6_tb._role_map(role)
        for aid, kmap in rmap.items():
            ids.add(str(aid))
            for kid, pub in kmap.items():
                kids.add(str(kid))
                pubs.add(str(pub).lower())
    return ids, kids, pubs


class W7TrustBundle:
    """Deeply frozen, root-authenticated W7 trust bundle pinning 4 disjoint W7 roles (`W7-03`)."""

    __slots__ = (
        "_s5_trust_bundle_digest",
        "_w6_trust_bundle_digest",
        "_trust_bundle_version",
        "_trust_bundle_epoch",
        "_issued_at",
        "_expires_at",
        "_max_age_seconds",
        "_revocation_snapshot_version",
        "_revocation_snapshot_seq",
        "_revocation_snapshot_observed_at",
        "_pinned_lifecycle_coordinator_pubkeys",
        "_pinned_recovery_witness_pubkeys",
        "_pinned_recovery_authorizer_pubkeys",
        "_pinned_recovery_auditor_pubkeys",
        "_revoked_w7_key_ids",
        "_revoked_w7_pubkeys",
        "_trust_root_id",
        "_trust_root_key_id",
        "_signature",
        "_unsigned_doc",
        "_bundle_digest",
    )

    def __init__(
        self,
        *,
        s5_trust_bundle_digest: str,
        w6_trust_bundle_digest: str,
        trust_bundle_version: str,
        trust_bundle_epoch: int,
        issued_at: str,
        expires_at: str,
        max_age_seconds: float,
        revocation_snapshot_version: str,
        revocation_snapshot_seq: int,
        revocation_snapshot_observed_at: str,
        pinned_lifecycle_coordinator_pubkeys: Mapping[str, Mapping[str, str]],
        pinned_recovery_witness_pubkeys: Mapping[str, Mapping[str, str]],
        pinned_recovery_authorizer_pubkeys: Mapping[str, Mapping[str, str]],
        pinned_recovery_auditor_pubkeys: Mapping[str, Mapping[str, str]],
        trust_root_id: str,
        trust_root_key_id: str,
        signature: str,
        pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
        revoked_w7_key_ids: tuple[str, ...] | list[str] | frozenset[str] = (),
        revoked_w7_pubkeys: tuple[str, ...] | list[str] | frozenset[str] = (),
        s5_trust_bundle: W5S5TrustBundle | None = None,
        w6_trust_bundle: W6TrustBundle | None = None,
        require_production_crypto: bool = False,
    ) -> None:
        s5_dig = _validate_lower_hex(s5_trust_bundle_digest, _SHA256_LOWER_RE, "s5_trust_bundle_digest")
        w6_dig = _validate_lower_hex(w6_trust_bundle_digest, _SHA256_LOWER_RE, "w6_trust_bundle_digest")
        if s5_trust_bundle is not None and s5_trust_bundle.bundle_digest != s5_dig:
            raise PermissionError("w7_s5_trust_bundle_digest_mismatch")
        if w6_trust_bundle is not None and w6_trust_bundle.bundle_digest != w6_dig:
            raise PermissionError("w7_w6_trust_bundle_digest_mismatch")

        tb_ver = _validate_nonempty_trimmed(trust_bundle_version, "trust_bundle_version")
        tb_epoch = _validate_positive_int(trust_bundle_epoch, "trust_bundle_epoch")
        iss_dt = _parse_iso_utc(issued_at, "issued_at")
        exp_dt = _parse_iso_utc(expires_at, "expires_at")
        if exp_dt <= iss_dt:
            raise ValueError("w7_trust_bundle expires_at must be > issued_at")
        max_age = _validate_finite_num(max_age_seconds, "max_age_seconds")
        if max_age < 1.0 or max_age > 86400.0 * 30:
            raise ValueError("max_age_seconds must be within [1.0, 2592000.0]")
        rev_ver = _validate_nonempty_trimmed(revocation_snapshot_version, "revocation_snapshot_version")
        rev_seq = _validate_positive_int(revocation_snapshot_seq, "revocation_snapshot_seq")
        _parse_iso_utc(revocation_snapshot_observed_at, "revocation_snapshot_observed_at")

        lc_map = _freeze_s4_role_key_map(pinned_lifecycle_coordinator_pubkeys, "pinned_lifecycle_coordinator_pubkeys")
        rw_map = _freeze_s4_role_key_map(pinned_recovery_witness_pubkeys, "pinned_recovery_witness_pubkeys")
        ra_map = _freeze_s4_role_key_map(pinned_recovery_authorizer_pubkeys, "pinned_recovery_authorizer_pubkeys")
        au_map = _freeze_s4_role_key_map(pinned_recovery_auditor_pubkeys, "pinned_recovery_auditor_pubkeys")
        root_map = _freeze_root_key_map(pinned_trust_root_pubkeys, "pinned_trust_root_pubkeys")

        rev_kids = frozenset(_validate_lower_hex(k, _SHA256_LOWER_RE, "revoked_w7_key_id") for k in revoked_w7_key_ids)
        rev_pubs = frozenset(_validate_lower_hex(p, _SHA256_LOWER_RE, "revoked_w7_pubkey") for p in revoked_w7_pubkeys)

        root_id = validate_canonical_agent_id(trust_root_id, "trust_root_id", forbid_placeholders=True)
        root_kid = _validate_lower_hex(trust_root_key_id, _SHA256_LOWER_RE, "trust_root_key_id")
        sig_hex = _validate_lower_hex(signature, _ED25519_SIG_LOWER_RE, "signature")

        if root_id not in root_map or root_kid not in root_map[root_id]:
            raise PermissionError(f"w7_trust_root_unpinned: root={root_id!r}, key_id={root_kid!r}")
        root_pub = root_map[root_id][root_kid]

        # Enforce 4-way pairwise disjointness across all W7 roles (IDs, key_ids, AND pubkeys!)
        role_maps = (
            ("lifecycle_coordinator", lc_map),
            ("recovery_witness", rw_map),
            ("recovery_authorizer", ra_map),
            ("recovery_auditor", au_map),
        )
        seen_ids: dict[str, str] = {root_id: "trust_root"}
        seen_kids: dict[str, str] = {root_kid: "trust_root"}
        seen_pubs: dict[str, str] = {root_pub.lower(): "trust_root"}
        for rname, rmap in role_maps:
            for aid, kmap in rmap.items():
                if aid in seen_ids and seen_ids[aid] != rname:
                    raise PermissionError(
                        f"w7_role_separation_violation: agent_id {aid!r} shared between {seen_ids[aid]!r} and {rname!r}"
                    )
                seen_ids[aid] = rname
                for kid, pub in kmap.items():
                    if kid in seen_kids and seen_kids[kid] != rname:
                        raise PermissionError(
                            f"w7_role_separation_violation: key_id {kid!r} shared between {seen_kids[kid]!r} and {rname!r}"
                        )
                    seen_kids[kid] = rname
                    pub_l = pub.lower()
                    if pub_l in seen_pubs and seen_pubs[pub_l] != rname:
                        raise PermissionError(
                            f"w7_role_separation_violation: pubkey shared between {seen_pubs[pub_l]!r} and {rname!r}"
                        )
                    seen_pubs[pub_l] = rname

        unsigned_doc: dict[str, Any] = {
            "contract": "factory.w7.trust-bundle",
            "contract_version": 1,
            "s5_trust_bundle_digest": s5_dig,
            "w6_trust_bundle_digest": w6_dig,
            "trust_bundle_version": tb_ver,
            "trust_bundle_epoch": tb_epoch,
            "issued_at": issued_at,
            "expires_at": expires_at,
            "max_age_seconds": float(max_age),
            "revocation_snapshot_version": rev_ver,
            "revocation_snapshot_seq": rev_seq,
            "revocation_snapshot_observed_at": revocation_snapshot_observed_at,
            "pinned_lifecycle_coordinator_pubkeys": _unfreeze_for_json(lc_map),
            "pinned_recovery_witness_pubkeys": _unfreeze_for_json(rw_map),
            "pinned_recovery_authorizer_pubkeys": _unfreeze_for_json(ra_map),
            "pinned_recovery_auditor_pubkeys": _unfreeze_for_json(au_map),
            "revoked_w7_key_ids": sorted(rev_kids),
            "revoked_w7_pubkeys": sorted(rev_pubs),
            "trust_root_id": root_id,
            "trust_root_key_id": root_kid,
        }
        if not _w7_verify_obj(
            DOMAIN_W7_TRUST_BUNDLE_V1,
            unsigned_doc,
            sig_hex,
            root_pub,
            require_production_crypto=require_production_crypto,
        ):
            raise PermissionError("w7_trust_bundle_invalid_root_signature")

        signed_doc = {**unsigned_doc, "signature_algorithm": "Ed25519", "signature": sig_hex}
        bundle_digest = jcs_sha256(signed_doc)

        object.__setattr__(self, "_s5_trust_bundle_digest", s5_dig)
        object.__setattr__(self, "_w6_trust_bundle_digest", w6_dig)
        object.__setattr__(self, "_trust_bundle_version", tb_ver)
        object.__setattr__(self, "_trust_bundle_epoch", tb_epoch)
        object.__setattr__(self, "_issued_at", issued_at)
        object.__setattr__(self, "_expires_at", expires_at)
        object.__setattr__(self, "_max_age_seconds", float(max_age))
        object.__setattr__(self, "_revocation_snapshot_version", rev_ver)
        object.__setattr__(self, "_revocation_snapshot_seq", rev_seq)
        object.__setattr__(self, "_revocation_snapshot_observed_at", revocation_snapshot_observed_at)
        object.__setattr__(self, "_pinned_lifecycle_coordinator_pubkeys", lc_map)
        object.__setattr__(self, "_pinned_recovery_witness_pubkeys", rw_map)
        object.__setattr__(self, "_pinned_recovery_authorizer_pubkeys", ra_map)
        object.__setattr__(self, "_pinned_recovery_auditor_pubkeys", au_map)
        object.__setattr__(self, "_revoked_w7_key_ids", rev_kids)
        object.__setattr__(self, "_revoked_w7_pubkeys", rev_pubs)
        object.__setattr__(self, "_trust_root_id", root_id)
        object.__setattr__(self, "_trust_root_key_id", root_kid)
        object.__setattr__(self, "_signature", sig_hex)
        object.__setattr__(self, "_unsigned_doc", _deep_freeze(unsigned_doc))
        object.__setattr__(self, "_bundle_digest", bundle_digest)

        if s5_trust_bundle is not None or w6_trust_bundle is not None:
            self.assert_cross_layer_disjointness(
                s5_trust_bundle=s5_trust_bundle,
                w6_trust_bundle=w6_trust_bundle,
            )

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("W7TrustBundle is immutable")

    @property
    def s5_trust_bundle_digest(self) -> str:
        return self._s5_trust_bundle_digest

    @property
    def w6_trust_bundle_digest(self) -> str:
        return self._w6_trust_bundle_digest

    @property
    def trust_bundle_version(self) -> str:
        return self._trust_bundle_version

    @property
    def trust_bundle_epoch(self) -> int:
        return self._trust_bundle_epoch

    @property
    def revocation_snapshot_seq(self) -> int:
        return self._revocation_snapshot_seq

    @property
    def bundle_digest(self) -> str:
        return self._bundle_digest

    @property
    def issued_at(self) -> str:
        return self._issued_at

    @property
    def expires_at(self) -> str:
        return self._expires_at

    @property
    def trust_root_id(self) -> str:
        return self._trust_root_id

    @property
    def trust_root_key_id(self) -> str:
        return self._trust_root_key_id

    def role_map(self, role: str) -> Mapping[str, Mapping[str, str]]:
        mapping = {
            "lifecycle_coordinator": self._pinned_lifecycle_coordinator_pubkeys,
            "recovery_witness": self._pinned_recovery_witness_pubkeys,
            "recovery_authorizer": self._pinned_recovery_authorizer_pubkeys,
            "recovery_auditor": self._pinned_recovery_auditor_pubkeys,
        }
        if role not in mapping:
            raise ValueError(f"unknown_w7_role: {role!r}")
        return mapping[role]

    def assert_fresh(
        self,
        *,
        now_iso: str,
        min_bundle_epoch: int = 1,
        min_revocation_seq: int = 1,
    ) -> datetime:
        now_dt = _parse_iso_utc(now_iso, "now_iso")
        iss_dt = _parse_iso_utc(self._issued_at, "issued_at")
        exp_dt = _parse_iso_utc(self._expires_at, "expires_at")
        if now_dt < iss_dt:
            raise PermissionError("w7_trust_bundle_not_yet_valid")
        if now_dt > exp_dt:
            raise PermissionError("w7_trust_bundle_expired")
        if (now_dt - iss_dt).total_seconds() > self._max_age_seconds:
            raise PermissionError("w7_trust_bundle_max_age_exceeded")
        if self._trust_bundle_epoch < min_bundle_epoch:
            raise PermissionError(
                f"w7_trust_bundle_epoch_rollback: {self._trust_bundle_epoch} < {min_bundle_epoch}"
            )
        if self._revocation_snapshot_seq < min_revocation_seq:
            raise PermissionError(
                f"w7_revocation_seq_rollback: {self._revocation_snapshot_seq} < {min_revocation_seq}"
            )
        return now_dt

    def resolve_role_pubkey(
        self,
        *,
        role: str,
        agent_id: str,
        key_id: str,
        now_iso: str,
        min_bundle_epoch: int = 1,
        min_revocation_seq: int = 1,
    ) -> str:
        self.assert_fresh(
            now_iso=now_iso,
            min_bundle_epoch=min_bundle_epoch,
            min_revocation_seq=min_revocation_seq,
        )
        rmap = self.role_map(role)
        aid = validate_canonical_agent_id(agent_id, f"{role}_id", forbid_placeholders=True)
        kid = _validate_lower_hex(key_id, _SHA256_LOWER_RE, f"{role}_key_id")
        if kid in self._revoked_w7_key_ids:
            raise PermissionError(f"w7_key_revoked: role={role!r}, key_id={kid!r}")
        if aid not in rmap or kid not in rmap[aid]:
            raise PermissionError(f"w7_role_key_unpinned: role={role!r}, agent_id={aid!r}, key_id={kid!r}")
        pub = rmap[aid][kid]
        if pub.lower() in self._revoked_w7_pubkeys:
            raise PermissionError(f"w7_pubkey_revoked: role={role!r}, agent_id={aid!r}")
        return pub

    def assert_cross_layer_disjointness(
        self,
        *,
        s5_trust_bundle: W5S5TrustBundle | None = None,
        w6_trust_bundle: W6TrustBundle | None = None,
    ) -> None:
        """Enforce zero reuse of agent_id, key_id, or Ed25519 pubkey between W7 and frozen W5/W6."""
        w7_ids: set[str] = {self._trust_root_id}
        w7_kids: set[str] = {self._trust_root_key_id}
        w7_pubs: set[str] = set()
        for role in VALID_W7_ROLES:
            for aid, kmap in self.role_map(role).items():
                w7_ids.add(str(aid))
                for kid, pub in kmap.items():
                    w7_kids.add(str(kid))
                    w7_pubs.add(str(pub).lower())

        if s5_trust_bundle is not None:
            if s5_trust_bundle.bundle_digest != self._s5_trust_bundle_digest:
                raise PermissionError("w7_s5_trust_bundle_digest_mismatch")
            s5_ids, s5_kids, s5_pubs = _collect_w5_identities_and_keys(s5_trust_bundle)
            if w7_ids & s5_ids:
                raise PermissionError(f"w7_cross_layer_key_reuse_violation: W7/W5 shared agent_ids={sorted(w7_ids & s5_ids)!r}")
            if w7_kids & s5_kids:
                raise PermissionError(f"w7_cross_layer_key_reuse_violation: W7/W5 shared key_ids={sorted(w7_kids & s5_kids)!r}")
            if w7_pubs & s5_pubs:
                raise PermissionError("w7_cross_layer_key_reuse_violation: W7/W5 shared Ed25519 pubkey")

        if w6_trust_bundle is not None:
            if w6_trust_bundle.bundle_digest != self._w6_trust_bundle_digest:
                raise PermissionError("w7_w6_trust_bundle_digest_mismatch")
            w6_ids, w6_kids, w6_pubs = _collect_w6_identities_and_keys(w6_trust_bundle)
            if w7_ids & w6_ids:
                raise PermissionError(f"w7_cross_layer_key_reuse_violation: W7/W6 shared agent_ids={sorted(w7_ids & w6_ids)!r}")
            if w7_kids & w6_kids:
                raise PermissionError(f"w7_cross_layer_key_reuse_violation: W7/W6 shared key_ids={sorted(w7_kids & w6_kids)!r}")
            if w7_pubs & w6_pubs:
                raise PermissionError("w7_cross_layer_key_reuse_violation: W7/W6 shared Ed25519 pubkey")


def create_signed_w7_trust_bundle(
    *,
    s5_trust_bundle: W5S5TrustBundle,
    w6_trust_bundle: W6TrustBundle,
    trust_bundle_version: str,
    trust_bundle_epoch: int,
    issued_at: str,
    expires_at: str,
    max_age_seconds: float,
    revocation_snapshot_version: str,
    revocation_snapshot_seq: int,
    revocation_snapshot_observed_at: str,
    pinned_lifecycle_coordinator_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_recovery_witness_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_recovery_authorizer_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_recovery_auditor_pubkeys: Mapping[str, Mapping[str, str]],
    trust_root_id: str,
    trust_root_private_key_seed_hex: str,
    revoked_w7_key_ids: tuple[str, ...] | list[str] | frozenset[str] = (),
    revoked_w7_pubkeys: tuple[str, ...] | list[str] | frozenset[str] = (),
    require_production_crypto: bool = False,
) -> tuple[W7TrustBundle, Mapping[str, Mapping[str, str]]]:
    """Sign and return an immutable `(W7TrustBundle, pinned_w7_trust_root_pubkeys)` pair."""
    root_pub = _ed25519_public_key_from_seed(bytes.fromhex(trust_root_private_key_seed_hex)).hex()
    root_kid = derive_key_id(root_pub)
    pinned_roots = _freeze_root_key_map({trust_root_id: {root_kid: root_pub}}, "pinned_w7_trust_root_pubkeys")

    lc_map = _freeze_s4_role_key_map(pinned_lifecycle_coordinator_pubkeys, "pinned_lifecycle_coordinator_pubkeys")
    rw_map = _freeze_s4_role_key_map(pinned_recovery_witness_pubkeys, "pinned_recovery_witness_pubkeys")
    ra_map = _freeze_s4_role_key_map(pinned_recovery_authorizer_pubkeys, "pinned_recovery_authorizer_pubkeys")
    au_map = _freeze_s4_role_key_map(pinned_recovery_auditor_pubkeys, "pinned_recovery_auditor_pubkeys")
    rev_kids = sorted(_validate_lower_hex(k, _SHA256_LOWER_RE, "revoked_w7_key_id") for k in revoked_w7_key_ids)
    rev_pubs = sorted(_validate_lower_hex(p, _SHA256_LOWER_RE, "revoked_w7_pubkey") for p in revoked_w7_pubkeys)

    unsigned_doc: dict[str, Any] = {
        "contract": "factory.w7.trust-bundle",
        "contract_version": 1,
        "s5_trust_bundle_digest": s5_trust_bundle.bundle_digest,
        "w6_trust_bundle_digest": w6_trust_bundle.bundle_digest,
        "trust_bundle_version": trust_bundle_version.strip(),
        "trust_bundle_epoch": int(trust_bundle_epoch),
        "issued_at": issued_at,
        "expires_at": expires_at,
        "max_age_seconds": float(max_age_seconds),
        "revocation_snapshot_version": revocation_snapshot_version.strip(),
        "revocation_snapshot_seq": int(revocation_snapshot_seq),
        "revocation_snapshot_observed_at": revocation_snapshot_observed_at,
        "pinned_lifecycle_coordinator_pubkeys": _unfreeze_for_json(lc_map),
        "pinned_recovery_witness_pubkeys": _unfreeze_for_json(rw_map),
        "pinned_recovery_authorizer_pubkeys": _unfreeze_for_json(ra_map),
        "pinned_recovery_auditor_pubkeys": _unfreeze_for_json(au_map),
        "revoked_w7_key_ids": rev_kids,
        "revoked_w7_pubkeys": rev_pubs,
        "trust_root_id": trust_root_id,
        "trust_root_key_id": root_kid,
    }
    sig_hex = _w7_sign_obj(
        DOMAIN_W7_TRUST_BUNDLE_V1,
        unsigned_doc,
        trust_root_private_key_seed_hex,
        require_production_crypto=require_production_crypto,
    )
    tb = W7TrustBundle(
        s5_trust_bundle_digest=s5_trust_bundle.bundle_digest,
        w6_trust_bundle_digest=w6_trust_bundle.bundle_digest,
        trust_bundle_version=trust_bundle_version,
        trust_bundle_epoch=trust_bundle_epoch,
        issued_at=issued_at,
        expires_at=expires_at,
        max_age_seconds=max_age_seconds,
        revocation_snapshot_version=revocation_snapshot_version,
        revocation_snapshot_seq=revocation_snapshot_seq,
        revocation_snapshot_observed_at=revocation_snapshot_observed_at,
        pinned_lifecycle_coordinator_pubkeys=lc_map,
        pinned_recovery_witness_pubkeys=rw_map,
        pinned_recovery_authorizer_pubkeys=ra_map,
        pinned_recovery_auditor_pubkeys=au_map,
        trust_root_id=trust_root_id,
        trust_root_key_id=root_kid,
        signature=sig_hex,
        pinned_trust_root_pubkeys=pinned_roots,
        revoked_w7_key_ids=rev_kids,
        revoked_w7_pubkeys=rev_pubs,
        s5_trust_bundle=s5_trust_bundle,
        w6_trust_bundle=w6_trust_bundle,
        require_production_crypto=require_production_crypto,
    )
    return tb, pinned_roots


def assert_disjoint_w7_roles(
    *,
    role_assignments: Mapping[str, tuple[str, str]],
    trust_bundle: W7TrustBundle,
    now_iso: str,
    min_bundle_epoch: int = 1,
    min_revocation_seq: int = 1,
) -> None:
    """Assert every supplied W7 role resolves to a distinct, non-revoked (agent_id, key_id, pubkey)."""
    seen_ids: dict[str, str] = {}
    seen_kids: dict[str, str] = {}
    seen_pubs: dict[str, str] = {}
    for role, pair in role_assignments.items():
        if role not in VALID_W7_ROLES:
            raise ValueError(f"unknown_w7_role: {role!r}")
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise ValueError(f"role_assignments[{role!r}] must be (agent_id, key_id)")
        aid, kid = pair
        pub = trust_bundle.resolve_role_pubkey(
            role=role,
            agent_id=aid,
            key_id=kid,
            now_iso=now_iso,
            min_bundle_epoch=min_bundle_epoch,
            min_revocation_seq=min_revocation_seq,
        )
        if aid in seen_ids:
            raise PermissionError(f"w7_role_separation_violation: agent_id {aid!r} reused by {seen_ids[aid]!r} and {role!r}")
        if kid in seen_kids:
            raise PermissionError(f"w7_role_separation_violation: key_id {kid!r} reused by {seen_kids[kid]!r} and {role!r}")
        pub_l = pub.lower()
        if pub_l in seen_pubs:
            raise PermissionError(f"w7_role_separation_violation: pubkey reused by {seen_pubs[pub_l]!r} and {role!r}")
        seen_ids[aid] = role
        seen_kids[kid] = role
        seen_pubs[pub_l] = role


# ---------------------------------------------------------------------------
# Cross-Layer Lineage Envelope & Audit Verdict Signing/Verification (`W7-04`)
# ---------------------------------------------------------------------------


def sign_cross_layer_lineage_envelope(
    *,
    coordination_id: str,
    project_id: str,
    task_id: str,
    lifecycle_state: str,
    task_ledger_head_hash: str,
    task_ledger_sequence: int,
    layer_bindings: Mapping[str, str | None],
    updated_at: str,
    coordinator_id: str,
    coordinator_private_key_seed_hex: str,
    evidence_mode: str = "v1",
    common_identity_schema_version: str = W7_COMMON_IDENTITY_SCHEMA_VERSION,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Build and Ed25519-sign a `factory.w7.cross-layer-lineage-envelope` v1 contract."""
    coord_pub = _ed25519_public_key_from_seed(bytes.fromhex(coordinator_private_key_seed_hex)).hex()
    coord_kid = derive_key_id(coord_pub)
    bindings = {k: layer_bindings.get(k) for k in CANONICAL_W7_LAYER_BINDING_KEYS}
    unsigned_body: dict[str, Any] = {
        "contract": "factory.w7.cross-layer-lineage-envelope",
        "contract_version": 1,
        "common_identity_schema_version": common_identity_schema_version,
        "coordination_id": coordination_id,
        "project_id": project_id,
        "task_id": task_id,
        "lifecycle_state": lifecycle_state,
        "evidence_mode": evidence_mode,
        "task_ledger_head_hash": task_ledger_head_hash,
        "task_ledger_sequence": task_ledger_sequence,
        "layer_bindings": bindings,
        "updated_at": updated_at,
        "coordinator_id": coordinator_id,
        "coordinator_key_id": coord_kid,
    }
    lineage_digest = jcs_sha256(unsigned_body)
    sig_hex = _w7_sign_obj(
        DOMAIN_W7_LINEAGE_ENVELOPE_V1,
        {"lineage_digest": lineage_digest},
        coordinator_private_key_seed_hex,
        require_production_crypto=require_production_crypto,
    )
    envelope = {**unsigned_body, "lineage_digest": lineage_digest, "signature": sig_hex}
    validate_w7a_contract("cross_layer_lineage_envelope", envelope)
    return envelope


def verify_cross_layer_lineage_envelope(
    envelope: Mapping[str, Any],
    *,
    trust_bundle: W7TrustBundle,
    now_iso: str,
    expected_project_id: str | None = None,
    min_bundle_epoch: int = 1,
    min_revocation_seq: int = 1,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Validate schema, JCS digest, project isolation, and pinned Ed25519 signature of a lineage envelope."""
    validate_w7a_contract("cross_layer_lineage_envelope", envelope)
    plain = _unfreeze_for_json(envelope)
    if expected_project_id is not None and plain["project_id"] != expected_project_id:
        raise PermissionError(
            f"w7_cross_project_violation: envelope project_id {plain['project_id']!r} != {expected_project_id!r}"
        )
    unsigned_body = {k: v for k, v in plain.items() if k not in {"lineage_digest", "signature"}}
    recomputed = jcs_sha256(unsigned_body)
    if recomputed != plain["lineage_digest"]:
        raise PermissionError(
            f"w7_lineage_digest_mismatch: recomputed {recomputed!r} != claimed {plain['lineage_digest']!r}"
        )
    pub = trust_bundle.resolve_role_pubkey(
        role="lifecycle_coordinator",
        agent_id=plain["coordinator_id"],
        key_id=plain["coordinator_key_id"],
        now_iso=now_iso,
        min_bundle_epoch=min_bundle_epoch,
        min_revocation_seq=min_revocation_seq,
    )
    if not _w7_verify_obj(
        DOMAIN_W7_LINEAGE_ENVELOPE_V1,
        {"lineage_digest": plain["lineage_digest"]},
        plain["signature"],
        pub,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError("w7_lineage_invalid_signature")
    return plain


def sign_cross_layer_audit_verdict(
    *,
    audit_verdict_id: str,
    coordination_id: str,
    project_id: str,
    task_id: str,
    lineage_digest: str,
    recovery_receipt_digest: str | None,
    checks: Mapping[str, bool],
    verdict: str,
    findings: tuple[str, ...] | list[str],
    audited_at: str,
    auditor_id: str,
    auditor_private_key_seed_hex: str,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Build and Ed25519-sign a `factory.w7.cross-layer-audit-verdict` v1 contract."""
    aud_pub = _ed25519_public_key_from_seed(bytes.fromhex(auditor_private_key_seed_hex)).hex()
    aud_kid = derive_key_id(aud_pub)
    chk_obj = {k: checks[k] for k in CANONICAL_W7_AUDIT_CHECKS}
    unsigned_body: dict[str, Any] = {
        "contract": "factory.w7.cross-layer-audit-verdict",
        "contract_version": 1,
        "audit_verdict_id": audit_verdict_id,
        "coordination_id": coordination_id,
        "project_id": project_id,
        "task_id": task_id,
        "lineage_digest": lineage_digest,
        "recovery_receipt_digest": recovery_receipt_digest,
        "checks": chk_obj,
        "verdict": verdict,
        "findings": list(findings),
        "audited_at": audited_at,
        "auditor_id": auditor_id,
        "auditor_key_id": aud_kid,
    }
    verdict_digest = jcs_sha256(unsigned_body)
    sig_hex = _w7_sign_obj(
        DOMAIN_W7_AUDIT_VERDICT_V1,
        {"verdict_digest": verdict_digest},
        auditor_private_key_seed_hex,
        require_production_crypto=require_production_crypto,
    )
    doc = {**unsigned_body, "verdict_digest": verdict_digest, "signature": sig_hex}
    validate_w7a_contract("cross_layer_audit_verdict", doc)
    return doc


def verify_cross_layer_audit_verdict(
    verdict_doc: Mapping[str, Any],
    *,
    trust_bundle: W7TrustBundle,
    now_iso: str,
    expected_project_id: str | None = None,
    min_bundle_epoch: int = 1,
    min_revocation_seq: int = 1,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Validate schema, JCS digest, project isolation, and pinned `recovery_auditor` Ed25519 signature."""
    validate_w7a_contract("cross_layer_audit_verdict", verdict_doc)
    plain = _unfreeze_for_json(verdict_doc)
    if expected_project_id is not None and plain["project_id"] != expected_project_id:
        raise PermissionError(
            f"w7_cross_project_violation: audit verdict project_id {plain['project_id']!r} != {expected_project_id!r}"
        )
    unsigned_body = {k: v for k, v in plain.items() if k not in {"verdict_digest", "signature"}}
    recomputed = jcs_sha256(unsigned_body)
    if recomputed != plain["verdict_digest"]:
        raise PermissionError(
            f"w7_audit_verdict_digest_mismatch: recomputed {recomputed!r} != claimed {plain['verdict_digest']!r}"
        )
    pub = trust_bundle.resolve_role_pubkey(
        role="recovery_auditor",
        agent_id=plain["auditor_id"],
        key_id=plain["auditor_key_id"],
        now_iso=now_iso,
        min_bundle_epoch=min_bundle_epoch,
        min_revocation_seq=min_revocation_seq,
    )
    if not _w7_verify_obj(
        DOMAIN_W7_AUDIT_VERDICT_V1,
        {"verdict_digest": plain["verdict_digest"]},
        plain["signature"],
        pub,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError("w7_audit_verdict_invalid_signature")
    return plain


def _sign_w5_s3_ledger_binding(
    *,
    coordination_id: str,
    project_id: str,
    task_id: str,
    execution_id: str,
    authorization_id: str,
    l04a_lineage_digest: str,
    canonical_path: str,
    file_identity: list[Any],
    bound_at: str,
    coordinator_id: str,
    coordinator_private_key_seed_hex: str,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Build and Ed25519-sign a `DOMAIN_W7_LEDGER_BINDING_V1` attestation binding L04a to an authoritative W5-S3 ledger."""
    coord_pub = _ed25519_public_key_from_seed(bytes.fromhex(coordinator_private_key_seed_hex)).hex()
    coord_kid = derive_key_id(coord_pub)
    unsigned_binding = {
        "coordination_id": coordination_id,
        "project_id": project_id,
        "task_id": task_id,
        "execution_id": execution_id,
        "authorization_id": authorization_id,
        "l04a_lineage_digest": l04a_lineage_digest,
        "canonical_path": canonical_path,
        "file_identity": list(file_identity),
        "bound_at": bound_at,
        "coordinator_id": coordinator_id,
        "coordinator_key_id": coord_kid,
    }
    binding_digest = jcs_sha256(unsigned_binding)
    sig_hex = _w7_sign_obj(
        DOMAIN_W7_LEDGER_BINDING_V1,
        {"binding_digest": binding_digest},
        coordinator_private_key_seed_hex,
        require_production_crypto=require_production_crypto,
    )
    return {**unsigned_binding, "binding_digest": binding_digest, "signature": sig_hex}


def _verify_w5_s3_ledger_binding_structure(
    binding: Mapping[str, Any],
    *,
    expected_project_id: str,
    expected_coordination_id: str,
    expected_l04a_lineage_digest: str,
) -> dict[str, Any]:
    """Verify structural schema, L04a lineage linkage, and canonical JCS digest of a ledger binding (no Ed25519 check)."""
    plain = _unfreeze_for_json(binding)
    req_keys = {
        "coordination_id",
        "project_id",
        "task_id",
        "execution_id",
        "authorization_id",
        "l04a_lineage_digest",
        "canonical_path",
        "file_identity",
        "bound_at",
        "coordinator_id",
        "coordinator_key_id",
        "binding_digest",
        "signature",
    }
    if not isinstance(plain, dict) or set(plain.keys()) != req_keys:
        raise PermissionError("w7_ledger_binding_invalid_schema")
    if plain["project_id"] != expected_project_id or plain["coordination_id"] != expected_coordination_id:
        raise PermissionError("w7_ledger_binding_lineage_mismatch")
    if plain["l04a_lineage_digest"] != expected_l04a_lineage_digest:
        raise PermissionError("w7_ledger_binding_l04a_digest_mismatch")
    unsigned_binding = {k: v for k, v in plain.items() if k not in {"binding_digest", "signature"}}
    if jcs_sha256(unsigned_binding) != plain["binding_digest"]:
        raise PermissionError("w7_ledger_binding_digest_mismatch")
    return plain


def _verify_w5_s3_ledger_binding(
    binding: Mapping[str, Any],
    *,
    expected_project_id: str,
    expected_coordination_id: str,
    expected_l04a_lineage_digest: str,
    trust_bundle: W7TrustBundle,
    now_iso: str | None = None,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Verify canonical JCS digest, L04a lineage linkage, and MANDATORY pinned coordinator Ed25519 signature (R6-01)."""
    if not isinstance(trust_bundle, W7TrustBundle):
        raise PermissionError("w7_ledger_binding_trust_bundle_required")
    plain = _verify_w5_s3_ledger_binding_structure(
        binding,
        expected_project_id=expected_project_id,
        expected_coordination_id=expected_coordination_id,
        expected_l04a_lineage_digest=expected_l04a_lineage_digest,
    )
    pub = trust_bundle.resolve_role_pubkey(
        role="lifecycle_coordinator",
        agent_id=str(plain["coordinator_id"]),
        key_id=str(plain["coordinator_key_id"]),
        now_iso=now_iso or str(plain["bound_at"]),
    )
    if not _w7_verify_obj(
        DOMAIN_W7_LEDGER_BINDING_V1,
        {"binding_digest": plain["binding_digest"]},
        str(plain["signature"]),
        pub,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError("w7_ledger_binding_invalid_signature")
    return plain


def _assert_authentic_w5_s3_ledger_instance(w5_s3_ledger: Any) -> Path:
    """Reject proxy/subclass/monkey-patched objects masquerading as frozen `ExecutionLedgerStore` (R5-01)."""
    if type(w5_s3_ledger) is not ExecutionLedgerStore:
        raise PermissionError(
            f"w7_invalid_w5_s3_ledger_type: expected exact ExecutionLedgerStore, got {type(w5_s3_ledger).__name__!r}"
        )
    inst_dict = getattr(w5_s3_ledger, "__dict__", {})
    for forbidden_override in ("get_grant_state", "is_experiment_locked", "reserve_authorization_and_lock", "transition_grant_state"):
        if forbidden_override in inst_dict:
            raise PermissionError(
                f"w7_tampered_w5_s3_ledger_instance: monkey-patched attribute {forbidden_override!r} rejected"
            )
    s3_path = Path(w5_s3_ledger.db_path)
    if not s3_path.exists() or not s3_path.is_file():
        raise PermissionError(f"w7_w5_s3_ledger_not_found: {s3_path}")
    if _is_reparse_or_symlink(s3_path):
        raise PermissionError(f"w7_symlink_or_reparse_rejected: {s3_path}")
    _verify_parent_chain_no_symlinks(s3_path.parent)
    return s3_path


def _expected_upkb_migration_checksums() -> dict[str, str]:
    """Compute exact SHA-256 checksums of frozen `UPKB/SQL/migrations/0001..0006` matching `UPKB/SQL/migrate.py` (R5-03)."""
    mig_dir = Path(__file__).resolve().parents[1] / "UPKB" / "SQL" / "migrations"
    versions = (
        "0001_initial_core",
        "0002_legacy_record_archive",
        "0003_project_repository_links",
        "0004_legacy_records_append_only",
        "0005_access_audit_log",
        "0006_world_intelligence_tables",
    )
    out: dict[str, str] = {}
    for ver in versions:
        sql_path = mig_dir / f"{ver}.sql"
        if not sql_path.exists() or not sql_path.is_file():
            raise PermissionError(f"w7_missing_frozen_upkb_migration_file: {sql_path}")
        out[ver] = hashlib.sha256(sql_path.read_bytes()).hexdigest()
    return out


# ---------------------------------------------------------------------------
# Cross-Platform Multiprocess Coordination Lock (Live-PID Safe, Dead-PID CAS)
# ---------------------------------------------------------------------------


def _is_reparse_or_symlink(path: Path) -> bool:
    if path.is_symlink():
        return True
    if _IS_WINDOWS and _kernel32 is not None and path.exists():
        attrs = int(_kernel32.GetFileAttributesW(str(path)))
        if attrs != _WIN_INVALID_FILE_ATTRIBUTES and (attrs & _WIN_FILE_ATTRIBUTE_REPARSE_POINT) != 0:
            return True
    return False


def _is_pid_alive(pid: int) -> bool:
    """Conservatively check whether `pid` is alive; permission-denied is treated as ALIVE."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if _IS_WINDOWS and _kernel32 is not None:
        handle = _kernel32.OpenProcess(_WIN_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            err = ctypes.get_last_error()
            if err == _WIN_ERROR_ACCESS_DENIED:
                return True
            return False
        try:
            exit_code = ctypes.c_ulong(0)
            if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return True
            return int(exit_code.value) == _WIN_STILL_ACTIVE
        finally:
            _kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
        return True


_WIN_LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
_WIN_LOCKFILE_EXCLUSIVE_LOCK = 0x00000002
_WIN_LOCK_SENTINEL_OFFSET = 0x40000000


class _WIN_OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", ctypes.c_ulong),
        ("OffsetHigh", ctypes.c_ulong),
        ("hEvent", ctypes.c_void_p),
    ]


if _IS_WINDOWS and _kernel32 is not None:
    _kernel32.LockFileEx.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.POINTER(_WIN_OVERLAPPED),
    ]
    _kernel32.LockFileEx.restype = ctypes.c_int
    _kernel32.UnlockFileEx.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.POINTER(_WIN_OVERLAPPED),
    ]
    _kernel32.UnlockFileEx.restype = ctypes.c_int


def _kernel_lock_fd(fd: int, *, blocking: bool) -> bool:
    """Acquire an OS-kernel exclusive lock on `fd` (auto-released by kernel on crash/SIGKILL)."""
    if _IS_WINDOWS and _kernel32 is not None and _msvcrt is not None:
        handle = _msvcrt.get_osfhandle(fd)
        ov = _WIN_OVERLAPPED()
        ov.Offset = _WIN_LOCK_SENTINEL_OFFSET
        ov.OffsetHigh = 0
        flags = _WIN_LOCKFILE_EXCLUSIVE_LOCK | (0 if blocking else _WIN_LOCKFILE_FAIL_IMMEDIATELY)
        ok = bool(_kernel32.LockFileEx(ctypes.c_void_p(handle), flags, 0, 1, 0, ctypes.byref(ov)))
        return ok
    assert _fcntl is not None
    op = _fcntl.LOCK_EX if blocking else (_fcntl.LOCK_EX | _fcntl.LOCK_NB)
    try:
        _fcntl.flock(fd, op)
        return True
    except BlockingIOError:
        return False
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
            return False
        raise


def _kernel_unlock_fd(fd: int) -> None:
    """Release an OS-kernel exclusive lock on `fd`."""
    if _IS_WINDOWS and _kernel32 is not None and _msvcrt is not None:
        handle = _msvcrt.get_osfhandle(fd)
        ov = _WIN_OVERLAPPED()
        ov.Offset = _WIN_LOCK_SENTINEL_OFFSET
        ov.OffsetHigh = 0
        _kernel32.UnlockFileEx(ctypes.c_void_p(handle), 0, 1, 0, ctypes.byref(ov))
        return
    assert _fcntl is not None
    try:
        _fcntl.flock(fd, _fcntl.LOCK_UN)
    except OSError:
        pass


class W7CoordinationLock:
    """Linearizable exclusive cross-process lock with live-PID & kernel-handle protection (`W7-06`).

    Every acquire, stale-lock check/in-place takeover, and release executes inside a persistent
    kernel-locked sibling gate (`<lock>.gate`), eliminating any rename/unlink race between
    concurrent processes attempting to recover a dead-PID lock. In addition, the live owner holds
    an OS-kernel exclusive lock (`flock` / `LockFileEx`) on an open fd of `<lock>` itself, so
    neither TTL expiry nor PID reuse can steal a live process's lock.
    """

    def __init__(
        self,
        lock_path: Path,
        *,
        timeout_s: float = 10.0,
        poll_interval_s: float = 0.02,
        stale_lock_min_age_s: float = 0.0,
    ) -> None:
        self._lock_path = Path(lock_path)
        self._gate_path = self._lock_path.with_name(f"{self._lock_path.name}.gate")
        self._timeout_s = float(timeout_s)
        self._poll_interval_s = float(poll_interval_s)
        self._stale_lock_min_age_s = float(stale_lock_min_age_s)
        self._owner_token = secrets.token_hex(16)
        self._held = False
        self._lock_fd: int | None = None

    @property
    def owner_token(self) -> str:
        return self._owner_token

    def _open_and_lock_gate(self) -> int:
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        _verify_parent_chain_no_symlinks(self._lock_path.parent)
        if _is_reparse_or_symlink(self._gate_path):
            raise PermissionError(f"w7_symlink_or_reparse_rejected: {self._gate_path}")
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        gate_fd = os.open(str(self._gate_path), flags, 0o600)
        try:
            _kernel_lock_fd(gate_fd, blocking=True)
        except Exception:
            os.close(gate_fd)
            raise
        return gate_fd

    def _close_gate(self, gate_fd: int) -> None:
        try:
            _kernel_unlock_fd(gate_fd)
        finally:
            os.close(gate_fd)

    @staticmethod
    def _read_meta_from_fd(fd: int) -> dict[str, Any] | None:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            chunks: list[bytes] = []
            while True:
                buf = os.read(fd, 4096)
                if not buf:
                    break
                chunks.append(buf)
            parsed = json.loads(b"".join(chunks).decode("utf-8"))
            return parsed if isinstance(parsed, dict) else None
        except (OSError, ValueError):
            return None

    def _write_owner_meta_to_fd(self, fd: int) -> None:
        payload = json.dumps(
            {
                "pid": os.getpid(),
                "owner_token": self._owner_token,
                "created_epoch": time.time(),
            },
            sort_keys=True,
        ).encode("utf-8")
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        os.write(fd, payload)
        os.fsync(fd)

    def _read_lock_meta(self) -> dict[str, Any] | None:
        try:
            if _is_reparse_or_symlink(self._lock_path):
                raise PermissionError(f"w7_symlink_or_reparse_rejected: {self._lock_path}")
            raw = self._lock_path.read_text(encoding="utf-8")
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            return None

    def _try_acquire_under_gate(self) -> bool:
        """Linearizable single-step create OR dead-PID in-place takeover while holding `self._gate_path`."""
        _verify_parent_chain_no_symlinks(self._lock_path.parent)
        if _is_reparse_or_symlink(self._lock_path):
            raise PermissionError(f"w7_symlink_or_reparse_rejected: {self._lock_path}")

        # Path 1: Fast atomic creation when lock file does not exist
        create_flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(str(self._lock_path), create_flags, 0o600)
        except FileExistsError:
            fd = -1

        if fd >= 0:
            try:
                if not _kernel_lock_fd(fd, blocking=False):
                    raise OSError("newly created lock fd could not be kernel-locked")
                self._write_owner_meta_to_fd(fd)
                self._lock_fd = fd
                self._held = True
                return True
            except Exception:
                os.close(fd)
                raise

        # Path 2: Lock file exists — inspect & attempt strictly linearizable dead-PID in-place takeover
        open_flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(str(self._lock_path), open_flags)
        except FileNotFoundError:
            return False

        try:
            # First check kernel lock: if ANY live OS process still holds the open fd lock, NEVER touch!
            if not _kernel_lock_fd(fd, blocking=False):
                os.close(fd)
                return False

            meta = self._read_meta_from_fd(fd)
            if meta is None:
                _kernel_unlock_fd(fd)
                os.close(fd)
                return False
            owner_pid = meta.get("pid")
            owner_token = meta.get("owner_token")
            created_epoch = meta.get("created_epoch")
            if not isinstance(owner_pid, int) or owner_pid <= 0 or not isinstance(owner_token, str) or not owner_token:
                _kernel_unlock_fd(fd)
                os.close(fd)
                return False
            # HARD RULE: A live PID NEVER loses its lock solely due to TTL expiration!
            if _is_pid_alive(owner_pid):
                _kernel_unlock_fd(fd)
                os.close(fd)
                return False
            if isinstance(created_epoch, (int, float)) and (time.time() - float(created_epoch)) < self._stale_lock_min_age_s:
                _kernel_unlock_fd(fd)
                os.close(fd)
                return False

            # Linearized in-place takeover: we hold BOTH the gate lock AND the kernel lock on `fd`,
            # so NO concurrent process can read/modify/unlink `self._lock_path`!
            self._write_owner_meta_to_fd(fd)
            self._lock_fd = fd
            self._held = True
            return True
        except Exception:
            try:
                _kernel_unlock_fd(fd)
            finally:
                os.close(fd)
            raise

    def acquire(self) -> None:
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self._timeout_s
        while True:
            gate_fd = self._open_and_lock_gate()
            try:
                if self._try_acquire_under_gate():
                    return
            finally:
                self._close_gate(gate_fd)
            if time.monotonic() >= deadline:
                meta = self._read_lock_meta()
                raise TimeoutError(f"w7_coordination_lock_timeout: lock held by {meta!r}")
            time.sleep(self._poll_interval_s)

    def release(self) -> None:
        if not self._held:
            return
        gate_fd = self._open_and_lock_gate()
        try:
            should_unlink = False
            if self._lock_fd is not None:
                meta = self._read_meta_from_fd(self._lock_fd)
                should_unlink = meta is not None and meta.get("owner_token") == self._owner_token
                try:
                    _kernel_unlock_fd(self._lock_fd)
                finally:
                    os.close(self._lock_fd)
                    self._lock_fd = None
            if should_unlink:
                self._lock_path.unlink(missing_ok=True)
        finally:
            self._held = False
            self._close_gate(gate_fd)

    def __enter__(self) -> "W7CoordinationLock":
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()


# ---------------------------------------------------------------------------
# Isolated Non-Authoritative W7CoordinationStore (`W7-02`, `W7-06`)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class W7IntegrityReport:
    """Honest local integrity report for `W7CoordinationStore`."""

    ok: bool
    project_id: str | None
    verified_events_count: int
    verified_lineages_count: int
    verified_staged_receipts_count: int
    verified_audit_verdicts_count: int
    chain_tip_hash: str
    signature_reverification_performed: bool
    full_store_rollback_protected: bool
    external_anti_rollback: bool
    trust_tier: str
    durability_scope: str
    failure_reason: str | None = None
    verified_witness_bundles_count: int = 0
    verified_consumed_authorizations_count: int = 0
    verified_recovery_receipts_count: int = 0


_GOVERNOR_CAPABILITY_SECRET: bytes = secrets.token_bytes(32)
_GOVERNOR_CAPABILITY_ISSUED: bool = False


class _W7RecoveryGovernorCapability:
    """Unexported runtime capability token restricting W7-B recovery persistence strictly to `W7RecoveryGovernor`."""

    __slots__ = ("_secret",)

    def __init__(self, secret: bytes) -> None:
        object.__setattr__(self, "_secret", secret)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("_W7RecoveryGovernorCapability is immutable")


def _bind_w7_recovery_governor_capability(governor_cls: type) -> _W7RecoveryGovernorCapability:
    """Single-shot capability binding strictly verifying exact class identity against loaded `W7RecoveryGovernor` (R2-01)."""
    global _GOVERNOR_CAPABILITY_ISSUED
    if _GOVERNOR_CAPABILITY_ISSUED:
        raise PermissionError("w7_recovery_transition_requires_w7_b_governor: capability already bound")
    gov_mod = sys.modules.get("scientific_center.w7_recovery_governor")
    real_cls = getattr(gov_mod, "W7RecoveryGovernor", None) if gov_mod is not None else None
    if (
        real_cls is None
        or type(governor_cls) is not type
        or governor_cls is not real_cls
        or governor_cls.__module__ != "scientific_center.w7_recovery_governor"
        or governor_cls.__qualname__ != "W7RecoveryGovernor"
    ):
        raise PermissionError("w7_recovery_transition_requires_w7_b_governor: unauthorized or spoofed capability caller")
    _GOVERNOR_CAPABILITY_ISSUED = True
    return _W7RecoveryGovernorCapability(_GOVERNOR_CAPABILITY_SECRET)


def _assert_governor_capability(capability: Any) -> None:
    if (
        not isinstance(capability, _W7RecoveryGovernorCapability)
        or not secrets.compare_digest(capability._secret, _GOVERNOR_CAPABILITY_SECRET)
    ):
        raise PermissionError("w7_recovery_transition_requires_w7_b_governor: invalid or missing governor capability")


def _verify_w7b_witness_bundle_crypto(
    bundle: Mapping[str, Any],
    *,
    trust_bundle: W7TrustBundle | None,
    now_iso: str,
    expected_project_id: str,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    plain = _unfreeze_for_json(bundle)
    if not isinstance(plain, dict) or plain.get("contract") != "factory.w7.recovery-witness-bundle" or plain.get("contract_version") != 1:
        raise PermissionError("w7_witness_bundle_invalid_contract")
    if plain.get("project_id") != expected_project_id:
        raise PermissionError("w7_witness_bundle_cross_project_mismatch")
    unsigned = {k: v for k, v in plain.items() if k not in {"witness_bundle_digest", "signature"}}
    if jcs_sha256(unsigned) != plain.get("witness_bundle_digest"):
        raise PermissionError("w7_witness_bundle_digest_mismatch")
    if trust_bundle is not None:
        pub = trust_bundle.resolve_role_pubkey(
            role="recovery_witness",
            agent_id=str(plain["witness_id"]),
            key_id=str(plain["witness_key_id"]),
            now_iso=now_iso,
        )
        if not _w7_verify_obj(
            DOMAIN_W7_RECOVERY_WITNESS_V1,
            {"witness_bundle_digest": plain["witness_bundle_digest"]},
            str(plain["signature"]),
            pub,
            require_production_crypto=require_production_crypto,
        ):
            raise PermissionError("w7_witness_bundle_invalid_signature")
    return plain


def _verify_w7b_reentry_auth_crypto(
    auth: Mapping[str, Any],
    *,
    trust_bundle: W7TrustBundle | None,
    now_iso: str,
    expected_project_id: str,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    plain = _unfreeze_for_json(auth)
    if not isinstance(plain, dict) or plain.get("contract") != "factory.w7.recovery-reentry-authorization" or plain.get("contract_version") != 1:
        raise PermissionError("w7_reentry_auth_invalid_contract")
    if plain.get("project_id") != expected_project_id:
        raise PermissionError("w7_reentry_auth_cross_project_mismatch")
    unsigned = {k: v for k, v in plain.items() if k not in {"authorization_digest", "signature"}}
    if jcs_sha256(unsigned) != plain.get("authorization_digest"):
        raise PermissionError("w7_reentry_auth_digest_mismatch")
    if trust_bundle is not None:
        pub = trust_bundle.resolve_role_pubkey(
            role="recovery_authorizer",
            agent_id=str(plain["authorizer_id"]),
            key_id=str(plain["authorizer_key_id"]),
            now_iso=now_iso,
        )
        if not _w7_verify_obj(
            DOMAIN_W7_REENTRY_AUTH_V1,
            {"authorization_digest": plain["authorization_digest"]},
            str(plain["signature"]),
            pub,
            require_production_crypto=require_production_crypto,
        ):
            raise PermissionError("w7_reentry_auth_invalid_signature")
    return plain


def _verify_w7b_recovery_receipt_crypto(
    receipt: Mapping[str, Any],
    *,
    trust_bundle: W7TrustBundle | None,
    now_iso: str,
    expected_project_id: str,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    plain = _unfreeze_for_json(receipt)
    if not isinstance(plain, dict) or plain.get("contract") != "factory.w7.recovery-receipt" or plain.get("contract_version") != 1:
        raise PermissionError("w7_recovery_receipt_invalid_contract")
    if plain.get("project_id") != expected_project_id:
        raise PermissionError("w7_recovery_receipt_cross_project_mismatch")
    if plain.get("full_store_rollback_protected") is not False or plain.get("external_anti_rollback") is not False:
        raise PermissionError("w7_recovery_receipt_dishonest_rollback_flags")
    if plain.get("trust_tier") != "ci_same_host_supervisor":
        raise PermissionError("w7_recovery_receipt_invalid_trust_tier")
    unsigned = {k: v for k, v in plain.items() if k not in {"receipt_digest", "signature"}}
    if jcs_sha256(unsigned) != plain.get("receipt_digest"):
        raise PermissionError("w7_recovery_receipt_digest_mismatch")
    if trust_bundle is not None:
        pub = trust_bundle.resolve_role_pubkey(
            role="lifecycle_coordinator",
            agent_id=str(plain["coordinator_id"]),
            key_id=str(plain["coordinator_key_id"]),
            now_iso=now_iso,
        )
        if not _w7_verify_obj(
            DOMAIN_W7_RECOVERY_RECEIPT_V1,
            {"receipt_digest": plain["receipt_digest"]},
            str(plain["signature"]),
            pub,
            require_production_crypto=require_production_crypto,
        ):
            raise PermissionError("w7_recovery_receipt_invalid_signature")
    return plain


def _compute_w7_event_hash(
    *,
    project_id: str,
    seq: int,
    transition_id: str,
    coordination_id: str,
    payload_canonical: str,
    previous_event_hash: str,
    recorded_at: str,
) -> str:
    return jcs_sha256(
        {
            "domain": DOMAIN_W7_COORDINATION_EVENT_V1.decode("ascii"),
            "project_id": project_id,
            "seq": seq,
            "transition_id": transition_id,
            "coordination_id": coordination_id,
            "payload_sha256": hashlib.sha256(payload_canonical.encode("utf-8")).hexdigest(),
            "previous_event_hash": previous_event_hash,
            "recorded_at": recorded_at,
        }
    )


class W7CoordinationStore:
    """Isolated non-authoritative SQLite WAL store for W7 coordination metadata (`W7-02`, `W7-06`)."""

    def __init__(self, db_path: str | Path, *, lock_timeout_s: float = 10.0) -> None:
        raw_path = Path(db_path)
        if _is_reparse_or_symlink(raw_path):
            raise PermissionError(f"w7_symlink_or_reparse_rejected: {raw_path}")
        parent = raw_path.parent
        if parent.exists():
            _verify_parent_chain_no_symlinks(parent)
            if _is_reparse_or_symlink(parent):
                raise PermissionError(f"w7_symlink_or_reparse_rejected: {parent}")
        else:
            # Verify existing ancestors before mkdir
            anc = parent
            while not anc.exists() and anc != anc.parent:
                anc = anc.parent
            if anc.exists():
                _verify_parent_chain_no_symlinks(anc)
            parent.mkdir(parents=True, exist_ok=True)

        self._db_path = raw_path.resolve()
        self._lock_path = self._db_path.with_name(f"{self._db_path.name}.w7_coord.lock")
        self._lock_timeout_s = float(lock_timeout_s)

        # ZERO-BYTE GUARD: Inspect any pre-existing file strictly read-only BEFORE WAL or DDL!
        if self._db_path.exists():
            _verify_sqlite_sidecars_no_symlinks(self._db_path)
            self._preflight_reject_foreign_or_authoritative_db()

        with self.acquire_lock():
            if _IS_WINDOWS:
                _win_create_or_verify_regular_file(self._db_path)
            else:
                _posix_create_or_verify_regular_file(self._db_path)
            self._file_identity = _capture_file_identity(self._db_path)
            self._init_schema()

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def lock_path(self) -> Path:
        return self._lock_path

    def acquire_lock(self, *, timeout_s: float | None = None) -> W7CoordinationLock:
        return W7CoordinationLock(
            self._lock_path,
            timeout_s=self._lock_timeout_s if timeout_s is None else timeout_s,
        )

    def _preflight_reject_foreign_or_authoritative_db(self) -> None:
        """Strictly read-only preflight rejecting authoritative UPKB 0001-0006 & foreign W5/W6 DBs with 0 bytes changed."""
        if _is_reparse_or_symlink(self._db_path):
            raise PermissionError(f"w7_symlink_or_reparse_rejected: {self._db_path}")
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(f"{self._db_path.as_uri()}?mode=ro", uri=True, timeout=5.0)
            conn.execute("PRAGMA query_only = ON;")
            try:
                _reject_upkb_sql_core_connection(conn, runtime_name="W7CoordinationStore")
            except RuntimeError as exc:
                raise PermissionError(f"w7_refuses_foreign_or_authoritative_db: {exc}") from exc
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            tables = {str(r[0]) for r in rows}
            for tbl in sorted(tables):
                if tbl in _FOREIGN_FORBIDDEN_TABLES or any(tbl.startswith(p) for p in _FOREIGN_FORBIDDEN_TABLE_PREFIXES):
                    raise PermissionError(
                        f"w7_refuses_foreign_or_authoritative_db: refusing to open DB containing foreign table {tbl!r}"
                    )
            unknown = tables - _W7_OWNED_TABLES
            if unknown:
                raise PermissionError(
                    f"w7_refuses_foreign_or_authoritative_db: refusing to open DB containing unknown tables {sorted(unknown)!r}"
                )
        except sqlite3.DatabaseError as exc:
            raise PermissionError(f"w7_refuses_foreign_or_authoritative_db: unreadable SQLite file ({exc})") from exc
        finally:
            if conn is not None:
                conn.close()

    def _assert_file_identity_intact(self) -> None:
        if _is_reparse_or_symlink(self._db_path):
            raise PermissionError(f"w7_symlink_or_reparse_rejected: {self._db_path}")
        _verify_parent_chain_no_symlinks(self._db_path.parent)
        _verify_sqlite_sidecars_no_symlinks(self._db_path)
        current_id = _capture_file_identity(self._db_path)
        if current_id != self._file_identity:
            raise PermissionError("w7_toctou_file_identity_changed")

    def _connect(self, *, readonly: bool = False) -> sqlite3.Connection:
        self._assert_file_identity_intact()
        if readonly:
            conn = sqlite3.connect(f"{self._db_path.as_uri()}?mode=ro", uri=True, timeout=10.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON;")
            return conn
        conn = sqlite3.connect(str(self._db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA synchronous = FULL;")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect(readonly=False)
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("BEGIN IMMEDIATE;")
            ddl_statements = (
                """
                CREATE TABLE IF NOT EXISTS w7_coordination_meta (
                    meta_key TEXT PRIMARY KEY,
                    meta_value TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS w7_coordination_events (
                    project_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    transition_id TEXT NOT NULL,
                    coordination_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    previous_event_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, seq)
                )
                """,
                """
                CREATE TRIGGER IF NOT EXISTS trg_w7_events_no_update
                BEFORE UPDATE ON w7_coordination_events
                BEGIN
                    SELECT RAISE(ABORT, 'w7_coordination_events is append-only: UPDATE forbidden');
                END
                """,
                """
                CREATE TRIGGER IF NOT EXISTS trg_w7_events_no_delete
                BEFORE DELETE ON w7_coordination_events
                BEGIN
                    SELECT RAISE(ABORT, 'w7_coordination_events is append-only: DELETE forbidden');
                END
                """,
                """
                CREATE TABLE IF NOT EXISTS w7_lineages (
                    project_id TEXT NOT NULL,
                    coordination_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    lifecycle_state TEXT NOT NULL,
                    lineage_digest TEXT NOT NULL,
                    envelope_json TEXT NOT NULL,
                    ledger_status_preserved TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, coordination_id)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS w7_staged_execution_evidence (
                    project_id TEXT NOT NULL,
                    coordination_id TEXT NOT NULL,
                    execution_id TEXT NOT NULL,
                    staged_digest TEXT NOT NULL,
                    bundle_json TEXT NOT NULL,
                    staged_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, coordination_id, execution_id)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS w7_audit_verdicts (
                    project_id TEXT NOT NULL,
                    audit_verdict_id TEXT NOT NULL,
                    coordination_id TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    verdict_digest TEXT NOT NULL,
                    verdict_json TEXT NOT NULL,
                    audited_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, audit_verdict_id)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS w7_trust_watermarks (
                    project_id TEXT PRIMARY KEY,
                    min_bundle_epoch INTEGER NOT NULL,
                    min_revocation_seq INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS w7_witness_bundles (
                    project_id TEXT NOT NULL,
                    witness_bundle_id TEXT NOT NULL,
                    coordination_id TEXT NOT NULL,
                    consistency_status TEXT NOT NULL,
                    witness_bundle_digest TEXT NOT NULL,
                    bundle_json TEXT NOT NULL,
                    observed_finished_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, witness_bundle_id)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS w7_recovery_authorizations (
                    project_id TEXT NOT NULL,
                    authorization_id TEXT NOT NULL,
                    nonce TEXT NOT NULL,
                    coordination_id TEXT NOT NULL,
                    authorized_action TEXT NOT NULL,
                    target_stage TEXT NOT NULL,
                    authorization_digest TEXT NOT NULL,
                    authorization_json TEXT NOT NULL,
                    issued_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, authorization_id),
                    UNIQUE (project_id, nonce)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS w7_consumed_authorizations (
                    project_id TEXT NOT NULL,
                    authorization_id TEXT NOT NULL,
                    nonce TEXT NOT NULL,
                    coordination_id TEXT NOT NULL,
                    authorization_digest TEXT NOT NULL,
                    consumed_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, authorization_id),
                    UNIQUE (project_id, nonce)
                )
                """,
                """
                CREATE TRIGGER IF NOT EXISTS trg_w7_consumed_auth_no_update
                BEFORE UPDATE ON w7_consumed_authorizations
                BEGIN
                    SELECT RAISE(ABORT, 'w7_consumed_authorizations is append-only: UPDATE forbidden');
                END
                """,
                """
                CREATE TRIGGER IF NOT EXISTS trg_w7_consumed_auth_no_delete
                BEFORE DELETE ON w7_consumed_authorizations
                BEGIN
                    SELECT RAISE(ABORT, 'w7_consumed_authorizations is append-only: DELETE forbidden');
                END
                """,
                """
                CREATE TABLE IF NOT EXISTS w7_recovery_receipts (
                    project_id TEXT NOT NULL,
                    recovery_receipt_id TEXT NOT NULL,
                    coordination_id TEXT NOT NULL,
                    authorization_id TEXT NOT NULL,
                    recovery_outcome TEXT NOT NULL,
                    receipt_digest TEXT NOT NULL,
                    receipt_json TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, recovery_receipt_id)
                )
                """,
            )
            for stmt in ddl_statements:
                conn.execute(stmt)
            conn.execute(
                "INSERT OR IGNORE INTO w7_coordination_meta(meta_key, meta_value) VALUES ('schema_version', 'w7-a-1.0.0')"
            )
            conn.execute(
                "INSERT OR REPLACE INTO w7_coordination_meta(meta_key, meta_value) VALUES ('w7_b_tables_version', 'w7-b-1.0.0')"
            )
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def _append_event_locked(
        self,
        conn: sqlite3.Connection,
        *,
        project_id: str,
        transition_id: str,
        coordination_id: str,
        payload: Mapping[str, Any],
        recorded_at: str,
    ) -> tuple[int, str]:
        row = conn.execute(
            "SELECT seq, event_hash FROM w7_coordination_events WHERE project_id = ? ORDER BY seq DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        if row is None:
            next_seq = 1
            prev_hash = GENESIS_W7_EVENT_HASH
        else:
            next_seq = int(row["seq"]) + 1
            prev_hash = str(row["event_hash"])
        payload_canonical = json.dumps(_unfreeze_for_json(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        ev_hash = _compute_w7_event_hash(
            project_id=project_id,
            seq=next_seq,
            transition_id=transition_id,
            coordination_id=coordination_id,
            payload_canonical=payload_canonical,
            previous_event_hash=prev_hash,
            recorded_at=recorded_at,
        )
        conn.execute(
            """
            INSERT INTO w7_coordination_events(
                project_id, seq, transition_id, coordination_id,
                payload_json, previous_event_hash, event_hash, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (project_id, next_seq, transition_id, coordination_id, payload_canonical, prev_hash, ev_hash, recorded_at),
        )
        return next_seq, ev_hash

    def advance_trust_watermarks(
        self,
        *,
        project_id: str,
        bundle_epoch: int,
        revocation_seq: int,
        recorded_at: str,
    ) -> tuple[int, int]:
        proj = _validate_w7_id(project_id, "project_id")
        ep = _validate_positive_int(bundle_epoch, "bundle_epoch")
        rs = _validate_positive_int(revocation_seq, "revocation_seq")
        _parse_iso_utc(recorded_at, "recorded_at")
        with self.acquire_lock():
            conn = self._connect(readonly=False)
            try:
                conn.execute("BEGIN IMMEDIATE;")
                row = conn.execute(
                    "SELECT min_bundle_epoch, min_revocation_seq FROM w7_trust_watermarks WHERE project_id = ?",
                    (proj,),
                ).fetchone()
                cur_ep = int(row["min_bundle_epoch"]) if row is not None else 1
                cur_rs = int(row["min_revocation_seq"]) if row is not None else 1
                if ep < cur_ep:
                    raise PermissionError(f"w7_trust_bundle_epoch_rollback: {ep} < {cur_ep}")
                if rs < cur_rs:
                    raise PermissionError(f"w7_revocation_seq_rollback: {rs} < {cur_rs}")
                new_ep = max(cur_ep, ep)
                new_rs = max(cur_rs, rs)
                self._append_event_locked(
                    conn,
                    project_id=proj,
                    transition_id="W7_WATERMARK_ADVANCE",
                    coordination_id="WATERMARK",
                    payload={"min_bundle_epoch": new_ep, "min_revocation_seq": new_rs},
                    recorded_at=recorded_at,
                )
                conn.execute(
                    """
                    INSERT INTO w7_trust_watermarks(project_id, min_bundle_epoch, min_revocation_seq, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(project_id) DO UPDATE SET
                        min_bundle_epoch = excluded.min_bundle_epoch,
                        min_revocation_seq = excluded.min_revocation_seq,
                        updated_at = excluded.updated_at
                    """,
                    (proj, new_ep, new_rs, recorded_at),
                )
                conn.execute("COMMIT;")
                return new_ep, new_rs
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                raise
            finally:
                conn.close()

    def get_trust_watermarks(self, *, project_id: str) -> tuple[int, int]:
        proj = _validate_w7_id(project_id, "project_id")
        conn = self._connect(readonly=True)
        try:
            row = conn.execute(
                "SELECT min_bundle_epoch, min_revocation_seq FROM w7_trust_watermarks WHERE project_id = ?",
                (proj,),
            ).fetchone()
            if row is None:
                return 1, 1
            return int(row["min_bundle_epoch"]), int(row["min_revocation_seq"])
        finally:
            conn.close()

    def record_lineage_transition(
        self,
        *,
        transition_id: str,
        envelope: Mapping[str, Any],
        ledger_status_preserved: str | None = None,
        staged_execution_evidence: Mapping[str, Any] | None = None,
        w5_s3_ledger_identity: Mapping[str, Any] | None = None,
    ) -> tuple[int, str]:
        if transition_id in RECOVERY_W7_TRANSITION_IDS:
            raise PermissionError(
                f"w7_recovery_transition_requires_w7_b_governor: transition {transition_id!r} "
                "is deferred to W7-B W7RecoveryGovernor and cannot be recorded in W7-A"
            )
        if transition_id not in W7A_ACTIVE_TRANSITION_IDS:
            raise PermissionError(f"w7_forbidden_lifecycle_transition: {transition_id!r}")
        validate_w7a_contract("cross_layer_lineage_envelope", envelope)
        plain = _unfreeze_for_json(envelope)
        unsigned_body = {k: v for k, v in plain.items() if k not in {"lineage_digest", "signature"}}
        if jcs_sha256(unsigned_body) != plain["lineage_digest"]:
            raise PermissionError("w7_lineage_digest_mismatch")
        proj = plain["project_id"]
        cid = plain["coordination_id"]
        ts = plain["updated_at"]

        ev_payload: dict[str, Any] = {
            "envelope": plain,
            "ledger_status_preserved": ledger_status_preserved,
        }
        if w5_s3_ledger_identity is not None:
            lid_plain = _unfreeze_for_json(w5_s3_ledger_identity)
            _validate_no_nonfinite_values(lid_plain)
            ev_payload["w5_s3_ledger_identity"] = lid_plain
        staged_bundle_json: str | None = None
        staged_digest: str | None = None
        staged_exec_id: str | None = None
        if staged_execution_evidence is not None:
            staged_plain = _unfreeze_for_json(staged_execution_evidence)
            _validate_no_nonfinite_values(staged_plain)
            staged_exec_id = str(staged_plain.get("execution_id", "")).strip()
            if not staged_exec_id:
                raise ValueError("staged_execution_evidence must include non-empty execution_id")
            staged_digest = jcs_sha256(staged_plain)
            if plain["layer_bindings"]["staged_execution_evidence_digest"] != staged_digest:
                raise PermissionError("w7_staged_execution_evidence_digest_mismatch")
            staged_bundle_json = json.dumps(staged_plain, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            ev_payload["staged_execution_evidence"] = staged_plain

        with self.acquire_lock():
            conn = self._connect(readonly=False)
            try:
                conn.execute("BEGIN IMMEDIATE;")
                seq, ev_hash = self._append_event_locked(
                    conn,
                    project_id=proj,
                    transition_id=transition_id,
                    coordination_id=cid,
                    payload=ev_payload,
                    recorded_at=ts,
                )
                env_json = json.dumps(plain, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                conn.execute(
                    """
                    INSERT INTO w7_lineages(
                        project_id, coordination_id, task_id, lifecycle_state,
                        lineage_digest, envelope_json, ledger_status_preserved, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(project_id, coordination_id) DO UPDATE SET
                        task_id = excluded.task_id,
                        lifecycle_state = excluded.lifecycle_state,
                        lineage_digest = excluded.lineage_digest,
                        envelope_json = excluded.envelope_json,
                        ledger_status_preserved = excluded.ledger_status_preserved,
                        updated_at = excluded.updated_at
                    """,
                    (
                        proj,
                        cid,
                        plain["task_id"],
                        plain["lifecycle_state"],
                        plain["lineage_digest"],
                        env_json,
                        ledger_status_preserved,
                        ts,
                    ),
                )
                if staged_bundle_json is not None and staged_digest is not None and staged_exec_id is not None:
                    conn.execute(
                        """
                        INSERT INTO w7_staged_execution_evidence(
                            project_id, coordination_id, execution_id,
                            staged_digest, bundle_json, staged_at
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (proj, cid, staged_exec_id, staged_digest, staged_bundle_json, ts),
                    )
                conn.execute("COMMIT;")
                return seq, ev_hash
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                raise
            finally:
                conn.close()

    def record_audit_verdict(
        self,
        *,
        verdict_doc: Mapping[str, Any],
        w7_trust_bundle: W7TrustBundle | None = None,
        now_iso: str | None = None,
    ) -> tuple[int, str]:
        validate_w7a_contract("cross_layer_audit_verdict", verdict_doc)
        plain = _unfreeze_for_json(verdict_doc)
        unsigned_body = {k: v for k, v in plain.items() if k not in {"verdict_digest", "signature"}}
        if jcs_sha256(unsigned_body) != plain["verdict_digest"]:
            raise PermissionError("w7_audit_verdict_digest_mismatch")
        if w7_trust_bundle is not None:
            verify_cross_layer_audit_verdict(
                plain,
                trust_bundle=w7_trust_bundle,
                now_iso=now_iso or plain["audited_at"],
                expected_project_id=plain["project_id"],
            )
        proj = plain["project_id"]
        cid = plain["coordination_id"]
        vid = plain["audit_verdict_id"]
        ts = plain["audited_at"]
        with self.acquire_lock():
            conn = self._connect(readonly=False)
            try:
                conn.execute("BEGIN IMMEDIATE;")
                seq, ev_hash = self._append_event_locked(
                    conn,
                    project_id=proj,
                    transition_id="W7_AUDIT_VERDICT_RECORDED",
                    coordination_id=cid,
                    payload={"audit_verdict": plain},
                    recorded_at=ts,
                )
                v_json = json.dumps(plain, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                conn.execute(
                    """
                    INSERT INTO w7_audit_verdicts(
                        project_id, audit_verdict_id, coordination_id,
                        verdict, verdict_digest, verdict_json, audited_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (proj, vid, cid, plain["verdict"], plain["verdict_digest"], v_json, ts),
                )
                conn.execute("COMMIT;")
                return seq, ev_hash
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                raise
            finally:
                conn.close()

    def get_lineage(self, *, project_id: str, coordination_id: str) -> dict[str, Any] | None:
        proj = _validate_w7_id(project_id, "project_id")
        cid = _validate_w7_id(coordination_id, "coordination_id")
        conn = self._connect(readonly=True)
        try:
            row = conn.execute(
                "SELECT envelope_json, ledger_status_preserved FROM w7_lineages WHERE project_id = ? AND coordination_id = ?",
                (proj, cid),
            ).fetchone()
            if row is None:
                return None
            out = parse_strict_json(str(row["envelope_json"]))
            return out
        finally:
            conn.close()

    def get_lineage_record_meta(self, *, project_id: str, coordination_id: str) -> dict[str, Any] | None:
        proj = _validate_w7_id(project_id, "project_id")
        cid = _validate_w7_id(coordination_id, "coordination_id")
        conn = self._connect(readonly=True)
        try:
            row = conn.execute(
                "SELECT lifecycle_state, lineage_digest, ledger_status_preserved, updated_at "
                "FROM w7_lineages WHERE project_id = ? AND coordination_id = ?",
                (proj, cid),
            ).fetchone()
            if row is None:
                return None
            return dict(row)
        finally:
            conn.close()

    def get_staged_execution_evidence(
        self,
        *,
        project_id: str,
        coordination_id: str,
        execution_id: str,
    ) -> dict[str, Any] | None:
        proj = _validate_w7_id(project_id, "project_id")
        cid = _validate_w7_id(coordination_id, "coordination_id")
        eid = _validate_nonempty_trimmed(execution_id, "execution_id")
        conn = self._connect(readonly=True)
        try:
            row = conn.execute(
                "SELECT staged_digest, bundle_json FROM w7_staged_execution_evidence "
                "WHERE project_id = ? AND coordination_id = ? AND execution_id = ?",
                (proj, cid, eid),
            ).fetchone()
            if row is None:
                return None
            bundle = parse_strict_json(str(row["bundle_json"]))
            if jcs_sha256(bundle) != str(row["staged_digest"]):
                raise PermissionError("w7_staged_execution_evidence_tampered")
            return bundle
        finally:
            conn.close()

    def get_bound_w5_s3_ledger_identity(
        self,
        *,
        project_id: str,
        coordination_id: str,
        w7_trust_bundle: W7TrustBundle,
        now_iso: str | None = None,
    ) -> dict[str, Any] | None:
        """Read-only verified lookup of the Ed25519-signed `L04a` W5-S3 `ExecutionLedgerStore` binding (R5-02/R6-01)."""
        if not isinstance(w7_trust_bundle, W7TrustBundle):
            raise PermissionError("w7_trust_bundle_required_for_ledger_binding_lookup")
        proj = _validate_w7_id(project_id, "project_id")
        cid = _validate_w7_id(coordination_id, "coordination_id")
        # 1. Verify full project hash-chain, triggers, materialized tables & mandatory Ed25519 signatures BEFORE reading!
        rep = self.verify_integrity(project_id=proj, w7_trust_bundle=w7_trust_bundle, now_iso=now_iso)
        if not rep.ok or not rep.signature_reverification_performed:
            raise PermissionError(f"w7_coordination_store_integrity_failed: {rep.failure_reason}")
        conn = self._connect(readonly=True)
        try:
            row = conn.execute(
                "SELECT payload_json FROM w7_coordination_events "
                "WHERE project_id = ? AND coordination_id = ? AND transition_id = 'L04a' "
                "ORDER BY seq DESC LIMIT 1",
                (proj, cid),
            ).fetchone()
            if row is None:
                return None
            payload = parse_strict_json(str(row["payload_json"]))
            env = payload.get("envelope")
            if not isinstance(env, dict):
                raise PermissionError("w7_l04a_missing_envelope")
            verify_cross_layer_lineage_envelope(
                env,
                trust_bundle=w7_trust_bundle,
                now_iso=now_iso or str(env.get("updated_at", "")),
                expected_project_id=proj,
            )
            lid = payload.get("w5_s3_ledger_identity")
            if not isinstance(lid, dict):
                return None
            return _verify_w5_s3_ledger_binding(
                lid,
                expected_project_id=proj,
                expected_coordination_id=cid,
                expected_l04a_lineage_digest=str(env["lineage_digest"]),
                trust_bundle=w7_trust_bundle,
                now_iso=now_iso or str(env.get("updated_at", "")),
            )
        finally:
            conn.close()

    def list_events(self, *, project_id: str) -> list[dict[str, Any]]:
        proj = _validate_w7_id(project_id, "project_id")
        conn = self._connect(readonly=True)
        try:
            rows = conn.execute(
                "SELECT project_id, seq, transition_id, coordination_id, payload_json, previous_event_hash, event_hash, recorded_at "
                "FROM w7_coordination_events WHERE project_id = ? ORDER BY seq ASC",
                (proj,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_witness_bundle(self, *, project_id: str, witness_bundle_id: str) -> dict[str, Any] | None:
        proj = _validate_w7_id(project_id, "project_id")
        wid = _validate_w7_id(witness_bundle_id, "witness_bundle_id")
        conn = self._connect(readonly=True)
        try:
            row = conn.execute(
                "SELECT bundle_json FROM w7_witness_bundles WHERE project_id = ? AND witness_bundle_id = ?",
                (proj, wid),
            ).fetchone()
            return parse_strict_json(str(row["bundle_json"])) if row is not None else None
        finally:
            conn.close()

    def get_recovery_authorization(self, *, project_id: str, authorization_id: str) -> dict[str, Any] | None:
        proj = _validate_w7_id(project_id, "project_id")
        aid = _validate_w7_id(authorization_id, "authorization_id")
        conn = self._connect(readonly=True)
        try:
            row = conn.execute(
                "SELECT authorization_json FROM w7_recovery_authorizations WHERE project_id = ? AND authorization_id = ?",
                (proj, aid),
            ).fetchone()
            return parse_strict_json(str(row["authorization_json"])) if row is not None else None
        finally:
            conn.close()

    def is_authorization_consumed(
        self,
        *,
        project_id: str,
        authorization_id: str,
        nonce: str | None = None,
    ) -> bool:
        proj = _validate_w7_id(project_id, "project_id")
        aid = _validate_w7_id(authorization_id, "authorization_id")
        conn = self._connect(readonly=True)
        try:
            if nonce is not None:
                row = conn.execute(
                    "SELECT 1 FROM w7_consumed_authorizations WHERE project_id = ? AND (authorization_id = ? OR nonce = ?) LIMIT 1",
                    (proj, aid, str(nonce)),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT 1 FROM w7_consumed_authorizations WHERE project_id = ? AND authorization_id = ? LIMIT 1",
                    (proj, aid),
                ).fetchone()
            return row is not None
        finally:
            conn.close()

    def get_recovery_receipt(self, *, project_id: str, recovery_receipt_id: str) -> dict[str, Any] | None:
        proj = _validate_w7_id(project_id, "project_id")
        rid = _validate_w7_id(recovery_receipt_id, "recovery_receipt_id")
        conn = self._connect(readonly=True)
        try:
            row = conn.execute(
                "SELECT receipt_json FROM w7_recovery_receipts WHERE project_id = ? AND recovery_receipt_id = ?",
                (proj, rid),
            ).fetchone()
            return parse_strict_json(str(row["receipt_json"])) if row is not None else None
        finally:
            conn.close()

    def list_recovery_receipts(self, *, project_id: str, coordination_id: str | None = None) -> list[dict[str, Any]]:
        proj = _validate_w7_id(project_id, "project_id")
        conn = self._connect(readonly=True)
        try:
            if coordination_id is not None:
                cid = _validate_w7_id(coordination_id, "coordination_id")
                rows = conn.execute(
                    "SELECT receipt_json FROM w7_recovery_receipts WHERE project_id = ? AND coordination_id = ? ORDER BY recorded_at ASC, recovery_receipt_id ASC",
                    (proj, cid),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT receipt_json FROM w7_recovery_receipts WHERE project_id = ? ORDER BY recorded_at ASC, recovery_receipt_id ASC",
                    (proj,),
                ).fetchall()
            return [parse_strict_json(str(r["receipt_json"])) for r in rows]
        finally:
            conn.close()

    def get_audit_verdict(self, *, project_id: str, audit_verdict_id: str) -> dict[str, Any] | None:
        proj = _validate_w7_id(project_id, "project_id")
        vid = _validate_w7_id(audit_verdict_id, "audit_verdict_id")
        conn = self._connect(readonly=True)
        try:
            row = conn.execute(
                "SELECT verdict_json FROM w7_audit_verdicts WHERE project_id = ? AND audit_verdict_id = ?",
                (proj, vid),
            ).fetchone()
            return parse_strict_json(str(row["verdict_json"])) if row is not None else None
        finally:
            conn.close()

    def _governor_record_recovery_transition(
        self,
        *,
        capability: _W7RecoveryGovernorCapability,
        transition_id: str,
        envelope: Mapping[str, Any],
        w7_trust_bundle: W7TrustBundle,
        now_iso: str,
        witness_bundle: Mapping[str, Any] | None = None,
        reentry_authorization: Mapping[str, Any] | None = None,
        consume_authorization: bool = False,
        recovery_receipt: Mapping[str, Any] | None = None,
        audit_verdict: Mapping[str, Any] | None = None,
        ledger_status_preserved: str | None = None,
        extra_metadata: Mapping[str, Any] | None = None,
        require_production_crypto: bool = False,
    ) -> tuple[int, str]:
        """Governor-only atomic persistence for W7-B recovery transitions (`L10`–`L16`, `L13b`)."""
        _assert_governor_capability(capability)
        if not isinstance(w7_trust_bundle, W7TrustBundle):
            raise PermissionError("w7_trust_bundle_required_for_recovery_transition")
        if transition_id not in RECOVERY_W7_TRANSITION_IDS:
            raise ValueError(f"w7_invalid_recovery_transition: {transition_id!r}")
        _parse_iso_utc(now_iso, "now_iso")

        env = verify_cross_layer_lineage_envelope(
            envelope,
            trust_bundle=w7_trust_bundle,
            now_iso=now_iso,
            require_production_crypto=require_production_crypto,
        )
        proj = str(env["project_id"])
        cid = str(env["coordination_id"])
        target_state = str(env["lifecycle_state"])
        ts = str(env["updated_at"])

        allowed_prev_and_target: dict[str, tuple[frozenset[str], frozenset[str] | None]] = {
            "L10": (frozenset({"OUTCOME_UNKNOWN", "RECOVERY_PENDING"}), frozenset({"RECOVERY_PENDING"})),
            "L11": (frozenset({"RECOVERY_PENDING"}), frozenset({"RECOVERY_AUTHORIZED"})),
            "L12": (frozenset({"RECOVERY_AUTHORIZED"}), frozenset({"RECONCILING"})),
            "L13": (frozenset({"RECONCILING"}), frozenset({"RECOVERED"})),
            "L13b": (
                frozenset({"RECOVERED"}),
                frozenset(
                    {
                        "INTAKE",
                        "PLANNED",
                        "PREREGISTERED",
                        "RECEIPT_CAPTURED",
                        "CRITIC_VERIFIED",
                        "EXPERIENCE_LEARNED",
                        "PROPOSAL_STAGED",
                        "COMMITTED_DELIVERED",
                    }
                ),
            ),
            "L14": (frozenset({"RECONCILING"}), frozenset({"ABORTED"})),
            "L15": (frozenset({"RECOVERY_PENDING"}), frozenset({"QUARANTINED"})),
            "L16": (frozenset({"RECOVERY_AUTHORIZED", "RECONCILING", "RECOVERED"}), frozenset({"QUARANTINED"})),
        }
        allowed_prev, allowed_targets = allowed_prev_and_target[transition_id]
        if allowed_targets is not None and target_state not in allowed_targets:
            raise PermissionError(
                f"w7_recovery_invalid_target_state: transition={transition_id} target={target_state!r}"
            )

        wb_plain: dict[str, Any] | None = None
        if witness_bundle is not None:
            wb_plain = _verify_w7b_witness_bundle_crypto(
                witness_bundle,
                trust_bundle=w7_trust_bundle,
                now_iso=now_iso,
                expected_project_id=proj,
                require_production_crypto=require_production_crypto,
            )
            if wb_plain["coordination_id"] != cid or wb_plain["task_id"] != env["task_id"]:
                raise PermissionError("w7_witness_bundle_lineage_mismatch")

        auth_plain: dict[str, Any] | None = None
        if reentry_authorization is not None:
            auth_plain = _verify_w7b_reentry_auth_crypto(
                reentry_authorization,
                trust_bundle=w7_trust_bundle,
                now_iso=now_iso,
                expected_project_id=proj,
                require_production_crypto=require_production_crypto,
            )
            if auth_plain["coordination_id"] != cid or auth_plain["task_id"] != env["task_id"]:
                raise PermissionError("w7_reentry_auth_lineage_mismatch")

        rcpt_plain: dict[str, Any] | None = None
        if recovery_receipt is not None:
            rcpt_plain = _verify_w7b_recovery_receipt_crypto(
                recovery_receipt,
                trust_bundle=w7_trust_bundle,
                now_iso=now_iso,
                expected_project_id=proj,
                require_production_crypto=require_production_crypto,
            )
            if rcpt_plain["coordination_id"] != cid or rcpt_plain["task_id"] != env["task_id"]:
                raise PermissionError("w7_recovery_receipt_lineage_mismatch")

        av_plain: dict[str, Any] | None = None
        if audit_verdict is not None:
            av_plain = verify_cross_layer_audit_verdict(
                audit_verdict,
                trust_bundle=w7_trust_bundle,
                now_iso=now_iso,
                expected_project_id=proj,
                require_production_crypto=require_production_crypto,
            )
            if av_plain["coordination_id"] != cid or av_plain["task_id"] != env["task_id"]:
                raise PermissionError("w7_audit_verdict_lineage_mismatch")

        # Transition-specific cryptographic artifact completeness guards inside store boundary
        if transition_id == "L10" and wb_plain is None:
            raise PermissionError("w7_l10_requires_verified_witness_bundle")
        if transition_id == "L11" and auth_plain is None:
            raise PermissionError("w7_l11_requires_verified_reentry_authorization")
        if transition_id == "L12":
            if auth_plain is None or wb_plain is None or not consume_authorization:
                raise PermissionError("w7_l12_requires_authorization_consumption_and_pre_exec_witness")
            if wb_plain["consistency_status"] != "QUIESCENT_CONSISTENT":
                raise PermissionError("w7_l12_pre_exec_witness_not_quiescent")
        if transition_id in {"L13", "L14"}:
            if rcpt_plain is None or wb_plain is None or av_plain is None:
                raise PermissionError(f"w7_{transition_id.lower()}_requires_receipt_post_witness_and_audit_pass")
            if wb_plain["consistency_status"] != "QUIESCENT_CONSISTENT":
                raise PermissionError(f"w7_{transition_id.lower()}_post_witness_not_quiescent")
            if av_plain["verdict"] != "AUDIT_PASS":
                raise PermissionError(f"w7_{transition_id.lower()}_requires_audit_pass")
            if av_plain["recovery_receipt_digest"] != rcpt_plain["receipt_digest"]:
                raise PermissionError(f"w7_{transition_id.lower()}_audit_verdict_receipt_digest_mismatch")
            if av_plain["lineage_digest"] != env["lineage_digest"]:
                raise PermissionError(f"w7_{transition_id.lower()}_audit_verdict_lineage_digest_mismatch")
            if rcpt_plain["post_witness_bundle_digest"] != wb_plain["witness_bundle_digest"]:
                raise PermissionError(f"w7_{transition_id.lower()}_receipt_post_witness_digest_mismatch")
            if transition_id == "L13" and rcpt_plain["recovery_outcome"] != "RECOVERED_TO_LIFECYCLE":
                raise PermissionError("w7_l13_requires_recovered_to_lifecycle_receipt")
            if transition_id == "L14" and rcpt_plain["recovery_outcome"] != "ABORTED_CONFIRMED":
                raise PermissionError("w7_l14_requires_aborted_confirmed_receipt")
        if transition_id == "L13b":
            if rcpt_plain is None or av_plain is None:
                raise PermissionError("w7_l13b_requires_verified_recovery_receipt_and_audit_pass")
            if rcpt_plain["recovery_outcome"] != "RECOVERED_TO_LIFECYCLE":
                raise PermissionError("w7_l13b_requires_recovered_to_lifecycle_outcome")
            if rcpt_plain["resumed_to_lifecycle_state"] != target_state:
                raise PermissionError("w7_l13b_target_state_mismatch_with_receipt")
            if av_plain["verdict"] != "AUDIT_PASS" or av_plain["recovery_receipt_digest"] != rcpt_plain["receipt_digest"]:
                raise PermissionError("w7_l13b_requires_matching_audit_pass")

        event_payload: dict[str, Any] = {"envelope": env}
        if ledger_status_preserved is not None:
            event_payload["ledger_status_preserved"] = ledger_status_preserved
        if wb_plain is not None:
            event_payload["witness_bundle"] = wb_plain
        if auth_plain is not None:
            event_payload["reentry_authorization"] = auth_plain
        if consume_authorization and auth_plain is not None:
            event_payload["consumed_authorization"] = {
                "authorization_id": auth_plain["authorization_id"],
                "nonce": auth_plain["nonce"],
                "coordination_id": cid,
                "authorization_digest": auth_plain["authorization_digest"],
                "consumed_at": ts,
            }
        if rcpt_plain is not None:
            event_payload["recovery_receipt"] = rcpt_plain
        if av_plain is not None:
            event_payload["audit_verdict"] = av_plain
        if extra_metadata is not None:
            event_payload["metadata"] = _unfreeze_for_json(extra_metadata)

        with self.acquire_lock():
            conn = self._connect(readonly=False)
            try:
                conn.execute("BEGIN IMMEDIATE;")
                cur_row = conn.execute(
                    "SELECT lifecycle_state, task_id FROM w7_lineages WHERE project_id = ? AND coordination_id = ?",
                    (proj, cid),
                ).fetchone()
                if cur_row is None:
                    raise PermissionError(f"w7_recovery_unknown_lineage: {proj}/{cid}")
                cur_state = str(cur_row["lifecycle_state"])
                if str(cur_row["task_id"]) != str(env["task_id"]):
                    raise PermissionError("w7_recovery_task_id_immutable")
                if cur_state not in allowed_prev:
                    raise PermissionError(
                        f"w7_recovery_illegal_state_transition: {transition_id} from {cur_state!r} to {target_state!r}"
                    )

                if transition_id == "L11" and auth_plain is not None:
                    w_row = conn.execute(
                        "SELECT consistency_status, witness_bundle_digest FROM w7_witness_bundles "
                        "WHERE project_id = ? AND witness_bundle_id = ? AND coordination_id = ?",
                        (proj, auth_plain["expected_witness_bundle_id"], cid),
                    ).fetchone()
                    if w_row is None:
                        raise PermissionError("w7_l11_referenced_witness_not_found")
                    if str(w_row["consistency_status"]) != "QUIESCENT_CONSISTENT":
                        raise PermissionError("w7_l11_referenced_witness_not_quiescent")
                    if str(w_row["witness_bundle_digest"]) != auth_plain["expected_witness_bundle_digest"]:
                        raise PermissionError("w7_l11_referenced_witness_digest_mismatch")

                if transition_id == "L12" and auth_plain is not None:
                    # Verify authorization was legitimately recorded in L11 before consumption!
                    ra_row = conn.execute(
                        "SELECT authorization_digest, nonce FROM w7_recovery_authorizations "
                        "WHERE project_id = ? AND authorization_id = ? AND coordination_id = ?",
                        (proj, auth_plain["authorization_id"], cid),
                    ).fetchone()
                    if (
                        ra_row is None
                        or str(ra_row["authorization_digest"]) != auth_plain["authorization_digest"]
                        or str(ra_row["nonce"]) != auth_plain["nonce"]
                    ):
                        raise PermissionError("w7_l12_authorization_not_recorded_in_l11")
                    # Enforce single-use (authorization_id, nonce) atomically inside BEGIN IMMEDIATE!
                    try:
                        conn.execute(
                            """
                            INSERT INTO w7_consumed_authorizations(
                                project_id, authorization_id, nonce, coordination_id,
                                authorization_digest, consumed_at
                            ) VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            (
                                proj,
                                auth_plain["authorization_id"],
                                auth_plain["nonce"],
                                cid,
                                auth_plain["authorization_digest"],
                                ts,
                            ),
                        )
                    except sqlite3.IntegrityError as exc:
                        raise PermissionError(
                            f"w7_reentry_authorization_replay: authorization_id={auth_plain['authorization_id']!r} or nonce already consumed"
                        ) from exc

                if transition_id == "L13b" and rcpt_plain is not None and av_plain is not None:
                    c_row = conn.execute(
                        "SELECT authorization_digest FROM w7_consumed_authorizations "
                        "WHERE project_id = ? AND authorization_id = ? AND coordination_id = ?",
                        (proj, rcpt_plain["authorization_id"], cid),
                    ).fetchone()
                    if c_row is None or str(c_row["authorization_digest"]) != rcpt_plain["authorization_digest"]:
                        raise PermissionError("w7_l13b_authorization_not_consumed_or_mismatch")
                    a_row = conn.execute(
                        "SELECT target_stage FROM w7_recovery_authorizations "
                        "WHERE project_id = ? AND authorization_id = ?",
                        (proj, rcpt_plain["authorization_id"]),
                    ).fetchone()
                    if a_row is None or str(a_row["target_stage"]) != target_state:
                        raise PermissionError("w7_l13b_target_stage_mismatch_with_authorization")
                    r_row = conn.execute(
                        "SELECT receipt_digest FROM w7_recovery_receipts "
                        "WHERE project_id = ? AND recovery_receipt_id = ? AND coordination_id = ?",
                        (proj, rcpt_plain["recovery_receipt_id"], cid),
                    ).fetchone()
                    if r_row is None or str(r_row["receipt_digest"]) != rcpt_plain["receipt_digest"]:
                        raise PermissionError("w7_l13b_recovery_receipt_not_recorded")
                    v_row = conn.execute(
                        "SELECT verdict, verdict_digest FROM w7_audit_verdicts "
                        "WHERE project_id = ? AND audit_verdict_id = ? AND coordination_id = ?",
                        (proj, av_plain["audit_verdict_id"], cid),
                    ).fetchone()
                    if (
                        v_row is None
                        or str(v_row["verdict"]) != "AUDIT_PASS"
                        or str(v_row["verdict_digest"]) != av_plain["verdict_digest"]
                    ):
                        raise PermissionError("w7_l13b_audit_pass_not_recorded")

                seq, ev_hash = self._append_event_locked(
                    conn,
                    project_id=proj,
                    transition_id=transition_id,
                    coordination_id=cid,
                    payload=event_payload,
                    recorded_at=ts,
                )
                env_json = json.dumps(env, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                conn.execute(
                    """
                    UPDATE w7_lineages
                    SET lifecycle_state = ?, lineage_digest = ?, envelope_json = ?,
                        ledger_status_preserved = ?, updated_at = ?
                    WHERE project_id = ? AND coordination_id = ?
                    """,
                    (target_state, env["lineage_digest"], env_json, ledger_status_preserved, ts, proj, cid),
                )
                if wb_plain is not None:
                    wb_json = json.dumps(wb_plain, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO w7_witness_bundles(
                            project_id, witness_bundle_id, coordination_id, consistency_status,
                            witness_bundle_digest, bundle_json, observed_finished_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            proj,
                            wb_plain["witness_bundle_id"],
                            cid,
                            wb_plain["consistency_status"],
                            wb_plain["witness_bundle_digest"],
                            wb_json,
                            wb_plain["observed_finished_at"],
                        ),
                    )
                if auth_plain is not None and transition_id == "L11":
                    auth_json = json.dumps(auth_plain, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                    try:
                        conn.execute(
                            """
                            INSERT INTO w7_recovery_authorizations(
                                project_id, authorization_id, nonce, coordination_id,
                                authorized_action, target_stage, authorization_digest,
                                authorization_json, issued_at, expires_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                proj,
                                auth_plain["authorization_id"],
                                auth_plain["nonce"],
                                cid,
                                auth_plain["authorized_action"],
                                auth_plain["target_stage"],
                                auth_plain["authorization_digest"],
                                auth_json,
                                auth_plain["issued_at"],
                                auth_plain["expires_at"],
                            ),
                        )
                    except sqlite3.IntegrityError as exc:
                        raise PermissionError(
                            f"w7_reentry_authorization_replay: duplicate authorization_id or nonce in L11"
                        ) from exc
                if rcpt_plain is not None and transition_id in {"L13", "L14", "L15", "L16"}:
                    rcpt_json = json.dumps(rcpt_plain, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                    conn.execute(
                        """
                        INSERT INTO w7_recovery_receipts(
                            project_id, recovery_receipt_id, coordination_id, authorization_id,
                            recovery_outcome, receipt_digest, receipt_json, recorded_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            proj,
                            rcpt_plain["recovery_receipt_id"],
                            cid,
                            rcpt_plain["authorization_id"],
                            rcpt_plain["recovery_outcome"],
                            rcpt_plain["receipt_digest"],
                            rcpt_json,
                            rcpt_plain["recorded_at"],
                        ),
                    )
                if av_plain is not None and transition_id in {"L13", "L14", "L15", "L16"}:
                    v_json = json.dumps(av_plain, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                    conn.execute(
                        """
                        INSERT INTO w7_audit_verdicts(
                            project_id, audit_verdict_id, coordination_id,
                            verdict, verdict_digest, verdict_json, audited_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            proj,
                            av_plain["audit_verdict_id"],
                            cid,
                            av_plain["verdict"],
                            av_plain["verdict_digest"],
                            v_json,
                            av_plain["audited_at"],
                        ),
                    )
                conn.execute("COMMIT;")
                return seq, ev_hash
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                raise
            finally:
                conn.close()

    def verify_integrity(
        self,
        *,
        project_id: str | None = None,
        w7_trust_bundle: W7TrustBundle | None = None,
        now_iso: str | None = None,
    ) -> W7IntegrityReport:
        """Full event hash-chain replay + materialized-table cross-check + optional Ed25519 re-verification (`W7-06`)."""
        durability_scope = (
            "windows_movefile_write_through_and_file_fsync_only_not_power_loss_certified"
            if _IS_WINDOWS
            else "posix_file_and_dir_fsync_ci_same_host_not_hardware_power_loss_certified"
        )
        sig_checked = w7_trust_bundle is not None
        ref_now = now_iso or _utc_now_iso()

        def _fail(reason: str, ev_c: int = 0, lin_c: int = 0, stg_c: int = 0, aud_c: int = 0, tip: str = GENESIS_W7_EVENT_HASH) -> W7IntegrityReport:
            return W7IntegrityReport(
                ok=False,
                project_id=project_id,
                verified_events_count=ev_c,
                verified_lineages_count=lin_c,
                verified_staged_receipts_count=stg_c,
                verified_audit_verdicts_count=aud_c,
                chain_tip_hash=tip,
                signature_reverification_performed=sig_checked,
                full_store_rollback_protected=False,
                external_anti_rollback=False,
                trust_tier="ci_same_host_supervisor",
                durability_scope=durability_scope,
                failure_reason=reason,
            )

        conn = self._connect(readonly=True)
        try:
            if project_id is not None:
                projects = [_validate_w7_id(project_id, "project_id")]
            else:
                p_rows = conn.execute(
                    "SELECT DISTINCT project_id FROM ("
                    "SELECT project_id FROM w7_coordination_events "
                    "UNION SELECT project_id FROM w7_lineages "
                    "UNION SELECT project_id FROM w7_staged_execution_evidence "
                    "UNION SELECT project_id FROM w7_audit_verdicts "
                    "UNION SELECT project_id FROM w7_trust_watermarks "
                    "UNION SELECT project_id FROM w7_witness_bundles "
                    "UNION SELECT project_id FROM w7_recovery_authorizations "
                    "UNION SELECT project_id FROM w7_consumed_authorizations "
                    "UNION SELECT project_id FROM w7_recovery_receipts"
                    ") ORDER BY project_id ASC"
                ).fetchall()
                projects = [str(r[0]) for r in p_rows]

            total_events = 0
            total_lineages = 0
            total_staged = 0
            total_audits = 0
            total_witnesses = 0
            total_consumed_auths = 0
            total_recovery_receipts = 0
            last_tip = GENESIS_W7_EVENT_HASH

            for proj in projects:
                ev_rows = conn.execute(
                    "SELECT seq, transition_id, coordination_id, payload_json, previous_event_hash, event_hash, recorded_at "
                    "FROM w7_coordination_events WHERE project_id = ? ORDER BY seq ASC",
                    (proj,),
                ).fetchall()

                expected_seq = 1
                prev_hash = GENESIS_W7_EVENT_HASH
                exp_lineages: dict[str, tuple[str, str, str, str | None, str]] = {}
                exp_staged: dict[tuple[str, str], str] = {}
                exp_audits: dict[str, tuple[str, str, str, str]] = {}
                exp_witnesses: dict[str, tuple[str, str, str, str]] = {}
                exp_auths: dict[str, tuple[str, str, str, str, str, str]] = {}
                exp_consumed: dict[str, tuple[str, str, str]] = {}
                exp_recovery_receipts: dict[str, tuple[str, str, str, str, str]] = {}
                exp_watermark: tuple[int, int] | None = None

                for r in ev_rows:
                    seq = int(r["seq"])
                    if seq != expected_seq:
                        return _fail(f"sequence_gap: project={proj} expected={expected_seq} got={seq}")
                    if str(r["previous_event_hash"]) != prev_hash:
                        return _fail(f"previous_hash_mismatch: project={proj} seq={seq}")
                    recomputed = _compute_w7_event_hash(
                        project_id=proj,
                        seq=seq,
                        transition_id=str(r["transition_id"]),
                        coordination_id=str(r["coordination_id"]),
                        payload_canonical=str(r["payload_json"]),
                        previous_event_hash=prev_hash,
                        recorded_at=str(r["recorded_at"]),
                    )
                    if recomputed != str(r["event_hash"]):
                        return _fail(f"event_hash_mismatch: project={proj} seq={seq}")
                    prev_hash = recomputed
                    expected_seq += 1
                    total_events += 1

                    try:
                        payload = parse_strict_json(str(r["payload_json"]))
                    except Exception as exc:
                        return _fail(f"malformed_event_payload: {exc}")

                    tid = str(r["transition_id"])
                    if tid == "W7_WATERMARK_ADVANCE":
                        exp_watermark = (int(payload["min_bundle_epoch"]), int(payload["min_revocation_seq"]))
                    elif tid == "W7_AUDIT_VERDICT_RECORDED":
                        av = payload.get("audit_verdict")
                        if not isinstance(av, dict):
                            return _fail(f"missing_audit_verdict_in_event: seq={seq}")
                        av_unsigned = {k: v for k, v in av.items() if k not in {"verdict_digest", "signature"}}
                        if jcs_sha256(av_unsigned) != av.get("verdict_digest"):
                            return _fail(f"audit_verdict_digest_mismatch_in_event: seq={seq}")
                        if w7_trust_bundle is not None:
                            try:
                                verify_cross_layer_audit_verdict(
                                    av,
                                    trust_bundle=w7_trust_bundle,
                                    now_iso=ref_now,
                                    expected_project_id=proj,
                                )
                            except Exception as exc:
                                return _fail(f"audit_verdict_signature_failed: {exc}")
                        exp_audits[str(av["audit_verdict_id"])] = (
                            str(av["coordination_id"]),
                            str(av["verdict"]),
                            str(av["verdict_digest"]),
                            jcs_sha256(av),
                        )
                    else:
                        env = payload.get("envelope")
                        if not isinstance(env, dict):
                            return _fail(f"missing_envelope_in_event: seq={seq}")
                        env_unsigned = {k: v for k, v in env.items() if k not in {"lineage_digest", "signature"}}
                        if jcs_sha256(env_unsigned) != env.get("lineage_digest"):
                            return _fail(f"lineage_digest_mismatch_in_event: seq={seq}")
                        if w7_trust_bundle is not None:
                            try:
                                verify_cross_layer_lineage_envelope(
                                    env,
                                    trust_bundle=w7_trust_bundle,
                                    now_iso=ref_now,
                                    expected_project_id=proj,
                                )
                            except Exception as exc:
                                return _fail(f"lineage_signature_failed: {exc}")
                        exp_lineages[str(env["coordination_id"])] = (
                            str(env["task_id"]),
                            str(env["lifecycle_state"]),
                            str(env["lineage_digest"]),
                            payload.get("ledger_status_preserved"),
                            jcs_sha256(env),
                        )
                        if "staged_execution_evidence" in payload:
                            stg = payload["staged_execution_evidence"]
                            exp_staged[(str(env["coordination_id"]), str(stg["execution_id"]))] = jcs_sha256(stg)
                        if "w5_s3_ledger_identity" in payload:
                            try:
                                if w7_trust_bundle is not None:
                                    _verify_w5_s3_ledger_binding(
                                        payload["w5_s3_ledger_identity"],
                                        expected_project_id=proj,
                                        expected_coordination_id=str(env["coordination_id"]),
                                        expected_l04a_lineage_digest=str(env["lineage_digest"]),
                                        trust_bundle=w7_trust_bundle,
                                        now_iso=ref_now,
                                    )
                                else:
                                    _verify_w5_s3_ledger_binding_structure(
                                        payload["w5_s3_ledger_identity"],
                                        expected_project_id=proj,
                                        expected_coordination_id=str(env["coordination_id"]),
                                        expected_l04a_lineage_digest=str(env["lineage_digest"]),
                                    )
                            except Exception as exc:
                                return _fail(f"w5_s3_ledger_binding_verification_failed: {exc}")
                        if "witness_bundle" in payload:
                            try:
                                wb = _verify_w7b_witness_bundle_crypto(
                                    payload["witness_bundle"],
                                    trust_bundle=w7_trust_bundle,
                                    now_iso=ref_now,
                                    expected_project_id=proj,
                                )
                            except Exception as exc:
                                return _fail(f"witness_bundle_verification_failed: {exc}")
                            exp_witnesses.setdefault(
                                str(wb["witness_bundle_id"]),
                                (
                                    str(wb["coordination_id"]),
                                    str(wb["consistency_status"]),
                                    str(wb["witness_bundle_digest"]),
                                    jcs_sha256(wb),
                                ),
                            )
                        if "reentry_authorization" in payload and tid == "L11":
                            try:
                                ra = _verify_w7b_reentry_auth_crypto(
                                    payload["reentry_authorization"],
                                    trust_bundle=w7_trust_bundle,
                                    now_iso=ref_now,
                                    expected_project_id=proj,
                                )
                            except Exception as exc:
                                return _fail(f"reentry_authorization_verification_failed: {exc}")
                            exp_auths[str(ra["authorization_id"])] = (
                                str(ra["nonce"]),
                                str(ra["coordination_id"]),
                                str(ra["authorized_action"]),
                                str(ra["target_stage"]),
                                str(ra["authorization_digest"]),
                                jcs_sha256(ra),
                            )
                        if "consumed_authorization" in payload:
                            ca = payload["consumed_authorization"]
                            if not isinstance(ca, dict):
                                return _fail(f"malformed_consumed_authorization: seq={seq}")
                            exp_consumed[str(ca["authorization_id"])] = (
                                str(ca["nonce"]),
                                str(ca["coordination_id"]),
                                str(ca["authorization_digest"]),
                            )
                        if "recovery_receipt" in payload and tid in {"L13", "L14", "L15", "L16"}:
                            try:
                                rr = _verify_w7b_recovery_receipt_crypto(
                                    payload["recovery_receipt"],
                                    trust_bundle=w7_trust_bundle,
                                    now_iso=ref_now,
                                    expected_project_id=proj,
                                )
                            except Exception as exc:
                                return _fail(f"recovery_receipt_verification_failed: {exc}")
                            exp_recovery_receipts[str(rr["recovery_receipt_id"])] = (
                                str(rr["coordination_id"]),
                                str(rr["authorization_id"]),
                                str(rr["recovery_outcome"]),
                                str(rr["receipt_digest"]),
                                jcs_sha256(rr),
                            )
                        if "audit_verdict" in payload and tid in {"L13", "L14", "L15", "L16"}:
                            av2 = payload["audit_verdict"]
                            if not isinstance(av2, dict):
                                return _fail(f"missing_recovery_audit_verdict: seq={seq}")
                            av2_unsigned = {k: v for k, v in av2.items() if k not in {"verdict_digest", "signature"}}
                            if jcs_sha256(av2_unsigned) != av2.get("verdict_digest"):
                                return _fail(f"recovery_audit_verdict_digest_mismatch: seq={seq}")
                            if w7_trust_bundle is not None:
                                try:
                                    verify_cross_layer_audit_verdict(
                                        av2,
                                        trust_bundle=w7_trust_bundle,
                                        now_iso=ref_now,
                                        expected_project_id=proj,
                                    )
                                except Exception as exc:
                                    return _fail(f"recovery_audit_verdict_signature_failed: {exc}")
                            exp_audits[str(av2["audit_verdict_id"])] = (
                                str(av2["coordination_id"]),
                                str(av2["verdict"]),
                                str(av2["verdict_digest"]),
                                jcs_sha256(av2),
                            )

                last_tip = prev_hash

                # Cross-check materialized w7_lineages
                lin_rows = conn.execute(
                    "SELECT coordination_id, task_id, lifecycle_state, lineage_digest, envelope_json, ledger_status_preserved "
                    "FROM w7_lineages WHERE project_id = ?",
                    (proj,),
                ).fetchall()
                actual_lineages: dict[str, tuple[str, str, str, str | None, str]] = {}
                for lr in lin_rows:
                    env_mat = parse_strict_json(str(lr["envelope_json"]))
                    env_mat_unsigned = {k: v for k, v in env_mat.items() if k not in {"lineage_digest", "signature"}}
                    if (
                        env_mat["lifecycle_state"] != str(lr["lifecycle_state"])
                        or env_mat["lineage_digest"] != str(lr["lineage_digest"])
                        or jcs_sha256(env_mat_unsigned) != str(lr["lineage_digest"])
                    ):
                        return _fail(f"lineage_materialized_column_mismatch: {lr['coordination_id']}")
                    if w7_trust_bundle is not None:
                        try:
                            verify_cross_layer_lineage_envelope(
                                env_mat,
                                trust_bundle=w7_trust_bundle,
                                now_iso=ref_now,
                                expected_project_id=proj,
                            )
                        except Exception as exc:
                            return _fail(f"materialized_lineage_signature_failed: {exc}")
                    actual_lineages[str(lr["coordination_id"])] = (
                        str(lr["task_id"]),
                        str(lr["lifecycle_state"]),
                        str(lr["lineage_digest"]),
                        lr["ledger_status_preserved"],
                        jcs_sha256(env_mat),
                    )
                if actual_lineages != exp_lineages:
                    return _fail(f"lineages_replay_mismatch: project={proj}")
                total_lineages += len(actual_lineages)

                # Cross-check materialized w7_staged_execution_evidence
                stg_rows = conn.execute(
                    "SELECT coordination_id, execution_id, staged_digest, bundle_json "
                    "FROM w7_staged_execution_evidence WHERE project_id = ?",
                    (proj,),
                ).fetchall()
                actual_staged: dict[tuple[str, str], str] = {}
                for sr in stg_rows:
                    stg_mat = parse_strict_json(str(sr["bundle_json"]))
                    if jcs_sha256(stg_mat) != str(sr["staged_digest"]):
                        return _fail(f"staged_evidence_digest_mismatch: {sr['execution_id']}")
                    actual_staged[(str(sr["coordination_id"]), str(sr["execution_id"]))] = str(sr["staged_digest"])
                if actual_staged != exp_staged:
                    return _fail(f"staged_evidence_replay_mismatch: project={proj}")
                total_staged += len(actual_staged)

                # Cross-check materialized w7_audit_verdicts
                aud_rows = conn.execute(
                    "SELECT audit_verdict_id, coordination_id, verdict, verdict_digest, verdict_json "
                    "FROM w7_audit_verdicts WHERE project_id = ?",
                    (proj,),
                ).fetchall()
                actual_audits: dict[str, tuple[str, str, str, str]] = {}
                for ar in aud_rows:
                    av_mat = parse_strict_json(str(ar["verdict_json"]))
                    av_mat_unsigned = {k: v for k, v in av_mat.items() if k not in {"verdict_digest", "signature"}}
                    if (
                        av_mat["verdict"] != str(ar["verdict"])
                        or av_mat["verdict_digest"] != str(ar["verdict_digest"])
                        or jcs_sha256(av_mat_unsigned) != str(ar["verdict_digest"])
                    ):
                        return _fail(f"audit_verdict_column_mismatch: {ar['audit_verdict_id']}")
                    if w7_trust_bundle is not None:
                        try:
                            verify_cross_layer_audit_verdict(
                                av_mat,
                                trust_bundle=w7_trust_bundle,
                                now_iso=ref_now,
                                expected_project_id=proj,
                            )
                        except Exception as exc:
                            return _fail(f"materialized_audit_verdict_signature_failed: {exc}")
                    actual_audits[str(ar["audit_verdict_id"])] = (
                        str(ar["coordination_id"]),
                        str(ar["verdict"]),
                        str(ar["verdict_digest"]),
                        jcs_sha256(av_mat),
                    )
                if actual_audits != exp_audits:
                    return _fail(f"audit_verdicts_replay_mismatch: project={proj}")
                total_audits += len(actual_audits)

                # Cross-check materialized w7_trust_watermarks
                wm_row = conn.execute(
                    "SELECT min_bundle_epoch, min_revocation_seq FROM w7_trust_watermarks WHERE project_id = ?",
                    (proj,),
                ).fetchone()
                actual_wm = (int(wm_row["min_bundle_epoch"]), int(wm_row["min_revocation_seq"])) if wm_row is not None else None
                if actual_wm != exp_watermark:
                    return _fail(f"watermark_replay_mismatch: project={proj}")

                # Cross-check materialized w7_witness_bundles
                wb_rows = conn.execute(
                    "SELECT witness_bundle_id, coordination_id, consistency_status, witness_bundle_digest, bundle_json "
                    "FROM w7_witness_bundles WHERE project_id = ?",
                    (proj,),
                ).fetchall()
                actual_witnesses: dict[str, tuple[str, str, str, str]] = {}
                for wr in wb_rows:
                    wb_mat = parse_strict_json(str(wr["bundle_json"]))
                    try:
                        _verify_w7b_witness_bundle_crypto(
                            wb_mat,
                            trust_bundle=w7_trust_bundle,
                            now_iso=ref_now,
                            expected_project_id=proj,
                        )
                    except Exception as exc:
                        return _fail(f"materialized_witness_bundle_failed: {exc}")
                    actual_witnesses[str(wr["witness_bundle_id"])] = (
                        str(wr["coordination_id"]),
                        str(wr["consistency_status"]),
                        str(wr["witness_bundle_digest"]),
                        jcs_sha256(wb_mat),
                    )
                if actual_witnesses != exp_witnesses:
                    return _fail(f"witness_bundles_replay_mismatch: project={proj}")
                total_witnesses += len(actual_witnesses)

                # Cross-check materialized w7_recovery_authorizations
                ra_rows = conn.execute(
                    "SELECT authorization_id, nonce, coordination_id, authorized_action, target_stage, authorization_digest, authorization_json "
                    "FROM w7_recovery_authorizations WHERE project_id = ?",
                    (proj,),
                ).fetchall()
                actual_auths: dict[str, tuple[str, str, str, str, str, str]] = {}
                for rar in ra_rows:
                    ra_mat = parse_strict_json(str(rar["authorization_json"]))
                    try:
                        _verify_w7b_reentry_auth_crypto(
                            ra_mat,
                            trust_bundle=w7_trust_bundle,
                            now_iso=ref_now,
                            expected_project_id=proj,
                        )
                    except Exception as exc:
                        return _fail(f"materialized_reentry_auth_failed: {exc}")
                    actual_auths[str(rar["authorization_id"])] = (
                        str(rar["nonce"]),
                        str(rar["coordination_id"]),
                        str(rar["authorized_action"]),
                        str(rar["target_stage"]),
                        str(rar["authorization_digest"]),
                        jcs_sha256(ra_mat),
                    )
                if actual_auths != exp_auths:
                    return _fail(f"recovery_authorizations_replay_mismatch: project={proj}")

                # Cross-check materialized w7_consumed_authorizations
                ca_rows = conn.execute(
                    "SELECT authorization_id, nonce, coordination_id, authorization_digest "
                    "FROM w7_consumed_authorizations WHERE project_id = ?",
                    (proj,),
                ).fetchall()
                actual_consumed: dict[str, tuple[str, str, str]] = {
                    str(cr["authorization_id"]): (
                        str(cr["nonce"]),
                        str(cr["coordination_id"]),
                        str(cr["authorization_digest"]),
                    )
                    for cr in ca_rows
                }
                if actual_consumed != exp_consumed:
                    return _fail(f"consumed_authorizations_replay_mismatch: project={proj}")
                total_consumed_auths += len(actual_consumed)

                # Cross-check materialized w7_recovery_receipts
                rr_rows = conn.execute(
                    "SELECT recovery_receipt_id, coordination_id, authorization_id, recovery_outcome, receipt_digest, receipt_json "
                    "FROM w7_recovery_receipts WHERE project_id = ?",
                    (proj,),
                ).fetchall()
                actual_rr: dict[str, tuple[str, str, str, str, str]] = {}
                for rrr in rr_rows:
                    rr_mat = parse_strict_json(str(rrr["receipt_json"]))
                    try:
                        _verify_w7b_recovery_receipt_crypto(
                            rr_mat,
                            trust_bundle=w7_trust_bundle,
                            now_iso=ref_now,
                            expected_project_id=proj,
                        )
                    except Exception as exc:
                        return _fail(f"materialized_recovery_receipt_failed: {exc}")
                    actual_rr[str(rrr["recovery_receipt_id"])] = (
                        str(rrr["coordination_id"]),
                        str(rrr["authorization_id"]),
                        str(rrr["recovery_outcome"]),
                        str(rrr["receipt_digest"]),
                        jcs_sha256(rr_mat),
                    )
                if actual_rr != exp_recovery_receipts:
                    return _fail(f"recovery_receipts_replay_mismatch: project={proj}")
                total_recovery_receipts += len(actual_rr)

            # Verify append-only SQLite triggers remain intact
            trig_rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' AND name IN "
                "('trg_w7_events_no_update', 'trg_w7_events_no_delete', 'trg_w7_consumed_auth_no_update', 'trg_w7_consumed_auth_no_delete')"
            ).fetchall()
            if {str(r[0]) for r in trig_rows} != {
                "trg_w7_events_no_update",
                "trg_w7_events_no_delete",
                "trg_w7_consumed_auth_no_update",
                "trg_w7_consumed_auth_no_delete",
            }:
                return _fail("append_only_triggers_missing")

            return W7IntegrityReport(
                ok=True,
                project_id=project_id,
                verified_events_count=total_events,
                verified_lineages_count=total_lineages,
                verified_staged_receipts_count=total_staged,
                verified_audit_verdicts_count=total_audits,
                chain_tip_hash=last_tip,
                signature_reverification_performed=sig_checked,
                full_store_rollback_protected=False,
                external_anti_rollback=False,
                trust_tier="ci_same_host_supervisor",
                durability_scope=durability_scope,
                verified_witness_bundles_count=total_witnesses,
                verified_consumed_authorizations_count=total_consumed_auths,
                verified_recovery_receipts_count=total_recovery_receipts,
            )
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# W7LifecycleCoordinator (`W7-04`, `W7-05`, Stage-Boundary Addendum)
# ---------------------------------------------------------------------------


class W7LifecycleCoordinator:
    """Enforces W7-A nominal + containment FSM (`L01`–`L09`, `L17`, `L18`) and blocks `L10`–`L16` fail-closed."""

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
        trusted_upkb_db_path: str | Path | None = None,
        trusted_w5_s3_ledger_path: str | Path | None = None,
    ) -> None:
        if not isinstance(allowed_projects, frozenset) or not allowed_projects:
            raise ValueError("allowed_projects must be a non-empty frozenset")
        self._store = store
        self._trust_bundle = w7_trust_bundle
        self._allowed_projects = allowed_projects
        self._coordinator_id = validate_canonical_agent_id(coordinator_id, "coordinator_id", forbid_placeholders=True)
        self._priv_seed = coordinator_private_key_seed_hex
        self._coord_pub = _ed25519_public_key_from_seed(bytes.fromhex(coordinator_private_key_seed_hex)).hex()
        self._coord_kid = derive_key_id(self._coord_pub)
        self._clock = clock or _utc_now_iso
        self._require_production_crypto = bool(require_production_crypto)

        self._trusted_upkb_canonical_path: str | None = None
        self._trusted_upkb_file_identity: tuple[Any, ...] | None = None
        if trusted_upkb_db_path is not None:
            upkb_p = Path(trusted_upkb_db_path)
            if not upkb_p.exists() or not upkb_p.is_file():
                raise PermissionError(f"w7_trusted_upkb_db_not_found: {upkb_p}")
            if _is_reparse_or_symlink(upkb_p):
                raise PermissionError(f"w7_symlink_or_reparse_rejected: {upkb_p}")
            _verify_parent_chain_no_symlinks(upkb_p.parent)
            self._authenticate_authoritative_upkb_readonly(
                upkb_p=upkb_p,
                project_id=next(iter(sorted(allowed_projects))),
            )
            self._trusted_upkb_canonical_path = str(upkb_p.resolve())
            self._trusted_upkb_file_identity = _capture_file_identity(upkb_p)

        self._trusted_w5_s3_canonical_path: str | None = None
        self._trusted_w5_s3_file_identity: tuple[Any, ...] | None = None
        if trusted_w5_s3_ledger_path is not None:
            s3_p = Path(trusted_w5_s3_ledger_path)
            if not s3_p.exists() or not s3_p.is_file():
                raise PermissionError(f"w7_trusted_w5_s3_ledger_not_found: {s3_p}")
            if _is_reparse_or_symlink(s3_p):
                raise PermissionError(f"w7_symlink_or_reparse_rejected: {s3_p}")
            _verify_parent_chain_no_symlinks(s3_p.parent)
            self._trusted_w5_s3_canonical_path = str(s3_p.resolve())
            self._trusted_w5_s3_file_identity = _capture_file_identity(s3_p)

    def _now(self) -> str:
        ts = self._clock()
        _parse_iso_utc(ts, "now_iso")
        return ts

    def _assert_project_allowed(self, project_id: str) -> str:
        proj = _validate_w7_id(project_id, "project_id")
        if proj not in self._allowed_projects:
            raise PermissionError(f"w7_cross_project_violation: project {proj!r} not in allowed_projects")
        return proj

    def _assert_coordinator_trusted(self, *, project_id: str, now_iso: str) -> None:
        min_ep, min_rs = self._store.get_trust_watermarks(project_id=project_id)
        resolved = self._trust_bundle.resolve_role_pubkey(
            role="lifecycle_coordinator",
            agent_id=self._coordinator_id,
            key_id=self._coord_kid,
            now_iso=now_iso,
            min_bundle_epoch=min_ep,
            min_revocation_seq=min_rs,
        )
        if resolved.lower() != self._coord_pub.lower():
            raise PermissionError("w7_coordinator_pubkey_mismatch")
        self._store.advance_trust_watermarks(
            project_id=project_id,
            bundle_epoch=self._trust_bundle.trust_bundle_epoch,
            revocation_seq=self._trust_bundle.revocation_snapshot_seq,
            recorded_at=now_iso,
        )

    def _load_existing_verified(self, *, project_id: str, coordination_id: str, now_iso: str) -> dict[str, Any]:
        proj = self._assert_project_allowed(project_id)
        env = self._store.get_lineage(project_id=proj, coordination_id=coordination_id)
        if env is None:
            raise ValueError(f"w7_unknown_coordination_id: {coordination_id!r}")
        min_ep, min_rs = self._store.get_trust_watermarks(project_id=proj)
        return verify_cross_layer_lineage_envelope(
            env,
            trust_bundle=self._trust_bundle,
            now_iso=now_iso,
            expected_project_id=proj,
            min_bundle_epoch=min_ep,
            min_revocation_seq=min_rs,
            require_production_crypto=self._require_production_crypto,
        )

    def _commit_signed_state(
        self,
        *,
        transition_id: str,
        coordination_id: str,
        project_id: str,
        task_id: str,
        new_state: str,
        evidence_mode: str,
        task_ledger_head_hash: str,
        task_ledger_sequence: int,
        layer_bindings: Mapping[str, str | None],
        now_iso: str,
        ledger_status_preserved: str | None = None,
        staged_execution_evidence: Mapping[str, Any] | None = None,
        w5_s3_ledger_identity: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        env = sign_cross_layer_lineage_envelope(
            coordination_id=coordination_id,
            project_id=project_id,
            task_id=task_id,
            lifecycle_state=new_state,
            evidence_mode=evidence_mode,
            task_ledger_head_hash=task_ledger_head_hash,
            task_ledger_sequence=task_ledger_sequence,
            layer_bindings=layer_bindings,
            updated_at=now_iso,
            coordinator_id=self._coordinator_id,
            coordinator_private_key_seed_hex=self._priv_seed,
            require_production_crypto=self._require_production_crypto,
        )
        self._store.record_lineage_transition(
            transition_id=transition_id,
            envelope=env,
            ledger_status_preserved=ledger_status_preserved,
            staged_execution_evidence=staged_execution_evidence,
            w5_s3_ledger_identity=w5_s3_ledger_identity,
        )
        return env

    # --- L01: None -> INTAKE ---
    def open_lineage(
        self,
        *,
        coordination_id: str,
        project_id: str,
        task_id: str,
        task_ledger_path: str | Path,
        evidence_mode: str = "v1",
        claim_if_pending: bool = True,
        claim_event_id: str | None = None,
    ) -> dict[str, Any]:
        """L01 (`None -> INTAKE`): initialize lineage bound to frozen `factory_runner.task_ledger` public API."""
        proj = self._assert_project_allowed(project_id)
        cid = _validate_w7_id(coordination_id, "coordination_id")
        tid = _validate_task_id(task_id, "task_id")
        if evidence_mode not in VALID_W7_EVIDENCE_MODES:
            raise ValueError(f"invalid evidence_mode: {evidence_mode!r}")
        now_iso = self._now()
        self._assert_coordinator_trusted(project_id=proj, now_iso=now_iso)
        if self._store.get_lineage(project_id=proj, coordination_id=cid) is not None:
            raise ValueError(f"w7_duplicate_coordination_id: {cid!r}")

        snap: LedgerSnapshot = task_ledger_read_ledger(task_ledger_path, tid)
        if snap.status not in {"pending", "claimed"}:
            raise PermissionError(
                f"w7_forbidden_lifecycle_transition: L01 requires task_ledger status in {{pending, claimed}}, got {snap.status!r}"
            )
        if snap.status == "pending" and claim_if_pending:
            snap = task_ledger_append_event(
                task_ledger_path,
                task_id=tid,
                actor=self._coordinator_id,
                event_type="task.claimed",
                payload={"coordination_id": cid, "project_id": proj},
                expected_head=snap.head_hash,
                event_id=claim_event_id or f"EV-L01-CLAIM-{cid}",
                timestamp=now_iso,
            )

        return self._commit_signed_state(
            transition_id="L01",
            coordination_id=cid,
            project_id=proj,
            task_id=tid,
            new_state="INTAKE",
            evidence_mode=evidence_mode,
            task_ledger_head_hash=snap.head_hash,
            task_ledger_sequence=len(snap.events),
            layer_bindings=empty_w7_layer_bindings(),
            now_iso=now_iso,
        )

    # --- L02: INTAKE -> PLANNED ---
    def record_planned(
        self,
        *,
        project_id: str,
        coordination_id: str,
        research_task_digest: str,
        hypothesis_set_digest: str,
        evidence_bundle_digest: str,
        task_ledger_path: str | Path | None = None,
        start_event_id: str | None = None,
    ) -> dict[str, Any]:
        now_iso = self._now()
        self._assert_coordinator_trusted(project_id=project_id, now_iso=now_iso)
        cur = self._load_existing_verified(project_id=project_id, coordination_id=coordination_id, now_iso=now_iso)
        if cur["lifecycle_state"] != "INTAKE":
            raise PermissionError(f"w7_forbidden_lifecycle_transition: L02 requires INTAKE, got {cur['lifecycle_state']!r}")
        bindings = dict(cur["layer_bindings"])
        bindings["research_task_digest"] = _validate_lower_hex(research_task_digest, _SHA256_LOWER_RE, "research_task_digest")
        bindings["hypothesis_set_digest"] = _validate_lower_hex(hypothesis_set_digest, _SHA256_LOWER_RE, "hypothesis_set_digest")
        bindings["evidence_bundle_digest"] = _validate_lower_hex(evidence_bundle_digest, _SHA256_LOWER_RE, "evidence_bundle_digest")

        head_hash = cur["task_ledger_head_hash"]
        seq_len = int(cur["task_ledger_sequence"])
        if task_ledger_path is not None:
            snap = task_ledger_read_ledger(task_ledger_path, cur["task_id"])
            if snap.status == "claimed":
                snap = task_ledger_append_event(
                    task_ledger_path,
                    task_id=cur["task_id"],
                    actor=self._coordinator_id,
                    event_type="task.started",
                    payload={"coordination_id": coordination_id, "research_task_digest": bindings["research_task_digest"]},
                    expected_head=snap.head_hash,
                    event_id=start_event_id or f"EV-L02-START-{coordination_id}",
                    timestamp=now_iso,
                )
            head_hash = snap.head_hash
            seq_len = len(snap.events)

        return self._commit_signed_state(
            transition_id="L02",
            coordination_id=coordination_id,
            project_id=cur["project_id"],
            task_id=cur["task_id"],
            new_state="PLANNED",
            evidence_mode=cur["evidence_mode"],
            task_ledger_head_hash=head_hash,
            task_ledger_sequence=seq_len,
            layer_bindings=bindings,
            now_iso=now_iso,
        )

    # --- L03: PLANNED -> PREREGISTERED ---
    def record_preregistered(
        self,
        *,
        project_id: str,
        coordination_id: str,
        w6_episode_id: str,
        experiment_spec_digest: str,
    ) -> dict[str, Any]:
        now_iso = self._now()
        self._assert_coordinator_trusted(project_id=project_id, now_iso=now_iso)
        cur = self._load_existing_verified(project_id=project_id, coordination_id=coordination_id, now_iso=now_iso)
        if cur["lifecycle_state"] != "PLANNED":
            raise PermissionError(f"w7_forbidden_lifecycle_transition: L03 requires PLANNED, got {cur['lifecycle_state']!r}")
        bindings = dict(cur["layer_bindings"])
        bindings["w6_episode_id"] = _validate_w7_id(w6_episode_id, "w6_episode_id")
        bindings["experiment_spec_digest"] = _validate_lower_hex(experiment_spec_digest, _SHA256_LOWER_RE, "experiment_spec_digest")
        return self._commit_signed_state(
            transition_id="L03",
            coordination_id=coordination_id,
            project_id=cur["project_id"],
            task_id=cur["task_id"],
            new_state="PREREGISTERED",
            evidence_mode=cur["evidence_mode"],
            task_ledger_head_hash=cur["task_ledger_head_hash"],
            task_ledger_sequence=int(cur["task_ledger_sequence"]),
            layer_bindings=bindings,
            now_iso=now_iso,
        )

    # --- L04a: PREREGISTERED -> EXECUTING (Verified W5-S3 Authorization, Manifest, Sandbox Probe, Pins & Ledger Binding) ---
    def record_executing(
        self,
        *,
        project_id: str,
        coordination_id: str,
        execution_id: str,
        execution_authorization: Mapping[str, Any],
        execution_binding_manifest: Mapping[str, Any],
        experiment_spec: Mapping[str, Any],
        tool_registry: ToolAllowlistRegistry,
        s3_trust_bundle: TrustBundle,
        platform_policy: PlatformResourcePolicy,
        w5_s3_ledger: ExecutionLedgerStore,
        expected_audience: str,
        expected_executor_id: str,
        expected_attestor_id: str,
        expected_dataset_manifest_digest: str | None = None,
        expected_sandbox_policy_digest: str | None = None,
        expected_resource_policy_digest: str | None = None,
        expected_attestor_policy_digest: str | None = None,
        expected_authorization_policy_digest: str | None = None,
    ) -> dict[str, Any]:
        """L04a (`PREREGISTERED -> EXECUTING`): verify frozen W5-S3 authorization, manifest, sandbox probe & pins."""
        now_iso = self._now()
        self._assert_coordinator_trusted(project_id=project_id, now_iso=now_iso)
        cur = self._load_existing_verified(project_id=project_id, coordination_id=coordination_id, now_iso=now_iso)
        if cur["lifecycle_state"] != "PREREGISTERED":
            raise PermissionError(
                f"w7_forbidden_lifecycle_transition: L04a requires PREREGISTERED, got {cur['lifecycle_state']!r}"
            )
        clean_exec_id = _validate_ext_id_opt(execution_id, "execution_id")
        if clean_exec_id is None:
            raise ValueError("L04a requires non-empty execution_id")

        spec_plain = _unfreeze_for_json(experiment_spec)
        auth_plain = _unfreeze_for_json(execution_authorization)
        manifest_plain = _unfreeze_for_json(execution_binding_manifest)

        # 1. Cryptographic binding to pre-registered L03 experiment_spec_digest & project isolation
        spec_digest = _load_w5_contract_validator().require_valid_w5_contract(spec_plain)
        if spec_digest != cur["layer_bindings"]["experiment_spec_digest"]:
            raise PermissionError(
                f"w7_l04a_experiment_spec_digest_mismatch: {spec_digest!r} != {cur['layer_bindings']['experiment_spec_digest']!r}"
            )
        if str(spec_plain.get("project_id")) != cur["project_id"] or str(auth_plain.get("project_id")) != cur["project_id"]:
            raise PermissionError("w7_cross_project_violation: L04a experiment_spec/authorization project_id mismatch")

        # 2. Frozen W5-S3 ExecutionBindingManifest & ExecutionAuthorization verification (signature, TTL, bindings)
        try:
            verify_execution_binding_manifest(
                manifest=manifest_plain,
                experiment_spec=spec_plain,
                tool_registry=tool_registry,
                expected_dataset_manifest_digest=expected_dataset_manifest_digest,
                expected_sandbox_policy_digest=expected_sandbox_policy_digest,
                expected_resource_policy_digest=expected_resource_policy_digest,
                expected_attestor_policy_digest=expected_attestor_policy_digest,
            )
            verified_auth = verify_execution_authorization(
                authorization=auth_plain,
                manifest=manifest_plain,
                experiment_spec=spec_plain,
                tool_registry=tool_registry,
                trust_bundle=s3_trust_bundle,
                platform_policy=platform_policy,
                expected_audience=expected_audience,
                expected_executor_id=expected_executor_id,
                expected_attestor_id=expected_attestor_id,
                reference_time=now_iso,
                expected_dataset_manifest_digest=expected_dataset_manifest_digest,
                expected_sandbox_policy_digest=expected_sandbox_policy_digest,
                expected_resource_policy_digest=expected_resource_policy_digest,
                expected_attestor_policy_digest=expected_attestor_policy_digest,
                expected_authorization_policy_digest=expected_authorization_policy_digest,
                require_production_crypto=self._require_production_crypto,
            )
        except PermissionError:
            raise
        except Exception as exc:
            raise PermissionError(f"w7_l04a_authorization_verification_failed: {exc}") from exc

        # 3. Verify all 3 literal Handler v2 / worker entrypoint source pins
        try:
            if verify_handler_v2_source_pin() != PINNED_HANDLER_V2_SOURCE_SHA256:
                raise PermissionError("w7_l04a_handler_v2_source_pin_mismatch")
            if _verify_linux_worker_entrypoint_bytes() != PINNED_LINUX_WORKER_ENTRYPOINT_SHA256:
                raise PermissionError("w7_l04a_linux_entrypoint_pin_mismatch")
            if _verify_windows_worker_entrypoint_bytes() != PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256:
                raise PermissionError("w7_l04a_windows_entrypoint_pin_mismatch")
        except PermissionError:
            raise
        except Exception as exc:
            raise PermissionError(f"w7_l04a_pin_verification_failed: {exc}") from exc

        # 4. Real host OS sandbox capability probe MUST succeed fail-closed
        caps = probe_windows_sandbox_capabilities() if _IS_WINDOWS else probe_linux_sandbox_capabilities()
        if not getattr(caps, "available", False):
            raise PermissionError(f"w7_l04a_sandbox_capabilities_unavailable: {getattr(caps, 'reason', 'unknown')}")

        auth_id = _validate_ext_id_opt(verified_auth.authorization_id, "execution_authorization_id")
        if auth_id is None:
            raise PermissionError("w7_l04a_invalid_verified_authorization_id")

        # 5. Mandatory trusted W5-S3 ExecutionLedgerStore anchor, authentic type & Ed25519-signed binding (R5-01, R5-02)
        if self._trusted_w5_s3_canonical_path is None or self._trusted_w5_s3_file_identity is None:
            raise PermissionError(
                "w7_trusted_w5_s3_ledger_anchor_not_configured: coordinator must pin trusted_w5_s3_ledger_path"
            )
        s3_path = _assert_authentic_w5_s3_ledger_instance(w5_s3_ledger)
        s3_canon = str(s3_path.resolve())
        s3_fid = _capture_file_identity(s3_path)
        if s3_canon != self._trusted_w5_s3_canonical_path or s3_fid != self._trusted_w5_s3_file_identity:
            raise PermissionError(
                "w7_l04a_w5_s3_ledger_identity_mismatch: supplied ExecutionLedgerStore does not match trusted coordinator ledger"
            )

        bindings = dict(cur["layer_bindings"])
        bindings["execution_id"] = clean_exec_id
        bindings["execution_authorization_id"] = auth_id
        l04a_env = sign_cross_layer_lineage_envelope(
            coordination_id=coordination_id,
            project_id=cur["project_id"],
            task_id=cur["task_id"],
            lifecycle_state="EXECUTING",
            evidence_mode=cur["evidence_mode"],
            task_ledger_head_hash=cur["task_ledger_head_hash"],
            task_ledger_sequence=int(cur["task_ledger_sequence"]),
            layer_bindings=bindings,
            updated_at=now_iso,
            coordinator_id=self._coordinator_id,
            coordinator_private_key_seed_hex=self._priv_seed,
            require_production_crypto=self._require_production_crypto,
        )
        signed_ledger_binding = _sign_w5_s3_ledger_binding(
            coordination_id=coordination_id,
            project_id=cur["project_id"],
            task_id=cur["task_id"],
            execution_id=clean_exec_id,
            authorization_id=auth_id,
            l04a_lineage_digest=l04a_env["lineage_digest"],
            canonical_path=s3_canon,
            file_identity=list(s3_fid),
            bound_at=now_iso,
            coordinator_id=self._coordinator_id,
            coordinator_private_key_seed_hex=self._priv_seed,
            require_production_crypto=self._require_production_crypto,
        )
        self._store.record_lineage_transition(
            transition_id="L04a",
            envelope=l04a_env,
            w5_s3_ledger_identity=signed_ledger_binding,
        )
        return l04a_env

    # --- L04b: EXECUTING -> RECEIPT_CAPTURED (Write-Ahead Staged Verified W5-S3 Evidence) ---
    def capture_execution_receipt(
        self,
        *,
        project_id: str,
        coordination_id: str,
        execution_receipt: Mapping[str, Any],
        raw_provenance_receipt: str,
        telemetry_envelope: Mapping[str, Any],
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
        """L04b (`EXECUTING -> RECEIPT_CAPTURED`): verify W5-S3 receipt DAG + Handler v2 diagnostics & stage atomically."""
        now_iso = self._now()
        self._assert_coordinator_trusted(project_id=project_id, now_iso=now_iso)
        cur = self._load_existing_verified(project_id=project_id, coordination_id=coordination_id, now_iso=now_iso)
        if cur["lifecycle_state"] != "EXECUTING":
            raise PermissionError(
                f"w7_forbidden_lifecycle_transition: L04b requires EXECUTING, got {cur['lifecycle_state']!r}"
            )
        rec_plain = _unfreeze_for_json(execution_receipt)
        tel_plain = _unfreeze_for_json(telemetry_envelope)
        spec_plain = _unfreeze_for_json(experiment_spec)
        auth_plain = _unfreeze_for_json(execution_authorization)

        if str(rec_plain.get("execution_id")) != cur["layer_bindings"]["execution_id"]:
            raise PermissionError("w7_execution_id_mismatch_on_receipt_capture")
        if str(rec_plain.get("project_id")) != cur["project_id"]:
            raise PermissionError("w7_cross_project_violation: execution_receipt project_id mismatch")
        if str(auth_plain.get("authorization_id")) != cur["layer_bindings"]["execution_authorization_id"]:
            raise PermissionError("w7_l04b_authorization_id_mismatch")
        spec_digest = _load_w5_contract_validator().require_valid_w5_contract(spec_plain)
        if spec_digest != cur["layer_bindings"]["experiment_spec_digest"]:
            raise PermissionError("w7_l04b_experiment_spec_digest_mismatch")
        if not isinstance(raw_provenance_receipt, str) or not raw_provenance_receipt.strip():
            raise ValueError("raw_provenance_receipt must be non-empty")
        if not isinstance(output_artifacts, Mapping) or not output_artifacts:
            raise ValueError("output_artifacts must be a non-empty mapping of filename -> bytes")
        for art_name, art_bytes in output_artifacts.items():
            if not isinstance(art_name, str) or not art_name.strip() or not isinstance(art_bytes, (bytes, bytearray)):
                raise ValueError(f"output_artifacts[{art_name!r}] must map str -> bytes")

        # 1. Mandatory frozen W5-S3 `verify_execution_receipt_dag(...)`
        protocol_digest = str(spec_plain.get("protocol", {}).get("protocol_digest", ""))
        auth_digest = jcs_sha256(auth_plain)
        try:
            verify_execution_receipt_dag(
                execution_receipt=rec_plain,
                raw_provenance_receipt=raw_provenance_receipt,
                telemetry_envelope=tel_plain,
                trust_bundle=s3_trust_bundle,
                reference_time=now_iso,
                expected_project_id=cur["project_id"],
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
                expected_output_artifacts={str(k): bytes(v) for k, v in output_artifacts.items()},
                require_production_crypto=self._require_production_crypto,
            )
        except PermissionError:
            raise
        except Exception as exc:
            raise PermissionError(f"w7_l04b_receipt_dag_verification_failed: {exc}") from exc

        # 2. Mandatory frozen `verify_handler_v2_evidence_diagnostics(...)` for Handler v2 specs (or when research_task provided)
        spec_tool_id = str(spec_plain.get("allowlisted_tool_id") or spec_plain.get("tool_id") or "")
        if spec_tool_id == HANDLER_V2_TOOL_ID or research_task is not None:
            if research_task is None or input_artifacts is None:
                raise PermissionError(
                    "w7_l04b_handler_v2_diagnostics_inputs_required: research_task and input_artifacts are mandatory for Handler v2"
                )
            try:
                verify_handler_v2_evidence_diagnostics(
                    research_task=_unfreeze_for_json(research_task),
                    experiment_spec=spec_plain,
                    tool_parameters=spec_plain["tool_parameters"],
                    execution_receipt=rec_plain,
                    telemetry_envelope=tel_plain,
                    input_artifacts={str(k): bytes(v) for k, v in input_artifacts.items()},
                    output_artifacts={str(k): bytes(v) for k, v in output_artifacts.items()},
                )
            except PermissionError:
                raise
            except Exception as exc:
                raise PermissionError(f"w7_l04b_handler_v2_diagnostics_failed: {exc}") from exc

        # Derive output_artifacts_sha256 strictly from verified bytes (NEVER unverified caller claims)
        verified_out_hashes = {
            str(k): hashlib.sha256(bytes(v)).hexdigest()
            for k, v in sorted(output_artifacts.items())
        }
        staged_bundle = {
            "execution_id": cur["layer_bindings"]["execution_id"],
            "execution_authorization_id": cur["layer_bindings"]["execution_authorization_id"],
            "execution_receipt": rec_plain,
            "raw_provenance_receipt": raw_provenance_receipt,
            "telemetry_envelope": tel_plain,
            "output_artifacts_sha256": verified_out_hashes,
        }
        bindings = dict(cur["layer_bindings"])
        bindings["execution_receipt_digest"] = jcs_sha256(rec_plain)
        bindings["telemetry_envelope_digest"] = jcs_sha256(tel_plain)
        bindings["staged_execution_evidence_digest"] = jcs_sha256(staged_bundle)

        return self._commit_signed_state(
            transition_id="L04b",
            coordination_id=coordination_id,
            project_id=cur["project_id"],
            task_id=cur["task_id"],
            new_state="RECEIPT_CAPTURED",
            evidence_mode=cur["evidence_mode"],
            task_ledger_head_hash=cur["task_ledger_head_hash"],
            task_ledger_sequence=int(cur["task_ledger_sequence"]),
            layer_bindings=bindings,
            now_iso=now_iso,
            staged_execution_evidence=staged_bundle,
        )

    # --- L05: RECEIPT_CAPTURED -> CRITIC_VERIFIED ---
    def record_critic_verified(
        self,
        *,
        project_id: str,
        coordination_id: str,
        critic_report_digest: str,
        verification_decision_digest: str,
        verification_attestation_digest: str | None = None,
    ) -> dict[str, Any]:
        now_iso = self._now()
        self._assert_coordinator_trusted(project_id=project_id, now_iso=now_iso)
        cur = self._load_existing_verified(project_id=project_id, coordination_id=coordination_id, now_iso=now_iso)
        if cur["lifecycle_state"] != "RECEIPT_CAPTURED":
            raise PermissionError(
                f"w7_forbidden_lifecycle_transition: L05 requires RECEIPT_CAPTURED, got {cur['lifecycle_state']!r}"
            )
        bindings = dict(cur["layer_bindings"])
        bindings["critic_report_digest"] = _validate_lower_hex(critic_report_digest, _SHA256_LOWER_RE, "critic_report_digest")
        bindings["verification_decision_digest"] = _validate_lower_hex(
            verification_decision_digest, _SHA256_LOWER_RE, "verification_decision_digest"
        )
        bindings["verification_attestation_digest"] = _validate_hex64_opt(
            verification_attestation_digest, "verification_attestation_digest"
        )
        return self._commit_signed_state(
            transition_id="L05",
            coordination_id=coordination_id,
            project_id=cur["project_id"],
            task_id=cur["task_id"],
            new_state="CRITIC_VERIFIED",
            evidence_mode=cur["evidence_mode"],
            task_ledger_head_hash=cur["task_ledger_head_hash"],
            task_ledger_sequence=int(cur["task_ledger_sequence"]),
            layer_bindings=bindings,
            now_iso=now_iso,
        )

    # --- L06: CRITIC_VERIFIED -> EXPERIENCE_LEARNED ---
    def record_experience_learned(
        self,
        *,
        project_id: str,
        coordination_id: str,
        w6_episode_digest: str,
        w6_candidate_lesson_digest: str | None = None,
    ) -> dict[str, Any]:
        now_iso = self._now()
        self._assert_coordinator_trusted(project_id=project_id, now_iso=now_iso)
        cur = self._load_existing_verified(project_id=project_id, coordination_id=coordination_id, now_iso=now_iso)
        if cur["lifecycle_state"] != "CRITIC_VERIFIED":
            raise PermissionError(
                f"w7_forbidden_lifecycle_transition: L06 requires CRITIC_VERIFIED, got {cur['lifecycle_state']!r}"
            )
        bindings = dict(cur["layer_bindings"])
        bindings["w6_episode_digest"] = _validate_lower_hex(w6_episode_digest, _SHA256_LOWER_RE, "w6_episode_digest")
        bindings["w6_candidate_lesson_digest"] = _validate_hex64_opt(
            w6_candidate_lesson_digest, "w6_candidate_lesson_digest"
        )
        return self._commit_signed_state(
            transition_id="L06",
            coordination_id=coordination_id,
            project_id=cur["project_id"],
            task_id=cur["task_id"],
            new_state="EXPERIENCE_LEARNED",
            evidence_mode=cur["evidence_mode"],
            task_ledger_head_hash=cur["task_ledger_head_hash"],
            task_ledger_sequence=int(cur["task_ledger_sequence"]),
            layer_bindings=bindings,
            now_iso=now_iso,
        )

    # --- L07: EXPERIENCE_LEARNED -> PROPOSAL_STAGED ---
    def record_proposal_staged(
        self,
        *,
        project_id: str,
        coordination_id: str,
        w5_proposal_id: str,
        w5_proposal_digest: str,
    ) -> dict[str, Any]:
        now_iso = self._now()
        self._assert_coordinator_trusted(project_id=project_id, now_iso=now_iso)
        cur = self._load_existing_verified(project_id=project_id, coordination_id=coordination_id, now_iso=now_iso)
        if cur["lifecycle_state"] != "EXPERIENCE_LEARNED":
            raise PermissionError(
                f"w7_forbidden_lifecycle_transition: L07 requires EXPERIENCE_LEARNED, got {cur['lifecycle_state']!r}"
            )
        if cur["layer_bindings"]["verification_attestation_digest"] is None:
            raise PermissionError("w7_proposal_staging_requires_verified_attestation")
        if cur["layer_bindings"]["w6_candidate_lesson_digest"] is None:
            raise PermissionError("w7_proposal_staging_requires_approved_candidate_lesson")
        bindings = dict(cur["layer_bindings"])
        bindings["w5_proposal_id"] = _validate_ext_id_opt(w5_proposal_id, "w5_proposal_id")
        if bindings["w5_proposal_id"] is None:
            raise ValueError("L07 requires non-empty w5_proposal_id")
        bindings["w5_proposal_digest"] = _validate_lower_hex(w5_proposal_digest, _SHA256_LOWER_RE, "w5_proposal_digest")
        return self._commit_signed_state(
            transition_id="L07",
            coordination_id=coordination_id,
            project_id=cur["project_id"],
            task_id=cur["task_id"],
            new_state="PROPOSAL_STAGED",
            evidence_mode=cur["evidence_mode"],
            task_ledger_head_hash=cur["task_ledger_head_hash"],
            task_ledger_sequence=int(cur["task_ledger_sequence"]),
            layer_bindings=bindings,
            now_iso=now_iso,
        )

    # --- L08: PROPOSAL_STAGED -> COMMITTED_DELIVERED ---
    def record_committed_delivered(
        self,
        *,
        project_id: str,
        coordination_id: str,
        w5_publication_receipt_digest: str,
        w5_promotion_receipt_digest: str | None = None,
        task_evidence_v2_context_digest: str | None = None,
        task_ledger_path: str | Path | None = None,
        task_ledger_head_hash: str | None = None,
        task_ledger_sequence: int | None = None,
    ) -> dict[str, Any]:
        now_iso = self._now()
        self._assert_coordinator_trusted(project_id=project_id, now_iso=now_iso)
        cur = self._load_existing_verified(project_id=project_id, coordination_id=coordination_id, now_iso=now_iso)
        if cur["lifecycle_state"] != "PROPOSAL_STAGED":
            raise PermissionError(
                f"w7_forbidden_lifecycle_transition: L08 requires PROPOSAL_STAGED, got {cur['lifecycle_state']!r}"
            )
        bindings = dict(cur["layer_bindings"])
        bindings["w5_publication_receipt_digest"] = _validate_lower_hex(
            w5_publication_receipt_digest, _SHA256_LOWER_RE, "w5_publication_receipt_digest"
        )
        bindings["w5_promotion_receipt_digest"] = _validate_hex64_opt(
            w5_promotion_receipt_digest, "w5_promotion_receipt_digest"
        )
        bindings["task_evidence_v2_context_digest"] = _validate_hex64_opt(
            task_evidence_v2_context_digest, "task_evidence_v2_context_digest"
        )
        head_hash = cur["task_ledger_head_hash"]
        seq_len = int(cur["task_ledger_sequence"])
        if task_ledger_path is not None:
            snap = task_ledger_read_ledger(task_ledger_path, cur["task_id"])
            head_hash = snap.head_hash
            seq_len = len(snap.events)
        elif task_ledger_head_hash is not None and task_ledger_sequence is not None:
            head_hash = _validate_lower_hex(task_ledger_head_hash, _SHA256_LOWER_RE, "task_ledger_head_hash")
            seq_len = int(task_ledger_sequence)

        return self._commit_signed_state(
            transition_id="L08",
            coordination_id=coordination_id,
            project_id=cur["project_id"],
            task_id=cur["task_id"],
            new_state="COMMITTED_DELIVERED",
            evidence_mode=cur["evidence_mode"],
            task_ledger_head_hash=head_hash,
            task_ledger_sequence=seq_len,
            layer_bindings=bindings,
            now_iso=now_iso,
        )

    # --- L09: <non-terminal> -> OUTCOME_UNKNOWN (Section 8.2 Task Ledger Compatibility) ---
    def record_outcome_unknown(
        self,
        *,
        project_id: str,
        coordination_id: str,
        reason: str,
        task_ledger_path: str | Path | None = None,
        block_event_id: str | None = None,
    ) -> dict[str, Any]:
        """L09: freeze side effects into OUTCOME_UNKNOWN obeying exact Section 8.2 `task_ledger.py` table."""
        now_iso = self._now()
        self._assert_coordinator_trusted(project_id=project_id, now_iso=now_iso)
        cur = self._load_existing_verified(project_id=project_id, coordination_id=coordination_id, now_iso=now_iso)
        if cur["lifecycle_state"] in TERMINAL_W7_LIFECYCLE_STATES:
            raise PermissionError(
                f"w7_forbidden_lifecycle_transition: L09 forbidden from terminal state {cur['lifecycle_state']!r}"
            )
        clean_reason = _validate_nonempty_trimmed(reason, "reason")

        head_hash = cur["task_ledger_head_hash"]
        seq_len = int(cur["task_ledger_sequence"])
        target_state = "OUTCOME_UNKNOWN"
        preserved_status: str | None = None

        if task_ledger_path is not None:
            try:
                snap = task_ledger_read_ledger(task_ledger_path, cur["task_id"])
            except LedgerIntegrityError:
                target_state = "QUARANTINED"
                preserved_status = "ledger_integrity_error"
            except LedgerError:
                target_state = "OUTCOME_UNKNOWN"
                preserved_status = "ledger_unavailable"
            else:
                head_hash = snap.head_hash
                seq_len = len(snap.events)
                if snap.status in {"pending", "claimed", "running"}:
                    snap = task_ledger_append_event(
                        task_ledger_path,
                        task_id=cur["task_id"],
                        actor=self._coordinator_id,
                        event_type="task.blocked",
                        payload={"coordination_id": coordination_id, "reason": clean_reason},
                        expected_head=snap.head_hash,
                        event_id=block_event_id or f"EV-L09-BLOCK-{coordination_id}-{seq_len + 1}",
                        timestamp=now_iso,
                    )
                    head_hash = snap.head_hash
                    seq_len = len(snap.events)
                elif snap.status == "blocked":
                    preserved_status = "blocked"
                elif snap.status == "verified":
                    # Section 8.2: task.blocked is ILLEGAL from `verified` in frozen task_ledger.py!
                    # Preserve task_ledger untouched until recovery yields task.completed or task.failed.
                    preserved_status = "verified"
                elif snap.status in {"completed", "failed"}:
                    # Section 8.2: non-terminal W7 lineage contradicts terminal task_ledger -> QUARANTINED!
                    target_state = "QUARANTINED"
                    preserved_status = f"w7_task_ledger_terminal_mismatch:{snap.status}"
                elif snap.status is None:
                    preserved_status = "empty"

        return self._commit_signed_state(
            transition_id="L09",
            coordination_id=coordination_id,
            project_id=cur["project_id"],
            task_id=cur["task_id"],
            new_state=target_state,
            evidence_mode=cur["evidence_mode"],
            task_ledger_head_hash=head_hash,
            task_ledger_sequence=seq_len,
            layer_bindings=cur["layer_bindings"],
            now_iso=now_iso,
            ledger_status_preserved=preserved_status,
        )

    # --- L17: Clean Nominal Non-Publication Closure (NOT COMPENSATE_ABORT, ZERO RecoveryReceipt) ---
    @staticmethod
    def _verify_signed_w5_s4_non_publication_decision(
        *,
        decision_envelope: Mapping[str, Any],
        s4_trust_bundle: W5S4TrustBundle,
        s4_pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
        expected_project_id: str,
        expected_research_task_id: str,
        expected_execution_id: str,
        expected_experiment_id: str,
        expected_decision_digest: str,
        now_iso: str,
        require_production_crypto: bool = False,
    ) -> dict[str, Any]:
        """Verify signed frozen W5-S4 `VerificationDecisionEnvelope` proves scientific non-publication for THIS lineage."""
        env_plain = _unfreeze_for_json(decision_envelope)
        if env_plain.get("contract") != "factory.w5.verification-decision-envelope" or env_plain.get("contract_version") != 1:
            raise PermissionError("w7_l17_invalid_w5_s4_decision_contract")
        if str(env_plain.get("project_id")) != expected_project_id:
            raise PermissionError("w7_cross_project_violation: W5-S4 decision_envelope project_id mismatch")
        if str(env_plain.get("research_task_id")) != expected_research_task_id:
            raise PermissionError(
                f"w7_l17_w5_s4_lineage_binding_mismatch: decision research_task_id {env_plain.get('research_task_id')!r} != {expected_research_task_id!r}"
            )
        if str(env_plain.get("execution_id")) != expected_execution_id:
            raise PermissionError(
                f"w7_l17_w5_s4_lineage_binding_mismatch: decision execution_id {env_plain.get('execution_id')!r} != {expected_execution_id!r}"
            )
        if str(env_plain.get("experiment_id")) != expected_experiment_id:
            raise PermissionError(
                f"w7_l17_w5_s4_lineage_binding_mismatch: decision experiment_id {env_plain.get('experiment_id')!r} != {expected_experiment_id!r}"
            )
        dec_digest = jcs_sha256(env_plain)
        if dec_digest != expected_decision_digest:
            raise PermissionError(
                f"w7_l17_w5_s4_decision_digest_mismatch: {dec_digest!r} != {expected_decision_digest!r}"
            )
        s4_trust_bundle.assert_fresh_and_authenticated(
            reference_time=now_iso,
            pinned_trust_root_pubkeys=s4_pinned_trust_root_pubkeys,
            require_production_crypto=require_production_crypto,
        )
        ver_id = str(env_plain.get("verifier_agent_id", ""))
        ver_kid = str(env_plain.get("verifier_key_id", ""))
        ver_sig = str(env_plain.get("signature", ""))
        att_id = env_plain.get("attestation_id")
        ver_pub = s4_trust_bundle.resolve_verifier_pubkey(
            verifier_agent_id=ver_id,
            key_id=ver_kid,
            attestation_id=str(att_id) if isinstance(att_id, str) and att_id else None,
        )
        unsigned_env = {k: v for k, v in env_plain.items() if k != "signature"}
        if not _ed25519_verify_payload(
            ver_pub,
            _domain_signing_bytes(DOMAIN_VERIFICATION_DECISION_ENVELOPE_V1, unsigned_env),
            ver_sig,
            require_production_crypto=require_production_crypto,
        ):
            raise PermissionError("w7_l17_invalid_w5_s4_decision_signature")
        verdict = str(env_plain.get("verdict", ""))
        epistemic = str(env_plain.get("epistemic_outcome", ""))
        allowed_verdicts = {"REJECTED", "REFUSED"}
        allowed_epistemic = {
            "SCIENTIFIC_REJECT",
            "SCIENTIFIC_CHALLENGE",
            "SCIENTIFIC_ABSTAIN",
            "UNINTERPRETABLE_OPERATIONAL_REFUSAL",
        }
        if verdict not in allowed_verdicts or epistemic not in allowed_epistemic:
            raise PermissionError(
                f"w7_l17_ineligible_w5_s4_verdict: verdict={verdict!r} epistemic_outcome={epistemic!r} "
                "does not prove scientific non-publication"
            )
        return {
            "proof_source": "w5_s4_decision_envelope",
            "decision_envelope_digest": dec_digest,
            "execution_id": expected_execution_id,
            "experiment_id": expected_experiment_id,
            "research_task_id": expected_research_task_id,
            "verdict": verdict,
            "epistemic_outcome": epistemic,
        }

    @staticmethod
    def _assert_zero_downstream_w5_s5_writes_readonly(
        *,
        project_id: str,
        coordination_id: str,
        layer_bindings: Mapping[str, str | None],
        w5_s5_staging_store: W5S5PublicationStagingStore,
        w5_s5_promotion_store: W5S5PromotionLedgerStore,
        upkb_db_path: str | Path,
        verified_experiment_id: str | None = None,
        trusted_upkb_canonical_path: str | None = None,
        trusted_upkb_file_identity: tuple[Any, ...] | None = None,
    ) -> None:
        """Mandatory read-only verification across W5-S5 stores AND authoritative UPKB DB confirming ZERO T10/T11/T12 writes."""
        if (
            layer_bindings.get("w5_proposal_id") is not None
            or layer_bindings.get("w5_publication_receipt_digest") is not None
            or layer_bindings.get("w5_promotion_receipt_digest") is not None
        ):
            raise PermissionError("w7_l17_forbidden_with_downstream_w5_s5_writes")
        if upkb_db_path is None:
            raise PermissionError("w7_l17_requires_upkb_db_path: authoritative UPKB DB path is mandatory for L17")

        # 1. Inspect W5-S5 T10/T11 PublicationStagingStore strictly read-only
        if w5_s5_staging_store.list_inflight_publications():
            for pub in w5_s5_staging_store.list_inflight_publications():
                if str(pub.get("project_id", "")) == project_id:
                    raise PermissionError("w7_l17_forbidden_inflight_t11_publication_detected")
        if w5_s5_staging_store.count_proposals() > 0:
            # Read-only inspect staging SQLite to verify zero proposals/receipts belong to this lineage
            st_path = Path(w5_s5_staging_store.db_path)
            conn = sqlite3.connect(f"{st_path.as_uri()}?mode=ro", uri=True, timeout=5.0)
            try:
                conn.execute("PRAGMA query_only = ON;")
                rows = conn.execute(
                    "SELECT proposal_id, execution_id, proposal_json FROM w5_s5_proposals WHERE project_id = ?",
                    (project_id,),
                ).fetchall()
                needles = [
                    x
                    for x in (
                        coordination_id,
                        layer_bindings.get("execution_id"),
                        verified_experiment_id,
                        layer_bindings.get("verification_decision_digest"),
                        layer_bindings.get("w6_episode_id"),
                        layer_bindings.get("w6_candidate_lesson_digest"),
                    )
                    if x
                ]
                for pid, exec_id, pjson in rows:
                    if layer_bindings.get("execution_id") and str(exec_id) == layer_bindings["execution_id"]:
                        raise PermissionError(
                            f"w7_l17_forbidden_downstream_t10_proposal_detected: proposal_id={pid!r}"
                        )
                    p_str = str(pjson)
                    if any(n in p_str for n in needles):
                        raise PermissionError(
                            f"w7_l17_forbidden_downstream_t10_proposal_detected: proposal_id={pid!r}"
                        )
                rec_rows = conn.execute(
                    "SELECT receipt_id, receipt_json FROM w5_s5_publication_receipts WHERE project_id = ?",
                    (project_id,),
                ).fetchall()
                for rid, rjson in rec_rows:
                    if any(n in str(rjson) for n in needles):
                        raise PermissionError(
                            f"w7_l17_forbidden_downstream_t11_receipt_detected: receipt_id={rid!r}"
                        )
            finally:
                conn.close()

        # 2. Inspect W5-S5 T12 PromotionLedgerStore strictly read-only
        for intent in w5_s5_promotion_store.list_inflight_intents():
            if str(intent.get("project_id", "")) == project_id:
                raise PermissionError("w7_l17_forbidden_inflight_t12_promotion_detected")
        promo_events = w5_s5_promotion_store.list_events(project_id=project_id)
        if promo_events:
            needles = [
                x
                for x in (
                    coordination_id,
                    layer_bindings.get("execution_id"),
                    verified_experiment_id,
                    layer_bindings.get("w6_episode_id"),
                    layer_bindings.get("w5_proposal_id"),
                )
                if x
            ]
            for ev in promo_events:
                ev_str = json.dumps(ev, sort_keys=True, default=str)
                if any(n in ev_str for n in needles):
                    raise PermissionError("w7_l17_forbidden_downstream_t12_promotion_event_detected")

        # 3. Mandatory authoritative UPKB 0001-0006 schema/migration authentication + trusted instance binding (R3-02)
        upkb_p = Path(upkb_db_path)
        if not upkb_p.exists() or not upkb_p.is_file():
            raise PermissionError(f"w7_l17_upkb_db_not_found: {upkb_p}")
        if _is_reparse_or_symlink(upkb_p):
            raise PermissionError(f"w7_symlink_or_reparse_rejected: {upkb_p}")
        _verify_parent_chain_no_symlinks(upkb_p.parent)
        W7LifecycleCoordinator._authenticate_authoritative_upkb_readonly(
            upkb_p=upkb_p,
            project_id=project_id,
        )
        if trusted_upkb_canonical_path is None or trusted_upkb_file_identity is None:
            raise PermissionError(
                "w7_l17_trusted_upkb_anchor_not_configured: coordinator must pin trusted_upkb_db_path"
            )
        if str(upkb_p.resolve()) != trusted_upkb_canonical_path or _capture_file_identity(upkb_p) != trusted_upkb_file_identity:
            raise PermissionError(
                "w7_l17_upkb_instance_mismatch: supplied UPKB DB does not match coordinator's trusted authoritative UPKB instance"
            )
        try:
            conn = sqlite3.connect(f"{upkb_p.as_uri()}?mode=ro", uri=True, timeout=5.0)
        except sqlite3.DatabaseError as exc:
            raise PermissionError(f"w7_l17_unreadable_upkb_db: {exc}") from exc
        try:
            conn.execute("PRAGMA query_only = ON;")
            needles = [
                x
                for x in (
                    coordination_id,
                    layer_bindings.get("execution_id"),
                    verified_experiment_id,
                    layer_bindings.get("verification_decision_digest"),
                    layer_bindings.get("w6_episode_id"),
                )
                if x
            ]
            rows = conn.execute(
                "SELECT assertion_id, source, method, evidence_sha256, object_value "
                "FROM world_assertions WHERE project_id = ?",
                (project_id,),
            ).fetchall()
            for aid, src, meth, ev_sha, obj_val in rows:
                row_str = f"{aid} {src} {meth} {ev_sha} {obj_val}"
                if any(n in row_str for n in needles):
                    raise PermissionError(
                        f"w7_l17_forbidden_downstream_upkb_assertion_detected: assertion_id={aid!r}"
                    )
            ev_rows = conn.execute(
                "SELECT event_id, payload_json FROM world_events WHERE project_id = ?",
                (project_id,),
            ).fetchall()
            for eid, pjson in ev_rows:
                if any(n in str(pjson or "") for n in needles):
                    raise PermissionError(
                        f"w7_l17_forbidden_downstream_upkb_event_detected: event_id={eid!r}"
                    )
        finally:
            conn.close()

    @staticmethod
    def _authenticate_authoritative_upkb_readonly(*, upkb_p: Path, project_id: str) -> None:
        """Strictly read-only verify authoritative UPKB 0001-0006 57-object DDL & exact migration checksums (R5-03)."""
        expected_checksums = _expected_upkb_migration_checksums()
        try:
            rep = verify_upkb_world_integrity(upkb_p, project_id=project_id)
        except Exception as exc:
            raise PermissionError(f"w7_l17_invalid_upkb_db_schema: {exc}") from exc
        if (
            not rep.ok
            or rep.verified_schema_objects != len(UPKB_DDL_MANIFEST_V0006)
            or rep.ddl_manifest_jcs_sha256 != UPKB_DDL_MANIFEST_V0006_JCS_SHA256
        ):
            raise PermissionError(
                f"w7_l17_invalid_upkb_db_schema: authoritative 57-object UPKB 0001-0006 verification failed "
                f"(ok={rep.ok}, objects={rep.verified_schema_objects}, reason={rep.failure_reason!r})"
            )
        try:
            conn = sqlite3.connect(f"{upkb_p.as_uri()}?mode=ro", uri=True, timeout=5.0)
        except sqlite3.DatabaseError as exc:
            raise PermissionError(f"w7_l17_unreadable_upkb_db: {exc}") from exc
        try:
            conn.execute("PRAGMA query_only = ON;")
            m_rows = conn.execute("SELECT version, checksum_sha256 FROM schema_migrations").fetchall()
            actual_checksums: dict[str, str] = {}
            for ver, csum in m_rows:
                actual_checksums[str(ver)] = str(csum)
            if set(actual_checksums.keys()) != set(expected_checksums.keys()):
                raise PermissionError(
                    f"w7_l17_unexpected_upkb_migrations: expected exact {sorted(expected_checksums)!r}, "
                    f"got {sorted(actual_checksums)!r}"
                )
            for ver, exp_sha in expected_checksums.items():
                if actual_checksums[ver] != exp_sha:
                    raise PermissionError(
                        f"w7_l17_invalid_upkb_migration_checksum: migration {ver!r} checksum "
                        f"{actual_checksums[ver]!r} != expected {exp_sha!r}"
                    )
        except PermissionError:
            raise
        except sqlite3.DatabaseError as exc:
            raise PermissionError(f"w7_l17_invalid_upkb_db_schema: schema_migrations check failed ({exc})") from exc
        finally:
            conn.close()

    def record_clean_non_publication_abort(
        self,
        *,
        project_id: str,
        coordination_id: str,
        reason: str,
        research_task: Mapping[str, Any],
        w5_s3_ledger: ExecutionLedgerStore,
        w5_s5_staging_store: W5S5PublicationStagingStore,
        w5_s5_promotion_store: W5S5PromotionLedgerStore,
        upkb_db_path: str | Path,
        w5_s4_decision_envelope: Mapping[str, Any] | None = None,
        w5_s4_trust_bundle: W5S4TrustBundle | None = None,
        w5_s4_pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]] | None = None,
        w6_episode: Mapping[str, Any] | None = None,
        w6_trust_bundle: W6TrustBundle | None = None,
        experiment_id: str | None = None,
        task_ledger_path: str | Path | None = None,
        fail_event_id: str | None = None,
    ) -> dict[str, Any]:
        """L17 (`CRITIC_VERIFIED / EXPERIENCE_LEARNED -> ABORTED`): verified clean scientific non-publication closure.

        Requires:
        1. `research_task` bound to `layer_bindings['research_task_digest']` AND (for post-L04b lineages)
           verified staged execution evidence in `w7_staged_execution_evidence` providing authoritative
           `execution_id` and `experiment_id`.
        2. Real frozen `ExecutionLedgerStore`: for post-L04b lineages, `get_grant_state(auth_id)` MUST be
           exact `"CONSUMED"` (`None`, `RESERVED`, `STARTED`, `BURNED` all fail closed!) AND
           `is_experiment_locked(verified_experiment_id)` MUST be `False`.
        3. Cryptographically verified `W5-S4` non-publication `VerificationDecisionEnvelope` (`REJECTED`/`REFUSED`)
           bound to THIS lineage's `(project_id, research_task_id, execution_id, experiment_id, verification_decision_digest)`
           AND/OR cryptographically verified `W6` `CognitiveEpisode` (`CLOSED_REFUTED`/`CLOSED_ABSTAINED`, or
           pre-reservation `CLOSED_OPERATIONAL_FAILURE` ONLY when pre-L04a with `W5-S3 grant_state is None`)
           bound to THIS lineage's `(project_id, episode_id, episode_digest, research_task_digest, hypothesis_set_digest,
           experiment_spec_digest, execution_receipt_digest, telemetry_envelope_digest, critic_report_digest,
           verification_decision_digest)`.
        4. Mandatory strictly read-only verification across real `W5S5PublicationStagingStore`,
           `W5S5PromotionLedgerStore`, AND authoritative `upkb_db_path` (`0001-0006`) confirming ZERO
           `T10`/`T11`/`T12` writes.

        NEVER claims side-effect compensation and NEVER emits a `RecoveryReceipt`/`ABORTED_CONFIRMED`.
        """
        now_iso = self._now()
        self._assert_coordinator_trusted(project_id=project_id, now_iso=now_iso)
        cur = self._load_existing_verified(project_id=project_id, coordination_id=coordination_id, now_iso=now_iso)
        if cur["lifecycle_state"] not in {"CRITIC_VERIFIED", "EXPERIENCE_LEARNED"}:
            raise PermissionError(
                f"w7_forbidden_lifecycle_transition: L17 requires CRITIC_VERIFIED or EXPERIENCE_LEARNED, got {cur['lifecycle_state']!r}"
            )
        clean_reason = _validate_nonempty_trimmed(reason, "reason")
        lb = cur["layer_bindings"]

        # 0. Verify research_task binding to L02 research_task_digest
        rt_plain = _unfreeze_for_json(research_task)
        if str(rt_plain.get("project_id")) != cur["project_id"]:
            raise PermissionError("w7_cross_project_violation: L17 research_task project_id mismatch")
        rt_jcs = jcs_sha256(rt_plain)
        rt_w5 = _load_w5_contract_validator().require_valid_w5_contract(rt_plain)
        if lb.get("research_task_digest") is None or lb["research_task_digest"] not in {rt_jcs, rt_w5}:
            raise PermissionError("w7_l17_research_task_digest_mismatch")
        verified_research_task_id = _validate_nonempty_trimmed(rt_plain.get("task_id"), "research_task.task_id")

        # 1. Verify staged execution evidence & actual W5-S3 grant state + mandatory experiment lock check
        exec_id = lb.get("execution_id")
        auth_id = lb.get("execution_authorization_id")
        actual_grant_state: str | None = None
        verified_experiment_id: str | None = None

        if exec_id is not None or auth_id is not None or lb.get("execution_receipt_digest") is not None:
            if exec_id is None or auth_id is None or lb.get("execution_receipt_digest") is None:
                raise PermissionError("w7_l17_incomplete_execution_bindings")
            staged = self._store.get_staged_execution_evidence(
                project_id=cur["project_id"],
                coordination_id=coordination_id,
                execution_id=exec_id,
            )
            if staged is None:
                raise PermissionError("w7_l17_staged_execution_evidence_missing")
            staged_rec = staged.get("execution_receipt")
            if not isinstance(staged_rec, Mapping) or jcs_sha256(staged_rec) != lb["execution_receipt_digest"]:
                raise PermissionError("w7_l17_staged_execution_receipt_digest_mismatch")
            if str(staged_rec.get("execution_id")) != exec_id or str(staged_rec.get("project_id")) != cur["project_id"]:
                raise PermissionError("w7_l17_staged_execution_receipt_identity_mismatch")
            verified_experiment_id = _validate_nonempty_trimmed(
                staged_rec.get("experiment_id"), "staged_receipt.experiment_id"
            )
            if experiment_id is not None and experiment_id != verified_experiment_id:
                raise PermissionError(
                    f"w7_l17_experiment_id_mismatch: supplied {experiment_id!r} != staged {verified_experiment_id!r}"
                )

            # R5-01 & R5-02: Mandatory trusted W5-S3 anchor, exact type check, full store integrity + Ed25519-signed L04a binding,
            # and fresh ExecutionLedgerStore instantiation from the verified trusted file!
            if self._trusted_w5_s3_canonical_path is None or self._trusted_w5_s3_file_identity is None:
                raise PermissionError(
                    "w7_trusted_w5_s3_ledger_anchor_not_configured: coordinator must pin trusted_w5_s3_ledger_path"
                )
            s3_p = _assert_authentic_w5_s3_ledger_instance(w5_s3_ledger)
            bound_ledger = self._store.get_bound_w5_s3_ledger_identity(
                project_id=cur["project_id"],
                coordination_id=coordination_id,
                w7_trust_bundle=self._trust_bundle,
                now_iso=now_iso,
            )
            if bound_ledger is None:
                raise PermissionError("w7_l17_missing_bound_w5_s3_ledger_identity")
            s3_canon = str(s3_p.resolve())
            s3_fid = _capture_file_identity(s3_p)
            if (
                s3_canon != bound_ledger.get("canonical_path")
                or list(s3_fid) != bound_ledger.get("file_identity")
                or bound_ledger.get("authorization_id") != auth_id
                or bound_ledger.get("execution_id") != exec_id
            ):
                raise PermissionError(
                    "w7_l17_w5_s3_ledger_identity_mismatch: supplied ExecutionLedgerStore does not match L04a-bound authoritative ledger"
                )
            if s3_canon != self._trusted_w5_s3_canonical_path or s3_fid != self._trusted_w5_s3_file_identity:
                raise PermissionError(
                    "w7_l17_w5_s3_ledger_identity_mismatch: supplied ExecutionLedgerStore does not match trusted coordinator ledger"
                )

            # Open a fresh frozen ExecutionLedgerStore directly on the verified trusted path and invoke unbound class methods
            # (eliminating any proxy, subclass, or instance monkey-patch spoofing!).
            fresh_trusted_ledger = ExecutionLedgerStore(self._trusted_w5_s3_canonical_path)
            actual_grant_state = ExecutionLedgerStore.get_grant_state(fresh_trusted_ledger, auth_id)
            if actual_grant_state is None:
                raise PermissionError(
                    f"w7_l17_unknown_w5_s3_grant_state: authorization_id {auth_id!r} not found in supplied ExecutionLedgerStore"
                )
            if actual_grant_state != "CONSUMED":
                raise PermissionError(
                    f"w7_l17_ineligible_for_w5_s3_grant_state: {actual_grant_state!r} MUST follow L09 -> OUTCOME_UNKNOWN"
                )
            if ExecutionLedgerStore.is_experiment_locked(fresh_trusted_ledger, verified_experiment_id):
                raise PermissionError(
                    f"w7_l17_ineligible_experiment_still_locked: {verified_experiment_id!r} MUST follow L09 -> OUTCOME_UNKNOWN"
                )

        # 2. Verify at least one real cryptographically signed scientific non-publication proof bound to THIS lineage
        verified_proofs: list[dict[str, Any]] = []
        if w5_s4_decision_envelope is not None:
            if w5_s4_trust_bundle is None or w5_s4_pinned_trust_root_pubkeys is None:
                raise PermissionError(
                    "w7_l17_requires_s4_trust_bundle: w5_s4_trust_bundle and w5_s4_pinned_trust_root_pubkeys are required"
                )
            if exec_id is None or verified_experiment_id is None or lb.get("verification_decision_digest") is None:
                raise PermissionError("w7_l17_w5_s4_proof_requires_bound_execution_and_decision_digest")
            verified_proofs.append(
                self._verify_signed_w5_s4_non_publication_decision(
                    decision_envelope=w5_s4_decision_envelope,
                    s4_trust_bundle=w5_s4_trust_bundle,
                    s4_pinned_trust_root_pubkeys=w5_s4_pinned_trust_root_pubkeys,
                    expected_project_id=cur["project_id"],
                    expected_research_task_id=verified_research_task_id,
                    expected_execution_id=exec_id,
                    expected_experiment_id=verified_experiment_id,
                    expected_decision_digest=lb["verification_decision_digest"],
                    now_iso=now_iso,
                    require_production_crypto=self._require_production_crypto,
                )
            )

        if w6_episode is not None:
            if w6_trust_bundle is None:
                raise PermissionError("w7_l17_requires_w6_trust_bundle")
            verified_ep = verify_cognitive_episode(w6_episode, trust_bundle=w6_trust_bundle, now_iso=now_iso)
            if str(verified_ep.get("project_id")) != cur["project_id"]:
                raise PermissionError("w7_cross_project_violation: W6 episode project_id mismatch")
            if lb.get("w6_episode_id") is None or str(verified_ep.get("episode_id")) != lb["w6_episode_id"]:
                raise PermissionError("w7_l17_w6_episode_id_mismatch")
            ep_digest = str(verified_ep.get("episode_digest", ""))
            if lb.get("w6_episode_digest") is None or ep_digest != lb["w6_episode_digest"]:
                raise PermissionError("w7_l17_w6_episode_digest_mismatch")
            # Bind W6 episode upstream digests strictly to THIS lineage (blocks cross-task substitution!)
            if verified_ep.get("research_task_digest") not in {rt_jcs, rt_w5}:
                raise PermissionError("w7_l17_w6_episode_lineage_binding_mismatch: research_task_digest mismatch")
            if lb.get("hypothesis_set_digest") is not None and verified_ep.get("hypothesis_set_digest") != lb["hypothesis_set_digest"]:
                raise PermissionError("w7_l17_w6_episode_lineage_binding_mismatch: hypothesis_set_digest mismatch")
            if lb.get("experiment_spec_digest") is not None and verified_ep.get("experiment_spec_digest") != lb["experiment_spec_digest"]:
                raise PermissionError("w7_l17_w6_episode_lineage_binding_mismatch: experiment_spec_digest mismatch")
            if lb.get("execution_receipt_digest") is not None and verified_ep.get("execution_receipt_digest") != lb["execution_receipt_digest"]:
                raise PermissionError("w7_l17_w6_episode_lineage_binding_mismatch: execution_receipt_digest mismatch")
            if lb.get("telemetry_envelope_digest") is not None and verified_ep.get("execution_telemetry_digest") != lb["telemetry_envelope_digest"]:
                raise PermissionError("w7_l17_w6_episode_lineage_binding_mismatch: execution_telemetry_digest mismatch")
            if lb.get("critic_report_digest") is not None and verified_ep.get("critic_report_digest") != lb["critic_report_digest"]:
                raise PermissionError("w7_l17_w6_episode_lineage_binding_mismatch: critic_report_digest mismatch")
            if lb.get("verification_decision_digest") is not None and verified_ep.get("verification_decision_digest") != lb["verification_decision_digest"]:
                raise PermissionError("w7_l17_w6_episode_lineage_binding_mismatch: verification_decision_digest mismatch")

            ep_state = str(verified_ep.get("state", ""))
            if ep_state in {"CLOSED_REFUTED", "CLOSED_ABSTAINED"}:
                pass
            elif ep_state == "CLOSED_OPERATIONAL_FAILURE":
                if exec_id is not None or auth_id is not None or actual_grant_state is not None:
                    raise PermissionError(
                        f"w7_l17_operational_failure_requires_unreserved_grant: actual_grant_state={actual_grant_state!r}"
                    )
            else:
                raise PermissionError(
                    f"w7_l17_ineligible_w6_episode_state: {ep_state!r} does not prove scientific non-publication"
                )
            verified_proofs.append(
                {
                    "proof_source": "w6_cognitive_episode",
                    "episode_id": str(verified_ep["episode_id"]),
                    "episode_state": ep_state,
                    "episode_digest": ep_digest,
                }
            )

        if not verified_proofs:
            raise PermissionError(
                "w7_l17_requires_verified_scientific_non_publication_proof: "
                "must supply signed W5-S4 REJECTED/REFUSED decision_envelope and/or signed W6 CLOSED_REFUTED/CLOSED_ABSTAINED episode"
            )

        # 3. Mandatory read-only verification of ZERO downstream T10/T11/T12 writes (including authoritative UPKB DB)
        self._assert_zero_downstream_w5_s5_writes_readonly(
            project_id=cur["project_id"],
            coordination_id=coordination_id,
            layer_bindings=lb,
            w5_s5_staging_store=w5_s5_staging_store,
            w5_s5_promotion_store=w5_s5_promotion_store,
            upkb_db_path=upkb_db_path,
            verified_experiment_id=verified_experiment_id,
            trusted_upkb_canonical_path=self._trusted_upkb_canonical_path,
            trusted_upkb_file_identity=self._trusted_upkb_file_identity,
        )

        head_hash = cur["task_ledger_head_hash"]
        seq_len = int(cur["task_ledger_sequence"])
        if task_ledger_path is not None:
            snap = task_ledger_read_ledger(task_ledger_path, cur["task_id"])
            if snap.status in {"claimed", "running", "verified"}:
                snap = task_ledger_append_event(
                    task_ledger_path,
                    task_id=cur["task_id"],
                    actor=self._coordinator_id,
                    event_type="task.failed",
                    payload={
                        "coordination_id": coordination_id,
                        "reason": clean_reason,
                        "nominal_non_publication": True,
                        "verified_non_publication_proofs": verified_proofs,
                    },
                    expected_head=snap.head_hash,
                    event_id=fail_event_id or f"EV-L17-FAIL-{coordination_id}",
                    timestamp=now_iso,
                )
            head_hash = snap.head_hash
            seq_len = len(snap.events)

        return self._commit_signed_state(
            transition_id="L17",
            coordination_id=coordination_id,
            project_id=cur["project_id"],
            task_id=cur["task_id"],
            new_state="ABORTED",
            evidence_mode=cur["evidence_mode"],
            task_ledger_head_hash=head_hash,
            task_ledger_sequence=seq_len,
            layer_bindings=cur["layer_bindings"],
            now_iso=now_iso,
        )

    # --- L10..L16 & L18: Fail-Closed Recovery Boundary Gate (Stage-Boundary Addendum #8248168019) ---
    def attempt_transition(
        self,
        *,
        transition_id: str,
        project_id: str,
        coordination_id: str,
    ) -> None:
        """Fail-closed gate for direct recovery (`L10`–`L16`) or forbidden (`L18`) transition calls in W7-A."""
        self._assert_project_allowed(project_id)
        _validate_w7_id(coordination_id, "coordination_id")
        if transition_id in RECOVERY_W7_TRANSITION_IDS:
            raise PermissionError(
                f"w7_recovery_transition_requires_w7_b_governor: transition {transition_id!r} "
                "is deferred to W7-B W7RecoveryGovernor and cannot execute in W7-A"
            )
        if transition_id not in CANONICAL_W7_TRANSITION_IDS:
            raise ValueError(f"unknown_w7_transition_id: {transition_id!r}")
        raise PermissionError(
            f"w7_forbidden_lifecycle_transition: transition {transition_id!r} requires its typed method and preconditions"
        )


__all__ = [
    "CANONICAL_W7_AUDIT_CHECKS",
    "CANONICAL_W7_LAYER_BINDING_KEYS",
    "CANONICAL_W7_TRANSITION_IDS",
    "DOMAIN_W7_AUDIT_VERDICT_V1",
    "DOMAIN_W7_COORDINATION_EVENT_V1",
    "DOMAIN_W7_LINEAGE_ENVELOPE_V1",
    "DOMAIN_W7_TRUST_BUNDLE_V1",
    "GENESIS_W7_EVENT_HASH",
    "RECOVERY_W7_TRANSITION_IDS",
    "TERMINAL_W7_LIFECYCLE_STATES",
    "VALID_W7_AUDIT_VERDICTS",
    "VALID_W7_EVIDENCE_MODES",
    "VALID_W7_LIFECYCLE_STATES",
    "VALID_W7_ROLES",
    "W7A_ACTIVE_TRANSITION_IDS",
    "W7_COMMON_IDENTITY_SCHEMA_VERSION",
    "W7CoordinationLock",
    "W7CoordinationStore",
    "W7IntegrityReport",
    "W7LifecycleCoordinator",
    "W7TrustBundle",
    "assert_disjoint_w7_roles",
    "create_signed_w7_trust_bundle",
    "empty_w7_layer_bindings",
    "sign_cross_layer_audit_verdict",
    "sign_cross_layer_lineage_envelope",
    "validate_w7a_contract",
    "verify_cross_layer_audit_verdict",
    "verify_cross_layer_lineage_envelope",
]
