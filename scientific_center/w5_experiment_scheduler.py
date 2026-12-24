"""W5-S2-B Experiment Scheduler: Declarative ExperimentSpec Proposals & Deep-Frozen Tool Allowlist.

Strict W5-S2-B scope boundaries (see docs/W5_S2_DESIGN_AND_ACCEPTANCE_2026-12-24.md):
- Implements ONLY ExperimentScheduler, deep-frozen ToolAllowlistRegistry (tool-allowlist:v1),
  typed ExperimentSpec proposal dataclasses, and atomic `run_w5_s2_design_slice`
  (EvidenceRouter -> ExperimentScheduler inside a single EphemeralW5S2Store transaction).
- Consumes validated ResearchTask v1 + HypothesisSet v1 + EvidenceBundle v1; emits a validated
  ExperimentSpec v1 strictly conforming to the frozen W5-S0 JSON Schema (`additionalProperties: false`).
- NO experiment execution (W5-S3), NO shell/Python execution/callbacks/network calls,
  NO modifications to W5-S0 schemas, W5-S1, or W5-S2-A, NO authoritative UPKB writes,
  NO SQL migrations, NO Task Ledger / World Events writes, NO state-machine commits, and
  NO changes to `PipelineConfig.evidence_mode="v1"`.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import sys
from types import MappingProxyType
from typing import Any, Mapping
from urllib.parse import unquote, urlsplit

from .w5_evidence_router import (
    EphemeralW5S2Store,
    EvidenceRouteRequest,
    EvidenceRouter,
    RoutedEvidenceResult,
)
from .world_intelligence import validate_sha256_hex

_REPO_ROOT = Path(__file__).resolve().parents[1]
_TOOLS_DIR = _REPO_ROOT / "UPKB" / "tools"

TOOL_ALLOWLIST_VERSION = "tool-allowlist:v1"
MIN_SEED = 0
MAX_SEED = 2**32 - 1

_TOOL_ID_RE = re.compile(r"^[a-z][a-z0-9_.-]{2,127}$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?$")
_GIT_SHA_40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_PROTOCOL_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9._:-]{1,119}$")

_VALID_TOOL_STATUSES = frozenset({"ACTIVE", "INACTIVE", "DEPRECATED", "REVOKED"})
_VALID_DESIGN_TYPES = frozenset({"observational", "interventional", "counterfactual", "ablation"})
_VALID_CONTROL_KINDS = frozenset({"negative_control", "baseline_control", "placebo", "held_out_split"})

_ALLOWED_TOOL_ENTRY_KEYS = frozenset(
    {
        "tool_id",
        "version",
        "code_revision",
        "status",
        "capabilities",
        "parameter_schema",
        "limits",
        "deterministic",
    }
)
_ALLOWED_LIMIT_KEYS = frozenset({"max_wall_seconds", "max_memory_mb", "max_cost_usd"})
_ALLOWED_CONTROL_KEYS = frozenset({"control_id", "control_kind", "description"})
_ALLOWED_METRIC_KEYS = frozenset({"metric_id", "name", "unit", "primary"})

# Structured security prohibition patterns for declarative protocol steps and tool parameters (S2-12).
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_SHELL_OPERATOR_RE = re.compile(r"(?:&&|\|\||[;|`<>]|\$\(|\$\{)")
_SHELL_CMD_RE = re.compile(
    r"(?:^|[\s/\\])(?:bash|sh|zsh|dash|ksh|cmd(?:\.exe)?|powershell(?:\.exe)?|pwsh(?:\.exe)?|"
    r"curl|wget|nc|netcat|ssh|scp|sudo|chmod|chown|rm\s+-|del\s+/|mkfifo|base64\s+-d)\b",
    re.IGNORECASE,
)
_PYTHON_EXEC_RE = re.compile(
    r"(?:\b(?:python3?|py\.exe)\s+-|\b(?:eval|exec|compile|__import__)\s*\(|"
    r"\b(?:subprocess|os\.system|os\.popen|importlib)\b|^\s*import\s+\w+|\blambda\s+\w*\s*:)",
    re.IGNORECASE,
)
# Generic RFC 3986 scheme:// URI (including single-letter schemes), dangerous schemes, and authority tokens (S2-12).
_GENERIC_URI_SCHEME_RE = re.compile(r"(?:^|[\s'\"(\[])[a-zA-Z][a-zA-Z0-9+.-]*://", re.IGNORECASE)
_DANGEROUS_URI_SCHEMES = frozenset(
    {
        "javascript",
        "vbscript",
        "livescript",
        "mocha",
        "data",
        "blob",
        "about",
        "mailto",
        "tel",
        "file",
        "filesystem",
        "jar",
        "dict",
        "gopher",
        "ldap",
        "ldaps",
        "chrome",
        "view-source",
        "http",
        "https",
        "ftp",
        "sftp",
        "ws",
        "wss",
        "ssh",
    }
)
_DANGEROUS_URI_SCHEME_RE = re.compile(
    r"(?:^|[\s'\"(\[])(?:" + "|".join(sorted(_DANGEROUS_URI_SCHEMES)) + r")\s*:",
    re.IGNORECASE,
)
_ENCODED_SMUGGLE_RE = re.compile(r"%(?:2f|5c|3b|7c|26|60|24|0a|0d|3a)", re.IGNORECASE)
_EXEC_PATH_RE = re.compile(
    r"(?:(?:^|[\s'\"])/(?:bin|sbin|usr/bin|usr/sbin|usr/local/bin|etc|proc|dev)/|"
    r"(?:^|[\s'\"])[a-zA-Z]:\\|"
    r"(?:^|[\s'\"])\\\\[a-zA-Z0-9_.-]+\\|"
    r"\.(?:exe|bat|cmd|ps1|sh|dll|so|dylib|py|pyc|vbs|msi|com|scr)(?:$|[\s'\"/:?]))",
    re.IGNORECASE,
)


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_canonical(obj: Any) -> str:
    return hashlib.sha256(_canonical_json(obj).encode("utf-8")).hexdigest()


def _load_w5_contract_validator():
    """Load repository-owned frozen W5-S0 contract validator by absolute path."""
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


def _load_jsonschema_validator():
    from jsonschema import Draft202012Validator, FormatChecker

    return Draft202012Validator, FormatChecker


def _validate_finite_number(value: Any, label: str, *, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number (not bool, NaN, or Infinity)")
    val = float(value)
    if allow_zero:
        if val < 0.0:
            raise ValueError(f"{label} must be >= 0")
    elif val <= 0.0:
        raise ValueError(f"{label} must be > 0")
    return val


def _to_exact_decimal(value: int | float, label: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    return Decimal(str(value))


def _freeze_str_tuple(items: Any, label: str, *, allow_empty: bool = False) -> tuple[str, ...]:
    if isinstance(items, (str, bytes)) or not hasattr(items, "__iter__"):
        raise ValueError(f"{label} must be a sequence of non-empty strings")
    frozen: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(items):
        if not isinstance(item, str) or not item or item != item.strip():
            raise ValueError(f"{label}[{idx}] must be a non-empty trimmed string, got {item!r}")
        if item not in seen:
            seen.add(item)
            frozen.append(item)
    if not allow_empty and not frozen:
        raise ValueError(f"{label} must be non-empty")
    return tuple(frozen)


def _deep_freeze(value: Any, label: str = "value") -> Any:
    """Recursively freeze dicts/lists/sets into immutable MappingProxyType/tuple/frozenset."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{label} contains non-finite float {value!r}")
        return value
    if isinstance(value, Mapping):
        frozen_dict: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise TypeError(f"{label} mapping keys must be strings, got {type(k).__name__}")
            frozen_dict[k] = _deep_freeze(v, f"{label}.{k}")
        return MappingProxyType(frozen_dict)
    if isinstance(value, (list, tuple)):
        return tuple(_deep_freeze(v, f"{label}[{i}]") for i, v in enumerate(value))
    if isinstance(value, (set, frozenset)):
        return frozenset(_deep_freeze(v, f"{label}{{}}") for v in value)
    raise TypeError(f"{label} contains unsupported non-JSON/mutable type {type(value).__name__}")


