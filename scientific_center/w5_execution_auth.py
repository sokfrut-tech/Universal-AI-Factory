"""W5-S3-A: RFC 8785 JCS, TrustBundle, Authorization, Binding Manifest, Persistent Ledger & Receipt DAG Verifier.

Strict W5-S3-A scope boundaries (see docs/W5_S3_CONTROLLED_SANDBOX_EXECUTION_SPEC_2026-12-24.md):
- Implements ONLY the cryptographic verification and persistent anti-replay ledger layer:
  1. Strict JSON parser (rejecting duplicate keys, NaN, Infinity) and RFC 8785 JCS canonicalizer
     (UTF-16 code-unit key ordering, ES2015 shortest IEEE 754 number formatting, exact escaping).
  2. Deeply immutable `TrustBundle` (external pinned keys, freshness, key & authorization revocation).
  3. `ExecutionBindingManifest v1` builder & independent verifier (recomputing ExperimentSpec,
     protocol_digest, ToolAllowlistRegistry digest, tool_parameters_digest, execution_request_digest,
     and four-tier resource limits: Spec / Tool / Auth / Platform).
  4. `ExecutionAuthorization v1` domain-separated Ed25519 signer & verifier (three-role identity
     separation, audience/executor/attestor binding, TTL & future-skew checks).
  5. Persistent SQLite `ExecutionLedgerStore` (WAL + synchronous=FULL + BEGIN IMMEDIATE, refusing
     `:memory:` and authoritative UPKB/World/foreign DBs, enforcing UNIQUE authorization_id/nonce,
     monotonic grant lifecycle RESERVED -> STARTED -> CONSUMED | BURNED, and single-active locks).
  6. Acyclic 3-step Receipt DAG builder & verifier:
     ExecutionReceipt v1 -> factory.evidence-provenance-receipt v2 -> ExecutionTelemetryEnvelope v2
     (verified against independent caller-supplied expected anchors, zero hash cycles).
- Strictly ZERO `subprocess`, ZERO shell/process spawning, ZERO Python handler invocation,
  ZERO experiment execution, ZERO authoritative UPKB writes, ZERO modifications to W5-S0 schemas
  or W5-S1/W5-S2 modules.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import sqlite3
import sys
from types import MappingProxyType
from typing import Any, Mapping

from .ed25519_pure import sign_bytes as _ed25519_pure_sign
from .ed25519_pure import verify_bytes as _ed25519_pure_verify
from .w5_experiment_scheduler import ToolAllowlistRegistry
from .world_intelligence import validate_sha256_hex

_REPO_ROOT = Path(__file__).resolve().parents[1]
_TOOLS_DIR = _REPO_ROOT / "UPKB" / "tools"

AUTH_DOMAIN_TAG = b"factory.w5.execution-authorization.v1"
TELEMETRY_DOMAIN_TAG = b"factory.w5.execution-telemetry-envelope.v2"

_SAFE_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9._:-]{1,119}$")
_NONCE_HEX_RE = re.compile(r"^[0-9a-f]{32,128}$")
_SHA256_LOWER_RE = re.compile(r"^[0-9a-f]{64}$")
_GIT_SHA40_LOWER_RE = re.compile(r"^[0-9a-f]{40}$")
_ED25519_SIG_LOWER_RE = re.compile(r"^[0-9a-f]{128}$")
_ED25519_PUB_LOWER_RE = re.compile(r"^[0-9a-f]{64}$")

_VALID_SANDBOX_MODES = frozenset({"readonly_fixture", "isolated_tempdir", "container"})
_VALID_TERMINATION_REASONS = frozenset(
    {
        "COMPLETED",
        "TIMEOUT",
        "RESOURCE_LIMIT_EXCEEDED",
        "CRASH",
        "CANCELLED",
        "SANDBOX_UNAVAILABLE",
        "SUPERVISOR_ABORTED",
    }
)
_VALID_TRUST_TIERS = frozenset({"ci_same_host_supervisor", "isolated_privileged_supervisor"})
_VALID_GRANT_STATES = frozenset({"RESERVED", "STARTED", "CONSUMED", "BURNED"})

_ALLOWED_LEDGER_TABLES = frozenset(
    {
        "w5_s3_authorizations",
        "w5_s3_active_locks",
        "w5_s3_receipts",
    }
)
_FORBIDDEN_AUTHORITATIVE_TABLES = frozenset(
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
        "audit_log",
        "world_assertions",
        "world_events",
    }
)

_REQUIRED_AUTH_TABLE_COLS = frozenset(
    {
        "authorization_id",
        "nonce",
        "experiment_id",
        "project_id",
        "authorization_digest",
        "state",
        "owner_pid",
        "owner_token",
        "reserved_at",
        "updated_at",
    }
)
_REQUIRED_LOCK_TABLE_COLS = frozenset(
    {"experiment_id", "execution_id", "owner_pid", "owner_token", "acquired_at"}
)
_REQUIRED_RECEIPT_TABLE_COLS = frozenset(
    {
        "execution_id",
        "experiment_id",
        "project_id",
        "receipt_digest",
        "provenance_receipt_sha256",
        "telemetry_envelope_sha256",
        "execution_succeeded",
        "recorded_at",
    }
)

_BINDING_MANIFEST_REQUIRED_KEYS = frozenset(
    {
        "contract",
        "contract_version",
        "manifest_id",
        "project_id",
        "research_task_id",
        "hypothesis_id",
        "experiment_id",
        "research_task_digest",
        "hypothesis_set_digest",
        "evidence_bundle_digest",
        "evidence_bundle_provenance_digest",
        "experiment_spec_digest",
        "protocol_digest",
        "tool_id",
        "tool_version",
        "tool_code_revision",
        "tool_registry_version",
        "tool_registry_digest",
        "tool_parameters",
        "tool_parameters_digest",
        "dataset_fingerprint",
        "dataset_manifest_digest",
        "attestor_id",
        "attestor_policy_digest",
        "sandbox_mode",
        "sandbox_policy_digest",
        "resource_policy_digest",
        "execution_request_digest",
    }
)

_AUTHORIZATION_REQUIRED_KEYS = frozenset(
    {
        "contract",
        "contract_version",
        "authorization_id",
        "nonce",
        "issued_by",
        "issued_at",
        "expires_at",
        "audience",
        "executor_id",
        "attestor_id",
        "attestor_policy_digest",
        "execution_request_digest",
        "project_id",
        "experiment_id",
        "experiment_spec_digest",
        "protocol_digest",
        "tool_id",
        "tool_version",
        "tool_code_revision",
        "tool_registry_digest",
        "max_wall_seconds",
        "max_memory_mb",
        "max_cost_usd",
        "sandbox_mode",
        "authorization_policy_digest",
        "signature_algorithm",
        "key_id",
        "signature",
    }
)

_TELEMETRY_REQUIRED_KEYS = frozenset(
    {
        "contract",
        "contract_version",
        "execution_id",
        "experiment_id",
        "project_id",
        "executor_id",
        "attestor_id",
        "authorization_id",
        "nonce",
        "authorization_digest",
        "experiment_spec_digest",
        "protocol_digest",
        "tool_registry_digest",
        "execution_request_digest",
        "sandbox_policy_digest",
        "resource_policy_digest",
        "attestor_policy_digest",
        "input_digest",
        "output_digest",
        "termination_reason",
        "exit_status",
        "execution_succeeded",
        "started_at",
        "finished_at",
        "resource_usage",
        "artifact_manifests",
        "authorization_verification_result",
        "sandbox_capability_report",
        "signature_algorithm",
        "key_id",
        "signature",
    }
)
_RESOURCE_USAGE_KEYS = frozenset(
    {"wall_seconds", "cpu_seconds", "peak_memory_mb", "output_bytes", "artifact_count"}
)
_ARTIFACT_MANIFEST_KEYS = frozenset({"relative_path", "size_bytes", "sha256"})
_AUTH_VERIF_RESULT_KEYS = frozenset(
    {"verified", "key_id", "trust_bundle_version", "revocation_snapshot_version", "checked_at"}
)
_SANDBOX_CAP_KEYS = frozenset(
    {
        "os",
        "backend_id",
        "sandbox_mode",
        "trust_tier",
        "external_anti_rollback",
        "enforced_controls",
        "unenforced_controls",
    }
)


# ---------------------------------------------------------------------------
# 1. Strict JSON Parser & True RFC 8785 JCS Canonicalizer
# ---------------------------------------------------------------------------


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate_json_key: duplicate key {k!r} rejected fail-closed")
        out[k] = v
    return out


def _reject_invalid_json_constant(const: str) -> Any:
    raise ValueError(f"invalid_json_constant: non-RFC8785 constant {const!r} rejected fail-closed")


def parse_strict_json(raw: str | bytes) -> Any:
    """Parse JSON fail-closed, rejecting duplicate object keys, NaN, and Infinity."""
    if isinstance(raw, bytes):
        text = raw.decode("utf-8")
    elif isinstance(raw, str):
        text = raw
    else:
        raise TypeError(f"parse_strict_json requires str or bytes, got {type(raw).__name__}")
    return json.loads(
        text,
        object_pairs_hook=_reject_duplicate_json_keys,
        parse_constant=_reject_invalid_json_constant,
    )


def _jcs_escape_string(value: str) -> str:
    """Escape a JSON string strictly according to RFC 8785 Section 3.2.2.2."""
    out: list[str] = ['"']
    for ch in value:
        code = ord(ch)
        if 0xD800 <= code <= 0xDFFF:
            raise ValueError(f"invalid_unicode_surrogate: lone surrogate U+{code:04X} forbidden in JCS")
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif code == 0x08:
            out.append("\\b")
        elif code == 0x0C:
            out.append("\\f")
        elif code == 0x0A:
            out.append("\\n")
        elif code == 0x0D:
            out.append("\\r")
        elif code == 0x09:
            out.append("\\t")
        elif code < 0x20:
            out.append(f"\\u{code:04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


_IEEE754_MAX_SAFE_INT = (1 << 53) - 1


def _jcs_format_number(value: int | float) -> str:
    """Format an IEEE 754 number strictly per RFC 8785 Section 3.2.2.3 (ES2015 Number.toString)."""
    if isinstance(value, bool):
        raise TypeError("bool must not be serialized as number")
    if isinstance(value, int):
        if value < -_IEEE754_MAX_SAFE_INT or value > _IEEE754_MAX_SAFE_INT:
            raise ValueError(
                f"unsafe_integer_outside_ieee754: {value} exceeds +/-{_IEEE754_MAX_SAFE_INT} in RFC 8785 JCS"
            )
        return str(value)
    if not isinstance(value, float):
        raise TypeError(f"unsupported numeric type {type(value).__name__}")
    if not math.isfinite(value):
        raise ValueError(f"non_finite_number: {value!r} is forbidden in RFC 8785 JCS")
    if value == 0.0:
        return "0"

    negative = value < 0.0
    abs_val = -value if negative else value
    # Python 3 repr(float) uses shortest round-trip IEEE 754 decimal representation (DTOA).
    raw = repr(abs_val)
    if "e" in raw or "E" in raw:
        mantissa_str, exp_str = raw.lower().split("e")
        exp = int(exp_str)
    else:
        mantissa_str = raw
        exp = 0

    if "." in mantissa_str:
        int_part, frac_part = mantissa_str.split(".")
        digits = int_part + frac_part
        exp -= len(frac_part)
    else:
        digits = mantissa_str

    # Normalize digits: strip leading and trailing zeros, compute n such that value = 0.<digits> * 10^n
    digits_lstrip = digits.lstrip("0")
    digits_clean = digits_lstrip.rstrip("0")
    trailing_zeros = len(digits_lstrip) - len(digits_clean)
    exp += trailing_zeros
    k = len(digits_clean)
    n = exp + k  # decimal point position relative to first significant digit

    sign_prefix = "-" if negative else ""
    if k <= n <= 21:
        return sign_prefix + digits_clean + ("0" * (n - k))
    if 0 < n <= 21:
        return sign_prefix + digits_clean[:n] + "." + digits_clean[n:]
    if -6 < n <= 0:
        return sign_prefix + "0." + ("0" * (-n)) + digits_clean

    e = n - 1
    exp_sign = "+" if e >= 0 else "-"
    abs_e = abs(e)
    if k == 1:
        return f"{sign_prefix}{digits_clean}e{exp_sign}{abs_e}"
    return f"{sign_prefix}{digits_clean[0]}.{digits_clean[1:]}e{exp_sign}{abs_e}"


def jcs_canonicalize(value: Any) -> str:
    """Serialize a JSON-compatible value into its exact RFC 8785 JCS canonical string."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return _jcs_format_number(value)
    if isinstance(value, str):
        return _jcs_escape_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(jcs_canonicalize(item) for item in value) + "]"
    if isinstance(value, Mapping):
        items: list[tuple[bytes, str, Any]] = []
        for k, v in value.items():
            if not isinstance(k, str):
                raise TypeError(f"JCS object keys must be strings, got {type(k).__name__}")
            # Reject lone surrogates in keys before UTF-16-BE encoding
            for ch in k:
                if 0xD800 <= ord(ch) <= 0xDFFF:
                    raise ValueError(f"invalid_unicode_surrogate in key {k!r}")
            items.append((k.encode("utf-16-be"), k, v))
        items.sort(key=lambda triple: triple[0])
        return "{" + ",".join(f"{_jcs_escape_string(k)}:{jcs_canonicalize(v)}" for _, k, v in items) + "}"
    raise TypeError(f"unsupported_jcs_type: {type(value).__name__} is not JSON-serializable")


def jcs_canonical_utf8(value: Any) -> bytes:
    """Return UTF-8 bytes of RFC 8785 JCS canonical JSON."""
    return jcs_canonicalize(value).encode("utf-8")


