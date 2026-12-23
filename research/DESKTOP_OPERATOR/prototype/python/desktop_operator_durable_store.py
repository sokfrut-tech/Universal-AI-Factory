"""Research-only SQLite event journal and reservation state machine.

This module demonstrates transactional event/state updates and restart recovery.
It is not a production coordinator, distributed lock service, or OS supervisor.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

GENESIS_HASH = "0" * 64
_SCHEMA_VERSION = 1


class StoreError(RuntimeError):
    """Base error for durable-store operations."""


class AdmissionConflict(StoreError):
    """A task still has an unresolved or unreleased attempt."""


class StaleAttempt(StoreError):
    """An event does not refer to the current exact attempt/reservation."""


class IdempotencyConflict(StoreError):
    """An event ID was reused with a different immutable payload."""


class UnsafeRelease(StoreError):
    """The worker or side-effect outcome is not sufficiently reconciled."""


class JournalIntegrityError(StoreError):
    """The hash chain, canonical payloads, or journal head is inconsistent."""


def _canonical_json(value: Mapping[str, object]) -> str:
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise StoreError(f"event payload is not canonical JSON: {exc}") from exc


def _hash_event(sequence: int, event_id: str, event_type: str,
                payload_sha256: str, state_digest: str, previous_hash: str) -> str:
    material = (
        "DesktopOperatorJournal/v1\n"
        f"{sequence}\n{event_id}\n{event_type}\n"
        f"{payload_sha256}\n{state_digest}\n{previous_hash}"
    ).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


class SQLiteCoordinatorStore:
    """SQLite-backed research store with atomic state + event writes.

    `fault_hook` is a test seam. It receives `before_commit` and
    `after_commit_before_ack`; abrupt termination at the former rolls the
    transaction back, while termination at the latter leaves it committed.
    Trust sets are host-provided identifiers, not cryptographic attestation.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        trusted_verifier_ids: set[str] | frozenset[str] = frozenset(),
        trusted_supervisor_ids: set[str] | frozenset[str] = frozenset(),
        busy_timeout_seconds: float = 10.0,
        fault_hook: Callable[[str], None] | None = None,
    ) -> None:
        self.path = str(path)
        if self.path == ":memory:":
            raise ValueError("a file-backed SQLite database is required for reopen tests")
        if busy_timeout_seconds <= 0:
            raise ValueError("busy_timeout_seconds must be positive")
        self.trusted_verifier_ids = frozenset(trusted_verifier_ids)
        self.trusted_supervisor_ids = frozenset(trusted_supervisor_ids)
        self.busy_timeout_seconds = busy_timeout_seconds
        self.fault_hook = fault_hook
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()
        self.verify_integrity()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.path, timeout=self.busy_timeout_seconds, isolation_level=None
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(f"PRAGMA busy_timeout={int(self.busy_timeout_seconds * 1000)}")
        conn.execute("PRAGMA synchronous=FULL")
        return conn

    def _initialize(self) -> None:
        with contextlib.closing(self._connect()) as conn:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version not in (0, _SCHEMA_VERSION):
                raise StoreError(f"unsupported database schema version: {version}")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS journal_head (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    last_sequence INTEGER NOT NULL CHECK (last_sequence >= 0),
                    last_event_hash TEXT NOT NULL,
                    last_state_digest TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    sequence INTEGER PRIMARY KEY,
                    event_id TEXT NOT NULL UNIQUE,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    state_digest TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS task_fences (
                    task_id TEXT PRIMARY KEY,
                    last_fencing_token INTEGER NOT NULL CHECK (last_fencing_token > 0)
                );
                CREATE TABLE IF NOT EXISTS attempts (
                    task_id TEXT NOT NULL,
                    attempt_id TEXT NOT NULL,
                    fencing_token INTEGER NOT NULL CHECK (fencing_token > 0),
                    reservation_id TEXT NOT NULL UNIQUE,
                    state TEXT NOT NULL CHECK (state IN ('admitted', 'worker_started', 'released')),
                    supervisor_id TEXT,
                    supervisor_epoch INTEGER,
                    worker_identity TEXT,
                    worker_evidence_ref TEXT,
                    side_effect_outcome TEXT NOT NULL DEFAULT 'unknown'
                        CHECK (side_effect_outcome IN ('unknown', 'absent', 'present')),
                    verifier_id TEXT,
                    side_effect_evidence_ref TEXT,
                    quiescent INTEGER NOT NULL DEFAULT 0 CHECK (quiescent IN (0, 1)),
                    quiescence_evidence_ref TEXT,
                    PRIMARY KEY (task_id, attempt_id),
                    UNIQUE (task_id, fencing_token)
                );
                CREATE TABLE IF NOT EXISTS reservations (
                    reservation_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    attempt_id TEXT NOT NULL,
                    fencing_token INTEGER NOT NULL,
                    cpu_slots INTEGER NOT NULL CHECK (cpu_slots > 0),
                    memory_bytes INTEGER NOT NULL CHECK (memory_bytes >= 0),
                    state TEXT NOT NULL CHECK (state IN ('held', 'released')),
                    FOREIGN KEY (task_id, attempt_id)
                        REFERENCES attempts(task_id, attempt_id)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_held_reservation_per_task
                    ON reservations(task_id) WHERE state = 'held';
                CREATE TRIGGER IF NOT EXISTS events_immutable_update
                    BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'event rows are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS events_immutable_delete
                    BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT, 'event rows are immutable'); END;
                PRAGMA user_version=1;
                """
            )
            empty_state = self._state_digest_tx(conn)
            conn.execute(
                "INSERT OR IGNORE INTO journal_head(singleton,last_sequence,last_event_hash,last_state_digest) "
                "VALUES(1,0,?,?)",
                (GENESIS_HASH, empty_state),
            )

    @staticmethod
    def _state_digest_tx(conn: sqlite3.Connection) -> str:
        state = {
            "task_fences": [dict(row) for row in conn.execute(
                "SELECT * FROM task_fences ORDER BY task_id"
            ).fetchall()],
            "attempts": [dict(row) for row in conn.execute(
                "SELECT * FROM attempts ORDER BY task_id,fencing_token"
            ).fetchall()],
            "reservations": [dict(row) for row in conn.execute(
                "SELECT * FROM reservations ORDER BY task_id,fencing_token"
            ).fetchall()],
        }
        return hashlib.sha256(_canonical_json(state).encode("utf-8")).hexdigest()

    def _fault(self, stage: str) -> None:
        if self.fault_hook is not None:
            self.fault_hook(stage)

    @staticmethod
    def _assert_current_head_tx(conn: sqlite3.Connection) -> None:
        head = conn.execute(
            "SELECT last_sequence,last_event_hash,last_state_digest FROM journal_head WHERE singleton=1"
        ).fetchone()
        state_digest = SQLiteCoordinatorStore._state_digest_tx(conn)
        if state_digest != head["last_state_digest"]:
            raise JournalIntegrityError("materialized state changed outside the event transaction")
        count = int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])
        if count != int(head["last_sequence"]):
            raise JournalIntegrityError("event count differs from committed journal head")
        tail = conn.execute("SELECT sequence,event_hash FROM events ORDER BY sequence DESC LIMIT 1").fetchone()
        if count == 0:
            if head["last_event_hash"] != GENESIS_HASH:
                raise JournalIntegrityError("empty journal has a non-genesis head hash")
        elif tail is None or int(tail["sequence"]) != count or tail["event_hash"] != head["last_event_hash"]:
            raise JournalIntegrityError("latest event does not match committed journal head")

    def _write(self, operation: Callable[[sqlite3.Connection], Any]) -> Any:
        with contextlib.closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._assert_current_head_tx(conn)
                result = operation(conn)
                self._fault("before_commit")
                conn.commit()
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    conn.rollback()
                raise
        self._fault("after_commit_before_ack")
        return result

    @staticmethod
    def _event_payload(event_type: str, event_id: str,
                       fields: Mapping[str, object]) -> dict[str, object]:
        return {"kind": event_type, "event_id": event_id, **dict(fields)}

    @staticmethod
    def _existing_event(conn: sqlite3.Connection, event_id: str,
                        event_type: str, payload_json: str) -> int | None:
        row = conn.execute(
            "SELECT sequence, event_type, payload_json FROM events WHERE event_id=?",
            (event_id,),
        ).fetchone()
        if row is None:
            return None
        if row["event_type"] != event_type or row["payload_json"] != payload_json:
            raise IdempotencyConflict(f"event_id {event_id!r} reused with different payload")
        return int(row["sequence"])

    @staticmethod
    def _append_event_tx(conn: sqlite3.Connection, event_id: str,
                         event_type: str, payload_json: str) -> int:
        payload_sha = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        existing = SQLiteCoordinatorStore._existing_event(
            conn, event_id, event_type, payload_json
        )
        if existing is not None:
            return existing
        head = conn.execute(
            "SELECT last_sequence, last_event_hash FROM journal_head WHERE singleton=1"
        ).fetchone()
        sequence = int(head["last_sequence"]) + 1
        previous_hash = str(head["last_event_hash"])
        state_digest = SQLiteCoordinatorStore._state_digest_tx(conn)
        event_hash = _hash_event(sequence, event_id, event_type, payload_sha, state_digest, previous_hash)
        conn.execute(
            "INSERT INTO events(sequence,event_id,event_type,payload_json,payload_sha256,state_digest,previous_hash,event_hash) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (sequence, event_id, event_type, payload_json, payload_sha, state_digest, previous_hash, event_hash),
        )
        conn.execute(
            "UPDATE journal_head SET last_sequence=?, last_event_hash=?, last_state_digest=? WHERE singleton=1",
            (sequence, event_hash, state_digest),
        )
        return sequence

    @staticmethod
    def _validate_id(value: object, field: str) -> None:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a non-empty string")

    @staticmethod
    def _validate_fence(value: int) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("fencing_token must be a positive integer")

    def admit_attempt(
        self, *, task_id: str, attempt_id: str, fencing_token: int,
        reservation_id: str, cpu_slots: int, memory_bytes: int, event_id: str,
    ) -> int:
        for val, label in ((task_id, "task_id"), (attempt_id, "attempt_id"),
                           (reservation_id, "reservation_id"), (event_id, "event_id")):
            self._validate_id(val, label)
        self._validate_fence(fencing_token)
        if isinstance(cpu_slots, bool) or not isinstance(cpu_slots, int) or cpu_slots <= 0:
            raise ValueError("cpu_slots must be a positive integer")
        if isinstance(memory_bytes, bool) or not isinstance(memory_bytes, int) or memory_bytes < 0:
            raise ValueError("memory_bytes must be a non-negative integer")
        fields: dict[str, object] = {
            "task_id": task_id, "attempt_id": attempt_id, "fencing_token": fencing_token,
            "reservation_id": reservation_id, "cpu_slots": cpu_slots,
            "memory_bytes": memory_bytes,
        }
        payload_json = _canonical_json(self._event_payload("admitted", event_id, fields))

        def op(conn: sqlite3.Connection) -> int:
            replay = self._existing_event(conn, event_id, "admitted", payload_json)
            if replay is not None:
                return replay
            fence = conn.execute(
                "SELECT last_fencing_token FROM task_fences WHERE task_id=?", (task_id,)
            ).fetchone()
            previous = conn.execute(
                "SELECT * FROM attempts WHERE task_id=? ORDER BY fencing_token DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            if previous is not None:
                if previous["state"] != "released" or previous["quiescent"] != 1:
                    raise AdmissionConflict("previous attempt still owns an unresolved reservation")
                if previous["side_effect_outcome"] != "absent":
                    raise AdmissionConflict("retry requires independently reconciled side-effect absence")
            if fence is not None and fencing_token <= int(fence["last_fencing_token"]):
                raise StaleAttempt("fencing token must increase monotonically for the task")
            held = conn.execute(
                "SELECT reservation_id FROM reservations WHERE task_id=? AND state='held'", (task_id,)
            ).fetchone()
            if held is not None:
                raise AdmissionConflict("task already has a held reservation")
            conn.execute(
                "INSERT INTO attempts(task_id,attempt_id,fencing_token,reservation_id,state) "
                "VALUES(?,?,?,?, 'admitted')",
                (task_id, attempt_id, fencing_token, reservation_id),
            )
            conn.execute(
                "INSERT INTO reservations(reservation_id,task_id,attempt_id,fencing_token,cpu_slots,memory_bytes,state) "
                "VALUES(?,?,?,?,?,?, 'held')",
                (reservation_id, task_id, attempt_id, fencing_token, cpu_slots, memory_bytes),
            )
            conn.execute(
                "INSERT INTO task_fences(task_id,last_fencing_token) VALUES(?,?) "
                "ON CONFLICT(task_id) DO UPDATE SET last_fencing_token=excluded.last_fencing_token",
                (task_id, fencing_token),
            )
            return self._append_event_tx(conn, event_id, "admitted", payload_json)
        return int(self._write(op))

    def record_worker_started(
        self, *, task_id: str, attempt_id: str, fencing_token: int,
        supervisor_id: str, supervisor_epoch: int, worker_identity: str,
        evidence_ref: str, event_id: str,
    ) -> int:
        return self._record_worker_fact(
            event_type="worker_started", task_id=task_id, attempt_id=attempt_id,
            fencing_token=fencing_token, event_id=event_id,
            fields={"supervisor_id": supervisor_id, "supervisor_epoch": supervisor_epoch,
                    "worker_identity": worker_identity, "evidence_ref": evidence_ref},
        )

    def _record_worker_fact(self, *, event_type: str, task_id: str, attempt_id: str,
                            fencing_token: int, event_id: str,
                            fields: Mapping[str, object]) -> int:
        for value, label in ((task_id, "task_id"), (attempt_id, "attempt_id"), (event_id, "event_id")):
            self._validate_id(value, label)
        self._validate_fence(fencing_token)
        for key in ("supervisor_id", "worker_identity", "evidence_ref"):
            self._validate_id(fields.get(key), key)
        epoch = fields.get("supervisor_epoch")
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch <= 0:
            raise ValueError("supervisor_epoch must be a positive integer")
        supervisor_id = str(fields["supervisor_id"])
        if supervisor_id not in self.trusted_supervisor_ids:
            raise StoreError("supervisor_id is not in the host-supplied trust set")
        payload_json = _canonical_json(self._event_payload(event_type, event_id, {
            "task_id": task_id, "attempt_id": attempt_id, "fencing_token": fencing_token, **dict(fields)
        }))

        def op(conn: sqlite3.Connection) -> int:
            replay = self._existing_event(conn, event_id, event_type, payload_json)
            if replay is not None:
                return replay
            row = self._get_attempt_tx(conn, task_id, attempt_id, fencing_token)
            if row["state"] == "released":
                raise StaleAttempt("reservation is already released")
            if row["quiescent"] == 1:
                raise StaleAttempt("attempt was already reconciled as having no live worker")
            if row["worker_identity"] is not None:
                if any(row[key] != fields[val] for key, val in (
                    ("supervisor_id", "supervisor_id"), ("supervisor_epoch", "supervisor_epoch"),
                    ("worker_identity", "worker_identity"), ("worker_evidence_ref", "evidence_ref"),
                )):
                    raise IdempotencyConflict("attempt cannot be rebound to another worker")
            conn.execute(
                "UPDATE attempts SET state='worker_started', supervisor_id=?, supervisor_epoch=?, "
                "worker_identity=?, worker_evidence_ref=? WHERE task_id=? AND attempt_id=? AND fencing_token=?",
                (supervisor_id, epoch, str(fields["worker_identity"]), str(fields["evidence_ref"]),
                 task_id, attempt_id, fencing_token),
            )
            return self._append_event_tx(conn, event_id, event_type, payload_json)
        return int(self._write(op))

    def confirm_worker_never_started(
        self, *, task_id: str, attempt_id: str, fencing_token: int,
        supervisor_id: str, supervisor_epoch: int, evidence_ref: str, event_id: str,
    ) -> int:
        """Record trusted supervisor evidence that this attempt spawned no worker."""
        for value, label in ((task_id, "task_id"), (attempt_id, "attempt_id"),
                             (supervisor_id, "supervisor_id"), (evidence_ref, "evidence_ref"),
                             (event_id, "event_id")):
            self._validate_id(value, label)
        self._validate_fence(fencing_token)
        if supervisor_id not in self.trusted_supervisor_ids:
            raise StoreError("supervisor_id is not in the host-supplied trust set")
        if isinstance(supervisor_epoch, bool) or not isinstance(supervisor_epoch, int) or supervisor_epoch <= 0:
            raise ValueError("supervisor_epoch must be a positive integer")
        fields = {"task_id": task_id, "attempt_id": attempt_id,
                  "fencing_token": fencing_token, "supervisor_id": supervisor_id,
                  "supervisor_epoch": supervisor_epoch, "evidence_ref": evidence_ref}
        payload_json = _canonical_json(self._event_payload("worker_not_spawned", event_id, fields))

        def op(conn: sqlite3.Connection) -> int:
            replay = self._existing_event(conn, event_id, "worker_not_spawned", payload_json)
            if replay is not None:
                return replay
            row = self._get_attempt_tx(conn, task_id, attempt_id, fencing_token)
            if row["state"] != "admitted" or row["worker_identity"] is not None or row["quiescent"] == 1:
                raise UnsafeRelease("cannot assert no worker after worker identity or quiescence was recorded")
            conn.execute(
                "UPDATE attempts SET supervisor_id=?, supervisor_epoch=?, quiescent=1, "
                "quiescence_evidence_ref=? WHERE task_id=? AND attempt_id=? AND fencing_token=?",
                (supervisor_id, supervisor_epoch, evidence_ref, task_id, attempt_id, fencing_token),
            )
            return self._append_event_tx(conn, event_id, "worker_not_spawned", payload_json)
        return int(self._write(op))

    def record_side_effect_reconciliation(
        self, *, task_id: str, attempt_id: str, fencing_token: int,
        outcome: str, verifier_id: str, evidence_ref: str, event_id: str,
    ) -> int:
        for value, label in ((task_id, "task_id"), (attempt_id, "attempt_id"),
                             (verifier_id, "verifier_id"), (evidence_ref, "evidence_ref"),
                             (event_id, "event_id")):
            self._validate_id(value, label)
        self._validate_fence(fencing_token)
        if not isinstance(outcome, str) or outcome not in {"absent", "present", "unknown"}:
            raise ValueError("outcome must be absent, present, or unknown")
        if verifier_id not in self.trusted_verifier_ids:
            raise StoreError("verifier_id is not in the host-supplied trust set")
        fields = {"task_id": task_id, "attempt_id": attempt_id,
                  "fencing_token": fencing_token, "outcome": outcome,
                  "verifier_id": verifier_id, "evidence_ref": evidence_ref}
        payload_json = _canonical_json(self._event_payload("side_effect_reconciled", event_id, fields))

        def op(conn: sqlite3.Connection) -> int:
            replay = self._existing_event(conn, event_id, "side_effect_reconciled", payload_json)
            if replay is not None:
                return replay
            row = self._get_attempt_tx(conn, task_id, attempt_id, fencing_token)
            if row["state"] == "released":
                raise StaleAttempt("reservation is already released")
            if row["quiescent"] != 1 or not row["quiescence_evidence_ref"]:
                raise UnsafeRelease("side-effect reconciliation requires verified worker quiescence")
            existing = str(row["side_effect_outcome"])
            if existing != "unknown" and existing != outcome:
                raise IdempotencyConflict("a known side-effect outcome cannot be changed")
            conn.execute(
                "UPDATE attempts SET side_effect_outcome=?, verifier_id=?, side_effect_evidence_ref=? "
                "WHERE task_id=? AND attempt_id=? AND fencing_token=?",
                (outcome, verifier_id, evidence_ref, task_id, attempt_id, fencing_token),
            )
            return self._append_event_tx(conn, event_id, "side_effect_reconciled", payload_json)
        return int(self._write(op))

    def confirm_worker_quiescent(
        self, *, task_id: str, attempt_id: str, fencing_token: int,
        supervisor_id: str, supervisor_epoch: int, worker_identity: str,
        evidence_ref: str, event_id: str,
    ) -> int:
        for value, label in ((task_id, "task_id"), (attempt_id, "attempt_id"),
                             (supervisor_id, "supervisor_id"), (worker_identity, "worker_identity"),
                             (evidence_ref, "evidence_ref"), (event_id, "event_id")):
            self._validate_id(value, label)
        self._validate_fence(fencing_token)
        if supervisor_id not in self.trusted_supervisor_ids:
            raise StoreError("supervisor_id is not in the host-supplied trust set")
        if isinstance(supervisor_epoch, bool) or not isinstance(supervisor_epoch, int) or supervisor_epoch <= 0:
            raise ValueError("supervisor_epoch must be a positive integer")
        fields = {"task_id": task_id, "attempt_id": attempt_id,
                  "fencing_token": fencing_token, "supervisor_id": supervisor_id,
                  "supervisor_epoch": supervisor_epoch, "worker_identity": worker_identity,
                  "evidence_ref": evidence_ref}
        payload_json = _canonical_json(self._event_payload("adapter_quiescent", event_id, fields))

        def op(conn: sqlite3.Connection) -> int:
            replay = self._existing_event(conn, event_id, "adapter_quiescent", payload_json)
            if replay is not None:
                return replay
            row = self._get_attempt_tx(conn, task_id, attempt_id, fencing_token)
            if row["state"] == "released":
                raise StaleAttempt("reservation is already released")
            expected = (row["supervisor_id"], row["supervisor_epoch"], row["worker_identity"])
            actual = (supervisor_id, supervisor_epoch, worker_identity)
            if expected != actual or row["worker_identity"] is None:
                raise UnsafeRelease("quiescence evidence does not identify the bound worker")
            conn.execute(
                "UPDATE attempts SET quiescent=1, quiescence_evidence_ref=? "
                "WHERE task_id=? AND attempt_id=? AND fencing_token=?",
                (evidence_ref, task_id, attempt_id, fencing_token),
            )
            return self._append_event_tx(conn, event_id, "adapter_quiescent", payload_json)
        return int(self._write(op))

    @staticmethod
    def _get_attempt_tx(conn: sqlite3.Connection, task_id: str,
                        attempt_id: str, fencing_token: int) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM attempts WHERE task_id=? AND attempt_id=?",
            (task_id, attempt_id),
        ).fetchone()
        if row is None or int(row["fencing_token"]) != fencing_token:
            raise StaleAttempt("attempt ID or fencing token is not current")
        return row

    def release_reservation(
        self, *, task_id: str, attempt_id: str, fencing_token: int,
        reservation_id: str, event_id: str,
    ) -> int:
        for value, label in ((task_id, "task_id"), (attempt_id, "attempt_id"),
                             (reservation_id, "reservation_id"), (event_id, "event_id")):
            self._validate_id(value, label)
        self._validate_fence(fencing_token)
        fields = {"task_id": task_id, "attempt_id": attempt_id,
                  "fencing_token": fencing_token, "reservation_id": reservation_id}
        payload_json = _canonical_json(self._event_payload("reservation_released", event_id, fields))

        def op(conn: sqlite3.Connection) -> int:
            replay = self._existing_event(conn, event_id, "reservation_released", payload_json)
            if replay is not None:
                return replay
            row = self._get_attempt_tx(conn, task_id, attempt_id, fencing_token)
            if row["reservation_id"] != reservation_id:
                raise StaleAttempt("reservation ID does not match the admitted attempt")
            if row["state"] == "released":
                raise StaleAttempt("reservation was already released under another event ID")
            if row["quiescent"] != 1 or not row["quiescence_evidence_ref"]:
                raise UnsafeRelease("worker quiescence is not confirmed")
            if row["side_effect_outcome"] not in {"absent", "present"} or not row["side_effect_evidence_ref"]:
                raise UnsafeRelease("side-effect outcome is not independently reconciled")
            updated = conn.execute(
                "UPDATE reservations SET state='released' WHERE reservation_id=? AND state='held'",
                (reservation_id,),
            )
            if updated.rowcount != 1:
                raise StaleAttempt("reservation is not held")
            conn.execute(
                "UPDATE attempts SET state='released' WHERE task_id=? AND attempt_id=?",
                (task_id, attempt_id),
            )
            return self._append_event_tx(conn, event_id, "reservation_released", payload_json)
        return int(self._write(op))

    @staticmethod
    def _empty_state_digest() -> str:
        empty = {"task_fences": [], "attempts": [], "reservations": []}
        return hashlib.sha256(_canonical_json(empty).encode("utf-8")).hexdigest()

    def get_head_receipt(self) -> dict[str, object]:
        with contextlib.closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT last_sequence,last_event_hash,last_state_digest FROM journal_head WHERE singleton=1"
            ).fetchone()
        return {
            "sequence": int(row["last_sequence"]),
            "event_hash": str(row["last_event_hash"]),
            "state_digest": str(row["last_state_digest"]),
        }

    def verify_integrity(self, expected_head: Mapping[str, object] | None = None) -> dict[str, object]:
        with contextlib.closing(self._connect()) as conn:
            conn.execute("BEGIN")
            head = conn.execute(
                "SELECT last_sequence,last_event_hash,last_state_digest FROM journal_head WHERE singleton=1"
            ).fetchone()
            rows = conn.execute("SELECT * FROM events ORDER BY sequence").fetchall()
            current_state_digest = self._state_digest_tx(conn)
            conn.commit()
        expected_sequence = 0
        previous_hash = GENESIS_HASH
        for row in rows:
            expected_sequence += 1
            if int(row["sequence"]) != expected_sequence:
                raise JournalIntegrityError("event sequence gap or reorder")
            payload_json = str(row["payload_json"])
            try:
                payload = json.loads(payload_json)
            except json.JSONDecodeError as exc:
                raise JournalIntegrityError("event payload is not valid JSON") from exc
            if not isinstance(payload, dict):
                raise JournalIntegrityError("event payload is not a JSON object")
            try:
                canonical_payload = _canonical_json(payload)
            except StoreError as exc:
                raise JournalIntegrityError("event payload is not canonical JSON") from exc
            if canonical_payload != payload_json:
                raise JournalIntegrityError("event payload is not canonical JSON")
            if payload.get("event_id") != row["event_id"] or payload.get("kind") != row["event_type"]:
                raise JournalIntegrityError("event row and payload envelope disagree")
            payload_sha = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
            if payload_sha != row["payload_sha256"]:
                raise JournalIntegrityError("event payload digest mismatch")
            if row["previous_hash"] != previous_hash:
                raise JournalIntegrityError("event hash-chain predecessor mismatch")
            state_digest = str(row["state_digest"])
            calculated = _hash_event(expected_sequence, row["event_id"], row["event_type"],
                                     payload_sha, state_digest, previous_hash)
            if calculated != row["event_hash"]:
                raise JournalIntegrityError("event hash mismatch")
            previous_hash = calculated
        db_head = {
            "sequence": int(head["last_sequence"]),
            "event_hash": str(head["last_event_hash"]),
            "state_digest": str(head["last_state_digest"]),
        }
        expected_state_digest = str(rows[-1]["state_digest"]) if rows else self._empty_state_digest()
        if db_head["state_digest"] != current_state_digest or db_head["state_digest"] != expected_state_digest:
            raise JournalIntegrityError("materialized coordinator state differs from journal state digest")
        if db_head["sequence"] != expected_sequence or db_head["event_hash"] != previous_hash:
            raise JournalIntegrityError("journal head does not match event chain")
        if expected_head is not None and db_head != dict(expected_head):
            raise JournalIntegrityError("journal head differs from external anchor")
        return {"valid": True, "event_count": expected_sequence, "head": db_head}

    def snapshot(self, task_id: str | None = None) -> dict[str, object]:
        with contextlib.closing(self._connect()) as conn:
            conn.execute("BEGIN")
            if task_id is None:
                attempts = conn.execute("SELECT * FROM attempts ORDER BY task_id,fencing_token").fetchall()
                reservations = conn.execute("SELECT * FROM reservations ORDER BY task_id,fencing_token").fetchall()
            else:
                attempts = conn.execute("SELECT * FROM attempts WHERE task_id=? ORDER BY fencing_token", (task_id,)).fetchall()
                reservations = conn.execute("SELECT * FROM reservations WHERE task_id=? ORDER BY fencing_token", (task_id,)).fetchall()
            event_count = int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])
            head = conn.execute(
                "SELECT last_sequence,last_event_hash,last_state_digest FROM journal_head WHERE singleton=1"
            ).fetchone()
            conn.commit()
        return {
            "attempts": [dict(row) for row in attempts],
            "reservations": [dict(row) for row in reservations],
            "event_count": event_count,
            "head": {"sequence": int(head["last_sequence"]), "event_hash": str(head["last_event_hash"]),
                     "state_digest": str(head["last_state_digest"])},
        }