def _thaw_for_json(value: Any) -> Any:
    """Produce a fresh mutable JSON-serializable copy from deeply frozen structures."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        return {k: _thaw_for_json(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_thaw_for_json(v) for v in value]
    if isinstance(value, frozenset):
        return sorted(_thaw_for_json(v) for v in value)
    raise TypeError(f"cannot serialize {type(value).__name__}")


def _reject_uri_or_callback_tokens(text: str, label: str) -> None:
    """RFC 3986 URI / authority / callback parser rejecting schemes, userinfo, IPv6, and protocol-relative URLs."""
    candidates = (text, unquote(text))
    for variant in candidates:
        if _GENERIC_URI_SCHEME_RE.search(variant) or _DANGEROUS_URI_SCHEME_RE.search(variant):
            raise ValueError(f"unsafe_declarative_content: {label} contains prohibited URI/callback syntax")
        # Inspect every whitespace/delimiter-separated token via RFC 3986 urlsplit
        for raw_token in re.split(r"[\s'\"(),]+", variant):
            tok = raw_token.strip("<>[]{}")
            if not tok:
                continue
            # Also inspect substrings starting at protocol-relative "//" (handles //[::1], //user@host, etc.)
            probe_tokens = [tok]
            dbl_idx = tok.find("//")
            if dbl_idx > 0:
                probe_tokens.append(tok[dbl_idx:])
            for probe in probe_tokens:
                if probe.startswith("//"):
                    try:
                        parsed = urlsplit(probe)
                    except ValueError as exc:
                        raise ValueError(
                            f"unsafe_declarative_content: {label} contains malformed URI authority"
                        ) from exc
                    if parsed.netloc:
                        raise ValueError(
                            f"unsafe_declarative_content: {label} contains prohibited protocol-relative URI authority"
                        )
                elif ":" in probe:
                    try:
                        parsed = urlsplit(probe)
                    except ValueError as exc:
                        raise ValueError(
                            f"unsafe_declarative_content: {label} contains malformed URI syntax"
                        ) from exc
                    if parsed.scheme and (
                        parsed.netloc
                        or parsed.path
                        or parsed.query
                        or parsed.fragment
                        or parsed.scheme.lower() in _DANGEROUS_URI_SCHEMES
                    ):
                        raise ValueError(
                            f"unsafe_declarative_content: {label} contains prohibited URI scheme {parsed.scheme!r}"
                        )


def _validate_declarative_text(text: str, label: str, *, min_len: int = 5, max_len: int = 500) -> str:
    """Enforce structured prohibition policy against shell, code, URLs, and executable paths (S2-12)."""
    if not isinstance(text, str):
        raise ValueError(f"{label} must be a string")
    clean = text.strip()
    if len(clean) < min_len or len(clean) > max_len:
        raise ValueError(f"{label} must be between {min_len} and {max_len} non-whitespace characters")
    if _CONTROL_CHAR_RE.search(text):
        raise ValueError(f"unsafe_declarative_content: {label} contains control or multiline characters")
    if _SHELL_OPERATOR_RE.search(clean):
        raise ValueError(f"unsafe_declarative_content: {label} contains prohibited shell operator syntax")
    if _SHELL_CMD_RE.search(clean):
        raise ValueError(f"unsafe_declarative_content: {label} contains prohibited shell command invocation")
    if _PYTHON_EXEC_RE.search(clean):
        raise ValueError(f"unsafe_declarative_content: {label} contains prohibited Python execution syntax")
    if _ENCODED_SMUGGLE_RE.search(clean):
        raise ValueError(f"unsafe_declarative_content: {label} contains prohibited percent-encoded smuggling sequence")
    _reject_uri_or_callback_tokens(clean, label)
    if _EXEC_PATH_RE.search(clean):
        raise ValueError(f"unsafe_declarative_content: {label} contains prohibited executable file path")
    return clean


def _validate_parameter_values_safe(value: Any, label: str) -> None:
    """Recursively reject unsafe strings and non-finite numbers inside tool_parameters."""
    if value is None or isinstance(value, (bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{label} must be finite")
        return
    if isinstance(value, str):
        if not value.strip():
            raise ValueError(f"{label} must not be blank")
        _validate_declarative_text(value, label, min_len=1, max_len=256)
        return
    if isinstance(value, Mapping):
        for k, v in value.items():
            if not isinstance(k, str) or not k.strip():
                raise ValueError(f"{label} keys must be non-empty strings")
            _validate_parameter_values_safe(v, f"{label}.{k}")
        return
    if isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            _validate_parameter_values_safe(item, f"{label}[{idx}]")
        return
    raise ValueError(f"{label} contains unsupported parameter type {type(value).__name__}")


# ---------------------------------------------------------------------------
# S2-12: Deep-Frozen Static Tool Allowlist Registry (tool-allowlist:v1)
# ---------------------------------------------------------------------------


class ToolLimits:
    """Strictly immutable resource limits for an allowlisted tool."""

    __slots__ = ("_max_wall_seconds", "_max_memory_mb", "_max_cost_usd")

    def __init__(
        self,
        *,
        max_wall_seconds: float,
        max_memory_mb: int,
        max_cost_usd: float,
    ) -> None:
        wall = _validate_finite_number(max_wall_seconds, "tool.limits.max_wall_seconds")
        if isinstance(max_memory_mb, bool) or not isinstance(max_memory_mb, int) or max_memory_mb < 16:
            raise ValueError("tool.limits.max_memory_mb must be an integer >= 16")
        cost = _validate_finite_number(max_cost_usd, "tool.limits.max_cost_usd", allow_zero=True)
        object.__setattr__(self, "_max_wall_seconds", wall)
        object.__setattr__(self, "_max_memory_mb", max_memory_mb)
        object.__setattr__(self, "_max_cost_usd", cost)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"ToolLimits is immutable; cannot set attribute {name!r}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"ToolLimits is immutable; cannot delete attribute {name!r}")

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> ToolLimits:
        if not isinstance(raw, Mapping):
            raise ValueError("tool.limits must be a mapping")
        unknown = sorted(set(raw.keys()) - _ALLOWED_LIMIT_KEYS)
        if unknown:
            raise ValueError(f"tool.limits contains unknown fields: {unknown!r}")
        missing = sorted(_ALLOWED_LIMIT_KEYS - set(raw.keys()))
        if missing:
            raise ValueError(f"tool.limits missing required fields: {missing!r}")
        return cls(
            max_wall_seconds=raw["max_wall_seconds"],
            max_memory_mb=raw["max_memory_mb"],
            max_cost_usd=raw["max_cost_usd"],
        )

    @property
    def max_wall_seconds(self) -> float:
        return self._max_wall_seconds

    @property
    def max_memory_mb(self) -> int:
        return self._max_memory_mb

    @property
    def max_cost_usd(self) -> float:
        return self._max_cost_usd

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "max_wall_seconds": self._max_wall_seconds,
            "max_memory_mb": self._max_memory_mb,
            "max_cost_usd": self._max_cost_usd,
        }


def _validate_closed_json_schema(schema: Any, label: str, *, require_root_object: bool = False) -> None:
    """Recursively enforce closed `additionalProperties: False` on every object JSON Schema node."""
    if not isinstance(schema, Mapping):
        raise ValueError(f"{label} must be a JSON Schema object mapping")
    node_type = schema.get("type")
    is_object_node = (
        node_type == "object"
        or (isinstance(node_type, (list, tuple)) and "object" in node_type)
        or any(k in schema for k in ("properties", "patternProperties", "required", "dependentSchemas"))
    )
    if require_root_object and node_type != "object":
        raise ValueError(f"{label} must have root type='object'")
    if is_object_node and schema.get("additionalProperties") is not False:
        raise ValueError(
            f"{label} must explicitly set additionalProperties=False on every object schema level"
        )
    if "additionalProperties" in schema and isinstance(schema["additionalProperties"], Mapping):
        raise ValueError(f"{label}.additionalProperties must be False (nested subschema forbidden)")

    for map_key in ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas"):
        sub = schema.get(map_key)
        if sub is not None:
            if not isinstance(sub, Mapping):
                raise ValueError(f"{label}.{map_key} must be a mapping")
            for prop_name, prop_schema in sub.items():
                _validate_closed_json_schema(prop_schema, f"{label}.{map_key}.{prop_name}")

    items_val = schema.get("items")
    if isinstance(items_val, Mapping):
        _validate_closed_json_schema(items_val, f"{label}.items")
    elif isinstance(items_val, (list, tuple)):
        for idx, sub in enumerate(items_val):
            _validate_closed_json_schema(sub, f"{label}.items[{idx}]")

    for list_key in ("prefixItems", "allOf", "anyOf", "oneOf"):
        sub_list = schema.get(list_key)
        if sub_list is not None:
            if not isinstance(sub_list, (list, tuple)):
                raise ValueError(f"{label}.{list_key} must be a list")
            for idx, sub in enumerate(sub_list):
                _validate_closed_json_schema(sub, f"{label}.{list_key}[{idx}]")

    for single_key in ("not", "if", "then", "else", "contains"):
        sub_single = schema.get(single_key)
        if sub_single is not None:
            _validate_closed_json_schema(sub_single, f"{label}.{single_key}")


class ToolAllowlistEntry:
    """Recursively immutable static allowlist entry for an experiment design tool (S2-12)."""

    __slots__ = (
        "_tool_id",
        "_version",
        "_code_revision",
        "_status",
        "_capabilities",
        "_parameter_schema",
        "_limits",
        "_deterministic",
    )

    def __init__(
        self,
        *,
        tool_id: str,
        version: str,
        code_revision: str,
        status: str,
        capabilities: tuple[str, ...],
        parameter_schema: Mapping[str, Any],
        limits: ToolLimits | Mapping[str, Any],
        deterministic: bool,
    ) -> None:
        if not isinstance(tool_id, str) or not _TOOL_ID_RE.fullmatch(tool_id):
            raise ValueError(f"invalid tool_id: {tool_id!r}")
        if not isinstance(version, str) or not _SEMVER_RE.fullmatch(version):
            raise ValueError(f"invalid semantic tool version for {tool_id!r}: {version!r}")
        if not isinstance(code_revision, str) or not _GIT_SHA_40_RE.fullmatch(code_revision):
            raise ValueError(f"invalid 40-hex code_revision for {tool_id!r}: {code_revision!r}")
        normalized_rev = code_revision.lower()
        if status not in _VALID_TOOL_STATUSES:
            raise ValueError(f"invalid tool status for {tool_id!r}: {status!r}")
        frozen_caps = _freeze_str_tuple(capabilities, f"tool({tool_id}).capabilities", allow_empty=False)
        _validate_closed_json_schema(
            parameter_schema,
            f"tool({tool_id}).parameter_schema",
            require_root_object=True,
        )
        frozen_schema = _deep_freeze(parameter_schema, f"tool({tool_id}).parameter_schema")
        resolved_limits = limits if isinstance(limits, ToolLimits) else ToolLimits.from_mapping(limits)
        if not isinstance(deterministic, bool):
            raise ValueError(f"tool({tool_id}).deterministic must be a boolean")

        object.__setattr__(self, "_tool_id", tool_id)
        object.__setattr__(self, "_version", version)
        object.__setattr__(self, "_code_revision", normalized_rev)
        object.__setattr__(self, "_status", status)
        object.__setattr__(self, "_capabilities", frozen_caps)
        object.__setattr__(self, "_parameter_schema", frozen_schema)
        object.__setattr__(self, "_limits", resolved_limits)
        object.__setattr__(self, "_deterministic", deterministic)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"ToolAllowlistEntry is immutable; cannot set attribute {name!r}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"ToolAllowlistEntry is immutable; cannot delete attribute {name!r}")

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> ToolAllowlistEntry:
        if not isinstance(raw, Mapping):
            raise ValueError("tool allowlist descriptor must be a mapping")
        unknown = sorted(set(raw.keys()) - _ALLOWED_TOOL_ENTRY_KEYS)
        if unknown:
            raise ValueError(f"tool allowlist entry contains unknown fields: {unknown!r}")
        missing = sorted(_ALLOWED_TOOL_ENTRY_KEYS - set(raw.keys()))
        if missing:
            raise ValueError(f"tool allowlist entry missing required fields: {missing!r}")
        return cls(
            tool_id=raw["tool_id"],
            version=raw["version"],
            code_revision=raw["code_revision"],
            status=raw["status"],
            capabilities=raw["capabilities"],
            parameter_schema=raw["parameter_schema"],
            limits=raw["limits"],
            deterministic=raw["deterministic"],
        )

    @property
    def tool_id(self) -> str:
        return self._tool_id

    @property
    def version(self) -> str:
        return self._version

    @property
    def code_revision(self) -> str:
        return self._code_revision

    @property
    def status(self) -> str:
        return self._status

    @property
    def capabilities(self) -> tuple[str, ...]:
        return self._capabilities

    @property
    def parameter_schema(self) -> Mapping[str, Any]:
        return self._parameter_schema

    @property
    def limits(self) -> ToolLimits:
        return self._limits

    @property
    def deterministic(self) -> bool:
        return self._deterministic

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "tool_id": self._tool_id,
            "version": self._version,
            "code_revision": self._code_revision,
            "status": self._status,
            "capabilities": list(self._capabilities),
            "parameter_schema": _thaw_for_json(self._parameter_schema),
            "limits": self._limits.to_canonical_dict(),
            "deterministic": self._deterministic,
        }


class ToolAllowlistRegistry:
    """Recursively immutable static tool allowlist registry with integrity self-check (S2-12)."""

    __slots__ = ("_registry_version", "_entries", "_registry_digest")

    def __init__(
        self,
        entries: tuple[ToolAllowlistEntry | Mapping[str, Any], ...],
        *,
        registry_version: str = TOOL_ALLOWLIST_VERSION,
    ) -> None:
        if isinstance(entries, (str, bytes)) or not hasattr(entries, "__iter__"):
            raise ValueError("ToolAllowlistRegistry entries must be an iterable")
        raw_entries = tuple(entries)
        if not raw_entries:
            raise ValueError("ToolAllowlistRegistry requires at least one tool entry")
        if not isinstance(registry_version, str) or not registry_version or registry_version != registry_version.strip():
            raise ValueError("registry_version must be a non-empty trimmed string")

        mapping: dict[str, ToolAllowlistEntry] = {}
        seen_id_version: set[tuple[str, str]] = set()
        for item in raw_entries:
            entry = item if isinstance(item, ToolAllowlistEntry) else ToolAllowlistEntry.from_mapping(item)
            if entry.tool_id in mapping:
                raise ValueError(f"duplicate tool_id in allowlist registry: {entry.tool_id!r}")
            pair = (entry.tool_id, entry.version)
            if pair in seen_id_version:
                raise ValueError(f"duplicate (tool_id, version) in allowlist registry: {pair!r}")
            seen_id_version.add(pair)
            mapping[entry.tool_id] = entry

        frozen_entries = MappingProxyType(mapping)
        digest = self._compute_digest(registry_version, frozen_entries)
        object.__setattr__(self, "_registry_version", registry_version)
        object.__setattr__(self, "_entries", frozen_entries)
        object.__setattr__(self, "_registry_digest", digest)

    @staticmethod
    def _compute_digest(registry_version: str, entries: Mapping[str, ToolAllowlistEntry]) -> str:
        return _sha256_canonical(
            {
                "registry_version": registry_version,
                "entries": [entry.to_canonical_dict() for _, entry in sorted(entries.items())],
            }
        )

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"ToolAllowlistRegistry is immutable; cannot set attribute {name!r}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"ToolAllowlistRegistry is immutable; cannot delete attribute {name!r}")

    @property
    def registry_version(self) -> str:
        return self._registry_version

    @property
    def registry_digest(self) -> str:
        return self._registry_digest

    @property
    def entries(self) -> Mapping[str, ToolAllowlistEntry]:
        return self._entries

    def verify_integrity(self) -> str:
        """Recompute canonical registry digest and fail closed if tampered post-init."""
        recomputed = self._compute_digest(self._registry_version, self._entries)
        if recomputed != self._registry_digest:
            raise RuntimeError(
                f"registry_integrity_mismatch: stored digest {self._registry_digest} "
                f"does not match recomputed digest {recomputed}"
            )
        return self._registry_digest

    def resolve_active_tool(self, tool_id: str) -> ToolAllowlistEntry:
        """Exact-match lookup returning an ACTIVE tool entry or failing closed (S2-12)."""
        self.verify_integrity()
        if not isinstance(tool_id, str) or not tool_id or tool_id != tool_id.strip():
            raise PermissionError(f"tool_not_allowlisted: invalid tool_id {tool_id!r}")
        if "*" in tool_id or "?" in tool_id:
            raise PermissionError(f"tool_not_allowlisted: wildcards are forbidden in tool_id {tool_id!r}")
        entry = self._entries.get(tool_id)
        if entry is None:
            raise PermissionError(f"tool_not_allowlisted: unknown tool_id {tool_id!r}")
        if entry.status != "ACTIVE":
            raise PermissionError(
                f"tool_not_allowlisted: tool {tool_id!r} has non-active status {entry.status!r}"
            )
        return entry

    def validate_tool_parameters(
        self,
        entry: ToolAllowlistEntry,
        parameters: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        """Validate optional tool_parameters fail-closed against the tool's closed schema + safety rules."""
        self.verify_integrity()
        if parameters is None:
            param_dict: dict[str, Any] = {}
        else:
            if not isinstance(parameters, Mapping):
                raise ValueError("tool_parameters must be a mapping")
            param_dict = _thaw_for_json(_deep_freeze(parameters, "tool_parameters"))

        _validate_parameter_values_safe(param_dict, "tool_parameters")
        Draft202012Validator, FormatChecker = _load_jsonschema_validator()
        schema_dict = _thaw_for_json(entry.parameter_schema)
        validator = Draft202012Validator(schema_dict, format_checker=FormatChecker())
        errors = [
            f"{'.'.join(str(p) for p in err.absolute_path) or '<root>'}: {err.message}"
            for err in sorted(validator.iter_errors(param_dict), key=lambda e: list(map(str, e.absolute_path)))
        ]
        if errors:
            raise ValueError(f"tool_parameter_validation_failed: {'; '.join(errors)}")
        return param_dict


