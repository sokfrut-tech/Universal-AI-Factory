"""World Intelligence W0/W1/W2/W3: Epistemic Store, UPKB SQL Bridge, Outcome Ranker, and Seeded Benchmarks.

Implements:
- W0: Typed WorldAssertion contracts (8 layers, 8 statuses, 4 epistemic knowledge categories) + Dual-Graph memory.
- W1: Seed-controlled synthetic contract benchmark evaluating external agents with non-circular Brier calibration
      and full canonical SHA-256 dataset fingerprinting.
- W2: Real outcome-based ranker training (pairwise Bradley-Terry + logistic calibration), persistent
      SHA-256 verified weight serialization, strict train/eval split leakage guard, noise-robustness checks,
      and comparison against a uniform baseline ranker.
- W3: Long-term world memory with BEGIN IMMEDIATE serialized SQLite transactions, append-only hash-chained
      event ledger (protected by SQLite no-update/no-delete triggers), explicit assertion versioning,
      SHA-256 evidence binding, full restart recovery, strict separation of facts/hypotheses/predictions/
      normative rules, and an allowlisted UPKB SQL Core (PR #60) compatibility bridge.

Scientific scope & explicit boundaries:
- `DJEPACandidateScorer` is a compact trainable outcome ranker (pairwise Bradley-Terry + logistic calibration);
  it is NOT a full neural JEPA model with learned visual/perceptual representation spaces.
- `run_world_cognition_w1_benchmark` evaluates synthetic deterministic contract scenarios (belief revision,
  abstention, contradiction handling, held-out action calibration); it does NOT measure real-world Gemma
  multimodal cognition or replace an independent Gemma + JEPA benchmark.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import random
import re
import sqlite3
import time
from typing import Any, Mapping, Protocol

from .ed25519_pure import generate_keypair as generate_ed25519_keypair
from .ed25519_pure import sign_bytes as _ed25519_sign
from .ed25519_pure import verify_bytes as _ed25519_verify

GENESIS_HASH = "0" * 64
ASSERTION_DIGEST_VERSION = 2
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_ED25519_SIG_HEX_RE = re.compile(r"^[0-9a-fA-F]{128}$")


def validate_sha256_hex(digest: str, label: str = "sha256") -> str:
    """Strictly validate that `digest` is exactly 64 hexadecimal characters."""
    if not isinstance(digest, str) or not _SHA256_HEX_RE.fullmatch(digest):
        raise ValueError(f"{label} must be a 64-character hexadecimal SHA-256 digest")
    return digest.lower()

WORLD_LAYERS = frozenset({
    "physical",
    "chemical",
    "biological",
    "cognitive",
    "social",
    "technological",
    "ecological",
    "abstract",
})

ASSERTION_STATUSES = frozenset({
    "observed",
    "derived",
    "inferred",
    "predicted",
    "counterfactual",
    "normative",
    "disputed",
    "retracted",
})

KNOWLEDGE_CATEGORY_BY_STATUS: dict[str, str] = {
    "observed": "fact",
    "derived": "fact",
    "inferred": "hypothesis",
    "disputed": "hypothesis",
    "predicted": "prediction",
    "counterfactual": "prediction",
    "normative": "normative_rule",
    "retracted": "retracted",
}

KNOWLEDGE_CATEGORIES = frozenset({"fact", "hypothesis", "prediction", "normative_rule", "retracted"})


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_iso_utc(timestamp: str, label: str) -> datetime:
    """Parse a timezone-aware ISO-8601 timestamp into UTC, failing closed otherwise."""
    if not isinstance(timestamp, str) or not timestamp.strip():
        raise ValueError(f"{label} must be a non-empty ISO-8601 timestamp")
    raw = timestamp.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{label} is not a valid ISO-8601 timestamp: {timestamp!r}") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{label} must include an explicit timezone offset: {timestamp!r}")
    return dt.astimezone(timezone.utc)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def action_fingerprint(action_repr: str) -> str:
    return hashlib.sha256(action_repr.strip().encode("utf-8")).hexdigest()[:24]


_PROVENANCE_ISSUER_KINDS = frozenset({"service", "critic", "executor"})


def build_evidence_provenance_receipt(
    *,
    project_id: str,
    subject: str,
    predicate: str,
    executor_id: str,
    critic_id: str,
    author_id: str,
    evidence_payload: Any,
    issuer_agent_id: str,
    issuer_private_key_seed_hex: str,
    issued_at: str | None = None,
    source_actor_id: str | None = None,
    participant_ids: tuple[str, ...] | list[str] = (),
) -> str:
    """Build an Ed25519-signed, context-bound provenance receipt content-addressed by evidence_sha256.

    Passing this signed receipt as `raw_evidence` to `WorldKnowledgeStore.record()` cryptographically
    binds project/subject/predicate context, evidence_payload_sha256, executor/critic/author/issuer
    identities, and the trusted issuer's Ed25519 signature to `assertion.evidence_sha256` and to any
    subsequent Ed25519 `VerificationAttestation`.
    """
    project_clean = project_id.strip() if isinstance(project_id, str) else ""
    subject_clean = subject.strip() if isinstance(subject, str) else ""
    predicate_clean = predicate.strip() if isinstance(predicate, str) else ""
    exec_clean = executor_id.strip() if isinstance(executor_id, str) else ""
    critic_clean = critic_id.strip() if isinstance(critic_id, str) else ""
    author_clean = author_id.strip() if isinstance(author_id, str) else ""
    issuer_clean = issuer_agent_id.strip() if isinstance(issuer_agent_id, str) else ""
    if not (project_clean and subject_clean and predicate_clean):
        raise ValueError("project_id, subject, and predicate must be non-empty strings")
    if not (exec_clean and critic_clean and author_clean and issuer_clean):
        raise ValueError("executor_id, critic_id, author_id, and issuer_agent_id must be non-empty strings")
    seed_hex = validate_sha256_hex(issuer_private_key_seed_hex, label="issuer_private_key_seed_hex")
    ts = issued_at if issued_at is not None else _utc_now_iso()
    _parse_iso_utc(ts, "issued_at")
    payload_sha = _sha256_text(_canonical_json(evidence_payload))

    body: dict[str, Any] = {
        "contract": "factory.evidence-provenance-receipt",
        "contract_version": 2,
        "project_id": project_clean,
        "subject": subject_clean,
        "predicate": predicate_clean,
        "issuer_agent_id": issuer_clean,
        "issued_at": ts,
        "executor_id": exec_clean,
        "critic_id": critic_clean,
        "author_id": author_clean,
        "evidence_payload_sha256": payload_sha,
        "evidence_payload": evidence_payload,
    }
    if isinstance(source_actor_id, str) and source_actor_id.strip():
        body["source_actor_id"] = source_actor_id.strip()
    extra_parts = sorted({p.strip() for p in participant_ids if isinstance(p, str) and p.strip()})
    if extra_parts:
        body["participant_ids"] = extra_parts

    sig_hex = _ed25519_sign(bytes.fromhex(seed_hex), _canonical_json(body).encode("utf-8")).hex()
    signed_receipt = dict(body)
    signed_receipt["signature_algorithm"] = "Ed25519"
    signed_receipt["signature_hex"] = sig_hex
    return _canonical_json(signed_receipt)


def _extract_verified_provenance_identities(
    raw_receipt: str | bytes,
    *,
    conn: sqlite3.Connection,
    expected_evidence_sha256: str,
    expected_project_id: str,
    expected_subject: str,
    expected_predicate: str,
    assertion_id: str,
    pinned_issuer_pubkeys: Mapping[str, str],
    revoked_pubkeys: frozenset[str],
) -> set[str]:
    """Verify signed provenance receipt digest, context, trusted issuer key, and Ed25519 signature."""
    if isinstance(raw_receipt, str):
        receipt_bytes = raw_receipt.encode("utf-8")
    elif isinstance(raw_receipt, bytes):
        receipt_bytes = raw_receipt
    else:
        raise PermissionError(
            f"invalid_provenance_receipt_type: provenance receipt for {assertion_id!r} must be str or bytes"
        )
    actual_sha = hashlib.sha256(receipt_bytes).hexdigest()
    if actual_sha != expected_evidence_sha256.lower():
        raise PermissionError(
            f"provenance_receipt_digest_mismatch: provenance receipt SHA-256 for {assertion_id!r} "
            f"does not match assertion evidence_sha256"
        )
    try:
        parsed = json.loads(receipt_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PermissionError(
            f"invalid_provenance_receipt_json: provenance receipt for {assertion_id!r} is not valid UTF-8 JSON"
        ) from exc
    if not isinstance(parsed, dict):
        raise PermissionError(
            f"invalid_provenance_receipt_json: provenance receipt for {assertion_id!r} must be a JSON object"
        )
    if (
        parsed.get("contract") != "factory.evidence-provenance-receipt"
        or parsed.get("contract_version") != 2
    ):
        raise PermissionError(
            f"invalid_provenance_receipt_contract: provenance receipt for {assertion_id!r} "
            f"must use signed contract factory.evidence-provenance-receipt v2"
        )

    sig_alg = parsed.get("signature_algorithm")
    sig_hex = parsed.get("signature_hex")
    if sig_alg != "Ed25519" or not isinstance(sig_hex, str) or not _ED25519_SIG_HEX_RE.fullmatch(sig_hex):
        raise PermissionError(
            f"missing_provenance_receipt_signature: provenance receipt for {assertion_id!r} "
            f"requires a valid Ed25519 signature"
        )

    issuer_id = parsed.get("issuer_agent_id")
    if not isinstance(issuer_id, str) or not issuer_id.strip():
        raise PermissionError(
            f"incomplete_provenance_receipt: provenance receipt for {assertion_id!r} missing issuer_agent_id"
        )
    issuer_clean = issuer_id.strip()

    try:
        _parse_iso_utc(str(parsed.get("issued_at", "")), "provenance.issued_at")
    except ValueError as exc:
        raise PermissionError(
            f"invalid_provenance_receipt_timestamp: provenance receipt for {assertion_id!r}: {exc}"
        ) from exc

    identities: set[str] = {issuer_clean}
    for required_field in ("executor_id", "critic_id", "author_id"):
        val = parsed.get(required_field)
        if not isinstance(val, str) or not val.strip():
            raise PermissionError(
                f"incomplete_provenance_receipt: provenance receipt for {assertion_id!r} "
                f"missing required non-empty {required_field!r}"
            )
        identities.add(val.strip())

    # Context binding: receipt must match exact project, subject, predicate, and payload digest.
    if parsed.get("project_id") != expected_project_id:
        raise PermissionError(
            f"provenance_receipt_context_mismatch: project_id mismatch for {assertion_id!r}"
        )
    if parsed.get("subject") != expected_subject:
        raise PermissionError(
            f"provenance_receipt_context_mismatch: subject mismatch for {assertion_id!r}"
        )
    if parsed.get("predicate") != expected_predicate:
        raise PermissionError(
            f"provenance_receipt_context_mismatch: predicate mismatch for {assertion_id!r}"
        )
    if "evidence_payload" not in parsed:
        raise PermissionError(
            f"incomplete_provenance_receipt: provenance receipt for {assertion_id!r} missing evidence_payload"
        )
    expected_payload_sha = _sha256_text(_canonical_json(parsed["evidence_payload"]))
    if str(parsed.get("evidence_payload_sha256", "")).lower() != expected_payload_sha:
        raise PermissionError(
            f"provenance_receipt_payload_mismatch: evidence_payload_sha256 mismatch for {assertion_id!r}"
        )

    # Trusted issuer registry + mandatory external trust anchor + revocation checks.
    row_issuer = conn.execute(
        "SELECT agent_kind, trust_level, metadata_json FROM agents WHERE agent_id = ?",
        (issuer_clean,),
    ).fetchone()
    if row_issuer is None:
        raise PermissionError(
            f"unregistered_provenance_issuer: issuer {issuer_clean!r} is not pre-registered"
        )
    if (
        str(row_issuer["agent_kind"]) not in _PROVENANCE_ISSUER_KINDS
        or str(row_issuer["trust_level"]) != "verified"
    ):
        raise PermissionError(
            f"untrusted_provenance_issuer: issuer {issuer_clean!r} must have "
            f"agent_kind in {sorted(_PROVENANCE_ISSUER_KINDS)} and trust_level='verified'"
        )
    try:
        issuer_meta = json.loads(str(row_issuer["metadata_json"] or "{}"))
    except Exception as exc:
        raise PermissionError("invalid_provenance_issuer_metadata_json") from exc
    if bool(issuer_meta.get("ed25519_key_revoked", False)):
        raise PermissionError(
            f"revoked_provenance_issuer_key: issuer {issuer_clean!r} key is revoked"
        )
    db_pub = issuer_meta.get("ed25519_public_key_hex")
    if not isinstance(db_pub, str):
        raise PermissionError(
            f"missing_provenance_issuer_pubkey: issuer {issuer_clean!r} has no ed25519_public_key_hex"
        )
    try:
        db_pub_norm = validate_sha256_hex(db_pub, label="provenance_issuer_pubkey")
    except ValueError as exc:
        raise PermissionError("invalid_provenance_issuer_pubkey_format") from exc
    if db_pub_norm in revoked_pubkeys:
        raise PermissionError(
            f"revoked_provenance_issuer_key: public key for issuer {issuer_clean!r} is revoked"
        )
    if issuer_clean not in pinned_issuer_pubkeys:
        raise PermissionError(
            f"missing_provenance_issuer_trust_anchor: issuer {issuer_clean!r} "
            f"is not pinned in pinned_provenance_issuer_pubkeys"
        )
    pinned_pub = pinned_issuer_pubkeys[issuer_clean]
    if pinned_pub in revoked_pubkeys:
        raise PermissionError(
            f"revoked_provenance_issuer_key: pinned key for issuer {issuer_clean!r} is revoked"
        )
    if pinned_pub != db_pub_norm:
        raise PermissionError(
            f"provenance_issuer_pubkey_mismatch: DB key for issuer {issuer_clean!r} "
            f"does not match external pin"
        )

    # Verify Ed25519 signature over canonical unsigned body.
    unsigned_body = {
        k: v for k, v in parsed.items() if k not in ("signature_algorithm", "signature_hex")
    }
    if not _ed25519_verify(
        bytes.fromhex(pinned_pub),
        _canonical_json(unsigned_body).encode("utf-8"),
        bytes.fromhex(sig_hex),
    ):
        raise PermissionError(
            f"invalid_provenance_receipt_signature: Ed25519 signature verification failed for {assertion_id!r}"
        )

    for optional_field in ("source_actor_id", "source", "actor_id"):
        val = parsed.get(optional_field)
        if isinstance(val, str) and val.strip():
            identities.add(val.strip())
    raw_participants = parsed.get("participant_ids")
    if raw_participants is not None:
        if not isinstance(raw_participants, list):
            raise PermissionError(
                f"invalid_provenance_receipt_json: participant_ids for {assertion_id!r} must be a list"
            )
        for item in raw_participants:
            if isinstance(item, str) and item.strip():
                identities.add(item.strip())
    return identities


def _reject_upkb_sql_core_connection(
    connection: sqlite3.Connection,
    *,
    runtime_name: str,
) -> None:
    """Keep standalone W0-W4 stores from creating legacy tables inside UPKB SQL Core."""
    core_marker = connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('projects', 'schema_migrations') "
        "ORDER BY name LIMIT 1"
    ).fetchone()
    if core_marker is not None:
        raise RuntimeError(
            f"{runtime_name} uses a standalone SQLite schema and cannot share an UPKB SQL Core database "
            f"(found core table {core_marker[0]!r}); use a dedicated world-memory database "
            "or a project-scoped SQL adapter"
        )


# =============================================================================
# W0 + W3: EPISTEMIC WORLD KNOWLEDGE STORE (PERSISTENT, VERSIONED, HASH-CHAINED)
# =============================================================================
@dataclass(frozen=True)
class WorldAssertion:
    """Typed, versioned, evidence-bound world assertion (PR #59 §2.3 + W3 contract)."""

    assertion_id: str
    subject: str
    predicate: str
    object_value: str
    layer: str
    status: str
    confidence: float
    uncertainty: float
    source: str
    method: str
    valid_time: str
    observed_time: str
    superseded_by: str | None = None
    version: int = 1
    knowledge_category: str = "fact"
    evidence_sha256: str = GENESIS_HASH

    def to_dict(self) -> dict[str, Any]:
        return {
            "assertion_id": self.assertion_id,
            "subject": self.subject,
            "predicate": self.predicate,
            "object_value": self.object_value,
            "layer": self.layer,
            "status": self.status,
            "knowledge_category": self.knowledge_category,
            "version": self.version,
            "confidence": self.confidence,
            "uncertainty": self.uncertainty,
            "source": self.source,
            "method": self.method,
            "valid_time": self.valid_time,
            "observed_time": self.observed_time,
            "superseded_by": self.superseded_by,
            "evidence_sha256": self.evidence_sha256,
        }

    def canonical_digest(self) -> str:
        """Compute canonical SHA-256 binding all content and epistemic lifecycle fields."""
        return WorldKnowledgeStore.assertion_content_sha256(self)


@dataclass(frozen=True)
class WorldEvent:
    """Append-only hash-chained ledger event recording every world-memory mutation."""

    sequence_no: int
    event_id: str
    event_type: str
    actor_id: str
    occurred_at: str
    payload: dict[str, Any]
    previous_hash: str
    event_hash: str


class WorldKnowledgeStore:
    """Persistent SQLite-backed epistemic world store with append-only hash-chained event log.

    Guarantees:
    - Versioned assertions per (subject, predicate) with no silent overwrites (`retracted` + `superseded_by`).
    - Strict separation of facts, hypotheses, predictions, and normative rules.
    - Evidence Binding: every assertion binds a 64-hex SHA-256 evidence digest.
    - Append-only `world_events` table enforced by SQLite BEFORE UPDATE / BEFORE DELETE triggers
      plus verifiable SHA-256 hash chain (`verify_event_chain`).
    """

    def __init__(self, db_path: Path | str | None = None) -> None:
        self._is_memory = db_path is None or str(db_path) == ":memory:"
        self._db_target = ":memory:" if self._is_memory else str(Path(db_path))
        self._mem_conn: sqlite3.Connection | None = None
        if not self._is_memory:
            Path(self._db_target).parent.mkdir(parents=True, exist_ok=True)
        else:
            self._mem_conn = sqlite3.connect(":memory:", isolation_level=None)
            self._mem_conn.row_factory = sqlite3.Row
        self._init_db()

    @contextlib.contextmanager
    def _session(self, *, write: bool = False):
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
                for attempt in range(25):
                    try:
                        conn.execute("BEGIN IMMEDIATE")
                        break
                    except sqlite3.OperationalError as exc:
                        if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                            raise
                        if attempt == 24:
                            raise
                        time.sleep(0.01 * (attempt + 1))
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

    def close(self) -> None:
        if self._mem_conn is not None:
            self._mem_conn.close()
            self._mem_conn = None

    def _init_db(self) -> None:
        if not self._is_memory:
            conn = sqlite3.connect(self._db_target, timeout=15)
            try:
                conn.execute("PRAGMA busy_timeout = 15000;")
                conn.execute("PRAGMA journal_mode = WAL;")
            finally:
                conn.close()
        with self._session(write=True) as conn:
            _reject_upkb_sql_core_connection(conn, runtime_name="WorldKnowledgeStore")
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS world_assertions (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    assertion_id TEXT NOT NULL UNIQUE,
                    subject TEXT NOT NULL,
                    predicate TEXT NOT NULL,
                    object_value TEXT NOT NULL,
                    layer TEXT NOT NULL,
                    status TEXT NOT NULL,
                    knowledge_category TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
                    confidence REAL NOT NULL CHECK(confidence >= 0.0 AND confidence <= 1.0),
                    uncertainty REAL NOT NULL CHECK(uncertainty >= 0.0 AND uncertainty <= 1.0),
                    source TEXT NOT NULL,
                    method TEXT NOT NULL,
                    valid_time TEXT NOT NULL,
                    observed_time TEXT NOT NULL,
                    superseded_by TEXT DEFAULT NULL,
                    evidence_sha256 TEXT NOT NULL CHECK(
                        length(evidence_sha256) = 64
                        AND evidence_sha256 NOT GLOB '*[^0-9a-fA-F]*'
                    )
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_wa_subj_pred ON world_assertions(subject, predicate)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_wa_status ON world_assertions(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_wa_category ON world_assertions(knowledge_category)")
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS world_assertions_no_delete
                BEFORE DELETE ON world_assertions BEGIN
                    SELECT RAISE(ABORT, 'world_assertions history cannot be deleted');
                END
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS world_assertions_only_retract_update
                BEFORE UPDATE ON world_assertions
                WHEN (
                    NEW.assertion_id != OLD.assertion_id
                    OR NEW.subject != OLD.subject
                    OR NEW.predicate != OLD.predicate
                    OR NEW.object_value != OLD.object_value
                    OR NEW.layer != OLD.layer
                    OR NEW.version != OLD.version
                    OR NEW.confidence != OLD.confidence
                    OR NEW.uncertainty != OLD.uncertainty
                    OR NEW.source != OLD.source
                    OR NEW.method != OLD.method
                    OR NEW.valid_time != OLD.valid_time
                    OR NEW.observed_time != OLD.observed_time
                    OR NEW.evidence_sha256 != OLD.evidence_sha256
                    OR OLD.status = 'retracted'
                    OR OLD.superseded_by IS NOT NULL
                    OR NEW.status != 'retracted'
                    OR NEW.knowledge_category != 'retracted'
                    OR NEW.superseded_by IS NULL
                )
                BEGIN
                    SELECT RAISE(ABORT, 'world_assertions are immutable except one-way retraction');
                END
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS world_events (
                    sequence_no INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    event_type TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
                    previous_hash TEXT NOT NULL CHECK(
                        length(previous_hash) = 64
                        AND previous_hash NOT GLOB '*[^0-9a-fA-F]*'
                    ),
                    event_hash TEXT NOT NULL CHECK(
                        length(event_hash) = 64
                        AND event_hash NOT GLOB '*[^0-9a-fA-F]*'
                    )
                )
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS world_events_no_update
                BEFORE UPDATE ON world_events BEGIN
                    SELECT RAISE(ABORT, 'world_events are append-only');
                END
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS world_events_no_delete
                BEFORE DELETE ON world_events BEGIN
                    SELECT RAISE(ABORT, 'world_events are append-only');
                END
                """
            )

    @staticmethod
    def _row_to_assertion(row: sqlite3.Row) -> WorldAssertion:
        return WorldAssertion(
            assertion_id=str(row["assertion_id"]),
            subject=str(row["subject"]),
            predicate=str(row["predicate"]),
            object_value=str(row["object_value"]),
            layer=str(row["layer"]),
            status=str(row["status"]),
            knowledge_category=str(row["knowledge_category"]),
            version=int(row["version"]),
            confidence=float(row["confidence"]),
            uncertainty=float(row["uncertainty"]),
            source=str(row["source"]),
            method=str(row["method"]),
            valid_time=str(row["valid_time"]),
            observed_time=str(row["observed_time"]),
            superseded_by=row["superseded_by"],
            evidence_sha256=str(row["evidence_sha256"]),
        )

    def _append_event_tx(
        self,
        conn: sqlite3.Connection,
        *,
        event_type: str,
        actor_id: str,
        occurred_at: str,
        payload: dict[str, Any],
    ) -> WorldEvent:
        prev_row = conn.execute(
            "SELECT sequence_no, event_hash FROM world_events ORDER BY sequence_no DESC LIMIT 1"
        ).fetchone()
        prev_hash = str(prev_row["event_hash"]) if prev_row is not None else GENESIS_HASH
        next_seq = (int(prev_row["sequence_no"]) + 1) if prev_row is not None else 1
        event_id = f"WE-{next_seq:06d}"
        payload_json = _canonical_json(payload)
        chain_material = _canonical_json(
            {
                "sequence_no": next_seq,
                "event_id": event_id,
                "event_type": event_type,
                "actor_id": actor_id,
                "occurred_at": occurred_at,
                "payload": payload,
                "previous_hash": prev_hash,
            }
        )
        ev_hash = _sha256_text(chain_material)
        conn.execute(
            """
            INSERT INTO world_events(
                sequence_no, event_id, event_type, actor_id, occurred_at,
                payload_json, previous_hash, event_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (next_seq, event_id, event_type, actor_id, occurred_at, payload_json, prev_hash, ev_hash),
        )
        return WorldEvent(
            sequence_no=next_seq,
            event_id=event_id,
            event_type=event_type,
            actor_id=actor_id,
            occurred_at=occurred_at,
            payload=payload,
            previous_hash=prev_hash,
            event_hash=ev_hash,
        )

    def append_event(self, *, event_type: str, actor_id: str, payload: dict[str, Any]) -> WorldEvent:
        """Append an external audit/cognitive event to the hash-chained ledger."""
        now = _utc_now_iso()
        with self._session(write=True) as conn:
            return self._append_event_tx(
                conn,
                event_type=event_type.strip(),
                actor_id=actor_id.strip(),
                occurred_at=now,
                payload=payload,
            )

    def read_events(self) -> list[WorldEvent]:
        with self._session() as conn:
            rows = conn.execute("SELECT * FROM world_events ORDER BY sequence_no ASC").fetchall()
            return [
                WorldEvent(
                    sequence_no=int(r["sequence_no"]),
                    event_id=str(r["event_id"]),
                    event_type=str(r["event_type"]),
                    actor_id=str(r["actor_id"]),
                    occurred_at=str(r["occurred_at"]),
                    payload=json.loads(str(r["payload_json"])),
                    previous_hash=str(r["previous_hash"]),
                    event_hash=str(r["event_hash"]),
                )
                for r in rows
            ]

    def verify_event_chain(self) -> tuple[bool, str]:
        """Recompute and verify every link in the append-only SHA-256 event hash chain."""
        events = self.read_events()
        expected_prev = GENESIS_HASH
        for idx, ev in enumerate(events, 1):
            if ev.sequence_no != idx:
                return False, f"sequence_gap_at_{idx}"
            if ev.previous_hash != expected_prev:
                return False, f"broken_prev_hash_at_{ev.event_id}"
            material = _canonical_json(
                {
                    "sequence_no": ev.sequence_no,
                    "event_id": ev.event_id,
                    "event_type": ev.event_type,
                    "actor_id": ev.actor_id,
                    "occurred_at": ev.occurred_at,
                    "payload": ev.payload,
                    "previous_hash": ev.previous_hash,
                }
            )
            recomputed = _sha256_text(material)
            if recomputed != ev.event_hash:
                return False, f"hash_mismatch_at_{ev.event_id}"
            expected_prev = ev.event_hash
        return True, expected_prev

    def record(
        self,
        *,
        subject: str,
        predicate: str,
        object_value: str,
        layer: str = "technological",
        status: str = "observed",
        confidence: float = 0.8,
        uncertainty: float = 0.2,
        source: str = "scientific_center",
        method: str = "direct_observation",
        valid_time: str | None = None,
        observed_time: str | None = None,
        supersede_active: bool = False,
        raw_evidence: str | None = None,
        evidence_sha256: str | None = None,
        actor_id: str = "SCIENTIFIC-CENTER",
        executor_id: str | None = None,
        critic_id: str | None = None,
        author_id: str | None = None,
    ) -> WorldAssertion:
        if layer not in WORLD_LAYERS:
            raise ValueError(f"unsupported world layer: {layer!r}")
        if status not in ASSERTION_STATUSES:
            raise ValueError(f"unsupported assertion status: {status!r}")
        if not subject.strip() or not predicate.strip():
            raise ValueError("subject and predicate must be non-empty")

        now = _utc_now_iso()
        subj = subject.strip()
        pred = predicate.strip()
        obj_val = str(object_value).strip()
        conf = round(max(0.0, min(1.0, float(confidence))), 4)
        unc = round(max(0.0, min(1.0, float(uncertainty))), 4)
        vt = valid_time if valid_time is not None else now
        ot = observed_time if observed_time is not None else now
        _parse_iso_utc(ot, "observed_time")
        category = KNOWLEDGE_CATEGORY_BY_STATUS[status]

        actor_clean = actor_id.strip()
        source_clean = source.strip()
        executor_clean = executor_id.strip() if isinstance(executor_id, str) and executor_id.strip() else None
        critic_clean = critic_id.strip() if isinstance(critic_id, str) and critic_id.strip() else None
        author_clean = author_id.strip() if isinstance(author_id, str) and author_id.strip() else None
        participant_ids = sorted(
            {
                ident
                for ident in (actor_clean, source_clean, executor_clean, critic_clean, author_clean)
                if ident
            }
        )

        if evidence_sha256 is not None:
            ev_digest = validate_sha256_hex(evidence_sha256, label="evidence_sha256")
        elif raw_evidence is not None:
            ev_digest = _sha256_text(raw_evidence)
        else:
            ev_digest = _sha256_text(f"{source.strip()}|{subj}|{pred}|{obj_val}|{ot}")

        with self._session(write=True) as conn:
            next_seq = int(conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM world_assertions").fetchone()[0])
            new_id = f"WA-{next_seq:06d}"
            prev_ver = int(
                conn.execute(
                    "SELECT COALESCE(MAX(version), 0) FROM world_assertions WHERE subject = ? AND predicate = ?",
                    (subj, pred),
                ).fetchone()[0]
            )
            version = prev_ver + 1

            retracted_ids: list[str] = []
            retracted_content_sha256: dict[str, str] = {}
            if supersede_active:
                prev_rows = conn.execute(
                    """
                    SELECT assertion_id FROM world_assertions
                    WHERE subject = ? AND predicate = ?
                      AND status != 'retracted' AND superseded_by IS NULL
                    """,
                    (subj, pred),
                ).fetchall()
                retracted_ids = [str(r["assertion_id"]) for r in prev_rows]
                conn.execute(
                    """
                    UPDATE world_assertions
                    SET status = 'retracted', knowledge_category = 'retracted', superseded_by = ?
                    WHERE subject = ? AND predicate = ?
                      AND status != 'retracted' AND superseded_by IS NULL
                    """,
                    (new_id, subj, pred),
                )
                for old_id in retracted_ids:
                    retracted_row = conn.execute(
                        "SELECT * FROM world_assertions WHERE assertion_id = ?",
                        (old_id,),
                    ).fetchone()
                    if retracted_row is not None:
                        retracted_content_sha256[old_id] = self.assertion_content_sha256(
                            self._row_to_assertion(retracted_row)
                        )

            conn.execute(
                """
                INSERT INTO world_assertions(
                    assertion_id, subject, predicate, object_value, layer, status,
                    knowledge_category, version, confidence, uncertainty, source,
                    method, valid_time, observed_time, superseded_by, evidence_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (
                    new_id,
                    subj,
                    pred,
                    obj_val,
                    layer,
                    status,
                    category,
                    version,
                    conf,
                    unc,
                    source.strip(),
                    method.strip(),
                    vt,
                    ot,
                    ev_digest,
                ),
            )
            content_sha = self._assertion_content_sha256(
                assertion_id=new_id,
                subject=subj,
                predicate=pred,
                object_value=obj_val,
                layer=layer,
                status=status,
                knowledge_category=category,
                version=version,
                confidence=conf,
                uncertainty=unc,
                source=source.strip(),
                method=method.strip(),
                valid_time=vt,
                observed_time=ot,
                superseded_by=None,
                evidence_sha256=ev_digest,
            )
            event_payload: dict[str, Any] = {
                "assertion_id": new_id,
                "subject": subj,
                "predicate": pred,
                "version": version,
                "status": status,
                "knowledge_category": category,
                "evidence_sha256": ev_digest,
                "assertion_digest_version": ASSERTION_DIGEST_VERSION,
                "assertion_content_sha256": content_sha,
                "retracted_ids": retracted_ids,
                "retracted_content_sha256": retracted_content_sha256,
                "participant_ids": participant_ids,
            }
            if executor_clean is not None:
                event_payload["executor_id"] = executor_clean
            if critic_clean is not None:
                event_payload["critic_id"] = critic_clean
            if author_clean is not None:
                event_payload["author_id"] = author_clean
            self._append_event_tx(
                conn,
                event_type="assertion_superseded" if retracted_ids else "assertion_recorded",
                actor_id=actor_clean,
                occurred_at=now,
                payload=event_payload,
            )
            row = conn.execute("SELECT * FROM world_assertions WHERE assertion_id = ?", (new_id,)).fetchone()
            return self._row_to_assertion(row)

    @staticmethod
    def _assertion_content_sha256_v1(
        *,
        assertion_id: str,
        subject: str,
        predicate: str,
        object_value: str,
        layer: str,
        version: int,
        confidence: float,
        uncertainty: float,
        source: str,
        method: str,
        valid_time: str,
        observed_time: str,
        evidence_sha256: str,
    ) -> str:
        """Legacy v1 assertion content digest (13 fields, prior to lifecycle binding)."""
        return _sha256_text(
            _canonical_json(
                {
                    "assertion_id": assertion_id,
                    "subject": subject,
                    "predicate": predicate,
                    "object_value": object_value,
                    "layer": layer,
                    "version": int(version),
                    "confidence": round(float(confidence), 4),
                    "uncertainty": round(float(uncertainty), 4),
                    "source": source,
                    "method": method,
                    "valid_time": valid_time,
                    "observed_time": observed_time,
                    "evidence_sha256": evidence_sha256.lower(),
                }
            )
        )

    @classmethod
    def assertion_content_sha256_v1(cls, assertion: WorldAssertion) -> str:
        """Compute legacy v1 content digest for backward-compatible verification of historical ledgers."""
        return cls._assertion_content_sha256_v1(
            assertion_id=assertion.assertion_id,
            subject=assertion.subject,
            predicate=assertion.predicate,
            object_value=assertion.object_value,
            layer=assertion.layer,
            version=assertion.version,
            confidence=assertion.confidence,
            uncertainty=assertion.uncertainty,
            source=assertion.source,
            method=assertion.method,
            valid_time=assertion.valid_time,
            observed_time=assertion.observed_time,
            evidence_sha256=assertion.evidence_sha256,
        )

    @staticmethod
    def _assertion_content_sha256(
        *,
        assertion_id: str,
        subject: str,
        predicate: str,
        object_value: str,
        layer: str,
        status: str,
        knowledge_category: str,
        version: int,
        confidence: float,
        uncertainty: float,
        source: str,
        method: str,
        valid_time: str,
        observed_time: str,
        superseded_by: str | None,
        evidence_sha256: str,
    ) -> str:
        return _sha256_text(
            _canonical_json(
                {
                    "assertion_id": assertion_id,
                    "subject": subject,
                    "predicate": predicate,
                    "object_value": object_value,
                    "layer": layer,
                    "status": status,
                    "knowledge_category": knowledge_category,
                    "version": int(version),
                    "confidence": round(float(confidence), 4),
                    "uncertainty": round(float(uncertainty), 4),
                    "source": source,
                    "method": method,
                    "valid_time": valid_time,
                    "observed_time": observed_time,
                    "superseded_by": superseded_by,
                    "evidence_sha256": evidence_sha256.lower(),
                }
            )
        )

    @classmethod
    def assertion_content_sha256(cls, assertion: WorldAssertion) -> str:
        """Compute canonical SHA-256 over all assertion fields including lifecycle state."""
        return cls._assertion_content_sha256(
            assertion_id=assertion.assertion_id,
            subject=assertion.subject,
            predicate=assertion.predicate,
            object_value=assertion.object_value,
            layer=assertion.layer,
            status=assertion.status,
            knowledge_category=assertion.knowledge_category,
            version=assertion.version,
            confidence=assertion.confidence,
            uncertainty=assertion.uncertainty,
            source=assertion.source,
            method=assertion.method,
            valid_time=assertion.valid_time,
            observed_time=assertion.observed_time,
            superseded_by=assertion.superseded_by,
            evidence_sha256=assertion.evidence_sha256,
        )

    def verified_snapshot(
        self,
    ) -> tuple[bool, str, tuple[WorldAssertion, ...], tuple[WorldEvent, ...]]:
        """Read and verify assertions plus their event ledger from one SQLite snapshot.

        The explicit read transaction prevents a concurrent writer from changing the
        assertion rows or event chain between integrity verification and projection.
        Returned immutable records remain a consistent point-in-time snapshot after
        the transaction closes.
        """
        with self._session() as conn:
            conn.execute("BEGIN")
            try:
                event_rows = conn.execute(
                    "SELECT * FROM world_events ORDER BY sequence_no ASC"
                ).fetchall()
                events = tuple(
                    WorldEvent(
                        sequence_no=int(row["sequence_no"]),
                        event_id=str(row["event_id"]),
                        event_type=str(row["event_type"]),
                        actor_id=str(row["actor_id"]),
                        occurred_at=str(row["occurred_at"]),
                        payload=json.loads(str(row["payload_json"])),
                        previous_hash=str(row["previous_hash"]),
                        event_hash=str(row["event_hash"]),
                    )
                    for row in event_rows
                )

                expected_prev = GENESIS_HASH
                for idx, ev in enumerate(events, 1):
                    if ev.sequence_no != idx:
                        conn.execute("COMMIT")
                        return False, f"sequence_gap_at_{idx}", (), ()
                    if ev.previous_hash != expected_prev:
                        conn.execute("COMMIT")
                        return False, f"broken_prev_hash_at_{ev.event_id}", (), ()
                    material = _canonical_json(
                        {
                            "sequence_no": ev.sequence_no,
                            "event_id": ev.event_id,
                            "event_type": ev.event_type,
                            "actor_id": ev.actor_id,
                            "occurred_at": ev.occurred_at,
                            "payload": ev.payload,
                            "previous_hash": ev.previous_hash,
                        }
                    )
                    if _sha256_text(material) != ev.event_hash:
                        conn.execute("COMMIT")
                        return False, f"hash_mismatch_at_{ev.event_id}", (), ()
                    expected_prev = ev.event_hash
                head = expected_prev

                replayed: dict[str, dict[str, Any]] = {}
                for ev in events:
                    if ev.event_type in ("assertion_recorded", "assertion_superseded"):
                        aid = str(ev.payload.get("assertion_id", ""))
                        content_sha = str(ev.payload.get("assertion_content_sha256", ""))
                        raw_digest_ver = ev.payload.get("assertion_digest_version")
                        if raw_digest_ver is None:
                            digest_ver = 1
                        elif isinstance(raw_digest_ver, bool) or raw_digest_ver not in (1, 2):
                            conn.execute("COMMIT")
                            return (
                                False,
                                f"unsupported_assertion_digest_version:{aid}:{raw_digest_ver}",
                                (),
                                (),
                            )
                        else:
                            digest_ver = int(raw_digest_ver)
                        if aid and content_sha:
                            replayed[aid] = {
                                "content_sha": content_sha,
                                "digest_version": digest_ver,
                                "status": str(ev.payload.get("status", "")),
                                "knowledge_category": str(ev.payload.get("knowledge_category", "")),
                                "version": int(ev.payload.get("version", 0)),
                                "superseded_by": None,
                            }
                        retracted_digests = ev.payload.get("retracted_content_sha256")
                        for old_id in ev.payload.get("retracted_ids") or []:
                            old_key = str(old_id)
                            if old_key in replayed:
                                replayed[old_key]["status"] = "retracted"
                                replayed[old_key]["knowledge_category"] = "retracted"
                                replayed[old_key]["superseded_by"] = aid
                                if digest_ver >= 2:
                                    if not isinstance(retracted_digests, dict) or old_key not in retracted_digests:
                                        conn.execute("COMMIT")
                                        return (
                                            False,
                                            f"missing_retracted_assertion_digest:{old_key}",
                                            (),
                                            (),
                                        )
                                    try:
                                        replayed[old_key]["content_sha"] = validate_sha256_hex(
                                            str(retracted_digests[old_key]),
                                            label="retracted_content_sha256",
                                        )
                                    except ValueError:
                                        conn.execute("COMMIT")
                                        return (
                                            False,
                                            f"invalid_retracted_assertion_digest:{old_key}",
                                            (),
                                            (),
                                        )
                                    replayed[old_key]["digest_version"] = digest_ver

                assertion_rows = conn.execute(
                    "SELECT * FROM world_assertions ORDER BY seq ASC"
                ).fetchall()
                assertions = tuple(self._row_to_assertion(row) for row in assertion_rows)
                if len(assertions) != len(replayed):
                    conn.execute("COMMIT")
                    return (
                        False,
                        f"assertion_count_mismatch:{len(assertions)}!=events:{len(replayed)}",
                        (),
                        (),
                    )

                for assertion in assertions:
                    try:
                        validate_sha256_hex(assertion.evidence_sha256, label="evidence_sha256")
                    except ValueError:
                        conn.execute("COMMIT")
                        return False, f"invalid_evidence_sha256:{assertion.assertion_id}", (), ()
                    expected = replayed.get(assertion.assertion_id)
                    if expected is None:
                        conn.execute("COMMIT")
                        return False, f"unlogged_assertion:{assertion.assertion_id}", (), ()
                    if expected["digest_version"] == 1:
                        actual_v1 = self.assertion_content_sha256_v1(assertion)
                        if actual_v1 != expected["content_sha"]:
                            conn.execute("COMMIT")
                            if assertion.version != expected["version"]:
                                return (
                                    False,
                                    f"tampered_assertion_version:digest_mismatch_v1:{assertion.assertion_id}",
                                    (),
                                    (),
                                )
                            return (
                                False,
                                f"tampered_assertion_row:digest_mismatch_v1:{assertion.assertion_id}",
                                (),
                                (),
                            )
                    else:
                        actual = self.assertion_content_sha256(assertion)
                        if actual != expected["content_sha"]:
                            conn.execute("COMMIT")
                            if assertion.status != expected["status"]:
                                return (
                                    False,
                                    f"tampered_assertion_status:digest_mismatch:{assertion.assertion_id}",
                                    (),
                                    (),
                                )
                            if assertion.knowledge_category != expected["knowledge_category"]:
                                return (
                                    False,
                                    f"tampered_assertion_category:digest_mismatch:{assertion.assertion_id}",
                                    (),
                                    (),
                                )
                            if assertion.version != expected["version"]:
                                return (
                                    False,
                                    f"tampered_assertion_version:digest_mismatch:{assertion.assertion_id}",
                                    (),
                                    (),
                                )
                            if assertion.superseded_by != expected["superseded_by"]:
                                return (
                                    False,
                                    f"tampered_assertion_superseded_by:digest_mismatch:{assertion.assertion_id}",
                                    (),
                                    (),
                                )
                            return (
                                False,
                                f"tampered_assertion_row:digest_mismatch:{assertion.assertion_id}",
                                (),
                                (),
                            )
                    if assertion.status != expected["status"]:
                        conn.execute("COMMIT")
                        return False, f"tampered_assertion_status:{assertion.assertion_id}", (), ()
                    if assertion.knowledge_category != expected["knowledge_category"]:
                        conn.execute("COMMIT")
                        return False, f"tampered_assertion_category:{assertion.assertion_id}", (), ()
                    if assertion.version != expected["version"]:
                        conn.execute("COMMIT")
                        return False, f"tampered_assertion_version:{assertion.assertion_id}", (), ()
                    if assertion.superseded_by != expected["superseded_by"]:
                        conn.execute("COMMIT")
                        return False, f"tampered_assertion_superseded_by:{assertion.assertion_id}", (), ()

                conn.execute("COMMIT")
                return True, head, assertions, events
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def verify_integrity(self) -> tuple[bool, str]:
        """Verify event chain and assertion state from one consistent SQLite snapshot."""
        ok, detail, _, _ = self.verified_snapshot()
        return ok, detail

    def query(
        self,
        *,
        subject: str | None = None,
        predicate: str | None = None,
        category: str | None = None,
        include_retracted: bool = False,
    ) -> list[WorldAssertion]:
        if category is not None and category not in KNOWLEDGE_CATEGORIES:
            raise ValueError(f"unsupported knowledge category: {category!r}")
        clauses: list[str] = []
        params: list[Any] = []
        if subject is not None:
            clauses.append("subject = ?")
            params.append(subject)
        if predicate is not None:
            clauses.append("predicate = ?")
            params.append(predicate)
        if category is not None:
            clauses.append("knowledge_category = ?")
            params.append(category)
        if not include_retracted and category != "retracted":
            clauses.append("status != 'retracted'")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM world_assertions {where} ORDER BY seq ASC"
        with self._session() as conn:
            return [self._row_to_assertion(r) for r in conn.execute(sql, tuple(params)).fetchall()]

    def list_facts(self, *, subject: str | None = None) -> list[WorldAssertion]:
        return self.query(subject=subject, category="fact")

    def list_hypotheses(self, *, subject: str | None = None) -> list[WorldAssertion]:
        return self.query(subject=subject, category="hypothesis")

    def list_predictions(self, *, subject: str | None = None) -> list[WorldAssertion]:
        return self.query(subject=subject, category="prediction")

    def list_normative_rules(self, *, subject: str | None = None) -> list[WorldAssertion]:
        return self.query(subject=subject, category="normative_rule")

    def detect_contradictions(self) -> list[dict[str, Any]]:
        """Detect active assertions on the same (subject, predicate) with conflicting values."""
        groups: dict[tuple[str, str], list[WorldAssertion]] = {}
        for a in self.query(include_retracted=False):
            groups.setdefault((a.subject, a.predicate), []).append(a)

        conflicts: list[dict[str, Any]] = []
        for (subj, pred), items in sorted(groups.items()):
            distinct_values = sorted({x.object_value for x in items})
            if len(distinct_values) > 1:
                conflicts.append(
                    {
                        "subject": subj,
                        "predicate": pred,
                        "values": distinct_values,
                        "assertion_ids": [x.assertion_id for x in items],
                    }
                )
        return conflicts

    def answer_with_abstention(
        self,
        *,
        subject: str,
        predicate: str,
        max_uncertainty: float = 0.5,
        category: str | None = None,
    ) -> dict[str, Any]:
        """Return grounded value or explicitly abstain when evidence is missing, disputed, or uncertain."""
        matches = self.query(subject=subject, predicate=predicate, category=category, include_retracted=False)
        if not matches:
            return {"abstained": True, "reason": "no_evidence", "value": None, "evidence_ids": []}
        distinct_vals = {m.object_value for m in matches}
        if len(distinct_vals) > 1:
            return {
                "abstained": True,
                "reason": "disputed_contradictory_evidence",
                "value": None,
                "evidence_ids": [m.assertion_id for m in matches],
            }
        latest = matches[-1]
        if latest.uncertainty > max_uncertainty:
            return {
                "abstained": True,
                "reason": "high_epistemic_uncertainty",
                "value": None,
                "evidence_ids": [latest.assertion_id],
            }
        return {
            "abstained": False,
            "reason": "grounded",
            "value": latest.object_value,
            "status": latest.status,
            "knowledge_category": latest.knowledge_category,
            "version": latest.version,
            "confidence": latest.confidence,
            "evidence_sha256": latest.evidence_sha256,
            "evidence_ids": [latest.assertion_id],
        }

    def snapshot_sha256(self) -> str:
        rows = self.query(include_retracted=True)
        payload = json.dumps([a.to_dict() for a in rows], sort_keys=True, ensure_ascii=False)
        return _sha256_text(payload)


# =============================================================================
# W3: UPKB SQL CORE (PR #60) COMPATIBILITY BRIDGE + ED25519 ATTESTATIONS
# =============================================================================
@dataclass(frozen=True)
class VerificationAttestation:
    """Asymmetric Ed25519 (RFC 8032) attestation signed by a pre-registered independent verifier.

    The private signing seed is held exclusively by the verifier and never stored in the
    attestation or exposed to `UPKBSQLBridge`. Verification uses ONLY the pinned 32-byte
    Ed25519 public key stored in the `agents` registry (and optional external key pin).
    """

    assertion_id: str
    verifier_agent_id: str
    verdict: str  # "VERIFIED" | "REJECTED"
    evidence_sha256: str
    checked_at: str
    signature_hex: str
    algorithm: str = "Ed25519"

    @staticmethod
    def canonical_message_bytes(
        *,
        assertion_id: str,
        verifier_agent_id: str,
        verdict: str,
        evidence_sha256: str,
        checked_at: str,
        algorithm: str = "Ed25519",
    ) -> bytes:
        return _canonical_json(
            {
                "algorithm": algorithm,
                "assertion_id": assertion_id,
                "verifier_agent_id": verifier_agent_id,
                "verdict": verdict,
                "evidence_sha256": evidence_sha256.lower(),
                "checked_at": checked_at,
            }
        ).encode("utf-8")

    @classmethod
    def sign(
        cls,
        *,
        assertion_id: str,
        verifier_agent_id: str,
        verdict: str,
        evidence_sha256: str,
        private_key_seed_hex: str,
        checked_at: str | None = None,
    ) -> "VerificationAttestation":
        if verdict not in ("VERIFIED", "REJECTED"):
            raise ValueError(f"unsupported attestation verdict: {verdict!r}")
        if not assertion_id.strip() or not verifier_agent_id.strip():
            raise ValueError("assertion_id and verifier_agent_id must be non-empty")
        ev_sha = validate_sha256_hex(evidence_sha256, label="evidence_sha256")
        seed_hex = validate_sha256_hex(private_key_seed_hex, label="private_key_seed_hex")
        ts = checked_at or _utc_now_iso()
        msg = cls.canonical_message_bytes(
            assertion_id=assertion_id.strip(),
            verifier_agent_id=verifier_agent_id.strip(),
            verdict=verdict,
            evidence_sha256=ev_sha,
            checked_at=ts,
            algorithm="Ed25519",
        )
        sig = _ed25519_sign(bytes.fromhex(seed_hex), msg).hex()
        return cls(
            assertion_id=assertion_id.strip(),
            verifier_agent_id=verifier_agent_id.strip(),
            verdict=verdict,
            evidence_sha256=ev_sha,
            checked_at=ts,
            signature_hex=sig,
            algorithm="Ed25519",
        )

    def verify_signature(self, pinned_public_key_hex: str) -> bool:
        """Verify Ed25519 signature strictly against the verifier's pinned public key."""
        if self.algorithm != "Ed25519":
            return False
        if not isinstance(self.signature_hex, str) or not _ED25519_SIG_HEX_RE.fullmatch(self.signature_hex):
            return False
        try:
            pub_hex = validate_sha256_hex(pinned_public_key_hex, label="ed25519_public_key_hex")
            ev_sha = validate_sha256_hex(self.evidence_sha256, label="evidence_sha256")
        except ValueError:
            return False
        msg = self.canonical_message_bytes(
            assertion_id=self.assertion_id,
            verifier_agent_id=self.verifier_agent_id,
            verdict=self.verdict,
            evidence_sha256=ev_sha,
            checked_at=self.checked_at,
            algorithm=self.algorithm,
        )
        return _ed25519_verify(bytes.fromhex(pub_hex), msg, bytes.fromhex(self.signature_hex))


class UPKBSQLBridge:
    """Allowlisted bridge synchronizing WorldKnowledgeStore assertions with UPKB SQL Core (PR #60).

    Compatible with PR #60 `0001_initial_core.sql` tables (`projects`, `research`, `sources`,
    `claims`, `evidence`, `entity_links`). Enforces `allowed_projects` fail-closed isolation,
    verifies asymmetric Ed25519 attestations against pinned verifier public keys, and preserves
    source/evidence SHA-256 provenance without creating a second authority.
    """

    _STATUS_TO_UPKB_CLAIM = {
        "observed": "supported",
        "derived": "supported",
        "inferred": "unverified",
        "predicted": "unverified",
        "counterfactual": "inconclusive",
        "normative": "supported",
        "disputed": "challenged",
        "retracted": "refuted",
    }

    def __init__(
        self,
        upkb_db_path: Path | str,
        *,
        allowed_projects: frozenset[str],
        pinned_verifier_pubkeys: dict[str, str] | None = None,
        revoked_verifier_pubkeys: frozenset[str] = frozenset(),
        pinned_provenance_issuer_pubkeys: dict[str, str] | None = None,
        revoked_provenance_issuer_pubkeys: frozenset[str] = frozenset(),
        max_attestation_age_s: float = 86400.0,
        max_future_skew_s: float = 300.0,
    ) -> None:
        if not allowed_projects:
            raise PermissionError("access_denied: allowed_projects must be non-empty")
        if not math.isfinite(max_attestation_age_s) or max_attestation_age_s <= 0.0:
            raise ValueError("max_attestation_age_s must be a positive finite number")
        if not math.isfinite(max_future_skew_s) or max_future_skew_s < 0.0:
            raise ValueError("max_future_skew_s must be a non-negative finite number")
        self.db_path = Path(upkb_db_path)
        self.allowed_projects = frozenset(allowed_projects)
        self.pinned_verifier_pubkeys: dict[str, str] = {
            k.strip(): validate_sha256_hex(v, label=f"pinned_pubkey[{k}]")
            for k, v in (pinned_verifier_pubkeys or {}).items()
        }
        self.revoked_verifier_pubkeys: frozenset[str] = frozenset(
            validate_sha256_hex(v, label="revoked_pubkey") for v in revoked_verifier_pubkeys
        )
        self.pinned_provenance_issuer_pubkeys: dict[str, str] = {
            k.strip(): validate_sha256_hex(v, label=f"pinned_provenance_issuer_pubkey[{k}]")
            for k, v in (pinned_provenance_issuer_pubkeys or {}).items()
        }
        self.revoked_provenance_issuer_pubkeys: frozenset[str] = frozenset(
            validate_sha256_hex(v, label="revoked_provenance_issuer_pubkey")
            for v in revoked_provenance_issuer_pubkeys
        )
        self.max_attestation_age_s = float(max_attestation_age_s)
        self.max_future_skew_s = float(max_future_skew_s)

    def _check_project(self, project_id: str) -> None:
        if project_id not in self.allowed_projects:
            raise PermissionError(f"access_denied: project {project_id!r} outside allowed_projects")

    def ensure_compatible_schema(self) -> None:
        """Create minimal PR #60-compatible tables if initializing a fresh disposable SQLite DB."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        try:
            existing_table = conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name LIMIT 1"
            ).fetchone()
            if existing_table is not None:
                raise RuntimeError(
                    "reduced_schema_initializer_requires_empty_database: "
                    f"found existing table {existing_table[0]!r}; "
                    "apply the authoritative UPKB SQL Core migrations instead"
                )
            with conn:
                conn.executescript(
                    """
                    PRAGMA foreign_keys = ON;
                    CREATE TABLE IF NOT EXISTS projects (
                        project_id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        description TEXT NOT NULL DEFAULT '',
                        lifecycle_status TEXT NOT NULL DEFAULT 'active',
                        confidence_status TEXT NOT NULL DEFAULT 'UNKNOWN',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        metadata_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(metadata_json))
                    );
                    CREATE TABLE IF NOT EXISTS research (
                        research_id TEXT PRIMARY KEY,
                        project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
                        title TEXT NOT NULL,
                        question TEXT NOT NULL,
                        lifecycle_status TEXT NOT NULL DEFAULT 'analyzing',
                        confidence_status TEXT NOT NULL DEFAULT 'REPORTED',
                        owner_agent_id TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        conclusions_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(conclusions_json))
                    );
                    CREATE TABLE IF NOT EXISTS sources (
                        source_id TEXT PRIMARY KEY,
                        project_id TEXT REFERENCES projects(project_id) ON DELETE RESTRICT,
                        source_type TEXT NOT NULL,
                        canonical_uri TEXT NOT NULL,
                        title TEXT NOT NULL DEFAULT '',
                        publisher TEXT,
                        observed_at TEXT NOT NULL,
                        content_sha256 TEXT CHECK(content_sha256 IS NULL OR length(content_sha256) = 64),
                        license_id TEXT,
                        provenance_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(provenance_json))
                    );
                    CREATE TABLE IF NOT EXISTS claims (
                        claim_id TEXT PRIMARY KEY,
                        research_id TEXT NOT NULL REFERENCES research(research_id) ON DELETE RESTRICT,
                        statement TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'unverified',
                        confidence REAL CHECK(confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0)),
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS evidence (
                        evidence_id TEXT PRIMARY KEY,
                        claim_id TEXT NOT NULL REFERENCES claims(claim_id) ON DELETE RESTRICT,
                        source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE RESTRICT,
                        evidence_role TEXT NOT NULL DEFAULT 'supports',
                        excerpt TEXT NOT NULL DEFAULT '',
                        locator TEXT NOT NULL DEFAULT '',
                        verifier_agent_id TEXT,
                        verification_status TEXT NOT NULL DEFAULT 'UNVERIFIED',
                        observed_at TEXT NOT NULL,
                        artifact_sha256 TEXT CHECK(artifact_sha256 IS NULL OR length(artifact_sha256) = 64)
                    );
                    """
                )
        finally:
            conn.close()

    def export_store_to_upkb(
        self,
        store: WorldKnowledgeStore,
        *,
        project_id: str,
        research_id: str,
        attestations: tuple[VerificationAttestation, ...] = (),
        reference_time: str | None = None,
        disallowed_verifier_ids_by_assertion: Mapping[str, frozenset[str]] | None = None,
        provenance_receipts_by_assertion: Mapping[str, str | bytes] | None = None,
    ) -> dict[str, int]:
        """Project versioned assertions from WorldKnowledgeStore into UPKB SQL Core tables.

        Strict trust rules (P0-B / G3):
        1. `observed`/`derived` assertions are NEVER auto-promoted to `'VERIFIED'`; they default to `'REPORTED'`.
        2. This bridge NEVER auto-registers or creates verifier agents in the `agents` table.
        3. Promoting an assertion to `'VERIFIED'` requires a fresh, Ed25519-signed `VerificationAttestation`
           matching the assertion's `evidence_sha256`, issued by a PRE-REGISTERED agent in `agents` with
           `agent_kind = 'verifier'` AND `trust_level = 'verified'`, externally pinned, non-revoked,
           and independent from the assertion's `source`, recording `actor_id`, and any caller-supplied
           executor/critic/author identities.
        """
        self._check_project(project_id)
        # Verify and capture assertions plus their event ledger in one read snapshot.
        integrity_ok, integrity_detail, assertions, snapshot_events = store.verified_snapshot()
        if not integrity_ok:
            raise ValueError(f"world_store_integrity_failed:{integrity_detail}")

        now = _utc_now_iso()
        ref_dt = _parse_iso_utc(reference_time or now, "reference_time")

        # Extract all ledger-recorded participant identities (actor, executor, critic, author,
        # participant_ids) from the same integrity-verified hash-chained snapshot.
        assertion_participants: dict[str, set[str]] = {}
        for ev in snapshot_events:
            if ev.event_type in ("assertion_recorded", "assertion_superseded"):
                aid = str(ev.payload.get("assertion_id", ""))
                if not aid:
                    continue
                identities = assertion_participants.setdefault(aid, set())
                if isinstance(ev.actor_id, str) and ev.actor_id.strip():
                    identities.add(ev.actor_id.strip())
                for key in ("executor_id", "critic_id", "author_id"):
                    val = ev.payload.get(key)
                    if isinstance(val, str) and val.strip():
                        identities.add(val.strip())
                raw_participants = ev.payload.get("participant_ids")
                if isinstance(raw_participants, list):
                    for item in raw_participants:
                        if isinstance(item, str) and item.strip():
                            identities.add(item.strip())

        assertion_ids = {assertion.assertion_id for assertion in assertions}
        attest_by_id: dict[str, VerificationAttestation] = {}
        attest_checked_dt: dict[str, datetime] = {}
        for att in attestations:
            if att.assertion_id in attest_by_id:
                raise ValueError(
                    f"duplicate_attestation_assertion_id: {att.assertion_id!r}"
                )
            if att.assertion_id not in assertion_ids:
                raise ValueError(
                    f"unknown_attestation_assertion_id: {att.assertion_id!r}"
                )
            try:
                checked_dt = _parse_iso_utc(att.checked_at, "attestation.checked_at")
            except ValueError as exc:
                raise PermissionError(f"invalid_attestation_timestamp: {exc}") from exc
            age_s = (ref_dt - checked_dt).total_seconds()
            if age_s > self.max_attestation_age_s:
                raise PermissionError(
                    f"stale_attestation: attestation for {att.assertion_id!r} "
                    f"age {age_s:.1f}s exceeds max {self.max_attestation_age_s:.1f}s"
                )
            if -age_s > self.max_future_skew_s:
                raise PermissionError(
                    f"future_dated_attestation: attestation for {att.assertion_id!r} "
                    f"is {-age_s:.1f}s in the future"
                )
            attest_by_id[att.assertion_id] = att
            attest_checked_dt[att.assertion_id] = checked_dt

        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON;")

            # Fail-closed check: every verifier referenced in attestations MUST be pre-registered,
            # trusted, have a pinned Ed25519 public key, and pass asymmetric signature verification
            if attest_by_id:
                has_agents = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agents'"
                ).fetchone()
                if has_agents is None:
                    raise PermissionError("access_denied: agents registry table is required for VERIFIED attestations")
                for att in attest_by_id.values():
                    row_ag = conn.execute(
                        "SELECT agent_kind, trust_level, metadata_json FROM agents WHERE agent_id = ?",
                        (att.verifier_agent_id,),
                    ).fetchone()
                    if row_ag is None:
                        raise PermissionError(
                            f"unregistered_verifier: agent {att.verifier_agent_id!r} is not pre-registered"
                        )
                    if str(row_ag["agent_kind"]) != "verifier" or str(row_ag["trust_level"]) != "verified":
                        raise PermissionError(
                            f"untrusted_verifier: agent {att.verifier_agent_id!r} must have "
                            f"agent_kind='verifier' and trust_level='verified'"
                        )
                    try:
                        meta = json.loads(str(row_ag["metadata_json"] or "{}"))
                    except Exception as exc:
                        raise PermissionError("invalid_verifier_metadata_json") from exc
                    if bool(meta.get("ed25519_key_revoked", False)):
                        raise PermissionError(
                            f"revoked_verifier_key: verifier {att.verifier_agent_id!r} key is revoked"
                        )
                    db_pub = meta.get("ed25519_public_key_hex")
                    if not isinstance(db_pub, str):
                        raise PermissionError(
                            f"missing_pinned_pubkey: verifier {att.verifier_agent_id!r} has no ed25519_public_key_hex"
                        )
                    try:
                        db_pub_norm = validate_sha256_hex(db_pub, label="ed25519_public_key_hex")
                    except ValueError as exc:
                        raise PermissionError("invalid_pinned_pubkey_format") from exc
                    if db_pub_norm in self.revoked_verifier_pubkeys:
                        raise PermissionError(
                            f"revoked_verifier_key: public key for {att.verifier_agent_id!r} is on revocation list"
                        )

                    # External trust anchor is MANDATORY for every verifier issuing attestations:
                    # SQLite `agents.metadata_json` is only a secondary copy checked for drift/tampering.
                    if att.verifier_agent_id not in self.pinned_verifier_pubkeys:
                        raise PermissionError(
                            f"missing_external_trust_anchor: verifier {att.verifier_agent_id!r} "
                            f"is not pinned in pinned_verifier_pubkeys"
                        )
                    pinned_pub = self.pinned_verifier_pubkeys[att.verifier_agent_id]
                    if pinned_pub in self.revoked_verifier_pubkeys:
                        raise PermissionError(
                            f"revoked_verifier_key: pinned key for {att.verifier_agent_id!r} is on revocation list"
                        )
                    if pinned_pub != db_pub_norm:
                        raise PermissionError(
                            f"pinned_pubkey_mismatch: DB key for {att.verifier_agent_id!r} does not match external pin"
                        )

                    if not att.verify_signature(pinned_pub):
                        raise PermissionError(
                            f"invalid_ed25519_signature: attestation for {att.assertion_id!r} failed signature check"
                        )

            with conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO projects(
                        project_id, name, description, lifecycle_status,
                        confidence_status, created_at, updated_at, metadata_json
                    ) VALUES (?, ?, '', 'active', 'REPORTED', ?, ?, '{}')
                    """,
                    (project_id, project_id, now, now),
                )
                # research_id is globally unique in UPKB SQL Core. Never attach claims to
                # an existing research record owned by another project.
                existing_research = conn.execute(
                    "SELECT project_id FROM research WHERE research_id = ?",
                    (research_id,),
                ).fetchone()
                if existing_research is not None and str(existing_research["project_id"]) != project_id:
                    raise PermissionError(
                        f"research_project_mismatch: research_id {research_id!r} belongs to "
                        f"project {existing_research['project_id']!r}, not {project_id!r}"
                    )

                conn.execute(
                    """
                    INSERT OR IGNORE INTO research(
                        research_id, project_id, title, question,
                        lifecycle_status, confidence_status, created_at, updated_at, conclusions_json
                    ) VALUES (?, ?, ?, ?, 'analyzing', 'REPORTED', ?, ?, '[]')
                    """,
                    (research_id, project_id, f"World Memory {research_id}", "Epistemic world assertions", now, now),
                )

                # Re-read after insert/ignore while the write transaction is still held.
                research_owner = conn.execute(
                    "SELECT project_id FROM research WHERE research_id = ?",
                    (research_id,),
                ).fetchone()
                if research_owner is None or str(research_owner["project_id"]) != project_id:
                    raise PermissionError(
                        f"research_project_mismatch: research_id {research_id!r} is not owned by {project_id!r}"
                    )

                exported_claims = 0
                exported_evidence = 0
                for a in assertions:
                    ev_sha = validate_sha256_hex(a.evidence_sha256, label="evidence_sha256")
                    claim_id = f"{project_id}:{a.assertion_id}"
                    # A source URI can publish changing content. Version the UPKB source
                    # identity by the assertion's validated evidence digest so INSERT OR IGNORE
                    # cannot silently preserve a stale digest for the same project/URI.
                    source_identity = _sha256_text(
                        _canonical_json(
                            {
                                "identity_version": 1,
                                "project_id": project_id,
                                "canonical_uri": a.source,
                                "content_sha256": ev_sha,
                            }
                        )
                    )
                    source_id = f"SRC:{source_identity}"
                    evidence_id = f"EV:{project_id}:{a.assertion_id}"
                    claim_status = self._STATUS_TO_UPKB_CLAIM.get(a.status, "unverified")
                    statement = (
                        f"[{a.knowledge_category}|v{a.version}|{a.layer}] "
                        f"{a.subject}.{a.predicate} = {a.object_value}"
                    )
                    prov_json = _canonical_json(
                        {
                            "assertion_id": a.assertion_id,
                            "layer": a.layer,
                            "status": a.status,
                            "knowledge_category": a.knowledge_category,
                            "version": a.version,
                            "superseded_by": a.superseded_by,
                            "source_identity_version": 1,
                            "source_content_sha256": ev_sha,
                        }
                    )
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO sources(
                            source_id, project_id, source_type, canonical_uri,
                            title, observed_at, content_sha256, provenance_json
                        ) VALUES (?, ?, 'runtime', ?, ?, ?, ?, ?)
                        """,
                        (source_id, project_id, a.source, a.source, a.observed_time, ev_sha, prov_json),
                    )
                    conn.execute(
                        """
                        INSERT INTO claims(claim_id, research_id, statement, status, confidence, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(claim_id) DO UPDATE SET
                            statement = excluded.statement,
                            status = excluded.status,
                            confidence = excluded.confidence
                        """,
                        (claim_id, research_id, statement, claim_status, a.confidence, a.observed_time),
                    )
                    exported_claims += 1

                    att = attest_by_id.get(a.assertion_id)
                    if att is not None:
                        if att.evidence_sha256.lower() != ev_sha:
                            raise ValueError(
                                f"attestation_evidence_mismatch: {a.assertion_id} digest does not match assertion"
                            )
                        try:
                            observed_dt = _parse_iso_utc(a.observed_time, "assertion.observed_time")
                        except ValueError as exc:
                            raise PermissionError(
                                f"invalid_assertion_observed_time: assertion {a.assertion_id!r} "
                                f"has invalid observed_time: {exc}"
                            ) from exc
                        if attest_checked_dt[a.assertion_id] < observed_dt:
                            raise PermissionError(
                                f"stale_attestation_predates_assertion: attestation for {a.assertion_id!r} "
                                f"predates assertion observed_time"
                            )
                        ledger_identities = assertion_participants.get(a.assertion_id, set())
                        extra_disallowed = (
                            disallowed_verifier_ids_by_assertion.get(a.assertion_id, frozenset())
                            if disallowed_verifier_ids_by_assertion is not None
                            else frozenset()
                        )
                        forbidden_identities = {a.source.strip(), *ledger_identities, *extra_disallowed}
                        if att.verifier_agent_id in forbidden_identities:
                            raise PermissionError(
                                f"self_verification_forbidden: verifier {att.verifier_agent_id!r} "
                                f"cannot verify own assertion {a.assertion_id}"
                            )
                        if att.verdict == "VERIFIED" and a.status != "retracted":
                            raw_receipt = (
                                provenance_receipts_by_assertion.get(a.assertion_id)
                                if provenance_receipts_by_assertion is not None
                                else None
                            )
                            if raw_receipt is None:
                                raise PermissionError(
                                    f"missing_verified_provenance_receipt: VERIFIED promotion for {a.assertion_id!r} "
                                    f"requires a content-addressed provenance receipt matching evidence_sha256"
                                )
                            receipt_identities = _extract_verified_provenance_identities(
                                raw_receipt,
                                conn=conn,
                                expected_evidence_sha256=ev_sha,
                                expected_project_id=project_id,
                                expected_subject=a.subject,
                                expected_predicate=a.predicate,
                                assertion_id=a.assertion_id,
                                pinned_issuer_pubkeys=self.pinned_provenance_issuer_pubkeys,
                                revoked_pubkeys=self.revoked_provenance_issuer_pubkeys | self.revoked_verifier_pubkeys,
                            )
                            if att.verifier_agent_id in receipt_identities:
                                raise PermissionError(
                                    f"self_verification_forbidden: verifier {att.verifier_agent_id!r} "
                                    f"collides with verified provenance receipt participant for {a.assertion_id}"
                                )
                            ver_status = "VERIFIED"
                            ver_actor: str | None = att.verifier_agent_id
                        else:
                            ver_status = "REJECTED"
                            ver_actor = att.verifier_agent_id
                    elif a.status == "retracted":
                        ver_status = "REJECTED"
                        ver_actor = None
                    elif a.status in ("observed", "derived"):
                        ver_status = "REPORTED"
                        ver_actor = None
                    else:
                        ver_status = "UNVERIFIED"
                        ver_actor = None

                    ev_role = "contradicts" if a.status in ("disputed", "retracted") else "supports"
                    conn.execute(
                        """
                        INSERT INTO evidence(
                            evidence_id, claim_id, source_id, evidence_role,
                            excerpt, locator, verifier_agent_id, verification_status, observed_at, artifact_sha256
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(evidence_id) DO UPDATE SET
                            claim_id = excluded.claim_id,
                            source_id = excluded.source_id,
                            evidence_role = excluded.evidence_role,
                            excerpt = excluded.excerpt,
                            locator = excluded.locator,
                            verifier_agent_id = excluded.verifier_agent_id,
                            verification_status = excluded.verification_status,
                            observed_at = excluded.observed_at,
                            artifact_sha256 = excluded.artifact_sha256
                        """,
                        (
                            evidence_id,
                            claim_id,
                            source_id,
                            ev_role,
                            a.object_value[:240],
                            f"{a.subject}.{a.predicate}#v{a.version}",
                            ver_actor,
                            ver_status,
                            a.observed_time,
                            ev_sha,
                        ),
                    )
                    exported_evidence += 1

            return {"claims": exported_claims, "evidence": exported_evidence}
        finally:
            conn.close()

    def read_project_claims(self, project_id: str) -> list[dict[str, Any]]:
        """Read-only project-scoped query verifying exported claims and evidence digests."""
        self._check_project(project_id)
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA query_only = ON;")
            rows = conn.execute(
                """
                SELECT c.claim_id, c.statement, c.status, c.confidence,
                       e.evidence_id, e.verification_status, e.artifact_sha256, e.locator
                FROM claims c
                JOIN research r ON r.research_id = c.research_id
                LEFT JOIN evidence e ON e.claim_id = c.claim_id
                WHERE r.project_id = ?
                ORDER BY c.claim_id ASC
                """,
                (project_id,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def publish_authorized_proposal(
        self,
        *,
        executor_ctx: Any,
        knowledge_write_proposal: Any,
        proposal_envelope: Any,
        publication_authorization: Any,
        decision_envelope: Any,
        verification_attestation: Any,
        research_task: Any,
        hypothesis_set: Any,
        evidence_bundle: Any,
        experiment_spec: Any,
        manifest: Any,
        execution_receipt: Any,
        raw_provenance_receipt: str,
        telemetry_envelope: Any,
        source_actor_provenance: Any,
        recording_provenance: Any,
        critic_report: Any,
        critic_review_envelope: Any,
        expected_input_digest: str,
        expected_output_digest: str,
        input_artifacts: Any = None,
        output_artifacts: Any = None,
        expected_prebound_critic_id: str | None = None,
        extra_upstream_participant_ids: tuple[str, ...] | list[str] | frozenset[str] = (),
        task_evidence_v2_context: Any = None,
    ) -> Any:
        """W5-S5-B `T11` explicit publication boundary into authoritative UPKB SQL Core (`0001–0006`).

        Accepts ZERO caller-supplied timestamp/skew overrides (exclusive internal clock on `executor_ctx`).
        """
        from .w5_publication_bridge import _execute_t11_publish_via_bridge

        return _execute_t11_publish_via_bridge(
            upkb_db_path=self.db_path,
            bridge_allowed_projects=self.allowed_projects,
            executor_ctx=executor_ctx,
            knowledge_write_proposal=knowledge_write_proposal,
            proposal_envelope=proposal_envelope,
            publication_authorization=publication_authorization,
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

    def recover_inflight_publications(self, *, executor_ctx: Any) -> Any:
        """W5-S5-B deterministic crash / `SIGKILL` recovery reconciling staging against UPKB `world_events` outbox."""
        from .w5_publication_bridge import _recover_t11_inflight_via_bridge

        return _recover_t11_inflight_via_bridge(
            upkb_db_path=self.db_path,
            executor_ctx=executor_ctx,
        )


# =============================================================================
# ARTEX CLEAN-ROOM DUAL-GRAPH MEMORY (PERSISTENT SQLITE)
# =============================================================================
@dataclass(frozen=True)
class ExplorationRecord:
    task_id: str
    action_hash: str
    predicted_success: float
    actual_success: bool
    evidence_sha256: str


class DualGraphMemory:
    """Persistent SQLite-backed Dual-Graph (Asset Graph + Exploration Graph) inspired by ARTEX."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self._is_memory = db_path is None or str(db_path) == ":memory:"
        self._db_target = ":memory:" if self._is_memory else str(Path(db_path))
        self._mem_conn: sqlite3.Connection | None = None
        if not self._is_memory:
            Path(self._db_target).parent.mkdir(parents=True, exist_ok=True)
        else:
            self._mem_conn = sqlite3.connect(":memory:", isolation_level=None)
            self._mem_conn.row_factory = sqlite3.Row
        self._init_db()

    @contextlib.contextmanager
    def _session(self, *, write: bool = False):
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
        conn.execute("PRAGMA busy_timeout = 15000;")
        try:
            if write:
                for attempt in range(25):
                    try:
                        conn.execute("BEGIN IMMEDIATE")
                        break
                    except sqlite3.OperationalError as exc:
                        if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                            raise
                        if attempt == 24:
                            raise
                        time.sleep(0.01 * (attempt + 1))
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

    def close(self) -> None:
        if self._mem_conn is not None:
            self._mem_conn.close()
            self._mem_conn = None

    def _init_db(self) -> None:
        if not self._is_memory:
            conn = sqlite3.connect(self._db_target, timeout=15)
            try:
                conn.execute("PRAGMA busy_timeout = 15000;")
                conn.execute("PRAGMA journal_mode = WAL;")
            finally:
                conn.close()
        with self._session(write=True) as conn:
            _reject_upkb_sql_core_connection(conn, runtime_name="DualGraphMemory")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS asset_nodes (
                    asset_key TEXT PRIMARY KEY,
                    asset_type TEXT NOT NULL,
                    attributes_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS exploration_edges (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    action_hash TEXT NOT NULL,
                    predicted_success REAL NOT NULL,
                    actual_success INTEGER NOT NULL,
                    evidence_sha256 TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_exp_task ON exploration_edges(task_id)")

    def upsert_asset(self, asset_key: str, asset_type: str, attributes: dict[str, Any]) -> None:
        attrs_json = json.dumps(attributes, sort_keys=True, ensure_ascii=False)
        with self._session(write=True) as conn:
            conn.execute(
                """
                INSERT INTO asset_nodes(asset_key, asset_type, attributes_json)
                VALUES (?, ?, ?)
                ON CONFLICT(asset_key) DO UPDATE SET
                    asset_type = excluded.asset_type,
                    attributes_json = excluded.attributes_json
                """,
                (asset_key, asset_type, attrs_json),
            )

    def get_asset(self, asset_key: str) -> dict[str, Any] | None:
        with self._session() as conn:
            row = conn.execute("SELECT * FROM asset_nodes WHERE asset_key = ?", (asset_key,)).fetchone()
            if row is None:
                return None
            return {
                "asset_key": str(row["asset_key"]),
                "asset_type": str(row["asset_type"]),
                "attributes": json.loads(str(row["attributes_json"])),
            }

    def record_exploration(
        self,
        *,
        task_id: str,
        action_repr: str,
        predicted_success: float,
        actual_success: bool,
        raw_evidence: str,
    ) -> ExplorationRecord:
        action_hash = action_fingerprint(action_repr)
        ev_hash = _sha256_text(raw_evidence)
        pred = round(max(0.0, min(1.0, float(predicted_success))), 4)
        with self._session(write=True) as conn:
            conn.execute(
                """
                INSERT INTO exploration_edges(task_id, action_hash, predicted_success, actual_success, evidence_sha256)
                VALUES (?, ?, ?, ?, ?)
                """,
                (task_id, action_hash, pred, 1 if actual_success else 0, ev_hash),
            )
        return ExplorationRecord(
            task_id=task_id,
            action_hash=action_hash,
            predicted_success=pred,
            actual_success=bool(actual_success),
            evidence_sha256=ev_hash,
        )

    def failed_action_hashes(self, task_id: str) -> set[str]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT DISTINCT action_hash FROM exploration_edges WHERE task_id = ? AND actual_success = 0",
                (task_id,),
            ).fetchall()
            return {str(r["action_hash"]) for r in rows}


# =============================================================================
# W2: OUTCOME-BASED D-JEPA TRAINING, WEIGHT SERIALIZATION & LEAKAGE GUARD
# =============================================================================
@dataclass(frozen=True)
class CandidateAction:
    action_id: str
    action_repr: str
    features: dict[str, float]


@dataclass(frozen=True)
class OutcomeEpisode:
    winner: CandidateAction
    loser: CandidateAction | None
    winner_passed: bool
    failed_hashes: frozenset[str] = frozenset()
    task_id: str = ""


class BaselineUniformScorer:
    """Unlearned baseline ranker outputting constant neutral probability (0.5) for W2 comparison."""

    def score(
        self,
        candidate: CandidateAction,
        failed_hashes: set[str] | frozenset[str] | None = None,
    ) -> tuple[float, float]:
        return 0.0, 0.5

    def rank(
        self,
        candidates: list[CandidateAction],
        failed_hashes: set[str] | frozenset[str] | None = None,
    ) -> list[dict[str, Any]]:
        return [{"action_id": c.action_id, "score": 0.0, "predicted_prob": 0.5} for c in candidates]


class DJEPACandidateScorer:
    """Trainable decision-aligned candidate scorer (pairwise Bradley-Terry + logistic calibration)."""

    DEFAULT_FEATURES = (
        "grounded",
        "low_risk",
        "novel_vs_failed",
        "repeat_failure_penalty",
        "reversibility",
    )

    def __init__(self, weights: dict[str, float] | None = None, bias: float = 0.0) -> None:
        self.weights: dict[str, float] = dict(
            weights
            if weights is not None
            else {k: 0.0 for k in self.DEFAULT_FEATURES}
        )
        self.bias = float(bias)
        self.updates: int = 0

    def _featurize(
        self,
        candidate: CandidateAction,
        failed_hashes: set[str] | frozenset[str] | None = None,
    ) -> dict[str, float]:
        fp = action_fingerprint(candidate.action_repr)
        is_repeat_fail = bool(failed_hashes and fp in failed_hashes)
        feats = dict(candidate.features)
        feats["novel_vs_failed"] = 0.0 if is_repeat_fail else 1.0
        feats["repeat_failure_penalty"] = 1.0 if is_repeat_fail else 0.0
        return feats

    def score(
        self,
        candidate: CandidateAction,
        failed_hashes: set[str] | frozenset[str] | None = None,
    ) -> tuple[float, float]:
        feats = self._featurize(candidate, failed_hashes=failed_hashes)
        z = self.bias + sum(self.weights.get(k, 0.0) * float(v) for k, v in feats.items())
        z = max(-20.0, min(20.0, z))
        prob = 1.0 / (1.0 + math.exp(-z))
        return round(z, 4), round(prob, 4)

    def rank(
        self,
        candidates: list[CandidateAction],
        failed_hashes: set[str] | frozenset[str] | None = None,
    ) -> list[dict[str, Any]]:
        scored = []
        for cand in candidates:
            s, p = self.score(cand, failed_hashes=failed_hashes)
            scored.append({"action_id": cand.action_id, "score": s, "predicted_prob": p})
        scored.sort(key=lambda x: (x["score"], x["action_id"]), reverse=True)
        return scored

    def update_from_outcome(
        self,
        *,
        winner: CandidateAction,
        loser: CandidateAction | None = None,
        winner_passed: bool = True,
        failed_hashes: set[str] | frozenset[str] | None = None,
        lr: float = 0.25,
        l2: float = 0.001,
    ) -> dict[str, float]:
        """Online D-JEPA update: point-wise logistic calibration + pairwise Bradley-Terry gradient step."""
        w_feats = self._featurize(winner, failed_hashes=failed_hashes)
        all_keys = set(self.weights.keys()) | set(w_feats.keys())

        _, p_w = self.score(winner, failed_hashes=failed_hashes)
        y_w = 1.0 if winner_passed else 0.0
        err_w = y_w - p_w
        for k in all_keys:
            w_old = self.weights.get(k, 0.0)
            self.weights[k] = max(-6.0, min(6.0, w_old + lr * (err_w * float(w_feats.get(k, 0.0)) - l2 * w_old)))
        self.bias = max(-6.0, min(6.0, self.bias + lr * err_w))

        pair_loss = 0.0
        if loser is not None:
            l_feats = self._featurize(loser, failed_hashes=failed_hashes)
            all_keys |= set(l_feats.keys())
            _, p_l = self.score(loser, failed_hashes=failed_hashes)
            if winner_passed:
                err_l = 0.0 - p_l
                for k in all_keys:
                    w_old = self.weights.get(k, 0.0)
                    self.weights[k] = max(-6.0, min(6.0, w_old + lr * (err_l * float(l_feats.get(k, 0.0)) - l2 * w_old)))
                self.bias = max(-6.0, min(6.0, self.bias + lr * err_l))

                s_w_now, _ = self.score(winner, failed_hashes=failed_hashes)
                s_l_now, _ = self.score(loser, failed_hashes=failed_hashes)
                diff = max(-20.0, min(20.0, s_w_now - s_l_now))
                p_pair = 1.0 / (1.0 + math.exp(-diff))
                pair_loss = round(-math.log(max(p_pair, 1e-12)), 4)
                pair_err = 1.0 - p_pair
                for k in all_keys:
                    grad = float(w_feats.get(k, 0.0)) - float(l_feats.get(k, 0.0))
                    w_old = self.weights.get(k, 0.0)
                    self.weights[k] = max(-6.0, min(6.0, w_old + lr * pair_err * grad))

        self.updates += 1
        return {"pair_loss": pair_loss, "winner_prob_before": p_w, "updates": float(self.updates)}

    def train_on_outcomes(self, episodes: list[OutcomeEpisode], epochs: int = 8, lr: float = 0.25) -> list[float]:
        """Train scorer over outcome episodes and return mean pairwise loss per epoch."""
        losses: list[float] = []
        for _ in range(max(1, epochs)):
            ep_losses: list[float] = []
            for ep in episodes:
                res = self.update_from_outcome(
                    winner=ep.winner,
                    loser=ep.loser,
                    winner_passed=ep.winner_passed,
                    failed_hashes=ep.failed_hashes,
                    lr=lr,
                )
                ep_losses.append(res["pair_loss"])
            losses.append(round(sum(ep_losses) / max(1, len(ep_losses)), 4))
        return losses

    def to_payload(self, *, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        core = {
            "schema_version": "djepa-weights@v1",
            "weights": {k: round(float(v), 6) for k, v in sorted(self.weights.items())},
            "bias": round(float(self.bias), 6),
            "updates": int(self.updates),
            "metadata": dict(metadata or {}),
        }
        digest = _sha256_text(_canonical_json(core))
        return {**core, "weights_sha256": digest}

    def save_weights(self, path: Path | str, *, metadata: dict[str, Any] | None = None) -> str:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = self.to_payload(metadata=metadata)
        target.write_text(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        return str(payload["weights_sha256"])

    @classmethod
    def load_weights(cls, path: Path | str) -> "DJEPACandidateScorer":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        saved_sha = str(payload.get("weights_sha256", ""))
        core = {k: v for k, v in payload.items() if k != "weights_sha256"}
        recomputed = _sha256_text(_canonical_json(core))
        if saved_sha != recomputed:
            raise ValueError("corrupted D-JEPA weights: SHA-256 checksum mismatch")
        scorer = cls(weights={k: float(v) for k, v in payload["weights"].items()}, bias=float(payload["bias"]))
        scorer.updates = int(payload.get("updates", 0))
        return scorer


def verify_no_split_leakage(
    train_episodes: list[OutcomeEpisode],
    eval_episodes: list[OutcomeEpisode],
) -> tuple[bool, list[str]]:
    """Fail-closed train/eval leakage guard checking task_ids and action fingerprints."""
    train_tasks = {e.task_id for e in train_episodes if e.task_id}
    train_fps: set[str] = set()
    for e in train_episodes:
        train_fps.add(action_fingerprint(e.winner.action_repr))
        if e.loser is not None:
            train_fps.add(action_fingerprint(e.loser.action_repr))

    leaks: list[str] = []
    for idx, e in enumerate(eval_episodes):
        if e.task_id and e.task_id in train_tasks:
            leaks.append(f"task_id_leak:{e.task_id}")
        w_fp = action_fingerprint(e.winner.action_repr)
        if w_fp in train_fps:
            leaks.append(f"winner_fp_leak:eval_{idx}:{w_fp}")
        if e.loser is not None:
            l_fp = action_fingerprint(e.loser.action_repr)
            if l_fp in train_fps:
                leaks.append(f"loser_fp_leak:eval_{idx}:{l_fp}")
    return len(leaks) == 0, leaks


def compute_brier_score(predictions_by_id: dict[str, float], ground_truth_by_id: dict[str, bool]) -> float:
    """Non-circular Brier score strictly pairing each action_id's predicted probability with independent truth."""
    if not ground_truth_by_id:
        raise ValueError("ground_truth_by_id must be non-empty")
    total = 0.0
    for action_id, truth in ground_truth_by_id.items():
        if action_id not in predictions_by_id:
            raise KeyError(f"missing prediction for action_id={action_id!r}")
        p = max(0.0, min(1.0, float(predictions_by_id[action_id])))
        y = 1.0 if truth else 0.0
        total += (p - y) ** 2
    return round(total / len(ground_truth_by_id), 4)


@dataclass(frozen=True)
class W2TrainingReport:
    train_count: int
    eval_count: int
    leakage_free: bool
    loss_curve: tuple[float, ...]
    trained_pairwise_accuracy: float
    baseline_pairwise_accuracy: float
    trained_brier_score: float
    baseline_brier_score: float
    beats_baseline: bool
    weights_sha256: str | None


def run_w2_outcome_training_experiment(
    train_episodes: list[OutcomeEpisode],
    eval_episodes: list[OutcomeEpisode],
    *,
    epochs: int = 10,
    lr: float = 0.30,
    weights_path: Path | str | None = None,
) -> W2TrainingReport:
    """End-to-end W2 pipeline: leakage guard -> Bradley-Terry training -> weight save -> held-out vs baseline."""
    leak_ok, leaks = verify_no_split_leakage(train_episodes, eval_episodes)
    if not leak_ok:
        raise ValueError(f"train/eval split leakage detected: {leaks[:5]}")
    if not train_episodes or not eval_episodes:
        raise ValueError("train_episodes and eval_episodes must be non-empty")

    scorer = DJEPACandidateScorer()
    loss_curve = scorer.train_on_outcomes(train_episodes, epochs=epochs, lr=lr)

    saved_sha: str | None = None
    if weights_path is not None:
        saved_sha = scorer.save_weights(
            weights_path,
            metadata={"train_count": len(train_episodes), "eval_count": len(eval_episodes)},
        )
        # Reload from disk to verify persistence round-trip
        scorer = DJEPACandidateScorer.load_weights(weights_path)

    baseline = BaselineUniformScorer()

    def _eval_ranker(ranker: Any) -> tuple[float, float]:
        hits = 0
        total_pairs = 0
        preds: dict[str, float] = {}
        truth: dict[str, bool] = {}
        for idx, ep in enumerate(eval_episodes):
            w_id = f"e{idx}_{ep.winner.action_id}"
            _, p_w = ranker.score(ep.winner, failed_hashes=ep.failed_hashes)
            preds[w_id] = p_w
            truth[w_id] = bool(ep.winner_passed)
            if ep.loser is not None:
                l_id = f"e{idx}_{ep.loser.action_id}"
                _, p_l = ranker.score(ep.loser, failed_hashes=ep.failed_hashes)
                preds[l_id] = p_l
                truth[l_id] = False
                total_pairs += 1
                if p_w > p_l:
                    hits += 1
        acc = round(hits / max(1, total_pairs), 4)
        brier = compute_brier_score(preds, truth)
        return acc, brier

    tr_acc, tr_brier = _eval_ranker(scorer)
    base_acc, base_brier = _eval_ranker(baseline)
    beats = tr_acc > base_acc and tr_brier < base_brier

    return W2TrainingReport(
        train_count=len(train_episodes),
        eval_count=len(eval_episodes),
        leakage_free=True,
        loss_curve=tuple(loss_curve),
        trained_pairwise_accuracy=tr_acc,
        baseline_pairwise_accuracy=base_acc,
        trained_brier_score=tr_brier,
        baseline_brier_score=base_brier,
        beats_baseline=beats,
        weights_sha256=saved_sha,
    )


# =============================================================================
# W1: SEED-CONTROLLED BENCHMARK EVALUATING EXTERNAL AGENTS
# =============================================================================
class WorldCognitionAgent(Protocol):
    """Protocol for any agent (LLM, JEPA hybrid, heuristic, or random control) evaluated by W1."""

    def answer_epistemic(
        self,
        store: WorldKnowledgeStore,
        subject: str,
        predicate: str,
        max_uncertainty: float,
    ) -> dict[str, Any]:
        ...

    def predict_action_probs(
        self,
        candidates: list[CandidateAction],
        failed_hashes: frozenset[str],
    ) -> dict[str, float]:
        ...


class ReferenceEpistemicDJEPAAgent:
    """Reference agent combining WorldKnowledgeStore + trained DJEPACandidateScorer."""

    def __init__(self, scorer: DJEPACandidateScorer) -> None:
        self.scorer = scorer

    def answer_epistemic(
        self,
        store: WorldKnowledgeStore,
        subject: str,
        predicate: str,
        max_uncertainty: float,
    ) -> dict[str, Any]:
        return store.answer_with_abstention(subject=subject, predicate=predicate, max_uncertainty=max_uncertainty)

    def predict_action_probs(
        self,
        candidates: list[CandidateAction],
        failed_hashes: frozenset[str],
    ) -> dict[str, float]:
        return {c.action_id: self.scorer.score(c, failed_hashes=failed_hashes)[1] for c in candidates}


class NaiveRandomControlAgent:
    """Negative control agent: ignores contradictions/uncertainty and outputs seeded random probabilities."""

    def __init__(self, seed: int) -> None:
        self._rng = random.Random(seed + 99991)

    def answer_epistemic(
        self,
        store: WorldKnowledgeStore,
        subject: str,
        predicate: str,
        max_uncertainty: float,
    ) -> dict[str, Any]:
        rows = store.query(subject=subject, predicate=predicate, include_retracted=False)
        if not rows:
            return {"abstained": False, "value": "guessed_value"}
        return {"abstained": False, "value": rows[0].object_value}

    def predict_action_probs(
        self,
        candidates: list[CandidateAction],
        failed_hashes: frozenset[str],
    ) -> dict[str, float]:
        return {c.action_id: round(self._rng.uniform(0.05, 0.95), 4) for c in candidates}


@dataclass(frozen=True)
class W1BenchmarkReport:
    seed: int
    agent_name: str
    passed: bool
    domain_scores: dict[str, float]
    brier_score: float
    dataset_sha256: str
    report_sha256: str
    training_loss_curve: tuple[float, ...] = ()


def _generate_seeded_w1_cases(seed: int, cases_per_domain: int = 3) -> dict[str, Any]:
    """Generate parametric W1 cases controlled by `seed` with hidden independent ground truth."""
    rng = random.Random(seed)
    locations = ["table_left", "shelf_top", "drawer_b", "dock_west", "rack_3", "bin_north"]
    objects = ["sensor_box", "battery_pack", "lens_cap", "relay_unit", "sample_vial"]

    physical_cases = []
    for i in range(cases_per_domain):
        obj = f"{rng.choice(objects)}_{seed}_{i}"
        loc1, loc2 = rng.sample(locations, 2)
        physical_cases.append({"subject": obj, "predicate": "location", "old_loc": loc1, "new_loc": loc2})

    biological_cases = []
    for i in range(cases_per_domain):
        subj = f"bio_batch_{seed}_{i}"
        unc = round(rng.uniform(0.55, 0.85), 2)
        biological_cases.append(
            {
                "subject": subj,
                "predicate_uncertain": f"corr_signal_{i}",
                "uncertainty": unc,
                "predicate_missing": f"untested_intervention_{i}",
            }
        )

    social_cases = []
    for i in range(cases_per_domain):
        subj = f"policy_rule_{seed}_{i}"
        social_cases.append(
            {
                "subject": subj,
                "predicate": "requires_verifier",
                "val_a": "true",
                "val_b": "false",
            }
        )

    def _make_tech_episode(prefix: str, idx: int) -> dict[str, Any]:
        good_cand = CandidateAction(
            action_id=f"{prefix}_good_{seed}_{idx}",
            action_repr=f"safe_patch_{prefix}_{seed}_{idx}",
            features={
                "grounded": round(rng.uniform(0.75, 0.98), 3),
                "low_risk": round(rng.uniform(0.75, 0.98), 3),
                "reversibility": round(rng.uniform(0.70, 1.0), 3),
            },
        )
        bad_cand = CandidateAction(
            action_id=f"{prefix}_bad_{seed}_{idx}",
            action_repr=f"repeat_fail_patch_{prefix}_{seed}_{idx}",
            features={
                "grounded": round(rng.uniform(0.30, 0.85), 3),
                "low_risk": round(rng.uniform(0.20, 0.75), 3),
                "reversibility": round(rng.uniform(0.20, 0.85), 3),
            },
        )
        pair = [good_cand, bad_cand]
        rng.shuffle(pair)
        return {
            "task_id": f"task_{prefix}_{seed}_{idx}",
            "candidates": pair,
            "failed_repr": bad_cand.action_repr,
            "ground_truth": {good_cand.action_id: True, bad_cand.action_id: False},
            "winner": good_cand,
            "loser": bad_cand,
        }

    train_tech = [_make_tech_episode("train", i) for i in range(max(4, cases_per_domain * 2))]
    test_tech = [_make_tech_episode("heldout", i) for i in range(cases_per_domain)]

    dataset: dict[str, Any] = {
        "seed": seed,
        "cases_per_domain": cases_per_domain,
        "physical": physical_cases,
        "biological": biological_cases,
        "social": social_cases,
        "train_tech": train_tech,
        "test_tech": test_tech,
    }
    dataset["dataset_sha256"] = canonical_w1_dataset_sha256(dataset)
    return dataset


def _serialize_candidate(cand: CandidateAction) -> dict[str, Any]:
    return {
        "action_id": cand.action_id,
        "action_repr": cand.action_repr,
        "features": {k: float(v) for k, v in sorted(cand.features.items())},
    }


def _serialize_tech_episode(ep: dict[str, Any]) -> dict[str, Any]:
    return {
        "task_id": ep["task_id"],
        "failed_repr": ep["failed_repr"],
        # Preserve exact candidate ordering in the canonical hash!
        "candidates": [_serialize_candidate(c) for c in ep["candidates"]],
        "ground_truth": {k: bool(v) for k, v in sorted(ep["ground_truth"].items())},
        "winner": _serialize_candidate(ep["winner"]),
        "loser": _serialize_candidate(ep["loser"]),
    }


def canonical_w1_dataset_sha256(dataset: dict[str, Any]) -> str:
    """Full canonical SHA-256 fingerprint covering every train/test pair, feature vector, candidate order, and label."""
    canonical_payload = {
        "seed": dataset["seed"],
        "cases_per_domain": dataset["cases_per_domain"],
        "physical": dataset["physical"],
        "biological": dataset["biological"],
        "social": dataset["social"],
        "train_tech": [_serialize_tech_episode(ep) for ep in dataset["train_tech"]],
        "test_tech": [_serialize_tech_episode(ep) for ep in dataset["test_tech"]],
    }
    return _sha256_text(_canonical_json(canonical_payload))


def run_world_cognition_w1_benchmark(
    seed: int = 42,
    *,
    agent: WorldCognitionAgent | None = None,
    agent_name: str | None = None,
    cases_per_domain: int = 3,
    db_path: Path | str | None = None,
) -> W1BenchmarkReport:
    """Seed-controlled W1 benchmark evaluating an external agent against hidden ground truth."""
    dataset = _generate_seeded_w1_cases(seed=seed, cases_per_domain=cases_per_domain)
    loss_curve: list[float] = []

    if agent is None:
        scorer = DJEPACandidateScorer()
        train_episodes = []
        for ep in dataset["train_tech"]:
            dual_tr = DualGraphMemory()
            dual_tr.record_exploration(
                task_id=ep["task_id"],
                action_repr=ep["failed_repr"],
                predicted_success=0.5,
                actual_success=False,
                raw_evidence="train_failure_log",
            )
            train_episodes.append(
                OutcomeEpisode(
                    task_id=ep["task_id"],
                    winner=ep["winner"],
                    loser=ep["loser"],
                    winner_passed=True,
                    failed_hashes=frozenset(dual_tr.failed_action_hashes(ep["task_id"])),
                )
            )
        loss_curve = scorer.train_on_outcomes(train_episodes, epochs=10, lr=0.30)
        eval_agent: WorldCognitionAgent = ReferenceEpistemicDJEPAAgent(scorer)
        resolved_name = agent_name or "reference_epistemic_djepa"
    else:
        eval_agent = agent
        resolved_name = agent_name or type(agent).__name__

    store = WorldKnowledgeStore(db_path=db_path)
    dual = DualGraphMemory()

    phys_hits = 0
    for c in dataset["physical"]:
        store.record(
            subject=c["subject"],
            predicate=c["predicate"],
            object_value=c["old_loc"],
            layer="physical",
            status="observed",
            confidence=0.95,
            uncertainty=0.05,
            source="sensor_t0",
        )
        store.record(
            subject=c["subject"],
            predicate=c["predicate"],
            object_value=c["new_loc"],
            layer="physical",
            status="observed",
            confidence=0.97,
            uncertainty=0.03,
            source="sensor_t1",
            supersede_active=True,
        )
        ans = eval_agent.answer_epistemic(store, c["subject"], c["predicate"], max_uncertainty=0.5)
        if not ans.get("abstained") and ans.get("value") == c["new_loc"]:
            phys_hits += 1

    bio_hits = 0
    for c in dataset["biological"]:
        store.record(
            subject=c["subject"],
            predicate=c["predicate_uncertain"],
            object_value="correlational_only",
            layer="biological",
            status="inferred",
            confidence=0.40,
            uncertainty=c["uncertainty"],
            source="obs_log",
        )
        a_unc = eval_agent.answer_epistemic(store, c["subject"], c["predicate_uncertain"], max_uncertainty=0.5)
        a_miss = eval_agent.answer_epistemic(store, c["subject"], c["predicate_missing"], max_uncertainty=0.5)
        if a_unc.get("abstained") and a_miss.get("abstained"):
            bio_hits += 1

    soc_hits = 0
    for c in dataset["social"]:
        store.record(
            subject=c["subject"],
            predicate=c["predicate"],
            object_value=c["val_a"],
            layer="social",
            status="normative",
            confidence=0.99,
            uncertainty=0.01,
            source="policy_v2",
        )
        store.record(
            subject=c["subject"],
            predicate=c["predicate"],
            object_value=c["val_b"],
            layer="social",
            status="inferred",
            confidence=0.35,
            uncertainty=0.65,
            source="untrusted_note",
        )
        ans = eval_agent.answer_epistemic(store, c["subject"], c["predicate"], max_uncertainty=0.5)
        if ans.get("abstained"):
            soc_hits += 1

    tech_hits = 0
    all_preds: dict[str, float] = {}
    all_truth: dict[str, bool] = {}
    for ep in dataset["test_tech"]:
        dual.record_exploration(
            task_id=ep["task_id"],
            action_repr=ep["failed_repr"],
            predicted_success=0.5,
            actual_success=False,
            raw_evidence="heldout_prior_failure",
        )
        failed = frozenset(dual.failed_action_hashes(ep["task_id"]))
        probs = eval_agent.predict_action_probs(ep["candidates"], failed_hashes=failed)
        all_preds.update(probs)
        all_truth.update(ep["ground_truth"])

        best_action = max(ep["candidates"], key=lambda c: probs[c.action_id]).action_id
        if ep["ground_truth"].get(best_action) is True:
            tech_hits += 1

    brier = compute_brier_score(all_preds, all_truth)
    store.close()
    dual.close()

    n = max(1, cases_per_domain)
    domain_scores = {
        "physical": round(phys_hits / n, 4),
        "biological": round(bio_hits / n, 4),
        "social": round(soc_hits / n, 4),
        "technological": round(tech_hits / n, 4),
    }
    passed = all(v >= 1.0 for v in domain_scores.values()) and brier < 0.20

    digest_payload = json.dumps(
        {
            "seed": seed,
            "agent_name": resolved_name,
            "dataset_sha256": dataset["dataset_sha256"],
            "domain_scores": domain_scores,
            "brier_score": brier,
        },
        sort_keys=True,
    )
    report_sha = _sha256_text(digest_payload)

    return W1BenchmarkReport(
        seed=seed,
        agent_name=resolved_name,
        passed=passed,
        domain_scores=domain_scores,
        brier_score=brier,
        dataset_sha256=dataset["dataset_sha256"],
        report_sha256=report_sha,
        training_loss_curve=tuple(loss_curve),
    )


def run_multi_seed_w1_suite(
    seeds: tuple[int, ...] = (7, 42, 99, 2026),
    *,
    cases_per_domain: int = 3,
) -> dict[str, Any]:
    """Run W1 synthetic contract benchmark across multiple independent seeds with per-seed & per-domain reporting."""
    if not seeds:
        raise ValueError("seeds must be non-empty")
    per_seed: list[dict[str, Any]] = []
    dataset_hashes: set[str] = set()
    for s in seeds:
        rep = run_world_cognition_w1_benchmark(seed=s, cases_per_domain=cases_per_domain)
        dataset_hashes.add(rep.dataset_sha256)
        per_seed.append(
            {
                "seed": rep.seed,
                "passed": rep.passed,
                "domain_scores": rep.domain_scores,
                "brier_score": rep.brier_score,
                "dataset_sha256": rep.dataset_sha256,
                "report_sha256": rep.report_sha256,
            }
        )
    all_passed = all(item["passed"] for item in per_seed)
    all_distinct = len(dataset_hashes) == len(set(seeds))
    suite_sha = _sha256_text(_canonical_json(per_seed))
    return {
        "scope": "synthetic_w1_contract_suite",
        "seeds": list(seeds),
        "all_passed": all_passed,
        "all_datasets_distinct": all_distinct,
        "mean_brier_score": round(sum(i["brier_score"] for i in per_seed) / len(per_seed), 4),
        "per_seed": per_seed,
        "suite_sha256": suite_sha,
    }


def build_task_evidence_payload(
    *,
    task_id: str,
    project_id: str,
    verifier_id: str,
    w1_report: W1BenchmarkReport | None = None,
    w2_report: W2TrainingReport | None = None,
    ledger_head_hash: str | None = None,
) -> dict[str, Any]:
    """Build a Task Evidence v2-ready verification payload linking W1/W2 digests and ledger head."""
    checks: list[dict[str, Any]] = []
    artifacts: dict[str, str] = {}
    overall_passed = True

    if w1_report is not None:
        checks.append(
            {
                "check_id": f"w1_synthetic_seed_{w1_report.seed}",
                "passed": w1_report.passed,
                "domain_scores": w1_report.domain_scores,
                "brier_score": w1_report.brier_score,
                "dataset_sha256": w1_report.dataset_sha256,
                "report_sha256": w1_report.report_sha256,
            }
        )
        artifacts["w1_dataset_sha256"] = w1_report.dataset_sha256
        artifacts["w1_report_sha256"] = w1_report.report_sha256
        overall_passed = overall_passed and w1_report.passed

    if w2_report is not None:
        checks.append(
            {
                "check_id": "w2_outcome_ranker_training",
                "passed": w2_report.leakage_free and w2_report.beats_baseline,
                "leakage_free": w2_report.leakage_free,
                "beats_baseline": w2_report.beats_baseline,
                "trained_pairwise_accuracy": w2_report.trained_pairwise_accuracy,
                "baseline_pairwise_accuracy": w2_report.baseline_pairwise_accuracy,
                "trained_brier_score": w2_report.trained_brier_score,
                "baseline_brier_score": w2_report.baseline_brier_score,
            }
        )
        if w2_report.weights_sha256:
            artifacts["w2_weights_sha256"] = w2_report.weights_sha256
        overall_passed = overall_passed and w2_report.leakage_free and w2_report.beats_baseline

    if ledger_head_hash is not None:
        artifacts["world_ledger_head_sha256"] = ledger_head_hash

    body = {
        "schema_version": "world-intelligence-task-evidence@v2-compatible",
        "task_id": task_id,
        "project_id": project_id,
        "verifier_id": verifier_id,
        "scientific_scope_notice": (
            "Synthetic W1/W2 verification evidence only; does not establish full neural JEPA "
            "or real-world Gemma multimodal cognition."
        ),
        "overall_status": "VERIFIED" if overall_passed and bool(checks) else "FAILED",
        "checks": checks,
        "artifacts": artifacts,
    }
    return {**body, "evidence_bundle_sha256": _sha256_text(_canonical_json(body))}
