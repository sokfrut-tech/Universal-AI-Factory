"""W5-S4-A: Independent Critic Engine, Root-Authenticated W5S4TrustBundle & Signed CriticReviewEnvelope v1.

Implements Stage A of frozen `docs/W5_S4_INDEPENDENT_CRITIC_AND_VERIFIER_SPEC_2026-12-24.md`:
1. **Strict Canonical Identity & Key Derivation:**
   - ASCII-only agent IDs (`^[A-Za-z0-9][A-Za-z0-9._:-]{1,127}$`, blocking Unicode confusables,
     zero-width/control chars, and whitespace aliases) with case-insensitive collision checks and
     reserved placeholder rejection (`W5-CRITIC-PENDING`, `TBD`, `UNKNOWN`, etc.).
   - Unified 64-hex key IDs: `key_id = sha256(pubkey_hex.encode("ascii")).hexdigest()`.
2. **Root-Authenticated, Recursively Deep-Frozen `W5S4TrustBundle`:**
   - Composes frozen `W5-S3-A` `TrustBundle` (zero edits to `w5_execution_auth.py`) with Critic &
     Verifier external pins, revocations, monotonic `trust_bundle_epoch` and `revocation_snapshot_seq`,
     cross-role public-key disjointness (including trust root vs. all operational roles), and Ed25519
     root signature verification (`factory.w5.s4-trust-bundle.v1`).
3. **Immutable `CriticPolicy` & Closed `ExperimentMetricsOutput v1` Contract:**
   - Zero policy exemptions for missing `primary=true` metrics or missing `negative_control`s.
   - Bidirectional `ResearchTask.success_criteria[].metric <-> ExperimentSpec.metrics[primary=true].name`
     binding, deterministic `control_id -> metric_id -> observed_value` unit-checked mapping, and
     direction-aware `directional_gain` across all three frozen directions (`gte`, `lte`, `eq`).
4. **Independent 7-Check Critic (`CRITIC_CHK_01`–`07`) & Exclusive Trusted Clock:**
   - `CRITIC_CHK_01_S3_DAG` & `CRITIC_CHK_02_EXECUTION_OUTCOME` act as a fail-closed pre-review gate:
     tampered Receipt DAGs OR failed/crashed/timed-out sandbox executions abort with
     `PermissionError("CRITIC_REVIEW_REFUSED: ...")` and emit NO `CriticReport v1`.
   - Public `review_execution()` accepts ZERO caller-supplied timestamp overrides (`self._clock()`
     only, with monotonic clock-regression detection and pre-sign revocation re-check).
   - Emits frozen `CriticReport v1` (validated via `UPKB/tools/validate_w5_contracts.py`) paired with
     Ed25519-signed `CriticReviewEnvelope v1` (`factory.w5.critic-review-envelope.v1`, `state_committed=False`).
5. **Independent `verify_critic_review(...)` (`T07` Guard):**
   - Verifies root-authenticated trust bundle, Ed25519 signature, exact 7-of-7 check completeness,
     finding/recommendation consistency, Critic policy/evaluator digest pinning, role/key disjointness,
     and causal timestamp bounds.

Strict W5-S4-A invariants preserved:
- ZERO edits to frozen `W5-S0` schemas, `state_transitions.json`, `W5-S1`, `W5-S2`, `W5-S3`,
  authoritative UPKB SQL Core (`0001–0006`), or `PipelineConfig.evidence_mode="v1"`.
- ZERO authoritative UPKB writes, ZERO `VERIFIED`/`PUBLISHED`/`PROMOTED` transitions.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import math
import re
from types import MappingProxyType
from typing import Any, Callable, Mapping

from .w5_execution_auth import (
    TrustBundle,
    VerifiedReceiptDAGResult,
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
    verify_execution_receipt_dag,
)
from .ed25519_pure import public_key_from_seed as _ed25519_public_key_from_seed

# ---------------------------------------------------------------------------
# Constants & Domain Separation Tags
# ---------------------------------------------------------------------------

DOMAIN_S4_TRUST_BUNDLE_V1 = b"factory.w5.s4-trust-bundle.v1"
DOMAIN_CRITIC_REVIEW_ENVELOPE_V1 = b"factory.w5.critic-review-envelope.v1"
DOMAIN_SOURCE_ACTOR_PROVENANCE_V1 = b"factory.w5.source-actor-provenance.v1"
DOMAIN_EXECUTION_RECORDING_PROVENANCE_V1 = b"factory.w5.execution-recording-provenance.v1"

_MAX_ALLOWED_CROSS_DOMAIN_SKEW_S: float = 5.0
_MAX_ALLOWED_FUTURE_SKEW_S: float = 300.0

CANONICAL_CRITIC_CHECKS: tuple[str, ...] = (
    "CRITIC_CHK_01_S3_DAG",
    "CRITIC_CHK_02_EXECUTION_OUTCOME",
    "CRITIC_CHK_03_PROTOCOL_METRICS",
    "CRITIC_CHK_04_CONTROLS",
    "CRITIC_CHK_05_CONFOUNDERS",
    "CRITIC_CHK_06_OOD_SUPPORT",
    "CRITIC_CHK_07_OVERCLAIM",
)
_CANONICAL_CRITIC_CHECK_SET: frozenset[str] = frozenset(CANONICAL_CRITIC_CHECKS)

_VALID_CHECK_OUTCOMES: frozenset[str] = frozenset({"PASS", "FAIL", "ABSTAIN"})
_VALID_RECOMMENDATIONS: frozenset[str] = frozenset(
    {"APPROVE_FOR_VERIFICATION", "CHALLENGE", "REJECT", "ABSTAIN"}
)
_VALID_TRUST_TIERS: frozenset[str] = frozenset(
    {"ci_same_host_supervisor", "isolated_privileged_service"}
)
_VALID_EVALUATOR_KINDS: frozenset[str] = frozenset(
    {"deterministic_code_v1", "independent_model_v1"}
)
_VALID_CAUSAL_CLAIM_TYPES: frozenset[str] = frozenset(
    {"observational", "interventional", "none"}
)
_VALID_CLAIMED_EPISTEMIC_STATUSES: frozenset[str] = frozenset(
    {"inferred", "predicted", "counterfactual", "observed", "fact", "none"}
)

_CANONICAL_AGENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{1,127}$")
_CRITIC_REPORT_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9._:-]{1,119}$")
_SHA256_LOWER_RE = re.compile(r"^[0-9a-f]{64}$")
_GIT_SHA40_LOWER_RE = re.compile(r"^[0-9a-f]{40}$")
_ED25519_SIG_LOWER_RE = re.compile(r"^[0-9a-f]{128}$")

_FORBIDDEN_PLACEHOLDER_IDS: frozenset[str] = frozenset(
    {"w5-critic-pending", "tbd", "unknown", "pending", "none", "null"}
)

_METRICS_OUTPUT_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "contract_version",
        "metrics",
        "control_observations",
        "holdout_count",
        "split_leakage_detected",
        "out_of_distribution",
        "observed_domains",
        "causal_claim_type",
        "claimed_epistemic_status",
    }
)
_METRIC_OBS_KEYS: frozenset[str] = frozenset({"metric_id", "name", "unit", "value"})
_CONTROL_OBS_KEYS: frozenset[str] = frozenset(
    {"control_id", "metric_id", "unit", "observed_value"}
)

_VALID_SOURCE_ACTOR_ROLES: frozenset[str] = frozenset(
    {"source_author", "data_curator", "publisher", "external_actor"}
)
_SOURCE_ACTOR_PROV_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "contract_version",
        "project_id",
        "evidence_bundle_digest",
        "evidence_bundle_provenance_digest",
        "entries",
        "issuer_agent_id",
        "issued_at",
        "signature_algorithm",
        "signature",
    }
)
_SOURCE_ACTOR_ENTRY_KEYS: frozenset[str] = frozenset(
    {"source_id", "content_sha256", "source_actor_id", "actor_role"}
)
_RECORDING_PROV_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "contract_version",
        "project_id",
        "experiment_id",
        "execution_id",
        "execution_receipt_digest",
        "provenance_receipt_sha256",
        "recording_actor_id",
        "recorded_at",
        "issuer_agent_id",
        "signature_algorithm",
        "signature",
    }
)

_CRITIC_ENVELOPE_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "contract_version",
        "envelope_id",
        "project_id",
        "research_task_id",
        "research_task_digest",
        "hypothesis_id",
        "hypothesis_set_digest",
        "experiment_id",
        "execution_id",
        "execution_request_digest",
        "critic_report_id",
        "critic_report_jcs_sha256",
        "critic_report_canonical_sha256",
        "experiment_spec_digest",
        "protocol_digest",
        "evidence_bundle_digest",
        "execution_receipt_digest",
        "provenance_receipt_sha256",
        "telemetry_envelope_digest",
        "input_digest",
        "output_digest",
        "recording_actor_id",
        "recording_provenance_digest",
        "source_actor_ids",
        "source_actor_provenance_digest",
        "critic_policy_digest",
        "critic_code_revision",
        "evaluator_kind",
        "evaluator_config_digest",
        "reviewer_identity",
        "recommendation",
        "reviewed_at",
        "checks_executed",
        "check_results",
        "failed_check_ids",
        "abstained_check_ids",
        "negative_control_evaluated",
        "out_of_distribution_detected",
        "trust_tier",
        "external_anti_rollback",
        "trust_bundle_version",
        "trust_bundle_epoch",
        "revocation_snapshot_seq",
        "signature_algorithm",
        "critic_key_id",
        "signature",
    }
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# 1. Canonical Identity, Key-ID Derivation & Recursive Deep Immutability
# ---------------------------------------------------------------------------


def validate_canonical_agent_id(
    agent_id: Any,
    label: str,
    *,
    forbid_placeholders: bool = True,
) -> str:
    """Validate strict ASCII agent ID format (blocking Unicode confusables, zero-width chars, whitespace)."""
    if not isinstance(agent_id, str) or not _CANONICAL_AGENT_ID_RE.fullmatch(agent_id):
        raise ValueError(
            f"invalid_agent_id: {label} must match strict ASCII pattern "
            f"'^[A-Za-z0-9][A-Za-z0-9._:-]{{1,127}}$', got {agent_id!r}"
        )
    if forbid_placeholders and agent_id.lower() in _FORBIDDEN_PLACEHOLDER_IDS:
        raise PermissionError(
            f"placeholder_agent_id_forbidden: {label} cannot be reserved placeholder {agent_id!r}"
        )
    return agent_id


def derive_key_id(pubkey_hex: str) -> str:
    """Derive canonical 64-char lowercase hex key_id = sha256(pubkey_hex.encode('ascii')).hexdigest()."""
    pub = _validate_lower_hex(pubkey_hex, _SHA256_LOWER_RE, "pubkey_hex")
    return hashlib.sha256(pub.encode("ascii")).hexdigest()


def _deep_freeze(obj: Any) -> Any:
    """Recursively copy and freeze dicts -> MappingProxyType, lists -> tuple, sets -> frozenset."""
    if isinstance(obj, Mapping):
        return MappingProxyType({k: _deep_freeze(v) for k, v in obj.items()})
    if isinstance(obj, (list, tuple)):
        return tuple(_deep_freeze(v) for v in obj)
    if isinstance(obj, (set, frozenset)):
        return frozenset(_deep_freeze(v) for v in obj)
    return obj


def _unfreeze_for_json(obj: Any) -> Any:
    """Convert recursively frozen MappingProxyType/tuple/frozenset structures back to plain JSON containers."""
    if isinstance(obj, Mapping):
        return {k: _unfreeze_for_json(v) for k, v in obj.items()}
    if isinstance(obj, tuple):
        return [_unfreeze_for_json(v) for v in obj]
    if isinstance(obj, frozenset):
        return sorted(_unfreeze_for_json(v) for v in obj)
    return obj


def _validate_positive_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be an integer >= 1, got {value!r}")
    return value


def _freeze_s4_role_key_map(
    raw: Any,
    label: str,
) -> Mapping[str, Mapping[str, str]]:
    """Defensively copy, validate canonical IDs and key_id == derive_key_id(pub), and deeply freeze."""
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label} must be a mapping of agent_id -> {{key_id: pubkey_hex}}")
    frozen_outer: dict[str, Mapping[str, str]] = {}
    seen_lower_agents: dict[str, str] = {}
    for agent_raw, key_map in raw.items():
        agent = validate_canonical_agent_id(agent_raw, f"{label}.agent_id", forbid_placeholders=True)
        low = agent.lower()
        if low in seen_lower_agents:
            raise PermissionError(
                f"agent_id_case_collision: {label} contains colliding agent IDs "
                f"{seen_lower_agents[low]!r} and {agent!r}"
            )
        seen_lower_agents[low] = agent
        if not isinstance(key_map, Mapping) or not key_map:
            raise ValueError(f"{label}[{agent!r}] must be a non-empty mapping of key_id -> pubkey_hex")
        frozen_inner: dict[str, str] = {}
        for kid_raw, pub_raw in key_map.items():
            kid = _validate_lower_hex(kid_raw, _SHA256_LOWER_RE, f"{label}[{agent!r}].key_id")
            pub = _validate_lower_hex(pub_raw, _SHA256_LOWER_RE, f"{label}[{agent!r}][{kid!r}]")
            expected_kid = derive_key_id(pub)
            if kid != expected_kid:
                raise ValueError(
                    f"key_id_derivation_mismatch: {label}[{agent!r}] key_id {kid!r} != sha256(pubkey) {expected_kid!r}"
                )
            frozen_inner[kid] = pub
        frozen_outer[agent] = MappingProxyType(frozen_inner)
    return MappingProxyType(frozen_outer)


def _freeze_root_key_map(raw: Any, label: str = "pinned_trust_root_pubkeys") -> Mapping[str, Mapping[str, str]]:
    return _freeze_s4_role_key_map(raw, label)


# ---------------------------------------------------------------------------
# 2. Root-Authenticated, Recursively Deep-Frozen W5S4TrustBundle
# ---------------------------------------------------------------------------


def _build_unsigned_s4_trust_bundle_doc(
    *,
    s3_bundle_digest: str,
    trust_bundle_version: str,
    trust_bundle_epoch: int,
    issued_at: str,
    expires_at: str,
    max_age_seconds: float,
    revocation_snapshot_version: str,
    revocation_snapshot_seq: int,
    revocation_snapshot_observed_at: str,
    pinned_critic_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_verifier_pubkeys: Mapping[str, Mapping[str, str]],
    revoked_critic_key_ids: frozenset[str],
    revoked_critic_pubkeys: frozenset[str],
    revoked_verifier_key_ids: frozenset[str],
    revoked_verifier_pubkeys: frozenset[str],
    revoked_critic_report_ids: frozenset[str],
    revoked_attestation_ids: frozenset[str],
    trust_root_id: str,
    trust_root_key_id: str,
) -> dict[str, Any]:
    return {
        "contract": "factory.w5.s4-trust-bundle",
        "contract_version": 1,
        "s3_trust_bundle_digest": s3_bundle_digest,
        "trust_bundle_version": trust_bundle_version,
        "trust_bundle_epoch": trust_bundle_epoch,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "max_age_seconds": max_age_seconds,
        "revocation_snapshot_version": revocation_snapshot_version,
        "revocation_snapshot_seq": revocation_snapshot_seq,
        "revocation_snapshot_observed_at": revocation_snapshot_observed_at,
        "pinned_critic_pubkeys": {a: dict(km) for a, km in pinned_critic_pubkeys.items()},
        "pinned_verifier_pubkeys": {a: dict(km) for a, km in pinned_verifier_pubkeys.items()},
        "revoked_critic_key_ids": sorted(revoked_critic_key_ids),
        "revoked_critic_pubkeys": sorted(revoked_critic_pubkeys),
        "revoked_verifier_key_ids": sorted(revoked_verifier_key_ids),
        "revoked_verifier_pubkeys": sorted(revoked_verifier_pubkeys),
        "revoked_critic_report_ids": sorted(revoked_critic_report_ids),
        "revoked_attestation_ids": sorted(revoked_attestation_ids),
        "trust_root_id": trust_root_id,
        "trust_root_key_id": trust_root_key_id,
        "signature_algorithm": "Ed25519",
    }


def sign_w5_s4_trust_bundle(
    *,
    s3_trust_bundle: TrustBundle,
    trust_bundle_version: str,
    trust_bundle_epoch: int,
    issued_at: str,
    expires_at: str,
    max_age_seconds: float,
    revocation_snapshot_version: str,
    revocation_snapshot_seq: int,
    revocation_snapshot_observed_at: str,
    pinned_critic_pubkeys: Mapping[str, Mapping[str, str]],
    pinned_verifier_pubkeys: Mapping[str, Mapping[str, str]],
    trust_root_id: str,
    trust_root_private_key_seed_hex: str,
    revoked_critic_key_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
    revoked_critic_pubkeys: frozenset[str] | tuple[str, ...] | list[str] = (),
    revoked_verifier_key_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
    revoked_verifier_pubkeys: frozenset[str] | tuple[str, ...] | list[str] = (),
    revoked_critic_report_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
    revoked_attestation_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
    require_production_crypto: bool = False,
) -> tuple[W5S4TrustBundle, Mapping[str, Mapping[str, str]]]:
    """Build and root-sign an immutable `W5S4TrustBundle`, returning `(bundle, pinned_trust_root_pubkeys)`."""
    if not isinstance(s3_trust_bundle, TrustBundle):
        raise TypeError("s3_trust_bundle must be a W5-S3 TrustBundle instance")
    root_id = validate_canonical_agent_id(trust_root_id, "trust_root_id", forbid_placeholders=True)
    seed_hex = _validate_lower_hex(trust_root_private_key_seed_hex, _SHA256_LOWER_RE, "trust_root_private_key_seed_hex")
    root_pub = _ed25519_public_key_from_seed(bytes.fromhex(seed_hex)).hex()
    root_kid = derive_key_id(root_pub)
    pinned_roots = MappingProxyType({root_id: MappingProxyType({root_kid: root_pub})})

    frozen_critics = _freeze_s4_role_key_map(pinned_critic_pubkeys, "pinned_critic_pubkeys")
    frozen_verifiers = _freeze_s4_role_key_map(pinned_verifier_pubkeys, "pinned_verifier_pubkeys")
    ver = _validate_nonempty_trimmed(trust_bundle_version, "trust_bundle_version")
    ep = _validate_positive_int(trust_bundle_epoch, "trust_bundle_epoch")
    rev_ver = _validate_nonempty_trimmed(revocation_snapshot_version, "revocation_snapshot_version")
    rev_seq = _validate_positive_int(revocation_snapshot_seq, "revocation_snapshot_seq")
    max_age = _validate_finite_num(max_age_seconds, "max_age_seconds")
    _parse_iso_utc(issued_at, "issued_at")
    _parse_iso_utc(expires_at, "expires_at")
    _parse_iso_utc(revocation_snapshot_observed_at, "revocation_snapshot_observed_at")

    unsigned = _build_unsigned_s4_trust_bundle_doc(
        s3_bundle_digest=s3_trust_bundle.bundle_digest,
        trust_bundle_version=ver,
        trust_bundle_epoch=ep,
        issued_at=issued_at.strip(),
        expires_at=expires_at.strip(),
        max_age_seconds=max_age,
        revocation_snapshot_version=rev_ver,
        revocation_snapshot_seq=rev_seq,
        revocation_snapshot_observed_at=revocation_snapshot_observed_at.strip(),
        pinned_critic_pubkeys=frozen_critics,
        pinned_verifier_pubkeys=frozen_verifiers,
        revoked_critic_key_ids=frozenset(_validate_lower_hex(k, _SHA256_LOWER_RE, "revoked_critic_key_id") for k in revoked_critic_key_ids),
        revoked_critic_pubkeys=frozenset(_validate_lower_hex(p, _SHA256_LOWER_RE, "revoked_critic_pubkey") for p in revoked_critic_pubkeys),
        revoked_verifier_key_ids=frozenset(_validate_lower_hex(k, _SHA256_LOWER_RE, "revoked_verifier_key_id") for k in revoked_verifier_key_ids),
        revoked_verifier_pubkeys=frozenset(_validate_lower_hex(p, _SHA256_LOWER_RE, "revoked_verifier_pubkey") for p in revoked_verifier_pubkeys),
        revoked_critic_report_ids=frozenset(_validate_nonempty_trimmed(r, "revoked_critic_report_id") for r in revoked_critic_report_ids),
        revoked_attestation_ids=frozenset(_validate_nonempty_trimmed(a, "revoked_attestation_id") for a in revoked_attestation_ids),
        trust_root_id=root_id,
        trust_root_key_id=root_kid,
    )
    payload = _domain_signing_bytes(DOMAIN_S4_TRUST_BUNDLE_V1, unsigned)
    sig_hex = _ed25519_sign_payload(seed_hex, payload, require_production_crypto=require_production_crypto)

    bundle = W5S4TrustBundle(
        s3_trust_bundle=s3_trust_bundle,
        trust_bundle_version=ver,
        trust_bundle_epoch=ep,
        issued_at=issued_at.strip(),
        expires_at=expires_at.strip(),
        max_age_seconds=max_age,
        revocation_snapshot_version=rev_ver,
        revocation_snapshot_seq=rev_seq,
        revocation_snapshot_observed_at=revocation_snapshot_observed_at.strip(),
        pinned_critic_pubkeys=frozen_critics,
        pinned_verifier_pubkeys=frozen_verifiers,
        revoked_critic_key_ids=revoked_critic_key_ids,
        revoked_critic_pubkeys=revoked_critic_pubkeys,
        revoked_verifier_key_ids=revoked_verifier_key_ids,
        revoked_verifier_pubkeys=revoked_verifier_pubkeys,
        revoked_critic_report_ids=revoked_critic_report_ids,
        revoked_attestation_ids=revoked_attestation_ids,
        trust_root_id=root_id,
        trust_root_key_id=root_kid,
        signature=sig_hex,
        pinned_trust_root_pubkeys=pinned_roots,
        require_production_crypto=require_production_crypto,
    )
    return bundle, pinned_roots


class W5S4TrustBundle:
    """Root-authenticated, recursively deeply-frozen trust bundle for W5-S4 Critic & Verifier."""

    __slots__ = (
        "_s3_trust_bundle",
        "_trust_bundle_version",
        "_trust_bundle_epoch",
        "_issued_at",
        "_expires_at",
        "_max_age_seconds",
        "_revocation_snapshot_version",
        "_revocation_snapshot_seq",
        "_revocation_snapshot_observed_at",
        "_pinned_critic_pubkeys",
        "_pinned_verifier_pubkeys",
        "_revoked_critic_key_ids",
        "_revoked_critic_pubkeys",
        "_revoked_verifier_key_ids",
        "_revoked_verifier_pubkeys",
        "_revoked_critic_report_ids",
        "_revoked_attestation_ids",
        "_trust_root_id",
        "_trust_root_key_id",
        "_signature",
        "_unsigned_doc",
        "_bundle_digest",
    )

    def __init__(
        self,
        *,
        s3_trust_bundle: TrustBundle,
        trust_bundle_version: str,
        trust_bundle_epoch: int,
        issued_at: str,
        expires_at: str,
        max_age_seconds: float,
        revocation_snapshot_version: str,
        revocation_snapshot_seq: int,
        revocation_snapshot_observed_at: str,
        pinned_critic_pubkeys: Mapping[str, Mapping[str, str]],
        pinned_verifier_pubkeys: Mapping[str, Mapping[str, str]],
        trust_root_id: str,
        trust_root_key_id: str,
        signature: str,
        pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
        revoked_critic_key_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
        revoked_critic_pubkeys: frozenset[str] | tuple[str, ...] | list[str] = (),
        revoked_verifier_key_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
        revoked_verifier_pubkeys: frozenset[str] | tuple[str, ...] | list[str] = (),
        revoked_critic_report_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
        revoked_attestation_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
        require_production_crypto: bool = False,
    ) -> None:
        if not isinstance(s3_trust_bundle, TrustBundle):
            raise TypeError("s3_trust_bundle must be a W5-S3 TrustBundle instance")
        ver = _validate_nonempty_trimmed(trust_bundle_version, "trust_bundle_version")
        ep = _validate_positive_int(trust_bundle_epoch, "trust_bundle_epoch")
        iss_dt = _parse_iso_utc(issued_at, "s4_trust_bundle.issued_at")
        exp_dt = _parse_iso_utc(expires_at, "s4_trust_bundle.expires_at")
        if exp_dt <= iss_dt:
            raise ValueError("s4_trust_bundle.expires_at must be strictly after issued_at")
        max_age = _validate_finite_num(max_age_seconds, "s4_trust_bundle.max_age_seconds")
        rev_ver = _validate_nonempty_trimmed(revocation_snapshot_version, "revocation_snapshot_version")
        rev_seq = _validate_positive_int(revocation_snapshot_seq, "revocation_snapshot_seq")
        _parse_iso_utc(revocation_snapshot_observed_at, "revocation_snapshot_observed_at")

        frozen_critics = _freeze_s4_role_key_map(pinned_critic_pubkeys, "pinned_critic_pubkeys")
        frozen_verifiers = _freeze_s4_role_key_map(pinned_verifier_pubkeys, "pinned_verifier_pubkeys")
        frozen_roots = _freeze_root_key_map(pinned_trust_root_pubkeys, "pinned_trust_root_pubkeys")

        root_id = validate_canonical_agent_id(trust_root_id, "trust_root_id", forbid_placeholders=True)
        root_kid = _validate_lower_hex(trust_root_key_id, _SHA256_LOWER_RE, "trust_root_key_id")
        sig = _validate_lower_hex(signature, _ED25519_SIG_LOWER_RE, "trust_bundle.signature")

        rev_ckids = frozenset(_validate_lower_hex(k, _SHA256_LOWER_RE, "revoked_critic_key_id") for k in revoked_critic_key_ids)
        rev_cpubs = frozenset(_validate_lower_hex(p, _SHA256_LOWER_RE, "revoked_critic_pubkey") for p in revoked_critic_pubkeys)
        rev_vkids = frozenset(_validate_lower_hex(k, _SHA256_LOWER_RE, "revoked_verifier_key_id") for k in revoked_verifier_key_ids)
        rev_vpubs = frozenset(_validate_lower_hex(p, _SHA256_LOWER_RE, "revoked_verifier_pubkey") for p in revoked_verifier_pubkeys)
        rev_crids = frozenset(_validate_nonempty_trimmed(r, "revoked_critic_report_id") for r in revoked_critic_report_ids)
        rev_aids = frozenset(_validate_nonempty_trimmed(a, "revoked_attestation_id") for a in revoked_attestation_ids)

        # P1-1: Enforce strict pairwise cross-role canonical agent ID disjointness across ALL 6 roles (case-insensitive)
        role_agent_ids: dict[str, set[str]] = {
            "trust_root": {
                validate_canonical_agent_id(a, "pinned_trust_root_pubkeys.agent_id", forbid_placeholders=True).lower()
                for a in frozen_roots
            },
            "authorizer": {
                validate_canonical_agent_id(
                    a, "s3_trust_bundle.pinned_authorizer_pubkeys.agent_id", forbid_placeholders=True
                ).lower()
                for a in s3_trust_bundle.pinned_authorizer_pubkeys
            },
            "attestor": {
                validate_canonical_agent_id(
                    a, "s3_trust_bundle.pinned_attestor_pubkeys.agent_id", forbid_placeholders=True
                ).lower()
                for a in s3_trust_bundle.pinned_attestor_pubkeys
            },
            "provenance_issuer": {
                validate_canonical_agent_id(
                    a, "s3_trust_bundle.pinned_provenance_issuer_pubkeys.agent_id", forbid_placeholders=True
                ).lower()
                for a in s3_trust_bundle.pinned_provenance_issuer_pubkeys
            },
            "critic": {a.lower() for a in frozen_critics},
            "verifier": {a.lower() for a in frozen_verifiers},
        }
        seen_agent_to_role: dict[str, str] = {}
        for role_name, agent_set in role_agent_ids.items():
            for agent_low in sorted(agent_set):
                if agent_low in seen_agent_to_role:
                    raise PermissionError(
                        f"cross_role_agent_collision: canonical agent ID {agent_low!r} reused across roles "
                        f"{seen_agent_to_role[agent_low]!r} and {role_name!r}"
                    )
                seen_agent_to_role[agent_low] = role_name

        # Enforce intra-role pubkey uniqueness (two distinct Critics or Verifiers cannot share a pubkey)
        for role_label, role_map in (("critic", frozen_critics), ("verifier", frozen_verifiers)):
            pub_owner: dict[str, str] = {}
            for agent_id, km in role_map.items():
                for pub in km.values():
                    if pub in pub_owner and pub_owner[pub] != agent_id:
                        raise PermissionError(
                            f"intra_role_key_reuse: Ed25519 public key {pub[:16]}... shared between "
                            f"{role_label} agents {pub_owner[pub]!r} and {agent_id!r}"
                        )
                    pub_owner[pub] = agent_id

        # Enforce strict cross-role public-key disjointness across ALL roles (including trust root!)
        role_pubkeys: dict[str, set[str]] = {
            "trust_root": {p for km in frozen_roots.values() for p in km.values()},
            "authorizer": {p for km in s3_trust_bundle.pinned_authorizer_pubkeys.values() for p in km.values()},
            "attestor": {p for km in s3_trust_bundle.pinned_attestor_pubkeys.values() for p in km.values()},
            "provenance_issuer": set(s3_trust_bundle.pinned_provenance_issuer_pubkeys.values()),
            "critic": {p for km in frozen_critics.values() for p in km.values()},
            "verifier": {p for km in frozen_verifiers.values() for p in km.values()},
        }
        seen_pub_to_role: dict[str, str] = {}
        for role_name, pubs in role_pubkeys.items():
            for pub in pubs:
                if pub in seen_pub_to_role:
                    raise PermissionError(
                        f"cross_role_key_reuse: Ed25519 public key {pub[:16]}... reused across roles "
                        f"{seen_pub_to_role[pub]!r} and {role_name!r}"
                    )
                seen_pub_to_role[pub] = role_name

        # Verify Ed25519 root signature against external pinned_trust_root_pubkeys
        root_keys = frozen_roots.get(root_id)
        if root_keys is None or root_kid not in root_keys:
            raise PermissionError(
                f"TRUST_ANCHOR_UNAUTHENTICATED: trust_root {root_id!r}/{root_kid!r} is not pinned"
            )
        root_pub = root_keys[root_kid]
        unsigned = _build_unsigned_s4_trust_bundle_doc(
            s3_bundle_digest=s3_trust_bundle.bundle_digest,
            trust_bundle_version=ver,
            trust_bundle_epoch=ep,
            issued_at=issued_at.strip(),
            expires_at=expires_at.strip(),
            max_age_seconds=max_age,
            revocation_snapshot_version=rev_ver,
            revocation_snapshot_seq=rev_seq,
            revocation_snapshot_observed_at=revocation_snapshot_observed_at.strip(),
            pinned_critic_pubkeys=frozen_critics,
            pinned_verifier_pubkeys=frozen_verifiers,
            revoked_critic_key_ids=rev_ckids,
            revoked_critic_pubkeys=rev_cpubs,
            revoked_verifier_key_ids=rev_vkids,
            revoked_verifier_pubkeys=rev_vpubs,
            revoked_critic_report_ids=rev_crids,
            revoked_attestation_ids=rev_aids,
            trust_root_id=root_id,
            trust_root_key_id=root_kid,
        )
        payload = _domain_signing_bytes(DOMAIN_S4_TRUST_BUNDLE_V1, unsigned)
        if not _ed25519_verify_payload(root_pub, payload, sig, require_production_crypto=require_production_crypto):
            raise PermissionError("TRUST_ANCHOR_UNAUTHENTICATED: W5S4TrustBundle root Ed25519 signature invalid")

        signed_doc = dict(unsigned)
        signed_doc["signature"] = sig
        digest = jcs_sha256(signed_doc)

        object.__setattr__(self, "_s3_trust_bundle", s3_trust_bundle)
        object.__setattr__(self, "_trust_bundle_version", ver)
        object.__setattr__(self, "_trust_bundle_epoch", ep)
        object.__setattr__(self, "_issued_at", issued_at.strip())
        object.__setattr__(self, "_expires_at", expires_at.strip())
        object.__setattr__(self, "_max_age_seconds", max_age)
        object.__setattr__(self, "_revocation_snapshot_version", rev_ver)
        object.__setattr__(self, "_revocation_snapshot_seq", rev_seq)
        object.__setattr__(self, "_revocation_snapshot_observed_at", revocation_snapshot_observed_at.strip())
        object.__setattr__(self, "_pinned_critic_pubkeys", frozen_critics)
        object.__setattr__(self, "_pinned_verifier_pubkeys", frozen_verifiers)
        object.__setattr__(self, "_revoked_critic_key_ids", rev_ckids)
        object.__setattr__(self, "_revoked_critic_pubkeys", rev_cpubs)
        object.__setattr__(self, "_revoked_verifier_key_ids", rev_vkids)
        object.__setattr__(self, "_revoked_verifier_pubkeys", rev_vpubs)
        object.__setattr__(self, "_revoked_critic_report_ids", rev_crids)
        object.__setattr__(self, "_revoked_attestation_ids", rev_aids)
        object.__setattr__(self, "_trust_root_id", root_id)
        object.__setattr__(self, "_trust_root_key_id", root_kid)
        object.__setattr__(self, "_signature", sig)
        object.__setattr__(self, "_unsigned_doc", _deep_freeze(unsigned))
        object.__setattr__(self, "_bundle_digest", digest)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"W5S4TrustBundle is immutable; cannot set attribute {name!r}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"W5S4TrustBundle is immutable; cannot delete attribute {name!r}")

    @property
    def s3_trust_bundle(self) -> TrustBundle:
        return self._s3_trust_bundle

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
    def pinned_critic_pubkeys(self) -> Mapping[str, Mapping[str, str]]:
        return self._pinned_critic_pubkeys

    @property
    def pinned_verifier_pubkeys(self) -> Mapping[str, Mapping[str, str]]:
        return self._pinned_verifier_pubkeys

    @property
    def revoked_critic_key_ids(self) -> frozenset[str]:
        return self._revoked_critic_key_ids

    @property
    def revoked_critic_pubkeys(self) -> frozenset[str]:
        return self._revoked_critic_pubkeys

    @property
    def revoked_verifier_key_ids(self) -> frozenset[str]:
        return self._revoked_verifier_key_ids

    @property
    def revoked_verifier_pubkeys(self) -> frozenset[str]:
        return self._revoked_verifier_pubkeys

    @property
    def revoked_critic_report_ids(self) -> frozenset[str]:
        return self._revoked_critic_report_ids

    @property
    def revoked_attestation_ids(self) -> frozenset[str]:
        return self._revoked_attestation_ids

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
        max_future_skew_seconds: float = 300.0,
        require_production_crypto: bool = False,
    ) -> datetime:
        """Atomically re-verify root Ed25519 signature, monotonic epoch/revocation watermarks, and freshness."""
        frozen_roots = _freeze_root_key_map(pinned_trust_root_pubkeys, "pinned_trust_root_pubkeys")
        root_keys = frozen_roots.get(self._trust_root_id)
        if root_keys is None or self._trust_root_key_id not in root_keys:
            raise PermissionError(
                f"TRUST_ANCHOR_UNAUTHENTICATED: trust_root {self._trust_root_id!r}/{self._trust_root_key_id!r} not pinned"
            )
        root_pub = root_keys[self._trust_root_key_id]
        payload = _domain_signing_bytes(DOMAIN_S4_TRUST_BUNDLE_V1, _unfreeze_for_json(self._unsigned_doc))
        if not _ed25519_verify_payload(
            root_pub, payload, self._signature, require_production_crypto=require_production_crypto
        ):
            raise PermissionError("TRUST_ANCHOR_UNAUTHENTICATED: W5S4TrustBundle root signature failed re-verification")

        min_ep = _validate_positive_int(min_bundle_epoch, "min_bundle_epoch")
        min_seq = _validate_positive_int(min_revocation_seq, "min_revocation_seq")
        if self._trust_bundle_epoch < min_ep:
            raise PermissionError(
                f"TRUST_BUNDLE_ROLLBACK_DETECTED: bundle epoch {self._trust_bundle_epoch} < watermark {min_ep}"
            )
        if self._revocation_snapshot_seq < min_seq:
            raise PermissionError(
                f"TRUST_BUNDLE_ROLLBACK_DETECTED: revocation seq {self._revocation_snapshot_seq} < watermark {min_seq}"
            )

        now_dt = _parse_iso_utc(reference_time, "reference_time")
        skew = _validate_finite_num(max_future_skew_seconds, "max_future_skew_seconds", allow_zero=True)
        iss_dt = _parse_iso_utc(self._issued_at, "s4_trust_bundle.issued_at")
        exp_dt = _parse_iso_utc(self._expires_at, "s4_trust_bundle.expires_at")
        rev_dt = _parse_iso_utc(self._revocation_snapshot_observed_at, "s4_trust_bundle.revocation_snapshot_observed_at")

        if (iss_dt - now_dt).total_seconds() > skew:
            raise PermissionError("TRUST_ANCHOR_STALE_OR_UNAVAILABLE: s4 trust bundle issued_at is in the future")
        if now_dt > exp_dt:
            raise PermissionError("TRUST_ANCHOR_STALE_OR_UNAVAILABLE: s4 trust bundle is expired")
        if (rev_dt - now_dt).total_seconds() > skew:
            raise PermissionError("TRUST_ANCHOR_STALE_OR_UNAVAILABLE: s4 revocation snapshot is in the future")
        if (now_dt - rev_dt).total_seconds() > self._max_age_seconds:
            raise PermissionError("TRUST_ANCHOR_STALE_OR_UNAVAILABLE: s4 revocation snapshot is stale")

        # Also assert underlying W5-S3 TrustBundle freshness
        self._s3_trust_bundle.assert_fresh(reference_time=reference_time, max_future_skew_seconds=skew)
        return now_dt

    def resolve_critic_pubkey(
        self,
        *,
        critic_id: str,
        key_id: str,
        critic_report_id: str | None = None,
    ) -> str:
        cid = validate_canonical_agent_id(critic_id, "critic_id", forbid_placeholders=True)
        kid = _validate_lower_hex(key_id, _SHA256_LOWER_RE, "critic_key_id")
        if critic_report_id is not None and critic_report_id in self._revoked_critic_report_ids:
            raise PermissionError(f"critic_report_revoked: {critic_report_id!r} is revoked")
        if kid in self._revoked_critic_key_ids:
            raise PermissionError(f"critic_key_revoked: key_id {kid!r} is revoked")
        keys = self._pinned_critic_pubkeys.get(cid)
        if keys is None or kid not in keys:
            raise PermissionError(f"unpinned_critic_key: critic {cid!r}/{kid!r} is not pinned")
        pub = keys[kid]
        if pub in self._revoked_critic_pubkeys:
            raise PermissionError(f"critic_key_revoked: pubkey for {cid!r}/{kid!r} is revoked")
        return pub

    def resolve_verifier_pubkey(
        self,
        *,
        verifier_agent_id: str,
        key_id: str,
        attestation_id: str | None = None,
    ) -> str:
        vid = validate_canonical_agent_id(verifier_agent_id, "verifier_agent_id", forbid_placeholders=True)
        kid = _validate_lower_hex(key_id, _SHA256_LOWER_RE, "verifier_key_id")
        if attestation_id is not None and attestation_id in self._revoked_attestation_ids:
            raise PermissionError(f"attestation_revoked: {attestation_id!r} is revoked")
        if kid in self._revoked_verifier_key_ids:
            raise PermissionError(f"verifier_key_revoked: key_id {kid!r} is revoked")
        keys = self._pinned_verifier_pubkeys.get(vid)
        if keys is None or kid not in keys:
            raise PermissionError(f"unpinned_verifier_key: verifier {vid!r}/{kid!r} is not pinned")
        pub = keys[kid]
        if pub in self._revoked_verifier_pubkeys:
            raise PermissionError(f"verifier_key_revoked: pubkey for {vid!r}/{kid!r} is revoked")
        return pub


# ---------------------------------------------------------------------------
# 3. Immutable CriticPolicy & Closed ExperimentMetricsOutput v1
# ---------------------------------------------------------------------------


class CriticPolicy:
    """Deeply immutable Critic evaluation policy (zero policy exemptions for missing negative_control or primary metric)."""

    __slots__ = (
        "_policy_version",
        "_min_control_margin",
        "_eq_tolerance",
        "_min_holdout_samples",
        "_min_independence_groups",
        "_max_cross_domain_clock_skew_s",
        "_max_attestation_age_s",
        "_max_future_skew_s",
        "_trust_tier",
        "_external_anti_rollback",
        "_digest",
    )

    def __init__(
        self,
        *,
        policy_version: str = "w5-s4-critic-policy-v1",
        min_control_margin: float = 0.0,
        eq_tolerance: float = 0.0,
        min_holdout_samples: int = 2,
        min_independence_groups: int = 1,
        max_cross_domain_clock_skew_s: float = 0.0,
        max_attestation_age_s: float = 86400.0,
        max_future_skew_s: float = 300.0,
        trust_tier: str = "ci_same_host_supervisor",
        external_anti_rollback: bool = False,
    ) -> None:
        pv = _validate_nonempty_trimmed(policy_version, "policy_version")
        mcm = _validate_finite_num(min_control_margin, "min_control_margin", allow_zero=True)
        eqt = _validate_finite_num(eq_tolerance, "eq_tolerance", allow_zero=True)
        mhs = _validate_positive_int(min_holdout_samples, "min_holdout_samples")
        mig = _validate_positive_int(min_independence_groups, "min_independence_groups")
        skew = _validate_finite_num(max_cross_domain_clock_skew_s, "max_cross_domain_clock_skew_s", allow_zero=True)
        if skew > _MAX_ALLOWED_CROSS_DOMAIN_SKEW_S:
            raise ValueError(
                f"max_cross_domain_clock_skew_s must be <= {_MAX_ALLOWED_CROSS_DOMAIN_SKEW_S} seconds per W5-S4-0"
            )
        maa = _validate_finite_num(max_attestation_age_s, "max_attestation_age_s")
        mfs = _validate_finite_num(max_future_skew_s, "max_future_skew_s", allow_zero=True)
        if mfs > _MAX_ALLOWED_FUTURE_SKEW_S:
            raise ValueError(
                f"max_future_skew_s must be <= {_MAX_ALLOWED_FUTURE_SKEW_S} seconds per W5-S4-0"
            )
        if trust_tier not in _VALID_TRUST_TIERS:
            raise ValueError(f"invalid trust_tier: {trust_tier!r}")
        if not isinstance(external_anti_rollback, bool):
            raise ValueError("external_anti_rollback must be boolean")
        # P1-4: Fail-closed in W5-S4-A until a real authenticated external anti-rollback checkpoint is integrated.
        if trust_tier == "isolated_privileged_service" or external_anti_rollback:
            raise PermissionError(
                "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE: W5-S4-A has no integrated external monotonic anti-rollback "
                "checkpoint/revocation service; trust_tier='isolated_privileged_service' and "
                "external_anti_rollback=True are forbidden fail-closed in W5-S4-A"
            )
        doc = {
            "policy_version": pv,
            "min_control_margin": mcm,
            "eq_tolerance": eqt,
            "min_holdout_samples": mhs,
            "min_independence_groups": mig,
            "max_cross_domain_clock_skew_s": skew,
            "max_attestation_age_s": maa,
            "max_future_skew_s": mfs,
            "trust_tier": trust_tier,
            "external_anti_rollback": external_anti_rollback,
            "unconditional_negative_control_required": True,
            "unconditional_primary_metric_required": True,
        }
        object.__setattr__(self, "_policy_version", pv)
        object.__setattr__(self, "_min_control_margin", mcm)
        object.__setattr__(self, "_eq_tolerance", eqt)
        object.__setattr__(self, "_min_holdout_samples", mhs)
        object.__setattr__(self, "_min_independence_groups", mig)
        object.__setattr__(self, "_max_cross_domain_clock_skew_s", skew)
        object.__setattr__(self, "_max_attestation_age_s", maa)
        object.__setattr__(self, "_max_future_skew_s", mfs)
        object.__setattr__(self, "_trust_tier", trust_tier)
        object.__setattr__(self, "_external_anti_rollback", external_anti_rollback)
        object.__setattr__(self, "_digest", jcs_sha256(doc))

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"CriticPolicy is immutable; cannot set attribute {name!r}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"CriticPolicy is immutable; cannot delete attribute {name!r}")

    @property
    def policy_version(self) -> str:
        return self._policy_version

    @property
    def min_control_margin(self) -> float:
        return self._min_control_margin

    @property
    def eq_tolerance(self) -> float:
        return self._eq_tolerance

    @property
    def min_holdout_samples(self) -> int:
        return self._min_holdout_samples

    @property
    def min_independence_groups(self) -> int:
        return self._min_independence_groups

    @property
    def max_cross_domain_clock_skew_s(self) -> float:
        return self._max_cross_domain_clock_skew_s

    @property
    def max_attestation_age_s(self) -> float:
        return self._max_attestation_age_s

    @property
    def max_future_skew_s(self) -> float:
        return self._max_future_skew_s

    @property
    def trust_tier(self) -> str:
        return self._trust_tier

    @property
    def external_anti_rollback(self) -> bool:
        return self._external_anti_rollback

    def digest(self) -> str:
        return self._digest


def validate_experiment_metrics_output(obj: Any) -> dict[str, Any]:
    """Validate closed `ExperimentMetricsOutput v1` (`factory.w5.experiment-metrics-output@1`, additionalProperties=false)."""
    if not isinstance(obj, Mapping):
        raise ValueError("ExperimentMetricsOutput v1 must be a JSON object")
    _validate_exact_keys(obj, _METRICS_OUTPUT_KEYS, "experiment_metrics_output")
    if obj["contract"] != "factory.w5.experiment-metrics-output" or obj["contract_version"] != 1:
        raise ValueError("invalid ExperimentMetricsOutput contract/version")

    raw_metrics = obj["metrics"]
    if not isinstance(raw_metrics, (list, tuple)) or not raw_metrics:
        raise ValueError("experiment_metrics_output.metrics must be a non-empty list")
    validated_metrics: list[dict[str, Any]] = []
    seen_mids: set[str] = set()
    seen_mnames: set[str] = set()
    for idx, m in enumerate(raw_metrics):
        _validate_exact_keys(m, _METRIC_OBS_KEYS, f"metrics[{idx}]")
        mid = _validate_nonempty_trimmed(m["metric_id"], f"metrics[{idx}].metric_id")
        mname = _validate_nonempty_trimmed(m["name"], f"metrics[{idx}].name")
        munit = m["unit"]
        if not isinstance(munit, str) or munit != munit.strip():
            raise ValueError(f"metrics[{idx}].unit must be a trimmed string, got {munit!r}")
        val = m["value"]
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise ValueError(f"metrics[{idx}].value must be a finite non-bool number")
        if mid in seen_mids:
            raise ValueError(f"duplicate metric_id in experiment_metrics_output: {mid!r}")
        if mname in seen_mnames:
            raise ValueError(f"duplicate metric name in experiment_metrics_output: {mname!r}")
        seen_mids.add(mid)
        seen_mnames.add(mname)
        validated_metrics.append({"metric_id": mid, "name": mname, "unit": munit, "value": float(val)})
    validated_metrics.sort(key=lambda x: x["metric_id"])

    raw_controls = obj["control_observations"]
    if not isinstance(raw_controls, (list, tuple)):
        raise ValueError("experiment_metrics_output.control_observations must be a list")
    validated_controls: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for idx, c in enumerate(raw_controls):
        _validate_exact_keys(c, _CONTROL_OBS_KEYS, f"control_observations[{idx}]")
        cid = _validate_nonempty_trimmed(c["control_id"], f"control_observations[{idx}].control_id")
        mid = _validate_nonempty_trimmed(c["metric_id"], f"control_observations[{idx}].metric_id")
        cunit = c["unit"]
        if not isinstance(cunit, str) or cunit != cunit.strip():
            raise ValueError(f"control_observations[{idx}].unit must be a trimmed string, got {cunit!r}")
        obs = c["observed_value"]
        if isinstance(obs, bool) or not isinstance(obs, (int, float)) or not math.isfinite(obs):
            raise ValueError(f"control_observations[{idx}].observed_value must be a finite non-bool number")
        pair = (cid, mid)
        if pair in seen_pairs:
            raise ValueError(f"duplicate (control_id, metric_id) in control_observations: {pair!r}")
        seen_pairs.add(pair)
        validated_controls.append(
            {"control_id": cid, "metric_id": mid, "unit": cunit, "observed_value": float(obs)}
        )
    validated_controls.sort(key=lambda x: (x["control_id"], x["metric_id"]))

    hc = obj["holdout_count"]
    if isinstance(hc, bool) or not isinstance(hc, int) or hc < 0:
        raise ValueError("holdout_count must be a non-negative integer")
    if not isinstance(obj["split_leakage_detected"], bool):
        raise ValueError("split_leakage_detected must be boolean")
    if not isinstance(obj["out_of_distribution"], bool):
        raise ValueError("out_of_distribution must be boolean")
    raw_domains = obj["observed_domains"]
    if not isinstance(raw_domains, (list, tuple)) or not raw_domains:
        raise ValueError("observed_domains must be a non-empty list of domain strings")
    domains = [_validate_nonempty_trimmed(d, "observed_domains") for d in raw_domains]
    if obj["causal_claim_type"] not in _VALID_CAUSAL_CLAIM_TYPES:
        raise ValueError(f"invalid causal_claim_type: {obj['causal_claim_type']!r}")
    if obj["claimed_epistemic_status"] not in _VALID_CLAIMED_EPISTEMIC_STATUSES:
        raise ValueError(f"invalid claimed_epistemic_status: {obj['claimed_epistemic_status']!r}")

    return {
        "contract": "factory.w5.experiment-metrics-output",
        "contract_version": 1,
        "metrics": validated_metrics,
        "control_observations": validated_controls,
        "holdout_count": hc,
        "split_leakage_detected": bool(obj["split_leakage_detected"]),
        "out_of_distribution": bool(obj["out_of_distribution"]),
        "observed_domains": sorted(set(domains)),
        "causal_claim_type": str(obj["causal_claim_type"]),
        "claimed_epistemic_status": str(obj["claimed_epistemic_status"]),
    }


def _lift_s3_chronological_metrics_json(
    raw_obj: Mapping[str, Any],
    *,
    experiment_spec: Mapping[str, Any],
) -> dict[str, Any]:
    """Deterministically adapt verified W5-S3 `chronological_holdout_eval` metrics.json WITHOUT fabricating OOD or leakage evidence (P1-3)."""
    if raw_obj.get("handler") != "scientific_center.chronological_holdout_eval":
        raise ValueError("unsupported raw metrics.json handler; explicit ExperimentMetricsOutput v1 required")
    if raw_obj.get("seed") != experiment_spec.get("seed"):
        raise ValueError(f"metrics.json seed {raw_obj.get('seed')!r} != ExperimentSpec.seed {experiment_spec.get('seed')!r}")

    metric_value_map = {
        "holdout_f1": ("holdout_f1", "negative_control_f1"),
        "brier_score": ("brier_score", "negative_control_brier"),
    }
    neg_controls = [c for c in experiment_spec["controls"] if c.get("control_kind") == "negative_control"]
    if len(experiment_spec["controls"]) != 1 or len(neg_controls) != 1:
        raise ValueError(
            "metrics.json adapter requires exactly one control (of kind negative_control) in ExperimentSpec; "
            "use explicit ExperimentMetricsOutput v1 for multi-control runs"
        )
    neg_ctrl_id = str(neg_controls[0]["control_id"])
    metrics_list: list[dict[str, Any]] = []
    control_obs: list[dict[str, Any]] = []
    for m in experiment_spec["metrics"]:
        mname = str(m["name"])
        if mname not in metric_value_map:
            raise ValueError(f"metrics.json does not contain metric {mname!r}")
        val_key, ctrl_key = metric_value_map[mname]
        if val_key not in raw_obj or ctrl_key not in raw_obj:
            raise ValueError(f"metrics.json missing {val_key!r} or {ctrl_key!r}")
        val = raw_obj[val_key]
        cval = raw_obj[ctrl_key]
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise ValueError(f"metrics.json {val_key!r} must be a finite non-bool number")
        if isinstance(cval, bool) or not isinstance(cval, (int, float)) or not math.isfinite(cval):
            raise ValueError(f"metrics.json {ctrl_key!r} must be a finite non-bool number")
        metrics_list.append(
            {
                "metric_id": str(m["metric_id"]),
                "name": mname,
                "unit": str(m["unit"]),
                "value": float(val),
            }
        )
        control_obs.append(
            {
                "control_id": neg_ctrl_id,
                "metric_id": str(m["metric_id"]),
                "unit": str(m["unit"]),
                "observed_value": float(cval),
            }
        )
    metrics_list.sort(key=lambda x: x["metric_id"])
    control_obs.sort(key=lambda x: (x["control_id"], x["metric_id"]))

    hc = raw_obj.get("holdout_count")
    if isinstance(hc, bool) or not isinstance(hc, int) or hc < 0:
        raise ValueError(f"metrics.json holdout_count must be a non-negative integer, got {hc!r}")

    # P1-3: NEVER fabricate split_leakage_detected=False, out_of_distribution=False, or observed_domains!
    # Preserve None when the legacy S3 artifact did not explicitly report and verify them, forcing ABSTAIN.
    raw_leak = raw_obj.get("split_leakage_detected")
    if raw_leak is not None and not isinstance(raw_leak, bool):
        raise ValueError("metrics.json split_leakage_detected must be boolean when present")
    raw_ood = raw_obj.get("out_of_distribution")
    if raw_ood is not None and not isinstance(raw_ood, bool):
        raise ValueError("metrics.json out_of_distribution must be boolean when present")
    raw_domains = raw_obj.get("observed_domains")
    obs_domains: list[str] | None = None
    if raw_domains is not None:
        if not isinstance(raw_domains, (list, tuple)) or not raw_domains:
            raise ValueError("metrics.json observed_domains must be a non-empty list of strings when present")
        obs_domains = sorted({_validate_nonempty_trimmed(d, "observed_domains") for d in raw_domains})

    return {
        "contract": "factory.w5.experiment-metrics-output",
        "contract_version": 1,
        "metrics": metrics_list,
        "control_observations": control_obs,
        "holdout_count": hc,
        "split_leakage_detected": raw_leak,
        "out_of_distribution": raw_ood,
        "observed_domains": obs_domains,
        "causal_claim_type": str(experiment_spec["protocol"]["design_type"])
        if experiment_spec["protocol"]["design_type"] in {"observational", "interventional"}
        else "none",
        "claimed_epistemic_status": "inferred",
    }


def _extract_verified_metrics_output(
    output_artifacts: Mapping[str, bytes],
    *,
    experiment_spec: Mapping[str, Any],
) -> dict[str, Any]:
    """Parse structured metrics strictly from cryptographically verified `output_artifacts` bytes."""
    for candidate_name in ("experiment_metrics_output.json", "metrics_output.json"):
        if candidate_name in output_artifacts:
            parsed = parse_strict_json(output_artifacts[candidate_name])
            return validate_experiment_metrics_output(parsed)
    if "metrics.json" in output_artifacts:
        parsed = parse_strict_json(output_artifacts["metrics.json"])
        if isinstance(parsed, Mapping) and parsed.get("contract") == "factory.w5.experiment-metrics-output":
            return validate_experiment_metrics_output(parsed)
        if isinstance(parsed, Mapping):
            return _lift_s3_chronological_metrics_json(
                parsed,
                experiment_spec=experiment_spec,
            )
    raise ValueError("missing structured metrics output artifact (experiment_metrics_output.json / metrics.json)")


# ---------------------------------------------------------------------------
# 3b. Authenticated Source Actor & Execution Recording Provenance (P2-2)
# ---------------------------------------------------------------------------


def sign_source_actor_provenance(
    *,
    evidence_bundle: Mapping[str, Any],
    entries: tuple[Mapping[str, Any], ...] | list[Mapping[str, Any]],
    issuer_agent_id: str,
    issuer_private_key_seed_hex: str,
    issued_at: str,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Sign an authenticated SourceActorProvenance v1 record binding every EvidenceBundle source to its actor."""
    w5_val = _load_w5_contract_validator()
    w5_val.require_valid_w5_contract(evidence_bundle)
    issuer_id = validate_canonical_agent_id(issuer_agent_id, "issuer_agent_id", forbid_placeholders=True)
    seed_hex = _validate_lower_hex(issuer_private_key_seed_hex, _SHA256_LOWER_RE, "issuer_private_key_seed_hex")
    _parse_iso_utc(issued_at, "source_actor_provenance.issued_at")

    if not isinstance(entries, (list, tuple)) or not entries:
        raise ValueError("source_actor_provenance.entries must be a non-empty list")

    bundle_sources: dict[str, str] = {}
    for src in evidence_bundle["sources"]:
        sid = _validate_nonempty_trimmed(src["source_id"], "evidence_bundle.source_id")
        sha = _validate_lower_hex(src["content_sha256"], _SHA256_LOWER_RE, "evidence_bundle.content_sha256")
        if sid in bundle_sources:
            raise ValueError(f"duplicate source_id in evidence_bundle: {sid!r}")
        bundle_sources[sid] = sha

    clean_entries: list[dict[str, str]] = []
    seen_sids: set[str] = set()
    for idx, entry in enumerate(entries):
        _validate_exact_keys(entry, _SOURCE_ACTOR_ENTRY_KEYS, f"source_actor_provenance.entries[{idx}]")
        sid = _validate_nonempty_trimmed(entry["source_id"], f"entries[{idx}].source_id")
        sha = _validate_lower_hex(entry["content_sha256"], _SHA256_LOWER_RE, f"entries[{idx}].content_sha256")
        actor_id = validate_canonical_agent_id(
            entry["source_actor_id"], f"entries[{idx}].source_actor_id", forbid_placeholders=True
        )
        role = entry["actor_role"]
        if role not in _VALID_SOURCE_ACTOR_ROLES:
            raise ValueError(f"entries[{idx}].actor_role invalid: {role!r}")
        if sid in seen_sids:
            raise ValueError(f"duplicate_source_actor_entry: duplicate source_id {sid!r}")
        if sid not in bundle_sources:
            raise ValueError(f"unknown_source_id: {sid!r} is not declared in EvidenceBundle")
        if bundle_sources[sid] != sha:
            raise ValueError(f"source_content_sha256_mismatch: {sid!r} sha256 {sha!r} != bundle {bundle_sources[sid]!r}")
        seen_sids.add(sid)
        clean_entries.append(
            {
                "source_id": sid,
                "content_sha256": sha,
                "source_actor_id": actor_id,
                "actor_role": str(role),
            }
        )
    missing_sids = sorted(set(bundle_sources.keys()) - seen_sids)
    if missing_sids:
        raise ValueError(f"incomplete_source_actor_provenance: missing entries for sources {missing_sids!r}")
    clean_entries.sort(key=lambda e: e["source_id"])

    unsigned: dict[str, Any] = {
        "contract": "factory.w5.source-actor-provenance",
        "contract_version": 1,
        "project_id": str(evidence_bundle["project_id"]),
        "evidence_bundle_digest": w5_val.canonical_contract_digest(evidence_bundle),
        "evidence_bundle_provenance_digest": str(evidence_bundle["provenance_digest"]),
        "entries": clean_entries,
        "issuer_agent_id": issuer_id,
        "issued_at": issued_at.strip(),
        "signature_algorithm": "Ed25519",
    }
    sig_hex = _ed25519_sign_payload(
        seed_hex,
        _domain_signing_bytes(DOMAIN_SOURCE_ACTOR_PROVENANCE_V1, unsigned),
        require_production_crypto=require_production_crypto,
    )
    signed = dict(unsigned)
    signed["signature"] = sig_hex
    return signed