DEFAULT_TOOL_ALLOWLIST_REGISTRY = ToolAllowlistRegistry(
    entries=(
        ToolAllowlistEntry(
            tool_id="scientific_center.dataset_profiler",
            version="1.0.0",
            code_revision="1643739730a8ada0229970af8d3bb1964668dcb1",
            status="ACTIVE",
            capabilities=("dataset_profile", "distribution_summary"),
            parameter_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "split_strategy": {"type": "string", "enum": ["chronological", "stratified", "entity_grouped"]},
                    "max_rows": {"type": "integer", "minimum": 10, "maximum": 1000000},
                },
            },
            limits=ToolLimits(max_wall_seconds=120.0, max_memory_mb=256, max_cost_usd=0.0),
            deterministic=True,
        ),
        ToolAllowlistEntry(
            tool_id="scientific_center.chronological_holdout_eval",
            version="1.0.0",
            code_revision="1643739730a8ada0229970af8d3bb1964668dcb1",
            status="ACTIVE",
            capabilities=("chronological_holdout", "negative_control_eval"),
            parameter_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["holdout_fraction"],
                "properties": {
                    "holdout_fraction": {"type": "number", "minimum": 0.05, "maximum": 0.5},
                    "negative_control_mode": {"type": "string", "enum": ["shuffled_labels", "time_shifted", "null_baseline"]},
                },
            },
            limits=ToolLimits(max_wall_seconds=300.0, max_memory_mb=512, max_cost_usd=0.0),
            deterministic=True,
        ),
        ToolAllowlistEntry(
            tool_id="scientific_center.ablation_comparator",
            version="1.0.0",
            code_revision="1643739730a8ada0229970af8d3bb1964668dcb1",
            status="ACTIVE",
            capabilities=("ablation_eval", "paired_control_comparison"),
            parameter_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "baseline_name": {"type": "string", "minLength": 1, "maxLength": 64},
                    "bootstrap_resamples": {"type": "integer", "minimum": 10, "maximum": 5000},
                },
            },
            limits=ToolLimits(max_wall_seconds=240.0, max_memory_mb=512, max_cost_usd=0.0),
            deterministic=True,
        ),
        ToolAllowlistEntry(
            tool_id="scientific_center.legacy_deprecated_eval",
            version="0.9.0",
            code_revision="1643739730a8ada0229970af8d3bb1964668dcb1",
            status="INACTIVE",
            capabilities=("legacy_eval",),
            parameter_schema={"type": "object", "additionalProperties": False, "properties": {}},
            limits=ToolLimits(max_wall_seconds=60.0, max_memory_mb=128, max_cost_usd=0.0),
            deterministic=True,
        ),
    ),
    registry_version=TOOL_ALLOWLIST_VERSION,
)