def jcs_sha256(value: Any) -> str:
    """Return lowercase 64-hex SHA-256 of RFC 8785 JCS canonical UTF-8 bytes."""
    return hashlib.sha256(jcs_canonical_utf8(value)).hexdigest()


# ---------------------------------------------------------------------------
# Internal Helpers (Ed25519, Timestamps, Validation, Deep Freeze)
# ---------------------------------------------------------------------------


def _try_load_cryptography_ed25519():
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,
            Ed25519PublicKey,
        )
        return Ed25519PrivateKey, Ed25519PublicKey
    except Exception:
        return None, None


def _ed25519_sign_payload(
    private_seed_hex: str,
    payload: bytes,
    *,
    require_production_crypto: bool = False,
) -> str:
    seed_hex = validate_sha256_hex(private_seed_hex, label="private_key_seed_hex")
    seed_bytes = bytes.fromhex(seed_hex)
    PrivCls, _ = _try_load_cryptography_ed25519()
    if PrivCls is not None:
        return PrivCls.from_private_bytes(seed_bytes).sign(payload).hex()
    if require_production_crypto:
        raise RuntimeError(
            "production_crypto_required: constant-time `cryptography` Ed25519 backend is unavailable"
        )
    return _ed25519_pure_sign(seed_bytes, payload).hex()


def _ed25519_verify_payload(
    pubkey_hex: str,
    payload: bytes,
    signature_hex: str,
    *,
    require_production_crypto: bool = False,
) -> bool:
    if not isinstance(pubkey_hex, str) or not _ED25519_PUB_LOWER_RE.fullmatch(pubkey_hex):
        return False
    if not isinstance(signature_hex, str) or not _ED25519_SIG_LOWER_RE.fullmatch(signature_hex):
        return False
    pub_bytes = bytes.fromhex(pubkey_hex)
    sig_bytes = bytes.fromhex(signature_hex)
    _, PubCls = _try_load_cryptography_ed25519()
    if PubCls is not None:
        try:
            PubCls.from_public_bytes(pub_bytes).verify(sig_bytes, payload)
            return True
        except Exception:
            return False
    if require_production_crypto:
        raise RuntimeError(
            "production_crypto_required: constant-time `cryptography` Ed25519 backend is unavailable"
        )
    return _ed25519_pure_verify(pub_bytes, payload, sig_bytes)


def _domain_signing_bytes(domain_tag: bytes, unsigned_obj: Mapping[str, Any]) -> bytes:
    digest_bytes = hashlib.sha256(jcs_canonical_utf8(unsigned_obj)).digest()
    return domain_tag + b"\x00" + digest_bytes


def _parse_iso_utc(value: Any, label: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a timezone-aware RFC 3339 UTC timestamp")
    raw = value.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{label} is not a valid RFC 3339 timestamp: {value!r}") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{label} must include an explicit timezone offset: {value!r}")
    return dt.astimezone(timezone.utc)


