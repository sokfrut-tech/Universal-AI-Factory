"""W5-S2-A Read-Only Evidence Router: Provenance, License Policy, and Source Independence.

Strict W5-S2-A scope boundaries (see docs/W5_S2_DESIGN_AND_ACCEPTANCE_2026-12-24.md):
- Implements ONLY EvidenceRouter, LicensePolicyRegistry (license-policy:v1),
  OriginIdentity / origin:v1 fingerprinting, and EphemeralW5S2Store.
- Consumes validated ResearchTask v1 + HypothesisSet v1 + explicitly supplied in-memory
  source/evidence candidates; emits validated EvidenceBundle v1 strictly conforming to
  the frozen W5-S0 JSON Schema (`additionalProperties: false`, zero schema edits).
- NO ExperimentScheduler (deferred to PR W5-S2-B), NO experiment execution (W5-S3),
  NO shell/network/web crawling, NO authoritative UPKB writes, NO SQL migrations,
  NO Task Ledger / World Events writes, NO state-machine commits, and NO changes to
  `PipelineConfig.evidence_mode="v1"`.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import sqlite3
import sys
from types import MappingProxyType
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

from .world_intelligence import validate_sha256_hex

_REPO_ROOT = Path(__file__).resolve().parents[1]
_TOOLS_DIR = _REPO_ROOT / "UPKB" / "tools"

LICENSE_POLICY_VERSION = "license-policy:v1"
ORIGIN_NORMALIZER_VERSION = "origin:v1"

_VALID_SOURCE_TYPES = frozenset(
    {"repository", "file", "webpage", "paper", "dataset", "conversation", "runtime", "other"}
)
_VALID_EVIDENCE_ROLES = frozenset({"supports", "contradicts", "context"})
_VALID_ORIGIN_KINDS = frozenset({"doi", "preprint", "git", "dataset", "file", "mirror", "unknown"})
_GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_DOI_PREFIX_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)", re.IGNORECASE)
_DOI_BODY_RE = re.compile(r"^10\.\d{4,9}/\S+$")
_ARXIV_URI_RE = re.compile(
    r"^https?://(?:(?:export\.)?arxiv\.org/(?:abs|pdf|src)/|ar5iv\.labs\.arxiv\.org/html/)"
    r"([a-z\-]+(?:\.[a-z\-]+)?/\d{7}|\d{4}\.\d{4,5})(v\d+)?(?:\.pdf)?(?:[?#].*)?$",
    re.IGNORECASE,
)

# Ephemeral W5 tables permitted inside a dedicated disposable W5 SQLite store.
_ALLOWED_EPHEMERAL_TABLES = frozenset(
    {
        "w5_s1_tasks",
        "w5_s1_hypothesis_sets",
        "w5_s2_evidence_bundles",
        "w5_s2_experiment_specs",
    }
)

# Authoritative tables that EphemeralW5S2Store must NEVER share a database with.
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


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_canonical(obj: Any) -> str:
    return hashlib.sha256(_canonical_json(obj).encode("utf-8")).hexdigest()


def _parse_iso_utc(value: Any, label: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a timezone-aware ISO-8601 UTC timestamp")
    raw = value.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{label} is not a valid ISO-8601 timestamp: {value!r}") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{label} must include an explicit timezone offset: {value!r}")
    return dt.astimezone(timezone.utc)


def _validate_positive_finite(value: Any, label: str, *, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    val = float(value)
    if allow_zero:
        if val < 0.0:
            raise ValueError(f"{label} must be >= 0")
    elif val <= 0.0:
        raise ValueError(f"{label} must be > 0")
    return val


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


def _bundle_semantic_digest(bundle: Mapping[str, Any]) -> str:
    """Compute canonical SHA-256 of all EvidenceBundle semantic fields excluding assembled_at."""
    semantic_view = {k: v for k, v in bundle.items() if k != "assembled_at"}
    return _sha256_canonical(semantic_view)


# ---------------------------------------------------------------------------
# S2-05: Strict Versioned License Policy Registry (license-policy:v1)
# ---------------------------------------------------------------------------


def _freeze_str_tuple(items: Any, label: str, *, allow_empty: bool = False) -> tuple[str, ...]:
    """Validate and defensively copy a non-string iterable of trimmed non-empty strings."""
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


@dataclass(frozen=True)
class LicensePolicyEntry:
    """Immutable versioned license admissibility rule for S2-05 fail-closed enforcement."""

    license_id: str
    decision: str  # "ALLOW" or "DENY"
    allowed_uses: tuple[str, ...]
    redistribution_constraints: tuple[str, ...]
    policy_version: str = LICENSE_POLICY_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.license_id, str) or not self.license_id or self.license_id != self.license_id.strip():
            raise ValueError(f"invalid license_id in policy entry: {self.license_id!r}")
        if self.decision not in {"ALLOW", "DENY"}:
            raise ValueError(f"invalid license policy decision: {self.decision!r}")
        if not isinstance(self.policy_version, str) or not self.policy_version or self.policy_version != self.policy_version.strip():
            raise ValueError("policy_version must be a non-empty trimmed string")
        frozen_uses = _freeze_str_tuple(
            self.allowed_uses,
            f"entry({self.license_id}).allowed_uses",
            allow_empty=(self.decision == "DENY"),
        )
        frozen_constraints = _freeze_str_tuple(
            self.redistribution_constraints,
            f"entry({self.license_id}).redistribution_constraints",
            allow_empty=True,
        )
        if self.decision == "DENY" and frozen_uses:
            raise ValueError(f"DENY license policy entry {self.license_id!r} must not declare allowed_uses")
        object.__setattr__(self, "allowed_uses", frozen_uses)
        object.__setattr__(self, "redistribution_constraints", frozen_constraints)


class LicensePolicyRegistry:
    """Strictly immutable, versioned fail-closed license registry for EvidenceRouter (S2-05).

    All nested collections are defensively copied into tuples and wrapped inside a read-only
    `MappingProxyType`; post-initialization attribute mutation raises `AttributeError`,
    guaranteeing that `policy_digest` always matches the active enforced rules.
    """

    __slots__ = ("_policy_version", "_entries", "_policy_digest", "_frozen")

    def __init__(
        self,
        entries: tuple[LicensePolicyEntry, ...],
        *,
        policy_version: str = LICENSE_POLICY_VERSION,
    ) -> None:
        if isinstance(entries, (str, bytes)) or not hasattr(entries, "__iter__"):
            raise ValueError("LicensePolicyRegistry entries must be an iterable of LicensePolicyEntry")
        entries_tuple = tuple(entries)
        if not entries_tuple:
            raise ValueError("LicensePolicyRegistry requires at least one policy entry")
        if not isinstance(policy_version, str) or not policy_version or policy_version != policy_version.strip():
            raise ValueError("policy_version must be a non-empty trimmed string")
        mapping: dict[str, LicensePolicyEntry] = {}
        for entry in entries_tuple:
            if not isinstance(entry, LicensePolicyEntry):
                raise ValueError(f"expected LicensePolicyEntry, got {type(entry).__name__}")
            if entry.policy_version != policy_version:
                raise ValueError(
                    f"license policy entry {entry.license_id!r} version {entry.policy_version!r} "
                    f"does not match registry version {policy_version!r}"
                )
            if entry.license_id in mapping:
                raise ValueError(f"duplicate license_id in policy registry: {entry.license_id!r}")
            mapping[entry.license_id] = entry
        frozen_entries = MappingProxyType(mapping)
        digest = _sha256_canonical(
            {
                "policy_version": policy_version,
                "entries": [
                    {
                        "license_id": e.license_id,
                        "decision": e.decision,
                        "allowed_uses": list(e.allowed_uses),
                        "redistribution_constraints": list(e.redistribution_constraints),
                    }
                    for _, e in sorted(frozen_entries.items())
                ],
            }
        )
        object.__setattr__(self, "_policy_version", policy_version)
        object.__setattr__(self, "_entries", frozen_entries)
        object.__setattr__(self, "_policy_digest", digest)
        object.__setattr__(self, "_frozen", True)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"LicensePolicyRegistry is immutable; cannot set attribute {name!r}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"LicensePolicyRegistry is immutable; cannot delete attribute {name!r}")

    @property
    def policy_version(self) -> str:
        return self._policy_version

    @property
    def policy_digest(self) -> str:
        return self._policy_digest

    @property
    def entries(self) -> Mapping[str, LicensePolicyEntry]:
        return self._entries

    def check_admissible(
        self,
        *,
        license_id: str | None,
        source_id: str,
        document_license_id: str | None = None,
        required_uses: tuple[str, ...] = ("research_analysis",),
    ) -> LicensePolicyEntry:
        """Fail-closed license validation for a candidate source (S2-05)."""
        if license_id is None or not isinstance(license_id, str) or not license_id.strip():
            raise PermissionError(
                f"license_policy_rejected: source {source_id!r} has missing or null license_id"
            )
        if license_id != license_id.strip():
            raise PermissionError(
                f"license_policy_rejected: source {source_id!r} has untrimmed/ambiguous license_id {license_id!r}"
            )
        if document_license_id is not None:
            if not isinstance(document_license_id, str) or not document_license_id.strip():
                raise PermissionError(
                    f"license_policy_conflict: source {source_id!r} has blank document_license_id"
                )
            if document_license_id != license_id:
                raise PermissionError(
                    f"license_policy_conflict: source {source_id!r} metadata license_id {license_id!r} "
                    f"conflicts with document_license_id {document_license_id!r}"
                )
        try:
            validated_uses = _freeze_str_tuple(required_uses, "required_uses", allow_empty=False)
        except ValueError as exc:
            raise PermissionError(
                f"license_policy_rejected: source {source_id!r} has invalid or empty required_uses: {exc}"
            ) from exc
        entry = self._entries.get(license_id)
        if entry is None:
            raise PermissionError(
                f"license_policy_rejected: source {source_id!r} uses unregistered/unknown license_id {license_id!r}"
            )
        if entry.decision != "ALLOW":
            raise PermissionError(
                f"license_policy_rejected: source {source_id!r} license_id {license_id!r} is DENIED by {self.policy_version}"
            )
        for use in validated_uses:
            if use not in entry.allowed_uses:
                raise PermissionError(
                    f"license_policy_rejected: source {source_id!r} license_id {license_id!r} "
                    f"does not permit required use {use!r}"
                )
        return entry


DEFAULT_LICENSE_POLICY_REGISTRY = LicensePolicyRegistry(
    entries=(
        LicensePolicyEntry(
            license_id="MIT",
            decision="ALLOW",
            allowed_uses=("research_analysis", "citation_excerpt", "derivative_summary"),
            redistribution_constraints=("preserve_copyright_notice",),
        ),
        LicensePolicyEntry(
            license_id="Apache-2.0",
            decision="ALLOW",
            allowed_uses=("research_analysis", "citation_excerpt", "derivative_summary"),
            redistribution_constraints=("preserve_license_and_notice",),
        ),
        LicensePolicyEntry(
            license_id="BSD-2-Clause",
            decision="ALLOW",
            allowed_uses=("research_analysis", "citation_excerpt", "derivative_summary"),
            redistribution_constraints=("preserve_copyright_notice",),
        ),
        LicensePolicyEntry(
            license_id="BSD-3-Clause",
            decision="ALLOW",
            allowed_uses=("research_analysis", "citation_excerpt", "derivative_summary"),
            redistribution_constraints=("preserve_copyright_notice", "no_endorsement"),
        ),
        LicensePolicyEntry(
            license_id="ISC",
            decision="ALLOW",
            allowed_uses=("research_analysis", "citation_excerpt", "derivative_summary"),
            redistribution_constraints=("preserve_copyright_notice",),
        ),
        LicensePolicyEntry(
            license_id="CC0-1.0",
            decision="ALLOW",
            allowed_uses=("research_analysis", "citation_excerpt", "derivative_summary"),
            redistribution_constraints=(),
        ),
        LicensePolicyEntry(
            license_id="CC-BY-4.0",
            decision="ALLOW",
            allowed_uses=("research_analysis", "citation_excerpt", "derivative_summary"),
            redistribution_constraints=("attribution_required",),
        ),
        LicensePolicyEntry(
            license_id="CC-BY-SA-4.0",
            decision="ALLOW",
            allowed_uses=("research_analysis", "citation_excerpt"),
            redistribution_constraints=("attribution_required", "share_alike"),
        ),
        LicensePolicyEntry(
            license_id="Unlicense",
            decision="ALLOW",
            allowed_uses=("research_analysis", "citation_excerpt", "derivative_summary"),
            redistribution_constraints=(),
        ),
        LicensePolicyEntry(
            license_id="LicenseRef-Factory-Internal-ReadOnly",
            decision="ALLOW",
            allowed_uses=("research_analysis", "citation_excerpt", "derivative_summary"),
            redistribution_constraints=("internal_project_only", "no_external_redistribution"),
        ),
        # Explicitly DENIED licenses
        LicensePolicyEntry(
            license_id="Proprietary",
            decision="DENY",
            allowed_uses=(),
            redistribution_constraints=("prohibited",),
        ),
        LicensePolicyEntry(
            license_id="ALL-RIGHTS-RESERVED",
            decision="DENY",
            allowed_uses=(),
            redistribution_constraints=("prohibited",),
        ),
        LicensePolicyEntry(
            license_id="AGPL-3.0-only",
            decision="DENY",
            allowed_uses=(),
            redistribution_constraints=("network_copyleft_incompatible",),
        ),
        LicensePolicyEntry(
            license_id="SSPL-1.0",
            decision="DENY",
            allowed_uses=(),
            redistribution_constraints=("non_osi_incompatible",),
        ),
        LicensePolicyEntry(
            license_id="LicenseRef-Restricted-NoAI",
            decision="DENY",
            allowed_uses=(),
            redistribution_constraints=("automated_analysis_prohibited",),
        ),
        LicensePolicyEntry(
            license_id="LicenseRef-Revoked",
            decision="DENY",
            allowed_uses=(),
            redistribution_constraints=("revoked_license",),
        ),
    ),
    policy_version=LICENSE_POLICY_VERSION,
)


# ---------------------------------------------------------------------------
# S2-06: Origin Identity Normalizer & Independence Fingerprinting (origin:v1)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OriginIdentity:
    """Internal upstream origin descriptor for deterministic origin:v1 fingerprinting.

    This structure is internal only and is never added as an extra property on the
    frozen EvidenceBundle JSON Schema.
    """

    kind: str  # "doi", "preprint", "git", "dataset", "file", "mirror", "unknown"
    identifier: str = ""
    publisher: str = ""
    version: str = ""
    repo: str = ""
    path: str = ""
    revision: str = ""
    upstream: OriginIdentity | None = None

    def __post_init__(self) -> None:
        if self.kind not in _VALID_ORIGIN_KINDS:
            raise ValueError(f"unsupported origin kind: {self.kind!r}")


def _normalize_repo_identity(repo: str) -> str:
    raw = repo.strip()
    if not raw:
        raise ValueError("git origin requires non-empty repo")
    if "://" in raw:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").casefold()
        path = parsed.path.strip("/")
        if path.endswith(".git"):
            path = path[:-4]
        if not host or not path:
            raise ValueError(f"invalid git repo URI: {repo!r}")
        return f"{host}/{path.casefold()}"
    cleaned = raw.strip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    return cleaned.casefold()


def _infer_origin_from_uri(canonical_uri: str) -> OriginIdentity | None:
    uri = canonical_uri.strip()
    if _DOI_PREFIX_RE.match(uri):
        doi_body = _DOI_PREFIX_RE.sub("", uri).strip().casefold()
        if _DOI_BODY_RE.fullmatch(doi_body):
            return OriginIdentity(kind="doi", identifier=doi_body)
    arxiv_match = _ARXIV_URI_RE.match(uri)
    if arxiv_match:
        arxiv_id = arxiv_match.group(1).casefold()
        arxiv_ver = (arxiv_match.group(2) or "").casefold()
        return OriginIdentity(kind="preprint", publisher="arxiv", identifier=arxiv_id, version=arxiv_ver)
    return None


def _canonicalize_origin_identity(
    origin: OriginIdentity | None,
    *,
    canonical_uri: str,
    content_sha256: str,
) -> tuple[dict[str, Any], bool]:
    """Return (canonical_origin_identity_dict, is_fallback)."""
    resolved = origin
    if resolved is None:
        resolved = _infer_origin_from_uri(canonical_uri)
    if resolved is None or resolved.kind == "unknown":
        return (
            {
                "algorithm": ORIGIN_NORMALIZER_VERSION,
                "kind": "content_sha256_fallback",
                "content_sha256": content_sha256,
            },
            True,
        )

    if resolved.kind == "mirror":
        if resolved.upstream is None or resolved.upstream.kind in {"mirror", "unknown"}:
            raise ValueError("mirror origin must specify a concrete non-mirror upstream OriginIdentity")
        return _canonicalize_origin_identity(
            resolved.upstream,
            canonical_uri=canonical_uri,
            content_sha256=content_sha256,
        )

    if resolved.kind == "doi":
        doi_clean = _DOI_PREFIX_RE.sub("", resolved.identifier.strip()).strip().casefold()
        if not _DOI_BODY_RE.fullmatch(doi_clean):
            raise ValueError(f"invalid DOI identifier: {resolved.identifier!r}")
        return (
            {
                "algorithm": ORIGIN_NORMALIZER_VERSION,
                "kind": "doi",
                "doi": doi_clean,
            },
            False,
        )

    if resolved.kind == "preprint":
        pub = resolved.publisher.strip().casefold()
        ident = resolved.identifier.strip().casefold()
        ver = resolved.version.strip().casefold()
        if not pub or not ident:
            raise ValueError("preprint origin requires non-empty publisher and identifier")
        payload: dict[str, Any] = {
            "algorithm": ORIGIN_NORMALIZER_VERSION,
            "kind": "preprint",
            "publisher": pub,
            "identifier": ident,
        }
        if ver:
            payload["version"] = ver
        return payload, False

    if resolved.kind == "git":
        repo_norm = _normalize_repo_identity(resolved.repo)
        path_norm = resolved.path.strip().lstrip("/").replace("\\", "/")
        rev_norm = resolved.revision.strip().casefold()
        if not path_norm:
            raise ValueError("git origin requires non-empty artifact path")
        if not _GIT_SHA_RE.fullmatch(rev_norm):
            raise ValueError(f"git origin requires immutable 40-char hex commit SHA, got {resolved.revision!r}")
        return (
            {
                "algorithm": ORIGIN_NORMALIZER_VERSION,
                "kind": "git",
                "repo": repo_norm,
                "path": path_norm,
                "revision": rev_norm,
            },
            False,
        )

    if resolved.kind == "dataset":
        pub = resolved.publisher.strip().casefold()
        ident = resolved.identifier.strip().casefold()
        ver = resolved.version.strip().casefold()
        if not pub or not ident or not ver:
            raise ValueError("dataset origin requires non-empty publisher, identifier, and version")
        return (
            {
                "algorithm": ORIGIN_NORMALIZER_VERSION,
                "kind": "dataset",
                "publisher": pub,
                "identifier": ident,
                "version": ver,
            },
            False,
        )

    if resolved.kind == "file":
        pub = resolved.publisher.strip().casefold()
        ident = resolved.identifier.strip().casefold()
        if not pub or not ident:
            raise ValueError("file origin requires non-empty publisher and identifier")
        return (
            {
                "algorithm": ORIGIN_NORMALIZER_VERSION,
                "kind": "file",
                "publisher": pub,
                "identifier": ident,
            },
            False,
        )

    raise ValueError(f"unhandled origin kind: {resolved.kind!r}")


def compute_origin_fingerprint(
    origin: OriginIdentity | None,
    *,
    canonical_uri: str,
    content_sha256: str,
) -> tuple[str, bool]:
    """Compute deterministic `"origin:v1:" + SHA256(canonical_origin_identity)`."""
    valid_sha = validate_sha256_hex(content_sha256, label="content_sha256")
    canonical_identity, is_fallback = _canonicalize_origin_identity(
        origin,
        canonical_uri=canonical_uri,
        content_sha256=valid_sha,
    )
    digest = _sha256_canonical(canonical_identity)
    return f"{ORIGIN_NORMALIZER_VERSION}:{digest}", is_fallback


# ---------------------------------------------------------------------------
# Data Models for EvidenceRouter (S2-A)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceCandidate:
    """Explicitly supplied read-only candidate source for EvidenceRouter."""

    source_id: str
    project_id: str
    source_type: str
    canonical_uri: str
    observed_at: str
    content_sha256: str
    license_id: str | None
    origin: OriginIdentity | None = None
    document_license_id: str | None = None
    freshness_max_age_seconds: float | None = None
    required_uses: tuple[str, ...] = ("research_analysis",)
    raw_content_bytes: bytes | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.required_uses, (str, bytes)) and hasattr(self.required_uses, "__iter__"):
            object.__setattr__(self, "required_uses", tuple(self.required_uses))


@dataclass(frozen=True)
class EvidenceItemCandidate:
    """Explicitly supplied read-only evidence excerpt bound to a SourceCandidate."""

    evidence_id: str
    source_id: str
    evidence_role: str
    excerpt: str
    locator: str
    artifact_sha256: str
    hypothesis_id: str | None = None
    raw_artifact_bytes: bytes | None = None


@dataclass(frozen=True)
class EvidenceRouteRequest:
    """Bounded input request for EvidenceRouter (W5-S2-A)."""

    research_task: Mapping[str, Any]
    hypothesis_set: Mapping[str, Any]
    target_hypothesis_id: str
    sources: tuple[SourceCandidate, ...]
    evidence_items: tuple[EvidenceItemCandidate, ...]
    seed: int = 0
    assembled_at: str | None = None
    idempotency_key: str | None = None


@dataclass(frozen=True)
class RoutedEvidenceResult:
    """Validated EvidenceBundle v1 proposal output (never commits state transitions)."""

    bundle: dict[str, Any]
    bundle_digest: str
    provenance_digest: str
    proposed_state: str = "EVIDENCE_READY"
    state_committed: bool = False
    replayed: bool = False


# ---------------------------------------------------------------------------
# EphemeralW5S2Store (Strictly Isolated Disposable Store)
# ---------------------------------------------------------------------------


class EphemeralW5S2Store:
    """In-memory or isolated disposable SQLite store for W5-S2 proposals.

    Guarantees:
    - Preflight-checks any existing SQLite file in read-only mode (`?mode=ro`) BEFORE
      opening for write, refusing authoritative UPKB / World Intelligence / Task Ledger
      tables (`PermissionError: authoritative_upkb_write_forbidden`) and arbitrary foreign
      tables (`PermissionError: ephemeral_store_isolation_violation`).
    - Supports atomic `transaction()` grouping for S2-A and S2-B (S2-15).
    - Enforces idempotency by `idempotency_key` (`S2-13`, `S2-14`).
    """

    def __init__(self, db_path: Path | str | None = None) -> None:
        self._is_memory = db_path is None or str(db_path) == ":memory:"
        self._db_target = ":memory:" if self._is_memory else str(Path(db_path))
        self._mem_conn: sqlite3.Connection | None = None
        if self._is_memory:
            self._mem_conn = sqlite3.connect(":memory:", isolation_level=None)
            self._mem_conn.row_factory = sqlite3.Row
            self._mem_conn.execute("PRAGMA foreign_keys = ON;")
        else:
            target_path = Path(self._db_target)
            if target_path.exists():
                self._preflight_check_existing_file_readonly(target_path)
            target_path.parent.mkdir(parents=True, exist_ok=True)
        self._active_conn: sqlite3.Connection | None = None
        self._init_db()

    @staticmethod
    def _check_existing_tables(existing_tables: set[str]) -> None:
        forbidden = sorted(existing_tables & _FORBIDDEN_AUTHORITATIVE_TABLES)
        if forbidden:
            raise PermissionError(
                "authoritative_upkb_write_forbidden: EphemeralW5S2Store cannot share a database "
                f"with authoritative tables {forbidden!r}; use in-memory or a dedicated disposable DB"
            )
        foreign = sorted(existing_tables - _ALLOWED_EPHEMERAL_TABLES)
        if foreign:
            raise PermissionError(
                "ephemeral_store_isolation_violation: EphemeralW5S2Store refuses to open a database "
                f"containing non-ephemeral tables {foreign!r}"
            )

    @classmethod
    def _preflight_check_existing_file_readonly(cls, target_path: Path) -> None:
        uri = target_path.resolve().as_uri() + "?mode=ro"
        ro_conn = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            existing_tables = {
                str(row[0])
                for row in ro_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
        finally:
            ro_conn.close()
        cls._check_existing_tables(existing_tables)

    def close(self) -> None:
        if self._mem_conn is not None:
            self._mem_conn.close()
            self._mem_conn = None

    @contextlib.contextmanager
    def _connect(self, *, write: bool = False):
        if self._active_conn is not None:
            yield self._active_conn
            return
        if self._mem_conn is not None:
            if write:
                self._mem_conn.execute("BEGIN IMMEDIATE")
                try:
                    yield self._mem_conn
                    self._mem_conn.execute("COMMIT")
                except Exception:
                    if self._mem_conn.in_transaction:
                        self._mem_conn.execute("ROLLBACK")
                    raise
            else:
                yield self._mem_conn
            return
        conn = sqlite3.connect(self._db_target, timeout=15, isolation_level=None)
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

    @contextlib.contextmanager
    def transaction(self):
        """Run multiple ephemeral S2 writes inside a single atomic transaction."""
        if self._active_conn is not None:
            yield self
            return
        with self._connect(write=True) as conn:
            self._active_conn = conn
            try:
                yield self
            finally:
                self._active_conn = None

    def _init_db(self) -> None:
        with self._connect(write=True) as conn:
            existing_tables = {
                str(row["name"])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
            self._check_existing_tables(existing_tables)
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS w5_s2_evidence_bundles (
                    idempotency_key TEXT PRIMARY KEY,
                    bundle_id TEXT NOT NULL UNIQUE,
                    project_id TEXT NOT NULL,
                    hypothesis_id TEXT NOT NULL,
                    bundle_digest TEXT NOT NULL,
                    semantic_digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL CHECK(json_valid(payload_json))
                )
                """
            )

    def put_evidence_bundle(
        self,
        *,
        idempotency_key: str,
        bundle: Mapping[str, Any],
        bundle_digest: str,
        semantic_digest: str | None = None,
        match_semantic_on_replay: bool = False,
    ) -> tuple[dict[str, Any], str, bool]:
        payload_json = _canonical_json(bundle)
        sem_digest = semantic_digest if semantic_digest is not None else _bundle_semantic_digest(bundle)
        with self._connect(write=True) as conn:
            existing = conn.execute(
                "SELECT bundle_digest, semantic_digest, payload_json "
                "FROM w5_s2_evidence_bundles WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                if match_semantic_on_replay:
                    if str(existing["semantic_digest"]) != sem_digest:
                        raise ValueError(
                            f"idempotency_key_conflict: bundle key {idempotency_key!r} "
                            f"already bound to different semantic inputs"
                        )
                elif str(existing["bundle_digest"]) != bundle_digest:
                    raise ValueError(
                        f"idempotency_key_conflict: bundle key {idempotency_key!r} "
                        f"already bound to a different digest"
                    )
                return json.loads(str(existing["payload_json"])), str(existing["bundle_digest"]), True
            conn.execute(
                """
                INSERT INTO w5_s2_evidence_bundles(
                    idempotency_key, bundle_id, project_id, hypothesis_id,
                    bundle_digest, semantic_digest, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    idempotency_key,
                    str(bundle["bundle_id"]),
                    str(bundle["project_id"]),
                    str(bundle["hypothesis_id"]),
                    bundle_digest,
                    sem_digest,
                    payload_json,
                ),
            )
            return json.loads(payload_json), bundle_digest, False

    def count_evidence_bundles(self) -> int:
        with self._connect(write=False) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM w5_s2_evidence_bundles").fetchone()[0])


# ---------------------------------------------------------------------------
# EvidenceRouter (W5-S2-A)
# ---------------------------------------------------------------------------


class EvidenceRouter:
    """W5-S2-A Read-Only Evidence Router assembling validated EvidenceBundle v1 proposals.

    Enforces fail-closed:
    - S2-01: Validated ResearchTask v1 + HypothesisSet v1 bound to the same task/project.
    - S2-02: Project isolation across task, hypothesis set, router allowlist, and every source.
    - S2-03: Valid 64-hex content_sha256 & artifact_sha256 (plus optional byte verification).
    - S2-04: Freshness window and future-skew checks against assembled_at.
    - S2-05: Strict versioned license policy registry (license-policy:v1); null/unknown/denied/conflicting rejected.
    - S2-06: Deterministic origin:v1 fingerprinting + mirror & byte-copy unification into independence_groups.
    - S2-07: Bidirectional referential integrity across sources, evidence_items, independence_groups, and hypothesis_id.
    - S2-08 / S2-18: Reproducible provenance_digest binding policy & normalizer versions + canonical ordering.
    - S2-13 / S2-14: Idempotent replay and fail-closed conflict rejection.
    - S2-16 / S2-17: Zero authoritative UPKB writes, zero network/shell access, zero state-machine commits.
    """

    def __init__(
        self,
        *,
        allowed_projects: frozenset[str] | None = None,
        license_registry: LicensePolicyRegistry | None = None,
        max_source_age_seconds: float = 86400.0,
        max_future_skew_seconds: float = 300.0,
        store: EphemeralW5S2Store | None = None,
        allow_wall_clock: bool = False,
        clock: Callable[[], str] = _utc_now_iso,
    ) -> None:
        self.allowed_projects = allowed_projects
        self.license_registry = license_registry or DEFAULT_LICENSE_POLICY_REGISTRY
        self.max_source_age_seconds = _validate_positive_finite(
            max_source_age_seconds, "max_source_age_seconds"
        )
        self.max_future_skew_seconds = _validate_positive_finite(
            max_future_skew_seconds, "max_future_skew_seconds", allow_zero=True
        )
        self.store = store
        self.allow_wall_clock = bool(allow_wall_clock)
        self._clock = clock

    def route_evidence(self, request: EvidenceRouteRequest) -> RoutedEvidenceResult:
        # 1. Fail-closed validation of ResearchTask v1 and HypothesisSet v1 (S2-01).
        validator = _load_w5_contract_validator()
        if not isinstance(request.research_task, Mapping) or request.research_task.get("contract") != "factory.w5.research-task":
            raise validator.W5ContractValidationError(
                "EvidenceRouter requires a valid factory.w5.research-task contract"
            )
        if not isinstance(request.hypothesis_set, Mapping) or request.hypothesis_set.get("contract") != "factory.w5.hypothesis-set":
            raise validator.W5ContractValidationError(
                "EvidenceRouter requires a valid factory.w5.hypothesis-set contract"
            )
        task_digest = validator.require_valid_w5_contract(request.research_task)
        hyp_set_digest = validator.require_valid_w5_contract(request.hypothesis_set)

        if isinstance(request.seed, bool) or not isinstance(request.seed, int):
            raise ValueError("seed must be an integer")

        task_id = str(request.research_task["task_id"])
        project_id = str(request.research_task["project_id"])
        task_allowed_projects = frozenset(str(p) for p in request.research_task["scope"]["allowed_projects"])

        if str(request.hypothesis_set["research_task_id"]) != task_id:
            raise ValueError(
                f"contract_binding_mismatch: hypothesis_set.research_task_id "
                f"{request.hypothesis_set['research_task_id']!r} != research_task.task_id {task_id!r}"
            )
        if str(request.hypothesis_set["project_id"]) != project_id:
            raise PermissionError(
                f"access_denied: hypothesis_set.project_id {request.hypothesis_set['project_id']!r} "
                f"does not match research_task.project_id {project_id!r}"
            )
        if self.allowed_projects is not None and project_id not in self.allowed_projects:
            raise PermissionError(
                f"access_denied: project_id {project_id!r} is outside EvidenceRouter allowed_projects"
            )

        # Target hypothesis MUST exist in HypothesisSet (S2-07).
        valid_hypothesis_ids = {str(h["hypothesis_id"]) for h in request.hypothesis_set["hypotheses"]}
        target_hyp_id = request.target_hypothesis_id.strip() if isinstance(request.target_hypothesis_id, str) else ""
        if not target_hyp_id or target_hyp_id not in valid_hypothesis_ids:
            raise ValueError(
                f"unknown_target_hypothesis: target_hypothesis_id {request.target_hypothesis_id!r} "
                f"is not in HypothesisSet"
            )

        # 2. Explicit deterministic time policy for assembled_at (S2-04, S2-08, S2-18).
        if request.assembled_at is None:
            if not self.allow_wall_clock:
                raise ValueError(
                    "deterministic_timestamp_required: request.assembled_at is required in deterministic mode "
                    "(pass explicit RFC3339 UTC assembled_at or set allow_wall_clock=True)"
                )
            assembled_at = self._clock()
            match_semantic_on_replay = True
        else:
            assembled_at = request.assembled_at
            match_semantic_on_replay = False
        assembled_dt = _parse_iso_utc(assembled_at, "assembled_at")

        if not request.sources:
            raise ValueError("sources must be non-empty")
        if not request.evidence_items:
            raise ValueError("evidence_items must be non-empty")

        # 3. Validate each SourceCandidate fail-closed: project, integrity, freshness, license, origin (S2-02..S2-06).
        seen_source_ids: set[str] = set()
        validated_sources: list[dict[str, Any]] = []
        content_sha_to_known_fp: dict[str, str] = {}
        provisional_records: list[tuple[SourceCandidate, str, str, str, bool]] = []

        for idx, cand in enumerate(request.sources):
            if not isinstance(cand, SourceCandidate):
                raise ValueError(f"sources[{idx}] must be a SourceCandidate")
            sid = cand.source_id.strip() if isinstance(cand.source_id, str) else ""
            if not sid:
                raise ValueError(f"sources[{idx}].source_id must be non-empty")
            if sid in seen_source_ids:
                raise ValueError(f"duplicate source_id: {sid!r}")
            seen_source_ids.add(sid)

            # S2-02: Project isolation for every source.
            src_proj = cand.project_id.strip() if isinstance(cand.project_id, str) else ""
            if not src_proj or src_proj != project_id or src_proj not in task_allowed_projects:
                raise PermissionError(
                    f"access_denied: source {sid!r} belongs to project {cand.project_id!r}, "
                    f"expected {project_id!r}"
                )
            if self.allowed_projects is not None and src_proj not in self.allowed_projects:
                raise PermissionError(
                    f"access_denied: source {sid!r} project {src_proj!r} outside EvidenceRouter allowed_projects"
                )

            if cand.source_type not in _VALID_SOURCE_TYPES:
                raise ValueError(f"sources[{idx}].source_type unsupported: {cand.source_type!r}")
            uri = cand.canonical_uri.strip() if isinstance(cand.canonical_uri, str) else ""
            if not uri:
                raise ValueError(f"sources[{idx}].canonical_uri must be non-empty")

            # S2-03: Source content SHA-256 integrity (plus optional raw bytes verification).
            content_sha = validate_sha256_hex(cand.content_sha256, label=f"sources[{idx}].content_sha256")
            if cand.raw_content_bytes is not None:
                if not isinstance(cand.raw_content_bytes, (bytes, bytearray)):
                    raise ValueError(f"sources[{idx}].raw_content_bytes must be bytes")
                actual_sha = hashlib.sha256(cand.raw_content_bytes).hexdigest()
                if actual_sha != content_sha:
                    raise ValueError(
                        f"content_sha256_mismatch: source {sid!r} declared {content_sha} "
                        f"but raw_content_bytes hashed to {actual_sha}"
                    )

            # S2-04: Freshness & future-skew enforcement against assembled_at.
            observed_dt = _parse_iso_utc(cand.observed_at, f"sources[{idx}].observed_at")
            skew_s = (observed_dt - assembled_dt).total_seconds()
            if skew_s > self.max_future_skew_seconds:
                raise ValueError(
                    f"future_source_timestamp: source {sid!r} observed_at is {skew_s:.1f}s "
                    f"ahead of assembled_at (max skew {self.max_future_skew_seconds}s)"
                )
            effective_max_age = self.max_source_age_seconds
            if cand.freshness_max_age_seconds is not None:
                cand_max_age = _validate_positive_finite(
                    cand.freshness_max_age_seconds, f"sources[{idx}].freshness_max_age_seconds"
                )
                effective_max_age = min(effective_max_age, cand_max_age)
            age_s = (assembled_dt - observed_dt).total_seconds()
            if age_s > effective_max_age:
                raise ValueError(
                    f"stale_source: source {sid!r} age {age_s:.1f}s exceeds freshness limit {effective_max_age}s"
                )

            # S2-05: Strict fail-closed license admissibility check.
            # Reject empty/malformed required_uses AND always require baseline "research_analysis".
            try:
                candidate_uses = _freeze_str_tuple(cand.required_uses, "required_uses", allow_empty=False)
            except ValueError as exc:
                raise PermissionError(
                    f"license_policy_rejected: source {sid!r} has invalid or empty required_uses: {exc}"
                ) from exc
            effective_uses = tuple(dict.fromkeys(("research_analysis", *candidate_uses)))
            self.license_registry.check_admissible(
                license_id=cand.license_id,
                source_id=sid,
                document_license_id=cand.document_license_id,
                required_uses=effective_uses,
            )

            # S2-06: Deterministic origin:v1 fingerprint.
            fp, is_fallback = compute_origin_fingerprint(
                cand.origin,
                canonical_uri=uri,
                content_sha256=content_sha,
            )
            if not is_fallback:
                prev_fp = content_sha_to_known_fp.get(content_sha)
                if prev_fp is not None and prev_fp != fp:
                    raise ValueError(
                        f"conflicting_origin_for_identical_content: source {sid!r} shares content_sha256 "
                        f"{content_sha} with a conflicting upstream origin fingerprint"
                    )
                content_sha_to_known_fp[content_sha] = fp
            provisional_records.append((cand, sid, uri, content_sha, is_fallback))

        # 4. S2-06 unification: collapse unknown-origin byte-identical copies into known origin group,
        #    and build canonical sorted sources & independence_groups.
        fp_to_source_ids: dict[str, list[str]] = {}
        source_fp_map: dict[str, str] = {}
        for cand, sid, uri, content_sha, is_fallback in provisional_records:
            if is_fallback and content_sha in content_sha_to_known_fp:
                final_fp = content_sha_to_known_fp[content_sha]
            else:
                final_fp, _ = compute_origin_fingerprint(
                    cand.origin,
                    canonical_uri=uri,
                    content_sha256=content_sha,
                )
            source_fp_map[sid] = final_fp
            fp_to_source_ids.setdefault(final_fp, []).append(sid)

        fp_to_group_id: dict[str, str] = {}
        independence_groups: list[dict[str, Any]] = []
        for fp in sorted(fp_to_source_ids.keys()):
            fp_hash = fp.split(":")[-1]
            gid = f"IGRP-{fp_hash[:12].upper()}"
            if gid in fp_to_group_id.values():
                # Extremely unlikely 48-bit prefix collision guard: expand deterministically.
                gid = f"IGRP-{fp_hash[:24].upper()}"
            fp_to_group_id[fp] = gid
            independence_groups.append(
                {
                    "group_id": gid,
                    "origin_fingerprint": fp,
                    "source_ids": sorted(fp_to_source_ids[fp]),
                }
            )
        independence_groups.sort(key=lambda g: g["group_id"])

        for cand, sid, uri, content_sha, _ in sorted(provisional_records, key=lambda r: r[1]):
            fp = source_fp_map[sid]
            src_obj: dict[str, Any] = {
                "source_id": sid,
                "source_type": cand.source_type,
                "canonical_uri": uri,
                "observed_at": cand.observed_at.strip(),
                "content_sha256": content_sha,
                "independence_group_id": fp_to_group_id[fp],
                "license_id": cand.license_id,
            }
            if cand.freshness_max_age_seconds is not None:
                src_obj["freshness_max_age_seconds"] = float(cand.freshness_max_age_seconds)
            validated_sources.append(src_obj)

        # 5. Validate EvidenceItemCandidates & referential integrity (S2-03, S2-07).
        seen_evidence_ids: set[str] = set()
        validated_items: list[dict[str, Any]] = []
        for idx, item in enumerate(request.evidence_items):
            if not isinstance(item, EvidenceItemCandidate):
                raise ValueError(f"evidence_items[{idx}] must be an EvidenceItemCandidate")
            eid = item.evidence_id.strip() if isinstance(item.evidence_id, str) else ""
            if not eid:
                raise ValueError(f"evidence_items[{idx}].evidence_id must be non-empty")
            if eid in seen_evidence_ids:
                raise ValueError(f"duplicate evidence_id: {eid!r}")
            seen_evidence_ids.add(eid)

            sid = item.source_id.strip() if isinstance(item.source_id, str) else ""
            if sid not in seen_source_ids:
                raise ValueError(
                    f"dangling_source_reference: evidence_item {eid!r} references unknown source_id {item.source_id!r}"
                )
            if item.hypothesis_id is not None and item.hypothesis_id.strip() != target_hyp_id:
                raise ValueError(
                    f"hypothesis_reference_mismatch: evidence_item {eid!r} targets {item.hypothesis_id!r}, "
                    f"expected {target_hyp_id!r}"
                )
            if item.evidence_role not in _VALID_EVIDENCE_ROLES:
                raise ValueError(f"evidence_items[{idx}].evidence_role unsupported: {item.evidence_role!r}")
            if not isinstance(item.excerpt, str):
                raise ValueError(f"evidence_items[{idx}].excerpt must be a string")
            locator = item.locator.strip() if isinstance(item.locator, str) else ""
            if not locator:
                raise ValueError(f"evidence_items[{idx}].locator must be non-empty")
            art_sha = validate_sha256_hex(item.artifact_sha256, label=f"evidence_items[{idx}].artifact_sha256")
            if item.raw_artifact_bytes is not None:
                if not isinstance(item.raw_artifact_bytes, (bytes, bytearray)):
                    raise ValueError(f"evidence_items[{idx}].raw_artifact_bytes must be bytes")
                actual_art_sha = hashlib.sha256(item.raw_artifact_bytes).hexdigest()
                if actual_art_sha != art_sha:
                    raise ValueError(
                        f"artifact_sha256_mismatch: evidence_item {eid!r} declared {art_sha} "
                        f"but raw_artifact_bytes hashed to {actual_art_sha}"
                    )
            validated_items.append(
                {
                    "evidence_id": eid,
                    "source_id": sid,
                    "evidence_role": item.evidence_role,
                    "excerpt": item.excerpt,
                    "locator": locator,
                    "artifact_sha256": art_sha,
                }
            )
        validated_items.sort(key=lambda e: e["evidence_id"])

        # 6. Compute reproducible provenance_digest binding policy & normalizer versions (S2-05, S2-06, S2-08, S2-18).
        provenance_material = {
            "research_task_digest": task_digest,
            "hypothesis_set_digest": hyp_set_digest,
            "project_id": project_id,
            "hypothesis_id": target_hyp_id,
            "seed": request.seed,
            "license_policy_version": self.license_registry.policy_version,
            "license_policy_digest": self.license_registry.policy_digest,
            "origin_normalizer_version": ORIGIN_NORMALIZER_VERSION,
            "sources": validated_sources,
            "evidence_items": validated_items,
            "independence_groups": independence_groups,
        }
        provenance_digest = _sha256_canonical(provenance_material)
        bundle_id = f"EVB-{provenance_digest[:12].upper()}"

        bundle_doc: dict[str, Any] = {
            "contract": "factory.w5.evidence-bundle",
            "contract_version": 1,
            "bundle_id": bundle_id,
            "project_id": project_id,
            "hypothesis_id": target_hyp_id,
            "sources": validated_sources,
            "evidence_items": validated_items,
            "independence_groups": independence_groups,
            "provenance_digest": provenance_digest,
            "assembled_at": assembled_at,
        }

        # 7. Fail-closed verification of structural independence invariants + frozen W5-S0 contract (S2-06, S2-07).
        fps = [g["origin_fingerprint"] for g in independence_groups]
        if len(fps) != len(set(fps)):
            raise ValueError("independence_invariant_violation: duplicate origin_fingerprint split across groups")
        bundle_digest = validator.require_valid_w5_contract(bundle_doc)
        semantic_digest = _bundle_semantic_digest(bundle_doc)

        # 8. Idempotent ephemeral persistence (S2-13, S2-14).
        idem_key = (
            validate_sha256_hex(request.idempotency_key, label="idempotency_key")
            if request.idempotency_key is not None
            else _sha256_canonical(
                {
                    "transition": "EVIDENCE_READY",
                    "research_task_id": task_id,
                    "hypothesis_id": target_hyp_id,
                    "provenance_digest": provenance_digest,
                }
            )
        )
        replayed = False
        if self.store is not None:
            bundle_doc, bundle_digest, replayed = self.store.put_evidence_bundle(
                idempotency_key=idem_key,
                bundle=bundle_doc,
                bundle_digest=bundle_digest,
                semantic_digest=semantic_digest,
                match_semantic_on_replay=match_semantic_on_replay,
            )
            provenance_digest = str(bundle_doc["provenance_digest"])

        return RoutedEvidenceResult(
            bundle=bundle_doc,
            bundle_digest=bundle_digest,
            provenance_digest=provenance_digest,
            proposed_state="EVIDENCE_READY",
            state_committed=False,
            replayed=replayed,
        )