# ---------------------------------------------------------------------------
# Data Models for ExperimentScheduler (W5-S2-B)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExperimentScheduleRequest:
    """Bounded input specification for ExperimentScheduler (W5-S2-B)."""

    research_task: Mapping[str, Any]
    hypothesis_set: Mapping[str, Any]
    evidence_bundle: Mapping[str, Any]
    target_hypothesis_id: str
    protocol_id: str
    design_type: str
    steps: tuple[str, ...]
    controls: tuple[Mapping[str, Any], ...]
    metrics: tuple[Mapping[str, Any], ...]
    dataset_fingerprint: str
    budget: Mapping[str, Any]
    stop_conditions: tuple[str, ...]
    seed: int
    allowlisted_tool_id: str
    tool_parameters: Mapping[str, Any] | None = None
    idempotency_key: str | None = None


@dataclass(frozen=True)
class ScheduledExperimentResult:
    """Validated ExperimentSpec v1 proposal output (never executes tools or commits state)."""

    spec: dict[str, Any]
    spec_digest: str
    protocol_digest: str
    proposed_state: str = "EXPERIMENT_APPROVED"
    state_committed: bool = False
    replayed: bool = False


@dataclass(frozen=True)
class W5S2DesignSliceResult:
    """Combined atomic W5-S2 proposal result (EvidenceBundle + ExperimentSpec)."""

    evidence: RoutedEvidenceResult
    experiment: ScheduledExperimentResult


