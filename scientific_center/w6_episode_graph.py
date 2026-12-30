"""W6-A: Cognitive Episode Model, Additive W6TrustBundle, Isolated W6ExperienceStore & Hypothesis Graph.

Implements Stage A (PR 2 of 5) of approved `docs/W6_0_COGNITIVE_EXPERIENCE_AND_LEARNING_CORE_SPEC_2026-12-30.md`:
1. **Strict Draft 2020-12 Contract Validation (`W6-01`):**
   - Validates `factory.w6.cognitive-episode`, `factory.w6.hypothesis-graph-edge`,
     `factory.w6.preregistered-prediction`, and exported `UPKB/SCHEMA/checkpoint.schema.json`.
   - Enforces closed `additionalProperties: false`, unified nullable forward-compatibility fields
     (`recovery_checkpoint_ref`, `fra182_reentry_authorization_digest`, `fra182_witness_evidence_digest`,
     `common_identity_schema_version`), and zero edits to frozen `UPKB/SCHEMA/w5/*`.
2. **Additive Root-Authenticated `W6TrustBundle` (`W6-I09`):**
   - Deeply frozen (`__slots__`, `MappingProxyType`), Ed25519 root-signed, cryptographically bound to
     `W5S5TrustBundle.bundle_digest`, pinning 4 disjoint W6 roles:
     `episode_author`, `experience_synthesizer`, `learning_critic`, `learning_verifier`.
3. **Isolated Non-Authoritative `W6ExperienceStore` (`W6-02`, `W6-06`):**
   - Cross-platform TOCTOU, symlink, NTFS junction & reparse-point defense (reusing proven W5-S4
     OS FD/handle identity verification primitives).
   - Inspects `sqlite_master` inside `BEGIN IMMEDIATE` BEFORE `PRAGMA journal_mode=WAL` or any DDL,
     rejecting authoritative UPKB (`0001–0006`) or foreign DBs with ZERO bytes modified.
   - Append-only `w6_episode_events` hash-chain (`W6EpisodeEventRecord`) protected by SQLite
     `BEFORE UPDATE`/`BEFORE DELETE` triggers AND full event-replay verification against materialized
     tables (`verify_integrity()` detects direct SQLite tampering even if triggers are dropped).
   - Honest disclosure: `full_store_rollback_protected = False`, `external_anti_rollback = False`.
4. **Full `CognitiveEpisodeManager` FSM (`W6-03`, `W6-04`, `W6-06`):**
   - Enforces allowed transitions `E01`–`E12` and rejects all forbidden transitions fail-closed.
   - Segregates scientific refutation (`CLOSED_REFUTED`), epistemic abstention (`CLOSED_ABSTAINED`),
     and pre-receipt/runtime operational failures (`CLOSED_OPERATIONAL_FAILURE`, with stage-specific
     minimum signed provenance from `OPEN` through `OUTCOME_RECORDED`).
   - Enforces `W6-I04` anti-backdating cryptographic pre-registration: `signed_prediction_digest`
     (digest of the complete Ed25519-signed `PreRegisteredPrediction v1` envelope) MUST appear in
     frozen `ExperimentSpec.protocol.steps`, bound into `protocol_digest`, signed W5 `ExecutionAuthorization`,
     and signed W5 `ExecutionTelemetryEnvelope v2` (`contract_version: 2`), with
     `committed_at <= authorization.issued_at <= execution_receipt.started_at`.
   - Crash recovery (`INTERRUPTED_RECOVERY_PENDING` -> deterministic replay to verified last state)
     and `UPKB/SCHEMA/checkpoint.schema.json`-valid checkpoint export.
5. **`HypothesisGraphEngine` (`W6-05`):**
   - Project-isolated directed typed graph (`SUPPORTS`, `REFUTES`, `SUPERSEDES`, `COMPETES_WITH`,
     `DEPENDS_ON`, `INCONCLUSIVE_ON`), DAG acyclicity on `SUPERSEDES`/`DEPENDS_ON`, anti-echo-chamber
     zero repetition weight (`W6-I03`), and hard ban on `SUPPORTS`/`REFUTES` from `CLOSED_OPERATIONAL_FAILURE`.

Strict W6-A frozen boundaries preserved:
- ZERO edits to frozen `W5-S0`–`W5-S5`, `W5-S3-HANDLER-V2`, `UPKB/SCHEMA/w5/*`, `UPKB/SQL/migrations/0001–0006`,
  `world_intelligence.py`, `cognitive_system.py`, or `PipelineConfig.evidence_mode="v1"`.
- ZERO direct writes to authoritative UPKB or active model weights.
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
    _parse_iso_utc,
    _validate_finite_num,
    _validate_lower_hex,
    _validate_nonempty_trimmed,
    jcs_sha256,
    parse_strict_json,
)
from .w5_independent_critic import (
    _ED25519_SIG_LOWER_RE,
    _GIT_SHA40_LOWER_RE,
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
from .w5_knowledge_proposal import W5S5TrustBundle
from .w5_verification_gate import (
    VerificationDecisionVerifier,
    VerificationGatePolicy,
    VerifiedVerificationDecisionResult,
    _capture_file_identity,
    _linux_snapshot_regular_fds,
    _posix_create_or_verify_regular_file,
    _verify_parent_chain_no_symlinks,
    _verify_sqlite_sidecars_no_symlinks,
    _win_create_or_verify_regular_file,
    _win_open_non_delete_share_handle,
)
from .world_intelligence import _reject_upkb_sql_core_connection

_IS_WINDOWS = sys.platform == "win32"
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True) if _IS_WINDOWS else None

# ---------------------------------------------------------------------------
# Constants, Domain Separation Tags & Schema Registries
# ---------------------------------------------------------------------------

DOMAIN_W6_TRUST_BUNDLE_V1 = b"factory.w6.trust-bundle.v1"
DOMAIN_W6_PREREGISTERED_PREDICTION_V1 = b"factory.w6.preregistered-prediction.v1"
DOMAIN_W6_COGNITIVE_EPISODE_V1 = b"factory.w6.cognitive-episode.v1"
DOMAIN_W6_OUTCOME_PROVENANCE_V1 = b"factory.w6.outcome-provenance.v1"
DOMAIN_W6_EPISODE_EVENT_V1 = b"factory.w6.episode-event.v1"

GENESIS_EVENT_HASH = "0" * 64

_W6_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9._:-]{1,119}$")
_NODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{1,127}$")
_SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_PREREG_STEP_TOKEN_RE = re.compile(r"\bpreregistered_prediction_digest=([0-9a-f]{64})\b")

VALID_W6_DOMAINS: frozenset[str] = frozenset(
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

VALID_EPISODE_STATES: frozenset[str] = frozenset(
    {
        "OPEN",
        "CONTEXT_RETRIEVED",
        "PREDICTION_PREREGISTERED",
        "EXPERIMENT_BOUND",
        "OUTCOME_RECORDED",
        "CONTRADICTIONS_CHECKED",
        "LESSON_CANDIDATE_REVIEWED",
        "CLOSED_ARCHIVED",
        "CLOSED_REFUTED",
        "CLOSED_ABSTAINED",
        "CLOSED_OPERATIONAL_FAILURE",
        "INTERRUPTED_RECOVERY_PENDING",
    }
)

TERMINAL_EPISODE_STATES: frozenset[str] = frozenset(
    {
        "CLOSED_ARCHIVED",
        "CLOSED_REFUTED",
        "CLOSED_ABSTAINED",
        "CLOSED_OPERATIONAL_FAILURE",
    }
)

VALID_EDGE_KINDS: frozenset[str] = frozenset(
    {
        "SUPPORTS",
        "REFUTES",
        "SUPERSEDES",
        "COMPETES_WITH",
        "DEPENDS_ON",
        "INCONCLUSIVE_ON",
    }
)

DAG_ACYCLIC_EDGE_KINDS: frozenset[str] = frozenset({"SUPERSEDES", "DEPENDS_ON"})

VALID_BINARY_OBSERVABLES: frozenset[str] = frozenset(
    {"criterion_met", "beats_negative_control", "hypothesis_verified"}
)
VALID_CONTINUOUS_OBSERVABLES: frozenset[str] = frozenset({"holdout_f1", "brier_score"})
VALID_NOMINAL_COVERAGES: frozenset[float] = frozenset({0.5, 0.8, 0.9, 0.95})

SCIENTIFIC_REFUTATION_CATEGORIES: frozenset[str] = frozenset(
    {"LEAKAGE", "NEGATIVE_CONTROL_FAIL", "SCIENTIFIC_REFUTATION", "CRITIC_CHALLENGE"}
)
EPISTEMIC_ABSTENTION_CATEGORIES: frozenset[str] = frozenset(
    {"OOD", "INSUFFICIENT_SUPPORT", "SCIENTIFIC_ABSTAIN", "UNRESOLVED_HIGH_CONTRADICTION"}
)
OPERATIONAL_FAILURE_CATEGORIES: frozenset[str] = frozenset(
    {
        "PRE_CONTEXT_OPERATIONAL_ERROR",
        "PRE_PREDICTION_OPERATIONAL_ERROR",
        "PRE_SPEC_OPERATIONAL_ERROR",
        "AUTH_PRECHECK_FAILURE",
        "SANDBOX_LAUNCH_ERROR",
        "SANDBOX_EXIT_ERROR",
        "SANDBOX_QUOTA_OR_TIMEOUT",
        "VERIFIER_OPERATIONAL_REFUSAL",
    }
)

_OPERATIONAL_ALLOWED_BY_SOURCE_STATE: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "OPEN": frozenset({"PRE_CONTEXT_OPERATIONAL_ERROR"}),
        "CONTEXT_RETRIEVED": frozenset({"PRE_PREDICTION_OPERATIONAL_ERROR"}),
        "PREDICTION_PREREGISTERED": frozenset({"PRE_SPEC_OPERATIONAL_ERROR"}),
        "EXPERIMENT_BOUND": frozenset(
            {
                "AUTH_PRECHECK_FAILURE",
                "SANDBOX_LAUNCH_ERROR",
                "SANDBOX_EXIT_ERROR",
                "SANDBOX_QUOTA_OR_TIMEOUT",
            }
        ),
        "OUTCOME_RECORDED": frozenset({"VERIFIER_OPERATIONAL_REFUSAL"}),
    }
)

_ALLOWED_STANDARD_TRANSITIONS: Mapping[tuple[str, str], str] = MappingProxyType(
    {
        ("OPEN", "CONTEXT_RETRIEVED"): "E01_OPEN_TO_CONTEXT_RETRIEVED",
        ("CONTEXT_RETRIEVED", "PREDICTION_PREREGISTERED"): "E02_CONTEXT_TO_PREDICTION_PREREGISTERED",
        ("PREDICTION_PREREGISTERED", "EXPERIMENT_BOUND"): "E03_PREDICTION_TO_EXPERIMENT_BOUND",
        ("EXPERIMENT_BOUND", "OUTCOME_RECORDED"): "E04_EXPERIMENT_TO_OUTCOME_RECORDED",
        ("OUTCOME_RECORDED", "CONTRADICTIONS_CHECKED"): "E05_OUTCOME_TO_CONTRADICTIONS_CHECKED",
        ("CONTRADICTIONS_CHECKED", "LESSON_CANDIDATE_REVIEWED"): "E06_CONTRADICTIONS_TO_LESSON_REVIEWED",
        ("LESSON_CANDIDATE_REVIEWED", "CLOSED_ARCHIVED"): "E07_LESSON_REVIEWED_TO_CLOSED_ARCHIVED",
        ("OUTCOME_RECORDED", "CLOSED_REFUTED"): "E08_OUTCOME_TO_CLOSED_REFUTED",
        ("CONTRADICTIONS_CHECKED", "CLOSED_REFUTED"): "E08_CONTRADICTIONS_TO_CLOSED_REFUTED",
        ("CONTEXT_RETRIEVED", "CLOSED_ABSTAINED"): "E09_CONTEXT_TO_CLOSED_ABSTAINED",
        ("OUTCOME_RECORDED", "CLOSED_ABSTAINED"): "E09_OUTCOME_TO_CLOSED_ABSTAINED",
        ("CONTRADICTIONS_CHECKED", "CLOSED_ABSTAINED"): "E09_CONTRADICTIONS_TO_CLOSED_ABSTAINED",
        ("LESSON_CANDIDATE_REVIEWED", "CLOSED_ABSTAINED"): "E09_LESSON_REVIEWED_TO_CLOSED_ABSTAINED",
    }
)

_W6_SCHEMA_FILES: Mapping[str, str] = MappingProxyType(
    {
        "factory.w6.cognitive-episode": "w6/cognitive_episode.schema.json",
        "factory.w6.hypothesis-graph-edge": "w6/hypothesis_graph_edge.schema.json",
        "factory.w6.preregistered-prediction": "w6/preregistered_prediction.schema.json",
        "upkb.checkpoint": "checkpoint.schema.json",
    }
)

_W6_SCHEMA_VALIDATOR_CACHE: dict[str, Any] = {}


def _repo_upkb_schema_dir() -> Path:
    env_root = os.environ.get("UPKB_SQL_CORE_ROOT", "").strip()
    if env_root:
        cand = Path(env_root).resolve() / "UPKB" / "SCHEMA"
        if cand.is_dir():
            return cand
    return Path(__file__).resolve().parents[1] / "UPKB" / "SCHEMA"


def _get_w6_validator(schema_key: str) -> Any:
    if schema_key in _W6_SCHEMA_VALIDATOR_CACHE:
        return _W6_SCHEMA_VALIDATOR_CACHE[schema_key]
    from jsonschema import Draft202012Validator, FormatChecker

    rel = _W6_SCHEMA_FILES.get(schema_key)
    if rel is None:
        raise ValueError(f"unknown_w6_schema_key: {schema_key!r}")
    schema_path = _repo_upkb_schema_dir() / rel
    schema_doc = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema_doc)
    validator = Draft202012Validator(schema_doc, format_checker=FormatChecker())
    _W6_SCHEMA_VALIDATOR_CACHE[schema_key] = validator
    return validator


def validate_w6_contract(document: Mapping[str, Any], *, schema_key: str | None = None) -> dict[str, Any]:
    """Validate a W6 contract (or UPKB checkpoint) strictly against its Draft 2020-12 JSON Schema."""
    if not isinstance(document, Mapping):
        raise ValueError("w6_contract_invalid: document must be a JSON object")
    plain = _unfreeze_for_json(document)
    # Reject NaN/Infinity early
    json.dumps(plain, sort_keys=True, separators=(",", ":"), allow_nan=False)
    key = schema_key or str(plain.get("contract", ""))
    validator = _get_w6_validator(key)
    errors = sorted(validator.iter_errors(plain), key=lambda e: list(e.path))
    if errors:
        first = errors[0]
        loc = ".".join(str(p) for p in first.path) or "<root>"
        raise ValueError(f"w6_contract_schema_invalid ({key} at {loc}): {first.message}")
    return plain


def _validate_optional_sha256(value: Any, label: str) -> str | None:
    if value is None:
        return None
    return _validate_lower_hex(value, _SHA256_LOWER_RE, label)


def _validate_optional_semver(value: Any, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _SEMVER_RE.fullmatch(value.strip()):
        raise ValueError(f"invalid_semver ({label}): expected X.Y.Z, got {value!r}")
    return value.strip()


def _validate_w6_id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _W6_ID_RE.fullmatch(value):
        raise ValueError(f"invalid_w6_id ({label}): got {value!r}")
    return value


def _validate_node_id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _NODE_ID_RE.fullmatch(value):
        raise ValueError(f"invalid_node_id ({label}): got {value!r}")
    return value


def _pubkey_hex_from_seed_hex(seed_hex: str) -> str:
    seed_norm = _validate_lower_hex(seed_hex, _SHA256_LOWER_RE, "private_key_seed_hex")
    return _ed25519_public_key_from_seed(bytes.fromhex(seed_norm)).hex()


def _w6_sign_obj(domain: bytes, unsigned_obj: Mapping[str, Any], seed_hex: str) -> str:
    msg = _domain_signing_bytes(domain, unsigned_obj)
    return _ed25519_sign_payload(seed_hex, msg)


def _w6_verify_obj(domain: bytes, unsigned_obj: Mapping[str, Any], sig_hex: str, pub_hex: str) -> bool:
    msg = _domain_signing_bytes(domain, unsigned_obj)
    return _ed25519_verify_payload(pub_hex, msg, sig_hex)


# ---------------------------------------------------------------------------
# 1. Additive Root-Authenticated W6TrustBundle (W6-0 Section 4.2)
# ---------------------------------------------------------------------------


class W6TrustBundle:
    """Root-authenticated, deeply frozen additive trust bundle for W6 cognitive roles.

    Binds `s5_trust_bundle_digest` to the active frozen `W5S5TrustBundle` without modifying
    any W5 trust class, and pins 4 explicit W6 Ed25519 role maps:
      - `episode_author`
      - `experience_synthesizer`
      - `learning_critic`
      - `learning_verifier`
    """

    __slots__ = (
        "_s5_trust_bundle_digest",
        "_trust_bundle_version",
        "_trust_bundle_epoch",
        "_issued_at",
        "_expires_at",
        "_max_age_seconds",
        "_revocation_snapshot_version",
        "_revocation_snapshot_seq",
        "_revocation_snapshot_observed_at",
        "_pinned_episode_author_pubkeys",
        "_pinned_experience_synthesizer_pubkeys",
        "_pinned_learning_critic_pubkeys",
        "_pinned_learning_verifier_pubkeys",
        "_revoked_w6_key_ids",
        "_revoked_w6_pubkeys",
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
        trust_bundle_version: str,
        trust_bundle_epoch: int,
        issued_at: str,
        expires_at: str,
        max_age_seconds: float,
        revocation_snapshot_version: str,
        revocation_snapshot_seq: int,
        revocation_snapshot_observed_at: str,
        pinned_episode_author_pubkeys: Mapping[str, Mapping[str, str]],
        pinned_experience_synthesizer_pubkeys: Mapping[str, Mapping[str, str]],
        pinned_learning_critic_pubkeys: Mapping[str, Mapping[str, str]],
        pinned_learning_verifier_pubkeys: Mapping[str, Mapping[str, str]],
        trust_root_id: str,
        trust_root_key_id: str,
        signature: str,
        pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
        revoked_w6_key_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
        revoked_w6_pubkeys: frozenset[str] | tuple[str, ...] | list[str] = (),
        s5_trust_bundle: W5S5TrustBundle | None = None,
    ) -> None:
        s5_dig = _validate_lower_hex(s5_trust_bundle_digest, _SHA256_LOWER_RE, "s5_trust_bundle_digest")
        if s5_trust_bundle is not None:
            if not isinstance(s5_trust_bundle, W5S5TrustBundle):
                raise ValueError("s5_trust_bundle must be a W5S5TrustBundle instance")
            if s5_trust_bundle.bundle_digest != s5_dig:
                raise PermissionError(
                    f"w6_trust_bundle_s5_digest_mismatch: {s5_dig} != {s5_trust_bundle.bundle_digest}"
                )

        tb_ver = _validate_nonempty_trimmed(trust_bundle_version, "trust_bundle_version")
        tb_epoch = _validate_positive_int(trust_bundle_epoch, "trust_bundle_epoch")
        iss_dt = _parse_iso_utc(issued_at, "issued_at")
        exp_dt = _parse_iso_utc(expires_at, "expires_at")
        if exp_dt <= iss_dt:
            raise ValueError("w6_trust_bundle: expires_at must be strictly after issued_at")
        max_age = _validate_finite_num(max_age_seconds, "max_age_seconds", allow_zero=False)
        if max_age <= 0.0:
            raise ValueError("w6_trust_bundle: max_age_seconds must be > 0")
        rev_ver = _validate_nonempty_trimmed(revocation_snapshot_version, "revocation_snapshot_version")
        rev_seq = _validate_positive_int(revocation_snapshot_seq, "revocation_snapshot_seq")
        _parse_iso_utc(revocation_snapshot_observed_at, "revocation_snapshot_observed_at")

        ea_map = _freeze_s4_role_key_map(pinned_episode_author_pubkeys, "pinned_episode_author_pubkeys")
        es_map = _freeze_s4_role_key_map(
            pinned_experience_synthesizer_pubkeys, "pinned_experience_synthesizer_pubkeys"
        )
        lc_map = _freeze_s4_role_key_map(pinned_learning_critic_pubkeys, "pinned_learning_critic_pubkeys")
        lv_map = _freeze_s4_role_key_map(pinned_learning_verifier_pubkeys, "pinned_learning_verifier_pubkeys")
        root_map = _freeze_root_key_map(pinned_trust_root_pubkeys, "pinned_trust_root_pubkeys")

        rev_kids = frozenset(_validate_lower_hex(k, _SHA256_LOWER_RE, "revoked_w6_key_id") for k in revoked_w6_key_ids)
        rev_pubs = frozenset(_validate_lower_hex(p, _SHA256_LOWER_RE, "revoked_w6_pubkey") for p in revoked_w6_pubkeys)

        root_id = validate_canonical_agent_id(trust_root_id, "trust_root_id", forbid_placeholders=True)
        root_kid = _validate_lower_hex(trust_root_key_id, _SHA256_LOWER_RE, "trust_root_key_id")
        sig_hex = _validate_lower_hex(signature, _ED25519_SIG_LOWER_RE, "signature")

        if root_id not in root_map or root_kid not in root_map[root_id]:
            raise PermissionError(f"w6_trust_root_unpinned: root={root_id!r}, key_id={root_kid!r}")
        root_pub = root_map[root_id][root_kid]

        unsigned_doc: dict[str, Any] = {
            "contract": "factory.w6.trust-bundle",
            "contract_version": 1,
            "s5_trust_bundle_digest": s5_dig,
            "trust_bundle_version": tb_ver,
            "trust_bundle_epoch": tb_epoch,
            "issued_at": issued_at,
            "expires_at": expires_at,
            "max_age_seconds": float(max_age),
            "revocation_snapshot_version": rev_ver,
            "revocation_snapshot_seq": rev_seq,
            "revocation_snapshot_observed_at": revocation_snapshot_observed_at,
            "pinned_episode_author_pubkeys": _unfreeze_for_json(ea_map),
            "pinned_experience_synthesizer_pubkeys": _unfreeze_for_json(es_map),
            "pinned_learning_critic_pubkeys": _unfreeze_for_json(lc_map),
            "pinned_learning_verifier_pubkeys": _unfreeze_for_json(lv_map),
            "revoked_w6_key_ids": sorted(rev_kids),
            "revoked_w6_pubkeys": sorted(rev_pubs),
            "trust_root_id": root_id,
            "trust_root_key_id": root_kid,
        }
        if not _w6_verify_obj(DOMAIN_W6_TRUST_BUNDLE_V1, unsigned_doc, sig_hex, root_pub):
            raise PermissionError("w6_trust_bundle_invalid_root_signature")

        signed_doc = {**unsigned_doc, "signature_algorithm": "Ed25519", "signature": sig_hex}
        bundle_digest = jcs_sha256(signed_doc)

        object.__setattr__(self, "_s5_trust_bundle_digest", s5_dig)
        object.__setattr__(self, "_trust_bundle_version", tb_ver)
        object.__setattr__(self, "_trust_bundle_epoch", tb_epoch)
        object.__setattr__(self, "_issued_at", issued_at)
        object.__setattr__(self, "_expires_at", expires_at)
        object.__setattr__(self, "_max_age_seconds", float(max_age))
        object.__setattr__(self, "_revocation_snapshot_version", rev_ver)
        object.__setattr__(self, "_revocation_snapshot_seq", rev_seq)
        object.__setattr__(self, "_revocation_snapshot_observed_at", revocation_snapshot_observed_at)
        object.__setattr__(self, "_pinned_episode_author_pubkeys", ea_map)
        object.__setattr__(self, "_pinned_experience_synthesizer_pubkeys", es_map)
        object.__setattr__(self, "_pinned_learning_critic_pubkeys", lc_map)
        object.__setattr__(self, "_pinned_learning_verifier_pubkeys", lv_map)
        object.__setattr__(self, "_revoked_w6_key_ids", rev_kids)
        object.__setattr__(self, "_revoked_w6_pubkeys", rev_pubs)
        object.__setattr__(self, "_trust_root_id", root_id)
        object.__setattr__(self, "_trust_root_key_id", root_kid)
        object.__setattr__(self, "_signature", sig_hex)
        object.__setattr__(self, "_unsigned_doc", _deep_freeze(unsigned_doc))
        object.__setattr__(self, "_bundle_digest", bundle_digest)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("W6TrustBundle is immutable")

    @property
    def s5_trust_bundle_digest(self) -> str:
        return self._s5_trust_bundle_digest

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

    def _role_map(self, role: str) -> Mapping[str, Mapping[str, str]]:
        mapping = {
            "episode_author": self._pinned_episode_author_pubkeys,
            "experience_synthesizer": self._pinned_experience_synthesizer_pubkeys,
            "learning_critic": self._pinned_learning_critic_pubkeys,
            "learning_verifier": self._pinned_learning_verifier_pubkeys,
        }
        if role not in mapping:
            raise ValueError(f"unknown_w6_role: {role!r}")
        return mapping[role]

    def check_freshness(self, now_iso: str) -> None:
        now_dt = _parse_iso_utc(now_iso, "now_iso")
        iss_dt = _parse_iso_utc(self._issued_at, "issued_at")
        exp_dt = _parse_iso_utc(self._expires_at, "expires_at")
        if now_dt < iss_dt:
            raise PermissionError("w6_trust_bundle_not_yet_valid")
        if now_dt > exp_dt:
            raise PermissionError("w6_trust_bundle_expired")
        if (now_dt - iss_dt).total_seconds() > self._max_age_seconds:
            raise PermissionError("w6_trust_bundle_max_age_exceeded")

    def resolve_active_pubkey(self, *, role: str, agent_id: str, key_id: str, now_iso: str) -> str:
        self.check_freshness(now_iso)
        aid = validate_canonical_agent_id(agent_id, f"{role}.agent_id", forbid_placeholders=True)
        kid = _validate_lower_hex(key_id, _SHA256_LOWER_RE, f"{role}.key_id")
        if kid in self._revoked_w6_key_ids:
            raise PermissionError(f"w6_key_revoked: role={role}, agent={aid}, key_id={kid}")
        rmap = self._role_map(role)
        if aid not in rmap or kid not in rmap[aid]:
            raise PermissionError(f"w6_role_key_unpinned: role={role}, agent={aid}, key_id={kid}")
        pub = rmap[aid][kid]
        if pub in self._revoked_w6_pubkeys:
            raise PermissionError(f"w6_pubkey_revoked: role={role}, agent={aid}")
        return pub

    def verify_role_signature(
        self,
        *,
        domain: bytes,
        payload: Mapping[str, Any],
        role: str,
        agent_id: str,
        key_id: str,
        signature_hex: str,
        now_iso: str,
    ) -> str:
        pub = self.resolve_active_pubkey(role=role, agent_id=agent_id, key_id=key_id, now_iso=now_iso)
        sig = _validate_lower_hex(signature_hex, _ED25519_SIG_LOWER_RE, "signature")
        if not _w6_verify_obj(domain, _unfreeze_for_json(payload), sig, pub):
            raise PermissionError(f"w6_invalid_role_signature: role={role}, agent={agent_id}")
        return pub


def create_signed_w6_trust_bundle(
    *,
    s5_trust_bundle_digest: str,
    trust_bundle_version: str,
    trust_bundle_epoch: int,
    issued_at: str,
    expires_at: str,
    max_age_seconds: float,
    revocation_snapshot_version: str,
    revocation_snapshot_seq: int,
    revocation_snapshot_observed_at: str,
    pinned_episode_author_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_experience_synthesizer_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_learning_critic_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_learning_verifier_pubkeys: Mapping[str, Mapping[str, str]],
    trust_root_id: str,
    trust_root_private_key_seed_hex: str,
    revoked_w6_key_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
    revoked_w6_pubkeys: frozenset[str] | tuple[str, ...] | list[str] = (),
    s5_trust_bundle: W5S5TrustBundle | None = None,
) -> tuple[W6TrustBundle, Mapping[str, Mapping[str, str]]]:
    """Create and root-sign an additive `W6TrustBundle`, returning `(bundle, pinned_root_pubkeys)`."""
    root_pub = _pubkey_hex_from_seed_hex(trust_root_private_key_seed_hex)
    root_kid = derive_key_id(root_pub)
    pinned_roots = _freeze_root_key_map({trust_root_id: {root_kid: root_pub}})

    ea_map = _freeze_s4_role_key_map(pinned_episode_author_pubkeys, "pinned_episode_author_pubkeys")
    es_map = _freeze_s4_role_key_map(
        pinned_experience_synthesizer_pubkeys, "pinned_experience_synthesizer_pubkeys"
    )
    lc_map = _freeze_s4_role_key_map(pinned_learning_critic_pubkeys, "pinned_learning_critic_pubkeys")
    lv_map = _freeze_s4_role_key_map(pinned_learning_verifier_pubkeys, "pinned_learning_verifier_pubkeys")
    rev_kids = sorted(_validate_lower_hex(k, _SHA256_LOWER_RE, "revoked_w6_key_id") for k in revoked_w6_key_ids)
    rev_pubs = sorted(_validate_lower_hex(p, _SHA256_LOWER_RE, "revoked_w6_pubkey") for p in revoked_w6_pubkeys)

    unsigned_doc = {
        "contract": "factory.w6.trust-bundle",
        "contract_version": 1,
        "s5_trust_bundle_digest": _validate_lower_hex(s5_trust_bundle_digest, _SHA256_LOWER_RE, "s5_trust_bundle_digest"),
        "trust_bundle_version": _validate_nonempty_trimmed(trust_bundle_version, "trust_bundle_version"),
        "trust_bundle_epoch": _validate_positive_int(trust_bundle_epoch, "trust_bundle_epoch"),
        "issued_at": issued_at,
        "expires_at": expires_at,
        "max_age_seconds": float(_validate_finite_num(max_age_seconds, "max_age_seconds", allow_zero=False)),
        "revocation_snapshot_version": _validate_nonempty_trimmed(
            revocation_snapshot_version, "revocation_snapshot_version"
        ),
        "revocation_snapshot_seq": _validate_positive_int(revocation_snapshot_seq, "revocation_snapshot_seq"),
        "revocation_snapshot_observed_at": revocation_snapshot_observed_at,
        "pinned_episode_author_pubkeys": _unfreeze_for_json(ea_map),
        "pinned_experience_synthesizer_pubkeys": _unfreeze_for_json(es_map),
        "pinned_learning_critic_pubkeys": _unfreeze_for_json(lc_map),
        "pinned_learning_verifier_pubkeys": _unfreeze_for_json(lv_map),
        "revoked_w6_key_ids": rev_kids,
        "revoked_w6_pubkeys": rev_pubs,
        "trust_root_id": validate_canonical_agent_id(trust_root_id, "trust_root_id", forbid_placeholders=True),
        "trust_root_key_id": root_kid,
    }
    sig = _w6_sign_obj(DOMAIN_W6_TRUST_BUNDLE_V1, unsigned_doc, trust_root_private_key_seed_hex)
    bundle = W6TrustBundle(
        s5_trust_bundle_digest=unsigned_doc["s5_trust_bundle_digest"],
        trust_bundle_version=unsigned_doc["trust_bundle_version"],
        trust_bundle_epoch=unsigned_doc["trust_bundle_epoch"],
        issued_at=issued_at,
        expires_at=expires_at,
        max_age_seconds=max_age_seconds,
        revocation_snapshot_version=unsigned_doc["revocation_snapshot_version"],
        revocation_snapshot_seq=unsigned_doc["revocation_snapshot_seq"],
        revocation_snapshot_observed_at=revocation_snapshot_observed_at,
        pinned_episode_author_pubkeys=ea_map,
        pinned_experience_synthesizer_pubkeys=es_map,
        pinned_learning_critic_pubkeys=lc_map,
        pinned_learning_verifier_pubkeys=lv_map,
        trust_root_id=unsigned_doc["trust_root_id"],
        trust_root_key_id=root_kid,
        signature=sig,
        pinned_trust_root_pubkeys=pinned_roots,
        revoked_w6_key_ids=rev_kids,
        revoked_w6_pubkeys=rev_pubs,
        s5_trust_bundle=s5_trust_bundle,
    )
    return bundle, pinned_roots


def assert_disjoint_w6_roles(
    *,
    role_assignments: Mapping[str, tuple[str, str]],
    trust_bundle: W6TrustBundle,
    now_iso: str,
) -> None:
    """Enforce pairwise-distinct canonical agent IDs (case-insensitive) AND pairwise-distinct Ed25519 pubkeys."""
    seen_ids: dict[str, str] = {}
    seen_pubs: dict[str, str] = {}
    for role, (agent_id, key_id) in role_assignments.items():
        aid = validate_canonical_agent_id(agent_id, f"{role}.agent_id", forbid_placeholders=True)
        low = aid.lower()
        if low in seen_ids:
            raise PermissionError(
                f"w6_role_separation_violation: roles {seen_ids[low]!r} and {role!r} share agent_id {aid!r}"
            )
        seen_ids[low] = role
        pub = trust_bundle.resolve_active_pubkey(role=role, agent_id=aid, key_id=key_id, now_iso=now_iso)
        if pub in seen_pubs:
            raise PermissionError(
                f"w6_role_separation_violation: roles {seen_pubs[pub]!r} and {role!r} share Ed25519 pubkey"
            )
        seen_pubs[pub] = role


# ---------------------------------------------------------------------------
# 2. Cryptographic Pre-Registered Prediction & Anti-Backdating (W6-I04, W6-04)
# ---------------------------------------------------------------------------


def sign_preregistered_prediction(
    *,
    prediction_id: str,
    episode_id: str,
    project_id: str,
    hypothesis_id: str,
    prediction_kind: str,
    target_observable: str,
    uncertainty_note: str,
    committed_at: str,
    episode_author_id: str,
    episode_author_private_key_seed_hex: str,
    predicted_probability: float | None = None,
    predicted_point: float | None = None,
    predicted_lower: float | None = None,
    predicted_upper: float | None = None,
    nominal_coverage: float | None = None,
) -> dict[str, Any]:
    """Build and Ed25519-sign a `PreRegisteredPrediction v1` binding full signed envelope digest."""
    pid = _validate_w6_id(prediction_id, "prediction_id")
    eid = _validate_w6_id(episode_id, "episode_id")
    proj = _validate_nonempty_trimmed(project_id, "project_id")
    hid = _validate_node_id(hypothesis_id, "hypothesis_id")
    note = _validate_nonempty_trimmed(uncertainty_note, "uncertainty_note")
    _parse_iso_utc(committed_at, "committed_at")
    aid = validate_canonical_agent_id(episode_author_id, "episode_author_id", forbid_placeholders=True)

    if prediction_kind == "binary_event_probability":
        if target_observable not in VALID_BINARY_OBSERVABLES:
            raise ValueError(f"invalid binary target_observable: {target_observable!r}")
        if any(v is not None for v in (predicted_point, predicted_lower, predicted_upper, nominal_coverage)):
            raise ValueError("binary_event_probability forbids continuous interval fields")
        p = _validate_finite_num(predicted_probability, "predicted_probability", allow_zero=True)
        if p < 0.0 or p > 1.0:
            raise ValueError("predicted_probability must be within [0.0, 1.0]")
        p_prob: float | None = round(float(p), 6)
        p_pt = p_lo = p_hi = p_cov = None
    elif prediction_kind == "continuous_metric_interval":
        if target_observable not in VALID_CONTINUOUS_OBSERVABLES:
            raise ValueError(f"invalid continuous target_observable: {target_observable!r}")
        if predicted_probability is not None:
            raise ValueError("continuous_metric_interval forbids predicted_probability")
        pt = _validate_finite_num(predicted_point, "predicted_point", allow_zero=True)
        lo = _validate_finite_num(predicted_lower, "predicted_lower", allow_zero=True)
        hi = _validate_finite_num(predicted_upper, "predicted_upper", allow_zero=True)
        cov = _validate_finite_num(nominal_coverage, "nominal_coverage", allow_zero=False)
        if not (0.0 <= lo <= pt <= hi <= 1.0):
            raise ValueError("continuous interval requires 0.0 <= predicted_lower <= predicted_point <= predicted_upper <= 1.0")
        if round(float(cov), 6) not in VALID_NOMINAL_COVERAGES:
            raise ValueError(f"nominal_coverage must be in {sorted(VALID_NOMINAL_COVERAGES)}, got {cov!r}")
        p_prob = None
        p_pt = round(float(pt), 6)
        p_lo = round(float(lo), 6)
        p_hi = round(float(hi), 6)
        p_cov = round(float(cov), 6)
    else:
        raise ValueError(f"invalid prediction_kind: {prediction_kind!r}")

    pub = _pubkey_hex_from_seed_hex(episode_author_private_key_seed_hex)
    kid = derive_key_id(pub)

    unsigned_body: dict[str, Any] = {
        "contract": "factory.w6.preregistered-prediction",
        "contract_version": 1,
        "prediction_id": pid,
        "episode_id": eid,
        "project_id": proj,
        "hypothesis_id": hid,
        "prediction_kind": prediction_kind,
        "target_observable": target_observable,
        "predicted_probability": p_prob,
        "predicted_point": p_pt,
        "predicted_lower": p_lo,
        "predicted_upper": p_hi,
        "nominal_coverage": p_cov,
        "uncertainty_note": note,
        "committed_at": committed_at,
        "episode_author_id": aid,
        "episode_author_key_id": kid,
    }
    payload_digest = jcs_sha256(unsigned_body)
    sig = _w6_sign_obj(
        DOMAIN_W6_PREREGISTERED_PREDICTION_V1,
        {**unsigned_body, "prediction_payload_digest": payload_digest},
        episode_author_private_key_seed_hex,
    )
    signed_envelope_core = {
        **unsigned_body,
        "signature_algorithm": "Ed25519",
        "signature": sig,
        "prediction_payload_digest": payload_digest,
    }
    signed_digest = jcs_sha256(signed_envelope_core)
    doc = {**signed_envelope_core, "signed_prediction_digest": signed_digest}
    return validate_w6_contract(doc, schema_key="factory.w6.preregistered-prediction")


def verify_preregistered_prediction(
    prediction: Mapping[str, Any],
    *,
    trust_bundle: W6TrustBundle,
    now_iso: str,
) -> dict[str, Any]:
    """Validate schema, digests, continuous interval ordering, and Ed25519 signature of `PreRegisteredPrediction v1`."""
    doc = validate_w6_contract(prediction, schema_key="factory.w6.preregistered-prediction")
    if doc["prediction_kind"] == "continuous_metric_interval":
        if not (0.0 <= float(doc["predicted_lower"]) <= float(doc["predicted_point"]) <= float(doc["predicted_upper"]) <= 1.0):
            raise PermissionError("w6_preregistration_invalid_interval_order")
    unsigned_body = {
        k: doc[k]
        for k in (
            "contract",
            "contract_version",
            "prediction_id",
            "episode_id",
            "project_id",
            "hypothesis_id",
            "prediction_kind",
            "target_observable",
            "predicted_probability",
            "predicted_point",
            "predicted_lower",
            "predicted_upper",
            "nominal_coverage",
            "uncertainty_note",
            "committed_at",
            "episode_author_id",
            "episode_author_key_id",
        )
    }
    expected_payload_digest = jcs_sha256(unsigned_body)
    if doc["prediction_payload_digest"] != expected_payload_digest:
        raise PermissionError("w6_preregistration_payload_digest_mismatch")

    signed_envelope_core = {
        **unsigned_body,
        "signature_algorithm": doc["signature_algorithm"],
        "signature": doc["signature"],
        "prediction_payload_digest": doc["prediction_payload_digest"],
    }
    expected_signed_digest = jcs_sha256(signed_envelope_core)
    if doc["signed_prediction_digest"] != expected_signed_digest:
        raise PermissionError("w6_preregistration_signed_digest_mismatch")

    trust_bundle.verify_role_signature(
        domain=DOMAIN_W6_PREREGISTERED_PREDICTION_V1,
        payload={**unsigned_body, "prediction_payload_digest": expected_payload_digest},
        role="episode_author",
        agent_id=doc["episode_author_id"],
        key_id=doc["episode_author_key_id"],
        signature_hex=doc["signature"],
        now_iso=now_iso,
    )
    return doc


def extract_preregistered_prediction_digest_from_spec(experiment_spec: Mapping[str, Any]) -> str:
    """Extract the unique canonical `preregistered_prediction_digest=<64-hex>` token from `ExperimentSpec.protocol.steps`."""
    proto = experiment_spec.get("protocol")
    steps = proto.get("steps") if isinstance(proto, Mapping) else None
    if not isinstance(steps, (list, tuple)) or not steps:
        raise PermissionError("w6_preregistration_binding_invalid: missing ExperimentSpec.protocol.steps")
    found: list[str] = []
    for step in steps:
        if isinstance(step, str):
            found.extend(_PREREG_STEP_TOKEN_RE.findall(step))
    if len(found) != 1:
        raise PermissionError(
            f"w6_preregistration_binding_invalid: expected exactly 1 preregistered_prediction_digest token "
            f"in ExperimentSpec.protocol.steps, found {len(found)}"
        )
    return found[0]


def verify_preregistration_before_execution(
    *,
    prediction: Mapping[str, Any],
    experiment_spec: Mapping[str, Any],
    execution_authorization: Mapping[str, Any],
    telemetry_envelope: Mapping[str, Any],
    execution_receipt: Mapping[str, Any],
    w6_trust_bundle: W6TrustBundle,
    s5_trust_bundle: W5S5TrustBundle,
    now_iso: str,
) -> dict[str, Any]:
    """Enforce all 4 W6-I04 anti-backdating conditions binding `signed_prediction_digest` before execution.

    Verifies:
      1. Valid `PreRegisteredPrediction v1` Ed25519 signature by pinned `episode_author` (`W6TrustBundle`).
      2. Exact unique `preregistered_prediction_digest=<signed_prediction_digest>` token inside
         frozen `ExperimentSpec.protocol.steps`.
      3. W5 `ExecutionAuthorization` (signed by W5 `authorizer`) and W5 `ExecutionTelemetryEnvelope v2`
         (`contract_version: 2`, signed by W5 `attestor`) bind that exact `protocol_digest` and
         `experiment_spec_digest`.
      4. Strict UTC chronological order: `committed_at <= authorization.issued_at <= execution_receipt.started_at`.
    """
    from .w5_execution_auth import (
        AUTH_DOMAIN_TAG,
        TELEMETRY_DOMAIN_TAG,
    )

    if s5_trust_bundle.bundle_digest != w6_trust_bundle.s5_trust_bundle_digest:
        raise PermissionError("w6_preregistration_binding_invalid: s5_trust_bundle_digest mismatch")

    verified_pred = verify_preregistered_prediction(prediction, trust_bundle=w6_trust_bundle, now_iso=now_iso)
    spec_token_digest = extract_preregistered_prediction_digest_from_spec(experiment_spec)
    if spec_token_digest != verified_pred["signed_prediction_digest"]:
        raise PermissionError(
            "w6_preregistration_binding_invalid: ExperimentSpec.protocol.steps digest != signed_prediction_digest"
        )

    # Verify protocol_digest and experiment_spec_digest integrity using frozen W5 validator
    from .w5_execution_auth import _load_w5_contract_validator

    spec_plain = _unfreeze_for_json(experiment_spec)
    spec_digest = _load_w5_contract_validator().require_valid_w5_contract(spec_plain)
    proto = spec_plain.get("protocol")
    proto_digest = str(proto.get("protocol_digest", "")) if isinstance(proto, Mapping) else ""
    if not _SHA256_LOWER_RE.fullmatch(proto_digest):
        raise PermissionError("w6_preregistration_binding_invalid: missing valid ExperimentSpec.protocol.protocol_digest")

    # Verify W5 ExecutionAuthorization signature & digest bindings against S3 trust bundle
    s3_tb = s5_trust_bundle.s4_trust_bundle.s3_trust_bundle
    auth_plain = _unfreeze_for_json(execution_authorization)
    if auth_plain.get("contract") != "factory.w5.execution-authorization" or auth_plain.get("contract_version") != 1:
        raise PermissionError("w6_preregistration_binding_invalid: invalid ExecutionAuthorization contract")
    if auth_plain.get("experiment_spec_digest") != spec_digest or auth_plain.get("protocol_digest") != proto_digest:
        raise PermissionError("w6_preregistration_binding_invalid: ExecutionAuthorization does not bind ExperimentSpec/protocol")
    auth_issuer = str(auth_plain.get("issued_by", ""))
    auth_kid = str(auth_plain.get("key_id", ""))
    auth_sig = str(auth_plain.get("signature", ""))
    auth_pub_map = s3_tb.pinned_authorizer_pubkeys.get(auth_issuer, {})
    if auth_kid not in auth_pub_map or auth_kid in s3_tb.revoked_key_ids:
        raise PermissionError("w6_preregistration_binding_invalid: unpinned or revoked W5 authorizer key")
    auth_pub = auth_pub_map[auth_kid]
    if auth_pub in s3_tb.revoked_pubkeys:
        raise PermissionError("w6_preregistration_binding_invalid: revoked W5 authorizer pubkey")
    auth_unsigned = {k: v for k, v in auth_plain.items() if k != "signature"}
    if not _w6_verify_obj(AUTH_DOMAIN_TAG, auth_unsigned, auth_sig, auth_pub):
        raise PermissionError("w6_preregistration_binding_invalid: invalid W5 ExecutionAuthorization signature")

    # Verify W5 ExecutionTelemetryEnvelope v2 signature & digest bindings
    tel_plain = _unfreeze_for_json(telemetry_envelope)
    if tel_plain.get("contract") != "factory.w5.execution-telemetry-envelope" or tel_plain.get("contract_version") != 2:
        raise PermissionError("w6_preregistration_binding_invalid: expected ExecutionTelemetryEnvelope v2 (contract_version=2)")
    if (
        tel_plain.get("experiment_spec_digest") != spec_digest
        or tel_plain.get("protocol_digest") != proto_digest
        or tel_plain.get("authorization_digest") != jcs_sha256(auth_plain)
    ):
        raise PermissionError("w6_preregistration_binding_invalid: ExecutionTelemetryEnvelope v2 binding mismatch")
    att_id = str(tel_plain.get("attestor_id", ""))
    att_kid = str(tel_plain.get("key_id", ""))
    att_sig = str(tel_plain.get("signature", ""))
    att_pub_map = s3_tb.pinned_attestor_pubkeys.get(att_id, {})
    if att_kid not in att_pub_map or att_kid in s3_tb.revoked_key_ids:
        raise PermissionError("w6_preregistration_binding_invalid: unpinned or revoked W5 attestor key")
    att_pub = att_pub_map[att_kid]
    if att_pub in s3_tb.revoked_pubkeys:
        raise PermissionError("w6_preregistration_binding_invalid: revoked W5 attestor pubkey")
    tel_unsigned = {k: v for k, v in tel_plain.items() if k != "signature"}
    if not _w6_verify_obj(TELEMETRY_DOMAIN_TAG, tel_unsigned, att_sig, att_pub):
        raise PermissionError("w6_preregistration_binding_invalid: invalid W5 ExecutionTelemetryEnvelope v2 signature")

    # Verify ExecutionReceipt v1 linkage
    rec_plain = _unfreeze_for_json(execution_receipt)
    if rec_plain.get("execution_id") != tel_plain.get("execution_id"):
        raise PermissionError("w6_preregistration_binding_invalid: ExecutionReceipt execution_id mismatch")
    if rec_plain.get("experiment_id") != spec_plain.get("experiment_id"):
        raise PermissionError("w6_preregistration_binding_invalid: ExecutionReceipt experiment_id mismatch")

    # Verify strict UTC chronological order: committed_at <= authorization.issued_at <= execution_receipt.started_at
    comm_dt = _parse_iso_utc(verified_pred["committed_at"], "prediction.committed_at")
    auth_iss_dt = _parse_iso_utc(str(auth_plain.get("issued_at", "")), "authorization.issued_at")
    rec_start_dt = _parse_iso_utc(str(rec_plain.get("started_at", "")), "execution_receipt.started_at")
    if comm_dt > auth_iss_dt:
        raise PermissionError("w6_preregistration_binding_invalid: committed_at is after authorization.issued_at (backdating)")
    if auth_iss_dt > rec_start_dt:
        raise PermissionError("w6_preregistration_binding_invalid: authorization.issued_at is after execution_receipt.started_at")

    return verified_pred


# ---------------------------------------------------------------------------
# 3. Isolated Non-Authoritative W6ExperienceStore (W6-02, W6-06)
# ---------------------------------------------------------------------------

_W6_EXPECTED_TABLES: frozenset[str] = frozenset(
    {
        "w6_episodes",
        "w6_predictions",
        "w6_hypothesis_nodes",
        "w6_hypothesis_edges",
        "w6_episode_events",
        "w6_checkpoints",
    }
)

_W6_EXPECTED_TRIGGERS: frozenset[str] = frozenset(
    {
        "w6_episode_events_no_update",
        "w6_episode_events_no_delete",
        "w6_hypothesis_edges_no_update",
        "w6_hypothesis_edges_no_delete",
        "w6_predictions_no_update",
        "w6_predictions_no_delete",
        "w6_checkpoints_no_update",
        "w6_checkpoints_no_delete",
    }
)

_W6_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS w6_episodes (
    episode_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    state TEXT NOT NULL,
    epistemic_class TEXT NOT NULL,
    outcome_status TEXT NOT NULL,
    failure_category TEXT,
    last_nonterminal_state TEXT NOT NULL,
    provenance_json TEXT,
    episode_digest TEXT NOT NULL,
    episode_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS w6_predictions (
    signed_prediction_digest TEXT PRIMARY KEY,
    prediction_id TEXT NOT NULL UNIQUE,
    episode_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    prediction_kind TEXT NOT NULL,
    committed_at TEXT NOT NULL,
    prediction_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS w6_hypothesis_nodes (
    project_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    statement TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project_id, node_id)
);

CREATE TABLE IF NOT EXISTS w6_hypothesis_edges (
    edge_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    from_node_id TEXT NOT NULL,
    to_node_id TEXT NOT NULL,
    edge_kind TEXT NOT NULL,
    supporting_episode_id TEXT NOT NULL,
    supporting_episode_state TEXT NOT NULL,
    evidence_digest TEXT NOT NULL,
    independence_group_id TEXT NOT NULL,
    weight_claim REAL NOT NULL,
    edge_digest TEXT NOT NULL,
    edge_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS w6_episode_events (
    sequence_no INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    project_id TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    transition_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    actor_id TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    previous_hash TEXT NOT NULL,
    event_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS w6_checkpoints (
    checkpoint_digest TEXT PRIMARY KEY,
    checkpoint_id TEXT NOT NULL UNIQUE,
    project_id TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    chain_tip_hash TEXT NOT NULL,
    checkpoint_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_w6_episodes_proj_state ON w6_episodes(project_id, state);
CREATE INDEX IF NOT EXISTS idx_w6_edges_proj_to ON w6_hypothesis_edges(project_id, to_node_id, edge_kind);
CREATE INDEX IF NOT EXISTS idx_w6_events_proj_seq ON w6_episode_events(project_id, sequence_no);
CREATE INDEX IF NOT EXISTS idx_w6_events_ep_seq ON w6_episode_events(episode_id, sequence_no);

CREATE TRIGGER IF NOT EXISTS w6_episode_events_no_update
BEFORE UPDATE ON w6_episode_events BEGIN
    SELECT RAISE(ABORT, 'w6_episode_events is append-only');
END;

CREATE TRIGGER IF NOT EXISTS w6_episode_events_no_delete
BEFORE DELETE ON w6_episode_events BEGIN
    SELECT RAISE(ABORT, 'w6_episode_events cannot be deleted');
END;

CREATE TRIGGER IF NOT EXISTS w6_hypothesis_edges_no_update
BEFORE UPDATE ON w6_hypothesis_edges BEGIN
    SELECT RAISE(ABORT, 'w6_hypothesis_edges is append-only');
END;

CREATE TRIGGER IF NOT EXISTS w6_hypothesis_edges_no_delete
BEFORE DELETE ON w6_hypothesis_edges BEGIN
    SELECT RAISE(ABORT, 'w6_hypothesis_edges cannot be deleted');
END;

CREATE TRIGGER IF NOT EXISTS w6_predictions_no_update
BEFORE UPDATE ON w6_predictions BEGIN
    SELECT RAISE(ABORT, 'w6_predictions is append-only');
END;

CREATE TRIGGER IF NOT EXISTS w6_predictions_no_delete
BEFORE DELETE ON w6_predictions BEGIN
    SELECT RAISE(ABORT, 'w6_predictions cannot be deleted');
END;

CREATE TRIGGER IF NOT EXISTS w6_checkpoints_no_update
BEFORE UPDATE ON w6_checkpoints BEGIN
    SELECT RAISE(ABORT, 'w6_checkpoints is append-only');
END;

CREATE TRIGGER IF NOT EXISTS w6_checkpoints_no_delete
BEFORE DELETE ON w6_checkpoints BEGIN
    SELECT RAISE(ABORT, 'w6_checkpoints cannot be deleted');
END;
"""