def _validate_finite_num(value: Any, label: str, *, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number (not bool, NaN, or Infinity)")
    val = float(value)
    if allow_zero:
        if val < 0.0:
            raise ValueError(f"{label} must be >= 0")
    elif val <= 0.0:
        raise ValueError(f"{label} must be > 0")
    return val


def _validate_exact_keys(obj: Mapping[str, Any], required: frozenset[str], label: str) -> None:
    if not isinstance(obj, Mapping):
        raise ValueError(f"{label} must be a JSON object")
    keys = set(obj.keys())
    unknown = sorted(keys - required)
    if unknown:
        raise ValueError(f"{label} contains unknown fields (additionalProperties=false): {unknown!r}")
    missing = sorted(required - keys)
    if missing:
        raise ValueError(f"{label} missing required fields: {missing!r}")


def _validate_lower_hex(value: Any, pattern: re.Pattern[str], label: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"{label} has invalid lowercase hex format: {value!r}")
    return value


def _validate_nonempty_trimmed(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{label} must be a non-empty trimmed string, got {value!r}")
    return value


def _load_w5_contract_validator():
    path = (_TOOLS_DIR / "validate_w5_contracts.py").resolve()
    existing = sys.modules.get("validate_w5_contracts")
    if existing is not None:
        existing_path = getattr(existing, "__file__", None)
        if existing_path and Path(existing_path).resolve() == path:
            return existing
    spec = importlib.util.spec_from_file_location("validate_w5_contracts", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("frozen W5-S0 contract validator is unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules["validate_w5_contracts"] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop("validate_w5_contracts", None)
        raise
    return module


def _canonical_json_legacy(obj: Any) -> str:
    """Legacy sort_keys JSON matching world_intelligence.py & w5_experiment_scheduler.py."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


# ---------------------------------------------------------------------------
# 2. Deeply Immutable TrustBundle (Freshness + Key/Token Revocation)
# ---------------------------------------------------------------------------


def _freeze_key_map(raw: Mapping[str, Mapping[str, str]], label: str) -> Mapping[str, Mapping[str, str]]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label} must be a mapping of agent_id -> {{key_id: pubkey_hex}}")
    outer: dict[str, Mapping[str, str]] = {}
    for agent_id, key_map in raw.items():
        clean_agent = _validate_nonempty_trimmed(agent_id, f"{label}.agent_id")
        if not isinstance(key_map, Mapping) or not key_map:
            raise ValueError(f"{label}[{clean_agent!r}] must be a non-empty key_id -> pubkey_hex mapping")
        inner: dict[str, str] = {}
        for key_id, pub_hex in key_map.items():
            clean_kid = _validate_nonempty_trimmed(key_id, f"{label}[{clean_agent!r}].key_id")
            clean_pub = validate_sha256_hex(pub_hex, label=f"{label}[{clean_agent!r}][{clean_kid!r}]")
            inner[clean_kid] = clean_pub
        outer[clean_agent] = MappingProxyType(inner)
    return MappingProxyType(outer)


def _freeze_flat_pubkey_map(raw: Mapping[str, str], label: str) -> Mapping[str, str]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label} must be a mapping of agent_id -> pubkey_hex")
    out: dict[str, str] = {}
    for agent_id, pub_hex in raw.items():
        clean_agent = _validate_nonempty_trimmed(agent_id, f"{label}.agent_id")
        out[clean_agent] = validate_sha256_hex(pub_hex, label=f"{label}[{clean_agent!r}]")
    return MappingProxyType(out)


class TrustBundle:
    """Strictly immutable external trust anchor bundle with freshness and revocation checks."""

    __slots__ = (
        "_trust_bundle_version",
        "_issued_at",
        "_expires_at",
        "_max_age_seconds",
        "_pinned_authorizer_pubkeys",
        "_pinned_attestor_pubkeys",
        "_pinned_provenance_issuer_pubkeys",
        "_revoked_key_ids",
        "_revoked_pubkeys",
        "_revoked_authorization_ids",
        "_revocation_snapshot_version",
        "_revocation_snapshot_observed_at",
        "_bundle_digest",
    )

    def __init__(
        self,
        *,
        trust_bundle_version: str,
        issued_at: str,
        expires_at: str,
        max_age_seconds: float,
        pinned_authorizer_pubkeys: Mapping[str, Mapping[str, str]],
        pinned_attestor_pubkeys: Mapping[str, Mapping[str, str]],
        pinned_provenance_issuer_pubkeys: Mapping[str, str],
        revocation_snapshot_version: str,
        revocation_snapshot_observed_at: str,
        revoked_key_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
        revoked_pubkeys: frozenset[str] | tuple[str, ...] | list[str] = (),
        revoked_authorization_ids: frozenset[str] | tuple[str, ...] | list[str] = (),
    ) -> None:
        ver = _validate_nonempty_trimmed(trust_bundle_version, "trust_bundle_version")
        iss_dt = _parse_iso_utc(issued_at, "trust_bundle.issued_at")
        exp_dt = _parse_iso_utc(expires_at, "trust_bundle.expires_at")
        if exp_dt <= iss_dt:
            raise ValueError("trust_bundle.expires_at must be strictly after issued_at")
        max_age = _validate_finite_num(max_age_seconds, "trust_bundle.max_age_seconds")
        rev_ver = _validate_nonempty_trimmed(revocation_snapshot_version, "revocation_snapshot_version")
        _parse_iso_utc(revocation_snapshot_observed_at, "revocation_snapshot_observed_at")

        frozen_auth = _freeze_key_map(pinned_authorizer_pubkeys, "pinned_authorizer_pubkeys")
        frozen_att = _freeze_key_map(pinned_attestor_pubkeys, "pinned_attestor_pubkeys")
        frozen_prov = _freeze_flat_pubkey_map(pinned_provenance_issuer_pubkeys, "pinned_provenance_issuer_pubkeys")
        frozen_rev_kids = frozenset(_validate_nonempty_trimmed(k, "revoked_key_id") for k in revoked_key_ids)
        frozen_rev_pubs = frozenset(validate_sha256_hex(p, label="revoked_pubkey") for p in revoked_pubkeys)
        frozen_rev_aids = frozenset(_validate_nonempty_trimmed(a, "revoked_authorization_id") for a in revoked_authorization_ids)

        digest = jcs_sha256(
            {
                "trust_bundle_version": ver,
                "issued_at": issued_at.strip(),
                "expires_at": expires_at.strip(),
                "max_age_seconds": max_age,
                "pinned_authorizer_pubkeys": {a: dict(km) for a, km in frozen_auth.items()},
                "pinned_attestor_pubkeys": {a: dict(km) for a, km in frozen_att.items()},
                "pinned_provenance_issuer_pubkeys": dict(frozen_prov),
                "revoked_key_ids": sorted(frozen_rev_kids),
                "revoked_pubkeys": sorted(frozen_rev_pubs),
                "revoked_authorization_ids": sorted(frozen_rev_aids),
                "revocation_snapshot_version": rev_ver,
                "revocation_snapshot_observed_at": revocation_snapshot_observed_at.strip(),
            }
        )

        object.__setattr__(self, "_trust_bundle_version", ver)
        object.__setattr__(self, "_issued_at", issued_at.strip())
        object.__setattr__(self, "_expires_at", expires_at.strip())
        object.__setattr__(self, "_max_age_seconds", max_age)
        object.__setattr__(self, "_pinned_authorizer_pubkeys", frozen_auth)
        object.__setattr__(self, "_pinned_attestor_pubkeys", frozen_att)
        object.__setattr__(self, "_pinned_provenance_issuer_pubkeys", frozen_prov)
        object.__setattr__(self, "_revoked_key_ids", frozen_rev_kids)
        object.__setattr__(self, "_revoked_pubkeys", frozen_rev_pubs)
        object.__setattr__(self, "_revoked_authorization_ids", frozen_rev_aids)
        object.__setattr__(self, "_revocation_snapshot_version", rev_ver)
        object.__setattr__(self, "_revocation_snapshot_observed_at", revocation_snapshot_observed_at.strip())
        object.__setattr__(self, "_bundle_digest", digest)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"TrustBundle is immutable; cannot set attribute {name!r}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"TrustBundle is immutable; cannot delete attribute {name!r}")

    @property
    def trust_bundle_version(self) -> str:
        return self._trust_bundle_version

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
    def revocation_snapshot_observed_at(self) -> str:
        return self._revocation_snapshot_observed_at

    @property
    def pinned_authorizer_pubkeys(self) -> Mapping[str, Mapping[str, str]]:
        return self._pinned_authorizer_pubkeys

    @property
    def pinned_attestor_pubkeys(self) -> Mapping[str, Mapping[str, str]]:
        return self._pinned_attestor_pubkeys

    @property
    def pinned_provenance_issuer_pubkeys(self) -> Mapping[str, str]:
        return self._pinned_provenance_issuer_pubkeys

    @property
    def revoked_key_ids(self) -> frozenset[str]:
        return self._revoked_key_ids

    @property
    def revoked_pubkeys(self) -> frozenset[str]:
        return self._revoked_pubkeys

    @property
    def revoked_authorization_ids(self) -> frozenset[str]:
        return self._revoked_authorization_ids

    @property
    def bundle_digest(self) -> str:
        return self._bundle_digest

    def assert_fresh(self, *, reference_time: str, max_future_skew_seconds: float = 60.0) -> datetime:
        """Fail closed if TrustBundle or its revocation snapshot is expired, stale, or future-skewed."""
        now_dt = _parse_iso_utc(reference_time, "reference_time")
        skew = _validate_finite_num(max_future_skew_seconds, "max_future_skew_seconds", allow_zero=True)
        iss_dt = _parse_iso_utc(self._issued_at, "trust_bundle.issued_at")
        exp_dt = _parse_iso_utc(self._expires_at, "trust_bundle.expires_at")
        rev_dt = _parse_iso_utc(self._revocation_snapshot_observed_at, "revocation_snapshot_observed_at")
        if (iss_dt - now_dt).total_seconds() > skew:
            raise PermissionError("TRUST_ANCHOR_STALE_OR_UNAVAILABLE: trust bundle issued_at is in the future")
        if now_dt > exp_dt:
            raise PermissionError("TRUST_ANCHOR_STALE_OR_UNAVAILABLE: trust bundle is expired")
        if (rev_dt - now_dt).total_seconds() > skew:
            raise PermissionError("TRUST_ANCHOR_STALE_OR_UNAVAILABLE: revocation snapshot is in the future")
        if (now_dt - rev_dt).total_seconds() > self._max_age_seconds:
            raise PermissionError("TRUST_ANCHOR_STALE_OR_UNAVAILABLE: revocation snapshot is stale")
        return now_dt

    def resolve_authorizer_pubkey(self, *, agent_id: str, key_id: str, authorization_id: str) -> str:
        if authorization_id in self._revoked_authorization_ids:
            raise PermissionError(
                f"authorization_revoked: authorization_id {authorization_id!r} is revoked in {self._revocation_snapshot_version}"
            )
        if key_id in self._revoked_key_ids:
            raise PermissionError(f"key_revoked: key_id {key_id!r} is revoked")
        agent_keys = self._pinned_authorizer_pubkeys.get(agent_id)
        if agent_keys is None or key_id not in agent_keys:
            raise PermissionError(
                f"unpinned_authorizer_key: authorizer {agent_id!r} key_id {key_id!r} is not pinned"
            )
        pub = agent_keys[key_id]
        if pub in self._revoked_pubkeys:
            raise PermissionError(f"key_revoked: authorizer pubkey for {agent_id!r}/{key_id!r} is revoked")
        return pub

    def resolve_attestor_pubkey(self, *, agent_id: str, key_id: str) -> str:
        if key_id in self._revoked_key_ids:
            raise PermissionError(f"key_revoked: attestor key_id {key_id!r} is revoked")
        agent_keys = self._pinned_attestor_pubkeys.get(agent_id)
        if agent_keys is None or key_id not in agent_keys:
            raise PermissionError(
                f"unpinned_attestor_key: attestor {agent_id!r} key_id {key_id!r} is not pinned"
            )
        pub = agent_keys[key_id]
        if pub in self._revoked_pubkeys:
            raise PermissionError(f"key_revoked: attestor pubkey for {agent_id!r}/{key_id!r} is revoked")
        return pub

    def has_active_attestor_key(self, *, agent_id: str) -> bool:
        agent_keys = self._pinned_attestor_pubkeys.get(agent_id)
        if not agent_keys:
            return False
        return any(
            kid not in self._revoked_key_ids and pub not in self._revoked_pubkeys
            for kid, pub in agent_keys.items()
        )

    def resolve_provenance_issuer_pubkey(self, *, agent_id: str) -> str:
        pub = self._pinned_provenance_issuer_pubkeys.get(agent_id)
        if pub is None:
            raise PermissionError(f"unpinned_provenance_issuer: issuer {agent_id!r} is not pinned")
        if pub in self._revoked_pubkeys:
            raise PermissionError(f"key_revoked: provenance issuer pubkey for {agent_id!r} is revoked")
        return pub


# ---------------------------------------------------------------------------
# 3. Four-Tier Resource Limits & ExecutionBindingManifest v1
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PlatformResourcePolicy:
    """Tier-4 platform resource limits enforced alongside Spec, Tool, and Auth tiers."""

    max_wall_seconds: float = 300.0
    max_memory_mb: int = 512
    max_cost_usd: float = 0.0
    max_cpu_seconds: float = 300.0
    max_processes: int = 8
    max_input_bytes: int = 100 * 1024 * 1024
    max_output_bytes: int = 50 * 1024 * 1024
    max_single_file_bytes: int = 25 * 1024 * 1024
    max_artifact_count: int = 64
    max_open_files: int = 128
    max_concurrent_experiments: int = 1
    network_egress: str = "DENY"
    allowed_sandbox_modes: tuple[str, ...] = ("readonly_fixture", "isolated_tempdir")

    def __post_init__(self) -> None:
        _validate_finite_num(self.max_wall_seconds, "platform.max_wall_seconds")
        if isinstance(self.max_memory_mb, bool) or not isinstance(self.max_memory_mb, int) or self.max_memory_mb < 16:
            raise ValueError("platform.max_memory_mb must be int >= 16")
        _validate_finite_num(self.max_cost_usd, "platform.max_cost_usd", allow_zero=True)
        _validate_finite_num(self.max_cpu_seconds, "platform.max_cpu_seconds")
        for attr in (
            "max_processes",
            "max_input_bytes",
            "max_output_bytes",
            "max_single_file_bytes",
            "max_artifact_count",
            "max_open_files",
            "max_concurrent_experiments",
        ):
            v = getattr(self, attr)
            if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                raise ValueError(f"platform.{attr} must be int >= 1")
        if self.network_egress != "DENY":
            raise ValueError("platform.network_egress must be 'DENY' in offline $0.00 profile")
        modes = tuple(dict.fromkeys(self.allowed_sandbox_modes))
        if not modes or any(m not in _VALID_SANDBOX_MODES for m in modes):
            raise ValueError(f"invalid platform.allowed_sandbox_modes: {self.allowed_sandbox_modes!r}")
        object.__setattr__(self, "allowed_sandbox_modes", modes)

    def digest(self) -> str:
        return jcs_sha256(
            {
                "max_wall_seconds": self.max_wall_seconds,
                "max_memory_mb": self.max_memory_mb,
                "max_cost_usd": self.max_cost_usd,
                "max_cpu_seconds": self.max_cpu_seconds,
                "max_processes": self.max_processes,
                "max_input_bytes": self.max_input_bytes,
                "max_output_bytes": self.max_output_bytes,
                "max_single_file_bytes": self.max_single_file_bytes,
                "max_artifact_count": self.max_artifact_count,
                "max_open_files": self.max_open_files,
                "max_concurrent_experiments": self.max_concurrent_experiments,
                "network_egress": self.network_egress,
                "allowed_sandbox_modes": list(self.allowed_sandbox_modes),
            }
        )


@dataclass(frozen=True)
class EffectiveResourceLimits:
    """Exact four-tier minimum resource limits (Spec, Tool, Auth, Platform)."""

    max_wall_seconds: float
    max_memory_mb: int
    max_cost_usd: float
    max_cpu_seconds: float
    max_processes: int
    max_input_bytes: int
    max_output_bytes: int
    sandbox_mode: str


def compute_four_tier_effective_limits(
    *,
    experiment_spec: Mapping[str, Any],
    tool_limits_wall: float,
    tool_limits_memory: int,
    tool_limits_cost: float,
    auth_wall: float,
    auth_memory: int,
    auth_cost: float,
    sandbox_mode: str,
    platform_policy: PlatformResourcePolicy,
    tool_max_processes: int | None = None,
    tool_max_input_bytes: int | None = None,
    tool_max_output_bytes: int | None = None,
    tool_allowed_sandbox_modes: tuple[str, ...] | None = None,
) -> EffectiveResourceLimits:
    """Enforce exact 4-tier resource ceiling checks and compute effective per-resource min (S3-20)."""
    if sandbox_mode not in _VALID_SANDBOX_MODES or sandbox_mode not in platform_policy.allowed_sandbox_modes:
        raise ValueError(f"disallowed_sandbox_mode: {sandbox_mode!r} not permitted by platform policy")
    if tool_allowed_sandbox_modes is not None:
        if any(m not in _VALID_SANDBOX_MODES for m in tool_allowed_sandbox_modes):
            raise ValueError(f"invalid tool_allowed_sandbox_modes: {tool_allowed_sandbox_modes!r}")
        if sandbox_mode not in tool_allowed_sandbox_modes:
            raise ValueError(f"disallowed_sandbox_mode: {sandbox_mode!r} not permitted by tool policy")

    spec_b = experiment_spec["budget"]
    s_wall = _validate_finite_num(spec_b["max_wall_seconds"], "spec.budget.max_wall_seconds")
    s_mem = spec_b["max_memory_mb"]
    if isinstance(s_mem, bool) or not isinstance(s_mem, int) or s_mem < 16:
        raise ValueError("spec.budget.max_memory_mb must be int >= 16")
    s_cost = _validate_finite_num(spec_b["max_cost_usd"], "spec.budget.max_cost_usd", allow_zero=True)

    t_wall = _validate_finite_num(tool_limits_wall, "tool.limits.max_wall_seconds")
    t_mem = tool_limits_memory
    if isinstance(t_mem, bool) or not isinstance(t_mem, int) or t_mem < 16:
        raise ValueError("tool.limits.max_memory_mb must be int >= 16")
    t_cost = _validate_finite_num(tool_limits_cost, "tool.limits.max_cost_usd", allow_zero=True)

    a_wall = _validate_finite_num(auth_wall, "auth.max_wall_seconds")
    a_mem = auth_memory
    if isinstance(a_mem, bool) or not isinstance(a_mem, int) or a_mem < 16:
        raise ValueError("auth.max_memory_mb must be int >= 16")
    a_cost = _validate_finite_num(auth_cost, "auth.max_cost_usd", allow_zero=True)

    # Exact Decimal checks: spec budget MUST NOT exceed Tool, Auth, or Platform caps!
    d_sw, d_tw, d_aw, d_pw = (Decimal(str(x)) for x in (s_wall, t_wall, a_wall, platform_policy.max_wall_seconds))
    d_sc, d_tc, d_ac, d_pc = (Decimal(str(x)) for x in (s_cost, t_cost, a_cost, platform_policy.max_cost_usd))

    if d_sw > d_tw or d_sw > d_aw or d_sw > d_pw:
        raise ValueError(
            f"resource_limit_exceeded: spec max_wall_seconds {s_wall} exceeds tier caps "
            f"(tool={t_wall}, auth={a_wall}, platform={platform_policy.max_wall_seconds})"
        )
    if s_mem > t_mem or s_mem > a_mem or s_mem > platform_policy.max_memory_mb:
        raise ValueError(
            f"resource_limit_exceeded: spec max_memory_mb {s_mem} exceeds tier caps "
            f"(tool={t_mem}, auth={a_mem}, platform={platform_policy.max_memory_mb})"
        )
    if d_sc > d_tc or d_sc > d_ac or d_sc > d_pc:
        raise ValueError(
            f"resource_limit_exceeded: spec max_cost_usd {s_cost} exceeds tier caps "
            f"(tool={t_cost}, auth={a_cost}, platform={platform_policy.max_cost_usd})"
        )

    eff_procs = platform_policy.max_processes
    if tool_max_processes is not None:
        if isinstance(tool_max_processes, bool) or not isinstance(tool_max_processes, int) or tool_max_processes < 1:
            raise ValueError("tool_max_processes must be int >= 1")
        eff_procs = min(eff_procs, tool_max_processes)

    eff_in = platform_policy.max_input_bytes
    if tool_max_input_bytes is not None:
        if isinstance(tool_max_input_bytes, bool) or not isinstance(tool_max_input_bytes, int) or tool_max_input_bytes < 1:
            raise ValueError("tool_max_input_bytes must be int >= 1")
        eff_in = min(eff_in, tool_max_input_bytes)

    eff_out = platform_policy.max_output_bytes
    if tool_max_output_bytes is not None:
        if isinstance(tool_max_output_bytes, bool) or not isinstance(tool_max_output_bytes, int) or tool_max_output_bytes < 1:
            raise ValueError("tool_max_output_bytes must be int >= 1")
        eff_out = min(eff_out, tool_max_output_bytes)

    eff_wall = float(min(d_sw, d_tw, d_aw, d_pw))
    eff_mem = min(s_mem, t_mem, a_mem, platform_policy.max_memory_mb)
    eff_cost = float(min(d_sc, d_tc, d_ac, d_pc))
    return EffectiveResourceLimits(
        max_wall_seconds=eff_wall,
        max_memory_mb=eff_mem,
        max_cost_usd=eff_cost,
        max_cpu_seconds=min(eff_wall, platform_policy.max_cpu_seconds),
        max_processes=eff_procs,
        max_input_bytes=eff_in,
        max_output_bytes=eff_out,
        sandbox_mode=sandbox_mode,
    )


def build_execution_binding_manifest(
    *,
    research_task: Mapping[str, Any],
    hypothesis_set: Mapping[str, Any],
    evidence_bundle: Mapping[str, Any],
    experiment_spec: Mapping[str, Any],
    tool_registry: ToolAllowlistRegistry,
    tool_parameters: Mapping[str, Any] | None,
    dataset_manifest_digest: str,
    attestor_id: str,
    attestor_policy_digest: str,
    sandbox_mode: str,
    sandbox_policy_digest: str,
    resource_policy_digest: str,
) -> dict[str, Any]:
    """Construct a verified ExecutionBindingManifest v1 linking W5-S2-B outputs to W5-S3."""
    validator = _load_w5_contract_validator()
    task_digest = validator.require_valid_w5_contract(research_task)
    hyp_digest = validator.require_valid_w5_contract(hypothesis_set)
    bundle_digest = validator.require_valid_w5_contract(evidence_bundle)
    spec_digest = validator.require_valid_w5_contract(experiment_spec)

    reg_digest = tool_registry.verify_integrity()
    tool_entry = tool_registry.resolve_active_tool(str(experiment_spec["allowlisted_tool_id"]))
    validated_params = tool_registry.validate_tool_parameters(tool_entry, tool_parameters)
    params_digest = jcs_sha256(validated_params)

    ds_manifest_sha = validate_sha256_hex(dataset_manifest_digest, label="dataset_manifest_digest")
    att_id = _validate_nonempty_trimmed(attestor_id, "attestor_id")
    att_pol_sha = validate_sha256_hex(attestor_policy_digest, label="attestor_policy_digest")
    sb_pol_sha = validate_sha256_hex(sandbox_policy_digest, label="sandbox_policy_digest")
    res_pol_sha = validate_sha256_hex(resource_policy_digest, label="resource_policy_digest")
    if sandbox_mode not in _VALID_SANDBOX_MODES:
        raise ValueError(f"unsupported sandbox_mode: {sandbox_mode!r}")

    exp_id = str(experiment_spec["experiment_id"])
    proto_digest = str(experiment_spec["protocol"]["protocol_digest"])
    manifest_id = f"EBM-{proto_digest[:12].upper()}"

    unsigned_body: dict[str, Any] = {
        "contract": "factory.w5.execution-binding-manifest",
        "contract_version": 1,
        "manifest_id": manifest_id,
        "project_id": str(experiment_spec["project_id"]),
        "research_task_id": str(research_task["task_id"]),
        "hypothesis_id": str(experiment_spec["hypothesis_id"]),
        "experiment_id": exp_id,
        "research_task_digest": task_digest,
        "hypothesis_set_digest": hyp_digest,
        "evidence_bundle_digest": bundle_digest,
        "evidence_bundle_provenance_digest": str(evidence_bundle["provenance_digest"]),
        "experiment_spec_digest": spec_digest,
        "protocol_digest": proto_digest,
        "tool_id": tool_entry.tool_id,
        "tool_version": tool_entry.version,
        "tool_code_revision": tool_entry.code_revision,
        "tool_registry_version": tool_registry.registry_version,
        "tool_registry_digest": reg_digest,
        "tool_parameters": validated_params,
        "tool_parameters_digest": params_digest,
        "dataset_fingerprint": str(experiment_spec["dataset_fingerprint"]),
        "dataset_manifest_digest": ds_manifest_sha,
        "attestor_id": att_id,
        "attestor_policy_digest": att_pol_sha,
        "sandbox_mode": sandbox_mode,
        "sandbox_policy_digest": sb_pol_sha,
        "resource_policy_digest": res_pol_sha,
    }
    req_digest = jcs_sha256(unsigned_body)
    manifest = dict(unsigned_body)
    manifest["execution_request_digest"] = req_digest

    # Self-verify immediately so builders never emit an invalid manifest.
    verify_execution_binding_manifest(
        manifest=manifest,
        experiment_spec=experiment_spec,
        tool_registry=tool_registry,
        expected_dataset_manifest_digest=ds_manifest_sha,
        expected_sandbox_policy_digest=sb_pol_sha,
        expected_resource_policy_digest=res_pol_sha,
        expected_attestor_policy_digest=att_pol_sha,
    )
    return manifest


def verify_execution_binding_manifest(
    *,
    manifest: Mapping[str, Any],
    experiment_spec: Mapping[str, Any],
    tool_registry: ToolAllowlistRegistry,
    expected_dataset_manifest_digest: str | None = None,
    expected_sandbox_policy_digest: str | None = None,
    expected_resource_policy_digest: str | None = None,
    expected_attestor_policy_digest: str | None = None,
) -> str:
    """Independently recompute and verify every cryptographic binding in ExecutionBindingManifest v1 (S3-14..S3-21)."""
    _validate_exact_keys(manifest, _BINDING_MANIFEST_REQUIRED_KEYS, "ExecutionBindingManifest")
    if manifest["contract"] != "factory.w5.execution-binding-manifest" or manifest["contract_version"] != 1:
        raise ValueError("invalid ExecutionBindingManifest contract/version")
    if not isinstance(manifest["manifest_id"], str) or not _SAFE_ID_RE.fullmatch(manifest["manifest_id"]):
        raise ValueError(f"invalid manifest_id: {manifest['manifest_id']!r}")

    validator = _load_w5_contract_validator()
    recomputed_spec_digest = validator.require_valid_w5_contract(experiment_spec)
    if manifest["experiment_spec_digest"] != recomputed_spec_digest:
        raise ValueError(
            f"binding_mismatch: experiment_spec_digest {manifest['experiment_spec_digest']!r} "
            f"!= recomputed {recomputed_spec_digest!r}"
        )
    if manifest["project_id"] != experiment_spec["project_id"]:
        raise PermissionError("binding_mismatch: manifest.project_id != experiment_spec.project_id")
    if manifest["hypothesis_id"] != experiment_spec["hypothesis_id"]:
        raise ValueError("binding_mismatch: manifest.hypothesis_id != experiment_spec.hypothesis_id")
    if manifest["experiment_id"] != experiment_spec["experiment_id"]:
        raise ValueError("binding_mismatch: manifest.experiment_id != experiment_spec.experiment_id")
    if manifest["dataset_fingerprint"] != experiment_spec["dataset_fingerprint"]:
        raise ValueError("binding_mismatch: manifest.dataset_fingerprint != experiment_spec.dataset_fingerprint")

    # Verify live ToolAllowlistRegistry integrity & exact tool identity/version/revision/params
    recomputed_reg_digest = tool_registry.verify_integrity()
    if manifest["tool_registry_version"] != tool_registry.registry_version:
        raise ValueError("binding_mismatch: tool_registry_version mismatch")
    if manifest["tool_registry_digest"] != recomputed_reg_digest:
        raise ValueError("binding_mismatch: tool_registry_digest mismatch")
    if manifest["tool_id"] != experiment_spec["allowlisted_tool_id"]:
        raise ValueError("binding_mismatch: manifest.tool_id != experiment_spec.allowlisted_tool_id")

    tool_entry = tool_registry.resolve_active_tool(str(manifest["tool_id"]))
    if manifest["tool_version"] != tool_entry.version:
        raise ValueError("binding_mismatch: tool_version mismatch against ToolAllowlistRegistry")
    if manifest["tool_code_revision"] != tool_entry.code_revision:
        raise ValueError("binding_mismatch: tool_code_revision mismatch against ToolAllowlistRegistry")

    validated_params = tool_registry.validate_tool_parameters(tool_entry, manifest["tool_parameters"])
    recomputed_params_digest = jcs_sha256(validated_params)
    if manifest["tool_parameters_digest"] != recomputed_params_digest:
        raise ValueError("binding_mismatch: tool_parameters_digest does not match tool_parameters")

    # Independently recompute protocol_digest using exact W5-S2-B canonical protocol material (S3-15)!
    protocol_material = {
        "research_task_digest": _validate_lower_hex(manifest["research_task_digest"], _SHA256_LOWER_RE, "research_task_digest"),
        "hypothesis_set_digest": _validate_lower_hex(manifest["hypothesis_set_digest"], _SHA256_LOWER_RE, "hypothesis_set_digest"),
        "evidence_bundle_digest": _validate_lower_hex(manifest["evidence_bundle_digest"], _SHA256_LOWER_RE, "evidence_bundle_digest"),
        "evidence_bundle_provenance_digest": _validate_lower_hex(
            manifest["evidence_bundle_provenance_digest"], _SHA256_LOWER_RE, "evidence_bundle_provenance_digest"
        ),
        "project_id": str(experiment_spec["project_id"]),
        "hypothesis_id": str(experiment_spec["hypothesis_id"]),
        "protocol_id": str(experiment_spec["protocol"]["protocol_id"]),
        "design_type": str(experiment_spec["protocol"]["design_type"]),
        "steps": list(experiment_spec["protocol"]["steps"]),
        "controls": list(experiment_spec["controls"]),
        "metrics": list(experiment_spec["metrics"]),
        "dataset_fingerprint": str(experiment_spec["dataset_fingerprint"]),
        "budget": dict(experiment_spec["budget"]),
        "stop_conditions": list(experiment_spec["stop_conditions"]),
        "seed": experiment_spec["seed"],
        "allowlisted_tool_id": tool_entry.tool_id,
        "tool_version": tool_entry.version,
        "tool_code_revision": tool_entry.code_revision,
        "tool_registry_version": tool_registry.registry_version,
        "tool_registry_digest": recomputed_reg_digest,
        "tool_parameters": validated_params,
    }
    recomputed_proto_digest = hashlib.sha256(
        _canonical_json_legacy(protocol_material).encode("utf-8")
    ).hexdigest()
    if manifest["protocol_digest"] != recomputed_proto_digest or experiment_spec["protocol"]["protocol_digest"] != recomputed_proto_digest:
        raise ValueError(
            f"binding_mismatch: protocol_digest {manifest['protocol_digest']!r} "
            f"!= independently recomputed {recomputed_proto_digest!r}"
        )

    # Check policy digests & optional expected overrides (S3-19, S3-21)
    ds_manifest_sha = _validate_lower_hex(manifest["dataset_manifest_digest"], _SHA256_LOWER_RE, "dataset_manifest_digest")
    sb_pol_sha = _validate_lower_hex(manifest["sandbox_policy_digest"], _SHA256_LOWER_RE, "sandbox_policy_digest")
    res_pol_sha = _validate_lower_hex(manifest["resource_policy_digest"], _SHA256_LOWER_RE, "resource_policy_digest")
    att_pol_sha = _validate_lower_hex(manifest["attestor_policy_digest"], _SHA256_LOWER_RE, "attestor_policy_digest")
    _validate_nonempty_trimmed(manifest["attestor_id"], "manifest.attestor_id")
    if manifest["sandbox_mode"] not in _VALID_SANDBOX_MODES:
        raise ValueError(f"invalid manifest.sandbox_mode: {manifest['sandbox_mode']!r}")

    if expected_dataset_manifest_digest is not None and ds_manifest_sha != expected_dataset_manifest_digest.lower():
        raise ValueError("binding_mismatch: dataset_manifest_digest mismatch (S3-19)")
    if expected_sandbox_policy_digest is not None and sb_pol_sha != expected_sandbox_policy_digest.lower():
        raise ValueError("binding_mismatch: sandbox_policy_digest mismatch (S3-21)")
    if expected_resource_policy_digest is not None and res_pol_sha != expected_resource_policy_digest.lower():
        raise ValueError("binding_mismatch: resource_policy_digest mismatch (S3-21)")
    if expected_attestor_policy_digest is not None and att_pol_sha != expected_attestor_policy_digest.lower():
        raise ValueError("binding_mismatch: attestor_policy_digest mismatch (S3-21)")

    # Recompute execution_request_digest over JCS(manifest without execution_request_digest)
    unsigned_view = {k: v for k, v in manifest.items() if k != "execution_request_digest"}
    recomputed_req_digest = jcs_sha256(unsigned_view)
    if manifest["execution_request_digest"] != recomputed_req_digest:
        raise ValueError("binding_mismatch: execution_request_digest mismatch")
    return recomputed_req_digest


# ---------------------------------------------------------------------------
# 4. ExecutionAuthorization v1 (Signer & Verifier, S3-01..S3-10)
# ---------------------------------------------------------------------------


def sign_execution_authorization(
    *,
    authorization_id: str,
    nonce: str,
    issued_by: str,
    issued_at: str,
    expires_at: str,
    audience: str,
    executor_id: str,
    manifest: Mapping[str, Any],
    max_wall_seconds: float,
    max_memory_mb: int,
    max_cost_usd: float,
    authorization_policy_digest: str,
    key_id: str,
    authorizer_private_key_seed_hex: str,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Create an Ed25519-signed ExecutionAuthorization v1 over RFC 8785 JCS + domain separation."""
    if not isinstance(authorization_id, str) or not _SAFE_ID_RE.fullmatch(authorization_id):
        raise ValueError(f"invalid authorization_id: {authorization_id!r}")
    nonce_clean = _validate_lower_hex(nonce, _NONCE_HEX_RE, "nonce")
    issuer_clean = _validate_nonempty_trimmed(issued_by, "issued_by")
    exec_clean = _validate_nonempty_trimmed(executor_id, "executor_id")
    att_clean = _validate_nonempty_trimmed(manifest["attestor_id"], "attestor_id")
    if len({issuer_clean, exec_clean, att_clean}) != 3:
        raise PermissionError(
            "role_separation_violation: issued_by, executor_id, and attestor_id must be three distinct identities"
        )
    iss_dt = _parse_iso_utc(issued_at, "issued_at")
    exp_dt = _parse_iso_utc(expires_at, "expires_at")
    if exp_dt <= iss_dt:
        raise ValueError("expires_at must be strictly after issued_at")

    unsigned_auth: dict[str, Any] = {
        "contract": "factory.w5.execution-authorization",
        "contract_version": 1,
        "authorization_id": authorization_id,
        "nonce": nonce_clean,
        "issued_by": issuer_clean,
        "issued_at": issued_at.strip(),
        "expires_at": expires_at.strip(),
        "audience": _validate_nonempty_trimmed(audience, "audience"),
        "executor_id": exec_clean,
        "attestor_id": att_clean,
        "attestor_policy_digest": _validate_lower_hex(manifest["attestor_policy_digest"], _SHA256_LOWER_RE, "attestor_policy_digest"),
        "execution_request_digest": _validate_lower_hex(manifest["execution_request_digest"], _SHA256_LOWER_RE, "execution_request_digest"),
        "project_id": _validate_nonempty_trimmed(manifest["project_id"], "project_id"),
        "experiment_id": _validate_nonempty_trimmed(manifest["experiment_id"], "experiment_id"),
        "experiment_spec_digest": _validate_lower_hex(manifest["experiment_spec_digest"], _SHA256_LOWER_RE, "experiment_spec_digest"),
        "protocol_digest": _validate_lower_hex(manifest["protocol_digest"], _SHA256_LOWER_RE, "protocol_digest"),
        "tool_id": _validate_nonempty_trimmed(manifest["tool_id"], "tool_id"),
        "tool_version": _validate_nonempty_trimmed(manifest["tool_version"], "tool_version"),
        "tool_code_revision": _validate_lower_hex(manifest["tool_code_revision"], _GIT_SHA40_LOWER_RE, "tool_code_revision"),
        "tool_registry_digest": _validate_lower_hex(manifest["tool_registry_digest"], _SHA256_LOWER_RE, "tool_registry_digest"),
        "max_wall_seconds": _validate_finite_num(max_wall_seconds, "auth.max_wall_seconds"),
        "max_memory_mb": int(max_memory_mb) if (not isinstance(max_memory_mb, bool) and isinstance(max_memory_mb, int) and max_memory_mb >= 16) else (_ for _ in ()).throw(ValueError("auth.max_memory_mb must be int >= 16")),
        "max_cost_usd": _validate_finite_num(max_cost_usd, "auth.max_cost_usd", allow_zero=True),
        "sandbox_mode": manifest["sandbox_mode"],
        "authorization_policy_digest": validate_sha256_hex(authorization_policy_digest, label="authorization_policy_digest"),
        "signature_algorithm": "Ed25519",
        "key_id": _validate_nonempty_trimmed(key_id, "key_id"),
    }
    sig_hex = _ed25519_sign_payload(
        authorizer_private_key_seed_hex,
        _domain_signing_bytes(AUTH_DOMAIN_TAG, unsigned_auth),
        require_production_crypto=require_production_crypto,
    )
    signed = dict(unsigned_auth)
    signed["signature"] = sig_hex
    return signed


@dataclass(frozen=True)
class VerifiedAuthorizationResult:
    """Result of full fail-closed ExecutionAuthorization + BindingManifest + 4-Tier verification."""

    authorization_id: str
    nonce: str
    project_id: str
    experiment_id: str
    authorization_digest: str
    execution_request_digest: str
    effective_limits: EffectiveResourceLimits
    checked_at: str


def verify_execution_authorization(
    *,
    authorization: Mapping[str, Any],
    manifest: Mapping[str, Any],
    experiment_spec: Mapping[str, Any],
    tool_registry: ToolAllowlistRegistry,
    trust_bundle: TrustBundle,
    platform_policy: PlatformResourcePolicy,
    expected_audience: str,
    expected_executor_id: str,
    expected_attestor_id: str,
    reference_time: str,
    max_grant_ttl_seconds: float = 3600.0,
    max_future_skew_seconds: float = 60.0,
    expected_dataset_manifest_digest: str | None = None,
    expected_sandbox_policy_digest: str | None = None,
    expected_resource_policy_digest: str | None = None,
    expected_attestor_policy_digest: str | None = None,
    expected_authorization_policy_digest: str | None = None,
    require_production_crypto: bool = False,
) -> VerifiedAuthorizationResult:
    """Fail-closed verification of ExecutionAuthorization v1, BindingManifest v1, TrustBundle, and 4-tier limits."""
    # 1. Closed schema check on ExecutionAuthorization v1
    _validate_exact_keys(authorization, _AUTHORIZATION_REQUIRED_KEYS, "ExecutionAuthorization")
    if authorization["contract"] != "factory.w5.execution-authorization" or authorization["contract_version"] != 1:
        raise ValueError("invalid ExecutionAuthorization contract/version")
    if authorization["signature_algorithm"] != "Ed25519":
        raise PermissionError(f"unsupported signature_algorithm: {authorization['signature_algorithm']!r}")
    auth_id = str(authorization["authorization_id"])
    if not _SAFE_ID_RE.fullmatch(auth_id):
        raise ValueError(f"invalid authorization_id: {auth_id!r}")
    nonce = _validate_lower_hex(authorization["nonce"], _NONCE_HEX_RE, "authorization.nonce")
    sig_hex = _validate_lower_hex(authorization["signature"], _ED25519_SIG_LOWER_RE, "authorization.signature")
    key_id = _validate_nonempty_trimmed(authorization["key_id"], "authorization.key_id")
    issued_by = _validate_nonempty_trimmed(authorization["issued_by"], "authorization.issued_by")
    executor_id = _validate_nonempty_trimmed(authorization["executor_id"], "authorization.executor_id")
    attestor_id = _validate_nonempty_trimmed(authorization["attestor_id"], "authorization.attestor_id")
    auth_pol_sha = _validate_lower_hex(
        authorization["authorization_policy_digest"],
        _SHA256_LOWER_RE,
        "authorization.authorization_policy_digest",
    )
    exp_aud = _validate_nonempty_trimmed(expected_audience, "expected_audience")
    exp_exec = _validate_nonempty_trimmed(expected_executor_id, "expected_executor_id")
    exp_att = _validate_nonempty_trimmed(expected_attestor_id, "expected_attestor_id")

    # 2. TrustBundle freshness & key/token revocation checks (S3-03..S3-05)
    now_dt = trust_bundle.assert_fresh(
        reference_time=reference_time,
        max_future_skew_seconds=max_future_skew_seconds,
    )
    authorizer_pub = trust_bundle.resolve_authorizer_pubkey(
        agent_id=issued_by,
        key_id=key_id,
        authorization_id=auth_id,
    )

    # 3. Ed25519 signature verification over RFC 8785 JCS + domain separation (S3-01, S3-02)
    unsigned_auth = {k: v for k, v in authorization.items() if k != "signature"}
    if not _ed25519_verify_payload(
        authorizer_pub,
        _domain_signing_bytes(AUTH_DOMAIN_TAG, unsigned_auth),
        sig_hex,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError(f"invalid_authorization_signature: Ed25519 verification failed for {auth_id!r}")

    # 4. Validity window, TTL cap, and future-skew checks (S3-06, S3-07)
    iss_dt = _parse_iso_utc(authorization["issued_at"], "authorization.issued_at")
    exp_dt = _parse_iso_utc(authorization["expires_at"], "authorization.expires_at")
    ttl_limit = _validate_finite_num(max_grant_ttl_seconds, "max_grant_ttl_seconds")
    skew_limit = _validate_finite_num(max_future_skew_seconds, "max_future_skew_seconds", allow_zero=True)
    if exp_dt <= iss_dt:
        raise PermissionError("invalid_grant_window: expires_at must be > issued_at")
    if (exp_dt - iss_dt).total_seconds() > ttl_limit:
        raise PermissionError(f"grant_ttl_exceeded: TTL exceeds {ttl_limit}s")
    if (iss_dt - now_dt).total_seconds() > skew_limit:
        raise PermissionError("grant_future_issued_at: issued_at is in the future beyond allowed skew (S3-07)")
    if now_dt > exp_dt:
        raise PermissionError("grant_expired: authorization is expired (S3-06)")

    # 5. Three-role identity separation & audience/recipient checks (S3-08, S3-09)
    if len({issued_by, executor_id, attestor_id}) != 3:
        raise PermissionError("role_separation_violation: issued_by, executor_id, and attestor_id must be distinct (S3-08)")
    if authorization["audience"] != exp_aud:
        raise PermissionError(f"audience_mismatch: got {authorization['audience']!r}, expected {exp_aud!r} (S3-09)")
    if executor_id != exp_exec:
        raise PermissionError(f"executor_mismatch: got {executor_id!r}, expected {exp_exec!r} (S3-09)")
    if attestor_id != exp_att:
        raise PermissionError(f"attestor_mismatch: got {attestor_id!r}, expected {exp_att!r} (S3-09)")
    if not trust_bundle.has_active_attestor_key(agent_id=attestor_id):
        raise PermissionError(f"unpinned_or_revoked_attestor: attestor {attestor_id!r} has no active pinned keys in TrustBundle")
    if (
        expected_authorization_policy_digest is not None
        and auth_pol_sha != validate_sha256_hex(expected_authorization_policy_digest, label="expected_authorization_policy_digest")
    ):
        raise PermissionError("authorization_policy_digest_mismatch")

    # 6. Independent ExecutionBindingManifest verification (S3-14..S3-21)
    req_digest = verify_execution_binding_manifest(
        manifest=manifest,
        experiment_spec=experiment_spec,
        tool_registry=tool_registry,
        expected_dataset_manifest_digest=expected_dataset_manifest_digest,
        expected_sandbox_policy_digest=expected_sandbox_policy_digest,
        expected_resource_policy_digest=expected_resource_policy_digest,
        expected_attestor_policy_digest=expected_attestor_policy_digest,
    )

    # 7. Exact field-by-field match between Authorization and BindingManifest
    for field_name in (
        "execution_request_digest",
        "project_id",
        "experiment_id",
        "experiment_spec_digest",
        "protocol_digest",
        "tool_id",
        "tool_version",
        "tool_code_revision",
        "tool_registry_digest",
        "attestor_id",
        "attestor_policy_digest",
        "sandbox_mode",
    ):
        if authorization[field_name] != manifest[field_name]:
            raise PermissionError(
                f"authorization_binding_mismatch: field {field_name!r} differs between Authorization and BindingManifest"
            )

    # 8. Four-tier resource limit enforcement (S3-20)
    tool_entry = tool_registry.resolve_active_tool(str(manifest["tool_id"]))
    effective_limits = compute_four_tier_effective_limits(
        experiment_spec=experiment_spec,
        tool_limits_wall=tool_entry.limits.max_wall_seconds,
        tool_limits_memory=tool_entry.limits.max_memory_mb,
        tool_limits_cost=tool_entry.limits.max_cost_usd,
        auth_wall=authorization["max_wall_seconds"],
        auth_memory=authorization["max_memory_mb"],
        auth_cost=authorization["max_cost_usd"],
        sandbox_mode=str(authorization["sandbox_mode"]),
        platform_policy=platform_policy,
    )

    return VerifiedAuthorizationResult(
        authorization_id=auth_id,
        nonce=nonce,
        project_id=str(manifest["project_id"]),
        experiment_id=str(manifest["experiment_id"]),
        authorization_digest=jcs_sha256(authorization),
        execution_request_digest=req_digest,
        effective_limits=effective_limits,
        checked_at=reference_time.strip(),
    )


# ---------------------------------------------------------------------------
# 5. Persistent SQLite ExecutionLedgerStore (Anti-Replay & Single-Active Lock)
# ---------------------------------------------------------------------------


class ExecutionLedgerStore:
    """Persistent SQLite anti-replay authorization & single-active lock store (W5-S3-A).

    Guarantees:
    - Refuses `:memory:` fail-closed so anti-replay state survives process restarts (S3-12).
    - Preflight-checks existing SQLite files read-only (`?mode=ro`) refusing authoritative
      UPKB / World Intelligence / Task Ledger / arbitrary foreign tables (S3-32).
    - Uses `WAL`, `synchronous=FULL`, `foreign_keys=ON`, and `BEGIN IMMEDIATE` transactions.
    - Enforces `UNIQUE(authorization_id)` and `UNIQUE(nonce)` with irreversible grant
      lifecycle (`RESERVED -> STARTED -> CONSUMED | BURNED`).
    """

    def __init__(self, db_path: Path | str) -> None:
        raw_str = "" if db_path is None else str(db_path).strip()
        if (
            not raw_str
            or raw_str == ":memory:"
            or ":memory:" in raw_str.lower()
            or raw_str.lower().startswith("file:")
            or "mode=memory" in raw_str.lower()
        ):
            raise ValueError(
                "persistent_ledger_required: ExecutionLedgerStore refuses :memory: and SQLite memory URIs"
            )
        self.db_path = Path(db_path)
        if self.db_path.exists():
            self._preflight_check_readonly(self.db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @staticmethod
    def _check_tables(existing: set[str]) -> None:
        forbidden = sorted(existing & _FORBIDDEN_AUTHORITATIVE_TABLES)
        if forbidden:
            raise PermissionError(
                f"authoritative_upkb_write_forbidden: ExecutionLedgerStore refuses authoritative tables {forbidden!r}"
            )
        foreign = sorted(existing - _ALLOWED_LEDGER_TABLES)
        if foreign:
            raise PermissionError(
                f"ephemeral_store_isolation_violation: ExecutionLedgerStore refuses foreign tables {foreign!r}"
            )

    @classmethod
    def _preflight_check_readonly(cls, target: Path) -> None:
        ro = sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            tables = {
                str(r[0])
                for r in ro.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
        finally:
            ro.close()
        cls._check_tables(tables)

    @contextlib.contextmanager
    def _connect(self, *, write: bool = False):
        conn = sqlite3.connect(str(self.db_path), timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 15000;")
        try:
            if write:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    yield conn
                    conn.execute("COMMIT")
                except Exception:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            else:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.db_path), timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = FULL;")
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("BEGIN IMMEDIATE")
            existing = {
                str(r["name"])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
            self._check_tables(existing)
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS w5_s3_authorizations (
                    authorization_id TEXT PRIMARY KEY,
                    nonce TEXT NOT NULL UNIQUE,
                    experiment_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    authorization_digest TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('RESERVED', 'STARTED', 'CONSUMED', 'BURNED')),
                    owner_pid INTEGER NOT NULL,
                    owner_token TEXT NOT NULL,
                    reserved_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS w5_s3_active_locks (
                    experiment_id TEXT PRIMARY KEY,
                    execution_id TEXT NOT NULL UNIQUE,
                    owner_pid INTEGER NOT NULL,
                    owner_token TEXT NOT NULL,
                    acquired_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS w5_s3_receipts (
                    execution_id TEXT PRIMARY KEY,
                    experiment_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    receipt_digest TEXT NOT NULL,
                    provenance_receipt_sha256 TEXT NOT NULL,
                    telemetry_envelope_sha256 TEXT NOT NULL,
                    execution_succeeded INTEGER NOT NULL CHECK(execution_succeeded IN (0, 1)),
                    recorded_at TEXT NOT NULL
                )
                """
            )
            for table_name, required_cols in (
                ("w5_s3_authorizations", _REQUIRED_AUTH_TABLE_COLS),
                ("w5_s3_active_locks", _REQUIRED_LOCK_TABLE_COLS),
                ("w5_s3_receipts", _REQUIRED_RECEIPT_TABLE_COLS),
            ):
                cols = {str(r["name"]) for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}
                if cols != required_cols:
                    missing = sorted(required_cols - cols)
                    extra = sorted(cols - required_cols)
                    raise RuntimeError(
                        f"incompatible_ledger_schema: table {table_name!r} column mismatch "
                        f"(missing={missing!r}, extra={extra!r})"
                    )
            # Verify UNIQUE constraint on w5_s3_authorizations.nonce
            has_unique_nonce = False
            for idx_row in conn.execute("PRAGMA index_list(w5_s3_authorizations)").fetchall():
                if int(idx_row["unique"]) == 1:
                    idx_name = str(idx_row["name"])
                    idx_cols = [str(c["name"]) for c in conn.execute(f'PRAGMA index_info("{idx_name}")').fetchall()]
                    if idx_cols == ["nonce"]:
                        has_unique_nonce = True
                        break
            if not has_unique_nonce:
                raise RuntimeError("incompatible_ledger_schema: w5_s3_authorizations missing UNIQUE(nonce) constraint")
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def reserve_authorization_and_lock(
        self,
        *,
        verified_auth: VerifiedAuthorizationResult,
        experiment_id: str,
        project_id: str,
        execution_id: str,
        owner_pid: int,
        owner_token: str,
        reserved_at: str,
    ) -> None:
        """Atomically reserve single-use grant + acquire single-active experiment lock (S3-10, S3-28)."""
        if not isinstance(verified_auth, VerifiedAuthorizationResult):
            raise TypeError("verified_auth must be a VerifiedAuthorizationResult")
        exp_clean = _validate_nonempty_trimmed(experiment_id, "experiment_id")
        proj_clean = _validate_nonempty_trimmed(project_id, "project_id")
        exec_clean = _validate_nonempty_trimmed(execution_id, "execution_id")
        if verified_auth.experiment_id != exp_clean or verified_auth.project_id != proj_clean:
            raise PermissionError(
                "authorization_scope_mismatch: verified_auth experiment_id/project_id does not match lock target"
            )
        _parse_iso_utc(reserved_at, "reserved_at")
        if isinstance(owner_pid, bool) or not isinstance(owner_pid, int) or owner_pid < 1:
            raise ValueError("owner_pid must be a positive integer")
        tok = _validate_nonempty_trimmed(owner_token, "owner_token")
        with self._connect(write=True) as conn:
            dup_auth = conn.execute(
                "SELECT state FROM w5_s3_authorizations WHERE authorization_id = ? OR nonce = ?",
                (verified_auth.authorization_id, verified_auth.nonce),
            ).fetchone()
            if dup_auth is not None:
                raise PermissionError(
                    f"authorization_replay_detected: authorization_id {verified_auth.authorization_id!r} "
                    f"or nonce already used (state={dup_auth['state']!r})"
                )
            active_lock = conn.execute(
                "SELECT execution_id, owner_pid FROM w5_s3_active_locks WHERE experiment_id = ?",
                (exp_clean,),
            ).fetchone()
            if active_lock is not None:
                raise PermissionError(
                    f"duplicate_active_execution: experiment_id {exp_clean!r} is already locked "
                    f"by execution_id {active_lock['execution_id']!r}"
                )
            conn.execute(
                """
                INSERT INTO w5_s3_authorizations(
                    authorization_id, nonce, experiment_id, project_id, authorization_digest,
                    state, owner_pid, owner_token, reserved_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'RESERVED', ?, ?, ?, ?)
                """,
                (
                    verified_auth.authorization_id,
                    verified_auth.nonce,
                    exp_clean,
                    proj_clean,
                    verified_auth.authorization_digest,
                    owner_pid,
                    tok,
                    reserved_at.strip(),
                    reserved_at.strip(),
                ),
            )
            conn.execute(
                """
                INSERT INTO w5_s3_active_locks(experiment_id, execution_id, owner_pid, owner_token, acquired_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (exp_clean, exec_clean, owner_pid, tok, reserved_at.strip()),
            )

    def transition_grant_state(
        self,
        *,
        authorization_id: str,
        new_state: str,
        owner_token: str,
        updated_at: str,
        release_experiment_id: str | None = None,
    ) -> None:
        """Enforce irreversible monotonic grant lifecycle: RESERVED -> STARTED -> CONSUMED|BURNED (or RESERVED -> BURNED)."""
        if new_state not in _VALID_GRANT_STATES or new_state == "RESERVED":
            raise ValueError(f"invalid target grant state: {new_state!r}")
        tok = _validate_nonempty_trimmed(owner_token, "owner_token")
        _parse_iso_utc(updated_at, "updated_at")
        with self._connect(write=True) as conn:
            row = conn.execute(
                "SELECT state, owner_token, experiment_id FROM w5_s3_authorizations WHERE authorization_id = ?",
                (authorization_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown authorization_id: {authorization_id!r}")
            current = str(row["state"])
            if str(row["owner_token"]) != tok:
                raise PermissionError("owner_token_mismatch: caller does not own this grant reservation")
            if release_experiment_id is not None and release_experiment_id != str(row["experiment_id"]):
                raise PermissionError(
                    "release_experiment_mismatch: cannot release lock for a different experiment_id"
                )
            allowed_next = {
                "RESERVED": {"STARTED", "BURNED"},
                "STARTED": {"CONSUMED", "BURNED"},
                "CONSUMED": set(),
                "BURNED": set(),
            }
            if new_state not in allowed_next[current]:
                raise ValueError(
                    f"invalid_grant_transition: cannot transition {authorization_id!r} from {current!r} to {new_state!r}"
                )
            conn.execute(
                "UPDATE w5_s3_authorizations SET state = ?, updated_at = ? WHERE authorization_id = ?",
                (new_state, updated_at.strip(), authorization_id),
            )
            if new_state in {"CONSUMED", "BURNED"} and release_experiment_id is not None:
                conn.execute(
                    "DELETE FROM w5_s3_active_locks WHERE experiment_id = ? AND owner_token = ?",
                    (release_experiment_id, tok),
                )

    def get_grant_state(self, authorization_id: str) -> str | None:
        with self._connect(write=False) as conn:
            row = conn.execute(
                "SELECT state FROM w5_s3_authorizations WHERE authorization_id = ?",
                (authorization_id,),
            ).fetchone()
            return str(row["state"]) if row is not None else None

    def is_experiment_locked(self, experiment_id: str) -> bool:
        with self._connect(write=False) as conn:
            row = conn.execute(
                "SELECT 1 FROM w5_s3_active_locks WHERE experiment_id = ?",
                (experiment_id,),
            ).fetchone()
            return row is not None

    def record_verified_receipt(
        self,
        *,
        verified_dag: VerifiedReceiptDAGResult,
        recorded_at: str,
    ) -> None:
        if not isinstance(verified_dag, VerifiedReceiptDAGResult):
            raise TypeError("verified_dag must be a VerifiedReceiptDAGResult")
        _parse_iso_utc(recorded_at, "recorded_at")
        with self._connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO w5_s3_receipts(
                    execution_id, experiment_id, project_id, receipt_digest,
                    provenance_receipt_sha256, telemetry_envelope_sha256,
                    execution_succeeded, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    verified_dag.execution_id,
                    verified_dag.experiment_id,
                    verified_dag.project_id,
                    verified_dag.execution_receipt_digest,
                    verified_dag.provenance_receipt_sha256,
                    verified_dag.telemetry_envelope_sha256,
                    1 if verified_dag.execution_succeeded else 0,
                    recorded_at.strip(),
                ),
            )


# ---------------------------------------------------------------------------
# 6. Acyclic 3-Step Receipt DAG Builder & Verifier (S3-29, S3-30, S3-32)
# ---------------------------------------------------------------------------


def _validate_safe_posix_relpath(rel_path: Any, label: str) -> str:
    if not isinstance(rel_path, str) or not rel_path or rel_path != rel_path.strip():
        raise ValueError(f"{label} must be a non-empty trimmed POSIX relative path")
    if "\x00" in rel_path or "\\" in rel_path or rel_path.startswith("/") or ":" in rel_path:
        raise ValueError(f"{label} must be a safe POSIX relative path without leading '/', '\\', ':', or NUL")
    segments = rel_path.split("/")
    if any(seg in {"", ".", ".."} for seg in segments):
        raise ValueError(f"{label} contains forbidden empty/'.'/'..' path segment: {rel_path!r}")
    return rel_path


def _validate_resource_usage(obj: Mapping[str, Any], label: str = "resource_usage") -> dict[str, Any]:
    _validate_exact_keys(obj, _RESOURCE_USAGE_KEYS, label)
    out: dict[str, Any] = {}
    for k in ("wall_seconds", "cpu_seconds", "peak_memory_mb"):
        out[k] = _validate_finite_num(obj[k], f"{label}.{k}", allow_zero=True)
    for k in ("output_bytes", "artifact_count"):
        v = obj[k]
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise ValueError(f"{label}.{k} must be non-negative int")
        out[k] = v
    return out


def _validate_artifact_manifests(
    items: Any,
    *,
    require_sorted: bool,
    label: str = "artifact_manifests",
) -> list[dict[str, Any]]:
    if not isinstance(items, (list, tuple)):
        raise ValueError(f"{label} must be a list of artifact manifest objects")
    validated: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for idx, item in enumerate(items):
        if not isinstance(item, Mapping):
            raise ValueError(f"{label}[{idx}] must be an object")
        _validate_exact_keys(item, _ARTIFACT_MANIFEST_KEYS, f"{label}[{idx}]")
        rel = _validate_safe_posix_relpath(item["relative_path"], f"{label}[{idx}].relative_path")
        if rel in seen_paths:
            raise ValueError(f"{label} contains duplicate relative_path {rel!r}")
        seen_paths.add(rel)
        sz = item["size_bytes"]
        if isinstance(sz, bool) or not isinstance(sz, int) or sz < 0:
            raise ValueError(f"{label}[{idx}].size_bytes must be non-negative int")
        sha = _validate_lower_hex(item["sha256"], _SHA256_LOWER_RE, f"{label}[{idx}].sha256")
        validated.append({"relative_path": rel, "size_bytes": sz, "sha256": sha})
    sorted_list = sorted(validated, key=lambda a: a["relative_path"])
    if require_sorted and validated != sorted_list:
        raise ValueError(f"{label} must be sorted lexicographically by relative_path")
    return sorted_list


def _validate_auth_verification_result(
    obj: Mapping[str, Any],
    label: str = "authorization_verification_result",
) -> dict[str, Any]:
    _validate_exact_keys(obj, _AUTH_VERIF_RESULT_KEYS, label)
    if not isinstance(obj["verified"], bool) or obj["verified"] is not True:
        raise PermissionError(f"{label}.verified must be boolean True")
    kid = _validate_nonempty_trimmed(obj["key_id"], f"{label}.key_id")
    tbv = _validate_nonempty_trimmed(obj["trust_bundle_version"], f"{label}.trust_bundle_version")
    rsv = _validate_nonempty_trimmed(obj["revocation_snapshot_version"], f"{label}.revocation_snapshot_version")
    _parse_iso_utc(obj["checked_at"], f"{label}.checked_at")
    return {
        "verified": True,
        "key_id": kid,
        "trust_bundle_version": tbv,
        "revocation_snapshot_version": rsv,
        "checked_at": str(obj["checked_at"]).strip(),
    }


def _validate_sandbox_capability_report(
    obj: Mapping[str, Any],
    label: str = "sandbox_capability_report",
) -> dict[str, Any]:
    _validate_exact_keys(obj, _SANDBOX_CAP_KEYS, label)
    os_name = _validate_nonempty_trimmed(obj["os"], f"{label}.os")
    backend_id = _validate_nonempty_trimmed(obj["backend_id"], f"{label}.backend_id")
    if obj["sandbox_mode"] not in _VALID_SANDBOX_MODES:
        raise ValueError(f"invalid {label}.sandbox_mode: {obj['sandbox_mode']!r}")
    if obj["trust_tier"] not in _VALID_TRUST_TIERS:
        raise ValueError(f"invalid {label}.trust_tier: {obj['trust_tier']!r}")
    if not isinstance(obj["external_anti_rollback"], bool):
        raise ValueError(f"{label}.external_anti_rollback must be boolean")
    enforced_raw = obj["enforced_controls"]
    unenforced_raw = obj["unenforced_controls"]
    if not isinstance(enforced_raw, list) or not isinstance(unenforced_raw, list):
        raise ValueError(f"{label}.enforced_controls and unenforced_controls must be lists")
    enforced = [_validate_nonempty_trimmed(c, f"{label}.enforced_controls") for c in enforced_raw]
    unenforced = [_validate_nonempty_trimmed(c, f"{label}.unenforced_controls") for c in unenforced_raw]
    overlap = sorted(set(enforced) & set(unenforced))
    if overlap:
        raise ValueError(f"{label} lists controls as both enforced and unenforced: {overlap!r}")
    return {
        "os": os_name,
        "backend_id": backend_id,
        "sandbox_mode": str(obj["sandbox_mode"]),
        "trust_tier": str(obj["trust_tier"]),
        "external_anti_rollback": bool(obj["external_anti_rollback"]),
        "enforced_controls": enforced,
        "unenforced_controls": unenforced,
    }


def compute_canonical_dataset_manifest(
    input_artifacts: Mapping[str, bytes],
) -> tuple[dict[str, Any], str]:
    """Compute canonical Section 6.1 dataset_manifest and its JCS SHA-256 digest from actual input bytes."""
    if not isinstance(input_artifacts, Mapping):
        raise TypeError("input_artifacts must be a mapping of POSIX relative_path -> bytes")
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    total_size_bytes = 0
    for rel_raw, raw_bytes in input_artifacts.items():
        rel = _validate_safe_posix_relpath(rel_raw, "input_artifacts.relative_path")
        if rel in seen:
            raise ValueError(f"duplicate relative_path in input_artifacts: {rel!r}")
        seen.add(rel)
        if not isinstance(raw_bytes, bytes):
            raise TypeError(f"input_artifacts[{rel!r}] must be bytes, got {type(raw_bytes).__name__}")
        sz = len(raw_bytes)
        total_size_bytes += sz
        entries.append(
            {
                "relative_path": rel,
                "size_bytes": sz,
                "sha256": hashlib.sha256(raw_bytes).hexdigest(),
            }
        )
    entries.sort(key=lambda e: e["relative_path"])
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "entries": entries,
        "total_size_bytes": total_size_bytes,
        "entry_count": len(entries),
    }
    return manifest, jcs_sha256(manifest)


class VerifiedArtifactBundle:
    """Deeply immutable proof that actual staged input AND output artifact bytes were hashed and verified (P1-1)."""

    __slots__ = (
        "_input_entries",
        "_input_total_size_bytes",
        "_input_digest",
        "_artifact_manifests",
        "_output_digest",
        "_verification_digest",
    )

    def __init__(
        self,
        *,
        input_artifacts: Mapping[str, bytes],
        output_artifacts: Mapping[str, bytes],
    ) -> None:
        in_manifest, in_sha = compute_canonical_dataset_manifest(input_artifacts)
        frozen_in_entries = tuple(MappingProxyType(dict(e)) for e in in_manifest["entries"])
        in_total = int(in_manifest["total_size_bytes"])

        if not isinstance(output_artifacts, Mapping):
            raise TypeError("output_artifacts must be a mapping of POSIX relative_path -> bytes")
        out_entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        for rel_raw, raw_bytes in output_artifacts.items():
            rel = _validate_safe_posix_relpath(rel_raw, "output_artifacts.relative_path")
            if rel in seen:
                raise ValueError(f"duplicate relative_path in output_artifacts: {rel!r}")
            seen.add(rel)
            if not isinstance(raw_bytes, bytes):
                raise TypeError(f"output_artifacts[{rel!r}] must be bytes, got {type(raw_bytes).__name__}")
            out_entries.append(
                {
                    "relative_path": rel,
                    "size_bytes": len(raw_bytes),
                    "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                }
            )
        out_entries.sort(key=lambda e: e["relative_path"])
        out_sha = jcs_sha256(out_entries)
        frozen_out_entries = tuple(MappingProxyType(dict(e)) for e in out_entries)
        verif_sha = jcs_sha256(
            {
                "input_manifest": in_manifest,
                "input_digest": in_sha,
                "output_digest": out_sha,
                "artifact_manifests": out_entries,
            }
        )
        object.__setattr__(self, "_input_entries", frozen_in_entries)
        object.__setattr__(self, "_input_total_size_bytes", in_total)
        object.__setattr__(self, "_input_digest", in_sha)
        object.__setattr__(self, "_artifact_manifests", frozen_out_entries)
        object.__setattr__(self, "_output_digest", out_sha)
        object.__setattr__(self, "_verification_digest", verif_sha)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"VerifiedArtifactBundle is immutable; cannot set attribute {name!r}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"VerifiedArtifactBundle is immutable; cannot delete attribute {name!r}")

    @property
    def input_entries(self) -> tuple[Mapping[str, Any], ...]:
        return self._input_entries

    @property
    def input_digest(self) -> str:
        return self._input_digest

    @property
    def output_digest(self) -> str:
        return self._output_digest

    @property
    def artifact_manifests(self) -> tuple[Mapping[str, Any], ...]:
        return self._artifact_manifests

    @property
    def verification_digest(self) -> str:
        return self._verification_digest

    def to_input_manifest(self) -> dict[str, Any]:
        plain_in = [dict(e) for e in self._input_entries]
        return {
            "schema_version": 1,
            "entries": plain_in,
            "total_size_bytes": self._input_total_size_bytes,
            "entry_count": len(plain_in),
        }

    def to_manifest_list(self) -> list[dict[str, Any]]:
        return [dict(e) for e in self._artifact_manifests]

    def verify_integrity(self) -> str:
        in_manifest = self.to_input_manifest()
        recomputed_in = jcs_sha256(in_manifest)
        if recomputed_in != self._input_digest:
            raise PermissionError("artifact_bundle_tamper: input_digest mismatch")
        plain_out = self.to_manifest_list()
        recomputed_out = jcs_sha256(plain_out)
        if recomputed_out != self._output_digest:
            raise PermissionError("artifact_bundle_tamper: output_digest mismatch")
        recomputed_verif = jcs_sha256(
            {
                "input_manifest": in_manifest,
                "input_digest": recomputed_in,
                "output_digest": recomputed_out,
                "artifact_manifests": plain_out,
            }
        )
        if recomputed_verif != self._verification_digest:
            raise PermissionError("artifact_bundle_tamper: verification_digest mismatch")
        return recomputed_verif


def build_verified_artifact_bundle(
    *,
    input_artifacts: Mapping[str, bytes],
    output_artifacts: Mapping[str, bytes],
) -> VerifiedArtifactBundle:
    """Hash actual staged input AND output artifact bytes into an immutable VerifiedArtifactBundle proof (P1-1)."""
    return VerifiedArtifactBundle(input_artifacts=input_artifacts, output_artifacts=output_artifacts)


def sign_execution_telemetry_envelope(
    *,
    execution_id: str,
    experiment_id: str,
    project_id: str,
    executor_id: str,
    attestor_id: str,
    authorization_id: str,
    nonce: str,
    authorization_digest: str,
    experiment_spec_digest: str,
    protocol_digest: str,
    tool_registry_digest: str,
    execution_request_digest: str,
    sandbox_policy_digest: str,
    resource_policy_digest: str,
    attestor_policy_digest: str,
    input_digest: str,
    output_digest: str,
    termination_reason: str,
    exit_status: int,
    execution_succeeded: bool,
    started_at: str,
    finished_at: str,
    resource_usage: Mapping[str, Any],
    artifact_manifests: tuple[Mapping[str, Any], ...] | list[Mapping[str, Any]],
    authorization_verification_result: Mapping[str, Any],
    sandbox_capability_report: Mapping[str, Any],
    key_id: str,
    attestor_private_key_seed_hex: str,
    verified_artifact_bundle: VerifiedArtifactBundle | None = None,
    require_production_crypto: bool = False,
) -> dict[str, Any]:
    """Step 1 of the acyclic Receipt DAG: build and Ed25519-sign ExecutionTelemetryEnvelope v2."""
    if termination_reason not in _VALID_TERMINATION_REASONS:
        raise ValueError(f"invalid termination_reason: {termination_reason!r}")
    if isinstance(exit_status, bool) or not isinstance(exit_status, int):
        raise ValueError("exit_status must be an integer")
    if not isinstance(execution_succeeded, bool):
        raise ValueError("execution_succeeded must be a boolean")
    if execution_succeeded and (exit_status != 0 or termination_reason != "COMPLETED"):
        raise ValueError("execution_succeeded=True requires exit_status==0 and termination_reason=='COMPLETED'")
    s_dt = _parse_iso_utc(started_at, "started_at")
    f_dt = _parse_iso_utc(finished_at, "finished_at")
    if f_dt < s_dt:
        raise ValueError("finished_at must be >= started_at")

    clean_usage = _validate_resource_usage(resource_usage, "resource_usage")
    clean_auth_res = _validate_auth_verification_result(
        authorization_verification_result, "authorization_verification_result"
    )
    clean_cap = _validate_sandbox_capability_report(sandbox_capability_report, "sandbox_capability_report")
    sorted_artifacts = _validate_artifact_manifests(artifact_manifests, require_sorted=False, label="artifact_manifests")
    if clean_usage["artifact_count"] != len(sorted_artifacts):
        raise ValueError("resource_usage.artifact_count must match len(artifact_manifests)")
    if clean_usage["output_bytes"] < sum(a["size_bytes"] for a in sorted_artifacts):
        raise ValueError("resource_usage.output_bytes cannot be less than sum(artifact_manifests.size_bytes)")

    clean_input_digest = validate_sha256_hex(input_digest, label="input_digest")
    clean_output_digest = validate_sha256_hex(output_digest, label="output_digest")

    # P1-1: execution_succeeded=True MUST NOT be signed without cryptographic proof that actual
    # input/output artifact bytes were verified and match artifact_manifests + output_digest.
    if execution_succeeded and verified_artifact_bundle is None:
        raise PermissionError(
            "unverified_artifacts_forbidden: execution_succeeded=True requires verified_artifact_bundle "
            "proving actual output artifact bytes match manifest SHA-256 and output_digest (P1-1)"
        )
    if verified_artifact_bundle is not None:
        if not isinstance(verified_artifact_bundle, VerifiedArtifactBundle):
            raise TypeError("verified_artifact_bundle must be a VerifiedArtifactBundle")
        verified_artifact_bundle.verify_integrity()
        if verified_artifact_bundle.input_digest != clean_input_digest:
            raise PermissionError("artifact_verification_mismatch: verified_artifact_bundle.input_digest != input_digest")
        if verified_artifact_bundle.output_digest != clean_output_digest:
            raise PermissionError("artifact_verification_mismatch: verified_artifact_bundle.output_digest != output_digest")
        if verified_artifact_bundle.to_manifest_list() != sorted_artifacts:
            raise PermissionError(
                "artifact_verification_mismatch: artifact_manifests does not match verified_artifact_bundle"
            )

    unsigned_env: dict[str, Any] = {
        "contract": "factory.w5.execution-telemetry-envelope",
        "contract_version": 2,
        "execution_id": _validate_nonempty_trimmed(execution_id, "execution_id"),
        "experiment_id": _validate_nonempty_trimmed(experiment_id, "experiment_id"),
        "project_id": _validate_nonempty_trimmed(project_id, "project_id"),
        "executor_id": _validate_nonempty_trimmed(executor_id, "executor_id"),
        "attestor_id": _validate_nonempty_trimmed(attestor_id, "attestor_id"),
        "authorization_id": _validate_nonempty_trimmed(authorization_id, "authorization_id"),
        "nonce": _validate_lower_hex(nonce, _NONCE_HEX_RE, "nonce"),
        "authorization_digest": validate_sha256_hex(authorization_digest, label="authorization_digest"),
        "experiment_spec_digest": validate_sha256_hex(experiment_spec_digest, label="experiment_spec_digest"),
        "protocol_digest": validate_sha256_hex(protocol_digest, label="protocol_digest"),
        "tool_registry_digest": validate_sha256_hex(tool_registry_digest, label="tool_registry_digest"),
        "execution_request_digest": validate_sha256_hex(execution_request_digest, label="execution_request_digest"),
        "sandbox_policy_digest": validate_sha256_hex(sandbox_policy_digest, label="sandbox_policy_digest"),
        "resource_policy_digest": validate_sha256_hex(resource_policy_digest, label="resource_policy_digest"),
        "attestor_policy_digest": validate_sha256_hex(attestor_policy_digest, label="attestor_policy_digest"),
        "input_digest": clean_input_digest,
        "output_digest": clean_output_digest,
        "termination_reason": termination_reason,
        "exit_status": exit_status,
        "execution_succeeded": execution_succeeded,
        "started_at": started_at.strip(),
        "finished_at": finished_at.strip(),
        "resource_usage": clean_usage,
        "artifact_manifests": sorted_artifacts,
        "authorization_verification_result": clean_auth_res,
        "sandbox_capability_report": clean_cap,
        "signature_algorithm": "Ed25519",
        "key_id": _validate_nonempty_trimmed(key_id, "key_id"),
    }
    sig_hex = _ed25519_sign_payload(
        attestor_private_key_seed_hex,
        _domain_signing_bytes(TELEMETRY_DOMAIN_TAG, unsigned_env),
        require_production_crypto=require_production_crypto,
    )
    signed = dict(unsigned_env)
    signed["signature"] = sig_hex
    return signed


@dataclass(frozen=True)
class VerifiedReceiptDAGResult:
    """Verified top-down acyclic Receipt DAG result (never auto-promotes to VERIFIED/PUBLISHED)."""

    execution_id: str
    experiment_id: str
    project_id: str
    execution_receipt_digest: str
    provenance_receipt_sha256: str
    telemetry_envelope_sha256: str
    execution_succeeded: bool
    termination_reason: str
    exit_status: int
    proposed_state: str = "EXECUTED"
    state_committed: bool = False


def verify_execution_receipt_dag(
    *,
    execution_receipt: Mapping[str, Any],
    raw_provenance_receipt: str | bytes,
    telemetry_envelope: Mapping[str, Any],
    trust_bundle: TrustBundle,
    reference_time: str,
    expected_project_id: str,
    expected_experiment_id: str,
    expected_executor_id: str,
    expected_attestor_id: str,
    expected_experiment_spec_digest: str,
    expected_protocol_digest: str,
    expected_tool_registry_digest: str,
    expected_authorization_digest: str,
    expected_input_digest: str,
    expected_provenance_issuer_id: str | None = None,
    expected_input_artifacts: Mapping[str, bytes] | None = None,
    expected_output_artifacts: Mapping[str, bytes] | None = None,
    require_production_crypto: bool = False,
) -> VerifiedReceiptDAGResult:
    """Verify the strict 3-step acyclic Receipt DAG top-down against independent expected anchors (S3-29, S3-30).

    Chain verified (zero hash cycles):
      ExecutionReceipt v1
        --[evidence_provenance_receipt_sha256]--> factory.evidence-provenance-receipt v2 (UTF-8 bytes)
          --[evidence_payload.execution_telemetry_envelope_sha256]--> ExecutionTelemetryEnvelope v2
    """
    if expected_attestor_id == expected_executor_id:
        raise PermissionError("role_separation_violation: expected_attestor_id must differ from expected_executor_id")
    trust_bundle.assert_fresh(reference_time=reference_time)

    # 1. Verify frozen W5-S0 ExecutionReceipt v1 + S3 mandatory evidence_provenance_receipt_sha256
    validator = _load_w5_contract_validator()
    if (
        not isinstance(execution_receipt, Mapping)
        or execution_receipt.get("contract") != "factory.w5.execution-receipt"
        or execution_receipt.get("contract_version") != 1
    ):
        raise validator.W5ContractValidationError("invalid ExecutionReceipt v1 contract/version")
    receipt_digest = validator.require_valid_w5_contract(execution_receipt)
    if "evidence_provenance_receipt_sha256" not in execution_receipt:
        raise ValueError("missing_provenance_hash: S3 requires ExecutionReceipt.evidence_provenance_receipt_sha256")
    expected_prov_sha = _validate_lower_hex(
        execution_receipt["evidence_provenance_receipt_sha256"],
        _SHA256_LOWER_RE,
        "execution_receipt.evidence_provenance_receipt_sha256",
    )

    # 2. Verify factory.evidence-provenance-receipt v2 (digest computed over UTF-8 bytes of canonical receipt!)
    if isinstance(raw_provenance_receipt, str):
        prov_bytes = raw_provenance_receipt.encode("utf-8")
    elif isinstance(raw_provenance_receipt, bytes):
        prov_bytes = raw_provenance_receipt
    else:
        raise ValueError("raw_provenance_receipt must be canonical UTF-8 str or bytes")
    actual_prov_sha = hashlib.sha256(prov_bytes).hexdigest()
    if actual_prov_sha != expected_prov_sha:
        raise PermissionError(
            f"provenance_digest_mismatch: UTF-8 SHA-256 {actual_prov_sha} != receipt {expected_prov_sha}"
        )
    prov_doc = parse_strict_json(prov_bytes)
    if (
        not isinstance(prov_doc, dict)
        or prov_doc.get("contract") != "factory.evidence-provenance-receipt"
        or prov_doc.get("contract_version") != 2
    ):
        raise PermissionError("invalid provenance receipt contract/version")
    # P2: Enforce exact canonical JSON representation on raw_provenance_receipt bytes so
    # sha256(raw_provenance_receipt) == sha256(canonical_json(provenance_receipt)) unambiguously.
    canonical_prov_bytes = _canonical_json_legacy(prov_doc).encode("utf-8")
    if prov_bytes != canonical_prov_bytes:
        raise PermissionError(
            "non_canonical_provenance_receipt: raw_provenance_receipt bytes must match exact canonical JSON encoding"
        )
    if prov_doc.get("signature_algorithm") != "Ed25519":
        raise PermissionError("provenance receipt must use Ed25519")
    prov_sig = _validate_lower_hex(prov_doc.get("signature_hex"), _ED25519_SIG_LOWER_RE, "provenance.signature_hex")
    prov_issuer = _validate_nonempty_trimmed(prov_doc.get("issuer_agent_id"), "provenance.issuer_agent_id")
    if expected_provenance_issuer_id is not None and prov_issuer != expected_provenance_issuer_id:
        raise PermissionError(
            f"provenance_issuer_mismatch: got {prov_issuer!r}, expected {expected_provenance_issuer_id!r}"
        )
    prov_pub = trust_bundle.resolve_provenance_issuer_pubkey(agent_id=prov_issuer)
    prov_unsigned = {k: v for k, v in prov_doc.items() if k not in {"signature_algorithm", "signature_hex"}}
    if not _ed25519_verify_payload(
        prov_pub,
        _canonical_json_legacy(prov_unsigned).encode("utf-8"),
        prov_sig,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError("invalid_provenance_signature: Ed25519 verification failed")
    prov_payload = prov_doc.get("evidence_payload")
    if not isinstance(prov_payload, Mapping):
        raise ValueError("provenance receipt missing evidence_payload mapping")
    _parse_iso_utc(prov_doc.get("issued_at"), "provenance.issued_at")
    expected_payload_sha = hashlib.sha256(_canonical_json_legacy(prov_payload).encode("utf-8")).hexdigest()
    if prov_doc.get("evidence_payload_sha256") != expected_payload_sha:
        raise PermissionError("provenance_payload_digest_mismatch")

    expected_telem_sha = _validate_lower_hex(
        prov_payload.get("execution_telemetry_envelope_sha256"),
        _SHA256_LOWER_RE,
        "provenance.evidence_payload.execution_telemetry_envelope_sha256",
    )

    # 3. Verify ExecutionTelemetryEnvelope v2 (DAG root, zero backward hash!)
    _validate_exact_keys(telemetry_envelope, _TELEMETRY_REQUIRED_KEYS, "ExecutionTelemetryEnvelope")
    if (
        telemetry_envelope["contract"] != "factory.w5.execution-telemetry-envelope"
        or telemetry_envelope["contract_version"] != 2
    ):
        raise ValueError("invalid ExecutionTelemetryEnvelope v2 contract/version")
    if telemetry_envelope["signature_algorithm"] != "Ed25519":
        raise PermissionError("telemetry envelope must use Ed25519")
    actual_telem_sha = jcs_sha256(telemetry_envelope)
    if actual_telem_sha != expected_telem_sha:
        raise PermissionError(
            f"telemetry_digest_mismatch: JCS SHA-256 {actual_telem_sha} != provenance link {expected_telem_sha}"
        )

    telem_attestor = _validate_nonempty_trimmed(telemetry_envelope["attestor_id"], "telemetry.attestor_id")
    if telem_attestor != expected_attestor_id:
        raise PermissionError(f"attestor_mismatch: {telem_attestor!r} != expected {expected_attestor_id!r}")
    telem_key_id = _validate_nonempty_trimmed(telemetry_envelope["key_id"], "telemetry.key_id")
    telem_pub = trust_bundle.resolve_attestor_pubkey(agent_id=telem_attestor, key_id=telem_key_id)
    telem_sig = _validate_lower_hex(telemetry_envelope["signature"], _ED25519_SIG_LOWER_RE, "telemetry.signature")
    telem_unsigned = {k: v for k, v in telemetry_envelope.items() if k != "signature"}
    if not _ed25519_verify_payload(
        telem_pub,
        _domain_signing_bytes(TELEMETRY_DOMAIN_TAG, telem_unsigned),
        telem_sig,
        require_production_crypto=require_production_crypto,
    ):
        raise PermissionError("invalid_telemetry_signature: Ed25519 verification failed")

    # Closed & typed nested objects check on telemetry envelope
    clean_usage = _validate_resource_usage(telemetry_envelope["resource_usage"], "telemetry.resource_usage")
    _validate_auth_verification_result(
        telemetry_envelope["authorization_verification_result"],
        "telemetry.authorization_verification_result",
    )
    _validate_sandbox_capability_report(
        telemetry_envelope["sandbox_capability_report"],
        "telemetry.sandbox_capability_report",
    )
    clean_manifests = _validate_artifact_manifests(
        telemetry_envelope["artifact_manifests"],
        require_sorted=True,
        label="telemetry.artifact_manifests",
    )
    if clean_usage["artifact_count"] != len(clean_manifests):
        raise PermissionError("telemetry_inconsistency: resource_usage.artifact_count != len(artifact_manifests)")
    if clean_usage["output_bytes"] < sum(a["size_bytes"] for a in clean_manifests):
        raise PermissionError("telemetry_inconsistency: resource_usage.output_bytes < sum(artifact_manifests.size_bytes)")
    if jcs_sha256(clean_manifests) != telemetry_envelope["output_digest"]:
        raise PermissionError("artifact_tamper_detected: telemetry output_digest != jcs_sha256(artifact_manifests)")

    s_dt = _parse_iso_utc(telemetry_envelope["started_at"], "telemetry.started_at")
    f_dt = _parse_iso_utc(telemetry_envelope["finished_at"], "telemetry.finished_at")
    if f_dt < s_dt:
        raise ValueError("telemetry.finished_at must be >= telemetry.started_at")

    # 4. Cross-DAG consistency & independent expected anchor checks (never trusting self-declared values!)
    for shared_field in (
        "execution_id",
        "experiment_id",
        "project_id",
        "executor_id",
        "input_digest",
        "output_digest",
        "started_at",
        "finished_at",
        "exit_status",
    ):
        if execution_receipt[shared_field] != telemetry_envelope[shared_field]:
            raise PermissionError(
                f"dag_field_mismatch: {shared_field!r} differs between ExecutionReceipt and TelemetryEnvelope"
            )
    for prov_field in ("execution_id", "experiment_id", "project_id", "executor_id", "attestor_id", "input_digest", "output_digest"):
        if prov_payload.get(prov_field) != telemetry_envelope[prov_field]:
            raise PermissionError(
                f"dag_field_mismatch: {prov_field!r} differs between ProvenanceReceipt and TelemetryEnvelope"
            )
    if prov_doc.get("project_id") != telemetry_envelope["project_id"]:
        raise PermissionError("dag_field_mismatch: top-level provenance project_id differs from TelemetryEnvelope")
    if prov_doc.get("executor_id") != telemetry_envelope["executor_id"]:
        raise PermissionError("dag_field_mismatch: top-level provenance executor_id differs from TelemetryEnvelope")
    if execution_receipt["environment_manifest"]["sandbox_mode"] != telemetry_envelope["sandbox_capability_report"]["sandbox_mode"]:
        raise PermissionError("dag_field_mismatch: ExecutionReceipt sandbox_mode differs from TelemetryEnvelope")

    if execution_receipt["project_id"] != expected_project_id:
        raise PermissionError("expected_project_id_mismatch")
    if execution_receipt["experiment_id"] != expected_experiment_id:
        raise PermissionError("expected_experiment_id_mismatch")
    if execution_receipt["executor_id"] != expected_executor_id:
        raise PermissionError("expected_executor_id_mismatch")
    if telemetry_envelope["experiment_spec_digest"] != expected_experiment_spec_digest.lower():
        raise PermissionError("expected_experiment_spec_digest_mismatch")
    if telemetry_envelope["protocol_digest"] != expected_protocol_digest.lower():
        raise PermissionError("expected_protocol_digest_mismatch")
    if telemetry_envelope["tool_registry_digest"] != expected_tool_registry_digest.lower():
        raise PermissionError("expected_tool_registry_digest_mismatch")
    if telemetry_envelope["authorization_digest"] != expected_authorization_digest.lower():
        raise PermissionError("expected_authorization_digest_mismatch")
    if execution_receipt["input_digest"] != expected_input_digest.lower():
        raise PermissionError("expected_input_digest_mismatch")

    # Validate execution_succeeded semantics (S3-31)
    term_reason = telemetry_envelope["termination_reason"]
    if not isinstance(term_reason, str) or term_reason not in _VALID_TERMINATION_REASONS:
        raise ValueError(f"invalid telemetry.termination_reason: {term_reason!r}")
    raw_exit = telemetry_envelope["exit_status"]
    if isinstance(raw_exit, bool) or not isinstance(raw_exit, int):
        raise ValueError("telemetry.exit_status must be an integer")
    exit_status = raw_exit
    exec_ok = telemetry_envelope["execution_succeeded"]
    if not isinstance(exec_ok, bool):
        raise ValueError("telemetry.execution_succeeded must be boolean")
    if exec_ok != (exit_status == 0 and term_reason == "COMPLETED"):
        raise PermissionError(
            "invalid_execution_outcome_semantics: execution_succeeded inconsistent with exit_status/termination_reason"
        )

    # 5. Mandatory independent verification of BOTH staged input AND output artifact bytes for execution_succeeded=True (P1-1, S3-19, S3-30)
    if exec_ok and expected_input_artifacts is None:
        raise PermissionError(
            "missing_input_artifact_verification: cannot verify execution_succeeded=True without expected_input_artifacts bytes (P1-1)"
        )
    if exec_ok and expected_output_artifacts is None:
        raise PermissionError(
            "missing_output_artifact_verification: cannot verify execution_succeeded=True without expected_output_artifacts bytes (P1-1)"
        )
    if expected_input_artifacts is not None:
        _, recomputed_input_digest = compute_canonical_dataset_manifest(expected_input_artifacts)
        if (
            recomputed_input_digest != expected_input_digest.lower()
            or recomputed_input_digest != execution_receipt["input_digest"]
            or recomputed_input_digest != telemetry_envelope["input_digest"]
        ):
            raise PermissionError(
                "input_artifact_tamper_detected: recomputed canonical input dataset digest does not match expected/receipt input_digest (P1-1, S3-19)"
            )
    if expected_output_artifacts is not None:
        if not isinstance(expected_output_artifacts, Mapping):
            raise TypeError("expected_output_artifacts must be a mapping of POSIX relative_path -> bytes")
        if len(clean_manifests) != len(expected_output_artifacts):
            raise PermissionError("artifact_tamper_detected: output artifact count mismatch (S3-30)")
        computed_entries: list[dict[str, Any]] = []
        for entry in clean_manifests:
            rel = entry["relative_path"]
            if rel not in expected_output_artifacts:
                raise PermissionError(f"artifact_tamper_detected: missing output artifact {rel!r} (S3-30)")
            raw_bytes = expected_output_artifacts[rel]
            if not isinstance(raw_bytes, bytes):
                raise TypeError(f"expected_output_artifacts[{rel!r}] must be bytes")
            actual_sha = hashlib.sha256(raw_bytes).hexdigest()
            if actual_sha != entry["sha256"] or len(raw_bytes) != entry["size_bytes"]:
                raise PermissionError(f"artifact_tamper_detected: output artifact {rel!r} modified (S3-30)")
            computed_entries.append({"relative_path": rel, "size_bytes": len(raw_bytes), "sha256": actual_sha})
        recomputed_output_digest = jcs_sha256(sorted(computed_entries, key=lambda e: e["relative_path"]))
        if recomputed_output_digest != execution_receipt["output_digest"]:
            raise PermissionError("artifact_tamper_detected: recomputed output_digest mismatch (S3-30)")

    return VerifiedReceiptDAGResult(
        execution_id=str(execution_receipt["execution_id"]),
        experiment_id=str(execution_receipt["experiment_id"]),
        project_id=str(execution_receipt["project_id"]),
        execution_receipt_digest=receipt_digest,
        provenance_receipt_sha256=actual_prov_sha,
        telemetry_envelope_sha256=actual_telem_sha,
        execution_succeeded=exec_ok,
        termination_reason=term_reason,
        exit_status=exit_status,
        proposed_state="EXECUTED",
        state_committed=False,
    )