# ---------------------------------------------------------------------------
# Ephemeral ExperimentSpec Persistence Helpers (inside EphemeralW5S2Store)
# ---------------------------------------------------------------------------


_REQUIRED_EXPERIMENT_SPEC_COLUMNS = frozenset(
    {
        "idempotency_key",
        "experiment_id",
        "research_task_id",
        "project_id",
        "hypothesis_id",
        "spec_digest",
        "payload_json",
    }
)


def _ensure_experiment_spec_table(store: EphemeralW5S2Store) -> None:
    """Initialize and schema-verify ephemeral w5_s2_experiment_specs inside an isolated disposable store."""
    with store._connect(write=True) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS w5_s2_experiment_specs (
                idempotency_key TEXT PRIMARY KEY,
                experiment_id TEXT NOT NULL UNIQUE,
                research_task_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                hypothesis_id TEXT NOT NULL,
                spec_digest TEXT NOT NULL,
                payload_json TEXT NOT NULL CHECK(json_valid(payload_json))
            )
            """
        )
        existing_cols = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(w5_s2_experiment_specs)").fetchall()
        }
        missing_cols = sorted(_REQUIRED_EXPERIMENT_SPEC_COLUMNS - existing_cols)
        if missing_cols:
            raise RuntimeError(
                "incompatible_ephemeral_schema: existing w5_s2_experiment_specs table is missing "
                f"required columns {missing_cols!r}; recreate the disposable W5-S2 store"
            )


def _put_experiment_spec(
    store: EphemeralW5S2Store,
    *,
    idempotency_key: str,
    research_task_id: str,
    max_experiments: int,
    spec: Mapping[str, Any],
    spec_digest: str,
) -> tuple[dict[str, Any], str, bool]:
    payload_json = _canonical_json(spec)
    with store._connect(write=True) as conn:
        existing = conn.execute(
            "SELECT spec_digest, payload_json FROM w5_s2_experiment_specs WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if existing is not None:
            if str(existing["spec_digest"]) != spec_digest:
                raise ValueError(
                    f"idempotency_key_conflict: experiment_spec key {idempotency_key!r} "
                    f"already bound to a different digest"
                )
            return json.loads(str(existing["payload_json"])), str(existing["spec_digest"]), True

        # S2-11: Enforce ResearchTask.budget.max_experiments count cap atomically (replays do not double-count).
        task_exp_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM w5_s2_experiment_specs WHERE research_task_id = ?",
                (research_task_id,),
            ).fetchone()[0]
        )
        if task_exp_count >= max_experiments:
            raise ValueError(
                f"budget_exceeded: research_task {research_task_id!r} already has "
                f"{task_exp_count} scheduled experiments (max_experiments={max_experiments})"
            )

        conn.execute(
            """
            INSERT INTO w5_s2_experiment_specs(
                idempotency_key, experiment_id, research_task_id, project_id,
                hypothesis_id, spec_digest, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                idempotency_key,
                str(spec["experiment_id"]),
                research_task_id,
                str(spec["project_id"]),
                str(spec["hypothesis_id"]),
                spec_digest,
                payload_json,
            ),
        )
        return json.loads(payload_json), spec_digest, False


def count_experiment_specs(store: EphemeralW5S2Store) -> int:
    """Return number of persisted ExperimentSpec proposals in an EphemeralW5S2Store."""
    with store._connect(write=False) as conn:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='w5_s2_experiment_specs'"
        ).fetchone()
        if exists is None:
            return 0
        return int(conn.execute("SELECT COUNT(*) FROM w5_s2_experiment_specs").fetchone()[0])


# ---------------------------------------------------------------------------
# ExperimentScheduler (W5-S2-B)
# ---------------------------------------------------------------------------