@dataclass(frozen=True)
class _AtomicEventPlan:
    """Internal transactional write plan computed strictly inside a BEGIN IMMEDIATE lock."""

    event_id: str
    project_id: str
    episode_id: str
    transition_id: str
    idempotency_key: str
    actor_id: str
    actor_role: str
    occurred_at: str
    payload: Mapping[str, Any]
    apply_fn: Callable[[sqlite3.Connection], Any]
    result: Any


@dataclass(frozen=True)
class W6IntegrityReport:
    """Honest local integrity report for `W6ExperienceStore` (explicitly declares external_anti_rollback=False)."""

    ok: bool
    project_id: str | None
    events_verified: int
    episodes_verified: int
    edges_verified: int
    chain_tip_hash: str
    predictions_verified: int = 0
    nodes_verified: int = 0
    checkpoints_verified: int = 0
    full_store_rollback_protected: bool = False
    external_anti_rollback: bool = False
    trust_tier: str = "ci_same_host_supervisor"


def _compute_event_hash(
    *,
    event_id: str,
    project_id: str,
    episode_id: str,
    transition_id: str,
    idempotency_key: str,
    actor_id: str,
    actor_role: str,
    occurred_at: str,
    payload_json: str,
    previous_hash: str,
) -> str:
    body = {
        "contract": "factory.w6.episode-event-record",
        "contract_version": 1,
        "event_id": event_id,
        "project_id": project_id,
        "episode_id": episode_id,
        "transition_id": transition_id,
        "idempotency_key": idempotency_key,
        "actor_id": actor_id,
        "actor_role": actor_role,
        "occurred_at": occurred_at,
        "payload_sha256": hashlib.sha256(payload_json.encode("utf-8")).hexdigest(),
        "previous_hash": previous_hash,
    }
    return jcs_sha256(body)


