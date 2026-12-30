"""W6-B: Evidence Memory Index, Context-Aware Experience Retriever & Non-Destructive Contradiction Engine.

Implements Stage B (PR 3 of 5) of `docs/W6_0_COGNITIVE_EXPERIENCE_AND_LEARNING_CORE_SPEC_2026-12-30.md`
under explicit architectural & cryptographic guarantees aligned with frozen `W6-A` (`w6_episode_graph.py`):

1. **Two-Store Architectural Refinement (Honest Disclosure vs. W6-0 Section 3.1):**
   - Preserves 100% freeze on `W6-A` (`w6_episode_graph.py` and its 3 schemas) by introducing a dedicated,
     isolated, non-authoritative SQLite WAL store `W6MemoryStore` bridged to `W6ExperienceStore` via an
     append-only outbox (`w6_graph_sync_outbox_log`) and idempotent atomic CAS delivery.
   - Explicitly discloses: there is NO single atomic cross-DB SQLite transaction across two separate DB files,
     and `full_store_rollback_protected = False`, `external_anti_rollback = False`, `trust_tier = "ci_same_host_supervisor"`.
2. **Strictly Append-Only `W6MemoryStore` (5 Tables, 10 Triggers, ZERO `UPDATE`/`DELETE`):**
   - `w6_memory_events`: single append-only SHA-256 hash-chain event log.
   - `w6_indexed_episodes`: immutable indexed verified episodes.
   - `w6_contradiction_detections`: immutable initial contradiction detections.
   - `w6_contradiction_resolutions`: immutable resolution records (1 per contradiction, preserving detections intact).
   - `w6_graph_sync_outbox_log`: immutable outbox command & delivery events (`ENQUEUED`, `DELIVERED`, `SKIPPED_SUPERSEDED_STATE`).
   - Protected by cross-platform TOCTOU/symlink/NTFS-junction guards, `BEGIN IMMEDIATE` `sqlite_master` rejection of
     authoritative UPKB (`0001–0006`) with ZERO bytes modified, 10 SQLite `BEFORE UPDATE`/`BEFORE DELETE` triggers,
     and full column-by-column event-replay verification in `verify_integrity()`.
3. **Cryptographic Re-Verification in `EvidenceMemoryIndex` (`W6-07`, `W6-08`):**
   - Ingestion verifies `W6ExperienceStore.verify_integrity()`, `verify_cognitive_episode()`, `verify_outcome_provenance()`,
     W5 `ExecutionTelemetryEnvelope v2` (`contract_version == 2`, pinned `attestor` Ed25519), `ExecutionReceipt v1`,
     `VerificationDecisionEnvelope v1` & `VerificationAttestation v1` (pinned `verifier` Ed25519), the exact
     `experiment_metrics_output.json -> artifact_manifests -> jcs_sha256(sorted(artifact_manifests)) == output_digest`
     chain, and (when full Handler v2 artifact bytes are provided) `verify_handler_v2_evidence_diagnostics()` from
     `scientific_center/w5_handler_v2.py` strictly AFTER independent W5 telemetry v2 signature verification.
   - Signs each indexed record with pinned `experience_synthesizer` (`W6TrustBundle`, `DOMAIN_W6_INDEXED_EPISODE_V1`),
     embedding the verifiable original W6 & W5 signed objects + raw `experiment_metrics_output.json` text.
   - Every read re-verifies `W6MemoryStore._verify_integrity_on_conn()`, `experience_synthesizer` signature,
     `CognitiveEpisode` & `outcome_provenance` signatures, W5 telemetry/decision/attestation Ed25519 signatures,
     and the exact `metrics_bytes -> artifact_manifests -> output_digest` chain.
   - Segregates `verified_execution_evidence`, `negative_experience` (`CLOSED_REFUTED` / `CLOSED_ABSTAINED`),
     and `operational_failure_record` (`CLOSED_OPERATIONAL_FAILURE`).
4. **Context-Aware `ExperienceRetriever` (`W6-09`, `W6-10`, `W6-I06`):**
   - Project-isolated (`W6-I01`), strictly separates `EXACT_CONTEXT_MATCH` (identical domains/tool/version/feature schema
     + compatible constraints: `query.constraints <= episode.constraints`, `equivalence_claim=True`, `context_deltas=[]`)
     from `PARTIAL_CONTEXT_ANALOGY` (`equivalence_claim=False`, mandatory `context_deltas` and `applicability_warnings`)
     and excluded `INCOMPATIBLE_CONTEXT` (`excluded_incompatible_count`), surfacing unresolved `HIGH` contradictions.
5. **Non-Destructive `ContradictionEngine` & Atomic CAS Graph Sync (`W6-11`, `W6-12`):**
   - Detects all 4 conflict kinds (`POLARITY_REVERSAL`, `DIRECT_NUMERIC_CONFLICT`, `DOMAIN_BOUNDARY_CONFLICT`,
     `TEMPORAL_DRIFT_CONFLICT`), excludes `CLOSED_OPERATIONAL_FAILURE`, abstains on insufficient data, and deduplicates
     atomically inside `BEGIN IMMEDIATE`.
   - Delivers `MARK_HYPOTHESIS_CONTESTED` and `RESTORE_HYPOTHESIS_STATUS` to `W6ExperienceStore` using
     **true atomic CAS inside `W6ExperienceStore.run_atomic_event_tx()`** (verifying store integrity, requiring
     pre-existing node, preserving `pre_contested_status`, restoring ONLY after the last `HIGH` contradiction resolves,
     and never clobbering `SUPERSEDED`/`REFUTED` -> `SKIPPED_SUPERSEDED_STATE`).
   - `resolve_contradiction()` enforces FULL `verify_preregistration_before_execution()` + FULL
     `verify_execution_receipt_dag()` + `verify_outcome_provenance()` + `EXACT_CONTEXT_MATCH` for
     `RESOLVED_BY_DISCRIMINATING_EXPERIMENT`, and strict domain/holdout/leakage checks for `SCOPED_TO_DISTINCT_DOMAINS`.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import ctypes
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import sys
import threading
from types import MappingProxyType
from typing import Any, Callable, Mapping

from .ed25519_pure import public_key_from_seed as _ed25519_public_key_from_seed
from .w5_execution_auth import (
    AUTH_DOMAIN_TAG,
    TELEMETRY_DOMAIN_TAG,
    _canonical_json_legacy,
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
from .w5_handler_v2 import verify_handler_v2_evidence_diagnostics
from .w5_independent_critic import (
    DOMAIN_CRITIC_REVIEW_ENVELOPE_V1,
    _ED25519_SIG_LOWER_RE,
    _SHA256_LOWER_RE,
    _VALID_TRUST_TIERS,
    _unfreeze_for_json,
    _utc_now_iso,
    derive_key_id,
    validate_canonical_agent_id,
)
from .w5_knowledge_proposal import W5S5TrustBundle
from .w5_verification_gate import (
    DOMAIN_VERIFICATION_ATTESTATION_V1,
    DOMAIN_VERIFICATION_DECISION_ENVELOPE_V1,
    VerificationGatePolicy,
    _DECISION_ENVELOPE_KEYS,
    _RECOMMENDATION_TO_EPISTEMIC,
    _VALID_DECISION_KINDS,
    _VALID_DECISION_VERDICTS,
    _VALID_EPISTEMIC_OUTCOMES,
    _VALID_PROPOSED_TRANSITIONS,
    _capture_file_identity,
    _linux_snapshot_regular_fds,
    _posix_create_or_verify_regular_file,
    _verify_attestation_at,
    _verify_parent_chain_no_symlinks,
    _verify_sqlite_sidecars_no_symlinks,
    _win_create_or_verify_regular_file,
    _win_open_non_delete_share_handle,
    compute_verification_evidence_digest,
    compute_verification_subject_digest,
)
from .w6_episode_graph import (
    GENESIS_EVENT_HASH,
    VALID_W6_DOMAINS,
    W6ExperienceStore,
    W6TrustBundle,
    _AtomicEventPlan,
    _validate_node_id,
    _validate_w6_id,
    verify_cognitive_episode,
    verify_outcome_provenance,
    verify_preregistration_before_execution,
)
from .world_intelligence import _reject_upkb_sql_core_connection

_IS_WINDOWS = sys.platform == "win32"
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True) if _IS_WINDOWS else None
_LINUX_FD_OPEN_LOCK = threading.RLock()


def _linux_fd_guard() -> Any:
    """Serialize in-process SQLite open/tx/close on Linux to prevent `/proc/self/fd` cross-thread sidecar races."""
    return nullcontext() if _IS_WINDOWS else _LINUX_FD_OPEN_LOCK

# ---------------------------------------------------------------------------
# Constants, Domain Separation Tags & Schema Validation
# ---------------------------------------------------------------------------

DOMAIN_W6_INDEXED_EPISODE_V1 = b"factory.w6.indexed-episode.v1"

VALID_CONTRADICTION_KINDS: frozenset[str] = frozenset(
    {
        "DIRECT_NUMERIC_CONFLICT",
        "POLARITY_REVERSAL",
        "DOMAIN_BOUNDARY_CONFLICT",
        "TEMPORAL_DRIFT_CONFLICT",
    }
)
VALID_CONTRADICTION_SEVERITIES: frozenset[str] = frozenset({"LOW", "MEDIUM", "HIGH"})
VALID_RESOLUTION_STATUSES: frozenset[str] = frozenset(
    {
        "UNRESOLVED",
        "RESOLVED_BY_DISCRIMINATING_EXPERIMENT",
        "SCOPED_TO_DISTINCT_DOMAINS",
    }
)
VALID_MATCH_TIERS: frozenset[str] = frozenset({"EXACT_CONTEXT_MATCH", "PARTIAL_CONTEXT_ANALOGY"})
VALID_OUTBOX_EVENT_KINDS: frozenset[str] = frozenset({"ENQUEUED", "DELIVERED", "SKIPPED_SUPERSEDED_STATE"})
VALID_OUTBOX_COMMAND_TYPES: frozenset[str] = frozenset({"MARK_HYPOTHESIS_CONTESTED", "RESTORE_HYPOTHESIS_STATUS"})

_W6B_SCHEMA_FILES: Mapping[str, str] = MappingProxyType(
    {
        "factory.w6.contradiction-record": "w6/contradiction_record.schema.json",
        "factory.w6.experience-retrieval-result": "w6/experience_retrieval_result.schema.json",
    }
)

_W6B_VALIDATOR_CACHE: dict[str, Any] = {}


def _repo_upkb_schema_dir() -> Path:
    env_root = os.environ.get("UPKB_SQL_CORE_ROOT", "").strip()
    if env_root:
        cand = Path(env_root).resolve() / "UPKB" / "SCHEMA"
        if cand.is_dir():
            return cand
    return Path(__file__).resolve().parents[1] / "UPKB" / "SCHEMA"


def _get_w6b_validator(schema_key: str) -> Any:
    if schema_key in _W6B_VALIDATOR_CACHE:
        return _W6B_VALIDATOR_CACHE[schema_key]
    from jsonschema import Draft202012Validator, FormatChecker

    rel = _W6B_SCHEMA_FILES.get(schema_key)
    if rel is None:
        raise ValueError(f"unknown_w6b_schema_key: {schema_key!r}")
    schema_path = _repo_upkb_schema_dir() / rel
    schema_doc = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema_doc)
    validator = Draft202012Validator(schema_doc, format_checker=FormatChecker())
    _W6B_VALIDATOR_CACHE[schema_key] = validator
    return validator


def validate_w6b_contract(document: Mapping[str, Any], *, schema_key: str | None = None) -> dict[str, Any]:
    """Validate a W6-B contract strictly against its Draft 2020-12 JSON Schema."""
    if not isinstance(document, Mapping):
        raise ValueError("w6b_contract_invalid: document must be a JSON object")
    plain = _unfreeze_for_json(document)
    json.dumps(plain, sort_keys=True, separators=(",", ":"), allow_nan=False)
    key = schema_key or str(plain.get("contract", ""))
    validator = _get_w6b_validator(key)
    errors = sorted(validator.iter_errors(plain), key=lambda e: list(e.path))
    if errors:
        first = errors[0]
        loc = ".".join(str(p) for p in first.path) or "<root>"
        raise ValueError(f"w6b_contract_schema_invalid ({key} at {loc}): {first.message}")
    return plain


def _pubkey_hex_from_seed_hex(seed_hex: str) -> str:
    seed_norm = _validate_lower_hex(seed_hex, _SHA256_LOWER_RE, "private_key_seed_hex")
    return _ed25519_public_key_from_seed(bytes.fromhex(seed_norm)).hex()


def _sign_obj(domain: bytes, unsigned_obj: Mapping[str, Any], seed_hex: str) -> str:
    return _ed25519_sign_payload(seed_hex, _domain_signing_bytes(domain, unsigned_obj))


def _verify_obj(domain: bytes, unsigned_obj: Mapping[str, Any], sig_hex: str, pub_hex: str) -> bool:
    return _ed25519_verify_payload(pub_hex, _domain_signing_bytes(domain, unsigned_obj), sig_hex)


# ---------------------------------------------------------------------------
# 1. Strictly Append-Only W6MemoryStore (5 Tables, 10 Triggers, ZERO UPDATE)
# ---------------------------------------------------------------------------

_W6M_EXPECTED_TABLES: frozenset[str] = frozenset(
    {
        "w6_memory_events",
        "w6_indexed_episodes",
        "w6_contradiction_detections",
        "w6_contradiction_resolutions",
        "w6_graph_sync_outbox_log",
    }
)

_W6M_EXPECTED_TRIGGERS: frozenset[str] = frozenset(
    {
        "w6_memory_events_no_update",
        "w6_memory_events_no_delete",
        "w6_indexed_episodes_no_update",
        "w6_indexed_episodes_no_delete",
        "w6_contradiction_detections_no_update",
        "w6_contradiction_detections_no_delete",
        "w6_contradiction_resolutions_no_update",
        "w6_contradiction_resolutions_no_delete",
        "w6_graph_sync_outbox_log_no_update",
        "w6_graph_sync_outbox_log_no_delete",
    }
)

_W6M_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS w6_memory_events (
    sequence_no INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    project_id TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    transition_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    actor_id TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    previous_hash TEXT NOT NULL,
    event_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS w6_indexed_episodes (
    episode_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    target_hypothesis_id TEXT NOT NULL,
    epistemic_class TEXT NOT NULL,
    outcome_status TEXT NOT NULL,
    failure_category TEXT,
    episode_digest TEXT NOT NULL,
    indexed_record_digest TEXT NOT NULL,
    indexed_record_json TEXT NOT NULL,
    indexed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS w6_contradiction_detections (
    contradiction_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    target_hypothesis_id TEXT NOT NULL,
    contradiction_kind TEXT NOT NULL,
    severity TEXT NOT NULL,
    dedup_key TEXT NOT NULL UNIQUE,
    episode_a_id TEXT NOT NULL,
    episode_a_digest TEXT NOT NULL,
    episode_b_id TEXT NOT NULL,
    episode_b_digest TEXT NOT NULL,
    initial_contradiction_digest TEXT NOT NULL,
    detection_json TEXT NOT NULL,
    detected_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS w6_contradiction_resolutions (
    contradiction_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    resolution_status TEXT NOT NULL,
    resolution_evidence_episode_id TEXT NOT NULL,
    resolution_evidence_episode_digest TEXT NOT NULL,
    resolution_rationale TEXT NOT NULL,
    resolved_at TEXT NOT NULL,
    resolved_contradiction_digest TEXT NOT NULL,
    resolved_contradiction_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS w6_graph_sync_outbox_log (
    outbox_event_id TEXT PRIMARY KEY,
    command_id TEXT NOT NULL,
    event_kind TEXT NOT NULL,
    command_type TEXT NOT NULL,
    project_id TEXT NOT NULL,
    target_node_id TEXT NOT NULL,
    contradiction_id TEXT NOT NULL,
    pre_contested_status TEXT NOT NULL,
    target_status TEXT NOT NULL,
    note TEXT NOT NULL,
    occurred_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_w6m_idx_proj_hyp ON w6_indexed_episodes(project_id, target_hypothesis_id);
CREATE INDEX IF NOT EXISTS idx_w6m_det_proj_hyp ON w6_contradiction_detections(project_id, target_hypothesis_id, severity);
CREATE INDEX IF NOT EXISTS idx_w6m_outbox_cmd ON w6_graph_sync_outbox_log(project_id, command_id, event_kind);
CREATE INDEX IF NOT EXISTS idx_w6m_events_proj_seq ON w6_memory_events(project_id, sequence_no);

CREATE TRIGGER IF NOT EXISTS w6_memory_events_no_update
BEFORE UPDATE ON w6_memory_events BEGIN
    SELECT RAISE(ABORT, 'w6_memory_events is append-only');
END;

CREATE TRIGGER IF NOT EXISTS w6_memory_events_no_delete
BEFORE DELETE ON w6_memory_events BEGIN
    SELECT RAISE(ABORT, 'w6_memory_events cannot be deleted');
END;

CREATE TRIGGER IF NOT EXISTS w6_indexed_episodes_no_update
BEFORE UPDATE ON w6_indexed_episodes BEGIN
    SELECT RAISE(ABORT, 'w6_indexed_episodes is append-only');
END;

CREATE TRIGGER IF NOT EXISTS w6_indexed_episodes_no_delete
BEFORE DELETE ON w6_indexed_episodes BEGIN
    SELECT RAISE(ABORT, 'w6_indexed_episodes cannot be deleted');
END;

CREATE TRIGGER IF NOT EXISTS w6_contradiction_detections_no_update
BEFORE UPDATE ON w6_contradiction_detections BEGIN
    SELECT RAISE(ABORT, 'w6_contradiction_detections is append-only');
END;

CREATE TRIGGER IF NOT EXISTS w6_contradiction_detections_no_delete
BEFORE DELETE ON w6_contradiction_detections BEGIN
    SELECT RAISE(ABORT, 'w6_contradiction_detections cannot be deleted');
END;

CREATE TRIGGER IF NOT EXISTS w6_contradiction_resolutions_no_update
BEFORE UPDATE ON w6_contradiction_resolutions BEGIN
    SELECT RAISE(ABORT, 'w6_contradiction_resolutions is append-only');
END;

CREATE TRIGGER IF NOT EXISTS w6_contradiction_resolutions_no_delete
BEFORE DELETE ON w6_contradiction_resolutions BEGIN
    SELECT RAISE(ABORT, 'w6_contradiction_resolutions cannot be deleted');
END;

CREATE TRIGGER IF NOT EXISTS w6_graph_sync_outbox_log_no_update
BEFORE UPDATE ON w6_graph_sync_outbox_log BEGIN
    SELECT RAISE(ABORT, 'w6_graph_sync_outbox_log is append-only');
END;

CREATE TRIGGER IF NOT EXISTS w6_graph_sync_outbox_log_no_delete
BEFORE DELETE ON w6_graph_sync_outbox_log BEGIN
    SELECT RAISE(ABORT, 'w6_graph_sync_outbox_log cannot be deleted');
END;
"""


@dataclass(frozen=True)
class _AtomicMemoryPlan:
    """Internal transactional write plan for `W6MemoryStore.run_atomic_memory_tx()`."""

    event_id: str
    project_id: str
    entity_id: str
    transition_id: str
    idempotency_key: str
    actor_id: str
    actor_role: str
    occurred_at: str
    payload: Mapping[str, Any]
    apply_fn: Callable[[sqlite3.Connection], Any]
    result: Any


@dataclass(frozen=True)
class W6MemoryIntegrityReport:
    """Honest local integrity report for `W6MemoryStore` (explicitly declares external_anti_rollback=False)."""

    ok: bool
    project_id: str | None
    events_verified: int
    indexed_episodes_verified: int
    contradiction_detections_verified: int
    contradiction_resolutions_verified: int
    outbox_events_verified: int
    chain_tip_hash: str
    full_store_rollback_protected: bool = False
    external_anti_rollback: bool = False
    trust_tier: str = "ci_same_host_supervisor"