class ExperimentScheduler:
    """W5-S2-B Declarative Experiment Scheduler emitting validated ExperimentSpec v1 proposals.

    Never executes experiments, never invokes tools, never mutates authoritative UPKB,
    and never commits state-machine transitions (`state_committed=False`).
    """

    def __init__(
        self,
        *,
        store: EphemeralW5S2Store,
        allowed_projects: frozenset[str] | None = None,
        tool_registry: ToolAllowlistRegistry | None = None,
    ) -> None:
        if store is None or not isinstance(store, EphemeralW5S2Store):
            raise ValueError(
                "store_required: ExperimentScheduler requires an EphemeralW5S2Store "
                "to enforce ResearchTask.budget.max_experiments and idempotency fail-closed"
            )
        self.allowed_projects = allowed_projects
        self.tool_registry = tool_registry or DEFAULT_TOOL_ALLOWLIST_REGISTRY
        self.store = store
        _ensure_experiment_spec_table(self.store)

    def schedule_experiment(self, request: ExperimentScheduleRequest) -> ScheduledExperimentResult:
        # 1. Fail-closed validation of ALL THREE v1 input contracts (S2-01).
        validator = _load_w5_contract_validator()
        if (
            not isinstance(request.research_task, Mapping)
            or request.research_task.get("contract") != "factory.w5.research-task"
            or request.research_task.get("contract_version") != 1
        ):
            raise validator.W5ContractValidationError(
                "ExperimentScheduler requires a valid factory.w5.research-task v1 contract"
            )
        if (
            not isinstance(request.hypothesis_set, Mapping)
            or request.hypothesis_set.get("contract") != "factory.w5.hypothesis-set"
            or request.hypothesis_set.get("contract_version") != 1
        ):
            raise validator.W5ContractValidationError(
                "ExperimentScheduler requires a valid factory.w5.hypothesis-set v1 contract"
            )
        if (
            not isinstance(request.evidence_bundle, Mapping)
            or request.evidence_bundle.get("contract") != "factory.w5.evidence-bundle"
            or request.evidence_bundle.get("contract_version") != 1
        ):
            raise validator.W5ContractValidationError(
                "ExperimentScheduler requires a valid factory.w5.evidence-bundle v1 contract"
            )

        task_digest = validator.require_valid_w5_contract(request.research_task)
        hyp_set_digest = validator.require_valid_w5_contract(request.hypothesis_set)
        bundle_digest = validator.require_valid_w5_contract(request.evidence_bundle)

        # 2. Cross-contract semantic binding & project isolation (S2-01, S2-02).
        task_id = str(request.research_task["task_id"])
        project_id = str(request.research_task["project_id"])
        task_allowed_projects = frozenset(str(p) for p in request.research_task["scope"]["allowed_projects"])

        if project_id not in task_allowed_projects:
            raise PermissionError(
                f"access_denied: task project_id {project_id!r} not in task scope.allowed_projects"
            )
        if self.allowed_projects is not None and project_id not in self.allowed_projects:
            raise PermissionError(
                f"access_denied: project_id {project_id!r} outside ExperimentScheduler allowed_projects"
            )
        if str(request.hypothesis_set["research_task_id"]) != task_id:
            raise ValueError(
                f"contract_binding_mismatch: hypothesis_set.research_task_id "
                f"{request.hypothesis_set['research_task_id']!r} != research_task.task_id {task_id!r}"
            )
        if str(request.hypothesis_set["project_id"]) != project_id:
            raise PermissionError(
                f"access_denied: hypothesis_set.project_id {request.hypothesis_set['project_id']!r} "
                f"!= research_task.project_id {project_id!r}"
            )
        if str(request.evidence_bundle["project_id"]) != project_id:
            raise PermissionError(
                f"access_denied: evidence_bundle.project_id {request.evidence_bundle['project_id']!r} "
                f"!= research_task.project_id {project_id!r}"
            )

        valid_hyp_ids = {str(h["hypothesis_id"]) for h in request.hypothesis_set["hypotheses"]}
        target_hyp_id = request.target_hypothesis_id.strip() if isinstance(request.target_hypothesis_id, str) else ""
        if not target_hyp_id or target_hyp_id not in valid_hyp_ids:
            raise ValueError(
                f"unknown_target_hypothesis: target_hypothesis_id {request.target_hypothesis_id!r} not in HypothesisSet"
            )
        if str(request.evidence_bundle["hypothesis_id"]) != target_hyp_id:
            raise ValueError(
                f"contract_binding_mismatch: evidence_bundle.hypothesis_id "
                f"{request.evidence_bundle['hypothesis_id']!r} != target_hypothesis_id {target_hyp_id!r}"
            )

        # 3. Verify registry integrity + static allowlisted tool + closed tool parameters (S2-12).
        registry_digest = self.tool_registry.verify_integrity()
        tool_entry = self.tool_registry.resolve_active_tool(request.allowlisted_tool_id)
        validated_tool_params = self.tool_registry.validate_tool_parameters(tool_entry, request.tool_parameters)

        # 4. Validate exact budget against BOTH ResearchTask.budget and tool.limits without rounding (S2-11, S2-12).
        if not isinstance(request.budget, Mapping):
            raise ValueError("budget must be a mapping")
        unknown_budget_keys = sorted(set(request.budget.keys()) - _ALLOWED_LIMIT_KEYS)
        if unknown_budget_keys:
            raise ValueError(f"budget contains unknown fields: {unknown_budget_keys!r}")
        missing_budget_keys = sorted(_ALLOWED_LIMIT_KEYS - set(request.budget.keys()))
        if missing_budget_keys:
            raise ValueError(f"budget missing required fields: {missing_budget_keys!r}")

        exp_wall = _validate_finite_number(request.budget["max_wall_seconds"], "budget.max_wall_seconds")
        exp_mem = request.budget["max_memory_mb"]
        if isinstance(exp_mem, bool) or not isinstance(exp_mem, int) or exp_mem < 16:
            raise ValueError("budget.max_memory_mb must be an integer >= 16")
        exp_cost = _validate_finite_number(request.budget["max_cost_usd"], "budget.max_cost_usd", allow_zero=True)

        task_budget = request.research_task["budget"]
        if _to_exact_decimal(exp_wall, "budget.max_wall_seconds") > _to_exact_decimal(
            task_budget["max_wall_seconds"], "task.budget.max_wall_seconds"
        ):
            raise ValueError(
                f"budget_exceeded: max_wall_seconds {exp_wall} exceeds ResearchTask limit "
                f"{task_budget['max_wall_seconds']}"
            )
        if _to_exact_decimal(exp_cost, "budget.max_cost_usd") > _to_exact_decimal(
            task_budget["max_cost_usd"], "task.budget.max_cost_usd"
        ):
            raise ValueError(
                f"budget_exceeded: max_cost_usd {exp_cost} exceeds ResearchTask limit "
                f"{task_budget['max_cost_usd']}"
            )
        if _to_exact_decimal(exp_wall, "budget.max_wall_seconds") > _to_exact_decimal(
            tool_entry.limits.max_wall_seconds, "tool.limits.max_wall_seconds"
        ):
            raise ValueError(
                f"budget_exceeded: max_wall_seconds {exp_wall} exceeds tool limit "
                f"{tool_entry.limits.max_wall_seconds}"
            )
        if exp_mem > tool_entry.limits.max_memory_mb:
            raise ValueError(
                f"budget_exceeded: max_memory_mb {exp_mem} exceeds tool limit "
                f"{tool_entry.limits.max_memory_mb}"
            )
        if _to_exact_decimal(exp_cost, "budget.max_cost_usd") > _to_exact_decimal(
            tool_entry.limits.max_cost_usd, "tool.limits.max_cost_usd"
        ):
            raise ValueError(
                f"budget_exceeded: max_cost_usd {exp_cost} exceeds tool limit "
                f"{tool_entry.limits.max_cost_usd}"
            )
        normalized_budget = {
            "max_wall_seconds": exp_wall,
            "max_memory_mb": exp_mem,
            "max_cost_usd": exp_cost,
        }

        # 5. Validate protocol structure, declarative steps, controls, metrics, fingerprint, seed, stop_conditions (S2-09..S2-12).
        protocol_id = request.protocol_id.strip() if isinstance(request.protocol_id, str) else ""
        if not _PROTOCOL_ID_RE.fullmatch(protocol_id):
            raise ValueError(f"invalid protocol_id: {request.protocol_id!r}")
        if request.design_type not in _VALID_DESIGN_TYPES:
            raise ValueError(f"unsupported design_type: {request.design_type!r}")

        if isinstance(request.steps, (str, bytes)) or not hasattr(request.steps, "__iter__"):
            raise ValueError("protocol.steps must be a non-empty sequence of declarative step strings")
        normalized_steps = [
            _validate_declarative_text(step, f"protocol.steps[{idx}]", min_len=5, max_len=500)
            for idx, step in enumerate(request.steps)
        ]
        if not normalized_steps:
            raise ValueError("protocol.steps must be non-empty")

        # S2-09: Mandatory controls
        if isinstance(request.controls, (str, bytes)) or not hasattr(request.controls, "__iter__"):
            raise ValueError("controls must be a non-empty sequence of control definitions")
        normalized_controls: list[dict[str, Any]] = []
        seen_control_ids: set[str] = set()
        for idx, ctrl in enumerate(request.controls):
            if not isinstance(ctrl, Mapping):
                raise ValueError(f"controls[{idx}] must be a mapping")
            unknown_c = sorted(set(ctrl.keys()) - _ALLOWED_CONTROL_KEYS)
            if unknown_c:
                raise ValueError(f"controls[{idx}] contains unknown fields: {unknown_c!r}")
            missing_c = sorted(_ALLOWED_CONTROL_KEYS - set(ctrl.keys()))
            if missing_c:
                raise ValueError(f"controls[{idx}] missing required fields: {missing_c!r}")
            cid = ctrl["control_id"].strip() if isinstance(ctrl["control_id"], str) else ""
            if not cid:
                raise ValueError(f"controls[{idx}].control_id must be non-empty")
            if cid in seen_control_ids:
                raise ValueError(f"duplicate control_id: {cid!r}")
            seen_control_ids.add(cid)
            ckind = ctrl["control_kind"]
            if ckind not in _VALID_CONTROL_KINDS:
                raise ValueError(f"controls[{idx}].control_kind unsupported: {ckind!r}")
            cdesc = _validate_declarative_text(ctrl["description"], f"controls[{idx}].description", min_len=3, max_len=400)
            normalized_controls.append({"control_id": cid, "control_kind": ckind, "description": cdesc})
        if not normalized_controls:
            raise ValueError("controls must be non-empty")

        # S2-10: Mandatory metrics with EXACTLY ONE primary=True metric
        if isinstance(request.metrics, (str, bytes)) or not hasattr(request.metrics, "__iter__"):
            raise ValueError("metrics must be a non-empty sequence of metric definitions")
        normalized_metrics: list[dict[str, Any]] = []
        seen_metric_ids: set[str] = set()
        primary_count = 0
        for idx, metric in enumerate(request.metrics):
            if not isinstance(metric, Mapping):
                raise ValueError(f"metrics[{idx}] must be a mapping")
            unknown_m = sorted(set(metric.keys()) - _ALLOWED_METRIC_KEYS)
            if unknown_m:
                raise ValueError(f"metrics[{idx}] contains unknown fields: {unknown_m!r}")
            missing_m = sorted(_ALLOWED_METRIC_KEYS - set(metric.keys()))
            if missing_m:
                raise ValueError(f"metrics[{idx}] missing required fields: {missing_m!r}")
            mid = metric["metric_id"].strip() if isinstance(metric["metric_id"], str) else ""
            if not mid:
                raise ValueError(f"metrics[{idx}].metric_id must be non-empty")
            if mid in seen_metric_ids:
                raise ValueError(f"duplicate metric_id: {mid!r}")
            seen_metric_ids.add(mid)
            mname = _validate_declarative_text(metric["name"], f"metrics[{idx}].name", min_len=1, max_len=128)
            munit = metric["unit"]
            if not isinstance(munit, str):
                raise ValueError(f"metrics[{idx}].unit must be a string")
            if munit and _CONTROL_CHAR_RE.search(munit):
                raise ValueError(f"metrics[{idx}].unit contains control characters")
            mprimary = metric["primary"]
            if not isinstance(mprimary, bool):
                raise ValueError(f"metrics[{idx}].primary must be a boolean")
            if mprimary:
                primary_count += 1
            normalized_metrics.append(
                {"metric_id": mid, "name": mname, "unit": munit.strip(), "primary": mprimary}
            )
        if not normalized_metrics:
            raise ValueError("metrics must be non-empty")
        if primary_count == 0:
            raise ValueError("missing_primary_metric: metrics must declare exactly one primary=True metric")
        if primary_count > 1:
            raise ValueError(
                f"ambiguous_primary_metric: metrics declared {primary_count} primary=True metrics; expected exactly 1"
            )

        # Dataset fingerprint (64-hex) and bounded integer seed (reject bool, str, negative, out-of-range)
        dataset_fp = validate_sha256_hex(request.dataset_fingerprint, label="dataset_fingerprint")
        if isinstance(request.seed, bool) or not isinstance(request.seed, int):
            raise ValueError("seed must be an integer (bool and strings are forbidden)")
        if request.seed < MIN_SEED or request.seed > MAX_SEED:
            raise ValueError(f"seed must be within [{MIN_SEED}, {MAX_SEED}], got {request.seed}")

        # Stop conditions (non-empty, declarative, unique normalized)
        if isinstance(request.stop_conditions, (str, bytes)) or not hasattr(request.stop_conditions, "__iter__"):
            raise ValueError("stop_conditions must be a non-empty sequence of declarative strings")
        normalized_stops: list[str] = []
        seen_stops: set[str] = set()
        for idx, cond in enumerate(request.stop_conditions):
            clean_cond = _validate_declarative_text(cond, f"stop_conditions[{idx}]", min_len=5, max_len=300)
            norm_key = re.sub(r"\s+", " ", clean_cond).casefold()
            if norm_key in seen_stops:
                raise ValueError(f"duplicate stop_condition: {clean_cond!r}")
            seen_stops.add(norm_key)
            normalized_stops.append(clean_cond)
        if not normalized_stops:
            raise ValueError("stop_conditions must be non-empty")

        # 6. Canonical protocol_digest binding inputs, registry digest, tool identity/params, and seed (S2-12, S2-18).
        protocol_material = {
            "research_task_digest": task_digest,
            "hypothesis_set_digest": hyp_set_digest,
            "evidence_bundle_digest": bundle_digest,
            "evidence_bundle_provenance_digest": str(request.evidence_bundle["provenance_digest"]),
            "project_id": project_id,
            "hypothesis_id": target_hyp_id,
            "protocol_id": protocol_id,
            "design_type": request.design_type,
            "steps": normalized_steps,
            "controls": normalized_controls,
            "metrics": normalized_metrics,
            "dataset_fingerprint": dataset_fp,
            "budget": normalized_budget,
            "stop_conditions": normalized_stops,
            "seed": request.seed,
            "allowlisted_tool_id": tool_entry.tool_id,
            "tool_version": tool_entry.version,
            "tool_code_revision": tool_entry.code_revision,
            "tool_registry_version": self.tool_registry.registry_version,
            "tool_registry_digest": registry_digest,
            "tool_parameters": validated_tool_params,
        }
        protocol_digest = _sha256_canonical(protocol_material)
        experiment_id = f"EXP-{protocol_digest[:12].upper()}"

        spec_doc: dict[str, Any] = {
            "contract": "factory.w5.experiment-spec",
            "contract_version": 1,
            "experiment_id": experiment_id,
            "project_id": project_id,
            "hypothesis_id": target_hyp_id,
            "protocol": {
                "protocol_id": protocol_id,
                "design_type": request.design_type,
                "steps": normalized_steps,
                "protocol_digest": protocol_digest,
            },
            "controls": normalized_controls,
            "metrics": normalized_metrics,
            "dataset_fingerprint": dataset_fp,
            "budget": normalized_budget,
            "stop_conditions": normalized_stops,
            "seed": request.seed,
            "allowlisted_tool_id": tool_entry.tool_id,
        }

        # 7. Fail-closed validation against frozen W5-S0 ExperimentSpec v1 JSON Schema + semantics.
        spec_digest = validator.require_valid_w5_contract(spec_doc)

        # 8. Idempotent ephemeral storage + mandatory ResearchTask.budget.max_experiments cap (S2-11, S2-13, S2-14).
        idem_key = (
            validate_sha256_hex(request.idempotency_key, label="idempotency_key")
            if request.idempotency_key is not None
            else _sha256_canonical(
                {
                    "transition": "EXPERIMENT_APPROVED",
                    "research_task_id": task_id,
                    "hypothesis_id": target_hyp_id,
                    "experiment_spec_digest": spec_digest,
                }
            )
        )
        task_max_experiments = task_budget["max_experiments"]
        if isinstance(task_max_experiments, bool) or not isinstance(task_max_experiments, int) or task_max_experiments < 1:
            raise ValueError("task.budget.max_experiments must be an integer >= 1")
        spec_doc, spec_digest, replayed = _put_experiment_spec(
            self.store,
            idempotency_key=idem_key,
            research_task_id=task_id,
            max_experiments=task_max_experiments,
            spec=spec_doc,
            spec_digest=spec_digest,
        )
        protocol_digest = str(spec_doc["protocol"]["protocol_digest"])

        return ScheduledExperimentResult(
            spec=spec_doc,
            spec_digest=spec_digest,
            protocol_digest=protocol_digest,
            proposed_state="EXPERIMENT_APPROVED",
            state_committed=False,
            replayed=replayed,
        )