class W6ExperienceStore:
    """Isolated, non-authoritative SQLite WAL store for W6 with TOCTOU & authoritative-UPKB guards."""

    def __init__(self, db_path: Path | str) -> None:
        raw_path = Path(db_path)
        db_abs = _verify_parent_chain_no_symlinks(raw_path)
        _verify_sqlite_sidecars_no_symlinks(db_abs, open_check=True)
        if _IS_WINDOWS:
            file_id: tuple[int, ...] = _win_create_or_verify_regular_file(db_abs)
        else:
            file_id = _posix_create_or_verify_regular_file(db_abs)
        self._db_path = db_abs
        self._file_identity = file_id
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
                win_pin_handle, pre_id = _win_open_non_delete_share_handle(self._db_path)
                if pre_id != self._file_identity:
                    raise PermissionError("toctou_file_identity_changed: W6 store DB identity changed")
            else:
                pre_id = _capture_file_identity(self._db_path, open_check=True)
                if pre_id != self._file_identity:
                    raise PermissionError("toctou_file_identity_changed: W6 store DB identity changed")
                if Path("/proc/self/fd").is_dir():
                    linux_pre_fds = _linux_snapshot_regular_fds()

            conn = sqlite3.connect(str(self._db_path), timeout=30.0, isolation_level=None)
            try:
                conn.execute("PRAGMA busy_timeout = 30000")
                conn.execute("SELECT count(1) FROM sqlite_master").fetchall()

                if linux_pre_fds is not None:
                    allowed_ids: set[tuple[int, int]] = {(int(self._file_identity[0]), int(self._file_identity[1]))}
                    for suffix in ("-wal", "-shm"):
                        sc = Path(f"{self._db_path}{suffix}")
                        try:
                            lst = os.lstat(sc)
                        except FileNotFoundError:
                            continue
                        if stat.S_ISLNK(lst.st_mode):
                            raise PermissionError(f"symlink_rejected: {str(sc)!r}")
                        if not stat.S_ISREG(lst.st_mode):
                            raise PermissionError(f"sqlite_sidecar_not_regular_file: {str(sc)!r}")
                        allowed_ids.add((int(lst.st_dev), int(lst.st_ino)))
                    post_fds = _linux_snapshot_regular_fds() - linux_pre_fds
                    opened_ids = {(dev, ino) for _, dev, ino in post_fds}
                    if (int(self._file_identity[0]), int(self._file_identity[1])) not in opened_ids:
                        raise PermissionError("toctou_opened_fd_identity_mismatch: W6 store FD mismatch")
                    if opened_ids - allowed_ids:
                        raise PermissionError("toctou_opened_fd_identity_mismatch: unexpected FD opened")

                rows = conn.execute("PRAGMA database_list").fetchall()
                main_paths = [r[2] for r in rows if len(r) >= 3 and r[1] == "main"]
                if len(main_paths) != 1 or not main_paths[0]:
                    raise PermissionError("sqlite_database_list_invalid")
                post_path = Path(main_paths[0])
                post_id = _capture_file_identity(post_path, open_check=False)
                if post_id != self._file_identity:
                    raise PermissionError("toctou_file_identity_mismatch: post-open identity changed")
                _verify_sqlite_sidecars_no_symlinks(post_path, open_check=False)
                return conn
            except Exception:
                conn.close()
                raise
        finally:
            if win_pin_handle is not None and _kernel32 is not None:
                _kernel32.CloseHandle(win_pin_handle)

    def _initialize_and_verify_schema(self) -> None:
        conn = self._connect_verified()
        try:
            # Inspect sqlite_master inside BEGIN IMMEDIATE BEFORE WAL pragma or ANY DDL (ZERO bytes written on reject!)
            conn.execute("BEGIN IMMEDIATE")
            is_empty = False
            try:
                try:
                    _reject_upkb_sql_core_connection(conn, runtime_name="W6ExperienceStore")
                except RuntimeError as exc:
                    raise PermissionError(f"authoritative_upkb_db_rejected: {exc}") from exc
                rows = conn.execute(
                    "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                ).fetchall()
                if not rows:
                    is_empty = True
                else:
                    tables = {r[1] for r in rows if r[0] == "table"}
                    triggers = {r[1] for r in rows if r[0] == "trigger"}
                    if tables != _W6_EXPECTED_TABLES:
                        raise PermissionError(
                            f"w6_store_foreign_or_tampered_schema: tables={sorted(tables)!r} != expected={sorted(_W6_EXPECTED_TABLES)!r}"
                        )
                    if not _W6_EXPECTED_TRIGGERS.issubset(triggers):
                        raise PermissionError(
                            f"w6_store_missing_append_only_triggers: missing={sorted(_W6_EXPECTED_TRIGGERS - triggers)!r}"
                        )
            except Exception:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")

            if is_empty:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA foreign_keys = ON")
                conn.executescript(_W6_SCHEMA_SQL)
            else:
                conn.execute("PRAGMA foreign_keys = ON")
        finally:
            conn.close()

    def run_atomic_event_tx(
        self,
        prepare_fn: Callable[[sqlite3.Connection], _AtomicEventPlan | tuple[None, Any]],
    ) -> tuple[bool, str | None, Any]:
        """Execute read-validate-write atomically inside a single `BEGIN IMMEDIATE` transaction.

        `prepare_fn(conn)` runs strictly inside `BEGIN IMMEDIATE` so all reads, invariant checks
        (FSM state, DAG acyclicity, anti-echo-chamber, node immutability), event hashing, and
        materialized updates execute as a single race-free atomic unit.

        If `prepare_fn(conn)` returns `(None, result)`, commits cleanly without appending an event
        (used for read-only/already-recovered no-op paths). Otherwise appends the hash-chained
        event, runs `plan.apply_fn(conn)`, and commits atomically.
        """
        conn = self._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                planned = prepare_fn(conn)
                if isinstance(planned, tuple) and len(planned) == 2 and planned[0] is None:
                    conn.execute("COMMIT")
                    return False, None, planned[1]
                if not isinstance(planned, _AtomicEventPlan):
                    raise TypeError("prepare_fn must return _AtomicEventPlan or (None, result)")

                payload_json = json.dumps(
                    _unfreeze_for_json(planned.payload),
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                existing = conn.execute(
                    "SELECT payload_json, event_hash FROM w6_episode_events WHERE idempotency_key = ?",
                    (planned.idempotency_key,),
                ).fetchone()
                if existing is not None:
                    if existing[0] != payload_json:
                        raise PermissionError(
                            f"w6_idempotency_conflict: key {planned.idempotency_key!r} reused with conflicting payload"
                        )
                    conn.execute("ROLLBACK")
                    return True, str(existing[1]), planned.result

                last_row = conn.execute(
                    "SELECT event_hash FROM w6_episode_events ORDER BY sequence_no DESC LIMIT 1"
                ).fetchone()
                prev_hash = str(last_row[0]) if last_row is not None else GENESIS_EVENT_HASH
                ev_hash = _compute_event_hash(
                    event_id=planned.event_id,
                    project_id=planned.project_id,
                    episode_id=planned.episode_id,
                    transition_id=planned.transition_id,
                    idempotency_key=planned.idempotency_key,
                    actor_id=planned.actor_id,
                    actor_role=planned.actor_role,
                    occurred_at=planned.occurred_at,
                    payload_json=payload_json,
                    previous_hash=prev_hash,
                )
                conn.execute(
                    """
                    INSERT INTO w6_episode_events (
                        event_id, project_id, episode_id, transition_id, idempotency_key,
                        actor_id, actor_role, occurred_at, payload_json, previous_hash, event_hash
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        planned.event_id,
                        planned.project_id,
                        planned.episode_id,
                        planned.transition_id,
                        planned.idempotency_key,
                        planned.actor_id,
                        planned.actor_role,
                        planned.occurred_at,
                        payload_json,
                        prev_hash,
                        ev_hash,
                    ),
                )
                apply_res = planned.apply_fn(conn)
                conn.execute("COMMIT")
                return False, ev_hash, (planned.result if apply_res is None else apply_res)
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def append_event_and_apply(
        self,
        *,
        event_id: str,
        project_id: str,
        episode_id: str,
        transition_id: str,
        idempotency_key: str,
        actor_id: str,
        actor_role: str,
        occurred_at: str,
        payload: Mapping[str, Any],
        apply_fn: Callable[[sqlite3.Connection], Any],
    ) -> tuple[bool, str, Any]:
        """Atomically append hash-chained event and apply materialized state update inside BEGIN IMMEDIATE."""
        was_replay, ev_hash, res = self.run_atomic_event_tx(
            lambda _conn: _AtomicEventPlan(
                event_id=event_id,
                project_id=project_id,
                episode_id=episode_id,
                transition_id=transition_id,
                idempotency_key=idempotency_key,
                actor_id=actor_id,
                actor_role=actor_role,
                occurred_at=occurred_at,
                payload=payload,
                apply_fn=apply_fn,
                result=None,
            )
        )
        assert ev_hash is not None
        return was_replay, ev_hash, res

    def _get_episode_row_on_conn(
        self, conn: sqlite3.Connection, *, project_id: str, episode_id: str
    ) -> tuple[dict[str, Any], str, dict[str, Any] | None] | None:
        row = conn.execute(
            "SELECT project_id, episode_json, last_nonterminal_state, provenance_json FROM w6_episodes WHERE episode_id = ?",
            (episode_id,),
        ).fetchone()
        if row is None:
            return None
        if str(row[0]) != project_id:
            raise PermissionError(
                f"w6_project_isolation_violation: episode {episode_id!r} belongs to project {row[0]!r}, not {project_id!r}"
            )
        prov = json.loads(str(row[3])) if row[3] is not None else None
        return json.loads(str(row[1])), str(row[2]), prov

    def get_episode(self, *, project_id: str, episode_id: str) -> dict[str, Any] | None:
        conn = self._connect_verified()
        try:
            rec = self._get_episode_row_on_conn(conn, project_id=project_id, episode_id=episode_id)
            return rec[0] if rec is not None else None
        finally:
            conn.close()

    def get_prediction(self, *, project_id: str, signed_prediction_digest: str) -> dict[str, Any] | None:
        conn = self._connect_verified()
        try:
            row = conn.execute(
                "SELECT project_id, prediction_json FROM w6_predictions WHERE signed_prediction_digest = ?",
                (signed_prediction_digest,),
            ).fetchone()
            if row is None:
                return None
            if str(row[0]) != project_id:
                raise PermissionError("w6_project_isolation_violation: prediction belongs to another project")
            return json.loads(str(row[1]))
        finally:
            conn.close()

    def list_edges(self, *, project_id: str, to_node_id: str | None = None) -> list[dict[str, Any]]:
        conn = self._connect_verified()
        try:
            if to_node_id is not None:
                rows = conn.execute(
                    "SELECT edge_json FROM w6_hypothesis_edges WHERE project_id = ? AND to_node_id = ? ORDER BY edge_id",
                    (project_id, to_node_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT edge_json FROM w6_hypothesis_edges WHERE project_id = ? ORDER BY edge_id",
                    (project_id,),
                ).fetchall()
            return [json.loads(str(r[0])) for r in rows]
        finally:
            conn.close()

    def _verify_integrity_on_conn(
        self, conn: sqlite3.Connection, *, project_id: str | None = None
    ) -> W6IntegrityReport:
        """Verify full hash-chain, all 8 append-only triggers, and ALL 5 materialized tables against event replay."""
        triggers = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall()
        }
        if not _W6_EXPECTED_TRIGGERS.issubset(triggers):
            raise PermissionError(
                f"w6_store_integrity_tamper_detected: append-only triggers dropped: "
                f"{sorted(_W6_EXPECTED_TRIGGERS - triggers)!r}"
            )

        ev_rows = conn.execute(
            """
            SELECT sequence_no, event_id, project_id, episode_id, transition_id, idempotency_key,
                   actor_id, actor_role, occurred_at, payload_json, previous_hash, event_hash
            FROM w6_episode_events
            ORDER BY sequence_no ASC
            """
        ).fetchall()

        expected_prev = GENESIS_EVENT_HASH
        replayed_episodes: dict[str, tuple[str, str, str, str, str | None, str, str | None, str, str, str]] = {}
        replayed_predictions: dict[str, tuple[str, str, str, str, str, str]] = {}
        replayed_nodes: dict[tuple[str, str], tuple[str, str, str, str]] = {}
        replayed_edges: dict[str, tuple[str, str, str, str, str, str, str, str, float, str, str, str]] = {}
        replayed_checkpoints: dict[str, tuple[str, str, str, str, str, str]] = {}

        for r in ev_rows:
            seq, eid, proj, ep_id, tr_id, idem, aid, arole, occ, pjson, prev_h, ev_h = r
            if prev_h != expected_prev:
                raise PermissionError(
                    f"w6_store_integrity_tamper_detected: hash-chain break at seq={seq} ({prev_h} != {expected_prev})"
                )
            recomputed = _compute_event_hash(
                event_id=eid,
                project_id=proj,
                episode_id=ep_id,
                transition_id=tr_id,
                idempotency_key=idem,
                actor_id=aid,
                actor_role=arole,
                occurred_at=occ,
                payload_json=pjson,
                previous_hash=prev_h,
            )
            if recomputed != ev_h:
                raise PermissionError(
                    f"w6_store_integrity_tamper_detected: event_hash mismatch at seq={seq}"
                )
            expected_prev = ev_h

            payload = json.loads(pjson)
            if "episode" in payload and isinstance(payload["episode"], dict):
                ep = payload["episode"]
                ep_canon_json = json.dumps(ep, sort_keys=True, separators=(",", ":"), allow_nan=False)
                prev_ep_rec = replayed_episodes.get(str(ep["episode_id"]))
                last_nt = str(payload.get("last_nonterminal_state") or ep["state"])
                if "outcome_provenance" in payload and payload["outcome_provenance"] is not None:
                    prov_json: str | None = json.dumps(
                        payload["outcome_provenance"], sort_keys=True, separators=(",", ":"), allow_nan=False
                    )
                else:
                    prov_json = prev_ep_rec[6] if prev_ep_rec is not None else None
                replayed_episodes[str(ep["episode_id"])] = (
                    str(ep["project_id"]),
                    str(ep["state"]),
                    str(ep["epistemic_class"]),
                    str(ep["outcome_status"]),
                    ep["failure_category"],
                    last_nt,
                    prov_json,
                    str(ep["episode_digest"]),
                    ep_canon_json,
                    str(ep["updated_at"]),
                )
            if "prediction" in payload and isinstance(payload["prediction"], dict):
                pr = payload["prediction"]
                pr_canon_json = json.dumps(pr, sort_keys=True, separators=(",", ":"), allow_nan=False)
                replayed_predictions[str(pr["signed_prediction_digest"])] = (
                    str(pr["prediction_id"]),
                    str(pr["episode_id"]),
                    str(pr["project_id"]),
                    str(pr["prediction_kind"]),
                    str(pr["committed_at"]),
                    pr_canon_json,
                )
            if "node" in payload and isinstance(payload["node"], dict):
                nd = payload["node"]
                key_nd = (str(nd["project_id"]), str(nd["node_id"]))
                prev_nd = replayed_nodes.get(key_nd)
                created_at_nd = prev_nd[2] if prev_nd is not None else str(nd["created_at"])
                if prev_nd is not None and prev_nd[0] != str(nd["statement"]):
                    raise PermissionError(
                        f"w6_store_integrity_tamper_detected: node {key_nd!r} statement mutated in event history"
                    )
                replayed_nodes[key_nd] = (
                    str(nd["statement"]),
                    str(nd["status"]),
                    created_at_nd,
                    str(nd["updated_at"]),
                )
            if "edge" in payload and isinstance(payload["edge"], dict):
                ed = payload["edge"]
                ed_canon_json = json.dumps(ed, sort_keys=True, separators=(",", ":"), allow_nan=False)
                replayed_edges[str(ed["edge_id"])] = (
                    str(ed["project_id"]),
                    str(ed["from_node_id"]),
                    str(ed["to_node_id"]),
                    str(ed["edge_kind"]),
                    str(ed["supporting_episode_id"]),
                    str(ed["supporting_episode_state"]),
                    str(ed["evidence_digest"]),
                    str(ed["independence_group_id"]),
                    float(ed["weight_claim"]),
                    str(ed["edge_digest"]),
                    ed_canon_json,
                    str(ed["created_at"]),
                )
            if "checkpoint" in payload and isinstance(payload["checkpoint"], dict):
                cp = payload["checkpoint"]
                cp_dig = str(payload["checkpoint_digest"])
                cp_tip = str(payload["chain_tip_hash"])
                if cp_tip != prev_h:
                    raise PermissionError(
                        f"w6_store_integrity_tamper_detected: checkpoint {cp_dig!r} chain_tip_hash mismatch"
                    )
                cp_canon_json = json.dumps(cp, sort_keys=True, separators=(",", ":"), allow_nan=False)
                replayed_checkpoints[cp_dig] = (
                    str(cp["checkpoint_id"]),
                    str(cp["project_id"]),
                    str(ep_id),
                    cp_tip,
                    cp_canon_json,
                    str(cp["updated_at"]),
                )

        # 1. Compare materialized w6_episodes against replayed event history
        mat_eps = conn.execute(
            """
            SELECT episode_id, project_id, state, epistemic_class, outcome_status,
                   failure_category, last_nonterminal_state, provenance_json,
                   episode_digest, episode_json, updated_at
            FROM w6_episodes
            """
        ).fetchall()
        if len(mat_eps) != len(replayed_episodes):
            raise PermissionError(
                f"w6_store_integrity_tamper_detected: w6_episodes count {len(mat_eps)} != replayed {len(replayed_episodes)}"
            )
        for row in mat_eps:
            ep_id = str(row[0])
            exp_tup = replayed_episodes.get(ep_id)
            obs_tup = (
                str(row[1]),
                str(row[2]),
                str(row[3]),
                str(row[4]),
                row[5],
                str(row[6]),
                row[7],
                str(row[8]),
                str(row[9]),
                str(row[10]),
            )
            if exp_tup != obs_tup:
                raise PermissionError(
                    f"w6_store_integrity_tamper_detected: materialized episode {ep_id!r} diverges from event replay"
                )

        # 2. Compare materialized w6_predictions against replayed event history
        mat_preds = conn.execute(
            """
            SELECT signed_prediction_digest, prediction_id, episode_id, project_id,
                   prediction_kind, committed_at, prediction_json
            FROM w6_predictions
            """
        ).fetchall()
        if len(mat_preds) != len(replayed_predictions):
            raise PermissionError(
                f"w6_store_integrity_tamper_detected: w6_predictions count {len(mat_preds)} != replayed {len(replayed_predictions)}"
            )
        for row in mat_preds:
            pdig = str(row[0])
            exp_pr = replayed_predictions.get(pdig)
            obs_pr = (str(row[1]), str(row[2]), str(row[3]), str(row[4]), str(row[5]), str(row[6]))
            if exp_pr != obs_pr:
                raise PermissionError(
                    f"w6_store_integrity_tamper_detected: materialized prediction {pdig!r} diverges from event replay"
                )

        # 3. Compare materialized w6_hypothesis_nodes against replayed event history
        mat_nodes = conn.execute(
            "SELECT project_id, node_id, statement, status, created_at, updated_at FROM w6_hypothesis_nodes"
        ).fetchall()
        if len(mat_nodes) != len(replayed_nodes):
            raise PermissionError(
                f"w6_store_integrity_tamper_detected: w6_hypothesis_nodes count {len(mat_nodes)} != replayed {len(replayed_nodes)}"
            )
        for row in mat_nodes:
            key_nd = (str(row[0]), str(row[1]))
            exp_nd = replayed_nodes.get(key_nd)
            obs_nd = (str(row[2]), str(row[3]), str(row[4]), str(row[5]))
            if exp_nd != obs_nd:
                raise PermissionError(
                    f"w6_store_integrity_tamper_detected: materialized node {key_nd!r} diverges from event replay"
                )

        # 4. Compare materialized w6_hypothesis_edges against replayed event history
        mat_edges = conn.execute(
            """
            SELECT edge_id, project_id, from_node_id, to_node_id, edge_kind,
                   supporting_episode_id, supporting_episode_state, evidence_digest,
                   independence_group_id, weight_claim, edge_digest, edge_json, created_at
            FROM w6_hypothesis_edges
            """
        ).fetchall()
        if len(mat_edges) != len(replayed_edges):
            raise PermissionError(
                f"w6_store_integrity_tamper_detected: w6_hypothesis_edges count {len(mat_edges)} != replayed {len(replayed_edges)}"
            )
        for row in mat_edges:
            edge_id = str(row[0])
            exp_et = replayed_edges.get(edge_id)
            obs_et = (
                str(row[1]),
                str(row[2]),
                str(row[3]),
                str(row[4]),
                str(row[5]),
                str(row[6]),
                str(row[7]),
                str(row[8]),
                float(row[9]),
                str(row[10]),
                str(row[11]),
                str(row[12]),
            )
            if exp_et != obs_et:
                raise PermissionError(
                    f"w6_store_integrity_tamper_detected: materialized edge {edge_id!r} diverges from event replay"
                )

        # 5. Compare materialized w6_checkpoints against replayed event history
        mat_cps = conn.execute(
            """
            SELECT checkpoint_digest, checkpoint_id, project_id, episode_id,
                   chain_tip_hash, checkpoint_json, updated_at
            FROM w6_checkpoints
            """
        ).fetchall()
        if len(mat_cps) != len(replayed_checkpoints):
            raise PermissionError(
                f"w6_store_integrity_tamper_detected: w6_checkpoints count {len(mat_cps)} != replayed {len(replayed_checkpoints)}"
            )
        for row in mat_cps:
            cp_dig = str(row[0])
            exp_cp = replayed_checkpoints.get(cp_dig)
            obs_cp = (str(row[1]), str(row[2]), str(row[3]), str(row[4]), str(row[5]), str(row[6]))
            if exp_cp != obs_cp:
                raise PermissionError(
                    f"w6_store_integrity_tamper_detected: materialized checkpoint {cp_dig!r} diverges from event replay"
                )

        if project_id is not None:
            proj_ev_cnt = sum(1 for r in ev_rows if str(r[2]) == project_id)
            proj_ep_cnt = sum(1 for v in replayed_episodes.values() if v[0] == project_id)
            proj_pr_cnt = sum(1 for v in replayed_predictions.values() if v[2] == project_id)
            proj_nd_cnt = sum(1 for k in replayed_nodes if k[0] == project_id)
            proj_ed_cnt = sum(1 for v in replayed_edges.values() if v[0] == project_id)
            proj_cp_cnt = sum(1 for v in replayed_checkpoints.values() if v[1] == project_id)
        else:
            proj_ev_cnt = len(ev_rows)
            proj_ep_cnt = len(replayed_episodes)
            proj_pr_cnt = len(replayed_predictions)
            proj_nd_cnt = len(replayed_nodes)
            proj_ed_cnt = len(replayed_edges)
            proj_cp_cnt = len(replayed_checkpoints)

        return W6IntegrityReport(
            ok=True,
            project_id=project_id,
            events_verified=proj_ev_cnt,
            episodes_verified=proj_ep_cnt,
            edges_verified=proj_ed_cnt,
            chain_tip_hash=expected_prev,
            predictions_verified=proj_pr_cnt,
            nodes_verified=proj_nd_cnt,
            checkpoints_verified=proj_cp_cnt,
            full_store_rollback_protected=False,
            external_anti_rollback=False,
            trust_tier="ci_same_host_supervisor",
        )

    def verify_integrity(self, *, project_id: str | None = None) -> W6IntegrityReport:
        """Verify full hash-chain AND replay all events against ALL 5 materialized tables.

        Detects direct SQLite tampering on episodes, predictions, nodes, edges, or checkpoints even when triggers are dropped.
        Honestly declares `full_store_rollback_protected=False` and `external_anti_rollback=False`.
        """
        conn = self._connect_verified()
        try:
            return self._verify_integrity_on_conn(conn, project_id=project_id)
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# 4. CognitiveEpisodeManager — Full FSM, Recovery & Checkpoint Export (W6-03, W6-04, W6-06)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class W6RecoveryResult:
    """Result of deterministic episode recovery after interruption/crash."""

    episode_id: str
    project_id: str
    recovered_to_state: str
    chain_tip_hash: str
    episode: Mapping[str, Any]
    full_store_rollback_protected: bool = False
    external_anti_rollback: bool = False
    trust_tier: str = "ci_same_host_supervisor"


def verify_cognitive_episode(
    episode: Mapping[str, Any],
    *,
    trust_bundle: W6TrustBundle,
    now_iso: str,
) -> dict[str, Any]:
    """Verify Draft 2020-12 schema, canonical `episode_digest`, and pinned Ed25519 signature of `CognitiveEpisode v1`."""
    doc = validate_w6_contract(episode, schema_key="factory.w6.cognitive-episode")
    signed_core = {k: v for k, v in doc.items() if k != "episode_digest"}
    expected_digest = jcs_sha256(signed_core)
    if doc["episode_digest"] != expected_digest:
        raise PermissionError("w6_episode_digest_mismatch: CognitiveEpisode digest does not match content")
    unsigned_ep = {
        k: v
        for k, v in doc.items()
        if k not in ("episode_author_id", "episode_author_key_id", "signature_algorithm", "signature", "episode_digest")
    }
    trust_bundle.verify_role_signature(
        domain=DOMAIN_W6_COGNITIVE_EPISODE_V1,
        payload=unsigned_ep,
        role="episode_author",
        agent_id=str(doc["episode_author_id"]),
        key_id=str(doc["episode_author_key_id"]),
        signature_hex=str(doc["signature"]),
        now_iso=now_iso,
    )
    return doc


def verify_outcome_provenance(
    provenance: Mapping[str, Any],
    *,
    episode: Mapping[str, Any],
    trust_bundle: W6TrustBundle,
    now_iso: str,
) -> dict[str, Any]:
    """Verify Ed25519 signature, digest commitment inside signed `CognitiveEpisode v1`, and exact field bindings."""
    if not isinstance(provenance, Mapping):
        raise PermissionError("w6_outcome_provenance_invalid: provenance must be a JSON object")
    prov = _unfreeze_for_json(provenance)
    expected_prov_digest = episode.get("outcome_provenance_digest")
    if not isinstance(expected_prov_digest, str) or not _SHA256_LOWER_RE.fullmatch(expected_prov_digest):
        raise PermissionError("w6_outcome_provenance_unbound: signed CognitiveEpisode lacks outcome_provenance_digest")
    if jcs_sha256(prov) != expected_prov_digest:
        raise PermissionError(
            "w6_outcome_provenance_digest_mismatch: provenance_json does not match signed CognitiveEpisode.outcome_provenance_digest"
        )
    if (
        prov.get("contract") != "factory.w6.outcome-provenance"
        or prov.get("contract_version") != 1
        or prov.get("signature_algorithm") != "Ed25519"
    ):
        raise PermissionError("w6_outcome_provenance_invalid_contract")

    author_id = validate_canonical_agent_id(prov.get("author_id"), "outcome_provenance.author_id", forbid_placeholders=True)
    author_kid = _validate_lower_hex(prov.get("author_key_id"), _SHA256_LOWER_RE, "outcome_provenance.author_key_id")
    sig_hex = _validate_lower_hex(prov.get("signature"), _ED25519_SIG_LOWER_RE, "outcome_provenance.signature")
    if author_id != str(episode.get("episode_author_id")) or author_kid != str(episode.get("episode_author_key_id")):
        raise PermissionError("w6_outcome_provenance_author_mismatch: provenance author/key != episode author/key")

    unsigned_prov = {k: v for k, v in prov.items() if k != "signature"}
    trust_bundle.verify_role_signature(
        domain=DOMAIN_W6_OUTCOME_PROVENANCE_V1,
        payload=unsigned_prov,
        role="episode_author",
        agent_id=author_id,
        key_id=author_kid,
        signature_hex=sig_hex,
        now_iso=now_iso,
    )

    # Cross-check every cryptographically bound episode/W5 identifier against the Ed25519-signed CognitiveEpisode
    if (
        prov.get("episode_id") != episode.get("episode_id")
        or prov.get("project_id") != episode.get("project_id")
        or prov.get("experiment_spec_digest") != episode.get("experiment_spec_digest")
        or prov.get("execution_receipt_digest") != episode.get("execution_receipt_digest")
        or prov.get("decision_envelope_digest") != episode.get("verification_decision_digest")
        or prov.get("attestation_jcs_sha256") != episode.get("verification_attestation_digest")
    ):
        raise PermissionError(
            "w6_outcome_provenance_episode_binding_mismatch: provenance fields diverge from signed CognitiveEpisode"
        )
    _validate_nonempty_trimmed(prov.get("execution_id"), "outcome_provenance.execution_id")
    _validate_lower_hex(prov.get("output_digest"), _SHA256_LOWER_RE, "outcome_provenance.output_digest")
    _validate_lower_hex(prov.get("execution_receipt_digest"), _SHA256_LOWER_RE, "outcome_provenance.execution_receipt_digest")
    fps = prov.get("source_origin_fingerprints")
    if not isinstance(fps, list) or not all(isinstance(x, str) and x.strip() for x in fps):
        raise PermissionError("w6_outcome_provenance_invalid: source_origin_fingerprints must be list of strings")
    return prov


class CognitiveEpisodeManager:
    """Manages signed `CognitiveEpisode v1` FSM transitions, pre-registration, and crash recovery.

    Uses frozen W5 `VerificationDecisionVerifier` for full cryptographic verification of
    `VerificationDecisionEnvelope v1` + `VerificationAttestation v1` + S3 Receipt DAG + CriticReview,
    and executes every FSM read-validate-write inside a single atomic `BEGIN IMMEDIATE` transaction.
    """

    def __init__(
        self,
        *,
        store: W6ExperienceStore,
        w6_trust_bundle: W6TrustBundle,
        s5_trust_bundle: W5S5TrustBundle,
        pinned_s4_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
        verification_gate_policy: VerificationGatePolicy,
        expected_critic_policy_digest: str,
        expected_critic_code_revision: str,
        expected_evaluator_config_digest: str,
        allowed_projects: frozenset[str],
        episode_author_id: str,
        episode_author_private_key_seed_hex: str,
        clock: Callable[[], str] | None = None,
        min_bundle_epoch: int = 1,
        min_revocation_seq: int = 1,
        require_production_crypto: bool = False,
    ) -> None:
        if not allowed_projects:
            raise ValueError("allowed_projects must be non-empty")
        if s5_trust_bundle.bundle_digest != w6_trust_bundle.s5_trust_bundle_digest:
            raise PermissionError("w6_manager_s5_trust_bundle_digest_mismatch")
        if not isinstance(verification_gate_policy, VerificationGatePolicy):
            raise TypeError("verification_gate_policy must be a VerificationGatePolicy")
        self._store = store
        self._w6_tb = w6_trust_bundle
        self._s5_tb = s5_trust_bundle
        self._pinned_s4_roots = _freeze_root_key_map(pinned_s4_trust_root_pubkeys, "pinned_s4_trust_root_pubkeys")
        self._gate_policy = verification_gate_policy
        self._expected_critic_policy_digest = _validate_lower_hex(
            expected_critic_policy_digest, _SHA256_LOWER_RE, "expected_critic_policy_digest"
        )
        self._expected_critic_code_revision = _validate_lower_hex(
            expected_critic_code_revision, _GIT_SHA40_LOWER_RE, "expected_critic_code_revision"
        )
        self._expected_evaluator_config_digest = _validate_lower_hex(
            expected_evaluator_config_digest, _SHA256_LOWER_RE, "expected_evaluator_config_digest"
        )
        self._min_bundle_epoch = _validate_positive_int(min_bundle_epoch, "min_bundle_epoch")
        self._min_revocation_seq = _validate_positive_int(min_revocation_seq, "min_revocation_seq")
        self._require_production_crypto = bool(require_production_crypto)
        self._allowed_projects = frozenset(allowed_projects)
        self._author_id = validate_canonical_agent_id(episode_author_id, "episode_author_id", forbid_placeholders=True)
        self._author_priv = episode_author_private_key_seed_hex
        self._author_pub = _pubkey_hex_from_seed_hex(episode_author_private_key_seed_hex)
        self._author_kid = derive_key_id(self._author_pub)
        self._clock = clock or _utc_now_iso

    def _now(self) -> str:
        ts = self._clock()
        _parse_iso_utc(ts, "clock_now")
        return ts

    def _check_project(self, project_id: str) -> str:
        proj = _validate_nonempty_trimmed(project_id, "project_id")
        if proj not in self._allowed_projects:
            raise PermissionError(f"w6_project_isolation_violation: project {proj!r} not in allowed_projects")
        return proj

    def _make_s4_verifier(self, *, now_iso: str) -> VerificationDecisionVerifier:
        return VerificationDecisionVerifier(
            trust_bundle=self._s5_tb.s4_trust_bundle,
            pinned_trust_root_pubkeys=self._pinned_s4_roots,
            policy=self._gate_policy,
            expected_critic_policy_digest=self._expected_critic_policy_digest,
            expected_critic_code_revision=self._expected_critic_code_revision,
            expected_evaluator_config_digest=self._expected_evaluator_config_digest,
            clock=lambda: now_iso,
            min_bundle_epoch=self._min_bundle_epoch,
            min_revocation_seq=self._min_revocation_seq,
            require_production_crypto=self._require_production_crypto,
        )

    def _sign_episode_doc(self, unsigned_ep: dict[str, Any], *, now_iso: str) -> dict[str, Any]:
        self._w6_tb.resolve_active_pubkey(
            role="episode_author", agent_id=self._author_id, key_id=self._author_kid, now_iso=now_iso
        )
        sig = _w6_sign_obj(DOMAIN_W6_COGNITIVE_EPISODE_V1, unsigned_ep, self._author_priv)
        signed_core = {
            **unsigned_ep,
            "episode_author_id": self._author_id,
            "episode_author_key_id": self._author_kid,
            "signature_algorithm": "Ed25519",
            "signature": sig,
        }
        ep_digest = jcs_sha256(signed_core)
        full = {**signed_core, "episode_digest": ep_digest}
        return validate_w6_contract(full, schema_key="factory.w6.cognitive-episode")

    def _build_episode_plan(
        self,
        *,
        episode: dict[str, Any],
        transition_id: str,
        last_nonterminal_state: str,
        now_iso: str,
        outcome_provenance: Mapping[str, Any] | None = None,
        preserve_provenance_json: str | None = None,
        extra_payload: Mapping[str, Any] | None = None,
        extra_sql_fn: Callable[[sqlite3.Connection], None] | None = None,
        result: Any = None,
    ) -> _AtomicEventPlan:
        ep_id = episode["episode_id"]
        proj = episode["project_id"]
        ep_json = json.dumps(episode, sort_keys=True, separators=(",", ":"), allow_nan=False)
        ev_payload: dict[str, Any] = {
            "episode": episode,
            "last_nonterminal_state": last_nonterminal_state,
        }
        if outcome_provenance is not None:
            prov_plain = _unfreeze_for_json(outcome_provenance)
            ev_payload["outcome_provenance"] = prov_plain
            prov_json: str | None = json.dumps(prov_plain, sort_keys=True, separators=(",", ":"), allow_nan=False)
        else:
            prov_json = preserve_provenance_json
        if extra_payload:
            ev_payload.update(extra_payload)
        p_dig = jcs_sha256(ev_payload)
        idem_key = hashlib.sha256(f"{proj}|{ep_id}|{transition_id}|{p_dig}".encode("utf-8")).hexdigest()
        ev_id = f"WEV-{idem_key[:16].upper()}"

        def _apply(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO w6_episodes (
                    episode_id, project_id, state, epistemic_class, outcome_status,
                    failure_category, last_nonterminal_state, provenance_json,
                    episode_digest, episode_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(episode_id) DO UPDATE SET
                    state = excluded.state,
                    epistemic_class = excluded.epistemic_class,
                    outcome_status = excluded.outcome_status,
                    failure_category = excluded.failure_category,
                    last_nonterminal_state = excluded.last_nonterminal_state,
                    provenance_json = excluded.provenance_json,
                    episode_digest = excluded.episode_digest,
                    episode_json = excluded.episode_json,
                    updated_at = excluded.updated_at
                """,
                (
                    ep_id,
                    proj,
                    episode["state"],
                    episode["epistemic_class"],
                    episode["outcome_status"],
                    episode["failure_category"],
                    last_nonterminal_state,
                    prov_json,
                    episode["episode_digest"],
                    ep_json,
                    now_iso,
                ),
            )
            if extra_sql_fn is not None:
                extra_sql_fn(conn)

        return _AtomicEventPlan(
            event_id=ev_id,
            project_id=proj,
            episode_id=ep_id,
            transition_id=transition_id,
            idempotency_key=idem_key,
            actor_id=self._author_id,
            actor_role="episode_author",
            occurred_at=now_iso,
            payload=ev_payload,
            apply_fn=_apply,
            result=episode if result is None else result,
        )

    def _require_episode_in_tx(
        self, conn: sqlite3.Connection, *, project_id: str, episode_id: str
    ) -> tuple[dict[str, Any], str, dict[str, Any] | None, str | None]:
        row = conn.execute(
            "SELECT project_id, episode_json, last_nonterminal_state, provenance_json FROM w6_episodes WHERE episode_id = ?",
            (episode_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"w6_episode_not_found: {episode_id!r}")
        if str(row[0]) != project_id:
            raise PermissionError(
                f"w6_project_isolation_violation: episode {episode_id!r} belongs to project {row[0]!r}, not {project_id!r}"
            )
        now_iso = self._now()
        ep_obj = verify_cognitive_episode(json.loads(str(row[1])), trust_bundle=self._w6_tb, now_iso=now_iso)
        prov_raw = str(row[3]) if row[3] is not None else None
        prov_obj = json.loads(prov_raw) if prov_raw is not None else None
        if ep_obj.get("outcome_provenance_digest") is not None:
            if prov_obj is None:
                raise PermissionError("w6_outcome_provenance_missing: episode commits outcome_provenance_digest but provenance_json is NULL")
            prov_obj = verify_outcome_provenance(prov_obj, episode=ep_obj, trust_bundle=self._w6_tb, now_iso=now_iso)
        elif prov_obj is not None:
            raise PermissionError("w6_outcome_provenance_unexpected: provenance_json present without signed outcome_provenance_digest")
        return ep_obj, str(row[2]), prov_obj, prov_raw

    def _prepare_next_unsigned(self, current: dict[str, Any], **updates: Any) -> dict[str, Any]:
        unsigned = {
            k: current[k]
            for k in current
            if k not in ("episode_author_id", "episode_author_key_id", "signature_algorithm", "signature", "episode_digest")
        }
        unsigned.update(updates)
        return unsigned

    def open_episode(
        self,
        *,
        episode_id: str,
        project_id: str,
        research_task: Mapping[str, Any],
        hypothesis_set: Mapping[str, Any],
        domains: tuple[str, ...] | list[str],
        constraints: tuple[str, ...] | list[str],
        tool_id: str,
        tool_version: str,
        feature_schema_signature: str,
        recovery_checkpoint_ref: str | None = None,
        fra182_reentry_authorization_digest: str | None = None,
        fra182_witness_evidence_digest: str | None = None,
        common_identity_schema_version: str | None = None,
    ) -> dict[str, Any]:
        proj = self._check_project(project_id)
        eid = _validate_w6_id(episode_id, "episode_id")
        if str(research_task.get("project_id")) != proj or str(hypothesis_set.get("project_id")) != proj:
            raise PermissionError("w6_project_isolation_violation: W5 task/hypotheses project_id mismatch")
        doms = sorted(set(str(d) for d in domains))
        if not doms or not set(doms).issubset(VALID_W6_DOMAINS):
            raise ValueError(f"invalid context_profile.domains: {doms!r}")

        task_dig = jcs_sha256(_unfreeze_for_json(research_task))
        hset_dig = jcs_sha256(_unfreeze_for_json(hypothesis_set))
        tid_val = _validate_nonempty_trimmed(tool_id, "tool_id")
        tver_val = _validate_nonempty_trimmed(tool_version, "tool_version")
        fsig_val = _validate_lower_hex(feature_schema_signature, _SHA256_LOWER_RE, "feature_schema_signature")
        rcp_ref = _validate_optional_sha256(recovery_checkpoint_ref, "recovery_checkpoint_ref")
        reentry_dig = _validate_optional_sha256(fra182_reentry_authorization_digest, "fra182_reentry_authorization_digest")
        witness_dig = _validate_optional_sha256(fra182_witness_evidence_digest, "fra182_witness_evidence_digest")
        cis_ver = _validate_optional_semver(common_identity_schema_version, "common_identity_schema_version")

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            existing = conn.execute("SELECT 1 FROM w6_episodes WHERE episode_id = ?", (eid,)).fetchone()
            if existing is not None:
                raise PermissionError(f"w6_episode_already_exists: {eid!r}")
            now_iso = self._now()
            unsigned = {
                "contract": "factory.w6.cognitive-episode",
                "contract_version": 1,
                "episode_id": eid,
                "project_id": proj,
                "state": "OPEN",
                "epistemic_class": "hypothesis",
                "context_profile": {
                    "domains": doms,
                    "constraints": [str(c) for c in constraints],
                    "tool_id": tid_val,
                    "tool_version": tver_val,
                    "feature_schema_signature": fsig_val,
                },
                "research_task_digest": task_dig,
                "hypothesis_set_digest": hset_dig,
                "retrieval_digest": None,
                "experiment_spec_digest": None,
                "signed_prediction_digest": None,
                "execution_authorization_digest": None,
                "execution_telemetry_digest": None,
                "execution_receipt_digest": None,
                "critic_report_digest": None,
                "verification_decision_digest": None,
                "verification_attestation_digest": None,
                "outcome_provenance_digest": None,
                "outcome_status": "PENDING",
                "failure_category": None,
                "error_code": None,
                "recovery_checkpoint_ref": rcp_ref,
                "fra182_reentry_authorization_digest": reentry_dig,
                "fra182_witness_evidence_digest": witness_dig,
                "common_identity_schema_version": cis_ver,
                "created_at": now_iso,
                "updated_at": now_iso,
            }
            ep = self._sign_episode_doc(unsigned, now_iso=now_iso)
            return self._build_episode_plan(
                episode=ep,
                transition_id="E00_OPEN_EPISODE",
                last_nonterminal_state="OPEN",
                now_iso=now_iso,
            )

        _, _, ep_out = self._store.run_atomic_event_tx(_prepare)
        return ep_out

    def record_context_retrieved(self, *, project_id: str, episode_id: str, retrieval_digest: str) -> dict[str, Any]:
        proj = self._check_project(project_id)
        rdig = _validate_lower_hex(retrieval_digest, _SHA256_LOWER_RE, "retrieval_digest")

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            cur, _, _, prov_raw = self._require_episode_in_tx(conn, project_id=proj, episode_id=episode_id)
            tr_id = _ALLOWED_STANDARD_TRANSITIONS.get((cur["state"], "CONTEXT_RETRIEVED"))
            if tr_id is None:
                raise PermissionError(f"w6_forbidden_episode_transition: {cur['state']} -> CONTEXT_RETRIEVED")
            now_iso = self._now()
            ep = self._sign_episode_doc(
                self._prepare_next_unsigned(cur, state="CONTEXT_RETRIEVED", retrieval_digest=rdig, updated_at=now_iso),
                now_iso=now_iso,
            )
            return self._build_episode_plan(
                episode=ep,
                transition_id=tr_id,
                last_nonterminal_state="CONTEXT_RETRIEVED",
                now_iso=now_iso,
                preserve_provenance_json=prov_raw,
            )

        _, _, ep_out = self._store.run_atomic_event_tx(_prepare)
        return ep_out

    def preregister_prediction(
        self,
        *,
        project_id: str,
        episode_id: str,
        prediction: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Commit an Ed25519-signed `PreRegisteredPrediction v1` strictly BEFORE `EXPERIMENT_BOUND`."""
        proj = self._check_project(project_id)

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            cur, _, _, prov_raw = self._require_episode_in_tx(conn, project_id=proj, episode_id=episode_id)
            tr_id = _ALLOWED_STANDARD_TRANSITIONS.get((cur["state"], "PREDICTION_PREREGISTERED"))
            if tr_id is None:
                raise PermissionError(
                    f"w6_forbidden_episode_transition: {cur['state']} -> PREDICTION_PREREGISTERED (post-hoc prediction forbidden)"
                )
            now_iso = self._now()
            verified_pred = verify_preregistered_prediction(prediction, trust_bundle=self._w6_tb, now_iso=now_iso)
            if verified_pred["project_id"] != cur["project_id"] or verified_pred["episode_id"] != cur["episode_id"]:
                raise PermissionError("w6_preregistration_episode_or_project_mismatch")

            ep = self._sign_episode_doc(
                self._prepare_next_unsigned(
                    cur,
                    state="PREDICTION_PREREGISTERED",
                    signed_prediction_digest=verified_pred["signed_prediction_digest"],
                    updated_at=now_iso,
                ),
                now_iso=now_iso,
            )
            pred_json = json.dumps(verified_pred, sort_keys=True, separators=(",", ":"), allow_nan=False)

            def _insert_pred(c: sqlite3.Connection) -> None:
                c.execute(
                    """
                    INSERT INTO w6_predictions (
                        signed_prediction_digest, prediction_id, episode_id, project_id,
                        prediction_kind, committed_at, prediction_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        verified_pred["signed_prediction_digest"],
                        verified_pred["prediction_id"],
                        verified_pred["episode_id"],
                        verified_pred["project_id"],
                        verified_pred["prediction_kind"],
                        verified_pred["committed_at"],
                        pred_json,
                    ),
                )

            return self._build_episode_plan(
                episode=ep,
                transition_id=tr_id,
                last_nonterminal_state="PREDICTION_PREREGISTERED",
                now_iso=now_iso,
                preserve_provenance_json=prov_raw,
                extra_payload={
                    "signed_prediction_digest": verified_pred["signed_prediction_digest"],
                    "prediction": verified_pred,
                },
                extra_sql_fn=_insert_pred,
            )

        _, _, ep_out = self._store.run_atomic_event_tx(_prepare)
        return ep_out

    def bind_experiment(
        self,
        *,
        project_id: str,
        episode_id: str,
        experiment_spec: Mapping[str, Any],
        execution_authorization: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Bind `ExperimentSpec` (verifying exact `signed_prediction_digest` token in `protocol.steps`) & optional auth."""
        proj = self._check_project(project_id)
        from .w5_execution_auth import _load_w5_contract_validator

        spec_plain = _unfreeze_for_json(experiment_spec)
        if str(spec_plain.get("project_id")) != proj:
            raise PermissionError("w6_project_isolation_violation: ExperimentSpec project_id mismatch")
        token_digest = extract_preregistered_prediction_digest_from_spec(spec_plain)
        spec_digest = _load_w5_contract_validator().require_valid_w5_contract(spec_plain)
        auth_digest: str | None = None
        if execution_authorization is not None:
            auth_plain = _unfreeze_for_json(execution_authorization)
            if auth_plain.get("experiment_spec_digest") != spec_digest:
                raise PermissionError("w6_preregistration_binding_invalid: authorization does not bind ExperimentSpec")
            auth_digest = jcs_sha256(auth_plain)

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            cur, _, _, prov_raw = self._require_episode_in_tx(conn, project_id=proj, episode_id=episode_id)
            tr_id = _ALLOWED_STANDARD_TRANSITIONS.get((cur["state"], "EXPERIMENT_BOUND"))
            if tr_id is None:
                raise PermissionError(f"w6_forbidden_episode_transition: {cur['state']} -> EXPERIMENT_BOUND")
            if token_digest != cur["signed_prediction_digest"]:
                raise PermissionError(
                    "w6_preregistration_binding_invalid: ExperimentSpec.protocol.steps token != episode signed_prediction_digest"
                )
            now_iso = self._now()
            ep = self._sign_episode_doc(
                self._prepare_next_unsigned(
                    cur,
                    state="EXPERIMENT_BOUND",
                    experiment_spec_digest=spec_digest,
                    execution_authorization_digest=auth_digest,
                    updated_at=now_iso,
                ),
                now_iso=now_iso,
            )
            return self._build_episode_plan(
                episode=ep,
                transition_id=tr_id,
                last_nonterminal_state="EXPERIMENT_BOUND",
                now_iso=now_iso,
                preserve_provenance_json=prov_raw,
            )

        _, _, ep_out = self._store.run_atomic_event_tx(_prepare)
        return ep_out

    def record_outcome(
        self,
        *,
        project_id: str,
        episode_id: str,
        research_task: Mapping[str, Any],
        hypothesis_set: Mapping[str, Any],
        evidence_bundle: Mapping[str, Any],
        experiment_spec: Mapping[str, Any],
        manifest: Mapping[str, Any],
        execution_authorization: Mapping[str, Any],
        telemetry_envelope: Mapping[str, Any],
        execution_receipt: Mapping[str, Any],
        raw_provenance_receipt: str,
        source_actor_provenance: Mapping[str, Any],
        recording_provenance: Mapping[str, Any],
        critic_report: Mapping[str, Any] | None,
        critic_review_envelope: Mapping[str, Any] | None,
        verification_decision_envelope: Mapping[str, Any],
        verification_attestation: Mapping[str, Any] | None,
        expected_input_digest: str,
        expected_output_digest: str,
        input_artifacts: Mapping[str, bytes] | None = None,
        output_artifacts: Mapping[str, bytes] | None = None,
        expected_prebound_critic_id: str | None = None,
        extra_upstream_participant_ids: tuple[str, ...] | list[str] | frozenset[str] = (),
        task_evidence_v2_context: Any = None,
    ) -> dict[str, Any]:
        """Independently verify full W6-I04 pre-registration AND full W5 `VerificationDecisionVerifier.verify()`.

        Promotes episode to `epistemic_class="verified_execution_evidence"` / `outcome_status="VERIFIED_POSITIVE"`
        STRICTLY when frozen W5 `VerificationDecisionVerifier.verify()` confirms a cryptographically valid
        `VERIFIED_PROPOSAL` with signed `VerificationAttestation v1 (verdict="VERIFIED")`, matching
        `attestation_jcs_sha256`, matching `subject_digest`/`evidence_digest`, verified S3 Receipt DAG,
        verified CriticReview, verified role disjointness, and exact episode/project/experiment/execution bindings.
        """
        proj = self._check_project(project_id)
        from .w5_execution_auth import _load_w5_contract_validator

        w5_val = _load_w5_contract_validator()
        task_plain = _unfreeze_for_json(research_task)
        hset_plain = _unfreeze_for_json(hypothesis_set)
        bundle_plain = _unfreeze_for_json(evidence_bundle)
        spec_plain = _unfreeze_for_json(experiment_spec)
        auth_plain = _unfreeze_for_json(execution_authorization)
        tel_plain = _unfreeze_for_json(telemetry_envelope)
        rec_plain = _unfreeze_for_json(execution_receipt)

        task_dig = jcs_sha256(task_plain)
        hset_dig = jcs_sha256(hset_plain)
        spec_dig = w5_val.require_valid_w5_contract(spec_plain)
        auth_dig = jcs_sha256(auth_plain)
        tel_dig = jcs_sha256(tel_plain)
        rec_dig = w5_val.require_valid_w5_contract(rec_plain)

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            cur, _, _, _ = self._require_episode_in_tx(conn, project_id=proj, episode_id=episode_id)
            tr_id = _ALLOWED_STANDARD_TRANSITIONS.get((cur["state"], "OUTCOME_RECORDED"))
            if tr_id is None:
                raise PermissionError(f"w6_forbidden_episode_transition: {cur['state']} -> OUTCOME_RECORDED")

            # Enforce exact binding to the episode's pre-committed task, hypotheses, spec, and optional auth
            if task_dig != cur["research_task_digest"] or hset_dig != cur["hypothesis_set_digest"]:
                raise PermissionError("w6_outcome_binding_mismatch: research_task or hypothesis_set does not match episode")
            if spec_dig != cur["experiment_spec_digest"]:
                raise PermissionError("w6_preregistration_binding_invalid: ExperimentSpec digest mismatch with bound episode")
            if cur["execution_authorization_digest"] is not None and auth_dig != cur["execution_authorization_digest"]:
                raise PermissionError("w6_outcome_binding_mismatch: execution_authorization does not match bound episode")

            pred_row = conn.execute(
                "SELECT project_id, prediction_json FROM w6_predictions WHERE signed_prediction_digest = ?",
                (str(cur["signed_prediction_digest"]),),
            ).fetchone()
            if pred_row is None or str(pred_row[0]) != proj:
                raise PermissionError("w6_preregistration_binding_invalid: pre-registered prediction missing from store")
            stored_pred = json.loads(str(pred_row[1]))

            now_iso = self._now()

            # 1. Verify W6-I04 anti-backdating cryptographic pre-registration binding
            verify_preregistration_before_execution(
                prediction=stored_pred,
                experiment_spec=spec_plain,
                execution_authorization=auth_plain,
                telemetry_envelope=tel_plain,
                execution_receipt=rec_plain,
                w6_trust_bundle=self._w6_tb,
                s5_trust_bundle=self._s5_tb,
                now_iso=now_iso,
            )

            # 2. Run REAL frozen W5 VerificationDecisionVerifier.verify() — zero custom weakened shortcuts!
            s4_verifier = self._make_s4_verifier(now_iso=now_iso)
            verified_s4: VerifiedVerificationDecisionResult = s4_verifier.verify(
                decision_envelope=verification_decision_envelope,
                verification_attestation=verification_attestation,
                research_task=task_plain,
                hypothesis_set=hset_plain,
                evidence_bundle=bundle_plain,
                experiment_spec=spec_plain,
                manifest=manifest,
                execution_receipt=rec_plain,
                raw_provenance_receipt=raw_provenance_receipt,
                telemetry_envelope=tel_plain,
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

            # 3. Verify exact scope binding of verified W5 decision to THIS episode's project/task/hypothesis/experiment/execution
            if (
                verified_s4.project_id != proj
                or verified_s4.research_task_id != str(task_plain.get("task_id", ""))
                or verified_s4.hypothesis_id != str(bundle_plain.get("hypothesis_id", ""))
                or verified_s4.experiment_id != str(spec_plain.get("experiment_id", ""))
                or verified_s4.execution_id != str(rec_plain.get("execution_id", ""))
            ):
                raise PermissionError(
                    "w6_outcome_binding_mismatch: verified W5 decision scope does not match episode experiment/execution"
                )

            crit_dig = jcs_sha256(_unfreeze_for_json(critic_report)) if critic_report is not None else None
            dec_dig = verified_s4.decision_envelope_digest
            att_dig = verified_s4.attestation_jcs_sha256
            att_ev_dig = (
                str(verified_s4.verification_attestation["evidence_digest"])
                if verified_s4.verification_attestation is not None
                else None
            )

            is_verified_positive = (
                verified_s4.decision_kind == "VERIFIED_PROPOSAL"
                and verified_s4.verdict == "VERIFIED"
                and verified_s4.epistemic_outcome == "VERIFIED"
                and verified_s4.critic_recommendation == "APPROVE_FOR_VERIFICATION"
                and verified_s4.verification_attestation is not None
                and att_dig is not None
            )
            ep_class = "verified_execution_evidence" if is_verified_positive else "hypothesis"
            out_status = "VERIFIED_POSITIVE" if is_verified_positive else "PENDING"

            origin_fps = sorted(
                {
                    str(grp["origin_fingerprint"])
                    for grp in bundle_plain.get("independence_groups", ())
                    if isinstance(grp, Mapping)
                    and isinstance(grp.get("origin_fingerprint"), str)
                    and grp["origin_fingerprint"].strip()
                }
            )
            unsigned_provenance = {
                "contract": "factory.w6.outcome-provenance",
                "contract_version": 1,
                "episode_id": cur["episode_id"],
                "project_id": proj,
                "experiment_spec_digest": spec_dig,
                "execution_id": str(rec_plain["execution_id"]),
                "experiment_id": str(spec_plain["experiment_id"]),
                "output_digest": str(rec_plain["output_digest"]),
                "execution_receipt_digest": rec_dig,
                "attestation_id": verified_s4.attestation_id,
                "attestation_jcs_sha256": att_dig,
                "attestation_evidence_digest": att_ev_dig,
                "decision_envelope_digest": dec_dig,
                "s4_decision_kind": verified_s4.decision_kind,
                "s4_verdict": verified_s4.verdict,
                "s4_epistemic_outcome": verified_s4.epistemic_outcome,
                "s4_critic_recommendation": verified_s4.critic_recommendation,
                "source_origin_fingerprints": origin_fps,
                "author_id": self._author_id,
                "author_key_id": self._author_kid,
                "signature_algorithm": "Ed25519",
                "signed_at": now_iso,
            }
            self._w6_tb.resolve_active_pubkey(
                role="episode_author", agent_id=self._author_id, key_id=self._author_kid, now_iso=now_iso
            )
            prov_sig = _w6_sign_obj(DOMAIN_W6_OUTCOME_PROVENANCE_V1, unsigned_provenance, self._author_priv)
            outcome_provenance = {**unsigned_provenance, "signature": prov_sig}
            outcome_provenance_digest = jcs_sha256(outcome_provenance)

            ep = self._sign_episode_doc(
                self._prepare_next_unsigned(
                    cur,
                    state="OUTCOME_RECORDED",
                    epistemic_class=ep_class,
                    outcome_status=out_status,
                    execution_authorization_digest=auth_dig,
                    execution_telemetry_digest=tel_dig,
                    execution_receipt_digest=rec_dig,
                    critic_report_digest=crit_dig,
                    verification_decision_digest=dec_dig,
                    verification_attestation_digest=att_dig,
                    outcome_provenance_digest=outcome_provenance_digest,
                    updated_at=now_iso,
                ),
                now_iso=now_iso,
            )
            return self._build_episode_plan(
                episode=ep,
                transition_id=tr_id,
                last_nonterminal_state="OUTCOME_RECORDED",
                now_iso=now_iso,
                outcome_provenance=outcome_provenance,
            )

        _, _, ep_out = self._store.run_atomic_event_tx(_prepare)
        return ep_out

    def advance_verified_state(self, *, project_id: str, episode_id: str, target_state: str) -> dict[str, Any]:
        """Advance positive episode through CONTRADICTIONS_CHECKED -> LESSON_CANDIDATE_REVIEWED -> CLOSED_ARCHIVED."""
        if target_state not in ("CONTRADICTIONS_CHECKED", "LESSON_CANDIDATE_REVIEWED", "CLOSED_ARCHIVED"):
            raise PermissionError(f"w6_forbidden_episode_transition: unsupported target {target_state!r}")
        proj = self._check_project(project_id)

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            cur, _, _, prov_raw = self._require_episode_in_tx(conn, project_id=proj, episode_id=episode_id)
            tr_id = _ALLOWED_STANDARD_TRANSITIONS.get((cur["state"], target_state))
            if tr_id is None:
                raise PermissionError(f"w6_forbidden_episode_transition: {cur['state']} -> {target_state}")
            if target_state in ("LESSON_CANDIDATE_REVIEWED", "CLOSED_ARCHIVED") and (
                cur["outcome_status"] != "VERIFIED_POSITIVE" or cur["epistemic_class"] != "verified_execution_evidence"
            ):
                raise PermissionError(
                    f"w6_forbidden_episode_transition: {target_state} requires VERIFIED_POSITIVE verified_execution_evidence"
                )
            now_iso = self._now()
            ep = self._sign_episode_doc(
                self._prepare_next_unsigned(cur, state=target_state, updated_at=now_iso),
                now_iso=now_iso,
            )
            last_nt = cur["state"] if target_state in TERMINAL_EPISODE_STATES else target_state
            return self._build_episode_plan(
                episode=ep,
                transition_id=tr_id,
                last_nonterminal_state=last_nt,
                now_iso=now_iso,
                preserve_provenance_json=prov_raw,
            )

        _, _, ep_out = self._store.run_atomic_event_tx(_prepare)
        return ep_out

    def record_scientific_refutation(
        self,
        *,
        project_id: str,
        episode_id: str,
        failure_category: str,
        error_code: str | None = None,
    ) -> dict[str, Any]:
        """Close episode as first-class scientific negative experience (`CLOSED_REFUTED`, E08)."""
        if failure_category not in SCIENTIFIC_REFUTATION_CATEGORIES:
            raise ValueError(f"invalid scientific failure_category: {failure_category!r}")
        proj = self._check_project(project_id)

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            cur, _, prov_obj, prov_raw = self._require_episode_in_tx(conn, project_id=proj, episode_id=episode_id)
            tr_id = _ALLOWED_STANDARD_TRANSITIONS.get((cur["state"], "CLOSED_REFUTED"))
            if tr_id is None:
                raise PermissionError(f"w6_forbidden_episode_transition: {cur['state']} -> CLOSED_REFUTED")
            if (
                cur["execution_receipt_digest"] is None
                or cur["critic_report_digest"] is None
                or cur["verification_attestation_digest"] is None
                or prov_obj is None
                or prov_obj.get("s4_decision_kind") != "NON_VERIFICATION_AUDIT"
                or prov_obj.get("s4_verdict") != "REJECTED"
                or cur["outcome_status"] == "VERIFIED_POSITIVE"
            ):
                raise PermissionError(
                    "w6_refutation_requires_verified_non_verification_audit: CLOSED_REFUTED requires verified "
                    "W5 NON_VERIFICATION_AUDIT (verdict='REJECTED') with signed VerificationAttestation v1"
                )
            now_iso = self._now()
            ep = self._sign_episode_doc(
                self._prepare_next_unsigned(
                    cur,
                    state="CLOSED_REFUTED",
                    epistemic_class="negative_experience",
                    outcome_status="SCIENTIFIC_REFUTED",
                    failure_category=failure_category,
                    error_code=error_code,
                    updated_at=now_iso,
                ),
                now_iso=now_iso,
            )
            return self._build_episode_plan(
                episode=ep,
                transition_id=tr_id,
                last_nonterminal_state=cur["state"],
                now_iso=now_iso,
                preserve_provenance_json=prov_raw,
            )

        _, _, ep_out = self._store.run_atomic_event_tx(_prepare)
        return ep_out

    def record_epistemic_abstention(
        self,
        *,
        project_id: str,
        episode_id: str,
        failure_category: str,
        error_code: str | None = None,
    ) -> dict[str, Any]:
        """Close episode as honest epistemic abstention (`CLOSED_ABSTAINED`, E09)."""
        if failure_category not in EPISTEMIC_ABSTENTION_CATEGORIES:
            raise ValueError(f"invalid abstention failure_category: {failure_category!r}")
        proj = self._check_project(project_id)

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            cur, _, _, prov_raw = self._require_episode_in_tx(conn, project_id=proj, episode_id=episode_id)
            tr_id = _ALLOWED_STANDARD_TRANSITIONS.get((cur["state"], "CLOSED_ABSTAINED"))
            if tr_id is None:
                raise PermissionError(f"w6_forbidden_episode_transition: {cur['state']} -> CLOSED_ABSTAINED")
            now_iso = self._now()
            ep = self._sign_episode_doc(
                self._prepare_next_unsigned(
                    cur,
                    state="CLOSED_ABSTAINED",
                    epistemic_class="negative_experience",
                    outcome_status="EPISTEMIC_ABSTAINED",
                    failure_category=failure_category,
                    error_code=error_code,
                    updated_at=now_iso,
                ),
                now_iso=now_iso,
            )
            return self._build_episode_plan(
                episode=ep,
                transition_id=tr_id,
                last_nonterminal_state=cur["state"],
                now_iso=now_iso,
                preserve_provenance_json=prov_raw,
            )

        _, _, ep_out = self._store.run_atomic_event_tx(_prepare)
        return ep_out

    def record_operational_failure(
        self,
        *,
        project_id: str,
        episode_id: str,
        failure_category: str,
        error_code: str,
        telemetry_envelope: Mapping[str, Any] | None = None,
        execution_receipt: Mapping[str, Any] | None = None,
        verification_decision_envelope: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Close episode as segregated operational failure (`CLOSED_OPERATIONAL_FAILURE`, E10)."""
        proj = self._check_project(project_id)
        err = _validate_nonempty_trimmed(error_code, "error_code")

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            cur, _, prov_obj, prov_raw = self._require_episode_in_tx(conn, project_id=proj, episode_id=episode_id)
            src_state = cur["state"]
            allowed_cats = _OPERATIONAL_ALLOWED_BY_SOURCE_STATE.get(src_state)
            if allowed_cats is None or failure_category not in allowed_cats:
                raise PermissionError(
                    f"w6_forbidden_episode_transition: operational failure {failure_category!r} not allowed from {src_state!r}"
                )

            tel_dig = cur["execution_telemetry_digest"]
            rec_dig = cur["execution_receipt_digest"]
            dec_dig = cur["verification_decision_digest"]
            now_iso = self._now()

            if src_state == "CONTEXT_RETRIEVED" and cur["retrieval_digest"] is None:
                raise PermissionError("w6_operational_failure_missing_retrieval_digest")
            if src_state == "PREDICTION_PREREGISTERED" and cur["signed_prediction_digest"] is None:
                raise PermissionError("w6_operational_failure_missing_signed_prediction_digest")
            if src_state == "EXPERIMENT_BOUND":
                if cur["experiment_spec_digest"] is None:
                    raise PermissionError("w6_operational_failure_missing_experiment_spec_digest")
                if failure_category != "AUTH_PRECHECK_FAILURE":
                    if telemetry_envelope is None:
                        raise PermissionError("w6_operational_failure_requires_telemetry_envelope_v2")
                    from .w5_execution_auth import TELEMETRY_DOMAIN_TAG

                    tel_plain = _unfreeze_for_json(telemetry_envelope)
                    if (
                        tel_plain.get("contract") != "factory.w5.execution-telemetry-envelope"
                        or tel_plain.get("contract_version") != 2
                        or tel_plain.get("execution_succeeded") is not False
                        or tel_plain.get("experiment_spec_digest") != cur["experiment_spec_digest"]
                    ):
                        raise PermissionError(
                            "w6_operational_failure_invalid_telemetry: requires ExecutionTelemetryEnvelope v2 with execution_succeeded=False bound to experiment_spec_digest"
                        )
                    s3_tb = self._s5_tb.s4_trust_bundle.s3_trust_bundle
                    att_id = str(tel_plain.get("attestor_id", ""))
                    att_kid = str(tel_plain.get("key_id", ""))
                    att_sig = str(tel_plain.get("signature", ""))
                    att_pub = s3_tb.pinned_attestor_pubkeys.get(att_id, {}).get(att_kid)
                    if (
                        not att_pub
                        or att_kid in s3_tb.revoked_key_ids
                        or att_pub in s3_tb.revoked_pubkeys
                    ):
                        raise PermissionError("w6_operational_failure_invalid_telemetry_signature")
                    tel_unsigned = {k: v for k, v in tel_plain.items() if k != "signature"}
                    if not _w6_verify_obj(TELEMETRY_DOMAIN_TAG, tel_unsigned, att_sig, att_pub):
                        raise PermissionError("w6_operational_failure_invalid_telemetry_signature")
                    tel_dig = jcs_sha256(tel_plain)
                    if execution_receipt is not None:
                        rec_dig = jcs_sha256(_unfreeze_for_json(execution_receipt))
            if src_state == "OUTCOME_RECORDED":
                if verification_decision_envelope is None:
                    raise PermissionError("w6_operational_failure_requires_refused_decision_envelope")
                s4_verifier = self._make_s4_verifier(now_iso=now_iso)
                verified_refusal = s4_verifier.verify(
                    decision_envelope=verification_decision_envelope,
                    verification_attestation=None,
                    research_task={},
                    hypothesis_set={},
                    evidence_bundle={},
                    experiment_spec={},
                    manifest={},
                    execution_receipt={},
                    raw_provenance_receipt="",
                    telemetry_envelope={},
                    source_actor_provenance={},
                    recording_provenance={},
                    critic_report=None,
                    critic_review_envelope=None,
                    expected_input_digest="0" * 64,
                    expected_output_digest="0" * 64,
                )
                if (
                    verified_refusal.decision_kind != "OPERATIONAL_VERIFICATION_REFUSAL"
                    or verified_refusal.verdict != "REFUSED"
                ):
                    raise PermissionError("w6_operational_failure_requires_verdict_REFUSED")
                if verified_refusal.project_id != proj:
                    raise PermissionError("w6_operational_failure_refusal_project_mismatch")
                if prov_obj is not None and (
                    verified_refusal.execution_id != prov_obj.get("execution_id")
                    or verified_refusal.experiment_id != prov_obj.get("experiment_id")
                ):
                    raise PermissionError("w6_operational_failure_refusal_scope_mismatch")
                dec_dig = verified_refusal.decision_envelope_digest

            ep = self._sign_episode_doc(
                self._prepare_next_unsigned(
                    cur,
                    state="CLOSED_OPERATIONAL_FAILURE",
                    epistemic_class="operational_failure_record",
                    outcome_status="OPERATIONAL_FAILURE",
                    failure_category=failure_category,
                    error_code=err,
                    execution_telemetry_digest=tel_dig,
                    execution_receipt_digest=rec_dig,
                    verification_decision_digest=dec_dig,
                    updated_at=now_iso,
                ),
                now_iso=now_iso,
            )
            return self._build_episode_plan(
                episode=ep,
                transition_id=f"E10_{src_state}_TO_CLOSED_OPERATIONAL_FAILURE",
                last_nonterminal_state=src_state,
                now_iso=now_iso,
                preserve_provenance_json=prov_raw,
            )

        _, _, ep_out = self._store.run_atomic_event_tx(_prepare)
        return ep_out

    def mark_interrupted(self, *, project_id: str, episode_id: str, error_code: str = "PROCESS_INTERRUPTED") -> dict[str, Any]:
        """Transition any non-terminal episode to `INTERRUPTED_RECOVERY_PENDING` (E11)."""
        proj = self._check_project(project_id)
        err = _validate_nonempty_trimmed(error_code, "error_code")

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            cur, _, _, prov_raw = self._require_episode_in_tx(conn, project_id=proj, episode_id=episode_id)
            if cur["state"] in TERMINAL_EPISODE_STATES or cur["state"] == "INTERRUPTED_RECOVERY_PENDING":
                raise PermissionError(f"w6_forbidden_episode_transition: cannot interrupt state {cur['state']!r}")
            now_iso = self._now()
            ep = self._sign_episode_doc(
                self._prepare_next_unsigned(
                    cur,
                    state="INTERRUPTED_RECOVERY_PENDING",
                    error_code=err,
                    updated_at=now_iso,
                ),
                now_iso=now_iso,
            )
            return self._build_episode_plan(
                episode=ep,
                transition_id="E11_INTERRUPTED_RECOVERY_PENDING",
                last_nonterminal_state=cur["state"],
                now_iso=now_iso,
                preserve_provenance_json=prov_raw,
            )

        _, _, ep_out = self._store.run_atomic_event_tx(_prepare)
        return ep_out

    def recover_episode(self, *, project_id: str, episode_id: str) -> W6RecoveryResult:
        """Atomically verify full local hash-chain + state replay and deterministically resume an interrupted episode (E12)."""
        proj = self._check_project(project_id)

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan | tuple[None, W6RecoveryResult]:
            integ = self._store._verify_integrity_on_conn(conn, project_id=proj)
            cur, resume_state, _, prov_raw = self._require_episode_in_tx(conn, project_id=proj, episode_id=episode_id)

            if cur["state"] != "INTERRUPTED_RECOVERY_PENDING":
                return (
                    None,
                    W6RecoveryResult(
                        episode_id=episode_id,
                        project_id=proj,
                        recovered_to_state=cur["state"],
                        chain_tip_hash=integ.chain_tip_hash,
                        episode=cur,
                        full_store_rollback_protected=False,
                        external_anti_rollback=False,
                    ),
                )

            now_iso = self._now()
            resumed = self._sign_episode_doc(
                self._prepare_next_unsigned(cur, state=resume_state, error_code=None, updated_at=now_iso),
                now_iso=now_iso,
            )
            return self._build_episode_plan(
                episode=resumed,
                transition_id=f"E12_RECOVER_TO_{resume_state}",
                last_nonterminal_state=resume_state,
                now_iso=now_iso,
                preserve_provenance_json=prov_raw,
                result=resumed,
            )

        _, ev_hash, out = self._store.run_atomic_event_tx(_prepare)
        if isinstance(out, W6RecoveryResult):
            return out
        integ_after = self._store.verify_integrity(project_id=proj)
        return W6RecoveryResult(
            episode_id=episode_id,
            project_id=proj,
            recovered_to_state=str(out["state"]),
            chain_tip_hash=ev_hash or integ_after.chain_tip_hash,
            episode=out,
            full_store_rollback_protected=False,
            external_anti_rollback=False,
        )

    def export_episode_checkpoint(
        self,
        *,
        project_id: str,
        episode_id: str,
        checkpoint_id: str,
        last_commit: str | None = None,
        next_action: str = "Resume or review cognitive episode",
    ) -> tuple[dict[str, Any], str]:
        """Atomically export a hash-chained `UPKB/SCHEMA/checkpoint.schema.json`-valid checkpoint."""
        proj = self._check_project(project_id)
        cp_id = _validate_nonempty_trimmed(checkpoint_id, "checkpoint_id")
        next_act = _validate_nonempty_trimmed(next_action, "next_action")

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            integ = self._store._verify_integrity_on_conn(conn, project_id=proj)
            cur, _, _, _ = self._require_episode_in_tx(conn, project_id=proj, episode_id=episode_id)
            now_iso = self._now()

            ev_list = [f"w6_episode_digest:{cur['episode_digest']}", f"w6_chain_tip:{integ.chain_tip_hash}"]
            if cur["execution_receipt_digest"]:
                ev_list.append(f"w5_execution_receipt_digest:{cur['execution_receipt_digest']}")
            if cur["signed_prediction_digest"]:
                ev_list.append(f"w6_signed_prediction_digest:{cur['signed_prediction_digest']}")

            ver_status = "VERIFIED" if cur["outcome_status"] == "VERIFIED_POSITIVE" else "REPORTED"
            checkpoint_doc: dict[str, Any] = {
                "checkpoint_id": cp_id,
                "project_id": proj,
                "last_successful_step": f"w6_episode:{episode_id}:{cur['state']}",
                "last_commit": last_commit,
                "last_verified_build": None,
                "last_test_result": cur["outcome_status"],
                "known_problems": (
                    [f"failure_category={cur['failure_category']}"] if cur["failure_category"] else []
                ),
                "active_tasks": [] if cur["state"] in TERMINAL_EPISODE_STATES else [episode_id],
                "blocked_tasks": [episode_id] if cur["state"] == "INTERRUPTED_RECOVERY_PENDING" else [],
                "pending_tasks": [],
                "next_action": next_act,
                "required_files": [],
                "required_access": [],
                "environment_state": [
                    "trust_tier=ci_same_host_supervisor",
                    "full_store_rollback_protected=false",
                    "external_anti_rollback=false",
                ],
                "evidence": ev_list,
                "verification_status": ver_status,
                "updated_at": now_iso,
                "updated_by": self._author_id,
            }
            validated_cp = validate_w6_contract(checkpoint_doc, schema_key="upkb.checkpoint")
            cp_digest = jcs_sha256(validated_cp)
            cp_json = json.dumps(validated_cp, sort_keys=True, separators=(",", ":"), allow_nan=False)
            payload = {
                "checkpoint": validated_cp,
                "checkpoint_digest": cp_digest,
                "chain_tip_hash": integ.chain_tip_hash,
            }
            idem_key = hashlib.sha256(f"{proj}|CP|{cp_id}|{cp_digest}".encode("utf-8")).hexdigest()
            ev_id = f"WEV-{idem_key[:16].upper()}"

            def _insert_cp(c: sqlite3.Connection) -> None:
                c.execute(
                    """
                    INSERT INTO w6_checkpoints (
                        checkpoint_digest, checkpoint_id, project_id, episode_id,
                        chain_tip_hash, checkpoint_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (cp_digest, validated_cp["checkpoint_id"], proj, episode_id, integ.chain_tip_hash, cp_json, now_iso),
                )

            return _AtomicEventPlan(
                event_id=ev_id,
                project_id=proj,
                episode_id=episode_id,
                transition_id="EXPORT_EPISODE_CHECKPOINT",
                idempotency_key=idem_key,
                actor_id=self._author_id,
                actor_role="episode_author",
                occurred_at=now_iso,
                payload=payload,
                apply_fn=_insert_cp,
                result=(validated_cp, cp_digest),
            )

        _, _, out = self._store.run_atomic_event_tx(_prepare)
        return out


# ---------------------------------------------------------------------------
# 5. HypothesisGraphEngine — Project-Isolated DAG & Anti-Echo-Chamber (W6-05)
# ---------------------------------------------------------------------------

_SUPPORTS_ALLOWED_EPISODE_STATES: frozenset[str] = frozenset(
    {
        "OUTCOME_RECORDED",
        "CONTRADICTIONS_CHECKED",
        "LESSON_CANDIDATE_REVIEWED",
        "CLOSED_ARCHIVED",
    }
)


class HypothesisGraphEngine:
    """Project-scoped directed typed Hypothesis Graph enforcing epistemic gating, provenance-derived
    independence (`W6-I03`), immutable node statements, and single-transaction atomic DAG acyclicity."""

    def __init__(
        self,
        *,
        store: W6ExperienceStore,
        w6_trust_bundle: W6TrustBundle,
        allowed_projects: frozenset[str],
        actor_id: str = "W6-GRAPH-ENGINE-1",
        clock: Callable[[], str] | None = None,
    ) -> None:
        if not allowed_projects:
            raise ValueError("allowed_projects must be non-empty")
        if not isinstance(w6_trust_bundle, W6TrustBundle):
            raise TypeError("w6_trust_bundle must be a W6TrustBundle")
        self._store = store
        self._w6_tb = w6_trust_bundle
        self._allowed_projects = frozenset(allowed_projects)
        self._actor_id = validate_canonical_agent_id(actor_id, "actor_id", forbid_placeholders=True)
        self._clock = clock or _utc_now_iso

    def _check_project(self, project_id: str) -> str:
        proj = _validate_nonempty_trimmed(project_id, "project_id")
        if proj not in self._allowed_projects:
            raise PermissionError(f"w6_project_isolation_violation: project {proj!r} not in allowed_projects")
        return proj

    def register_node(self, *, project_id: str, node_id: str, statement: str, status: str = "ACTIVE") -> dict[str, Any]:
        """Register a project-scoped hypothesis/evidence node via the append-only hash-chain.

        Node statements are immutable once registered: revising a hypothesis requires creating a new
        node and linking it with a `SUPERSEDES` edge. Explicit status changes are hash-chained.
        """
        proj = self._check_project(project_id)
        nid = _validate_node_id(node_id, "node_id")
        stmt = _validate_nonempty_trimmed(statement, "statement")
        if status not in ("ACTIVE", "CONTESTED", "SUPERSEDED", "REFUTED", "VERIFIED"):
            raise ValueError(f"invalid hypothesis node status: {status!r}")

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan | tuple[None, dict[str, Any]]:
            existing = conn.execute(
                "SELECT statement, status, created_at, updated_at FROM w6_hypothesis_nodes WHERE project_id = ? AND node_id = ?",
                (proj, nid),
            ).fetchone()
            if existing is not None:
                ex_stmt, ex_status, ex_created, ex_updated = (
                    str(existing[0]),
                    str(existing[1]),
                    str(existing[2]),
                    str(existing[3]),
                )
                if ex_stmt != stmt:
                    raise PermissionError(
                        f"w6_hypothesis_node_statement_immutable: node {nid!r} statement cannot be silently overwritten; create a new node and SUPERSEDES edge"
                    )
                if ex_status == status:
                    return (
                        None,
                        {
                            "project_id": proj,
                            "node_id": nid,
                            "statement": ex_stmt,
                            "status": ex_status,
                            "created_at": ex_created,
                            "updated_at": ex_updated,
                        },
                    )
                created_at = ex_created
                tr_id = "GRAPH_UPDATE_NODE_STATUS"
            else:
                created_at = None
                tr_id = "GRAPH_REGISTER_NODE"

            now_iso = self._clock()
            _parse_iso_utc(now_iso, "clock_now")
            eff_created = created_at or now_iso
            node_rec = {
                "project_id": proj,
                "node_id": nid,
                "statement": stmt,
                "status": status,
                "created_at": eff_created,
                "updated_at": now_iso,
            }
            payload = {"node": node_rec}
            idem_key = hashlib.sha256(
                f"{proj}|NODE|{nid}|{tr_id}|{jcs_sha256(node_rec)}".encode("utf-8")
            ).hexdigest()
            ev_id = f"WEV-{idem_key[:16].upper()}"

            def _apply_node(c: sqlite3.Connection) -> None:
                c.execute(
                    """
                    INSERT INTO w6_hypothesis_nodes (project_id, node_id, statement, status, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(project_id, node_id) DO UPDATE SET
                        status = excluded.status,
                        updated_at = excluded.updated_at
                    """,
                    (proj, nid, stmt, status, eff_created, now_iso),
                )

            return _AtomicEventPlan(
                event_id=ev_id,
                project_id=proj,
                episode_id=f"NODE:{nid}",
                transition_id=tr_id,
                idempotency_key=idem_key,
                actor_id=self._actor_id,
                actor_role="hypothesis_graph_engine",
                occurred_at=now_iso,
                payload=payload,
                apply_fn=_apply_node,
                result=node_rec,
            )

        _, _, node_out = self._store.run_atomic_event_tx(_prepare)
        return node_out

    def _would_create_dag_cycle(
        self, *, conn: sqlite3.Connection, project_id: str, edge_kind: str, from_node: str, to_node: str
    ) -> bool:
        rows = conn.execute(
            "SELECT from_node_id, to_node_id FROM w6_hypothesis_edges WHERE project_id = ? AND edge_kind = ?",
            (project_id, edge_kind),
        ).fetchall()
        adj: dict[str, list[str]] = {}
        for src, dst in rows:
            adj.setdefault(str(src), []).append(str(dst))
        visited: set[str] = set()
        stack = [to_node]
        while stack:
            cur = stack.pop()
            if cur == from_node:
                return True
            if cur in visited:
                continue
            visited.add(cur)
            stack.extend(adj.get(cur, ()))
        return False

    @staticmethod
    def derive_execution_independence_group(execution_id: str, output_digest: str) -> str:
        """Compute canonical W6-I03 independence group ID from verified ExecutionReceipt (execution_id + output_digest)."""
        eid = _validate_nonempty_trimmed(execution_id, "execution_id")
        odig = _validate_lower_hex(output_digest, _SHA256_LOWER_RE, "output_digest")
        return "EXEC:" + jcs_sha256({"execution_id": eid, "output_digest": odig})

    @staticmethod
    def derive_source_independence_group(origin_fingerprint: str) -> str:
        """Compute canonical W6-I03 independence group ID from verified SourceCandidate origin_fingerprint."""
        fp = _validate_nonempty_trimmed(origin_fingerprint, "origin_fingerprint")
        return f"SRC:{fp}"

    def add_edge(
        self,
        *,
        edge_id: str,
        project_id: str,
        from_node_id: str,
        to_node_id: str,
        edge_kind: str,
        supporting_episode_id: str,
        weight_claim: float,
        evidence_digest: str | None = None,
        independence_group_id: str | None = None,
        provenance_basis: str = "execution_receipt",
        source_origin_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        """Atomically add a provenance-bound edge enforcing epistemic gating, W6-I03 independence, & DAG acyclicity.

        All checks (episode state & verified provenance, node membership, DAG acyclicity, anti-echo-chamber
        duplicate detection, and hash-chained write) execute inside a SINGLE `BEGIN IMMEDIATE` transaction.
        """
        proj = self._check_project(project_id)
        eid = _validate_w6_id(edge_id, "edge_id")
        fnid = _validate_node_id(from_node_id, "from_node_id")
        tnid = _validate_node_id(to_node_id, "to_node_id")
        if fnid == tnid:
            raise ValueError("w6_hypothesis_graph_self_loop_forbidden")
        if edge_kind not in VALID_EDGE_KINDS:
            raise ValueError(f"invalid edge_kind: {edge_kind!r}")
        if provenance_basis not in ("execution_receipt", "source_origin"):
            raise ValueError(f"invalid provenance_basis: {provenance_basis!r}")
        ep_id = _validate_w6_id(supporting_episode_id, "supporting_episode_id")
        supplied_ev_dig = (
            _validate_lower_hex(evidence_digest, _SHA256_LOWER_RE, "evidence_digest")
            if evidence_digest is not None
            else None
        )
        supplied_ig_id = (
            _validate_nonempty_trimmed(independence_group_id, "independence_group_id")
            if independence_group_id is not None
            else None
        )
        w = _validate_finite_num(weight_claim, "weight_claim", allow_zero=True)
        if w < 0.0 or w > 1.0:
            raise ValueError("weight_claim must be within [0.0, 1.0]")

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            # 0. Verify full Store hash-chain, triggers, and all 5 materialized tables INSIDE BEGIN IMMEDIATE!
            self._store._verify_integrity_on_conn(conn, project_id=proj)

            now_iso = self._clock()
            _parse_iso_utc(now_iso, "clock_now")

            # 1. Read supporting episode & cryptographically verify Ed25519 signature + episode_digest against pinned W6TrustBundle!
            ep_rec = self._store._get_episode_row_on_conn(conn, project_id=proj, episode_id=ep_id)
            if ep_rec is None:
                raise KeyError(f"w6_supporting_episode_not_found: {ep_id!r}")
            raw_ep, _, raw_prov = ep_rec
            ep = verify_cognitive_episode(raw_ep, trust_bundle=self._w6_tb, now_iso=now_iso)

            # 1b. Verify Ed25519-signed outcome_provenance & exact commitment to CognitiveEpisode.outcome_provenance_digest!
            prov: dict[str, Any] | None = None
            if ep.get("outcome_provenance_digest") is not None:
                if raw_prov is None:
                    raise PermissionError(
                        f"w6_outcome_provenance_missing: episode {ep_id!r} commits outcome_provenance_digest but provenance_json is NULL"
                    )
                prov = verify_outcome_provenance(raw_prov, episode=ep, trust_bundle=self._w6_tb, now_iso=now_iso)
            elif raw_prov is not None:
                raise PermissionError(
                    f"w6_outcome_provenance_unexpected: episode {ep_id!r} has unauthenticated provenance_json without signed digest"
                )

            ep_state = str(ep["state"])
            ep_class = str(ep["epistemic_class"])
            ep_outcome = str(ep["outcome_status"])

            # 2. Enforce strict epistemic gating (P1-02): operational failures & unverified episodes CANNOT support/refute!
            if ep_state == "CLOSED_OPERATIONAL_FAILURE" and edge_kind in ("SUPPORTS", "REFUTES", "INCONCLUSIVE_ON"):
                raise PermissionError(
                    f"w6_operational_failure_cannot_refute_or_support: episode {ep_id!r} ended in CLOSED_OPERATIONAL_FAILURE"
                )

            if edge_kind == "SUPPORTS":
                if (
                    ep_state not in _SUPPORTS_ALLOWED_EPISODE_STATES
                    or ep_class != "verified_execution_evidence"
                    or ep_outcome != "VERIFIED_POSITIVE"
                    or ep.get("verification_attestation_digest") is None
                    or ep.get("execution_receipt_digest") is None
                    or prov is None
                    or prov.get("s4_decision_kind") != "VERIFIED_PROPOSAL"
                    or prov.get("s4_verdict") != "VERIFIED"
                ):
                    raise PermissionError(
                        f"w6_unverified_episode_cannot_support: SUPPORTS requires verified_execution_evidence "
                        f"with VERIFIED_POSITIVE outcome and signed W5 VerificationAttestation v1; "
                        f"episode {ep_id!r} has state={ep_state!r}, epistemic_class={ep_class!r}, outcome_status={ep_outcome!r}"
                    )
            elif edge_kind == "REFUTES":
                if (
                    ep_state != "CLOSED_REFUTED"
                    or ep_class != "negative_experience"
                    or ep_outcome != "SCIENTIFIC_REFUTED"
                    or ep.get("verification_attestation_digest") is None
                    or ep.get("execution_receipt_digest") is None
                    or ep.get("critic_report_digest") is None
                    or prov is None
                    or prov.get("s4_decision_kind") != "NON_VERIFICATION_AUDIT"
                    or prov.get("s4_verdict") != "REJECTED"
                ):
                    raise PermissionError(
                        f"w6_unverified_episode_cannot_refute: REFUTES requires CLOSED_REFUTED scientific refutation "
                        f"with verified W5 NON_VERIFICATION_AUDIT; "
                        f"episode {ep_id!r} has state={ep_state!r}, epistemic_class={ep_class!r}, outcome_status={ep_outcome!r}"
                    )
            elif edge_kind == "INCONCLUSIVE_ON":
                if ep_state in ("OPEN", "CONTEXT_RETRIEVED", "PREDICTION_PREREGISTERED", "EXPERIMENT_BOUND"):
                    raise PermissionError(
                        f"w6_inconclusive_edge_requires_evaluated_or_abstained_episode: state={ep_state!r}"
                    )

            # 3. Derive and bind canonical evidence_digest & W6-I03 independence_group_id from verified provenance!
            if edge_kind in ("SUPPORTS", "REFUTES"):
                assert prov is not None
                allowed_ev_digests = {
                    d
                    for d in (
                        prov.get("execution_receipt_digest"),
                        prov.get("attestation_jcs_sha256"),
                        prov.get("attestation_evidence_digest"),
                    )
                    if isinstance(d, str) and _SHA256_LOWER_RE.fullmatch(d)
                }
                if supplied_ev_dig is not None:
                    if supplied_ev_dig not in allowed_ev_digests:
                        raise PermissionError(
                            f"w6_graph_evidence_not_bound_to_episode: supplied evidence_digest {supplied_ev_dig!r} "
                            f"is not cryptographically bound to episode {ep_id!r}"
                        )
                    ev_dig = supplied_ev_dig
                else:
                    ev_dig = str(prov["attestation_jcs_sha256"])

                if provenance_basis == "execution_receipt":
                    canonical_ig = self.derive_execution_independence_group(
                        str(prov["execution_id"]), str(prov["output_digest"])
                    )
                else:
                    if not isinstance(source_origin_fingerprint, str) or not source_origin_fingerprint.strip():
                        raise PermissionError("w6_graph_unverified_source_origin_fingerprint: missing origin_fingerprint")
                    verified_fps = set(prov.get("source_origin_fingerprints") or ())
                    if source_origin_fingerprint.strip() not in verified_fps:
                        raise PermissionError(
                            f"w6_graph_unverified_source_origin_fingerprint: {source_origin_fingerprint!r} not in episode verified EvidenceBundle"
                        )
                    canonical_ig = self.derive_source_independence_group(source_origin_fingerprint.strip())

                if supplied_ig_id is not None and supplied_ig_id != canonical_ig:
                    raise PermissionError(
                        f"w6_graph_unverified_independence_group: supplied {supplied_ig_id!r} != provenance-derived {canonical_ig!r}"
                    )
                ig_id = canonical_ig
            else:
                # Structural / relationship edges still bind strictly to actual episode digests & provenance
                allowed_struct_digests = {
                    d
                    for d in (
                        ep.get("episode_digest"),
                        ep.get("research_task_digest"),
                        ep.get("hypothesis_set_digest"),
                        ep.get("experiment_spec_digest"),
                        ep.get("execution_receipt_digest"),
                        ep.get("verification_attestation_digest"),
                    )
                    if isinstance(d, str) and _SHA256_LOWER_RE.fullmatch(d)
                }
                if supplied_ev_dig is not None:
                    if supplied_ev_dig not in allowed_struct_digests:
                        raise PermissionError(
                            f"w6_graph_evidence_not_bound_to_episode: structural evidence_digest {supplied_ev_dig!r} not bound to {ep_id!r}"
                        )
                    ev_dig = supplied_ev_dig
                else:
                    ev_dig = str(ep["episode_digest"])

                if prov is not None and prov.get("execution_id") and prov.get("output_digest"):
                    canonical_ig = self.derive_execution_independence_group(
                        str(prov["execution_id"]), str(prov["output_digest"])
                    )
                else:
                    canonical_ig = f"EP:{ep_id}"
                if supplied_ig_id is not None and supplied_ig_id != canonical_ig:
                    raise PermissionError(
                        f"w6_graph_unverified_independence_group: supplied {supplied_ig_id!r} != provenance-derived {canonical_ig!r}"
                    )
                ig_id = canonical_ig

            # 4. Verify both nodes exist in THIS project INSIDE BEGIN IMMEDIATE
            for nid in (fnid, tnid):
                exists = conn.execute(
                    "SELECT 1 FROM w6_hypothesis_nodes WHERE project_id = ? AND node_id = ?",
                    (proj, nid),
                ).fetchone()
                if exists is None:
                    raise PermissionError(
                        f"w6_project_isolation_violation: node {nid!r} not registered in project {proj!r}"
                    )

            # 5. Enforce DAG acyclicity INSIDE BEGIN IMMEDIATE (eliminates P2-02 race window!)
            if edge_kind in DAG_ACYCLIC_EDGE_KINDS:
                if self._would_create_dag_cycle(
                    conn=conn, project_id=proj, edge_kind=edge_kind, from_node=fnid, to_node=tnid
                ):
                    raise ValueError(f"w6_hypothesis_graph_cycle_forbidden: {edge_kind} {fnid} -> {tnid}")

            # 6. Enforce W6-I03 Anti-Echo-Chamber INSIDE BEGIN IMMEDIATE (eliminates P2-02 race window!)
            dup_row = conn.execute(
                """
                SELECT edge_id FROM w6_hypothesis_edges
                WHERE project_id = ? AND to_node_id = ? AND edge_kind = ?
                  AND (independence_group_id = ? OR evidence_digest = ?)
                LIMIT 1
                """,
                (proj, tnid, edge_kind, ig_id, ev_dig),
            ).fetchone()
            effective_weight = 0.0 if dup_row is not None else round(float(w), 6)

            edge_core = {
                "contract": "factory.w6.hypothesis-graph-edge",
                "contract_version": 1,
                "edge_id": eid,
                "project_id": proj,
                "from_node_id": fnid,
                "to_node_id": tnid,
                "edge_kind": edge_kind,
                "supporting_episode_id": ep_id,
                "supporting_episode_state": ep_state,
                "evidence_digest": ev_dig,
                "independence_group_id": ig_id,
                "weight_claim": effective_weight,
                "created_at": now_iso,
            }
            edge_doc = validate_w6_contract(
                {**edge_core, "edge_digest": jcs_sha256(edge_core)},
                schema_key="factory.w6.hypothesis-graph-edge",
            )
            edge_json = json.dumps(edge_doc, sort_keys=True, separators=(",", ":"), allow_nan=False)
            idem_key = hashlib.sha256(f"{proj}|EDGE|{eid}|{edge_doc['edge_digest']}".encode("utf-8")).hexdigest()
            ev_id = f"WEV-{idem_key[:16].upper()}"

            def _insert_edge(c: sqlite3.Connection) -> None:
                c.execute(
                    """
                    INSERT INTO w6_hypothesis_edges (
                        edge_id, project_id, from_node_id, to_node_id, edge_kind,
                        supporting_episode_id, supporting_episode_state, evidence_digest,
                        independence_group_id, weight_claim, edge_digest, edge_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        eid,
                        proj,
                        fnid,
                        tnid,
                        edge_kind,
                        ep_id,
                        ep_state,
                        ev_dig,
                        ig_id,
                        effective_weight,
                        edge_doc["edge_digest"],
                        edge_json,
                        now_iso,
                    ),
                )

            return _AtomicEventPlan(
                event_id=ev_id,
                project_id=proj,
                episode_id=ep_id,
                transition_id=f"GRAPH_ADD_EDGE_{edge_kind}",
                idempotency_key=idem_key,
                actor_id=self._actor_id,
                actor_role="hypothesis_graph_engine",
                occurred_at=now_iso,
                payload={"edge": edge_doc},
                apply_fn=_insert_edge,
                result=edge_doc,
            )

        _, _, edge_out = self._store.run_atomic_event_tx(_prepare)
        return edge_out

    def compute_hypothesis_support_summary(self, *, project_id: str, node_id: str) -> dict[str, Any]:
        """Compute deterministic anti-echo-chamber support/refutation weight summary by unique independence group."""
        proj = self._check_project(project_id)
        nid = _validate_node_id(node_id, "node_id")
        edges = self._store.list_edges(project_id=proj, to_node_id=nid)
        support_groups: set[str] = set()
        refute_groups: set[str] = set()
        support_weight = 0.0
        refute_weight = 0.0
        zero_weight_repetitions = 0
        for ed in edges:
            kind = ed["edge_kind"]
            w = float(ed["weight_claim"])
            if kind == "SUPPORTS":
                if w > 0.0:
                    support_groups.add(str(ed["independence_group_id"]))
                    support_weight = math.fsum([support_weight, w])
                else:
                    zero_weight_repetitions += 1
            elif kind == "REFUTES":
                if w > 0.0:
                    refute_groups.add(str(ed["independence_group_id"]))
                    refute_weight = math.fsum([refute_weight, w])
                else:
                    zero_weight_repetitions += 1
        return {
            "project_id": proj,
            "node_id": nid,
            "independent_support_groups": len(support_groups),
            "independent_refute_groups": len(refute_groups),
            "effective_support_weight": round(support_weight, 6),
            "effective_refute_weight": round(refute_weight, 6),
            "zero_weight_repetitions": zero_weight_repetitions,
        }


__all__ = [
    "DAG_ACYCLIC_EDGE_KINDS",
    "DOMAIN_W6_COGNITIVE_EPISODE_V1",
    "DOMAIN_W6_EPISODE_EVENT_V1",
    "DOMAIN_W6_OUTCOME_PROVENANCE_V1",
    "DOMAIN_W6_PREREGISTERED_PREDICTION_V1",
    "DOMAIN_W6_TRUST_BUNDLE_V1",
    "EPISTEMIC_ABSTENTION_CATEGORIES",
    "GENESIS_EVENT_HASH",
    "OPERATIONAL_FAILURE_CATEGORIES",
    "SCIENTIFIC_REFUTATION_CATEGORIES",
    "TERMINAL_EPISODE_STATES",
    "VALID_BINARY_OBSERVABLES",
    "VALID_CONTINUOUS_OBSERVABLES",
    "VALID_EDGE_KINDS",
    "VALID_EPISODE_STATES",
    "VALID_NOMINAL_COVERAGES",
    "VALID_W6_DOMAINS",
    "CognitiveEpisodeManager",
    "HypothesisGraphEngine",
    "W6ExperienceStore",
    "W6IntegrityReport",
    "W6RecoveryResult",
    "W6TrustBundle",
    "assert_disjoint_w6_roles",
    "create_signed_w6_trust_bundle",
    "extract_preregistered_prediction_digest_from_spec",
    "sign_preregistered_prediction",
    "validate_w6_contract",
    "verify_cognitive_episode",
    "verify_outcome_provenance",
    "verify_preregistered_prediction",
    "verify_preregistration_before_execution",
]