def _compute_memory_event_hash(
    *,
    event_id: str,
    project_id: str,
    entity_id: str,
    transition_id: str,
    idempotency_key: str,
    actor_id: str,
    actor_role: str,
    occurred_at: str,
    payload_json: str,
    previous_hash: str,
) -> str:
    body = {
        "contract": "factory.w6.memory-event-record",
        "contract_version": 1,
        "event_id": event_id,
        "project_id": project_id,
        "entity_id": entity_id,
        "transition_id": transition_id,
        "idempotency_key": idempotency_key,
        "actor_id": actor_id,
        "actor_role": actor_role,
        "occurred_at": occurred_at,
        "payload_sha256": hashlib.sha256(payload_json.encode("utf-8")).hexdigest(),
        "previous_hash": previous_hash,
    }
    return jcs_sha256(body)


class W6MemoryStore:
    """Isolated, strictly append-only non-authoritative SQLite WAL store for W6-B (5 tables, 10 triggers)."""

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
        with _LINUX_FD_OPEN_LOCK:
            try:
                if _IS_WINDOWS:
                    win_pin_handle, pre_id = _win_open_non_delete_share_handle(self._db_path)
                    if pre_id != self._file_identity:
                        raise PermissionError("toctou_file_identity_changed: W6MemoryStore DB identity changed")
                else:
                    pre_id = _capture_file_identity(self._db_path, open_check=True)
                    if pre_id != self._file_identity:
                        raise PermissionError("toctou_file_identity_changed: W6MemoryStore DB identity changed")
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
                        post_all_fds = _linux_snapshot_regular_fds()
                        post_fds = post_all_fds - linux_pre_fds
                        opened_ids = {(dev, ino) for _, dev, ino in post_fds}
                        all_open_ids = {(dev, ino) for _, dev, ino in post_all_fds}
                        target_id = (int(self._file_identity[0]), int(self._file_identity[1]))
                        if target_id not in all_open_ids:
                            raise PermissionError("toctou_opened_fd_identity_mismatch: W6MemoryStore FD mismatch")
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

    @contextmanager
    def _verified_connection(self) -> Any:
        """Open and close a verified SQLite connection under `_linux_fd_guard()` (no cross-thread `-wal`/`-shm` FD races)."""
        with _linux_fd_guard():
            conn = self._connect_verified()
            try:
                yield conn
            finally:
                conn.close()

    def _initialize_and_verify_schema(self) -> None:
        with self._verified_connection() as conn:
            # Inspect sqlite_master inside BEGIN IMMEDIATE BEFORE WAL or ANY DDL -> ZERO bytes written on reject!
            conn.execute("BEGIN IMMEDIATE")
            is_empty = False
            try:
                try:
                    _reject_upkb_sql_core_connection(conn, runtime_name="W6MemoryStore")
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
                    if tables != _W6M_EXPECTED_TABLES:
                        raise PermissionError(
                            f"w6_memory_store_foreign_or_tampered_schema: tables={sorted(tables)!r} != expected={sorted(_W6M_EXPECTED_TABLES)!r}"
                        )
                    if not _W6M_EXPECTED_TRIGGERS.issubset(triggers):
                        raise PermissionError(
                            f"w6_memory_store_missing_append_only_triggers: missing={sorted(_W6M_EXPECTED_TRIGGERS - triggers)!r}"
                        )
            except Exception:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")

            if is_empty:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA foreign_keys = ON")
                conn.executescript(_W6M_SCHEMA_SQL)
            else:
                conn.execute("PRAGMA foreign_keys = ON")

    def run_atomic_memory_tx(
        self,
        prepare_fn: Callable[[sqlite3.Connection], _AtomicMemoryPlan | tuple[None, Any]],
    ) -> tuple[bool, str | None, Any]:
        """Execute read-validate-append atomically inside a single `BEGIN IMMEDIATE` transaction."""
        with self._verified_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                planned = prepare_fn(conn)
                if isinstance(planned, tuple) and len(planned) == 2 and planned[0] is None:
                    conn.execute("COMMIT")
                    return False, None, planned[1]
                if not isinstance(planned, _AtomicMemoryPlan):
                    raise TypeError("prepare_fn must return _AtomicMemoryPlan or (None, result)")

                payload_json = json.dumps(
                    _unfreeze_for_json(planned.payload),
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                existing = conn.execute(
                    "SELECT payload_json, event_hash FROM w6_memory_events WHERE idempotency_key = ?",
                    (planned.idempotency_key,),
                ).fetchone()
                if existing is not None:
                    if existing[0] != payload_json:
                        raise PermissionError(
                            f"w6_memory_idempotency_conflict: key {planned.idempotency_key!r} reused with conflicting payload"
                        )
                    conn.execute("ROLLBACK")
                    return True, str(existing[1]), planned.result

                last_row = conn.execute(
                    "SELECT event_hash FROM w6_memory_events ORDER BY sequence_no DESC LIMIT 1"
                ).fetchone()
                prev_hash = str(last_row[0]) if last_row is not None else GENESIS_EVENT_HASH
                ev_hash = _compute_memory_event_hash(
                    event_id=planned.event_id,
                    project_id=planned.project_id,
                    entity_id=planned.entity_id,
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
                    INSERT INTO w6_memory_events (
                        event_id, project_id, entity_id, transition_id, idempotency_key,
                        actor_id, actor_role, occurred_at, payload_json, previous_hash, event_hash
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        planned.event_id,
                        planned.project_id,
                        planned.entity_id,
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

    def _verify_integrity_on_conn(
        self, conn: sqlite3.Connection, *, project_id: str | None = None
    ) -> W6MemoryIntegrityReport:
        """Verify all 10 append-only triggers, hash-chain, and ALL 4 domain tables against `w6_memory_events` replay."""
        triggers = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall()
        }
        if not _W6M_EXPECTED_TRIGGERS.issubset(triggers):
            raise PermissionError(
                f"w6_memory_integrity_tamper_detected: append-only triggers dropped: "
                f"{sorted(_W6M_EXPECTED_TRIGGERS - triggers)!r}"
            )

        ev_rows = conn.execute(
            """
            SELECT sequence_no, event_id, project_id, entity_id, transition_id, idempotency_key,
                   actor_id, actor_role, occurred_at, payload_json, previous_hash, event_hash
            FROM w6_memory_events
            ORDER BY sequence_no ASC
            """
        ).fetchall()

        expected_prev = GENESIS_EVENT_HASH
        replayed_indexed: dict[str, tuple[str, str, str, str, str | None, str, str, str, str]] = {}
        replayed_detections: dict[str, tuple[str, str, str, str, str, str, str, str, str, str, str, str]] = {}
        replayed_resolutions: dict[str, tuple[str, str, str, str, str, str, str, str]] = {}
        replayed_outbox: dict[str, tuple[str, str, str, str, str, str, str, str, str, str]] = {}

        for r in ev_rows:
            seq, eid, proj, ent_id, tr_id, idem, aid, arole, occ, pjson, prev_h, ev_h = r
            if prev_h != expected_prev:
                raise PermissionError(
                    f"w6_memory_integrity_tamper_detected: hash-chain break at seq={seq}"
                )
            recomputed = _compute_memory_event_hash(
                event_id=eid,
                project_id=proj,
                entity_id=ent_id,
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
                    f"w6_memory_integrity_tamper_detected: event_hash mismatch at seq={seq}"
                )
            expected_prev = ev_h

            payload = json.loads(pjson)
            if "indexed_episode" in payload and isinstance(payload["indexed_episode"], dict):
                ix = payload["indexed_episode"]
                ix_json = json.dumps(ix, sort_keys=True, separators=(",", ":"), allow_nan=False)
                ep_key = str(ix["episode_id"])
                if ep_key in replayed_indexed:
                    raise PermissionError(
                        f"w6_memory_integrity_tamper_detected: duplicate indexed episode event for {ep_key!r}"
                    )
                replayed_indexed[ep_key] = (
                    str(ix["project_id"]),
                    str(ix["target_hypothesis_id"]),
                    str(ix["epistemic_class"]),
                    str(ix["outcome_status"]),
                    ix["failure_category"],
                    str(ix["episode_digest"]),
                    str(ix["indexed_record_digest"]),
                    ix_json,
                    str(ix["indexed_at"]),
                )
            if "contradiction_detection" in payload and isinstance(payload["contradiction_detection"], dict):
                det = payload["contradiction_detection"]
                det_rec = det["record"]
                det_json = json.dumps(det_rec, sort_keys=True, separators=(",", ":"), allow_nan=False)
                cid = str(det_rec["contradiction_id"])
                if cid in replayed_detections:
                    raise PermissionError(
                        f"w6_memory_integrity_tamper_detected: duplicate detection event for {cid!r}"
                    )
                replayed_detections[cid] = (
                    str(det_rec["project_id"]),
                    str(det_rec["target_hypothesis_id"]),
                    str(det_rec["contradiction_kind"]),
                    str(det_rec["severity"]),
                    str(det["dedup_key"]),
                    str(det_rec["episode_a_id"]),
                    str(det_rec["episode_a_digest"]),
                    str(det_rec["episode_b_id"]),
                    str(det_rec["episode_b_digest"]),
                    str(det_rec["contradiction_digest"]),
                    det_json,
                    str(det_rec["detected_at"]),
                )
            if "contradiction_resolution" in payload and isinstance(payload["contradiction_resolution"], dict):
                res_rec = payload["contradiction_resolution"]
                res_json = json.dumps(res_rec, sort_keys=True, separators=(",", ":"), allow_nan=False)
                cid = str(res_rec["contradiction_id"])
                if cid in replayed_resolutions:
                    raise PermissionError(
                        f"w6_memory_integrity_tamper_detected: duplicate resolution event for {cid!r}"
                    )
                replayed_resolutions[cid] = (
                    str(res_rec["project_id"]),
                    str(res_rec["resolution_status"]),
                    str(res_rec["resolution_evidence_episode_id"]),
                    str(res_rec["resolution_evidence_episode_digest"]),
                    str(res_rec["resolution_rationale"]),
                    str(res_rec["resolved_at"]),
                    str(res_rec["contradiction_digest"]),
                    res_json,
                )
            for ob_key in ("outbox_event", "rebased_outbox_event"):
                if ob_key in payload and isinstance(payload[ob_key], dict):
                    ob = payload[ob_key]
                    oeid = str(ob["outbox_event_id"])
                    if oeid in replayed_outbox:
                        raise PermissionError(
                            f"w6_memory_integrity_tamper_detected: duplicate outbox event {oeid!r}"
                        )
                    replayed_outbox[oeid] = (
                        str(ob["command_id"]),
                        str(ob["event_kind"]),
                        str(ob["command_type"]),
                        str(ob["project_id"]),
                        str(ob["target_node_id"]),
                        str(ob["contradiction_id"]),
                        str(ob["pre_contested_status"]),
                        str(ob["target_status"]),
                        str(ob["note"]),
                        str(ob["occurred_at"]),
                    )

        # 1. Compare w6_indexed_episodes
        mat_ix = conn.execute(
            """
            SELECT episode_id, project_id, target_hypothesis_id, epistemic_class, outcome_status,
                   failure_category, episode_digest, indexed_record_digest, indexed_record_json, indexed_at
            FROM w6_indexed_episodes
            """
        ).fetchall()
        if len(mat_ix) != len(replayed_indexed):
            raise PermissionError(
                f"w6_memory_integrity_tamper_detected: w6_indexed_episodes count {len(mat_ix)} != replayed {len(replayed_indexed)}"
            )
        for row in mat_ix:
            ep_id = str(row[0])
            obs = (str(row[1]), str(row[2]), str(row[3]), str(row[4]), row[5], str(row[6]), str(row[7]), str(row[8]), str(row[9]))
            if replayed_indexed.get(ep_id) != obs:
                raise PermissionError(
                    f"w6_memory_integrity_tamper_detected: w6_indexed_episodes {ep_id!r} diverges from event replay"
                )

        # 2. Compare w6_contradiction_detections
        mat_det = conn.execute(
            """
            SELECT contradiction_id, project_id, target_hypothesis_id, contradiction_kind, severity, dedup_key,
                   episode_a_id, episode_a_digest, episode_b_id, episode_b_digest,
                   initial_contradiction_digest, detection_json, detected_at
            FROM w6_contradiction_detections
            """
        ).fetchall()
        if len(mat_det) != len(replayed_detections):
            raise PermissionError(
                f"w6_memory_integrity_tamper_detected: w6_contradiction_detections count {len(mat_det)} != replayed {len(replayed_detections)}"
            )
        for row in mat_det:
            cid = str(row[0])
            obs = tuple(str(row[i]) for i in range(1, 13))
            if replayed_detections.get(cid) != obs:
                raise PermissionError(
                    f"w6_memory_integrity_tamper_detected: w6_contradiction_detections {cid!r} diverges from event replay"
                )

        # 3. Compare w6_contradiction_resolutions
        mat_res = conn.execute(
            """
            SELECT contradiction_id, project_id, resolution_status, resolution_evidence_episode_id,
                   resolution_evidence_episode_digest, resolution_rationale, resolved_at,
                   resolved_contradiction_digest, resolved_contradiction_json
            FROM w6_contradiction_resolutions
            """
        ).fetchall()
        if len(mat_res) != len(replayed_resolutions):
            raise PermissionError(
                f"w6_memory_integrity_tamper_detected: w6_contradiction_resolutions count {len(mat_res)} != replayed {len(replayed_resolutions)}"
            )
        for row in mat_res:
            cid = str(row[0])
            obs = tuple(str(row[i]) for i in range(1, 9))
            if replayed_resolutions.get(cid) != obs:
                raise PermissionError(
                    f"w6_memory_integrity_tamper_detected: w6_contradiction_resolutions {cid!r} diverges from event replay"
                )

        # 4. Compare w6_graph_sync_outbox_log
        mat_ob = conn.execute(
            """
            SELECT outbox_event_id, command_id, event_kind, command_type, project_id, target_node_id,
                   contradiction_id, pre_contested_status, target_status, note, occurred_at
            FROM w6_graph_sync_outbox_log
            """
        ).fetchall()
        if len(mat_ob) != len(replayed_outbox):
            raise PermissionError(
                f"w6_memory_integrity_tamper_detected: w6_graph_sync_outbox_log count {len(mat_ob)} != replayed {len(replayed_outbox)}"
            )
        for row in mat_ob:
            oeid = str(row[0])
            obs = tuple(str(row[i]) for i in range(1, 11))
            if replayed_outbox.get(oeid) != obs:
                raise PermissionError(
                    f"w6_memory_integrity_tamper_detected: w6_graph_sync_outbox_log {oeid!r} diverges from event replay"
                )

        if project_id is not None:
            ev_cnt = sum(1 for r in ev_rows if str(r[2]) == project_id)
            ix_cnt = sum(1 for v in replayed_indexed.values() if v[0] == project_id)
            det_cnt = sum(1 for v in replayed_detections.values() if v[0] == project_id)
            res_cnt = sum(1 for v in replayed_resolutions.values() if v[0] == project_id)
            ob_cnt = sum(1 for v in replayed_outbox.values() if v[3] == project_id)
        else:
            ev_cnt = len(ev_rows)
            ix_cnt = len(replayed_indexed)
            det_cnt = len(replayed_detections)
            res_cnt = len(replayed_resolutions)
            ob_cnt = len(replayed_outbox)

        return W6MemoryIntegrityReport(
            ok=True,
            project_id=project_id,
            events_verified=ev_cnt,
            indexed_episodes_verified=ix_cnt,
            contradiction_detections_verified=det_cnt,
            contradiction_resolutions_verified=res_cnt,
            outbox_events_verified=ob_cnt,
            chain_tip_hash=expected_prev,
            full_store_rollback_protected=False,
            external_anti_rollback=False,
            trust_tier="ci_same_host_supervisor",
        )

    def verify_integrity(self, *, project_id: str | None = None) -> W6MemoryIntegrityReport:
        """Verify all 10 append-only triggers, hash-chain, and all 4 domain tables against event replay."""
        with self._verified_connection() as conn:
            return self._verify_integrity_on_conn(conn, project_id=project_id)


# ---------------------------------------------------------------------------
# 2. W5/W6 Cryptographic Artifact Verification Helpers & EvidenceMemoryIndex
# ---------------------------------------------------------------------------


def _verify_w5_telemetry_and_metrics_binding(
    *,
    telemetry_envelope: Mapping[str, Any],
    execution_receipt: Mapping[str, Any],
    metrics_json_bytes: bytes,
    s5_trust_bundle: W5S5TrustBundle,
    expected_telemetry_digest: str,
    expected_receipt_digest: str,
    expected_project_id: str,
    expected_execution_id: str,
    expected_output_digest: str,
) -> dict[str, Any]:
    """Independently verify W5 `ExecutionTelemetryEnvelope v2` Ed25519 signature, `ExecutionReceipt v1`,
    AND the exact `metrics_bytes -> artifact_manifests -> jcs_sha256(sorted(artifact_manifests)) == output_digest` chain."""
    tel_plain = _unfreeze_for_json(telemetry_envelope)
    rec_plain = _unfreeze_for_json(execution_receipt)

    if tel_plain.get("contract") != "factory.w5.execution-telemetry-envelope" or tel_plain.get("contract_version") != 2:
        raise PermissionError("w6_memory_invalid_telemetry_v2: expected ExecutionTelemetryEnvelope v2 (contract_version=2)")
    if jcs_sha256(tel_plain) != expected_telemetry_digest:
        raise PermissionError("w6_memory_telemetry_digest_mismatch")

    w5_val = _load_w5_contract_validator()
    if w5_val.require_valid_w5_contract(rec_plain) != expected_receipt_digest:
        raise PermissionError("w6_memory_execution_receipt_digest_mismatch")

    if (
        str(tel_plain.get("project_id")) != expected_project_id
        or str(rec_plain.get("project_id")) != expected_project_id
        or str(tel_plain.get("execution_id")) != expected_execution_id
        or str(rec_plain.get("execution_id")) != expected_execution_id
    ):
        raise PermissionError("w6_memory_receipt_telemetry_scope_mismatch")

    # Independent Ed25519 verification of ExecutionTelemetryEnvelope v2 against pinned W5 attestor key
    s3_tb = s5_trust_bundle.s4_trust_bundle.s3_trust_bundle
    att_id = str(tel_plain.get("attestor_id", ""))
    att_kid = str(tel_plain.get("key_id", ""))
    att_sig = str(tel_plain.get("signature", ""))
    att_pub = s3_tb.pinned_attestor_pubkeys.get(att_id, {}).get(att_kid)
    if not att_pub or att_kid in s3_tb.revoked_key_ids or att_pub in s3_tb.revoked_pubkeys:
        raise PermissionError("w6_memory_unpinned_or_revoked_w5_attestor")
    tel_unsigned = {k: v for k, v in tel_plain.items() if k != "signature"}
    if not _verify_obj(TELEMETRY_DOMAIN_TAG, tel_unsigned, att_sig, att_pub):
        raise PermissionError("w6_memory_invalid_w5_telemetry_v2_signature")

    # Exact artifact-to-manifest-to-output_digest chain (VerifiedArtifactBundle formula, w5_execution_auth.py:1934-1942)
    manifests = tel_plain.get("artifact_manifests")
    if not isinstance(manifests, list) or not manifests:
        raise PermissionError("w6_memory_missing_artifact_manifests")
    norm_entries: list[dict[str, Any]] = []
    metrics_entry: dict[str, Any] | None = None
    for entry in manifests:
        if not isinstance(entry, Mapping):
            raise PermissionError("w6_memory_invalid_artifact_manifest_entry")
        rel = str(entry.get("relative_path", ""))
        size_b = entry.get("size_bytes")
        sha_h = str(entry.get("sha256", ""))
        if not rel or not isinstance(size_b, int) or isinstance(size_b, bool) or size_b < 0 or not _SHA256_LOWER_RE.fullmatch(sha_h):
            raise PermissionError("w6_memory_invalid_artifact_manifest_fields")
        norm = {"relative_path": rel, "size_bytes": size_b, "sha256": sha_h}
        norm_entries.append(norm)
        if rel == "experiment_metrics_output.json":
            metrics_entry = norm
    if metrics_entry is None:
        raise PermissionError("w6_memory_missing_metrics_artifact_manifest_entry")

    norm_entries.sort(key=lambda e: e["relative_path"])
    recomputed_output_digest = jcs_sha256(norm_entries)
    if (
        recomputed_output_digest != str(tel_plain.get("output_digest"))
        or recomputed_output_digest != str(rec_plain.get("output_digest"))
        or recomputed_output_digest != expected_output_digest
    ):
        raise PermissionError("w6_memory_artifact_manifest_output_digest_mismatch")

    actual_metrics_sha = hashlib.sha256(metrics_json_bytes).hexdigest()
    if actual_metrics_sha != metrics_entry["sha256"] or len(metrics_json_bytes) != metrics_entry["size_bytes"]:
        raise PermissionError("w6_memory_metrics_bytes_sha256_mismatch")

    try:
        metrics_obj = json.loads(metrics_json_bytes.decode("utf-8"))
    except Exception as exc:
        raise PermissionError(f"w6_memory_metrics_json_invalid: {exc}") from exc
    if not isinstance(metrics_obj, dict):
        raise PermissionError("w6_memory_metrics_json_not_object")
    return metrics_obj


def _verify_w5_decision_and_attestation_full(
    *,
    decision_envelope: Mapping[str, Any],
    verification_attestation: Mapping[str, Any],
    execution_receipt: Mapping[str, Any],
    telemetry_envelope: Mapping[str, Any],
    evidence_bundle: Mapping[str, Any],
    critic_report: Mapping[str, Any],
    critic_review_envelope: Mapping[str, Any],
    raw_provenance_receipt: str,
    episode: Mapping[str, Any],
    outcome_provenance: Mapping[str, Any],
    s5_trust_bundle: W5S5TrustBundle,
    gate_policy: VerificationGatePolicy,
    expected_verdict: str,
    reference_time_iso: str,
    live_now_iso: str,
) -> None:
    """Full semantic + cryptographic verification of W5 `VerificationDecisionEnvelope v1` & `VerificationAttestation v1`.

    Delegates frozen attestation verification directly to frozen W5 `_verify_attestation_at()` after independently
    verifying:
      - canonical `raw_provenance_receipt` UTF-8 SHA-256 + Ed25519 signature by pinned `provenance_issuer` + payload link;
      - W5 schema-valid `EvidenceBundle v1` & `CriticReport v1` + Ed25519-signed `CriticReviewEnvelope v1`;
      - full `VerificationDecisionEnvelope v1` exact keys, `state_committed=False`, `trust_tier`/`external_anti_rollback`,
        `gate_policy_digest`, `trust_bundle_version`/`epoch`/`revocation_snapshot_seq`, `evidence_mode`, outcome semantics,
        `identity_disjointness_proof`, and Ed25519 signature;
      - recomputed `subject_digest` (`compute_verification_subject_digest`) and `evidence_digest`
        (`compute_verification_evidence_digest`), matched against `VerificationAttestation v1` and signed `outcome_provenance`;
      - `provenance_receipt_sha256`, `revocation_check.external_pin_verified == True`, `key_revoked == False`,
        and freshness/causal bounds on `verified_at`, `revocation_check.checked_at`, and `decided_at`.
    """
    s4_tb = s5_trust_bundle.s4_trust_bundle
    s3_tb = s4_tb.s3_trust_bundle
    w5_val = _load_w5_contract_validator()

    dec_plain = _unfreeze_for_json(decision_envelope)
    att_plain = _unfreeze_for_json(verification_attestation)
    rec_plain = _unfreeze_for_json(execution_receipt)
    tel_plain = _unfreeze_for_json(telemetry_envelope)
    eb_plain = _unfreeze_for_json(evidence_bundle)
    cr_plain = _unfreeze_for_json(critic_report)
    cre_plain = _unfreeze_for_json(critic_review_envelope)

    expected_project_id = str(episode["project_id"])
    expected_execution_id = str(outcome_provenance["execution_id"])
    expected_experiment_id = str(outcome_provenance["experiment_id"])
    expected_output_digest = str(outcome_provenance["output_digest"])
    expected_decision_digest = str(episode["verification_decision_digest"])
    expected_attestation_digest = str(episode["verification_attestation_digest"])
    expected_critic_report_digest = episode.get("critic_report_digest")
    if not isinstance(expected_critic_report_digest, str) or not _SHA256_LOWER_RE.fullmatch(expected_critic_report_digest):
        raise PermissionError("w6_memory_missing_critic_report_digest")

    ref_dt = _parse_iso_utc(reference_time_iso, "reference_time_iso")
    live_now_dt = _parse_iso_utc(live_now_iso, "live_now_iso")

    # 1. Exact digest binding to signed CognitiveEpisode & outcome_provenance
    if jcs_sha256(dec_plain) != expected_decision_digest or str(outcome_provenance.get("decision_envelope_digest")) != expected_decision_digest:
        raise PermissionError("w6_memory_decision_envelope_digest_mismatch")
    if jcs_sha256(att_plain) != expected_attestation_digest or str(outcome_provenance.get("attestation_jcs_sha256")) != expected_attestation_digest:
        raise PermissionError("w6_memory_attestation_digest_mismatch")

    # 2. Verify EvidenceBundle v1 & CriticReport v1 against frozen W5 schemas + episode digests
    try:
        bundle_digest = w5_val.require_valid_w5_contract(eb_plain)
        critic_report_digest = w5_val.require_valid_w5_contract(cr_plain)
    except Exception as exc:
        raise PermissionError(f"w6_memory_invalid_w5_evidence_or_critic_schema: {exc}") from exc
    if eb_plain.get("contract") != "factory.w5.evidence-bundle" or cr_plain.get("contract") != "factory.w5.critic-report":
        raise PermissionError("w6_memory_wrong_w5_evidence_or_critic_contract")
    if critic_report_digest != expected_critic_report_digest:
        raise PermissionError("w6_memory_critic_report_digest_mismatch")
    if str(eb_plain.get("project_id")) != expected_project_id or str(cr_plain.get("project_id")) != expected_project_id:
        raise PermissionError("w6_memory_evidence_or_critic_project_mismatch")

    # 3. Verify CriticReviewEnvelope v1 Ed25519 signature & bindings against pinned non-revoked Critic key
    if not isinstance(cre_plain, Mapping) or cre_plain.get("contract") != "factory.w5.critic-review-envelope" or cre_plain.get("contract_version") != 1:
        raise PermissionError("w6_memory_invalid_critic_review_envelope_contract")
    if cre_plain.get("signature_algorithm") != "Ed25519":
        raise PermissionError("w6_memory_invalid_critic_review_envelope_sig_alg")
    if (
        str(cre_plain.get("project_id")) != expected_project_id
        or str(cre_plain.get("execution_id")) != expected_execution_id
        or str(cre_plain.get("critic_report_id")) != str(cr_plain.get("critic_report_id"))
        or str(cre_plain.get("critic_report_jcs_sha256")) != critic_report_digest
    ):
        raise PermissionError("w6_memory_critic_review_envelope_binding_mismatch")
    critic_id = validate_canonical_agent_id(cre_plain.get("reviewer_identity"), "critic_review_envelope.reviewer_identity", forbid_placeholders=True)
    critic_kid = _validate_lower_hex(cre_plain.get("critic_key_id"), _SHA256_LOWER_RE, "critic_review_envelope.critic_key_id")
    critic_sig = _validate_lower_hex(cre_plain.get("signature"), _ED25519_SIG_LOWER_RE, "critic_review_envelope.signature")
    critic_pub = s4_tb.resolve_critic_pubkey(critic_id=critic_id, key_id=critic_kid)
    if not _verify_obj(DOMAIN_CRITIC_REVIEW_ENVELOPE_V1, {k: v for k, v in cre_plain.items() if k != "signature"}, critic_sig, critic_pub):
        raise PermissionError("w6_memory_invalid_critic_review_envelope_signature")
    critic_review_envelope_digest = jcs_sha256(cre_plain)

    # 4. Independently verify canonical `raw_provenance_receipt` (SHA-256 + Ed25519 signature + payload binding!)
    if not isinstance(raw_provenance_receipt, str) or not raw_provenance_receipt:
        raise PermissionError("w6_memory_missing_raw_provenance_receipt")
    prov_bytes = raw_provenance_receipt.encode("utf-8")
    actual_prov_sha = hashlib.sha256(prov_bytes).hexdigest()
    expected_prov_sha = _validate_lower_hex(
        rec_plain.get("evidence_provenance_receipt_sha256"),
        _SHA256_LOWER_RE,
        "execution_receipt.evidence_provenance_receipt_sha256",
    )
    if actual_prov_sha != expected_prov_sha:
        raise PermissionError("w6_memory_provenance_receipt_sha256_mismatch")
    prov_doc = parse_strict_json(prov_bytes)
    if (
        not isinstance(prov_doc, dict)
        or prov_doc.get("contract") != "factory.evidence-provenance-receipt"
        or prov_doc.get("contract_version") != 2
    ):
        raise PermissionError("w6_memory_invalid_provenance_receipt_contract")
    if prov_bytes != _canonical_json_legacy(prov_doc).encode("utf-8"):
        raise PermissionError("w6_memory_non_canonical_provenance_receipt")
    if prov_doc.get("signature_algorithm") != "Ed25519":
        raise PermissionError("w6_memory_invalid_provenance_receipt_sig_alg")
    prov_sig = _validate_lower_hex(prov_doc.get("signature_hex"), _ED25519_SIG_LOWER_RE, "provenance.signature_hex")
    prov_issuer = validate_canonical_agent_id(prov_doc.get("issuer_agent_id"), "provenance.issuer_agent_id", forbid_placeholders=True)
    prov_pub = s3_tb.resolve_provenance_issuer_pubkey(agent_id=prov_issuer)
    prov_unsigned = {k: v for k, v in prov_doc.items() if k not in {"signature_algorithm", "signature_hex"}}
    if not _ed25519_verify_payload(prov_pub, _canonical_json_legacy(prov_unsigned).encode("utf-8"), prov_sig):
        raise PermissionError("w6_memory_invalid_provenance_receipt_signature")
    prov_payload = prov_doc.get("evidence_payload")
    if not isinstance(prov_payload, Mapping):
        raise PermissionError("w6_memory_provenance_receipt_missing_payload")
    if prov_doc.get("evidence_payload_sha256") != hashlib.sha256(_canonical_json_legacy(prov_payload).encode("utf-8")).hexdigest():
        raise PermissionError("w6_memory_provenance_payload_sha256_mismatch")
    if (
        str(prov_payload.get("project_id")) != expected_project_id
        or str(prov_payload.get("execution_id")) != expected_execution_id
        or str(prov_payload.get("experiment_id")) != expected_experiment_id
        or str(prov_payload.get("input_digest")) != str(rec_plain.get("input_digest"))
        or str(prov_payload.get("output_digest")) != expected_output_digest
        or str(prov_payload.get("execution_telemetry_envelope_sha256")) != str(episode["execution_telemetry_digest"])
    ):
        raise PermissionError("w6_memory_provenance_receipt_payload_binding_mismatch")

    # 5. Full `VerificationDecisionEnvelope v1` contract, trust-bundle metadata & semantic validation
    try:
        _validate_exact_keys(dec_plain, _DECISION_ENVELOPE_KEYS, "decision_envelope")
    except ValueError as exc:
        raise PermissionError(f"w6_memory_invalid_decision_envelope_keys: {exc}") from exc
    if (
        dec_plain["contract"] != "factory.w5.verification-decision-envelope"
        or dec_plain["contract_version"] != 1
    ):
        raise PermissionError("w6_memory_invalid_decision_envelope_contract")
    if dec_plain["state_committed"] is not False:
        raise PermissionError("w6_memory_decision_envelope_state_committed_must_be_false")
    if dec_plain["signature_algorithm"] != "Ed25519":
        raise PermissionError("w6_memory_invalid_decision_envelope_sig_alg")
    if dec_plain["trust_tier"] not in _VALID_TRUST_TIERS or not isinstance(dec_plain["external_anti_rollback"], bool):
        raise PermissionError("w6_memory_invalid_decision_envelope_trust_tier")
    if dec_plain["trust_tier"] == "isolated_privileged_service" or dec_plain["external_anti_rollback"] is True:
        raise PermissionError("w6_memory_decision_envelope_production_anti_rollback_unavailable")
    if dec_plain["gate_policy_digest"] != gate_policy.digest:
        raise PermissionError("w6_memory_decision_envelope_gate_policy_digest_mismatch")
    if (
        dec_plain["trust_bundle_version"] != s4_tb.trust_bundle_version
        or dec_plain["trust_bundle_epoch"] != s4_tb.trust_bundle_epoch
        or dec_plain["revocation_snapshot_seq"] != s4_tb.revocation_snapshot_seq
    ):
        raise PermissionError("w6_memory_decision_envelope_trust_bundle_metadata_mismatch")
    if dec_plain["evidence_mode"] != gate_policy.evidence_mode:
        raise PermissionError("w6_memory_decision_envelope_evidence_mode_mismatch")
    if gate_policy.evidence_mode == "v1":
        if dec_plain["task_evidence_v2_checked"] is not False or dec_plain["task_evidence_v2_context_digest"] is not None:
            raise PermissionError("w6_memory_decision_envelope_v1_evidence_mode_violation")
    else:
        if dec_plain["task_evidence_v2_checked"] is not True or not isinstance(dec_plain["task_evidence_v2_context_digest"], str) or not _SHA256_LOWER_RE.fullmatch(dec_plain["task_evidence_v2_context_digest"]):
            raise PermissionError("w6_memory_decision_envelope_v2_evidence_mode_violation")

    dec_kind = str(dec_plain["decision_kind"])
    dec_verdict = str(dec_plain["verdict"])
    dec_epistemic = str(dec_plain["epistemic_outcome"])
    dec_trans = str(dec_plain["proposed_transition"])
    dec_rec = dec_plain["critic_recommendation"]
    dec_reasons = dec_plain["rejection_reasons"]
    if dec_kind not in _VALID_DECISION_KINDS or dec_verdict not in _VALID_DECISION_VERDICTS:
        raise PermissionError("w6_memory_invalid_decision_kind_or_verdict")
    if dec_epistemic not in _VALID_EPISTEMIC_OUTCOMES or dec_trans not in _VALID_PROPOSED_TRANSITIONS:
        raise PermissionError("w6_memory_invalid_decision_epistemic_or_transition")
    if not isinstance(dec_reasons, list) or not all(isinstance(r, str) and r.strip() for r in dec_reasons):
        raise PermissionError("w6_memory_invalid_decision_rejection_reasons")
    if not isinstance(dec_plain["identity_disjointness_proof"], Mapping) or not dec_plain["identity_disjointness_proof"]:
        raise PermissionError("w6_memory_decision_envelope_missing_identity_disjointness_proof")

    if (
        str(dec_plain["project_id"]) != expected_project_id
        or str(dec_plain["hypothesis_id"]) != str(eb_plain["hypothesis_id"])
        or str(dec_plain["experiment_id"]) != expected_experiment_id
        or str(dec_plain["execution_id"]) != expected_execution_id
        or str(dec_plain["critic_report_id"]) != str(cr_plain["critic_report_id"])
        or dec_rec != str(cr_plain["recommendation"])
        or dec_kind != str(outcome_provenance["s4_decision_kind"])
        or dec_verdict != expected_verdict
        or dec_verdict != str(outcome_provenance["s4_verdict"])
        or dec_epistemic != str(outcome_provenance["s4_epistemic_outcome"])
        or dec_rec != str(outcome_provenance["s4_critic_recommendation"])
        or str(dec_plain["attestation_id"]) != str(outcome_provenance["attestation_id"])
        or str(dec_plain["attestation_id"]) != str(att_plain.get("attestation_id"))
        or str(dec_plain["attestation_jcs_sha256"]) != expected_attestation_digest
    ):
        raise PermissionError("w6_memory_decision_attestation_binding_mismatch")

    if expected_verdict == "VERIFIED":
        if (
            dec_kind != "VERIFIED_PROPOSAL"
            or dec_epistemic != "VERIFIED"
            or dec_trans != "T08_CRITIC_REVIEWED_TO_VERIFIED"
            or dec_rec != "APPROVE_FOR_VERIFICATION"
            or bool(dec_reasons)
        ):
            raise PermissionError("w6_memory_invalid_verified_proposal_decision_semantics")
    elif expected_verdict == "REJECTED":
        if (
            dec_kind != "NON_VERIFICATION_AUDIT"
            or dec_rec not in {"REJECT", "CHALLENGE", "ABSTAIN"}
            or dec_epistemic != _RECOMMENDATION_TO_EPISTEMIC.get(str(dec_rec))
            or dec_trans != "NONE_ORCHESTRATOR_T09_VIA_CRITIC_REPORT"
            or not dec_reasons
        ):
            raise PermissionError("w6_memory_invalid_non_verification_audit_decision_semantics")
    else:
        raise PermissionError(f"w6_memory_unsupported_expected_verdict: {expected_verdict!r}")

    ver_id = validate_canonical_agent_id(dec_plain["verifier_agent_id"], "verifier_agent_id", forbid_placeholders=True)
    ver_kid = _validate_lower_hex(dec_plain["verifier_key_id"], _SHA256_LOWER_RE, "verifier_key_id")
    ver_pub = s4_tb.resolve_verifier_pubkey(
        verifier_agent_id=ver_id,
        key_id=ver_kid,
        attestation_id=str(dec_plain["attestation_id"]),
    )
    dec_sig = _validate_lower_hex(dec_plain["signature"], _ED25519_SIG_LOWER_RE, "decision_envelope.signature")
    if not _verify_obj(DOMAIN_VERIFICATION_DECISION_ENVELOPE_V1, {k: v for k, v in dec_plain.items() if k != "signature"}, dec_sig, ver_pub):
        raise PermissionError("w6_memory_invalid_w5_decision_envelope_signature")

    decided_dt = _parse_iso_utc(str(dec_plain["decided_at"]), "decision_envelope.decided_at")
    if (decided_dt - live_now_dt).total_seconds() > gate_policy.max_future_skew_s:
        raise PermissionError("w6_memory_decision_envelope_future_timestamp")
    if (decided_dt - ref_dt).total_seconds() > gate_policy.max_future_skew_s:
        raise PermissionError("w6_memory_decision_envelope_postdates_reference_time")

    # 6. Independently recompute frozen W5 `subject_digest` & `evidence_digest`, then delegate to frozen `_verify_attestation_at()`!
    if (
        str(rec_plain.get("experiment_id")) != expected_experiment_id
        or str(tel_plain.get("experiment_id")) != expected_experiment_id
        or str(tel_plain.get("experiment_spec_digest")) != str(episode["experiment_spec_digest"])
        or str(outcome_provenance.get("experiment_spec_digest")) != str(episode["experiment_spec_digest"])
        or str(rec_plain.get("input_digest")) != str(tel_plain.get("input_digest"))
    ):
        raise PermissionError("w6_memory_subject_or_evidence_anchor_mismatch")

    expected_subject_digest = compute_verification_subject_digest(
        project_id=expected_project_id,
        research_task_id=str(dec_plain["research_task_id"]),
        hypothesis_id=str(dec_plain["hypothesis_id"]),
        experiment_id=expected_experiment_id,
        execution_id=expected_execution_id,
        experiment_spec_digest=str(episode["experiment_spec_digest"]),
        protocol_digest=str(tel_plain["protocol_digest"]),
        execution_receipt_digest=str(episode["execution_receipt_digest"]),
        critic_report_id=str(cr_plain["critic_report_id"]),
        critic_report_jcs_sha256=critic_report_digest,
    )
    expected_evidence_digest = compute_verification_evidence_digest(
        evidence_bundle_digest=bundle_digest,
        evidence_bundle_provenance_digest=str(eb_plain["provenance_digest"]),
        input_digest=str(rec_plain["input_digest"]),
        output_digest=expected_output_digest,
        provenance_receipt_sha256=actual_prov_sha,
        telemetry_envelope_digest=str(episode["execution_telemetry_digest"]),
        critic_review_envelope_digest=critic_review_envelope_digest,
        evidence_mode=str(dec_plain["evidence_mode"]),
        task_evidence_v2_context_digest=dec_plain["task_evidence_v2_context_digest"],
    )
    if expected_evidence_digest != str(outcome_provenance.get("attestation_evidence_digest")):
        raise PermissionError("w6_memory_recomputed_evidence_digest_mismatch_with_provenance")

    att_ver_id, att_ver_kid, att_jcs_sha = _verify_attestation_at(
        verification_attestation=att_plain,
        trust_bundle=s4_tb,
        policy=gate_policy,
        expected_project_id=expected_project_id,
        expected_subject_digest=expected_subject_digest,
        expected_evidence_digest=expected_evidence_digest,
        expected_provenance_receipt_sha256=actual_prov_sha,
        expected_reviewed_at=str(cr_plain["reviewed_at"]),
        trusted_clock_dt=ref_dt,
    )
    # Unconditionally require exact `provenance_receipt_sha256` binding even on REJECTED scientific outcomes
    if att_plain.get("provenance_receipt_sha256") != actual_prov_sha:
        raise PermissionError("w6_memory_attestation_provenance_receipt_sha256_mismatch")
    if att_ver_id != ver_id or att_ver_kid != ver_kid or att_jcs_sha != expected_attestation_digest:
        raise PermissionError("w6_memory_verifier_identity_or_attestation_digest_mismatch")
    if str(att_plain["verdict"]) != expected_verdict:
        raise PermissionError("w6_memory_attestation_verdict_mismatch")

    # Causal ordering & live-clock future-skew guard on verified_at & revocation_check.checked_at
    att_verified_dt = _parse_iso_utc(str(att_plain["verified_at"]), "attestation.verified_at")
    att_checked_dt = _parse_iso_utc(str(att_plain["revocation_check"]["checked_at"]), "attestation.revocation_check.checked_at")
    if (att_verified_dt - decided_dt).total_seconds() > gate_policy.max_cross_domain_clock_skew_s:
        raise PermissionError("w6_memory_causal_timestamp_violation: decided_at precedes attestation.verified_at")
    if (att_verified_dt - live_now_dt).total_seconds() > gate_policy.max_future_skew_s:
        raise PermissionError("w6_memory_attestation_future_timestamp_vs_live_clock")
    if (att_checked_dt - live_now_dt).total_seconds() > gate_policy.max_future_skew_s:
        raise PermissionError("w6_memory_revocation_check_future_timestamp_vs_live_clock")


def _extract_required_diagnostics(metrics_obj: Mapping[str, Any]) -> dict[str, Any]:
    """Extract and fail-closed validate mandatory Handler v2 / W5 diagnostics from `experiment_metrics_output.json`.

    Missing diagnostics NEVER pass silently!
    """
    if metrics_obj.get("contract") != "factory.w5.experiment-metrics-output" or metrics_obj.get("contract_version") != 1:
        raise PermissionError("w6_memory_missing_required_diagnostics: invalid experiment-metrics-output contract")

    if "split_leakage_detected" not in metrics_obj or not isinstance(metrics_obj["split_leakage_detected"], bool):
        raise PermissionError("w6_memory_missing_required_diagnostics: missing boolean split_leakage_detected")
    if "out_of_distribution" not in metrics_obj or not isinstance(metrics_obj["out_of_distribution"], bool):
        raise PermissionError("w6_memory_missing_required_diagnostics: missing boolean out_of_distribution")
    if "holdout_count" not in metrics_obj or not isinstance(metrics_obj["holdout_count"], int) or isinstance(metrics_obj["holdout_count"], bool) or metrics_obj["holdout_count"] < 0:
        raise PermissionError("w6_memory_missing_required_diagnostics: missing non-negative integer holdout_count")
    obs_domains = metrics_obj.get("observed_domains")
    if not isinstance(obs_domains, list) or not obs_domains or not all(isinstance(d, str) and d in VALID_W6_DOMAINS for d in obs_domains):
        raise PermissionError("w6_memory_missing_required_diagnostics: missing valid observed_domains")

    raw_metrics = metrics_obj.get("metrics")
    if not isinstance(raw_metrics, list) or not raw_metrics:
        raise PermissionError("w6_memory_missing_required_diagnostics: missing metrics array")
    metric_values: dict[str, float] = {}
    for m in raw_metrics:
        if not isinstance(m, Mapping):
            raise PermissionError("w6_memory_missing_required_diagnostics: invalid metric entry")
        mname = str(m.get("name", "")).strip()
        mval = _validate_finite_num(m.get("value"), f"metrics.{mname}.value", allow_zero=True)
        if mname:
            metric_values[mname] = round(float(mval), 6)

    # Support both explicit Handler v2 diagnostic sub-objects and core boolean fields
    leak_diag = metrics_obj.get("leakage_diagnostics")
    if leak_diag is not None and not isinstance(leak_diag, Mapping):
        raise PermissionError("w6_memory_missing_required_diagnostics: leakage_diagnostics must be object")
    ood_diag = metrics_obj.get("ood_diagnostics")
    if ood_diag is not None and not isinstance(ood_diag, Mapping):
        raise PermissionError("w6_memory_missing_required_diagnostics: ood_diagnostics must be object")

    # Optional chronological window bounds (either from leakage_diagnostics or explicit window_start/window_end)
    win_start: str | None = None
    win_end: str | None = None
    if isinstance(metrics_obj.get("window_start"), str) and isinstance(metrics_obj.get("window_end"), str):
        ws = str(metrics_obj["window_start"]).strip()
        we = str(metrics_obj["window_end"]).strip()
        ws_dt = _parse_iso_utc(ws, "window_start")
        we_dt = _parse_iso_utc(we, "window_end")
        if we_dt < ws_dt:
            raise PermissionError("w6_memory_invalid_temporal_window: window_end < window_start")
        win_start, win_end = ws, we

    return {
        "split_leakage_detected": bool(metrics_obj["split_leakage_detected"]),
        "out_of_distribution": bool(metrics_obj["out_of_distribution"]),
        "holdout_count": int(metrics_obj["holdout_count"]),
        "observed_domains": sorted(set(str(d) for d in obs_domains)),
        "metrics": metric_values,
        "has_handler_v2_leakage_diagnostics": leak_diag is not None,
        "has_handler_v2_ood_diagnostics": ood_diag is not None,
        "window_start": win_start,
        "window_end": win_end,
    }


def _compute_approach_signature(
    *, target_hypothesis_id: str, episode: Mapping[str, Any]
) -> str:
    cp = episode["context_profile"]
    return jcs_sha256(
        {
            "target_hypothesis_id": target_hypothesis_id,
            "tool_id": str(cp["tool_id"]),
            "tool_version": str(cp["tool_version"]),
            "feature_schema_signature": str(cp["feature_schema_signature"]),
            "domains": sorted(str(d) for d in cp["domains"]),
            "constraints": sorted(str(c) for c in cp["constraints"]),
        }
    )


class EvidenceMemoryIndex:
    """Cryptographically verified, project-isolated W6-B index segregating positive, negative & operational episodes."""

    def __init__(
        self,
        *,
        memory_store: W6MemoryStore,
        experience_store: W6ExperienceStore,
        w6_trust_bundle: W6TrustBundle,
        s5_trust_bundle: W5S5TrustBundle,
        allowed_projects: frozenset[str],
        synthesizer_id: str,
        synthesizer_private_key_seed_hex: str,
        verification_gate_policy: VerificationGatePolicy | None = None,
        clock: Callable[[], str] | None = None,
    ) -> None:
        if not allowed_projects:
            raise ValueError("allowed_projects must be non-empty")
        if s5_trust_bundle.bundle_digest != w6_trust_bundle.s5_trust_bundle_digest:
            raise PermissionError("w6_memory_s5_trust_bundle_digest_mismatch")
        if verification_gate_policy is not None and not isinstance(verification_gate_policy, VerificationGatePolicy):
            raise TypeError("verification_gate_policy must be a VerificationGatePolicy instance")
        self._mem = memory_store
        self._exp = experience_store
        self._w6_tb = w6_trust_bundle
        self._s5_tb = s5_trust_bundle
        self._gate_policy = verification_gate_policy or VerificationGatePolicy()
        self._allowed_projects = frozenset(allowed_projects)
        self._synth_id = validate_canonical_agent_id(synthesizer_id, "synthesizer_id", forbid_placeholders=True)
        self._synth_priv = synthesizer_private_key_seed_hex
        self._synth_pub = _pubkey_hex_from_seed_hex(synthesizer_private_key_seed_hex)
        self._synth_kid = derive_key_id(self._synth_pub)
        self._clock = clock or _utc_now_iso

    @property
    def memory_store(self) -> W6MemoryStore:
        return self._mem

    @property
    def experience_store(self) -> W6ExperienceStore:
        return self._exp

    @property
    def w6_trust_bundle(self) -> W6TrustBundle:
        return self._w6_tb

    @property
    def s5_trust_bundle(self) -> W5S5TrustBundle:
        return self._s5_tb

    def _now(self) -> str:
        ts = self._clock()
        _parse_iso_utc(ts, "clock_now")
        return ts

    def _check_project(self, project_id: str) -> str:
        proj = _validate_nonempty_trimmed(project_id, "project_id")
        if proj not in self._allowed_projects:
            raise PermissionError(f"w6_project_isolation_violation: project {proj!r} not in allowed_projects")
        return proj

    def _load_verified_episode_from_experience_store(
        self, *, project_id: str, episode_id: str, now_iso: str
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        with _linux_fd_guard():
            self._exp.verify_integrity(project_id=project_id)
            conn = self._exp._connect_verified()
            try:
                rec = self._exp._get_episode_row_on_conn(conn, project_id=project_id, episode_id=episode_id)
                if rec is None:
                    raise KeyError(f"w6_episode_not_found: {episode_id!r}")
                raw_ep, _, raw_prov = rec
            finally:
                conn.close()
        ep = verify_cognitive_episode(raw_ep, trust_bundle=self._w6_tb, now_iso=now_iso)
        prov: dict[str, Any] | None = None
        if ep.get("outcome_provenance_digest") is not None:
            if raw_prov is None:
                raise PermissionError("w6_memory_missing_outcome_provenance")
            prov = verify_outcome_provenance(raw_prov, episode=ep, trust_bundle=self._w6_tb, now_iso=now_iso)
        elif raw_prov is not None:
            raise PermissionError("w6_memory_unexpected_unauthenticated_provenance")
        return ep, prov

    def index_episode(
        self,
        *,
        project_id: str,
        episode_id: str,
        target_hypothesis_id: str,
        execution_receipt: Mapping[str, Any] | None = None,
        telemetry_envelope: Mapping[str, Any] | None = None,
        verification_decision_envelope: Mapping[str, Any] | None = None,
        verification_attestation: Mapping[str, Any] | None = None,
        evidence_bundle: Mapping[str, Any] | None = None,
        critic_report: Mapping[str, Any] | None = None,
        critic_review_envelope: Mapping[str, Any] | None = None,
        raw_provenance_receipt: str | None = None,
        metrics_output_bytes: bytes | None = None,
        window_start: str | None = None,
        window_end: str | None = None,
        # Optional full Handler v2 verification bundle (triggers real verify_handler_v2_evidence_diagnostics)
        handler_v2_research_task: Mapping[str, Any] | None = None,
        handler_v2_experiment_spec: Mapping[str, Any] | None = None,
        handler_v2_tool_parameters: Mapping[str, Any] | None = None,
        handler_v2_input_artifacts: Mapping[str, bytes] | None = None,
        handler_v2_output_artifacts: Mapping[str, bytes] | None = None,
        expected_input_digest: str | None = None,
        expected_attestor_id: str = "W5-ATTESTOR-1",
    ) -> dict[str, Any]:
        """Cryptographically verify and append an episode into `W6MemoryStore` with strict 3-class segregation."""
        proj = self._check_project(project_id)
        eid = _validate_w6_id(episode_id, "episode_id")
        hid = _validate_node_id(target_hypothesis_id, "target_hypothesis_id")
        now_iso = self._now()

        ep, prov = self._load_verified_episode_from_experience_store(
            project_id=proj, episode_id=eid, now_iso=now_iso
        )
        ep_state = str(ep["state"])
        ep_class = str(ep["epistemic_class"])
        ep_outcome = str(ep["outcome_status"])

        if ep_state in ("OPEN", "CONTEXT_RETRIEVED", "PREDICTION_PREREGISTERED", "EXPERIMENT_BOUND", "INTERRUPTED_RECOVERY_PENDING"):
            raise PermissionError(
                f"w6_memory_unverified_episode_rejected: cannot index non-evaluated episode state {ep_state!r}"
            )

        is_verified_positive = ep_class == "verified_execution_evidence" and ep_outcome == "VERIFIED_POSITIVE"
        is_scientific_refuted = ep_state == "CLOSED_REFUTED" and ep_class == "negative_experience" and ep_outcome == "SCIENTIFIC_REFUTED"
        is_epistemic_abstained = ep_state == "CLOSED_ABSTAINED" and ep_class == "negative_experience" and ep_outcome == "EPISTEMIC_ABSTAINED"
        is_operational_failure = ep_state == "CLOSED_OPERATIONAL_FAILURE" and ep_class == "operational_failure_record" and ep_outcome == "OPERATIONAL_FAILURE"

        if not (is_verified_positive or is_scientific_refuted or is_epistemic_abstained or is_operational_failure):
            raise PermissionError(
                f"w6_memory_invalid_epistemic_state: state={ep_state!r}, epistemic_class={ep_class!r}, outcome_status={ep_outcome!r}"
            )

        stored_w5_artifacts: dict[str, Any] | None = None
        diagnostics: dict[str, Any] | None = None
        origin_fingerprints: list[str] = []
        execution_id_val: str | None = None
        output_digest_val: str | None = None
        handler_v2_verified = False

        if is_verified_positive or is_scientific_refuted:
            if prov is None:
                raise PermissionError("w6_memory_missing_verified_outcome_provenance")
            if (
                execution_receipt is None
                or telemetry_envelope is None
                or verification_decision_envelope is None
                or verification_attestation is None
                or evidence_bundle is None
                or critic_report is None
                or critic_review_envelope is None
                or raw_provenance_receipt is None
                or metrics_output_bytes is None
            ):
                raise PermissionError(
                    "w6_memory_missing_w5_artifacts: scientific episodes require ExecutionReceipt, TelemetryEnvelope v2, "
                    "VerificationDecisionEnvelope, VerificationAttestation, EvidenceBundle, CriticReport, "
                    "CriticReviewEnvelope, raw_provenance_receipt, and experiment_metrics_output.json bytes"
                )
            if not isinstance(metrics_output_bytes, bytes):
                raise TypeError("metrics_output_bytes must be bytes")

            expected_verdict = "VERIFIED" if is_verified_positive else "REJECTED"
            # 1. Independently verify W5 TelemetryEnvelope v2 Ed25519 signature, ExecutionReceipt & artifact_manifests chain
            metrics_obj = _verify_w5_telemetry_and_metrics_binding(
                telemetry_envelope=telemetry_envelope,
                execution_receipt=execution_receipt,
                metrics_json_bytes=metrics_output_bytes,
                s5_trust_bundle=self._s5_tb,
                expected_telemetry_digest=str(ep["execution_telemetry_digest"]),
                expected_receipt_digest=str(ep["execution_receipt_digest"]),
                expected_project_id=proj,
                expected_execution_id=str(prov["execution_id"]),
                expected_output_digest=str(prov["output_digest"]),
            )
            # 2. Full semantic + cryptographic verification of W5 DecisionEnvelope v1 & VerificationAttestation v1
            #    via frozen W5 `_verify_attestation_at()` + recomputed subject_digest & evidence_digest + provenance receipt!
            _verify_w5_decision_and_attestation_full(
                decision_envelope=verification_decision_envelope,
                verification_attestation=verification_attestation,
                execution_receipt=execution_receipt,
                telemetry_envelope=telemetry_envelope,
                evidence_bundle=evidence_bundle,
                critic_report=critic_report,
                critic_review_envelope=critic_review_envelope,
                raw_provenance_receipt=raw_provenance_receipt,
                episode=ep,
                outcome_provenance=prov,
                s5_trust_bundle=self._s5_tb,
                gate_policy=self._gate_policy,
                expected_verdict=expected_verdict,
                reference_time_iso=now_iso,
                live_now_iso=now_iso,
            )

            # 3. Optional full S3 Receipt DAG check when expected_input_digest provided
            if expected_input_digest is not None:
                verify_execution_receipt_dag(
                    execution_receipt=execution_receipt,
                    raw_provenance_receipt=raw_provenance_receipt,
                    telemetry_envelope=telemetry_envelope,
                    trust_bundle=self._s5_tb.s4_trust_bundle.s3_trust_bundle,
                    reference_time=now_iso,
                    expected_project_id=proj,
                    expected_experiment_id=str(prov["experiment_id"]),
                    expected_executor_id=str(execution_receipt["executor_id"]),
                    expected_attestor_id=expected_attestor_id,
                    expected_experiment_spec_digest=str(ep["experiment_spec_digest"]),
                    expected_protocol_digest=str(telemetry_envelope["protocol_digest"]),
                    expected_tool_registry_digest=str(telemetry_envelope["tool_registry_digest"]),
                    expected_authorization_digest=str(telemetry_envelope["authorization_digest"]),
                    expected_input_digest=expected_input_digest,
                    expected_input_artifacts=handler_v2_input_artifacts,
                    expected_output_artifacts=handler_v2_output_artifacts,
                )

            # 4. Optional full Handler v2 host post-verifier (strictly AFTER independent W5 telemetry v2 signature check!)
            if handler_v2_experiment_spec is not None:
                if (
                    handler_v2_research_task is None
                    or handler_v2_tool_parameters is None
                    or handler_v2_input_artifacts is None
                    or handler_v2_output_artifacts is None
                ):
                    raise PermissionError("w6_memory_incomplete_handler_v2_bundle")
                verify_handler_v2_evidence_diagnostics(
                    research_task=handler_v2_research_task,
                    experiment_spec=handler_v2_experiment_spec,
                    tool_parameters=handler_v2_tool_parameters,
                    execution_receipt=execution_receipt,
                    telemetry_envelope=telemetry_envelope,
                    input_artifacts=handler_v2_input_artifacts,
                    output_artifacts=handler_v2_output_artifacts,
                )
                handler_v2_verified = True

            # 5. Extract & fail-closed validate mandatory diagnostics
            diagnostics = _extract_required_diagnostics(metrics_obj)
            if window_start is not None or window_end is not None:
                if window_start is None or window_end is None:
                    raise ValueError("both window_start and window_end must be provided together")
                ws_dt = _parse_iso_utc(window_start, "window_start")
                we_dt = _parse_iso_utc(window_end, "window_end")
                if we_dt < ws_dt:
                    raise ValueError("window_end must be >= window_start")
                diagnostics["window_start"] = window_start
                diagnostics["window_end"] = window_end

            origin_fingerprints = sorted(str(fp) for fp in prov["source_origin_fingerprints"])
            execution_id_val = str(prov["execution_id"])
            output_digest_val = str(prov["output_digest"])
            stored_w5_artifacts = {
                "execution_receipt": _unfreeze_for_json(execution_receipt),
                "telemetry_envelope": _unfreeze_for_json(telemetry_envelope),
                "verification_decision_envelope": _unfreeze_for_json(verification_decision_envelope),
                "verification_attestation": _unfreeze_for_json(verification_attestation),
                "evidence_bundle": _unfreeze_for_json(evidence_bundle),
                "critic_report": _unfreeze_for_json(critic_report),
                "critic_review_envelope": _unfreeze_for_json(critic_review_envelope),
                "raw_provenance_receipt": raw_provenance_receipt,
                "metrics_output_utf8": metrics_output_bytes.decode("utf-8"),
                "expected_verdict": expected_verdict,
                "handler_v2_verified": handler_v2_verified,
            }

        approach_sig = _compute_approach_signature(target_hypothesis_id=hid, episode=ep)
        provenance_digest_val = (
            str(ep["outcome_provenance_digest"])
            if ep.get("outcome_provenance_digest") is not None
            else str(ep["episode_digest"])
        )

        self._w6_tb.resolve_active_pubkey(
            role="experience_synthesizer",
            agent_id=self._synth_id,
            key_id=self._synth_kid,
            now_iso=now_iso,
        )
        unsigned_rec = {
            "contract": "factory.w6.indexed-episode",
            "contract_version": 1,
            "episode_id": eid,
            "project_id": proj,
            "target_hypothesis_id": hid,
            "epistemic_class": ep_class,
            "outcome_status": ep_outcome,
            "failure_category": ep["failure_category"],
            "is_negative_experience": bool(is_scientific_refuted or is_epistemic_abstained),
            "is_operational_failure": bool(is_operational_failure),
            "eligible_for_contradictions": bool(is_verified_positive or is_scientific_refuted),
            "episode_digest": str(ep["episode_digest"]),
            "provenance_digest": provenance_digest_val,
            "approach_signature": approach_sig,
            "execution_id": execution_id_val,
            "output_digest": output_digest_val,
            "origin_fingerprints": origin_fingerprints,
            "diagnostics": diagnostics,
            "episode": ep,
            "outcome_provenance": prov,
            "w5_artifacts": stored_w5_artifacts,
            "synthesizer_id": self._synth_id,
            "synthesizer_key_id": self._synth_kid,
            "signature_algorithm": "Ed25519",
            "indexed_at": now_iso,
        }
        sig = _sign_obj(DOMAIN_W6_INDEXED_EPISODE_V1, unsigned_rec, self._synth_priv)
        signed_core = {**unsigned_rec, "signature": sig}
        rec_digest = jcs_sha256(signed_core)
        full_rec = {**signed_core, "indexed_record_digest": rec_digest}
        rec_json = json.dumps(full_rec, sort_keys=True, separators=(",", ":"), allow_nan=False)

        def _prepare(conn: sqlite3.Connection) -> _AtomicMemoryPlan:
            self._mem._verify_integrity_on_conn(conn, project_id=proj)
            exists = conn.execute(
                "SELECT indexed_record_digest FROM w6_indexed_episodes WHERE episode_id = ?",
                (eid,),
            ).fetchone()
            if exists is not None:
                raise PermissionError(f"w6_memory_episode_already_indexed: {eid!r}")

            idem_key = hashlib.sha256(f"{proj}|INDEX|{eid}|{rec_digest}".encode("utf-8")).hexdigest()
            ev_id = f"WMEV-{idem_key[:16].upper()}"

            def _insert_ix(c: sqlite3.Connection) -> None:
                c.execute(
                    """
                    INSERT INTO w6_indexed_episodes (
                        episode_id, project_id, target_hypothesis_id, epistemic_class, outcome_status,
                        failure_category, episode_digest, indexed_record_digest, indexed_record_json, indexed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        eid,
                        proj,
                        hid,
                        ep_class,
                        ep_outcome,
                        ep["failure_category"],
                        str(ep["episode_digest"]),
                        rec_digest,
                        rec_json,
                        now_iso,
                    ),
                )

            return _AtomicMemoryPlan(
                event_id=ev_id,
                project_id=proj,
                entity_id=eid,
                transition_id="MEMORY_INDEX_EPISODE",
                idempotency_key=idem_key,
                actor_id=self._synth_id,
                actor_role="experience_synthesizer",
                occurred_at=now_iso,
                payload={"indexed_episode": full_rec},
                apply_fn=_insert_ix,
                result=full_rec,
            )

        _, _, out = self._mem.run_atomic_memory_tx(_prepare)
        return out

    def verify_indexed_record(self, record: Mapping[str, Any], *, project_id: str, now_iso: str) -> dict[str, Any]:
        """Re-verify Ed25519 signatures of synthesizer, CognitiveEpisode, outcome_provenance, W5 telemetry/decision/attestation & metrics bytes."""
        rec = _unfreeze_for_json(record)
        if str(rec.get("project_id")) != project_id:
            raise PermissionError("w6_project_isolation_violation: indexed record project_id mismatch")
        if rec.get("contract") != "factory.w6.indexed-episode" or rec.get("contract_version") != 1:
            raise PermissionError("w6_memory_invalid_indexed_record_contract")

        signed_core = {k: v for k, v in rec.items() if k != "indexed_record_digest"}
        if rec.get("indexed_record_digest") != jcs_sha256(signed_core):
            raise PermissionError("w6_memory_indexed_record_digest_mismatch")

        # 1. Re-verify experience_synthesizer Ed25519 signature via W6TrustBundle
        unsigned_rec = {k: v for k, v in signed_core.items() if k != "signature"}
        self._w6_tb.verify_role_signature(
            domain=DOMAIN_W6_INDEXED_EPISODE_V1,
            payload=unsigned_rec,
            role="experience_synthesizer",
            agent_id=str(rec["synthesizer_id"]),
            key_id=str(rec["synthesizer_key_id"]),
            signature_hex=str(rec["signature"]),
            now_iso=now_iso,
        )

        # 2. Re-verify embedded CognitiveEpisode v1 & outcome_provenance Ed25519 signatures via W6TrustBundle
        ep = verify_cognitive_episode(rec["episode"], trust_bundle=self._w6_tb, now_iso=now_iso)
        if str(ep["episode_digest"]) != str(rec["episode_digest"]) or str(ep["project_id"]) != project_id:
            raise PermissionError("w6_memory_episode_binding_mismatch")
        if str(ep["epistemic_class"]) != str(rec["epistemic_class"]) or str(ep["outcome_status"]) != str(rec["outcome_status"]):
            raise PermissionError("w6_memory_epistemic_class_tampered")

        prov = rec.get("outcome_provenance")
        if ep.get("outcome_provenance_digest") is not None:
            if prov is None:
                raise PermissionError("w6_memory_missing_outcome_provenance")
            prov = verify_outcome_provenance(prov, episode=ep, trust_bundle=self._w6_tb, now_iso=now_iso)
        elif prov is not None:
            raise PermissionError("w6_memory_unexpected_outcome_provenance")

        # 3. For outcome-bearing scientific episodes, re-verify stored W5 signatures & exact artifact_manifests chain!
        if rec.get("eligible_for_contradictions") is True:
            w5a = rec.get("w5_artifacts")
            if not isinstance(w5a, Mapping) or prov is None:
                raise PermissionError("w6_memory_missing_w5_artifacts_on_read")
            required_w5_keys = (
                "telemetry_envelope",
                "execution_receipt",
                "verification_decision_envelope",
                "verification_attestation",
                "evidence_bundle",
                "critic_report",
                "critic_review_envelope",
                "raw_provenance_receipt",
                "metrics_output_utf8",
                "expected_verdict",
            )
            if any(k not in w5a or w5a[k] is None for k in required_w5_keys):
                raise PermissionError("w6_memory_incomplete_w5_artifacts_on_read")
            metrics_bytes = str(w5a["metrics_output_utf8"]).encode("utf-8")
            metrics_obj = _verify_w5_telemetry_and_metrics_binding(
                telemetry_envelope=w5a["telemetry_envelope"],
                execution_receipt=w5a["execution_receipt"],
                metrics_json_bytes=metrics_bytes,
                s5_trust_bundle=self._s5_tb,
                expected_telemetry_digest=str(ep["execution_telemetry_digest"]),
                expected_receipt_digest=str(ep["execution_receipt_digest"]),
                expected_project_id=project_id,
                expected_execution_id=str(prov["execution_id"]),
                expected_output_digest=str(prov["output_digest"]),
            )
            indexed_at_str = str(rec["indexed_at"])
            indexed_dt = _parse_iso_utc(indexed_at_str, "indexed_record.indexed_at")
            live_dt = _parse_iso_utc(now_iso, "read_now_iso")
            if (indexed_dt - live_dt).total_seconds() > self._gate_policy.max_future_skew_s:
                raise PermissionError("w6_memory_indexed_at_future_timestamp")
            _verify_w5_decision_and_attestation_full(
                decision_envelope=w5a["verification_decision_envelope"],
                verification_attestation=w5a["verification_attestation"],
                execution_receipt=w5a["execution_receipt"],
                telemetry_envelope=w5a["telemetry_envelope"],
                evidence_bundle=w5a["evidence_bundle"],
                critic_report=w5a["critic_report"],
                critic_review_envelope=w5a["critic_review_envelope"],
                raw_provenance_receipt=str(w5a["raw_provenance_receipt"]),
                episode=ep,
                outcome_provenance=prov,
                s5_trust_bundle=self._s5_tb,
                gate_policy=self._gate_policy,
                expected_verdict=str(w5a["expected_verdict"]),
                reference_time_iso=indexed_at_str,
                live_now_iso=now_iso,
            )
            re_diag = _extract_required_diagnostics(metrics_obj)
            stored_diag = rec.get("diagnostics") or {}
            if (
                re_diag["metrics"] != stored_diag.get("metrics")
                or re_diag["split_leakage_detected"] != stored_diag.get("split_leakage_detected")
                or re_diag["out_of_distribution"] != stored_diag.get("out_of_distribution")
                or re_diag["holdout_count"] != stored_diag.get("holdout_count")
                or re_diag["observed_domains"] != stored_diag.get("observed_domains")
            ):
                raise PermissionError("w6_memory_diagnostics_tampered_against_signed_metrics_artifact")
        return rec

    def _load_verified_records_on_conn(
        self, conn: sqlite3.Connection, *, project_id: str, now_iso: str
    ) -> list[dict[str, Any]]:
        self._mem._verify_integrity_on_conn(conn, project_id=project_id)
        rows = conn.execute(
            "SELECT indexed_record_json FROM w6_indexed_episodes WHERE project_id = ? ORDER BY episode_id ASC",
            (project_id,),
        ).fetchall()
        return [
            self.verify_indexed_record(json.loads(str(r[0])), project_id=project_id, now_iso=now_iso)
            for r in rows
        ]

    def list_verified_episodes(self, *, project_id: str) -> list[dict[str, Any]]:
        """Atomically verify store integrity & all W5/W6 signatures and return project-scoped indexed records."""
        proj = self._check_project(project_id)
        now_iso = self._now()
        with self._mem._verified_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                recs = self._load_verified_records_on_conn(conn, project_id=proj, now_iso=now_iso)
                conn.execute("COMMIT")
                return recs
            except Exception:
                conn.execute("ROLLBACK")
                raise


# ---------------------------------------------------------------------------
# 3. Context-Aware ExperienceRetriever (W6-09, W6-10, W6-I06)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExperienceQueryContext:
    """Typed context profile for deterministic `ExperienceRetriever.retrieve()` queries."""

    project_id: str
    domains: tuple[str, ...]
    constraints: tuple[str, ...]
    tool_id: str
    tool_version: str
    feature_schema_signature: str
    target_hypothesis_id: str | None = None
    include_operational_failures: bool = True


def _classify_context_match(
    *,
    query: ExperienceQueryContext,
    episode_context: Mapping[str, Any],
) -> tuple[str | None, bool, float, list[str], list[str]]:
    """Classify context match strictly per W6-I06 (`EXACT_CONTEXT_MATCH` vs `PARTIAL_CONTEXT_ANALOGY` vs incompatible).

    `EXACT_CONTEXT_MATCH` requires:
      - identical sorted `domains`,
      - identical `tool_id`, `tool_version`, `feature_schema_signature`,
      - compatible `constraints` (`set(query.constraints) <= set(episode.constraints)`).
    """
    q_domains = set(query.domains)
    e_domains = set(str(d) for d in episode_context["domains"])
    q_constraints = set(query.constraints)
    e_constraints = set(str(c) for c in episode_context["constraints"])

    same_domains = q_domains == e_domains
    overlap_domains = sorted(q_domains & e_domains)
    same_tool_id = query.tool_id == str(episode_context["tool_id"])
    same_tool_ver = query.tool_version == str(episode_context["tool_version"])
    same_schema = query.feature_schema_signature == str(episode_context["feature_schema_signature"])
    compatible_constraints = q_constraints.issubset(e_constraints)

    if same_domains and same_tool_id and same_tool_ver and same_schema and compatible_constraints:
        return "EXACT_CONTEXT_MATCH", True, 1.0, [], []

    # Incompatible if BOTH tool_id differs AND zero domains overlap
    if not same_tool_id and not overlap_domains:
        return None, False, 0.0, [], []

    deltas: list[str] = []
    warnings: list[str] = []
    if not same_domains:
        deltas.append(f"domains: query={sorted(q_domains)} vs episode={sorted(e_domains)}")
        warnings.append("Domain mismatch: analogy does NOT imply cross-domain validity.")
    if not same_tool_id:
        deltas.append(f"tool_id: query={query.tool_id} vs episode={episode_context['tool_id']}")
        warnings.append("Different tool_id: execution semantics may differ.")
    if not same_tool_ver:
        deltas.append(f"tool_version: query={query.tool_version} vs episode={episode_context['tool_version']}")
        warnings.append("Different tool_version: metric calibration may shift across versions.")
    if not same_schema:
        deltas.append("feature_schema_signature differs between query and episode")
        warnings.append("Feature schema differs: analogy cannot be treated as exact equivalence.")
    if not compatible_constraints:
        missing = sorted(q_constraints - e_constraints)
        deltas.append(f"missing_constraints_in_episode: {missing}")
        warnings.append(f"Episode did not enforce required query constraints: {missing}.")

    # Deterministic bounded similarity score strictly < 1.0 for analogy
    domain_jaccard = len(overlap_domains) / float(len(q_domains | e_domains)) if (q_domains | e_domains) else 0.0
    score = (
        0.40 * domain_jaccard
        + (0.25 if same_tool_id else 0.0)
        + (0.10 if same_tool_ver else 0.0)
        + (0.15 if same_schema else 0.0)
        + (0.09 if compatible_constraints else 0.0)
    )
    score = round(min(0.99, max(0.05, score)), 6)
    return "PARTIAL_CONTEXT_ANALOGY", False, score, deltas, warnings


def _load_unresolved_high_contradictions_on_conn(
    conn: sqlite3.Connection, *, project_id: str
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT d.contradiction_id, d.initial_contradiction_digest, d.target_hypothesis_id,
               d.contradiction_kind, d.severity, d.episode_a_id, d.episode_b_id
        FROM w6_contradiction_detections AS d
        LEFT JOIN w6_contradiction_resolutions AS r
          ON r.contradiction_id = d.contradiction_id
        WHERE d.project_id = ? AND d.severity = 'HIGH' AND r.contradiction_id IS NULL
        ORDER BY d.contradiction_id ASC
        """,
        (project_id,),
    ).fetchall()
    return [
        {
            "contradiction_id": str(r[0]),
            "contradiction_digest": str(r[1]),
            "target_hypothesis_id": str(r[2]),
            "contradiction_kind": str(r[3]),
            "severity": str(r[4]),
            "episode_a_id": str(r[5]),
            "episode_b_id": str(r[6]),
        }
        for r in rows
    ]


class ExperienceRetriever:
    """Project-isolated deterministic context-aware retriever enforcing W6-I01, W6-I06, and W6-12."""

    def __init__(
        self,
        *,
        memory_index: EvidenceMemoryIndex,
        allowed_projects: frozenset[str],
        clock: Callable[[], str] | None = None,
    ) -> None:
        if not allowed_projects:
            raise ValueError("allowed_projects must be non-empty")
        self._idx = memory_index
        self._allowed_projects = frozenset(allowed_projects)
        self._clock = clock or _utc_now_iso

    def retrieve(self, *, retrieval_id: str, query: ExperienceQueryContext) -> dict[str, Any]:
        """Atomically verify memory integrity & signatures and return Draft 2020-12 `ExperienceRetrievalResult v1`."""
        rid = _validate_w6_id(retrieval_id, "retrieval_id")
        proj = _validate_nonempty_trimmed(query.project_id, "query.project_id")
        if proj not in self._allowed_projects:
            raise PermissionError(f"w6_project_isolation_violation: project {proj!r} not in allowed_projects")
        if not query.domains or not set(query.domains).issubset(VALID_W6_DOMAINS):
            raise ValueError(f"invalid query.domains: {query.domains!r}")
        _validate_nonempty_trimmed(query.tool_id, "query.tool_id")
        _validate_nonempty_trimmed(query.tool_version, "query.tool_version")
        _validate_lower_hex(query.feature_schema_signature, _SHA256_LOWER_RE, "query.feature_schema_signature")
        if query.target_hypothesis_id is not None:
            _validate_node_id(query.target_hypothesis_id, "query.target_hypothesis_id")

        now_iso = self._clock()
        _parse_iso_utc(now_iso, "clock_now")

        query_ctx_doc = {
            "project_id": proj,
            "domains": sorted(set(query.domains)),
            "constraints": sorted(set(query.constraints)),
            "tool_id": query.tool_id,
            "tool_version": query.tool_version,
            "feature_schema_signature": query.feature_schema_signature,
            "target_hypothesis_id": query.target_hypothesis_id,
        }
        query_digest = jcs_sha256(query_ctx_doc)

        with self._idx.memory_store._verified_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                verified_recs = self._idx._load_verified_records_on_conn(conn, project_id=proj, now_iso=now_iso)
                high_contras = _load_unresolved_high_contradictions_on_conn(conn, project_id=proj)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        # Map episode_id & hypothesis_id -> unresolved HIGH contradiction IDs
        ep_to_high: dict[str, set[str]] = {}
        hyp_to_high: dict[str, set[str]] = {}
        for hc in high_contras:
            cid = hc["contradiction_id"]
            ep_to_high.setdefault(hc["episode_a_id"], set()).add(cid)
            ep_to_high.setdefault(hc["episode_b_id"], set()).add(cid)
            hyp_to_high.setdefault(hc["target_hypothesis_id"], set()).add(cid)

        matches: list[dict[str, Any]] = []
        excluded_incompatible = 0
        exact_verified_count = 0

        for rec in verified_recs:
            if not query.include_operational_failures and rec["is_operational_failure"]:
                continue
            if query.target_hypothesis_id is not None and rec["target_hypothesis_id"] != query.target_hypothesis_id:
                excluded_incompatible += 1
                continue

            tier, equiv, sim_score, deltas, warnings = _classify_context_match(
                query=query,
                episode_context=rec["episode"]["context_profile"],
            )
            if tier is None:
                excluded_incompatible += 1
                continue

            ep_id = str(rec["episode_id"])
            ep_high_ids = sorted(ep_to_high.get(ep_id, set()) | hyp_to_high.get(str(rec["target_hypothesis_id"]), set()))
            if rec["is_operational_failure"]:
                warnings = list(warnings) + ["Operational failure record: MUST NOT be treated as scientific refutation."]
            elif rec["is_negative_experience"]:
                warnings = list(warnings) + [f"Scientific negative experience ({rec['failure_category']}): honor anti-repeat discipline."]
            if ep_high_ids:
                warnings = list(warnings) + [f"Unresolved HIGH contradiction(s) active: {ep_high_ids}."]

            if tier == "EXACT_CONTEXT_MATCH" and rec["epistemic_class"] == "verified_execution_evidence":
                exact_verified_count += 1

            matches.append(
                {
                    "episode_id": ep_id,
                    "episode_digest": str(rec["episode_digest"]),
                    "epistemic_class": str(rec["epistemic_class"]),
                    "match_tier": tier,
                    "equivalence_claim": equiv,
                    "similarity_score": sim_score,
                    "context_deltas": deltas,
                    "applicability_warnings": warnings,
                    "provenance_digest": str(rec["provenance_digest"]),
                    "is_negative_experience": bool(rec["is_negative_experience"]),
                    "is_operational_failure": bool(rec["is_operational_failure"]),
                    "unresolved_high_contradiction_ids": ep_high_ids,
                }
            )

        # Deterministic ordering: EXACT_CONTEXT_MATCH first, then highest similarity, then episode_id
        matches.sort(
            key=lambda m: (
                0 if m["match_tier"] == "EXACT_CONTEXT_MATCH" else 1,
                -float(m["similarity_score"]),
                str(m["episode_id"]),
            )
        )

        surfaced_high = [
            {
                "contradiction_id": hc["contradiction_id"],
                "contradiction_digest": hc["contradiction_digest"],
                "target_hypothesis_id": hc["target_hypothesis_id"],
                "contradiction_kind": hc["contradiction_kind"],
                "severity": "HIGH",
            }
            for hc in high_contras
            if query.target_hypothesis_id is None or hc["target_hypothesis_id"] == query.target_hypothesis_id
        ]

        insufficient = exact_verified_count == 0 or bool(surfaced_high)
        core = {
            "contract": "factory.w6.experience-retrieval-result",
            "contract_version": 1,
            "retrieval_id": rid,
            "project_id": proj,
            "query_context_digest": query_digest,
            "matches": matches,
            "excluded_incompatible_count": excluded_incompatible,
            "unresolved_high_contradictions": surfaced_high,
            "insufficient_evidence": insufficient,
            "retrieved_at": now_iso,
        }
        full = {**core, "retrieval_digest": jcs_sha256(core)}
        return validate_w6b_contract(full, schema_key="factory.w6.experience-retrieval-result")


# ---------------------------------------------------------------------------
# 4. Non-Destructive ContradictionEngine & Atomic CAS Outbox Sync (W6-11, W6-12)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class W6GraphSyncDeliveryReport:
    """Result of idempotent atomic CAS delivery of pending `W6MemoryStore` outbox commands to `W6ExperienceStore`."""

    project_id: str
    delivered_count: int
    skipped_superseded_count: int
    remaining_pending_count: int


def _windows_overlap(rec_a: Mapping[str, Any], rec_b: Mapping[str, Any]) -> tuple[bool, bool, str | None]:
    """Check chronological windows of two indexed episodes.

    Returns `(windows_overlap, has_strictly_non_overlapping_windows, earlier_label)` where `earlier_label` is
    `'A'` if A strictly precedes B, `'B'` if B strictly precedes A, else `None`.
    """
    da = rec_a.get("diagnostics") or {}
    db = rec_b.get("diagnostics") or {}
    ws_a, we_a = da.get("window_start"), da.get("window_end")
    ws_b, we_b = db.get("window_start"), db.get("window_end")
    if not (ws_a and we_a and ws_b and we_b):
        return True, False, None
    sa = _parse_iso_utc(str(ws_a), "a.window_start")
    ea = _parse_iso_utc(str(we_a), "a.window_end")
    sb = _parse_iso_utc(str(ws_b), "b.window_start")
    eb = _parse_iso_utc(str(we_b), "b.window_end")
    if ea < sb:
        return False, True, "A"
    if eb < sa:
        return False, True, "B"
    return True, False, None


def _compare_episode_contexts(
    ep_a: Mapping[str, Any], ep_b: Mapping[str, Any], *, windows_overlap: bool
) -> tuple[bool, dict[str, Any], list[str]]:
    cp_a = ep_a["context_profile"]
    cp_b = ep_b["context_profile"]
    dom_a = set(str(d) for d in cp_a["domains"])
    dom_b = set(str(d) for d in cp_b["domains"])
    con_a = set(str(c) for c in cp_a["constraints"])
    con_b = set(str(c) for c in cp_b["constraints"])

    same_domains = dom_a == dom_b
    same_tool_id = str(cp_a["tool_id"]) == str(cp_b["tool_id"])
    same_tool_ver = str(cp_a["tool_version"]) == str(cp_b["tool_version"])
    same_schema = str(cp_a["feature_schema_signature"]) == str(cp_b["feature_schema_signature"])
    compat_constraints = con_a.issubset(con_b) or con_b.issubset(con_a)
    is_exact = same_domains and same_tool_id and same_tool_ver and same_schema and compat_constraints

    deltas: list[str] = []
    if not same_domains:
        deltas.append(f"domains: {sorted(dom_a)} vs {sorted(dom_b)}")
    if not same_tool_id:
        deltas.append(f"tool_id: {cp_a['tool_id']} vs {cp_b['tool_id']}")
    if not same_tool_ver:
        deltas.append(f"tool_version: {cp_a['tool_version']} vs {cp_b['tool_version']}")
    if not same_schema:
        deltas.append("feature_schema_signature differs")
    if not compat_constraints:
        deltas.append(f"constraints: {sorted(con_a)} vs {sorted(con_b)}")
    if not windows_overlap:
        deltas.append("non_overlapping_chronological_windows")

    overlap_obj = {
        "domains_overlap": sorted(dom_a & dom_b),
        "same_tool_id": same_tool_id,
        "same_tool_version": same_tool_ver,
        "same_feature_schema": same_schema,
        "compatible_constraints": compat_constraints,
        "temporal_windows_overlap": windows_overlap,
    }
    return is_exact, overlap_obj, deltas


class ContradictionEngine:
    """Deterministic, non-destructive 4-kind Contradiction Engine with append-only outbox & atomic CAS graph sync."""

    def __init__(
        self,
        *,
        memory_index: EvidenceMemoryIndex,
        allowed_projects: frozenset[str],
        actor_id: str = "W6-CONTRADICTION-ENGINE-1",
        numeric_conflict_threshold: float = 0.15,
        drift_threshold: float = 0.10,
        high_drift_threshold: float = 0.20,
        min_holdout_count: int = 4,
        clock: Callable[[], str] | None = None,
    ) -> None:
        if not allowed_projects:
            raise ValueError("allowed_projects must be non-empty")
        self._idx = memory_index
        self._mem = memory_index.memory_store
        self._exp = memory_index.experience_store
        self._allowed_projects = frozenset(allowed_projects)
        self._actor_id = validate_canonical_agent_id(actor_id, "actor_id", forbid_placeholders=True)
        self._num_thresh = float(_validate_finite_num(numeric_conflict_threshold, "numeric_conflict_threshold", allow_zero=False))
        self._drift_thresh = float(_validate_finite_num(drift_threshold, "drift_threshold", allow_zero=False))
        self._high_drift_thresh = float(_validate_finite_num(high_drift_threshold, "high_drift_threshold", allow_zero=False))
        if self._high_drift_thresh < self._drift_thresh:
            raise ValueError("high_drift_threshold must be >= drift_threshold")
        if not isinstance(min_holdout_count, int) or isinstance(min_holdout_count, bool) or min_holdout_count < 1:
            raise ValueError("min_holdout_count must be positive int")
        self._min_holdout = min_holdout_count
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

    def _read_existing_graph_node_status(self, *, project_id: str, node_id: str) -> str:
        """Read current status of an existing node in `W6ExperienceStore` (fail-closed if node does not exist!)."""
        with _LINUX_FD_OPEN_LOCK:
            self._exp.verify_integrity(project_id=project_id)
            conn = self._exp._connect_verified()
            try:
                row = conn.execute(
                    "SELECT status FROM w6_hypothesis_nodes WHERE project_id = ? AND node_id = ?",
                    (project_id, node_id),
                ).fetchone()
                if row is None:
                    raise PermissionError(
                        f"w6_contradiction_target_node_not_found: node {node_id!r} does not exist in project {project_id!r}"
                    )
                return str(row[0])
            finally:
                conn.close()

    @staticmethod
    def _find_current_cycle_pre_contested_status(
        conn: sqlite3.Connection, *, project_id: str, target_node_id: str
    ) -> str | None:
        """Return the authoritative `pre_contested_status` strictly for the CURRENT active contested cycle.

        A contested cycle begins strictly AFTER the latest `RESTORE_HYPOTHESIS_STATUS` outbox event for
        `(project_id, target_node_id)`. Historical `MARK_HYPOTHESIS_CONTESTED` events from any prior completed
        cycle, or stale `SKIPPED_SUPERSEDED_STATE` commands, are NEVER reused.
        """
        boundary_row = conn.execute(
            """
            SELECT COALESCE(MAX(rowid), 0)
            FROM w6_graph_sync_outbox_log
            WHERE project_id = ? AND target_node_id = ? AND command_type = 'RESTORE_HYPOTHESIS_STATUS'
            """,
            (project_id, target_node_id),
        ).fetchone()
        last_restore_rowid = int(boundary_row[0]) if boundary_row is not None else 0

        # Priority 1: A DELIVERED MARK_HYPOTHESIS_CONTESTED in the CURRENT cycle that actually performed
        # an atomic `X -> CONTESTED` transition (using the rebased status if CAS rebase occurred!).
        delivered_row = conn.execute(
            """
            SELECT pre_contested_status
            FROM w6_graph_sync_outbox_log
            WHERE project_id = ? AND target_node_id = ?
              AND rowid > ?
              AND command_type = 'MARK_HYPOTHESIS_CONTESTED'
              AND event_kind = 'DELIVERED'
              AND note LIKE 'Atomic CAS % -> CONTESTED%'
              AND pre_contested_status NOT IN ('CONTESTED', 'SUPERSEDED', 'REFUTED')
            ORDER BY rowid DESC LIMIT 1
            """,
            (project_id, target_node_id, last_restore_rowid),
        ).fetchone()
        if delivered_row is not None:
            return str(delivered_row[0])

        # Priority 2: If no MARK was delivered yet in THIS current cycle (e.g. delayed delivery / sync_graph=False),
        # consult ONLY a non-skipped ENQUEUED MARK strictly within THIS current cycle (`rowid > last_restore_rowid`).
        pending_row = conn.execute(
            """
            SELECT enq.pre_contested_status
            FROM w6_graph_sync_outbox_log AS enq
            WHERE enq.project_id = ? AND enq.target_node_id = ?
              AND enq.rowid > ?
              AND enq.command_type = 'MARK_HYPOTHESIS_CONTESTED'
              AND enq.event_kind = 'ENQUEUED'
              AND enq.pre_contested_status NOT IN ('CONTESTED', 'SUPERSEDED', 'REFUTED')
              AND NOT EXISTS (
                  SELECT 1 FROM w6_graph_sync_outbox_log AS sk
                  WHERE sk.command_id = enq.command_id AND sk.event_kind = 'SKIPPED_SUPERSEDED_STATE'
              )
            ORDER BY enq.rowid DESC LIMIT 1
            """,
            (project_id, target_node_id, last_restore_rowid),
        ).fetchone()
        if pending_row is not None:
            return str(pending_row[0])
        return None

    def _deliver_single_outbox_command_atomic_cas(
        self,
        *,
        project_id: str,
        command_id: str,
        command_type: str,
        target_node_id: str,
        contradiction_id: str,
        pre_contested_status: str,
        target_status: str,
    ) -> tuple[str, str, str]:
        """Deliver a single outbox command to `W6ExperienceStore` via TRUE atomic CAS inside `run_atomic_event_tx()`.

        Zero edits to `w6_episode_graph.py`! Runs `_verify_integrity_on_conn()`, checks target node existence,
        evaluates strict atomic CAS against BOTH `MARK_HYPOTHESIS_CONTESTED` (must match expected
        `pre_contested_status` or fail-closed with `CAS_MISMATCH_REBASE` so newer statuses like `VERIFIED` are
        never lost!) AND `RESTORE_HYPOTHESIS_STATUS` (must still be `CONTESTED`), and appends a hash-chained
        `GRAPH_UPDATE_NODE_STATUS` event strictly inside ONE `BEGIN IMMEDIATE` transaction on `W6ExperienceStore`.
        """
        def _prepare_graph_cas(conn: sqlite3.Connection) -> _AtomicEventPlan | tuple[None, tuple[str, str, str]]:
            self._exp._verify_integrity_on_conn(conn, project_id=project_id)
            row = conn.execute(
                "SELECT statement, status, created_at, updated_at FROM w6_hypothesis_nodes WHERE project_id = ? AND node_id = ?",
                (project_id, target_node_id),
            ).fetchone()
            if row is None:
                raise PermissionError(
                    f"w6_contradiction_target_node_not_found: node {target_node_id!r} does not exist in project {project_id!r}"
                )
            stmt, cur_status, created_at, _ = str(row[0]), str(row[1]), str(row[2]), str(row[3])

            if command_type not in ("MARK_HYPOTHESIS_CONTESTED", "RESTORE_HYPOTHESIS_STATUS"):
                raise ValueError(f"unsupported outbox command_type: {command_type!r}")

            expected_prior = pre_contested_status if command_type == "MARK_HYPOTHESIS_CONTESTED" else "CONTESTED"
            # Timestamp-independent deterministic CAS idempotency key bound strictly to this exact command & transition
            idem_key = hashlib.sha256(
                f"{project_id}|CAS|{command_id}|{command_type}|{target_node_id}|{expected_prior}->{target_status}".encode("utf-8")
            ).hexdigest()

            # Two-store crash recovery check: distinguish an ALREADY-COMMITTED graph CAS event for THIS EXACT
            # command_id (crash after W6ExperienceStore commit, before W6MemoryStore DELIVERED write) from an
            # unrelated/external CONTESTED or changed state!
            prior_applied = conn.execute(
                """
                SELECT event_id, payload_json FROM w6_episode_events
                WHERE project_id = ? AND idempotency_key = ? AND transition_id = 'GRAPH_UPDATE_NODE_STATUS'
                """,
                (project_id, idem_key),
            ).fetchone()
            if prior_applied is not None:
                ev_id_prev = str(prior_applied[0])
                pl_prev = json.loads(str(prior_applied[1]))
                cm = pl_prev.get("cas_meta") if isinstance(pl_prev, dict) else None
                if (
                    not isinstance(cm, dict)
                    or str(cm.get("command_id")) != command_id
                    or str(cm.get("command_type")) != command_type
                    or str(cm.get("target_node_id")) != target_node_id
                    or str(cm.get("prior_status")) != expected_prior
                    or str(cm.get("new_status")) != target_status
                ):
                    raise PermissionError("w6_graph_cas_idempotency_metadata_mismatch")
                return None, (
                    "DELIVERED",
                    str(cm["prior_status"]),
                    f"Atomic CAS {cm['prior_status']} -> {cm['new_status']} for {contradiction_id} (recovered idempotent event {ev_id_prev})",
                )

            if command_type == "MARK_HYPOTHESIS_CONTESTED":
                if cur_status in ("SUPERSEDED", "REFUTED"):
                    return None, (
                        "SKIPPED_SUPERSEDED_STATE",
                        cur_status,
                        f"Preserved terminal/superseded status {cur_status}",
                    )
                if cur_status == "CONTESTED":
                    return None, (
                        "DELIVERED",
                        "CONTESTED",
                        "Node already CONTESTED (idempotent; did not transition)",
                    )
                # STRICT ATOMIC COMPARE-AND-SET ON MARK: never blindly overwrite a changed status (e.g. ACTIVE -> VERIFIED)!
                if cur_status != pre_contested_status:
                    return None, (
                        "CAS_MISMATCH_REBASE",
                        cur_status,
                        f"Atomic CAS mismatch on MARK: expected {pre_contested_status!r}, observed {cur_status!r}; rebase required",
                    )
                new_status = "CONTESTED"
            else:
                # STRICT ATOMIC COMPARE-AND-SET ON RESTORE: restore ONLY if current status is STILL 'CONTESTED'!
                if cur_status != "CONTESTED":
                    return None, (
                        "SKIPPED_SUPERSEDED_STATE",
                        cur_status,
                        f"Atomic CAS skipped restore to {target_status}: current node status is {cur_status!r} != 'CONTESTED'",
                    )
                if target_status in ("SUPERSEDED", "REFUTED", "CONTESTED"):
                    return None, (
                        "SKIPPED_SUPERSEDED_STATE",
                        cur_status,
                        f"Non-restorable prior status {target_status!r}",
                    )
                new_status = target_status

            now_iso = self._now()
            node_rec = {
                "project_id": project_id,
                "node_id": target_node_id,
                "statement": stmt,
                "status": new_status,
                "created_at": created_at,
                "updated_at": now_iso,
            }
            ev_id = f"WEV-{idem_key[:16].upper()}"

            def _apply_status(c: sqlite3.Connection) -> None:
                c.execute(
                    """
                    UPDATE w6_hypothesis_nodes
                    SET status = ?, updated_at = ?
                    WHERE project_id = ? AND node_id = ?
                    """,
                    (new_status, now_iso, project_id, target_node_id),
                )

            return _AtomicEventPlan(
                event_id=ev_id,
                project_id=project_id,
                episode_id=f"NODE:{target_node_id}",
                transition_id="GRAPH_UPDATE_NODE_STATUS",
                idempotency_key=idem_key,
                actor_id=self._actor_id,
                actor_role="contradiction_engine",
                occurred_at=now_iso,
                payload={
                    "node": node_rec,
                    "cas_meta": {
                        "command_id": command_id,
                        "command_type": command_type,
                        "contradiction_id": contradiction_id,
                        "target_node_id": target_node_id,
                        "prior_status": cur_status,
                        "new_status": new_status,
                    },
                },
                apply_fn=_apply_status,
                result=("DELIVERED", cur_status, f"Atomic CAS {cur_status} -> {new_status} for {contradiction_id}"),
            )

        with _linux_fd_guard():
            _, _, outcome = self._exp.run_atomic_event_tx(_prepare_graph_cas)
        return outcome

    def reconcile_pending_graph_sync(
        self, *, project_id: str, max_cas_rounds: int = 16
    ) -> W6GraphSyncDeliveryReport:
        """Idempotently deliver all `PENDING` outbox commands from `W6MemoryStore` to `W6ExperienceStore` via atomic CAS.

        If a `MARK_HYPOTHESIS_CONTESTED` command encounters an atomic CAS mismatch (e.g. a concurrent writer
        transitioned the node from `ACTIVE` to `VERIFIED`), the stale command is append-only closed as
        `SKIPPED_SUPERSEDED_STATE` and (if the contradiction is still unresolved) atomically rebased to a new
        `ENQUEUED` command capturing the observed status (`VERIFIED`) in the same `W6MemoryStore` transaction.
        """
        proj = self._check_project(project_id)
        if not isinstance(max_cas_rounds, int) or isinstance(max_cas_rounds, bool) or max_cas_rounds < 1:
            raise ValueError("max_cas_rounds must be a positive int")

        def _fetch_pending() -> list[dict[str, str]]:
            with self._mem._verified_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    self._mem._verify_integrity_on_conn(conn, project_id=proj)
                    rows = conn.execute(
                        """
                        SELECT enq.command_id, enq.command_type, enq.target_node_id, enq.contradiction_id,
                               enq.pre_contested_status, enq.target_status
                        FROM w6_graph_sync_outbox_log AS enq
                        WHERE enq.project_id = ? AND enq.event_kind = 'ENQUEUED'
                          AND NOT EXISTS (
                              SELECT 1 FROM w6_graph_sync_outbox_log AS done
                              WHERE done.command_id = enq.command_id
                                AND done.event_kind IN ('DELIVERED', 'SKIPPED_SUPERSEDED_STATE')
                          )
                        ORDER BY enq.rowid ASC
                        """,
                        (proj,),
                    ).fetchall()
                    conn.execute("COMMIT")
                    return [
                        {
                            "command_id": str(r[0]),
                            "command_type": str(r[1]),
                            "target_node_id": str(r[2]),
                            "contradiction_id": str(r[3]),
                            "pre_contested_status": str(r[4]),
                            "target_status": str(r[5]),
                        }
                        for r in rows
                    ]
                except Exception:
                    conn.execute("ROLLBACK")
                    raise

        delivered_cnt = 0
        skipped_cnt = 0

        for _round in range(max_cas_rounds):
            pending = _fetch_pending()
            if not pending:
                break

            for cmd in pending:
                delivery_status, observed_status, note = self._deliver_single_outbox_command_atomic_cas(
                    project_id=proj,
                    command_id=cmd["command_id"],
                    command_type=cmd["command_type"],
                    target_node_id=cmd["target_node_id"],
                    contradiction_id=cmd["contradiction_id"],
                    pre_contested_status=cmd["pre_contested_status"],
                    target_status=cmd["target_status"],
                )

                def _record_delivery(
                    conn: sqlite3.Connection,
                    _cmd: dict[str, str] = cmd,
                    _dstat: str = delivery_status,
                    _obs: str = observed_status,
                    _note: str = note,
                ) -> _AtomicMemoryPlan | tuple[None, None]:
                    self._mem._verify_integrity_on_conn(conn, project_id=proj)
                    already = conn.execute(
                        "SELECT 1 FROM w6_graph_sync_outbox_log WHERE command_id = ? AND event_kind IN ('DELIVERED', 'SKIPPED_SUPERSEDED_STATE')",
                        (_cmd["command_id"],),
                    ).fetchone()
                    if already is not None:
                        return None, None
                    now_iso = self._now()
                    cmd_id_str = _cmd["command_id"]
                    recorded_event_kind = "SKIPPED_SUPERSEDED_STATE" if _dstat == "CAS_MISMATCH_REBASE" else _dstat
                    recorded_pre = (
                        "CONTESTED"
                        if _cmd["command_type"] == "MARK_HYPOTHESIS_CONTESTED"
                        and recorded_event_kind == "DELIVERED"
                        and _obs == "CONTESTED"
                        else _cmd["pre_contested_status"]
                    )
                    oeid = f"OBX-{hashlib.sha256(f'{cmd_id_str}|{recorded_event_kind}'.encode('utf-8')).hexdigest()[:16].upper()}"
                    ob_rec = {
                        "outbox_event_id": oeid,
                        "command_id": _cmd["command_id"],
                        "event_kind": recorded_event_kind,
                        "command_type": _cmd["command_type"],
                        "project_id": proj,
                        "target_node_id": _cmd["target_node_id"],
                        "contradiction_id": _cmd["contradiction_id"],
                        "pre_contested_status": recorded_pre,
                        "target_status": _cmd["target_status"],
                        "note": _note,
                        "occurred_at": now_iso,
                    }

                    rebased_ob_rec: dict[str, Any] | None = None
                    if _dstat == "CAS_MISMATCH_REBASE" and _cmd["command_type"] == "MARK_HYPOTHESIS_CONTESTED":
                        # Only rebase if this contradiction is STILL unresolved and observed status is contestable
                        is_resolved = conn.execute(
                            "SELECT 1 FROM w6_contradiction_resolutions WHERE contradiction_id = ?",
                            (_cmd["contradiction_id"],),
                        ).fetchone()
                        if is_resolved is None and _obs not in ("SUPERSEDED", "REFUTED", "CONTESTED"):
                            attempt_cnt = int(
                                conn.execute(
                                    """
                                    SELECT COUNT(1) FROM w6_graph_sync_outbox_log
                                    WHERE project_id = ? AND contradiction_id = ?
                                      AND command_type = 'MARK_HYPOTHESIS_CONTESTED' AND event_kind = 'ENQUEUED'
                                    """,
                                    (proj, _cmd["contradiction_id"]),
                                ).fetchone()[0]
                            )
                            cid_str = _cmd["contradiction_id"]
                            rebase_cmd_id = f"CMD-CONTEST-{hashlib.sha256(f'{proj}|{cid_str}|MARK|REBASE|{attempt_cnt}|{_obs}'.encode('utf-8')).hexdigest()[:16].upper()}"
                            rebase_oeid = f"OBX-{hashlib.sha256(f'{rebase_cmd_id}|ENQUEUED'.encode('utf-8')).hexdigest()[:16].upper()}"
                            rebased_ob_rec = {
                                "outbox_event_id": rebase_oeid,
                                "command_id": rebase_cmd_id,
                                "event_kind": "ENQUEUED",
                                "command_type": "MARK_HYPOTHESIS_CONTESTED",
                                "project_id": proj,
                                "target_node_id": _cmd["target_node_id"],
                                "contradiction_id": _cmd["contradiction_id"],
                                "pre_contested_status": _obs,
                                "target_status": "CONTESTED",
                                "note": f"Rebased MARK_HYPOTHESIS_CONTESTED attempt={attempt_cnt} from {_cmd['pre_contested_status']} to {_obs}",
                                "occurred_at": now_iso,
                            }

                    payload: dict[str, Any] = {"outbox_event": ob_rec}
                    if rebased_ob_rec is not None:
                        payload["rebased_outbox_event"] = rebased_ob_rec
                    idem = hashlib.sha256(
                        f"{proj}|OUTBOX_DONE|{_cmd['command_id']}|{recorded_event_kind}|{rebased_ob_rec['command_id'] if rebased_ob_rec else ''}".encode("utf-8")
                    ).hexdigest()
                    ev_id = f"WMEV-{idem[:16].upper()}"

                    def _ins_ob(c: sqlite3.Connection) -> None:
                        for rec_item in (ob_rec, rebased_ob_rec):
                            if rec_item is None:
                                continue
                            c.execute(
                                """
                                INSERT INTO w6_graph_sync_outbox_log (
                                    outbox_event_id, command_id, event_kind, command_type, project_id,
                                    target_node_id, contradiction_id, pre_contested_status, target_status, note, occurred_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    rec_item["outbox_event_id"],
                                    rec_item["command_id"],
                                    rec_item["event_kind"],
                                    rec_item["command_type"],
                                    rec_item["project_id"],
                                    rec_item["target_node_id"],
                                    rec_item["contradiction_id"],
                                    rec_item["pre_contested_status"],
                                    rec_item["target_status"],
                                    rec_item["note"],
                                    rec_item["occurred_at"],
                                ),
                            )

                    return _AtomicMemoryPlan(
                        event_id=ev_id,
                        project_id=proj,
                        entity_id=_cmd["contradiction_id"],
                        transition_id=f"OUTBOX_{recorded_event_kind}",
                        idempotency_key=idem,
                        actor_id=self._actor_id,
                        actor_role="contradiction_engine",
                        occurred_at=now_iso,
                        payload=payload,
                        apply_fn=_ins_ob,
                        result=recorded_event_kind,
                    )

                _, _, recorded_kind = self._mem.run_atomic_memory_tx(_record_delivery)
                if recorded_kind == "DELIVERED":
                    delivered_cnt += 1
                elif recorded_kind == "SKIPPED_SUPERSEDED_STATE":
                    skipped_cnt += 1

        remaining = len(_fetch_pending())
        if remaining > 0:
            raise PermissionError(
                f"w6_graph_sync_cas_retry_exhausted: {remaining} pending outbox command(s) remained after {max_cas_rounds} rounds"
            )
        return W6GraphSyncDeliveryReport(
            project_id=proj,
            delivered_count=delivered_cnt,
            skipped_superseded_count=skipped_cnt,
            remaining_pending_count=remaining,
        )

    def detect_and_record(
        self,
        *,
        project_id: str,
        episode_a_id: str,
        episode_b_id: str,
        primary_metric: str = "holdout_f1",
        sync_graph: bool = True,
    ) -> list[dict[str, Any]]:
        """Atomically detect & record deterministic contradictions between two verified indexed episodes.

        Strictly excludes `CLOSED_OPERATIONAL_FAILURE`, abstains on insufficient data, deduplicates under
        concurrency inside `BEGIN IMMEDIATE`, and enqueues `MARK_HYPOTHESIS_CONTESTED` in the same tx for
        `HIGH` contradictions (delivered via atomic CAS when `sync_graph=True`).
        """
        proj = self._check_project(project_id)
        ea_in = _validate_w6_id(episode_a_id, "episode_a_id")
        eb_in = _validate_w6_id(episode_b_id, "episode_b_id")
        if ea_in == eb_in:
            return []

        now_iso = self._now()

        # First verify & load both indexed episodes under BEGIN IMMEDIATE to decide whether target node must be checked
        def _inspect_pair() -> tuple[dict[str, Any], dict[str, Any], list[tuple[str, str, dict[str, Any] | None, dict[str, Any], list[str]]]]:
            with self._mem._verified_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    self._mem._verify_integrity_on_conn(conn, project_id=proj)
                    r1 = conn.execute(
                        "SELECT project_id, indexed_record_json FROM w6_indexed_episodes WHERE episode_id = ?", (ea_in,)
                    ).fetchone()
                    r2 = conn.execute(
                        "SELECT project_id, indexed_record_json FROM w6_indexed_episodes WHERE episode_id = ?", (eb_in,)
                    ).fetchone()
                    if r1 is None or r2 is None:
                        raise KeyError("w6_contradiction_indexed_episode_not_found")
                    if str(r1[0]) != proj or str(r2[0]) != proj:
                        raise PermissionError("w6_project_isolation_violation: episode belongs to another project")
                    rec1 = self._idx.verify_indexed_record(json.loads(str(r1[1])), project_id=proj, now_iso=now_iso)
                    rec2 = self._idx.verify_indexed_record(json.loads(str(r2[1])), project_id=proj, now_iso=now_iso)
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise

            # Canonical deterministic ordering (prevents duplicate mirror contradictions (A,B) vs (B,A))
            if (rec1["episode_id"], rec1["episode_digest"]) <= (rec2["episode_id"], rec2["episode_digest"]):
                rec_a, rec_b = rec1, rec2
            else:
                rec_a, rec_b = rec2, rec1

            # Hard exclusion: operational failures & non-eligible episodes NEVER trigger scientific contradictions!
            if not rec_a.get("eligible_for_contradictions") or not rec_b.get("eligible_for_contradictions"):
                return rec_a, rec_b, []
            if rec_a["is_operational_failure"] or rec_b["is_operational_failure"]:
                return rec_a, rec_b, []
            if rec_a["target_hypothesis_id"] != rec_b["target_hypothesis_id"]:
                return rec_a, rec_b, []

            diag_a = rec_a.get("diagnostics") or {}
            diag_b = rec_b.get("diagnostics") or {}
            win_overlap, strict_non_overlap, earlier_label = _windows_overlap(rec_a, rec_b)
            is_exact, overlap_obj, deltas = _compare_episode_contexts(
                rec_a["episode"], rec_b["episode"], windows_overlap=win_overlap
            )

            hc_a = int(diag_a.get("holdout_count", 0))
            hc_b = int(diag_b.get("holdout_count", 0))
            sufficient_samples = hc_a >= self._min_holdout and hc_b >= self._min_holdout

            val_a = (diag_a.get("metrics") or {}).get(primary_metric)
            val_b = (diag_b.get("metrics") or {}).get(primary_metric)
            has_metric = isinstance(val_a, (int, float)) and isinstance(val_b, (int, float))

            opposing_polarity = (
                (rec_a["outcome_status"] == "VERIFIED_POSITIVE" and rec_b["outcome_status"] == "SCIENTIFIC_REFUTED")
                or (rec_b["outcome_status"] == "VERIFIED_POSITIVE" and rec_a["outcome_status"] == "SCIENTIFIC_REFUTED")
            )

            detected: list[tuple[str, str, dict[str, Any] | None, dict[str, Any], list[str]]] = []

            # 1. POLARITY_REVERSAL (HIGH): EXACT_CONTEXT_MATCH + opposing outcomes (VERIFIED_POSITIVE vs CLOSED_REFUTED)
            if is_exact and opposing_polarity and win_overlap:
                md = (
                    {
                        "metric_name": primary_metric,
                        "value_a": round(float(val_a), 6),
                        "value_b": round(float(val_b), 6),
                        "abs_delta": round(abs(float(val_a) - float(val_b)), 6),
                        "threshold": self._num_thresh,
                    }
                    if has_metric
                    else None
                )
                detected.append(("POLARITY_REVERSAL", "HIGH", md, overlap_obj, deltas))

            # 2. DIRECT_NUMERIC_CONFLICT (HIGH): EXACT_CONTEXT_MATCH + overlapping windows + sufficient samples + |vA - vB| > threshold
            if is_exact and win_overlap and sufficient_samples and has_metric:
                abs_d = round(abs(float(val_a) - float(val_b)), 6)
                if abs_d > self._num_thresh:
                    md = {
                        "metric_name": primary_metric,
                        "value_a": round(float(val_a), 6),
                        "value_b": round(float(val_b), 6),
                        "abs_delta": abs_d,
                        "threshold": self._num_thresh,
                    }
                    detected.append(("DIRECT_NUMERIC_CONFLICT", "HIGH", md, overlap_obj, deltas))

            # 3. DOMAIN_BOUNDARY_CONFLICT (MEDIUM): Distinct domains (not exact), same tool & schema, opposing polarity OR large numeric gap
            dom_a = set(str(d) for d in rec_a["episode"]["context_profile"]["domains"])
            dom_b = set(str(d) for d in rec_b["episode"]["context_profile"]["domains"])
            if (
                dom_a != dom_b
                and overlap_obj["same_tool_id"]
                and overlap_obj["same_feature_schema"]
                and sufficient_samples
            ):
                large_gap = has_metric and round(abs(float(val_a) - float(val_b)), 6) > self._num_thresh
                if opposing_polarity or large_gap:
                    md = (
                        {
                            "metric_name": primary_metric,
                            "value_a": round(float(val_a), 6),
                            "value_b": round(float(val_b), 6),
                            "abs_delta": round(abs(float(val_a) - float(val_b)), 6),
                            "threshold": self._num_thresh,
                        }
                        if has_metric
                        else None
                    )
                    detected.append(("DOMAIN_BOUNDARY_CONFLICT", "MEDIUM", md, overlap_obj, deltas))

            # 4. TEMPORAL_DRIFT_CONFLICT (MEDIUM or HIGH): EXACT_CONTEXT_MATCH + strictly non-overlapping chronological windows + degradation > drift_threshold
            if is_exact and strict_non_overlap and sufficient_samples and has_metric and earlier_label in ("A", "B"):
                v_earlier = float(val_a) if earlier_label == "A" else float(val_b)
                v_later = float(val_b) if earlier_label == "A" else float(val_a)
                # Higher is better for holdout_f1; lower is better for brier_score
                degradation = (v_later - v_earlier) if primary_metric == "brier_score" else (v_earlier - v_later)
                degradation_r = round(degradation, 6)
                if degradation_r > self._drift_thresh:
                    sev = "HIGH" if degradation_r > self._high_drift_thresh else "MEDIUM"
                    md = {
                        "metric_name": primary_metric,
                        "value_a": round(float(val_a), 6),
                        "value_b": round(float(val_b), 6),
                        "abs_delta": round(abs(float(val_a) - float(val_b)), 6),
                        "threshold": self._drift_thresh,
                    }
                    detected.append(("TEMPORAL_DRIFT_CONFLICT", sev, md, overlap_obj, deltas))

            return rec_a, rec_b, detected

        rec_a, rec_b, detected_specs = _inspect_pair()
        if not detected_specs:
            return []

        target_hyp = str(rec_a["target_hypothesis_id"])
        # If any HIGH contradiction is detected, verify target hypothesis node ALREADY EXISTS in W6ExperienceStore!
        has_high = any(sev == "HIGH" for _, sev, _, _, _ in detected_specs)
        node_status_snapshot: str | None = None
        if has_high:
            node_status_snapshot = self._read_existing_graph_node_status(project_id=proj, node_id=target_hyp)

        recorded: list[dict[str, Any]] = []
        for c_kind, sev, metric_delta, overlap_obj, deltas in detected_specs:
            dedup_key = hashlib.sha256(
                f"{proj}|{target_hyp}|{c_kind}|{rec_a['episode_digest']}|{rec_b['episode_digest']}".encode("utf-8")
            ).hexdigest()
            cid = f"WCONTRA-{dedup_key[:16].upper()}"

            def _prepare_detect(
                conn: sqlite3.Connection,
                _c_kind: str = c_kind,
                _sev: str = sev,
                _md: dict[str, Any] | None = metric_delta,
                _ov: dict[str, Any] = overlap_obj,
                _deltas: list[str] = deltas,
                _dedup: str = dedup_key,
                _cid: str = cid,
            ) -> _AtomicMemoryPlan | tuple[None, dict[str, Any]]:
                self._mem._verify_integrity_on_conn(conn, project_id=proj)
                existing_row = conn.execute(
                    "SELECT detection_json FROM w6_contradiction_detections WHERE dedup_key = ?",
                    (_dedup,),
                ).fetchone()
                if existing_row is not None:
                    return None, json.loads(str(existing_row[0]))

                det_now = self._now()
                core = {
                    "contract": "factory.w6.contradiction-record",
                    "contract_version": 1,
                    "contradiction_id": _cid,
                    "project_id": proj,
                    "target_hypothesis_id": target_hyp,
                    "contradiction_kind": _c_kind,
                    "severity": _sev,
                    "episode_a_id": str(rec_a["episode_id"]),
                    "episode_a_digest": str(rec_a["episode_digest"]),
                    "episode_b_id": str(rec_b["episode_id"]),
                    "episode_b_digest": str(rec_b["episode_digest"]),
                    "context_overlap": _ov,
                    "context_deltas": list(_deltas),
                    "metric_delta": _md,
                    "resolution_status": "UNRESOLVED",
                    "resolution_evidence_episode_id": None,
                    "resolution_evidence_episode_digest": None,
                    "resolution_rationale": None,
                    "resolved_at": None,
                    "detected_at": det_now,
                }
                full_doc = validate_w6b_contract(
                    {**core, "contradiction_digest": jcs_sha256(core)},
                    schema_key="factory.w6.contradiction-record",
                )
                det_json = json.dumps(full_doc, sort_keys=True, separators=(",", ":"), allow_nan=False)

                ob_rec: dict[str, Any] | None = None
                if _sev == "HIGH":
                    # Strictly scope pre_contested_status to the CURRENT active unresolved contested cycle!
                    # NEVER reuse a historical pre_contested_status from a completed prior cycle.
                    if node_status_snapshot == "CONTESTED":
                        active_unresolved_high = int(
                            conn.execute(
                                """
                                SELECT COUNT(1)
                                FROM w6_contradiction_detections AS d
                                LEFT JOIN w6_contradiction_resolutions AS r
                                  ON r.contradiction_id = d.contradiction_id
                                WHERE d.project_id = ? AND d.target_hypothesis_id = ?
                                  AND d.severity = 'HIGH' AND r.contradiction_id IS NULL
                                """,
                                (proj, target_hyp),
                            ).fetchone()[0]
                        )
                        active_pre = (
                            self._find_current_cycle_pre_contested_status(
                                conn, project_id=proj, target_node_id=target_hyp
                            )
                            if active_unresolved_high > 0
                            else None
                        )
                        pre_status = active_pre if active_pre is not None else "CONTESTED"
                    else:
                        pre_status = str(node_status_snapshot or "ACTIVE")

                    cmd_id = f"CMD-CONTEST-{hashlib.sha256(f'{proj}|{_cid}|MARK'.encode('utf-8')).hexdigest()[:16].upper()}"
                    oeid = f"OBX-{hashlib.sha256(f'{cmd_id}|ENQUEUED'.encode('utf-8')).hexdigest()[:16].upper()}"
                    ob_rec = {
                        "outbox_event_id": oeid,
                        "command_id": cmd_id,
                        "event_kind": "ENQUEUED",
                        "command_type": "MARK_HYPOTHESIS_CONTESTED",
                        "project_id": proj,
                        "target_node_id": target_hyp,
                        "contradiction_id": _cid,
                        "pre_contested_status": pre_status,
                        "target_status": "CONTESTED",
                        "note": f"Enqueue MARK_HYPOTHESIS_CONTESTED for {_cid}",
                        "occurred_at": det_now,
                    }

                payload: dict[str, Any] = {
                    "contradiction_detection": {"dedup_key": _dedup, "record": full_doc},
                }
                if ob_rec is not None:
                    payload["outbox_event"] = ob_rec

                idem = hashlib.sha256(f"{proj}|DETECT|{_dedup}".encode("utf-8")).hexdigest()
                ev_id = f"WMEV-{idem[:16].upper()}"

                def _apply_det(c: sqlite3.Connection) -> None:
                    c.execute(
                        """
                        INSERT INTO w6_contradiction_detections (
                            contradiction_id, project_id, target_hypothesis_id, contradiction_kind, severity,
                            dedup_key, episode_a_id, episode_a_digest, episode_b_id, episode_b_digest,
                            initial_contradiction_digest, detection_json, detected_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            _cid,
                            proj,
                            target_hyp,
                            _c_kind,
                            _sev,
                            _dedup,
                            full_doc["episode_a_id"],
                            full_doc["episode_a_digest"],
                            full_doc["episode_b_id"],
                            full_doc["episode_b_digest"],
                            full_doc["contradiction_digest"],
                            det_json,
                            det_now,
                        ),
                    )
                    if ob_rec is not None:
                        c.execute(
                            """
                            INSERT INTO w6_graph_sync_outbox_log (
                                outbox_event_id, command_id, event_kind, command_type, project_id,
                                target_node_id, contradiction_id, pre_contested_status, target_status, note, occurred_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                ob_rec["outbox_event_id"],
                                ob_rec["command_id"],
                                ob_rec["event_kind"],
                                ob_rec["command_type"],
                                ob_rec["project_id"],
                                ob_rec["target_node_id"],
                                ob_rec["contradiction_id"],
                                ob_rec["pre_contested_status"],
                                ob_rec["target_status"],
                                ob_rec["note"],
                                ob_rec["occurred_at"],
                            ),
                        )

                return _AtomicMemoryPlan(
                    event_id=ev_id,
                    project_id=proj,
                    entity_id=_cid,
                    transition_id=f"CONTRADICTION_DETECT_{_c_kind}",
                    idempotency_key=idem,
                    actor_id=self._actor_id,
                    actor_role="contradiction_engine",
                    occurred_at=det_now,
                    payload=payload,
                    apply_fn=_apply_det,
                    result=full_doc,
                )

            _, _, rec_doc = self._mem.run_atomic_memory_tx(_prepare_detect)
            recorded.append(rec_doc)

        if has_high and sync_graph:
            self.reconcile_pending_graph_sync(project_id=proj)

        return recorded

    def resolve_contradiction(
        self,
        *,
        project_id: str,
        contradiction_id: str,
        resolution_status: str,
        resolving_episode_id: str,
        resolution_rationale: str,
        # Required for RESOLVED_BY_DISCRIMINATING_EXPERIMENT (full W6-I04 + full W5 Receipt DAG verification!)
        experiment_spec: Mapping[str, Any] | None = None,
        execution_authorization: Mapping[str, Any] | None = None,
        telemetry_envelope: Mapping[str, Any] | None = None,
        execution_receipt: Mapping[str, Any] | None = None,
        raw_provenance_receipt: str | None = None,
        expected_input_digest: str | None = None,
        input_artifacts: Mapping[str, bytes] | None = None,
        output_artifacts: Mapping[str, bytes] | None = None,
        expected_attestor_id: str = "W5-ATTESTOR-1",
        sync_graph: bool = True,
    ) -> dict[str, Any]:
        """Non-destructively resolve a contradiction (appends to `w6_contradiction_resolutions`; never mutates history).

        - `RESOLVED_BY_DISCRIMINATING_EXPERIMENT` enforces FULL `verify_preregistration_before_execution()` AND
          FULL `verify_execution_receipt_dag()` + `verify_outcome_provenance()` + `EXACT_CONTEXT_MATCH` +
          new distinct `(execution_id, output_digest)`.
        - `SCOPED_TO_DISTINCT_DOMAINS` is allowed ONLY for `DOMAIN_BOUNDARY_CONFLICT` with verified distinct
          `observed_domains`, sufficient holdout counts & clean leakage diagnostics on both episodes.
        - Enqueues `RESTORE_HYPOTHESIS_STATUS` ONLY when ZERO `UNRESOLVED` `HIGH` contradictions remain for the node.
        """
        proj = self._check_project(project_id)
        cid = _validate_w6_id(contradiction_id, "contradiction_id")
        if resolution_status not in ("RESOLVED_BY_DISCRIMINATING_EXPERIMENT", "SCOPED_TO_DISTINCT_DOMAINS"):
            raise ValueError(f"invalid resolution_status: {resolution_status!r}")
        c_eid = _validate_w6_id(resolving_episode_id, "resolving_episode_id")
        rationale = _validate_nonempty_trimmed(resolution_rationale, "resolution_rationale")
        now_iso = self._now()

        # Load and cryptographically verify contradiction + episodes A, B, and C
        with self._mem._verified_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._mem._verify_integrity_on_conn(conn, project_id=proj)
                det_row = conn.execute(
                    "SELECT project_id, detection_json FROM w6_contradiction_detections WHERE contradiction_id = ?",
                    (cid,),
                ).fetchone()
                if det_row is None:
                    raise KeyError(f"w6_contradiction_not_found: {cid!r}")
                if str(det_row[0]) != proj:
                    raise PermissionError("w6_project_isolation_violation: contradiction belongs to another project")
                det_doc = json.loads(str(det_row[1]))

                already_res = conn.execute(
                    "SELECT 1 FROM w6_contradiction_resolutions WHERE contradiction_id = ?", (cid,)
                ).fetchone()
                if already_res is not None:
                    raise PermissionError(f"w6_contradiction_already_resolved: {cid!r}")

                def _fetch_ix(ep_id_target: str) -> dict[str, Any]:
                    row = conn.execute(
                        "SELECT project_id, indexed_record_json FROM w6_indexed_episodes WHERE episode_id = ?",
                        (ep_id_target,),
                    ).fetchone()
                    if row is None:
                        raise KeyError(f"w6_contradiction_indexed_episode_not_found: {ep_id_target!r}")
                    if str(row[0]) != proj:
                        raise PermissionError("w6_project_isolation_violation: episode belongs to another project")
                    return self._idx.verify_indexed_record(json.loads(str(row[1])), project_id=proj, now_iso=now_iso)

                rec_a = _fetch_ix(str(det_doc["episode_a_id"]))
                rec_b = _fetch_ix(str(det_doc["episode_b_id"]))
                rec_c = _fetch_ix(c_eid)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        # Shared independence & project checks: C must be distinct from A & B, verified scientific outcome, distinct execution!
        if c_eid in (str(rec_a["episode_id"]), str(rec_b["episode_id"])):
            raise PermissionError("w6_resolution_episode_not_distinct: resolving episode C must be distinct from A and B")
        if not rec_c.get("eligible_for_contradictions") or rec_c.get("is_operational_failure"):
            raise PermissionError("w6_resolution_episode_unverified: C must be verified scientific outcome")
        if str(rec_c["target_hypothesis_id"]) != str(det_doc["target_hypothesis_id"]):
            raise PermissionError("w6_resolution_hypothesis_mismatch: C does not target contradiction hypothesis")

        c_exec_pair = (str(rec_c["execution_id"]), str(rec_c["output_digest"]))
        if c_exec_pair in (
            (str(rec_a["execution_id"]), str(rec_a["output_digest"])),
            (str(rec_b["execution_id"]), str(rec_b["output_digest"])),
        ):
            raise PermissionError("w6_resolution_non_independent_execution: C repeats execution_id + output_digest of A or B")

        diag_c = rec_c.get("diagnostics") or {}
        if diag_c.get("split_leakage_detected") is True or diag_c.get("out_of_distribution") is True:
            raise PermissionError("w6_resolution_dirty_diagnostics: resolving episode C has leakage or OOD flag")
        if int(diag_c.get("holdout_count", 0)) < self._min_holdout:
            raise PermissionError("w6_resolution_insufficient_holdout_samples")

        if resolution_status == "RESOLVED_BY_DISCRIMINATING_EXPERIMENT":
            if (
                experiment_spec is None
                or execution_authorization is None
                or telemetry_envelope is None
                or execution_receipt is None
                or raw_provenance_receipt is None
                or expected_input_digest is None
            ):
                raise PermissionError(
                    "w6_resolution_missing_preregistration_or_dag_bundle: RESOLVED_BY_DISCRIMINATING_EXPERIMENT requires "
                    "ExperimentSpec, ExecutionAuthorization, ExecutionTelemetryEnvelope v2, ExecutionReceipt v1, "
                    "raw_provenance_receipt, and expected_input_digest"
                )

            # 1. Verify exact bindings to signed CognitiveEpisode C
            ep_c = rec_c["episode"]
            w5_val = _load_w5_contract_validator()
            spec_dig = w5_val.require_valid_w5_contract(_unfreeze_for_json(experiment_spec))
            rec_dig = w5_val.require_valid_w5_contract(_unfreeze_for_json(execution_receipt))
            if (
                spec_dig != str(ep_c["experiment_spec_digest"])
                or jcs_sha256(_unfreeze_for_json(execution_authorization)) != str(ep_c["execution_authorization_digest"])
                or jcs_sha256(_unfreeze_for_json(telemetry_envelope)) != str(ep_c["execution_telemetry_digest"])
                or rec_dig != str(ep_c["execution_receipt_digest"])
            ):
                raise PermissionError("w6_resolution_w5_artifact_digest_mismatch_with_episode_c")

            # 2. Fetch stored PreRegisteredPrediction v1 from W6ExperienceStore & run FULL verify_preregistration_before_execution()!
            with _linux_fd_guard():
                self._exp.verify_integrity(project_id=proj)
                stored_pred = self._exp.get_prediction(
                    project_id=proj, signed_prediction_digest=str(ep_c["signed_prediction_digest"])
                )
            if stored_pred is None:
                raise PermissionError("w6_resolution_missing_preregistered_prediction")
            verify_preregistration_before_execution(
                prediction=stored_pred,
                experiment_spec=experiment_spec,
                execution_authorization=execution_authorization,
                telemetry_envelope=telemetry_envelope,
                execution_receipt=execution_receipt,
                w6_trust_bundle=self._idx.w6_trust_bundle,
                s5_trust_bundle=self._idx.s5_trust_bundle,
                now_iso=now_iso,
            )

            # 3. Run FULL W5 Receipt DAG verification (provenance receipt + telemetry v2 + actual input/output artifact bytes)!
            eff_output_artifacts = (
                output_artifacts
                if output_artifacts is not None
                else {"experiment_metrics_output.json": str(rec_c["w5_artifacts"]["metrics_output_utf8"]).encode("utf-8")}
            )
            verify_execution_receipt_dag(
                execution_receipt=execution_receipt,
                raw_provenance_receipt=raw_provenance_receipt,
                telemetry_envelope=telemetry_envelope,
                trust_bundle=self._idx.s5_trust_bundle.s4_trust_bundle.s3_trust_bundle,
                reference_time=now_iso,
                expected_project_id=proj,
                expected_experiment_id=str(experiment_spec["experiment_id"]),
                expected_executor_id=str(execution_receipt["executor_id"]),
                expected_attestor_id=expected_attestor_id,
                expected_experiment_spec_digest=spec_dig,
                expected_protocol_digest=str(experiment_spec["protocol"]["protocol_digest"]),
                expected_tool_registry_digest=str(telemetry_envelope["tool_registry_digest"]),
                expected_authorization_digest=str(telemetry_envelope["authorization_digest"]),
                expected_input_digest=expected_input_digest,
                expected_input_artifacts=input_artifacts,
                expected_output_artifacts=eff_output_artifacts,
            )

            # 4. Require EXACT_CONTEXT_MATCH against conflict context (reject analogy / incompatible context!)
            cp_a = rec_a["episode"]["context_profile"]
            cp_c = ep_c["context_profile"]
            is_exact_a, _, _ = _compare_episode_contexts(rec_a["episode"], ep_c, windows_overlap=True)
            is_exact_b, _, _ = _compare_episode_contexts(rec_b["episode"], ep_c, windows_overlap=True)
            if det_doc["contradiction_kind"] == "DOMAIN_BOUNDARY_CONFLICT":
                context_ok = is_exact_a or is_exact_b
            else:
                context_ok = is_exact_a and is_exact_b
            if not context_ok:
                raise PermissionError(
                    f"w6_resolution_context_mismatch: discriminating episode C must have EXACT_CONTEXT_MATCH (got {cp_c} vs {cp_a})"
                )

            # 5. If contradiction had a metric_delta, C must report that conflicting metric
            if det_doc["metric_delta"] is not None:
                mname = str(det_doc["metric_delta"]["metric_name"])
                if mname not in (diag_c.get("metrics") or {}):
                    raise PermissionError(f"w6_resolution_missing_conflicting_metric: {mname!r}")

            # 6. For TEMPORAL_DRIFT_CONFLICT, C's window must cover or follow the later drifted window!
            if det_doc["contradiction_kind"] == "TEMPORAL_DRIFT_CONFLICT":
                ws_c, we_c = diag_c.get("window_start"), diag_c.get("window_end")
                if not (ws_c and we_c):
                    raise PermissionError("w6_resolution_temporal_drift_requires_window_bounds")
                later_end = max(
                    _parse_iso_utc(str((rec_a["diagnostics"])["window_end"]), "a.we"),
                    _parse_iso_utc(str((rec_b["diagnostics"])["window_end"]), "b.we"),
                )
                if _parse_iso_utc(str(we_c), "c.we") < later_end:
                    raise PermissionError("w6_resolution_temporal_drift_window_too_old")

        elif resolution_status == "SCOPED_TO_DISTINCT_DOMAINS":
            if det_doc["contradiction_kind"] != "DOMAIN_BOUNDARY_CONFLICT":
                raise PermissionError("w6_resolution_scoping_only_for_domain_boundary_conflict")
            diag_a = rec_a.get("diagnostics") or {}
            diag_b = rec_b.get("diagnostics") or {}
            obs_a = set(diag_a.get("observed_domains") or ())
            obs_b = set(diag_b.get("observed_domains") or ())
            if not obs_a or not obs_b or obs_a == obs_b:
                raise PermissionError("w6_resolution_scoping_requires_distinct_verified_observed_domains")
            if (
                int(diag_a.get("holdout_count", 0)) < self._min_holdout
                or int(diag_b.get("holdout_count", 0)) < self._min_holdout
                or diag_a.get("split_leakage_detected") is True
                or diag_b.get("split_leakage_detected") is True
            ):
                raise PermissionError("w6_resolution_scoping_requires_clean_sufficient_episodes")

        # Atomically append resolution + conditional RESTORE_HYPOTHESIS_STATUS outbox event if last HIGH contradiction!
        def _prepare_resolve(conn: sqlite3.Connection) -> _AtomicMemoryPlan:
            self._mem._verify_integrity_on_conn(conn, project_id=proj)
            if conn.execute("SELECT 1 FROM w6_contradiction_resolutions WHERE contradiction_id = ?", (cid,)).fetchone() is not None:
                raise PermissionError(f"w6_contradiction_already_resolved: {cid!r}")

            res_now = self._now()
            resolved_core = {
                **{k: v for k, v in det_doc.items() if k != "contradiction_digest"},
                "resolution_status": resolution_status,
                "resolution_evidence_episode_id": c_eid,
                "resolution_evidence_episode_digest": str(rec_c["episode_digest"]),
                "resolution_rationale": rationale,
                "resolved_at": res_now,
            }
            resolved_doc = validate_w6b_contract(
                {**resolved_core, "contradiction_digest": jcs_sha256(resolved_core)},
                schema_key="factory.w6.contradiction-record",
            )
            res_json = json.dumps(resolved_doc, sort_keys=True, separators=(",", ":"), allow_nan=False)

            ob_rec: dict[str, Any] | None = None
            target_hyp = str(det_doc["target_hypothesis_id"])
            if det_doc["severity"] == "HIGH":
                # Count OTHER remaining unresolved HIGH contradictions for this exact (project_id, target_hypothesis_id)
                other_high = conn.execute(
                    """
                    SELECT COUNT(1)
                    FROM w6_contradiction_detections AS d
                    LEFT JOIN w6_contradiction_resolutions AS r
                      ON r.contradiction_id = d.contradiction_id
                    WHERE d.project_id = ? AND d.target_hypothesis_id = ? AND d.severity = 'HIGH'
                      AND d.contradiction_id != ? AND r.contradiction_id IS NULL
                    """,
                    (proj, target_hyp, cid),
                ).fetchone()[0]
                if int(other_high) == 0:
                    # Find authoritative pre_contested_status STRICTLY for THIS current contested cycle
                    # (preferring the actual DELIVERED atomic CAS transition, never stale skipped/historical rows!).
                    cycle_pre = self._find_current_cycle_pre_contested_status(
                        conn, project_id=proj, target_node_id=target_hyp
                    )
                    restore_to = cycle_pre if cycle_pre is not None else "CONTESTED"
                    cmd_id = f"CMD-RESTORE-{hashlib.sha256(f'{proj}|{cid}|RESTORE|{restore_to}'.encode('utf-8')).hexdigest()[:16].upper()}"
                    oeid = f"OBX-{hashlib.sha256(f'{cmd_id}|ENQUEUED'.encode('utf-8')).hexdigest()[:16].upper()}"
                    ob_rec = {
                        "outbox_event_id": oeid,
                        "command_id": cmd_id,
                        "event_kind": "ENQUEUED",
                        "command_type": "RESTORE_HYPOTHESIS_STATUS",
                        "project_id": proj,
                        "target_node_id": target_hyp,
                        "contradiction_id": cid,
                        "pre_contested_status": restore_to,
                        "target_status": restore_to,
                        "note": (
                            f"Last HIGH contradiction {cid} resolved -> atomic CAS restore CONTESTED -> {restore_to}"
                            if restore_to != "CONTESTED"
                            else f"Last HIGH contradiction {cid} resolved -> no restorable current-cycle prior status (cycle boundary marker)"
                        ),
                        "occurred_at": res_now,
                    }

            payload: dict[str, Any] = {"contradiction_resolution": resolved_doc}
            if ob_rec is not None:
                payload["outbox_event"] = ob_rec

            idem = hashlib.sha256(f"{proj}|RESOLVE|{cid}|{resolved_doc['contradiction_digest']}".encode("utf-8")).hexdigest()
            ev_id = f"WMEV-{idem[:16].upper()}"

            def _apply_res(c: sqlite3.Connection) -> None:
                c.execute(
                    """
                    INSERT INTO w6_contradiction_resolutions (
                        contradiction_id, project_id, resolution_status, resolution_evidence_episode_id,
                        resolution_evidence_episode_digest, resolution_rationale, resolved_at,
                        resolved_contradiction_digest, resolved_contradiction_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cid,
                        proj,
                        resolution_status,
                        c_eid,
                        str(rec_c["episode_digest"]),
                        rationale,
                        res_now,
                        resolved_doc["contradiction_digest"],
                        res_json,
                    ),
                )
                if ob_rec is not None:
                    c.execute(
                        """
                        INSERT INTO w6_graph_sync_outbox_log (
                            outbox_event_id, command_id, event_kind, command_type, project_id,
                            target_node_id, contradiction_id, pre_contested_status, target_status, note, occurred_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ob_rec["outbox_event_id"],
                            ob_rec["command_id"],
                            ob_rec["event_kind"],
                            ob_rec["command_type"],
                            ob_rec["project_id"],
                            ob_rec["target_node_id"],
                            ob_rec["contradiction_id"],
                            ob_rec["pre_contested_status"],
                            ob_rec["target_status"],
                            ob_rec["note"],
                            ob_rec["occurred_at"],
                        ),
                    )

            return _AtomicMemoryPlan(
                event_id=ev_id,
                project_id=proj,
                entity_id=cid,
                transition_id=f"CONTRADICTION_RESOLVE_{resolution_status}",
                idempotency_key=idem,
                actor_id=self._actor_id,
                actor_role="contradiction_engine",
                occurred_at=res_now,
                payload=payload,
                apply_fn=_apply_res,
                result=resolved_doc,
            )

        _, _, resolved_out = self._mem.run_atomic_memory_tx(_prepare_resolve)
        if det_doc["severity"] == "HIGH" and sync_graph:
            self.reconcile_pending_graph_sync(project_id=proj)
        return resolved_out

    def list_contradictions(self, *, project_id: str, only_unresolved: bool = False) -> list[dict[str, Any]]:
        """List current (replayed) contradictions for `project_id` after verifying `W6MemoryStore` integrity."""
        proj = self._check_project(project_id)
        with self._mem._verified_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._mem._verify_integrity_on_conn(conn, project_id=proj)
                rows = conn.execute(
                    """
                    SELECT d.detection_json, r.resolved_contradiction_json
                    FROM w6_contradiction_detections AS d
                    LEFT JOIN w6_contradiction_resolutions AS r
                      ON r.contradiction_id = d.contradiction_id
                    WHERE d.project_id = ?
                    ORDER BY d.contradiction_id ASC
                    """,
                    (proj,),
                ).fetchall()
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        out: list[dict[str, Any]] = []
        for det_json, res_json in rows:
            if res_json is not None:
                if not only_unresolved:
                    out.append(json.loads(str(res_json)))
            else:
                out.append(json.loads(str(det_json)))
        return out


__all__ = [
    "DOMAIN_W6_INDEXED_EPISODE_V1",
    "VALID_CONTRADICTION_KINDS",
    "VALID_CONTRADICTION_SEVERITIES",
    "VALID_MATCH_TIERS",
    "VALID_OUTBOX_COMMAND_TYPES",
    "VALID_OUTBOX_EVENT_KINDS",
    "VALID_RESOLUTION_STATUSES",
    "ContradictionEngine",
    "EvidenceMemoryIndex",
    "ExperienceQueryContext",
    "ExperienceRetriever",
    "W6GraphSyncDeliveryReport",
    "W6MemoryIntegrityReport",
    "W6MemoryStore",
    "validate_w6b_contract",
]