def _verify_source_actor_provenance_at(
    *,
    source_actor_provenance: Mapping[str, Any] | None,
    evidence_bundle: Mapping[str, Any],
    trust_bundle: W5S4TrustBundle,
    expected_evidence_bundle_digest: str,
    trusted_clock_dt: datetime,
    expected_issuer_agent_id: str | None = None,
    max_future_skew_s: float = _MAX_ALLOWED_FUTURE_SKEW_S,
    require_production_crypto: bool = False,
) -> tuple[tuple[str, ...], str]:
    """Internal fail-closed verifier for SourceActorProvenance v1 with MANDATORY timezone-aware trusted_clock_dt."""
    if not isinstance(trusted_clock_dt, datetime) or trusted_clock_dt.tzinfo is None:
        raise TypeError("trusted_clock_dt must be a timezone-aware UTC datetime")
    skew_fut = _validate_finite_num(max_future_skew_s, "max_future_skew_s", allow_zero=True)
    if skew_fut > _MAX_ALLOWED_FUTURE_SKEW_S:
        raise ValueError(f"max_future_skew_s must be <= {_MAX_ALLOWED_FUTURE_SKEW_S} seconds per W5-S4-0")
    if source_actor_provenance is None or not isinstance(source_actor_provenance, Mapping):
        raise PermissionError("missing_source_actor_provenance: authenticated SourceActorProvenance v1 is required")
    _validate_exact_keys(source_actor_provenance, _SOURCE_ACTOR_PROV_KEYS, "source_actor_provenance")
    if (
        source_actor_provenance["contract"] != "factory.w5.source-actor-provenance"
        or source_actor_provenance["contract_version"] != 1
    ):
        raise PermissionError("invalid_source_actor_provenance: invalid contract/version")
    if source_actor_provenance["signature_algorithm"] != "Ed25519":
        raise PermissionError("invalid_source_actor_provenance: signature_algorithm must be Ed25519")
    issued_dt = _parse_iso_utc(source_actor_provenance["issued_at"], "source_actor_provenance.issued_at")
    if (issued_dt - trusted_clock_dt).total_seconds() > skew_fut:
        raise PermissionError(
            f"source_actor_provenance_future_timestamp: issued_at {source_actor_provenance['issued_at']} "
            f"exceeds trusted clock by more than {skew_fut}s"
        )

    issuer_id = validate_canonical_agent_id(
        source_actor_provenance["issuer_agent_id"], "source_actor_provenance.issuer_agent_id", forbid_placeholders=True
    )
    if expected_issuer_agent_id is not None and issuer_id != expected_issuer_agent_id:
        raise PermissionError(
            f"source_actor_provenance_issuer_mismatch: got {issuer_id!r}, expected {expected_issuer_agent_id!r}"
        )
    issuer_pub = trust_bundle.s3_trust_bundle.resolve_provenance_issuer_pubkey(agent_id=issuer_id)
    sig = _validate_lower_hex(source_actor_provenance["signature"], _ED25519_SIG_LOWER_RE, "source_actor_provenance.signature")
    unsigned = {k: v for k, v in source_actor_provenance.items() if k != "signature"}
    if not _ed25519_verify_payload(
        issuer_pub,
        _domain_signing_bytes(DOMAIN_SOURCE_ACTOR_PROVENANCE_V1, unsigned),
        sig,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError("invalid_source_actor_provenance_signature: Ed25519 signature invalid")

    if str(source_actor_provenance["project_id"]) != str(evidence_bundle["project_id"]):
        raise PermissionError("source_actor_provenance_mismatch: project_id mismatch with EvidenceBundle")
    if str(source_actor_provenance["evidence_bundle_digest"]) != expected_evidence_bundle_digest:
        raise PermissionError("source_actor_provenance_mismatch: evidence_bundle_digest mismatch")
    if str(source_actor_provenance["evidence_bundle_provenance_digest"]) != str(evidence_bundle["provenance_digest"]):
        raise PermissionError("source_actor_provenance_mismatch: evidence_bundle_provenance_digest mismatch")

    raw_entries = source_actor_provenance["entries"]
    if not isinstance(raw_entries, list) or not raw_entries:
        raise PermissionError("incomplete_source_actor_provenance: entries must be a non-empty list")

    bundle_sources: dict[str, str] = {}
    for src in evidence_bundle["sources"]:
        sid = _validate_nonempty_trimmed(src["source_id"], "evidence_bundle.source_id")
        sha = _validate_lower_hex(src["content_sha256"], _SHA256_LOWER_RE, "evidence_bundle.content_sha256")
        if sid in bundle_sources:
            raise PermissionError(f"duplicate_bundle_source_id: {sid!r}")
        bundle_sources[sid] = sha

    seen_sids: set[str] = set()
    actor_ids: set[str] = set()
    for idx, entry in enumerate(raw_entries):
        _validate_exact_keys(entry, _SOURCE_ACTOR_ENTRY_KEYS, f"source_actor_provenance.entries[{idx}]")
        sid = _validate_nonempty_trimmed(entry["source_id"], f"entries[{idx}].source_id")
        sha = _validate_lower_hex(entry["content_sha256"], _SHA256_LOWER_RE, f"entries[{idx}].content_sha256")
        actor_id = validate_canonical_agent_id(
            entry["source_actor_id"], f"entries[{idx}].source_actor_id", forbid_placeholders=True
        )
        if entry["actor_role"] not in _VALID_SOURCE_ACTOR_ROLES:
            raise PermissionError(f"invalid_source_actor_role: {entry['actor_role']!r}")
        if sid in seen_sids:
            raise PermissionError(f"duplicate_source_actor_entry: duplicate source_id {sid!r}")
        if sid not in bundle_sources:
            raise PermissionError(f"unexpected_source_actor_entry: source_id {sid!r} not in EvidenceBundle")
        if bundle_sources[sid] != sha:
            raise PermissionError(
                f"source_content_sha256_mismatch: entry {sid!r} sha256 {sha!r} != EvidenceBundle {bundle_sources[sid]!r}"
            )
        seen_sids.add(sid)
        actor_ids.add(actor_id)

    missing_sids = sorted(set(bundle_sources.keys()) - seen_sids)
    if missing_sids:
        raise PermissionError(f"incomplete_source_actor_provenance: missing entries for {missing_sids!r}")

    return tuple(sorted(actor_ids)), jcs_sha256(source_actor_provenance)


def verify_source_actor_provenance(
    *,
    source_actor_provenance: Mapping[str, Any] | None,
    evidence_bundle: Mapping[str, Any],
    trust_bundle: W5S4TrustBundle,
    expected_evidence_bundle_digest: str,
    expected_issuer_agent_id: str | None = None,
    require_production_crypto: bool = False,
) -> tuple[tuple[str, ...], str]:
    """Public fail-closed verifier for SourceActorProvenance v1 strictly using system UTC clock & bounded future skew."""
    now_dt = _parse_iso_utc(_utc_now_iso(), "system_clock")
    return _verify_source_actor_provenance_at(
        source_actor_provenance=source_actor_provenance,
        evidence_bundle=evidence_bundle,
        trust_bundle=trust_bundle,
        expected_evidence_bundle_digest=expected_evidence_bundle_digest,
        trusted_clock_dt=now_dt,
        expected_issuer_agent_id=expected_issuer_agent_id,
        max_future_skew_s=_MAX_ALLOWED_FUTURE_SKEW_S,
        require_production_crypto=require_production_crypto,
    )


def sign_execution_recording_provenance(
    *,
    execution_receipt: Mapping[str, Any],
    raw_provenance_receipt: str,
    recording_actor_id: str,
    recorded_at: str,
    issuer_agent_id: str,
    issuer_private_key_seed_hex: str,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Sign an authenticated ExecutionRecordingProvenance v1 binding execution receipt to recording_actor_id."""
    w5_val = _load_w5_contract_validator()
    w5_val.require_valid_w5_contract(execution_receipt)
    rec_actor = validate_canonical_agent_id(recording_actor_id, "recording_actor_id", forbid_placeholders=True)
    issuer_id = validate_canonical_agent_id(issuer_agent_id, "issuer_agent_id", forbid_placeholders=True)
    seed_hex = _validate_lower_hex(issuer_private_key_seed_hex, _SHA256_LOWER_RE, "issuer_private_key_seed_hex")
    _parse_iso_utc(recorded_at, "recording_provenance.recorded_at")
    if not isinstance(raw_provenance_receipt, str) or not raw_provenance_receipt:
        raise ValueError("raw_provenance_receipt must be a non-empty UTF-8 string")
    prov_sha = hashlib.sha256(raw_provenance_receipt.encode("utf-8")).hexdigest()
    if execution_receipt.get("evidence_provenance_receipt_sha256") != prov_sha:
        raise ValueError("execution_receipt.evidence_provenance_receipt_sha256 does not match raw_provenance_receipt")

    unsigned: dict[str, Any] = {
        "contract": "factory.w5.execution-recording-provenance",
        "contract_version": 1,
        "project_id": str(execution_receipt["project_id"]),
        "experiment_id": str(execution_receipt["experiment_id"]),
        "execution_id": str(execution_receipt["execution_id"]),
        "execution_receipt_digest": w5_val.canonical_contract_digest(execution_receipt),
        "provenance_receipt_sha256": prov_sha,
        "recording_actor_id": rec_actor,
        "recorded_at": recorded_at.strip(),
        "issuer_agent_id": issuer_id,
        "signature_algorithm": "Ed25519",
    }
    sig_hex = _ed25519_sign_payload(
        seed_hex,
        _domain_signing_bytes(DOMAIN_EXECUTION_RECORDING_PROVENANCE_V1, unsigned),
        require_production_crypto=require_production_crypto,
    )
    signed = dict(unsigned)
    signed["signature"] = sig_hex
    return signed


def _verify_execution_recording_provenance_at(
    *,
    recording_provenance: Mapping[str, Any] | None,
    execution_receipt: Mapping[str, Any],
    trust_bundle: W5S4TrustBundle,
    expected_execution_receipt_digest: str,
    expected_provenance_receipt_sha256: str,
    trusted_clock_dt: datetime,
    expected_issuer_agent_id: str | None = None,
    reviewed_at_dt: datetime | None = None,
    max_cross_domain_clock_skew_s: float = 0.0,
    max_future_skew_s: float = _MAX_ALLOWED_FUTURE_SKEW_S,
    require_production_crypto: bool = False,
) -> tuple[str, str]:
    """Internal fail-closed verifier for ExecutionRecordingProvenance v1 with MANDATORY timezone-aware trusted_clock_dt."""
    if not isinstance(trusted_clock_dt, datetime) or trusted_clock_dt.tzinfo is None:
        raise TypeError("trusted_clock_dt must be a timezone-aware UTC datetime")
    skew = _validate_finite_num(max_cross_domain_clock_skew_s, "max_cross_domain_clock_skew_s", allow_zero=True)
    if skew > _MAX_ALLOWED_CROSS_DOMAIN_SKEW_S:
        raise ValueError(
            f"max_cross_domain_clock_skew_s must be <= {_MAX_ALLOWED_CROSS_DOMAIN_SKEW_S} seconds per W5-S4-0"
        )
    skew_fut = _validate_finite_num(max_future_skew_s, "max_future_skew_s", allow_zero=True)
    if skew_fut > _MAX_ALLOWED_FUTURE_SKEW_S:
        raise ValueError(f"max_future_skew_s must be <= {_MAX_ALLOWED_FUTURE_SKEW_S} seconds per W5-S4-0")
    if recording_provenance is None or not isinstance(recording_provenance, Mapping):
        raise PermissionError(
            "missing_recording_provenance: authenticated ExecutionRecordingProvenance v1 is required"
        )
    _validate_exact_keys(recording_provenance, _RECORDING_PROV_KEYS, "recording_provenance")
    if (
        recording_provenance["contract"] != "factory.w5.execution-recording-provenance"
        or recording_provenance["contract_version"] != 1
    ):
        raise PermissionError("invalid_recording_provenance: invalid contract/version")
    if recording_provenance["signature_algorithm"] != "Ed25519":
        raise PermissionError("invalid_recording_provenance: signature_algorithm must be Ed25519")

    rec_actor = validate_canonical_agent_id(
        recording_provenance["recording_actor_id"], "recording_provenance.recording_actor_id", forbid_placeholders=True
    )
    issuer_id = validate_canonical_agent_id(
        recording_provenance["issuer_agent_id"], "recording_provenance.issuer_agent_id", forbid_placeholders=True
    )
    if expected_issuer_agent_id is not None and issuer_id != expected_issuer_agent_id:
        raise PermissionError(
            f"recording_provenance_issuer_mismatch: got {issuer_id!r}, expected {expected_issuer_agent_id!r}"
        )
    issuer_pub = trust_bundle.s3_trust_bundle.resolve_provenance_issuer_pubkey(agent_id=issuer_id)
    sig = _validate_lower_hex(recording_provenance["signature"], _ED25519_SIG_LOWER_RE, "recording_provenance.signature")
    unsigned = {k: v for k, v in recording_provenance.items() if k != "signature"}
    if not _ed25519_verify_payload(
        issuer_pub,
        _domain_signing_bytes(DOMAIN_EXECUTION_RECORDING_PROVENANCE_V1, unsigned),
        sig,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError("invalid_recording_provenance_signature: Ed25519 signature invalid")

    if (
        str(recording_provenance["project_id"]) != str(execution_receipt["project_id"])
        or str(recording_provenance["experiment_id"]) != str(execution_receipt["experiment_id"])
        or str(recording_provenance["execution_id"]) != str(execution_receipt["execution_id"])
        or str(recording_provenance["execution_receipt_digest"]) != expected_execution_receipt_digest
        or str(recording_provenance["provenance_receipt_sha256"]) != expected_provenance_receipt_sha256
    ):
        raise PermissionError("recording_provenance_mismatch: receipt scope or digest mismatch")

    rec_dt = _parse_iso_utc(recording_provenance["recorded_at"], "recording_provenance.recorded_at")
    fin_dt = _parse_iso_utc(str(execution_receipt["finished_at"]), "execution_receipt.finished_at")
    if (fin_dt - rec_dt).total_seconds() > skew:
        raise PermissionError(
            f"recording_provenance_causal_violation: recorded_at {recording_provenance['recorded_at']} "
            f"precedes execution finished_at {execution_receipt['finished_at']}"
        )
    if (rec_dt - trusted_clock_dt).total_seconds() > skew_fut:
        raise PermissionError(
            f"recording_provenance_future_timestamp: recorded_at {recording_provenance['recorded_at']} "
            f"exceeds trusted clock by more than {skew_fut}s"
        )
    if reviewed_at_dt is not None and (rec_dt - reviewed_at_dt).total_seconds() > skew:
        raise PermissionError(
            f"recording_provenance_causal_violation: recorded_at {recording_provenance['recorded_at']} "
            f"postdates critic reviewed_at {reviewed_at_dt.isoformat()}"
        )

    return rec_actor, jcs_sha256(recording_provenance)


def verify_execution_recording_provenance(
    *,
    recording_provenance: Mapping[str, Any] | None,
    execution_receipt: Mapping[str, Any],
    trust_bundle: W5S4TrustBundle,
    expected_execution_receipt_digest: str,
    expected_provenance_receipt_sha256: str,
    expected_issuer_agent_id: str | None = None,
    require_production_crypto: bool = False,
) -> tuple[str, str]:
    """Public fail-closed verifier for ExecutionRecordingProvenance v1 strictly using system UTC clock & bounded skew."""
    now_dt = _parse_iso_utc(_utc_now_iso(), "system_clock")
    return _verify_execution_recording_provenance_at(
        recording_provenance=recording_provenance,
        execution_receipt=execution_receipt,
        trust_bundle=trust_bundle,
        expected_execution_receipt_digest=expected_execution_receipt_digest,
        expected_provenance_receipt_sha256=expected_provenance_receipt_sha256,
        trusted_clock_dt=now_dt,
        expected_issuer_agent_id=expected_issuer_agent_id,
        max_cross_domain_clock_skew_s=0.0,
        max_future_skew_s=_MAX_ALLOWED_FUTURE_SKEW_S,
        require_production_crypto=require_production_crypto,
    )


# ---------------------------------------------------------------------------
# 4. Critic Review Result & IndependentCritic Engine (T07)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CriticReviewResult:
    """Typed signed output emitted by IndependentCritic (never commits state directly: state_committed=False)."""

    critic_report: Mapping[str, Any]
    critic_review_envelope: Mapping[str, Any]
    critic_report_jcs_sha256: str
    critic_report_canonical_sha256: str
    critic_review_envelope_digest: str
    verified_s3_dag: VerifiedReceiptDAGResult
    proposed_transition: str = "T07_EXECUTED_TO_CRITIC_REVIEWED"
    state_committed: bool = False


@dataclass(frozen=True)
class VerifiedCriticReviewResult:
    """Output of independent `verify_critic_review(...)` check."""

    critic_report_id: str
    execution_id: str
    project_id: str
    reviewer_identity: str
    critic_key_id: str
    recommendation: str
    reviewed_at: str
    critic_report_jcs_sha256: str
    critic_report_canonical_sha256: str
    critic_review_envelope_digest: str
    check_results: Mapping[str, str]
    failed_check_ids: tuple[str, ...]
    abstained_check_ids: tuple[str, ...]
    critic_policy_digest: str
    critic_code_revision: str
    evaluator_config_digest: str
    trust_tier: str
    external_anti_rollback: bool


class IndependentCritic:
    """Fail-closed 7-check Independent Critic emitting frozen CriticReport v1 + Ed25519 CriticReviewEnvelope v1."""

    def __init__(
        self,
        *,
        reviewer_identity: str,
        critic_private_key_seed_hex: str,
        trust_bundle: W5S4TrustBundle,
        pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
        policy: CriticPolicy,
        critic_code_revision: str,
        evaluator_kind: str = "deterministic_code_v1",
        evaluator_config: Mapping[str, Any] | None = None,
        clock: Callable[[], str] = _utc_now_iso,
        min_bundle_epoch: int = 1,
        min_revocation_seq: int = 1,
        require_production_crypto: bool = False,
    ) -> None:
        self.reviewer_identity = validate_canonical_agent_id(
            reviewer_identity, "reviewer_identity", forbid_placeholders=True
        )
        seed_hex = _validate_lower_hex(critic_private_key_seed_hex, _SHA256_LOWER_RE, "critic_private_key_seed_hex")
        derived_pub = _ed25519_public_key_from_seed(bytes.fromhex(seed_hex)).hex()
        self.critic_key_id = derive_key_id(derived_pub)
        self._critic_priv = seed_hex
        self._critic_pub = derived_pub

        if not isinstance(trust_bundle, W5S4TrustBundle):
            raise TypeError("trust_bundle must be a W5S4TrustBundle instance")
        if not isinstance(policy, CriticPolicy):
            raise TypeError("policy must be a CriticPolicy instance")
        if evaluator_kind not in _VALID_EVALUATOR_KINDS:
            raise ValueError(f"invalid evaluator_kind: {evaluator_kind!r}")
        if not callable(clock):
            raise TypeError("clock must be a callable returning an RFC 3339 UTC timestamp")

        self.trust_bundle = trust_bundle
        self._pinned_roots = _freeze_root_key_map(pinned_trust_root_pubkeys, "pinned_trust_root_pubkeys")
        self.policy = policy
        self.critic_code_revision = _validate_lower_hex(
            critic_code_revision, _GIT_SHA40_LOWER_RE, "critic_code_revision"
        )
        self.evaluator_kind = evaluator_kind
        cfg_plain = dict(evaluator_config) if evaluator_config is not None else {
            "evaluator": "scientific_center.w5_independent_critic.v1",
            "checks": list(CANONICAL_CRITIC_CHECKS),
        }
        self._evaluator_config = _deep_freeze(cfg_plain)
        self.evaluator_config_digest = jcs_sha256(_unfreeze_for_json(self._evaluator_config))
        self._clock = clock
        self._min_bundle_epoch = _validate_positive_int(min_bundle_epoch, "min_bundle_epoch")
        self._min_revocation_seq = _validate_positive_int(min_revocation_seq, "min_revocation_seq")
        self._require_production_crypto = bool(require_production_crypto)
        self._last_clock_dt: datetime | None = None

    def _read_trusted_clock(self) -> tuple[str, datetime]:
        """Read trusted component clock fail-closed, rejecting errors, naive timestamps, and clock regression."""
        try:
            raw = self._clock()
        except Exception as exc:
            raise RuntimeError(f"trusted_clock_unavailable: Critic clock failed: {exc}") from exc
        if not isinstance(raw, str) or not raw.strip():
            raise RuntimeError(f"trusted_clock_unavailable: Critic clock returned invalid value {raw!r}")
        ts = raw.strip()
        dt = _parse_iso_utc(ts, "critic_clock")
        if self._last_clock_dt is not None and dt < self._last_clock_dt:
            raise PermissionError(
                f"clock_regression: Critic trusted clock moved backwards ({ts} < {self._last_clock_dt.isoformat()})"
            )
        self._last_clock_dt = dt
        return ts, dt

    def _check_identity_independence(
        self,
        *,
        research_task: Mapping[str, Any],
        hypothesis_set: Mapping[str, Any],
        evidence_bundle: Mapping[str, Any],
        raw_provenance_receipt: str,
        expected_executor_id: str,
        expected_attestor_id: str,
        expected_provenance_issuer_id: str,
        author_id: str,
        issued_by: str,
        recording_actor_id: str | None,
        source_actor_ids: tuple[str, ...] | list[str] | frozenset[str],
    ) -> None:
        """Enforce pairwise disjointness of Critic against all upstream roles and reject non-ASCII aliases."""
        critic_low = self.reviewer_identity.lower()
        upstream_roles: dict[str, str] = {
            "author_id": validate_canonical_agent_id(author_id, "author_id", forbid_placeholders=False),
            "research_task.created_by": validate_canonical_agent_id(
                research_task["created_by"], "research_task.created_by", forbid_placeholders=False
            ),
            "hypothesis_set.author_id": validate_canonical_agent_id(
                hypothesis_set["author_id"], "hypothesis_set.author_id", forbid_placeholders=False
            ),
            "issued_by": validate_canonical_agent_id(issued_by, "issued_by", forbid_placeholders=False),
            "executor_id": validate_canonical_agent_id(
                expected_executor_id, "expected_executor_id", forbid_placeholders=False
            ),
            "attestor_id": validate_canonical_agent_id(
                expected_attestor_id, "expected_attestor_id", forbid_placeholders=False
            ),
            "provenance_issuer_id": validate_canonical_agent_id(
                expected_provenance_issuer_id, "expected_provenance_issuer_id", forbid_placeholders=False
            ),
        }
        if recording_actor_id is not None:
            upstream_roles["recording_actor_id"] = validate_canonical_agent_id(
                recording_actor_id, "recording_actor_id", forbid_placeholders=False
            )

        # Also inspect provenance receipt's signed participant fields
        prov_doc = parse_strict_json(raw_provenance_receipt)
        for pfield in ("author_id", "executor_id", "issuer_agent_id"):
            if pfield in prov_doc and isinstance(prov_doc[pfield], str):
                upstream_roles[f"provenance.{pfield}"] = validate_canonical_agent_id(
                    prov_doc[pfield], f"provenance.{pfield}", forbid_placeholders=False
                )
        prov_critic = prov_doc.get("critic_id")
        if isinstance(prov_critic, str) and prov_critic.strip():
            validate_canonical_agent_id(prov_critic, "provenance.critic_id", forbid_placeholders=False)
            if prov_critic.lower() not in _FORBIDDEN_PLACEHOLDER_IDS and prov_critic != self.reviewer_identity:
                raise PermissionError(
                    f"CRITIC_REVIEW_REFUSED: provenance receipt pre-bound critic_id {prov_critic!r} != "
                    f"reviewer_identity {self.reviewer_identity!r}"
                )

        for role_label, other_id in upstream_roles.items():
            if critic_low == other_id.lower():
                raise PermissionError(
                    f"CRITIC_REVIEW_REFUSED: critic_identity_collision with {role_label}={other_id!r}"
                )
        for idx, sactor in enumerate(source_actor_ids):
            sid = validate_canonical_agent_id(sactor, f"source_actor_ids[{idx}]", forbid_placeholders=False)
            if critic_low == sid.lower():
                raise PermissionError(
                    f"CRITIC_REVIEW_REFUSED: critic_identity_collision with source_actor={sid!r}"
                )
        for idx, src in enumerate(evidence_bundle.get("sources", ())):
            if isinstance(src, Mapping) and isinstance(src.get("source_id"), str):
                src_id = src["source_id"].strip()
                if src_id and critic_low == src_id.lower():
                    raise PermissionError(
                        f"CRITIC_REVIEW_REFUSED: critic_identity_collision with evidence_bundle.sources[{idx}].source_id={src_id!r}"
                    )

    def review_execution(
        self,
        *,
        critic_report_id: str,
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
        input_artifacts: Mapping[str, bytes],
        output_artifacts: Mapping[str, bytes],
        expected_authorization_digest: str,
        expected_provenance_issuer_id: str,
        expected_attestor_id: str,
        expected_executor_id: str,
        author_id: str,
        issued_by: str,
    ) -> CriticReviewResult:
        """Independently review a completed W5-S3 execution using strictly trusted Critic clock & signed actor provenance."""
        if not isinstance(critic_report_id, str) or not _CRITIC_REPORT_ID_RE.fullmatch(critic_report_id):
            raise ValueError(f"invalid critic_report_id: {critic_report_id!r}")

        # 0. Pre-review trusted clock, root-authenticated trust bundle & key non-revocation
        start_ts, start_dt = self._read_trusted_clock()
        self.trust_bundle.assert_fresh_and_authenticated(
            reference_time=start_ts,
            pinned_trust_root_pubkeys=self._pinned_roots,
            min_bundle_epoch=self._min_bundle_epoch,
            min_revocation_seq=self._min_revocation_seq,
            max_future_skew_seconds=self.policy.max_future_skew_s,
            require_production_crypto=self._require_production_crypto,
        )
        pinned_pub = self.trust_bundle.resolve_critic_pubkey(
            critic_id=self.reviewer_identity,
            key_id=self.critic_key_id,
            critic_report_id=critic_report_id,
        )
        if pinned_pub != self._critic_pub:
            raise PermissionError("CRITIC_REVIEW_REFUSED: Critic private key does not match pinned public key")

        # Validate frozen upstream W5-S0 contracts before trusting any fields
        w5_val = _load_w5_contract_validator()
        for cname, doc in (
            ("research_task", research_task),
            ("hypothesis_set", hypothesis_set),
            ("evidence_bundle", evidence_bundle),
            ("experiment_spec", experiment_spec),
            ("execution_receipt", execution_receipt),
        ):
            try:
                w5_val.require_valid_w5_contract(doc)
            except Exception as exc:
                raise PermissionError(f"CRITIC_REVIEW_REFUSED: invalid upstream {cname}: {exc}") from exc

        proj_id = str(research_task["project_id"])
        task_id = str(research_task["task_id"])
        exp_id = str(experiment_spec["experiment_id"])
        hyp_id = str(experiment_spec["hypothesis_id"])
        if (
            str(hypothesis_set["project_id"]) != proj_id
            or str(evidence_bundle["project_id"]) != proj_id
            or str(experiment_spec["project_id"]) != proj_id
            or str(manifest.get("project_id")) != proj_id
            or str(manifest.get("experiment_id")) != exp_id
            or str(hypothesis_set["research_task_id"]) != task_id
            or str(evidence_bundle["hypothesis_id"]) != hyp_id
            or str(manifest.get("hypothesis_id")) != hyp_id
        ):
            raise PermissionError("CRITIC_REVIEW_REFUSED: cross-project, task_id, hypothesis_id, or experiment_id scope mismatch")

        declared_hyp_ids = {str(h["hypothesis_id"]) for h in hypothesis_set["hypotheses"]}
        if hyp_id not in declared_hyp_ids:
            raise PermissionError(f"CRITIC_REVIEW_REFUSED: hypothesis_id {hyp_id!r} not declared in HypothesisSet")

        task_digest = w5_val.canonical_contract_digest(research_task)
        hyp_digest = w5_val.canonical_contract_digest(hypothesis_set)
        spec_digest = w5_val.canonical_contract_digest(experiment_spec)
        bundle_digest = w5_val.canonical_contract_digest(evidence_bundle)
        spec_protocol_digest = str(experiment_spec["protocol"]["protocol_digest"])
        if str(manifest.get("research_task_digest")) != task_digest:
            raise PermissionError("CRITIC_REVIEW_REFUSED: manifest.research_task_digest mismatch")
        if str(manifest.get("hypothesis_set_digest")) != hyp_digest:
            raise PermissionError("CRITIC_REVIEW_REFUSED: manifest.hypothesis_set_digest mismatch")
        if str(manifest.get("experiment_spec_digest")) != spec_digest:
            raise PermissionError("CRITIC_REVIEW_REFUSED: manifest.experiment_spec_digest mismatch")
        if str(manifest.get("protocol_digest")) != spec_protocol_digest:
            raise PermissionError("CRITIC_REVIEW_REFUSED: manifest.protocol_digest mismatch")
        if str(manifest.get("evidence_bundle_digest")) != bundle_digest:
            raise PermissionError("CRITIC_REVIEW_REFUSED: manifest.evidence_bundle_digest mismatch")
        if str(manifest.get("evidence_bundle_provenance_digest")) != str(evidence_bundle["provenance_digest"]):
            raise PermissionError("CRITIC_REVIEW_REFUSED: manifest.evidence_bundle_provenance_digest mismatch")

        # Verify manifest internal self-digest AND binding to signed telemetry_envelope.execution_request_digest
        manifest_unsigned = {k: v for k, v in manifest.items() if k != "execution_request_digest"}
        recomputed_req_digest = jcs_sha256(manifest_unsigned)
        if (
            str(manifest.get("execution_request_digest")) != recomputed_req_digest
            or str(telemetry_envelope.get("execution_request_digest")) != recomputed_req_digest
        ):
            raise PermissionError("CRITIC_REVIEW_REFUSED: manifest.execution_request_digest mismatch")

        # Verify authenticated SourceActorProvenance v1 & ExecutionRecordingProvenance v1 (P2-2: zero raw caller actor IDs!)
        try:
            derived_source_actors, src_prov_digest = _verify_source_actor_provenance_at(
                source_actor_provenance=source_actor_provenance,
                evidence_bundle=evidence_bundle,
                trust_bundle=self.trust_bundle,
                expected_evidence_bundle_digest=bundle_digest,
                trusted_clock_dt=start_dt,
                expected_issuer_agent_id=expected_provenance_issuer_id,
                max_future_skew_s=self.policy.max_future_skew_s,
                require_production_crypto=self._require_production_crypto,
            )
            rcpt_digest_pre = w5_val.canonical_contract_digest(execution_receipt)
            prov_sha_pre = hashlib.sha256(raw_provenance_receipt.encode("utf-8")).hexdigest()
            derived_recording_actor, rec_prov_digest = _verify_execution_recording_provenance_at(
                recording_provenance=recording_provenance,
                execution_receipt=execution_receipt,
                trust_bundle=self.trust_bundle,
                expected_execution_receipt_digest=rcpt_digest_pre,
                expected_provenance_receipt_sha256=prov_sha_pre,
                trusted_clock_dt=start_dt,
                expected_issuer_agent_id=expected_provenance_issuer_id,
                max_cross_domain_clock_skew_s=self.policy.max_cross_domain_clock_skew_s,
                max_future_skew_s=self.policy.max_future_skew_s,
                require_production_crypto=self._require_production_crypto,
            )
        except Exception as exc:
            raise PermissionError(f"CRITIC_REVIEW_REFUSED: actor_provenance_verification_failed: {exc}") from exc

        self._check_identity_independence(
            research_task=research_task,
            hypothesis_set=hypothesis_set,
            evidence_bundle=evidence_bundle,
            raw_provenance_receipt=raw_provenance_receipt,
            expected_executor_id=expected_executor_id,
            expected_attestor_id=expected_attestor_id,
            expected_provenance_issuer_id=expected_provenance_issuer_id,
            author_id=author_id,
            issued_by=issued_by,
            recording_actor_id=derived_recording_actor,
            source_actor_ids=derived_source_actors,
        )

        # 1. CRITIC_CHK_01_S3_DAG: Independent re-verification of full W5-S3 Receipt DAG + artifact bytes!
        try:
            verified_dag = verify_execution_receipt_dag(
                execution_receipt=execution_receipt,
                raw_provenance_receipt=raw_provenance_receipt,
                telemetry_envelope=telemetry_envelope,
                trust_bundle=self.trust_bundle.s3_trust_bundle,
                reference_time=start_ts,
                expected_project_id=proj_id,
                expected_experiment_id=exp_id,
                expected_executor_id=expected_executor_id,
                expected_attestor_id=expected_attestor_id,
                expected_provenance_issuer_id=expected_provenance_issuer_id,
                expected_experiment_spec_digest=spec_digest,
                expected_protocol_digest=spec_protocol_digest,
                expected_tool_registry_digest=str(manifest["tool_registry_digest"]),
                expected_authorization_digest=expected_authorization_digest,
                expected_input_digest=str(manifest["dataset_fingerprint"]),
                expected_input_artifacts=input_artifacts,
                expected_output_artifacts=output_artifacts if telemetry_envelope.get("execution_succeeded") is True else None,
                require_production_crypto=self._require_production_crypto,
            )
        except Exception as exc:
            raise PermissionError(f"CRITIC_REVIEW_REFUSED: CRITIC_CHK_01_S3_DAG failed: {exc}") from exc

        # 2. CRITIC_CHK_02_EXECUTION_OUTCOME: Failed/crashed/timed-out sandbox -> CRITIC_REVIEW_REFUSED (NO CriticReport!)
        if (
            verified_dag.execution_succeeded is not True
            or verified_dag.exit_status != 0
            or verified_dag.termination_reason != "COMPLETED"
        ):
            raise PermissionError(
                "CRITIC_REVIEW_REFUSED: non_interpretable_execution "
                f"(termination_reason={verified_dag.termination_reason!r}, "
                f"exit_status={verified_dag.exit_status}, execution_succeeded={verified_dag.execution_succeeded})"
            )

        # Both pre-review integrity gates passed!
        check_results: dict[str, str] = {
            "CRITIC_CHK_01_S3_DAG": "PASS",
            "CRITIC_CHK_02_EXECUTION_OUTCOME": "PASS",
        }
        protocol_findings: list[str] = []
        confounders: list[str] = []
        overclaim_findings: list[str] = []
        negative_control_evaluated = False
        out_of_distribution_detected = False

        # 3. CRITIC_CHK_03_PROTOCOL_METRICS
        metrics_output: dict[str, Any] | None = None
        spec_metrics = list(experiment_spec["metrics"])
        primary_metrics = [m for m in spec_metrics if m.get("primary") is True]
        metric_by_id: dict[str, Mapping[str, Any]] = {}
        metric_by_name: dict[str, Mapping[str, Any]] = {}
        chk03_ok = True

        # Check tool/seed/dataset alignment against ExperimentSpec & Manifest
        rcpt_tool = execution_receipt["tool_identity"]
        rcpt_env = execution_receipt["environment_manifest"]
        if (
            rcpt_tool["tool_id"] != manifest["tool_id"]
            or rcpt_tool["version"] != manifest["tool_version"]
            or rcpt_tool["code_revision"] != manifest["tool_code_revision"]
        ):
            chk03_ok = False
            protocol_findings.append("CRITIC_CHK_03: execution_receipt.tool_identity disagrees with binding manifest")
        if rcpt_env.get("seed") != experiment_spec.get("seed"):
            chk03_ok = False
            protocol_findings.append(
                f"CRITIC_CHK_03: executed seed {rcpt_env.get('seed')!r} != spec seed {experiment_spec.get('seed')!r}"
            )
        verified_input_digest = str(execution_receipt["input_digest"])
        verified_output_digest = str(execution_receipt["output_digest"])
        if verified_input_digest != experiment_spec["dataset_fingerprint"]:
            chk03_ok = False
            protocol_findings.append("CRITIC_CHK_03: input_digest != experiment_spec.dataset_fingerprint")

        if len(primary_metrics) < 1:
            chk03_ok = False
            protocol_findings.append("CRITIC_CHK_03: ExperimentSpec has zero primary=true metrics")

        for m in spec_metrics:
            mid = str(m["metric_id"])
            mname = str(m["name"])
            if mname in metric_by_name:
                chk03_ok = False
                protocol_findings.append(f"CRITIC_CHK_03: duplicate metric name in ExperimentSpec: {mname!r}")
            metric_by_id[mid] = m
            metric_by_name[mname] = m

        obs_metric_by_id: dict[str, dict[str, Any]] = {}
        try:
            metrics_output = _extract_verified_metrics_output(
                output_artifacts,
                experiment_spec=experiment_spec,
            )
        except Exception as exc:
            chk03_ok = False
            protocol_findings.append(f"CRITIC_CHK_03: structured metrics output invalid or missing ({exc})")

        if metrics_output is not None:
            obs_metric_by_id = {m["metric_id"]: m for m in metrics_output["metrics"]}
            if set(obs_metric_by_id.keys()) != set(metric_by_id.keys()):
                chk03_ok = False
                protocol_findings.append(
                    "CRITIC_CHK_03: observed metrics do not match ExperimentSpec.metrics 1-to-1"
                )
            else:
                for mid, spec_m in metric_by_id.items():
                    obs_m = obs_metric_by_id[mid]
                    if obs_m["name"] != spec_m["name"] or obs_m["unit"] != spec_m["unit"]:
                        chk03_ok = False
                        protocol_findings.append(
                            f"CRITIC_CHK_03: metric {mid!r} name/unit mismatch between spec and output"
                        )
        check_results["CRITIC_CHK_03_PROTOCOL_METRICS"] = "PASS" if chk03_ok else "FAIL"

        # 4. CRITIC_CHK_04_CONTROLS (Unconditional >=1 primary metric, >=1 negative_control, bidirectional mapping, directional_gain)
        chk04_ok = True
        spec_controls = list(experiment_spec["controls"])
        neg_controls = [c for c in spec_controls if c.get("control_kind") == "negative_control"]
        spec_control_ids = {str(c["control_id"]) for c in spec_controls}

        if len(primary_metrics) < 1:
            chk04_ok = False
            protocol_findings.append("CRITIC_CHK_04: zero primary=true metrics; cannot evaluate controls")
        if len(neg_controls) < 1:
            chk04_ok = False
            protocol_findings.append(
                "CRITIC_CHK_04: ExperimentSpec has zero negative_control entries (unconditionally required)"
            )

        # Bidirectional success_criteria[].metric <-> ExperimentSpec.metrics[primary=true].name binding
        criteria_by_metric_id: dict[str, list[Mapping[str, Any]]] = {}
        metric_direction: dict[str, str] = {}
        metric_eq_target: dict[str, float] = {}
        primary_ids = {str(m["metric_id"]) for m in primary_metrics}

        for crit in research_task["success_criteria"]:
            cm_name = str(crit["metric"])
            spec_m = metric_by_name.get(cm_name)
            if spec_m is None:
                chk04_ok = False
                protocol_findings.append(
                    f"CRITIC_CHK_04: success_criterion {crit['criterion_id']!r} targets unknown metric {cm_name!r}"
                )
                continue
            mid = str(spec_m["metric_id"])
            if spec_m.get("primary") is not True:
                chk04_ok = False
                protocol_findings.append(
                    f"CRITIC_CHK_04: success_criterion {crit['criterion_id']!r} targets secondary (primary=false) metric {cm_name!r}"
                )
                continue
            cdir = str(crit["direction"])
            if cdir not in {"gte", "lte", "eq"}:
                chk04_ok = False
                protocol_findings.append(f"CRITIC_CHK_04: unsupported direction {cdir!r}")
                continue
            if mid in metric_direction and metric_direction[mid] != cdir:
                chk04_ok = False
                protocol_findings.append(
                    f"CRITIC_CHK_04: conflicting success_criteria directions for metric {cm_name!r}: "
                    f"{metric_direction[mid]!r} vs {cdir!r}"
                )
                continue
            metric_direction[mid] = cdir
            if cdir == "eq":
                thr = float(crit["threshold"])
                if mid in metric_eq_target and metric_eq_target[mid] != thr:
                    chk04_ok = False
                    protocol_findings.append(
                        f"CRITIC_CHK_04: conflicting eq targets for metric {cm_name!r}: "
                        f"{metric_eq_target[mid]} vs {thr}"
                    )
                    continue
                metric_eq_target[mid] = thr
            criteria_by_metric_id.setdefault(mid, []).append(crit)

        for pm in primary_metrics:
            mid = str(pm["metric_id"])
            if mid not in criteria_by_metric_id:
                chk04_ok = False
                protocol_findings.append(
                    f"CRITIC_CHK_04: primary metric {pm['name']!r} ({mid}) has no pre-declared ResearchTask.success_criteria"
                )

        if metrics_output is None:
            chk04_ok = False
        else:
            ctrl_obs_map: dict[tuple[str, str], dict[str, Any]] = {}
            observed_ctrl_ids: set[str] = set()
            for co in metrics_output["control_observations"]:
                cid = co["control_id"]
                mid = co["metric_id"]
                if cid not in spec_control_ids:
                    chk04_ok = False
                    protocol_findings.append(f"CRITIC_CHK_04: dangling control_id {cid!r} in control_observations")
                    continue
                if mid not in metric_by_id:
                    chk04_ok = False
                    protocol_findings.append(f"CRITIC_CHK_04: dangling metric_id {mid!r} in control_observations")
                    continue
                if co["unit"] != metric_by_id[mid]["unit"]:
                    chk04_ok = False
                    protocol_findings.append(
                        f"CRITIC_CHK_04: unit mismatch for control {cid!r}/metric {mid!r}: "
                        f"{co['unit']!r} != {metric_by_id[mid]['unit']!r}"
                    )
                    continue
                ctrl_obs_map[(cid, mid)] = co
                observed_ctrl_ids.add(cid)

            # Every declared control (including baseline_control, etc.) must have at least one observation
            for cid in sorted(spec_control_ids):
                if cid not in observed_ctrl_ids:
                    chk04_ok = False
                    protocol_findings.append(f"CRITIC_CHK_04: declared control {cid!r} has no observed value")

            # Every (negative_control, primary_metric) pair must exist and exceed min_control_margin
            if len(neg_controls) >= 1 and len(primary_ids) >= 1:
                all_pairs_evaluated = True
                for nc in neg_controls:
                    nc_id = str(nc["control_id"])
                    for pm in primary_metrics:
                        mid = str(pm["metric_id"])
                        co = ctrl_obs_map.get((nc_id, mid))
                        obs_m = obs_metric_by_id.get(mid)
                        cdir = metric_direction.get(mid)
                        if co is None or obs_m is None or cdir is None:
                            all_pairs_evaluated = False
                            chk04_ok = False
                            protocol_findings.append(
                                f"CRITIC_CHK_04: missing observation for negative_control={nc_id!r}, primary_metric={mid!r}"
                            )
                            continue
                        p_val = float(obs_m["value"])
                        c_val = float(co["observed_value"])
                        if cdir == "gte":
                            gain = p_val - c_val
                        elif cdir == "lte":
                            gain = c_val - p_val
                        else:  # cdir == "eq"
                            target = metric_eq_target[mid]
                            gain = abs(c_val - target) - abs(p_val - target)
                        if gain <= self.policy.min_control_margin:
                            chk04_ok = False
                            confounders.append(
                                f"CRITIC_CHK_04: negative_control {nc_id!r} on {pm['name']!r} ({cdir}) failed: "
                                f"directional_gain={gain:.6f} <= min_control_margin={self.policy.min_control_margin:.6f} {pm['unit']}"
                            )
                negative_control_evaluated = all_pairs_evaluated
        check_results["CRITIC_CHK_04_CONTROLS"] = "PASS" if chk04_ok else "FAIL"

        # 5. CRITIC_CHK_05_CONFOUNDERS (P1-3: never assume split_leakage_detected=False when unreported!)
        chk05_ok = True
        chk05_abstain = False
        if metrics_output is None:
            chk05_ok = False
        else:
            leak_val = metrics_output["split_leakage_detected"]
            if leak_val is None:
                chk05_abstain = True
                confounders.append(
                    "CRITIC_CHK_05_CONFOUNDERS_ABSTAIN: split_leakage_detected not reported in execution output"
                )
            elif leak_val is True:
                chk05_ok = False
                confounders.append("CRITIC_CHK_05: split_leakage_detected=True in execution output")
            if metrics_output["holdout_count"] < self.policy.min_holdout_samples:
                chk05_ok = False
                confounders.append(
                    f"CRITIC_CHK_05: insufficient holdout support ({metrics_output['holdout_count']} < {self.policy.min_holdout_samples})"
                )
            if len(evidence_bundle["independence_groups"]) < self.policy.min_independence_groups:
                chk05_ok = False
                confounders.append(
                    f"CRITIC_CHK_05: insufficient independent evidence groups "
                    f"({len(evidence_bundle['independence_groups'])} < {self.policy.min_independence_groups})"
                )
            if (
                metrics_output["causal_claim_type"] == "interventional"
                and experiment_spec["protocol"]["design_type"] != "interventional"
            ):
                chk05_ok = False
                confounders.append(
                    f"CRITIC_CHK_05: interventional causal claim unsupported by {experiment_spec['protocol']['design_type']!r} design"
                )
        if not chk05_ok:
            check_results["CRITIC_CHK_05_CONFOUNDERS"] = "FAIL"
        elif chk05_abstain:
            check_results["CRITIC_CHK_05_CONFOUNDERS"] = "ABSTAIN"
        else:
            check_results["CRITIC_CHK_05_CONFOUNDERS"] = "PASS"

        # 6. CRITIC_CHK_06_OOD_SUPPORT (W5-C20 + P1-3 -> ABSTAIN when OOD OR when OOD/observed_domains are unreported!)
        allowed_domains = set(research_task["scope"]["domains"])
        if metrics_output is None:
            check_results["CRITIC_CHK_06_OOD_SUPPORT"] = "FAIL"
        else:
            ood_val = metrics_output["out_of_distribution"]
            raw_obs_domains = metrics_output["observed_domains"]
            if ood_val is None or raw_obs_domains is None:
                check_results["CRITIC_CHK_06_OOD_SUPPORT"] = "ABSTAIN"
                missing_bits: list[str] = []
                if ood_val is None:
                    missing_bits.append("out_of_distribution=unreported")
                if raw_obs_domains is None:
                    missing_bits.append("observed_domains=unreported")
                if metrics_output["holdout_count"] == 0:
                    out_of_distribution_detected = True
                    missing_bits.append("degenerate_holdout_count=0")
                confounders.append(f"CRITIC_CHK_06_OOD_ABSTAIN: {', '.join(missing_bits)}")
            else:
                obs_domains = set(raw_obs_domains)
                unsupported_domains = sorted(obs_domains - allowed_domains)
                if ood_val or unsupported_domains or metrics_output["holdout_count"] == 0:
                    out_of_distribution_detected = True
                    check_results["CRITIC_CHK_06_OOD_SUPPORT"] = "ABSTAIN"
                    reason_bits: list[str] = []
                    if ood_val:
                        reason_bits.append("out_of_distribution=True")
                    if unsupported_domains:
                        reason_bits.append(f"unsupported_domains={unsupported_domains!r}")
                    if metrics_output["holdout_count"] == 0:
                        reason_bits.append("degenerate_holdout_count=0")
                    confounders.append(f"CRITIC_CHK_06_OOD_ABSTAIN: {', '.join(reason_bits)}")
                else:
                    check_results["CRITIC_CHK_06_OOD_SUPPORT"] = "PASS"

        # 7. CRITIC_CHK_07_OVERCLAIM (Conjunctive AND evaluation of all criteria across gte/lte/eq + no fact overclaim)
        chk07_ok = True
        if metrics_output is None or not criteria_by_metric_id:
            chk07_ok = False
        else:
            if metrics_output["claimed_epistemic_status"] == "fact":
                chk07_ok = False
                overclaim_findings.append(
                    "CRITIC_CHK_07: unverified hypothesis cannot be claimed with epistemic_status='fact' (W5-C15)"
                )
            for mid, crit_list in sorted(criteria_by_metric_id.items()):
                obs_m = obs_metric_by_id.get(mid)
                if obs_m is None:
                    chk07_ok = False
                    overclaim_findings.append(f"CRITIC_CHK_07: missing observed primary metric {mid!r}")
                    continue
                val = float(obs_m["value"])
                for crit in crit_list:
                    cdir = str(crit["direction"])
                    thr = float(crit["threshold"])
                    cid_str = str(crit["criterion_id"])
                    if cdir == "gte" and not (val >= thr):
                        chk07_ok = False
                        overclaim_findings.append(
                            f"CRITIC_CHK_07: criterion {cid_str!r} failed ({obs_m['name']}={val:.6f} < {thr:.6f})"
                        )
                    elif cdir == "lte" and not (val <= thr):
                        chk07_ok = False
                        overclaim_findings.append(
                            f"CRITIC_CHK_07: criterion {cid_str!r} failed ({obs_m['name']}={val:.6f} > {thr:.6f})"
                        )
                    elif cdir == "eq" and not (abs(val - thr) <= self.policy.eq_tolerance):
                        chk07_ok = False
                        overclaim_findings.append(
                            f"CRITIC_CHK_07: criterion {cid_str!r} failed "
                            f"(|{obs_m['name']}({val:.6f}) - {thr:.6f}| > eq_tolerance={self.policy.eq_tolerance:.6f})"
                        )
        check_results["CRITIC_CHK_07_OVERCLAIM"] = "PASS" if chk07_ok else "FAIL"

        # Determine deterministic recommendation
        failed_checks = sorted(k for k, v in check_results.items() if v == "FAIL")
        abstained_checks = sorted(k for k, v in check_results.items() if v == "ABSTAIN")

        if failed_checks:
            if (
                check_results["CRITIC_CHK_03_PROTOCOL_METRICS"] == "FAIL"
                or check_results["CRITIC_CHK_07_OVERCLAIM"] == "FAIL"
                or protocol_findings
            ):
                recommendation = "REJECT"
            else:
                recommendation = "CHALLENGE"
        elif abstained_checks:
            recommendation = "ABSTAIN"
        else:
            assert not protocol_findings and not confounders and not overclaim_findings
            recommendation = "APPROVE_FOR_VERIFICATION"

        # Atomic pre-sign trusted clock, causal ordering (finished_at <= recorded_at <= reviewed_at), and revocation re-check!
        reviewed_ts, reviewed_dt = self._read_trusted_clock()
        finished_dt = _parse_iso_utc(str(execution_receipt["finished_at"]), "execution_receipt.finished_at")
        if (finished_dt - reviewed_dt).total_seconds() > self.policy.max_cross_domain_clock_skew_s:
            raise PermissionError(
                f"CRITIC_REVIEW_REFUSED: causal_timestamp_violation "
                f"(reviewed_at={reviewed_ts} precedes finished_at={execution_receipt['finished_at']})"
            )
        recorded_dt = _parse_iso_utc(str(recording_provenance["recorded_at"]), "recording_provenance.recorded_at")
        if (recorded_dt - reviewed_dt).total_seconds() > self.policy.max_cross_domain_clock_skew_s:
            raise PermissionError(
                f"CRITIC_REVIEW_REFUSED: recording_provenance_causal_violation "
                f"(recorded_at={recording_provenance['recorded_at']} postdates reviewed_at={reviewed_ts})"
            )
        self.trust_bundle.assert_fresh_and_authenticated(
            reference_time=reviewed_ts,
            pinned_trust_root_pubkeys=self._pinned_roots,
            min_bundle_epoch=self._min_bundle_epoch,
            min_revocation_seq=self._min_revocation_seq,
            max_future_skew_seconds=self.policy.max_future_skew_s,
            require_production_crypto=self._require_production_crypto,
        )
        self.trust_bundle.resolve_critic_pubkey(
            critic_id=self.reviewer_identity,
            key_id=self.critic_key_id,
            critic_report_id=critic_report_id,
        )

        # Build & schema-validate frozen CriticReport v1 (additionalProperties=false)
        critic_report: dict[str, Any] = {
            "contract": "factory.w5.critic-report",
            "contract_version": 1,
            "critic_report_id": critic_report_id,
            "execution_id": str(execution_receipt["execution_id"]),
            "project_id": proj_id,
            "reviewer_identity": self.reviewer_identity,
            "protocol_findings": list(protocol_findings),
            "confounders": list(confounders),
            "overclaim_findings": list(overclaim_findings),
            "recommendation": recommendation,
            "reviewed_at": reviewed_ts,
        }
        w5_val.require_valid_w5_contract(critic_report)

        report_jcs_sha = jcs_sha256(critic_report)
        report_canon_sha = w5_val.canonical_contract_digest(critic_report)
        receipt_digest = verified_dag.execution_receipt_digest
        prov_sha = verified_dag.provenance_receipt_sha256
        telem_digest = verified_dag.telemetry_envelope_sha256

        unsigned_env: dict[str, Any] = {
            "contract": "factory.w5.critic-review-envelope",
            "contract_version": 1,
            "envelope_id": f"CRE-{critic_report_id}",
            "project_id": proj_id,
            "research_task_id": task_id,
            "research_task_digest": task_digest,
            "hypothesis_id": hyp_id,
            "hypothesis_set_digest": hyp_digest,
            "experiment_id": exp_id,
            "execution_id": str(execution_receipt["execution_id"]),
            "execution_request_digest": recomputed_req_digest,
            "critic_report_id": critic_report_id,
            "critic_report_jcs_sha256": report_jcs_sha,
            "critic_report_canonical_sha256": report_canon_sha,
            "experiment_spec_digest": spec_digest,
            "protocol_digest": spec_protocol_digest,
            "evidence_bundle_digest": bundle_digest,
            "execution_receipt_digest": receipt_digest,
            "provenance_receipt_sha256": prov_sha,
            "telemetry_envelope_digest": telem_digest,
            "input_digest": verified_input_digest,
            "output_digest": verified_output_digest,
            "recording_actor_id": derived_recording_actor,
            "recording_provenance_digest": rec_prov_digest,
            "source_actor_ids": list(derived_source_actors),
            "source_actor_provenance_digest": src_prov_digest,
            "critic_policy_digest": self.policy.digest(),
            "critic_code_revision": self.critic_code_revision,
            "evaluator_kind": self.evaluator_kind,
            "evaluator_config_digest": self.evaluator_config_digest,
            "reviewer_identity": self.reviewer_identity,
            "recommendation": recommendation,
            "reviewed_at": reviewed_ts,
            "checks_executed": list(CANONICAL_CRITIC_CHECKS),
            "check_results": {k: check_results[k] for k in CANONICAL_CRITIC_CHECKS},
            "failed_check_ids": failed_checks,
            "abstained_check_ids": abstained_checks,
            "negative_control_evaluated": negative_control_evaluated,
            "out_of_distribution_detected": out_of_distribution_detected,
            "trust_tier": self.policy.trust_tier,
            "external_anti_rollback": self.policy.external_anti_rollback,
            "trust_bundle_version": self.trust_bundle.trust_bundle_version,
            "trust_bundle_epoch": self.trust_bundle.trust_bundle_epoch,
            "revocation_snapshot_seq": self.trust_bundle.revocation_snapshot_seq,
            "signature_algorithm": "Ed25519",
            "critic_key_id": self.critic_key_id,
        }
        sig_payload = _domain_signing_bytes(DOMAIN_CRITIC_REVIEW_ENVELOPE_V1, unsigned_env)
        sig_hex = _ed25519_sign_payload(
            self._critic_priv, sig_payload, require_production_crypto=self._require_production_crypto
        )
        envelope = dict(unsigned_env)
        envelope["signature"] = sig_hex
        envelope_digest = jcs_sha256(envelope)

        return CriticReviewResult(
            critic_report=critic_report,
            critic_review_envelope=envelope,
            critic_report_jcs_sha256=report_jcs_sha,
            critic_report_canonical_sha256=report_canon_sha,
            critic_review_envelope_digest=envelope_digest,
            verified_s3_dag=verified_dag,
            proposed_transition="T07_EXECUTED_TO_CRITIC_REVIEWED",
            state_committed=False,
        )


# ---------------------------------------------------------------------------
# 5. Independent T07 Critic Review Verifier (Used by Orchestrator & Gate)
# ---------------------------------------------------------------------------


class CriticReviewVerifier:
    """Fail-closed T07 Critic Review Verifier using strictly internal trusted clock & bounded skew policy."""

    def __init__(
        self,
        *,
        trust_bundle: W5S4TrustBundle,
        pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
        clock: Callable[[], str] = _utc_now_iso,
        min_bundle_epoch: int = 1,
        min_revocation_seq: int = 1,
        max_cross_domain_clock_skew_s: float = 0.0,
        max_future_skew_s: float = _MAX_ALLOWED_FUTURE_SKEW_S,
        require_production_crypto: bool = False,
    ) -> None:
        if not isinstance(trust_bundle, W5S4TrustBundle):
            raise TypeError("trust_bundle must be a W5S4TrustBundle instance")
        if not callable(clock):
            raise TypeError("clock must be a callable returning an RFC 3339 UTC timestamp")
        skew_cross = _validate_finite_num(max_cross_domain_clock_skew_s, "max_cross_domain_clock_skew_s", allow_zero=True)
        if skew_cross > _MAX_ALLOWED_CROSS_DOMAIN_SKEW_S:
            raise ValueError(
                f"max_cross_domain_clock_skew_s must be <= {_MAX_ALLOWED_CROSS_DOMAIN_SKEW_S} seconds per W5-S4-0"
            )
        skew_fut = _validate_finite_num(max_future_skew_s, "max_future_skew_s", allow_zero=True)
        if skew_fut > _MAX_ALLOWED_FUTURE_SKEW_S:
            raise ValueError(
                f"max_future_skew_s must be <= {_MAX_ALLOWED_FUTURE_SKEW_S} seconds per W5-S4-0"
            )
        self.trust_bundle = trust_bundle
        self._pinned_roots = _freeze_root_key_map(pinned_trust_root_pubkeys, "pinned_trust_root_pubkeys")
        self._clock = clock
        self._min_bundle_epoch = _validate_positive_int(min_bundle_epoch, "min_bundle_epoch")
        self._min_revocation_seq = _validate_positive_int(min_revocation_seq, "min_revocation_seq")
        self._max_cross_domain_clock_skew_s = skew_cross
        self._max_future_skew_s = skew_fut
        self._require_production_crypto = bool(require_production_crypto)
        self._last_clock_dt: datetime | None = None

    def _read_trusted_clock(self) -> tuple[str, datetime]:
        """Read internal trusted verifier clock fail-closed, rejecting errors, naive timestamps, and regression."""
        try:
            raw = self._clock()
        except Exception as exc:
            raise RuntimeError(f"trusted_clock_unavailable: Verifier clock failed: {exc}") from exc
        if not isinstance(raw, str) or not raw.strip():
            raise RuntimeError(f"trusted_clock_unavailable: Verifier clock returned invalid value {raw!r}")
        ts = raw.strip()
        dt = _parse_iso_utc(ts, "verifier_clock")
        if self._last_clock_dt is not None and dt < self._last_clock_dt:
            raise PermissionError(
                f"clock_regression: Verifier trusted clock moved backwards ({ts} < {self._last_clock_dt.isoformat()})"
            )
        self._last_clock_dt = dt
        return ts, dt

    def verify(
        self,
        *,
        critic_report: Mapping[str, Any],
        critic_review_envelope: Mapping[str, Any] | None,
        research_task: Mapping[str, Any],
        hypothesis_set: Mapping[str, Any],
        evidence_bundle: Mapping[str, Any],
        manifest: Mapping[str, Any],
        execution_receipt: Mapping[str, Any],
        raw_provenance_receipt: str,
        telemetry_envelope: Mapping[str, Any],
        source_actor_provenance: Mapping[str, Any],
        recording_provenance: Mapping[str, Any],
        expected_project_id: str,
        expected_experiment_id: str,
        expected_execution_id: str,
        expected_experiment_spec_digest: str,
        expected_protocol_digest: str,
        expected_evidence_bundle_digest: str,
        expected_execution_receipt_digest: str,
        expected_provenance_receipt_sha256: str,
        expected_telemetry_envelope_digest: str,
        expected_input_digest: str,
        expected_output_digest: str,
        expected_finished_at: str,
        expected_critic_policy_digest: str,
        expected_critic_code_revision: str,
        expected_evaluator_config_digest: str,
        expected_research_task_id: str | None = None,
        expected_hypothesis_id: str | None = None,
        expected_prebound_critic_id: str | None = None,
        extra_upstream_participant_ids: tuple[str, ...] | list[str] | frozenset[str] = (),
    ) -> VerifiedCriticReviewResult:
        """Independently verify frozen CriticReport v1 + Ed25519 CriticReviewEnvelope v1 for T07 (no caller time/skew!)."""
        if critic_review_envelope is None or not isinstance(critic_review_envelope, Mapping):
            raise PermissionError(
                "missing_signed_critic_envelope: unsigned standalone CriticReport v1 is rejected fail-closed for T07"
            )

        # P1-2: Read internal trusted clock ONLY (zero caller-supplied reference_time or future skew!)
        now_ts, _ = self._read_trusted_clock()
        now_dt = self.trust_bundle.assert_fresh_and_authenticated(
            reference_time=now_ts,
            pinned_trust_root_pubkeys=self._pinned_roots,
            min_bundle_epoch=self._min_bundle_epoch,
            min_revocation_seq=self._min_revocation_seq,
            max_future_skew_seconds=self._max_future_skew_s,
            require_production_crypto=self._require_production_crypto,
        )

        # 1. Validate frozen CriticReport v1 & cryptographically-bound upstream S3 DAG artifacts (P2-2)
        w5_val = _load_w5_contract_validator()
        w5_val.require_valid_w5_contract(critic_report)
        for cname, doc in (
            ("research_task", research_task),
            ("hypothesis_set", hypothesis_set),
            ("evidence_bundle", evidence_bundle),
            ("execution_receipt", execution_receipt),
        ):
            try:
                w5_val.require_valid_w5_contract(doc)
            except Exception as exc:
                raise PermissionError(f"invalid_upstream_dag_artifact: {cname} invalid: {exc}") from exc
        if not isinstance(manifest, Mapping) or not isinstance(telemetry_envelope, Mapping):
            raise PermissionError("upstream_dag_mismatch: manifest and telemetry_envelope must be JSON objects")

        # Verify full cryptographic digest chain:
        #   expected_telemetry_envelope_digest == jcs_sha256(telemetry_envelope)
        #     -> telemetry_envelope.execution_request_digest == manifest.execution_request_digest == jcs_sha256(unsigned_manifest)
        #       -> manifest.research_task_digest == canonical_contract_digest(research_task)
        #       -> manifest.hypothesis_set_digest == canonical_contract_digest(hypothesis_set)
        #       -> manifest.evidence_bundle_digest == canonical_contract_digest(evidence_bundle) == expected_evidence_bundle_digest
        #       -> manifest.experiment_spec_digest == expected_experiment_spec_digest == telemetry_envelope.experiment_spec_digest
        #       -> manifest.protocol_digest == expected_protocol_digest == telemetry_envelope.protocol_digest
        actual_telem_digest = jcs_sha256(telemetry_envelope)
        if actual_telem_digest != expected_telemetry_envelope_digest:
            raise PermissionError(
                "upstream_dag_mismatch: telemetry_envelope JCS SHA-256 != expected_telemetry_envelope_digest"
            )
        manifest_unsigned = {k: v for k, v in manifest.items() if k != "execution_request_digest"}
        recomputed_req_digest = jcs_sha256(manifest_unsigned)
        if (
            str(manifest.get("execution_request_digest")) != recomputed_req_digest
            or str(telemetry_envelope.get("execution_request_digest")) != recomputed_req_digest
        ):
            raise PermissionError(
                "upstream_dag_mismatch: manifest execution_request_digest != telemetry_envelope.execution_request_digest"
            )
        actual_task_digest = w5_val.canonical_contract_digest(research_task)
        if str(manifest.get("research_task_digest")) != actual_task_digest:
            raise PermissionError("upstream_dag_mismatch: research_task digest != manifest.research_task_digest")
        actual_hyp_digest = w5_val.canonical_contract_digest(hypothesis_set)
        if str(manifest.get("hypothesis_set_digest")) != actual_hyp_digest:
            raise PermissionError("upstream_dag_mismatch: hypothesis_set digest != manifest.hypothesis_set_digest")
        actual_bundle_digest = w5_val.canonical_contract_digest(evidence_bundle)
        if (
            actual_bundle_digest != expected_evidence_bundle_digest
            or str(manifest.get("evidence_bundle_digest")) != actual_bundle_digest
        ):
            raise PermissionError("upstream_dag_mismatch: evidence_bundle digest != manifest/expected digest")
        if str(manifest.get("evidence_bundle_provenance_digest")) != str(evidence_bundle["provenance_digest"]):
            raise PermissionError("upstream_dag_mismatch: manifest.evidence_bundle_provenance_digest mismatch")
        if (
            str(manifest.get("experiment_spec_digest")) != expected_experiment_spec_digest
            or str(telemetry_envelope.get("experiment_spec_digest")) != expected_experiment_spec_digest
        ):
            raise PermissionError("upstream_dag_mismatch: experiment_spec_digest mismatch across manifest/telemetry")
        if (
            str(manifest.get("protocol_digest")) != expected_protocol_digest
            or str(telemetry_envelope.get("protocol_digest")) != expected_protocol_digest
        ):
            raise PermissionError("upstream_dag_mismatch: protocol_digest mismatch across manifest/telemetry")

        actual_rcpt_digest = w5_val.canonical_contract_digest(execution_receipt)
        if actual_rcpt_digest != expected_execution_receipt_digest:
            raise PermissionError("upstream_dag_mismatch: execution_receipt digest != expected_execution_receipt_digest")
        if not isinstance(raw_provenance_receipt, str) or not raw_provenance_receipt:
            raise PermissionError("upstream_dag_mismatch: raw_provenance_receipt must be non-empty UTF-8 string")
        actual_prov_sha = hashlib.sha256(raw_provenance_receipt.encode("utf-8")).hexdigest()
        if actual_prov_sha != expected_provenance_receipt_sha256:
            raise PermissionError(
                "upstream_dag_mismatch: raw_provenance_receipt SHA-256 != expected_provenance_receipt_sha256"
            )
        prov_doc = parse_strict_json(raw_provenance_receipt)
        if not isinstance(prov_doc, Mapping):
            raise PermissionError("upstream_dag_mismatch: raw_provenance_receipt is not a JSON object")
        prov_ev_payload = prov_doc.get("evidence_payload")
        if (
            not isinstance(prov_ev_payload, Mapping)
            or prov_ev_payload.get("execution_telemetry_envelope_sha256") != actual_telem_digest
        ):
            raise PermissionError(
                "upstream_dag_mismatch: provenance receipt does not bind telemetry_envelope SHA-256"
            )
        if execution_receipt.get("evidence_provenance_receipt_sha256") != actual_prov_sha:
            raise PermissionError(
                "upstream_dag_mismatch: execution_receipt does not bind provenance receipt SHA-256"
            )

        if (
            str(research_task["project_id"]) != expected_project_id
            or str(hypothesis_set["project_id"]) != expected_project_id
            or str(evidence_bundle["project_id"]) != expected_project_id
            or str(manifest.get("project_id")) != expected_project_id
            or str(execution_receipt["project_id"]) != expected_project_id
            or str(telemetry_envelope.get("project_id")) != expected_project_id
            or str(manifest.get("experiment_id")) != expected_experiment_id
            or str(execution_receipt["experiment_id"]) != expected_experiment_id
            or str(telemetry_envelope.get("experiment_id")) != expected_experiment_id
            or str(execution_receipt["execution_id"]) != expected_execution_id
            or str(telemetry_envelope.get("execution_id")) != expected_execution_id
            or str(hypothesis_set["research_task_id"]) != str(research_task["task_id"])
            or str(manifest.get("hypothesis_id")) != str(evidence_bundle["hypothesis_id"])
        ):
            raise PermissionError("upstream_dag_mismatch: cross-project, task, experiment, or execution scope mismatch")
        if expected_research_task_id is not None and str(research_task["task_id"]) != expected_research_task_id:
            raise PermissionError("upstream_dag_mismatch: research_task.task_id != expected_research_task_id")
        if expected_hypothesis_id is not None and str(evidence_bundle["hypothesis_id"]) != expected_hypothesis_id:
            raise PermissionError("upstream_dag_mismatch: evidence_bundle.hypothesis_id != expected_hypothesis_id")

        # 2. Validate CriticReviewEnvelope v1 exact keys, types, P1-4 production guard, and P2-1 bundle metadata pinning
        _validate_exact_keys(critic_review_envelope, _CRITIC_ENVELOPE_KEYS, "critic_review_envelope")
        if (
            critic_review_envelope["contract"] != "factory.w5.critic-review-envelope"
            or critic_review_envelope["contract_version"] != 1
        ):
            raise ValueError("invalid critic_review_envelope contract/version")
        _validate_nonempty_trimmed(critic_review_envelope["envelope_id"], "critic_review_envelope.envelope_id")
        _validate_nonempty_trimmed(critic_review_envelope["research_task_id"], "critic_review_envelope.research_task_id")
        _validate_nonempty_trimmed(critic_review_envelope["hypothesis_id"], "critic_review_envelope.hypothesis_id")
        if not isinstance(critic_review_envelope["critic_report_id"], str) or not _CRITIC_REPORT_ID_RE.fullmatch(
            critic_review_envelope["critic_report_id"]
        ):
            raise ValueError(f"invalid critic_report_id in envelope: {critic_review_envelope['critic_report_id']!r}")
        if critic_review_envelope["evaluator_kind"] not in _VALID_EVALUATOR_KINDS:
            raise ValueError(f"invalid evaluator_kind: {critic_review_envelope['evaluator_kind']!r}")
        if critic_review_envelope["signature_algorithm"] != "Ed25519":
            raise PermissionError("invalid signature_algorithm in critic_review_envelope")
        if critic_review_envelope["trust_tier"] not in _VALID_TRUST_TIERS:
            raise ValueError(f"invalid trust_tier: {critic_review_envelope['trust_tier']!r}")
        if not isinstance(critic_review_envelope["external_anti_rollback"], bool):
            raise ValueError("external_anti_rollback must be boolean")
        # P1-4: Reject unverified production anti-rollback claims in W5-S4-A
        if (
            critic_review_envelope["trust_tier"] == "isolated_privileged_service"
            or critic_review_envelope["external_anti_rollback"] is True
        ):
            raise PermissionError(
                "PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE: W5-S4-A rejects envelopes claiming "
                "isolated_privileged_service or external_anti_rollback=True without external checkpoint integration"
            )
        env_tb_ver = _validate_nonempty_trimmed(critic_review_envelope["trust_bundle_version"], "trust_bundle_version")
        env_tb_epoch = _validate_positive_int(critic_review_envelope["trust_bundle_epoch"], "trust_bundle_epoch")
        env_rev_seq = _validate_positive_int(critic_review_envelope["revocation_snapshot_seq"], "revocation_snapshot_seq")
        # P2-1: Exact equality with the authenticated W5S4TrustBundle metadata
        if (
            env_tb_ver != self.trust_bundle.trust_bundle_version
            or env_tb_epoch != self.trust_bundle.trust_bundle_epoch
            or env_rev_seq != self.trust_bundle.revocation_snapshot_seq
        ):
            raise PermissionError(
                f"trust_bundle_metadata_mismatch: envelope ({env_tb_ver!r}, epoch={env_tb_epoch}, "
                f"rev_seq={env_rev_seq}) != authenticated trust_bundle "
                f"({self.trust_bundle.trust_bundle_version!r}, epoch={self.trust_bundle.trust_bundle_epoch}, "
                f"rev_seq={self.trust_bundle.revocation_snapshot_seq})"
            )
        if not isinstance(critic_review_envelope["negative_control_evaluated"], bool):
            raise ValueError("negative_control_evaluated must be boolean")
        if not isinstance(critic_review_envelope["out_of_distribution_detected"], bool):
            raise ValueError("out_of_distribution_detected must be boolean")

        env_rec_actor = validate_canonical_agent_id(
            critic_review_envelope["recording_actor_id"],
            "critic_review_envelope.recording_actor_id",
            forbid_placeholders=True,
        )
        _validate_lower_hex(
            critic_review_envelope["recording_provenance_digest"],
            _SHA256_LOWER_RE,
            "critic_review_envelope.recording_provenance_digest",
        )
        env_src_actors_raw = critic_review_envelope["source_actor_ids"]
        if not isinstance(env_src_actors_raw, list) or not env_src_actors_raw:
            raise ValueError("critic_review_envelope.source_actor_ids must be a non-empty list")
        env_src_actors = [
            validate_canonical_agent_id(s, f"critic_review_envelope.source_actor_ids[{i}]", forbid_placeholders=True)
            for i, s in enumerate(env_src_actors_raw)
        ]
        if env_src_actors != sorted(set(env_src_actors)):
            raise ValueError("critic_review_envelope.source_actor_ids must be canonical sorted unique strings")
        _validate_lower_hex(
            critic_review_envelope["source_actor_provenance_digest"],
            _SHA256_LOWER_RE,
            "critic_review_envelope.source_actor_provenance_digest",
        )

        # P2-2: Independently verify Ed25519-signed SourceActorProvenance v1 & ExecutionRecordingProvenance v1
        # against W5S4TrustBundle, EvidenceBundle (1-to-1 source_id+content_sha256) and ExecutionReceipt!
        prov_issuer_id = prov_doc.get("issuer_agent_id")
        if not isinstance(prov_issuer_id, str) or not prov_issuer_id.strip():
            raise PermissionError("upstream_dag_mismatch: provenance receipt missing 'issuer_agent_id'")
        clean_prov_issuer = validate_canonical_agent_id(
            prov_issuer_id, "provenance.issuer_agent_id", forbid_placeholders=True
        )
        derived_source_actors, src_prov_digest = _verify_source_actor_provenance_at(
            source_actor_provenance=source_actor_provenance,
            evidence_bundle=evidence_bundle,
            trust_bundle=self.trust_bundle,
            expected_evidence_bundle_digest=actual_bundle_digest,
            trusted_clock_dt=now_dt,
            expected_issuer_agent_id=clean_prov_issuer,
            max_future_skew_s=self._max_future_skew_s,
            require_production_crypto=self._require_production_crypto,
        )
        reviewed_dt_pre = _parse_iso_utc(str(critic_report["reviewed_at"]), "critic_report.reviewed_at")
        derived_recording_actor, rec_prov_digest = _verify_execution_recording_provenance_at(
            recording_provenance=recording_provenance,
            execution_receipt=execution_receipt,
            trust_bundle=self.trust_bundle,
            expected_execution_receipt_digest=actual_rcpt_digest,
            expected_provenance_receipt_sha256=actual_prov_sha,
            trusted_clock_dt=now_dt,
            expected_issuer_agent_id=clean_prov_issuer,
            reviewed_at_dt=reviewed_dt_pre,
            max_cross_domain_clock_skew_s=self._max_cross_domain_clock_skew_s,
            max_future_skew_s=self._max_future_skew_s,
            require_production_crypto=self._require_production_crypto,
        )

        reviewer_id = validate_canonical_agent_id(
            critic_review_envelope["reviewer_identity"], "reviewer_identity", forbid_placeholders=True
        )
        if critic_report["reviewer_identity"] != reviewer_id:
            raise PermissionError("reviewer_identity mismatch between CriticReport and CriticReviewEnvelope")

        # Check pre-bound critic_id from both provenance receipt AND optional caller expectation
        prov_critic = prov_doc.get("critic_id")
        if isinstance(prov_critic, str) and prov_critic.strip():
            clean_prov_critic = validate_canonical_agent_id(
                prov_critic, "provenance.critic_id", forbid_placeholders=False
            )
            if clean_prov_critic.lower() not in _FORBIDDEN_PLACEHOLDER_IDS and clean_prov_critic != reviewer_id:
                raise PermissionError(
                    f"prebound_critic_mismatch: provenance.critic_id {clean_prov_critic!r} != {reviewer_id!r}"
                )
        if expected_prebound_critic_id is not None:
            clean_prebound = validate_canonical_agent_id(
                expected_prebound_critic_id, "expected_prebound_critic_id", forbid_placeholders=False
            )
            if clean_prebound.lower() not in _FORBIDDEN_PLACEHOLDER_IDS and clean_prebound != reviewer_id:
                raise PermissionError(
                    f"prebound_critic_mismatch: expected {clean_prebound!r}, got {reviewer_id!r}"
                )

        # 3. P2-2: Independently derive ALL 8 upstream roles from cryptographically-bound S3 DAG + signed provenance + trust bundle!
        derived_upstream: dict[str, str] = {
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
            "recording_provenance.recording_actor_id": derived_recording_actor,
            "envelope.recording_actor_id": env_rec_actor,
        }
        for i, sa in enumerate(derived_source_actors):
            derived_upstream[f"source_actor_provenance.source_actor_ids[{i}]"] = sa
        for i, sa in enumerate(env_src_actors):
            derived_upstream[f"envelope.source_actor_ids[{i}]"] = sa
        for pfield in ("author_id", "executor_id", "issuer_agent_id"):
            pval = prov_doc.get(pfield)
            if not isinstance(pval, str) or not pval.strip():
                raise PermissionError(f"upstream_dag_mismatch: provenance receipt missing {pfield!r}")
            derived_upstream[f"provenance.{pfield}"] = validate_canonical_agent_id(
                pval, f"provenance.{pfield}", forbid_placeholders=False
            )
        for idx, src in enumerate(evidence_bundle.get("sources", ())):
            if isinstance(src, Mapping) and isinstance(src.get("source_id"), str) and src["source_id"].strip():
                derived_upstream[f"evidence_bundle.sources[{idx}].source_id"] = src["source_id"].strip()
        for root_id in self._pinned_roots:
            derived_upstream[f"trust_bundle.trust_root.{root_id}"] = root_id
        for auth_id in self.trust_bundle.s3_trust_bundle.pinned_authorizer_pubkeys:
            derived_upstream[f"trust_bundle.authorizer.{auth_id}"] = auth_id
        for att_id in self.trust_bundle.s3_trust_bundle.pinned_attestor_pubkeys:
            derived_upstream[f"trust_bundle.attestor.{att_id}"] = att_id
        for pi_id in self.trust_bundle.s3_trust_bundle.pinned_provenance_issuer_pubkeys:
            derived_upstream[f"trust_bundle.provenance_issuer.{pi_id}"] = pi_id
        for ver_id in self.trust_bundle.pinned_verifier_pubkeys:
            derived_upstream[f"trust_bundle.verifier.{ver_id}"] = ver_id

        reviewer_low = reviewer_id.lower()
        for role_label, other_id in derived_upstream.items():
            if reviewer_low == other_id.lower():
                raise PermissionError(
                    f"critic_identity_collision: reviewer {reviewer_id!r} collides with {role_label}={other_id!r}"
                )
        for uid in extra_upstream_participant_ids:
            clean_uid = validate_canonical_agent_id(uid, "extra_upstream_participant_id", forbid_placeholders=False)
            if reviewer_low == clean_uid.lower():
                raise PermissionError(
                    f"critic_identity_collision: reviewer {reviewer_id!r} collides with extra_upstream={clean_uid!r}"
                )

        # 4. Resolve externally pinned non-revoked Critic Ed25519 key & verify signature
        critic_kid = _validate_lower_hex(critic_review_envelope["critic_key_id"], _SHA256_LOWER_RE, "critic_key_id")
        sig = _validate_lower_hex(critic_review_envelope["signature"], _ED25519_SIG_LOWER_RE, "signature")
        critic_pub = self.trust_bundle.resolve_critic_pubkey(
            critic_id=reviewer_id,
            key_id=critic_kid,
            critic_report_id=str(critic_report["critic_report_id"]),
        )
        unsigned_env = {k: v for k, v in critic_review_envelope.items() if k != "signature"}
        payload = _domain_signing_bytes(DOMAIN_CRITIC_REVIEW_ENVELOPE_V1, unsigned_env)
        if not _ed25519_verify_payload(
            critic_pub, payload, sig, require_production_crypto=self._require_production_crypto
        ):
            raise PermissionError("invalid_critic_signature: CriticReviewEnvelope Ed25519 signature verification failed")

        # 5. Cross-check CriticReport digests and ALL upstream immutable bindings
        actual_jcs_sha = jcs_sha256(critic_report)
        actual_canon_sha = w5_val.canonical_contract_digest(critic_report)
        if critic_review_envelope["critic_report_jcs_sha256"] != actual_jcs_sha:
            raise PermissionError("critic_report_jcs_sha256 mismatch (report tampered)")
        if critic_review_envelope["critic_report_canonical_sha256"] != actual_canon_sha:
            raise PermissionError("critic_report_canonical_sha256 mismatch (report tampered)")
        if critic_review_envelope["critic_report_id"] != critic_report["critic_report_id"]:
            raise PermissionError("critic_report_id mismatch between report and envelope")
        if critic_review_envelope["recommendation"] != critic_report["recommendation"]:
            raise PermissionError("recommendation mismatch between report and envelope")
        if critic_review_envelope["reviewed_at"] != critic_report["reviewed_at"]:
            raise PermissionError("reviewed_at mismatch between report and envelope")

        expected_bindings: dict[str, Any] = {
            "project_id": expected_project_id,
            "research_task_id": str(research_task["task_id"]),
            "research_task_digest": actual_task_digest,
            "hypothesis_id": str(evidence_bundle["hypothesis_id"]),
            "hypothesis_set_digest": actual_hyp_digest,
            "experiment_id": expected_experiment_id,
            "execution_id": expected_execution_id,
            "execution_request_digest": recomputed_req_digest,
            "experiment_spec_digest": expected_experiment_spec_digest,
            "protocol_digest": expected_protocol_digest,
            "evidence_bundle_digest": expected_evidence_bundle_digest,
            "execution_receipt_digest": expected_execution_receipt_digest,
            "provenance_receipt_sha256": expected_provenance_receipt_sha256,
            "telemetry_envelope_digest": expected_telemetry_envelope_digest,
            "input_digest": expected_input_digest,
            "output_digest": expected_output_digest,
            "recording_actor_id": derived_recording_actor,
            "recording_provenance_digest": rec_prov_digest,
            "source_actor_ids": list(derived_source_actors),
            "source_actor_provenance_digest": src_prov_digest,
            "critic_policy_digest": expected_critic_policy_digest,
            "critic_code_revision": expected_critic_code_revision,
            "evaluator_config_digest": expected_evaluator_config_digest,
        }
        for field_name, exp_val in expected_bindings.items():
            if critic_review_envelope[field_name] != exp_val:
                raise PermissionError(
                    f"critic_binding_mismatch: {field_name} expected {exp_val!r}, got {critic_review_envelope[field_name]!r}"
                )
        if critic_report["project_id"] != expected_project_id or critic_report["execution_id"] != expected_execution_id:
            raise PermissionError("critic_report project_id or execution_id mismatch")

        # 6. Strict 7-of-7 check completeness & consistency check (P1-6)
        checks_exec = critic_review_envelope["checks_executed"]
        if not isinstance(checks_exec, list) or tuple(checks_exec) != CANONICAL_CRITIC_CHECKS:
            raise PermissionError(
                f"incomplete_or_noncanonical_critic_checks: expected exact 7 canonical checks, got {checks_exec!r}"
            )
        chk_res = critic_review_envelope["check_results"]
        if not isinstance(chk_res, Mapping) or set(chk_res.keys()) != _CANONICAL_CRITIC_CHECK_SET:
            raise PermissionError("check_results must map every canonical CRITIC_CHK_01..07 check")
        for ck, cv in chk_res.items():
            if cv not in _VALID_CHECK_OUTCOMES:
                raise ValueError(f"invalid check_results[{ck!r}]: {cv!r}")
        if chk_res["CRITIC_CHK_01_S3_DAG"] != "PASS" or chk_res["CRITIC_CHK_02_EXECUTION_OUTCOME"] != "PASS":
            raise PermissionError("CriticReport cannot exist when CRITIC_CHK_01 or CRITIC_CHK_02 did not PASS")

        expected_failed = sorted(k for k, v in chk_res.items() if v == "FAIL")
        expected_abstained = sorted(k for k, v in chk_res.items() if v == "ABSTAIN")
        if critic_review_envelope["failed_check_ids"] != expected_failed:
            raise PermissionError("failed_check_ids inconsistent with check_results")
        if critic_review_envelope["abstained_check_ids"] != expected_abstained:
            raise PermissionError("abstained_check_ids inconsistent with check_results")

        rec = str(critic_report["recommendation"])
        has_findings = bool(
            critic_report["protocol_findings"]
            or critic_report["confounders"]
            or critic_report["overclaim_findings"]
        )
        if rec == "APPROVE_FOR_VERIFICATION":
            if (
                expected_failed
                or expected_abstained
                or has_findings
                or critic_review_envelope["out_of_distribution_detected"]
            ):
                raise PermissionError(
                    "APPROVE_FOR_VERIFICATION forbidden with any failed/abstained check, finding, or OOD"
                )
            if not critic_review_envelope["negative_control_evaluated"]:
                raise PermissionError("APPROVE_FOR_VERIFICATION requires negative_control_evaluated=True")
        elif rec == "ABSTAIN":
            if expected_failed or not expected_abstained or not has_findings:
                raise PermissionError("ABSTAIN requires zero FAIL checks, at least one ABSTAIN check, and findings")
        elif rec in {"REJECT", "CHALLENGE"}:
            if not expected_failed or not has_findings:
                raise PermissionError(f"{rec} requires at least one FAIL check in check_results and findings")
        else:
            raise ValueError(f"invalid recommendation: {rec!r}")

        # 7. Causal timestamp ordering & freshness bounds against internal trusted verifier clock & pinned skew policy
        reviewed_dt = _parse_iso_utc(str(critic_report["reviewed_at"]), "critic_report.reviewed_at")
        finished_dt = _parse_iso_utc(expected_finished_at, "expected_finished_at")
        if (finished_dt - reviewed_dt).total_seconds() > self._max_cross_domain_clock_skew_s:
            raise PermissionError(
                f"causal_timestamp_violation: reviewed_at {critic_report['reviewed_at']} precedes finished_at {expected_finished_at}"
            )
        if (reviewed_dt - now_dt).total_seconds() > self._max_future_skew_s:
            raise PermissionError("critic_report.reviewed_at exceeds allowed future clock skew")

        return VerifiedCriticReviewResult(
            critic_report_id=str(critic_report["critic_report_id"]),
            execution_id=expected_execution_id,
            project_id=expected_project_id,
            reviewer_identity=reviewer_id,
            critic_key_id=critic_kid,
            recommendation=rec,
            reviewed_at=str(critic_report["reviewed_at"]),
            critic_report_jcs_sha256=actual_jcs_sha,
            critic_report_canonical_sha256=actual_canon_sha,
            critic_review_envelope_digest=jcs_sha256(critic_review_envelope),
            check_results=MappingProxyType({k: str(chk_res[k]) for k in CANONICAL_CRITIC_CHECKS}),
            failed_check_ids=tuple(expected_failed),
            abstained_check_ids=tuple(expected_abstained),
            critic_policy_digest=expected_critic_policy_digest,
            critic_code_revision=expected_critic_code_revision,
            evaluator_config_digest=expected_evaluator_config_digest,
            trust_tier=str(critic_review_envelope["trust_tier"]),
            external_anti_rollback=bool(critic_review_envelope["external_anti_rollback"]),
        )


def verify_critic_review(
    *,
    critic_report: Mapping[str, Any],
    critic_review_envelope: Mapping[str, Any] | None,
    trust_bundle: W5S4TrustBundle,
    pinned_trust_root_pubkeys: Mapping[str, Mapping[str, str]],
    research_task: Mapping[str, Any],
    hypothesis_set: Mapping[str, Any],
    evidence_bundle: Mapping[str, Any],
    manifest: Mapping[str, Any],
    execution_receipt: Mapping[str, Any],
    raw_provenance_receipt: str,
    telemetry_envelope: Mapping[str, Any],
    source_actor_provenance: Mapping[str, Any],
    recording_provenance: Mapping[str, Any],
    expected_project_id: str,
    expected_experiment_id: str,
    expected_execution_id: str,
    expected_experiment_spec_digest: str,
    expected_protocol_digest: str,
    expected_evidence_bundle_digest: str,
    expected_execution_receipt_digest: str,
    expected_provenance_receipt_sha256: str,
    expected_telemetry_envelope_digest: str,
    expected_input_digest: str,
    expected_output_digest: str,
    expected_finished_at: str,
    expected_critic_policy_digest: str,
    expected_critic_code_revision: str,
    expected_evaluator_config_digest: str,
    expected_research_task_id: str | None = None,
    expected_hypothesis_id: str | None = None,
    expected_prebound_critic_id: str | None = None,
    extra_upstream_participant_ids: tuple[str, ...] | list[str] | frozenset[str] = (),
    min_bundle_epoch: int = 1,
    min_revocation_seq: int = 1,
    require_production_crypto: bool = False,
) -> VerifiedCriticReviewResult:
    """Stateless convenience T07 guard strictly using system UTC clock, bounded skew policy & signed actor provenance."""
    verifier = CriticReviewVerifier(
        trust_bundle=trust_bundle,
        pinned_trust_root_pubkeys=pinned_trust_root_pubkeys,
        clock=_utc_now_iso,
        min_bundle_epoch=min_bundle_epoch,
        min_revocation_seq=min_revocation_seq,
        max_cross_domain_clock_skew_s=0.0,
        max_future_skew_s=_MAX_ALLOWED_FUTURE_SKEW_S,
        require_production_crypto=require_production_crypto,
    )
    return verifier.verify(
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
        expected_project_id=expected_project_id,
        expected_experiment_id=expected_experiment_id,
        expected_execution_id=expected_execution_id,
        expected_experiment_spec_digest=expected_experiment_spec_digest,
        expected_protocol_digest=expected_protocol_digest,
        expected_evidence_bundle_digest=expected_evidence_bundle_digest,
        expected_execution_receipt_digest=expected_execution_receipt_digest,
        expected_provenance_receipt_sha256=expected_provenance_receipt_sha256,
        expected_telemetry_envelope_digest=expected_telemetry_envelope_digest,
        expected_input_digest=expected_input_digest,
        expected_output_digest=expected_output_digest,
        expected_finished_at=expected_finished_at,
        expected_critic_policy_digest=expected_critic_policy_digest,
        expected_critic_code_revision=expected_critic_code_revision,
        expected_evaluator_config_digest=expected_evaluator_config_digest,
        expected_research_task_id=expected_research_task_id,
        expected_hypothesis_id=expected_hypothesis_id,
        expected_prebound_critic_id=expected_prebound_critic_id,
        extra_upstream_participant_ids=extra_upstream_participant_ids,
    )