def run_w5_s2_design_slice(
    *,
    store: EphemeralW5S2Store,
    evidence_request: EvidenceRouteRequest,
    protocol_id: str,
    design_type: str,
    steps: tuple[str, ...],
    controls: tuple[Mapping[str, Any], ...],
    metrics: tuple[Mapping[str, Any], ...],
    dataset_fingerprint: str,
    budget: Mapping[str, Any],
    stop_conditions: tuple[str, ...],
    allowlisted_tool_id: str,
    tool_parameters: Mapping[str, Any] | None = None,
    experiment_seed: int | None = None,
    experiment_idempotency_key: str | None = None,
    evidence_router: EvidenceRouter | None = None,
    experiment_scheduler: ExperimentScheduler | None = None,
) -> W5S2DesignSliceResult:
    """Execute EvidenceRouter -> ExperimentScheduler inside ONE mandatory atomic EphemeralW5S2Store transaction (S2-15).

    Requirements enforced fail-closed:
    - A shared `EphemeralW5S2Store` is MANDATORY; calling without a valid store fails closed
      before invoking EvidenceRouter or ExperimentScheduler.
    - No arbitrary user callbacks are accepted or executed.
    - Any failure before commit rolls back the entire SQLite transaction so zero partial
      records are persisted while preserving any pre-existing committed records in `store`.
    """
    if store is None or not isinstance(store, EphemeralW5S2Store):
        raise ValueError(
            "atomic_store_required: run_w5_s2_design_slice requires a shared EphemeralW5S2Store"
        )
    if evidence_router is not None and evidence_router.store is not store:
        raise ValueError("evidence_router.store must match the shared transactional store")
    if experiment_scheduler is not None and experiment_scheduler.store is not store:
        raise ValueError("experiment_scheduler.store must match the shared transactional store")

    router = evidence_router or EvidenceRouter(store=store)
    scheduler = experiment_scheduler or ExperimentScheduler(store=store)
    _ensure_experiment_spec_table(store)

    with store.transaction():
        routed = router.route_evidence(evidence_request)
        seed_value = evidence_request.seed if experiment_seed is None else experiment_seed
        scheduled = scheduler.schedule_experiment(
            ExperimentScheduleRequest(
                research_task=evidence_request.research_task,
                hypothesis_set=evidence_request.hypothesis_set,
                evidence_bundle=routed.bundle,
                target_hypothesis_id=evidence_request.target_hypothesis_id,
                protocol_id=protocol_id,
                design_type=design_type,
                steps=steps,
                controls=controls,
                metrics=metrics,
                dataset_fingerprint=dataset_fingerprint,
                budget=budget,
                stop_conditions=stop_conditions,
                seed=seed_value,
                allowlisted_tool_id=allowlisted_tool_id,
                tool_parameters=tool_parameters,
                idempotency_key=experiment_idempotency_key,
            )
        )
        return W5S2DesignSliceResult(evidence=routed, experiment=scheduled)
