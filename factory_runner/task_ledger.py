"""Append-only, hash-chained task journal for the Factory Core.

The journal is deliberately storage-only: it does not execute commands, call
providers, access repositories, or grant permissions. One writer is enforced
with an exclusive lock file; stale locks fail closed and require inspection.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Mapping
from types import MappingProxyType

GENESIS_HASH = "0" * 64
MAX_LEDGER_BYTES = 16 * 1024 * 1024
MAX_EVENT_BYTES = 64 * 1024
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")

_ALLOWED_TRANSITIONS = {
    "task.created": {None: "pending"},
    "task.claimed": {"pending": "claimed"},
    "task.started": {"claimed": "running"},
    "task.progress": {"running": "running"},
    "task.blocked": {"pending": "blocked", "claimed": "blocked", "running": "blocked"},
    "task.resumed": {"blocked": "claimed"},
    "task.verification_passed": {"running": "verified"},
    "task.completed": {"verified": "completed"},
    "task.failed": {"claimed": "failed", "running": "failed", "verified": "failed"},
}


class LedgerError(ValueError):
    """Base error for invalid or unsafe task journal operations."""


class LedgerIntegrityError(LedgerError):
    """The existing journal is malformed, truncated, or has been modified."""


class ConcurrentWriteError(LedgerError):
    """Another writer owns the journal or the caller's head is stale."""


@dataclass(frozen=True)
class TaskEvent:
    task_id: str
    sequence: int
    event_id: str
    event_type: str
    actor: str
    timestamp: str
    payload: dict[str, Any]
    previous_hash: str
    event_hash: str


@dataclass(frozen=True)
class LedgerSnapshot:
    events: tuple[TaskEvent, ...]
    status: str | None
    head_hash: str


@dataclass(frozen=True)
class VerificationContext:
    """Trusted coordinator context required to validate Task Evidence v1."""

    project_id: str
    repository: str
    base_commit: str
    tested_commit: str
    profile_id: str
    required_check_ids: frozenset[str]
    allowed_evidence_hosts: frozenset[str]


@dataclass(frozen=True)
class VerificationContextV2:
    """Coordinator context for Task Evidence v2.

    task_context contains the ordinary project/repository/commit/profile/check
    policy. expected_independent_verification must come from the read-only
    GitHub context builder, never from the task payload itself.
    """

    task_context: VerificationContext
    expected_independent_verification: Mapping[str, Any]

    def __post_init__(self) -> None:
        if not isinstance(self.task_context, VerificationContext):
            raise TypeError("task_context must be a VerificationContext")
        if not isinstance(self.expected_independent_verification, Mapping):
            raise TypeError("expected_independent_verification must be a mapping")
        # Freeze a defensive copy: caller mutation cannot change the coordinator
        # bindings between the pre-lock and under-lock validation passes.
        object.__setattr__(
            self,
            "expected_independent_verification",
            MappingProxyType(dict(self.expected_independent_verification)),
        )


_CACHED_VALIDATOR: Callable[..., list[str]] | None = None
_CACHED_V2_VALIDATOR: Callable[..., list[str]] | None = None


def _load_validate_task_evidence() -> Callable[..., list[str]]:
    global _CACHED_VALIDATOR
    if _CACHED_VALIDATOR is not None:
        return _CACHED_VALIDATOR
    tool_path = Path(__file__).resolve().parents[1] / "UPKB" / "tools" / "validate_task_evidence.py"
    spec = importlib.util.spec_from_file_location("upkb_validate_task_evidence", tool_path)
    if spec is None or spec.loader is None:
        raise LedgerError("task verification validator module is unavailable")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise LedgerError(f"task verification validator failed to load: {exc}") from exc
    fn = getattr(module, "validate_task_evidence", None)
    if not callable(fn):
        raise LedgerError("validate_task_evidence entry point is missing")
    _CACHED_VALIDATOR = fn
    return fn


def _validate_v1_evidence_payload(
    payload: Mapping[str, Any],
    task_id: str,
    context: VerificationContext,
) -> list[str]:
    validator = _load_validate_task_evidence()
    return validator(
        dict(payload),
        expected_task_id=task_id,
        expected_project_id=context.project_id,
        expected_repository=context.repository,
        expected_base_commit=context.base_commit,
        expected_tested_commit=context.tested_commit,
        expected_profile_id=context.profile_id,
        required_check_ids=set(context.required_check_ids),
        allowed_evidence_hosts=set(context.allowed_evidence_hosts),
    )


def _load_validate_task_evidence_v2() -> Callable[..., list[str]]:
    global _CACHED_V2_VALIDATOR
    if _CACHED_V2_VALIDATOR is not None:
        return _CACHED_V2_VALIDATOR
    tool_path = (
        Path(__file__).resolve().parents[1]
        / "UPKB" / "tools" / "validate_task_evidence_v2.py"
    )
    spec = importlib.util.spec_from_file_location(
        "upkb_validate_task_evidence_v2", tool_path
    )
    if spec is None or spec.loader is None:
        raise LedgerError("Task Evidence v2 validator module is unavailable")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise LedgerError(f"Task Evidence v2 validator failed to load: {exc}") from exc
    fn = getattr(module, "validate_task_evidence_v2", None)
    if not callable(fn):
        raise LedgerError("validate_task_evidence_v2 entry point is missing")
    _CACHED_V2_VALIDATOR = fn
    return fn


def _validate_v2_evidence_payload(
    payload: Mapping[str, Any],
    task_id: str,
    context: VerificationContextV2,
) -> list[str]:
    validator = _load_validate_task_evidence_v2()
    task_context = context.task_context
    return validator(
        dict(payload),
        expected_task_id=task_id,
        expected_project_id=task_context.project_id,
        expected_repository=task_context.repository,
        expected_base_commit=task_context.base_commit,
        expected_tested_commit=task_context.tested_commit,
        expected_profile_id=task_context.profile_id,
        required_check_ids=set(task_context.required_check_ids),
        allowed_evidence_hosts=set(task_context.allowed_evidence_hosts),
        expected_independent_verification=dict(
            context.expected_independent_verification
        ),
    )


def _is_v1_verification_shape(payload: Mapping[str, Any]) -> bool:
    checks = payload.get("checks")
    return (
        payload.get("contract") == "factory.task-verification"
        and payload.get("contract_version") == 1
        and isinstance(checks, list)
        and len(checks) > 0
    )


def _claims_v2_verification(payload: Mapping[str, Any]) -> bool:
    return (
        payload.get("contract") == "factory.task-verification"
        and payload.get("contract_version") == 2
    )


def _is_v2_verification_shape(payload: Mapping[str, Any]) -> bool:
    independent = payload.get("independent_verification")
    return (
        _claims_v2_verification(payload)
        and isinstance(payload.get("checks"), list)
        and len(payload["checks"]) > 0
        and isinstance(independent, Mapping)
        and isinstance(independent.get("result"), Mapping)
        and isinstance(independent.get("evidence"), Mapping)
    )


def audit_verification_status(
    snapshot: LedgerSnapshot,
    verification_context_v2: VerificationContextV2 | None = None,
) -> str:
    """Classify latest verification without rewriting or mutating old records.

    A v2 record is only reported as v2_verified when the caller provides fresh
    trusted context and the full semantic validator passes. Without it, the
    audit remains conservative and reports verification_unproven.
    """
    for event in reversed(snapshot.events):
        if event.event_type == "task.verification_passed":
            if _claims_v2_verification(event.payload):
                if (
                    not _is_v2_verification_shape(event.payload)
                    or not isinstance(verification_context_v2, VerificationContextV2)
                ):
                    return "verification_unproven"
                errors = _validate_v2_evidence_payload(
                    event.payload, event.task_id, verification_context_v2
                )
                return "v2_verified" if not errors else "verification_invalid"
            if _is_v1_verification_shape(event.payload):
                return "v1_verified"
            return "verification_unproven"
    return "unverified"


def _canonical(value: Mapping[str, Any]) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _event_hash(fields: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical(fields)).hexdigest()


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write while appending journal data")
        view = view[written:]


def _validate_id(value: str, label: str) -> None:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise LedgerError(f"invalid {label}")


def _validate_timestamp(value: str) -> str:
    if not isinstance(value, str):
        raise LedgerError("timestamp must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise LedgerError("timestamp must be valid ISO-8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise LedgerError("timestamp must include a timezone")
    return value


def _reduce(events: list[TaskEvent]) -> str | None:
    status: str | None = None
    for event in events:
        transitions = _ALLOWED_TRANSITIONS.get(event.event_type)
        if transitions is None or status not in transitions:
            raise LedgerIntegrityError(
                f"illegal transition at sequence {event.sequence}: "
                f"{status!r} -> {event.event_type}"
            )
        status = transitions[status]
    return status


def _decode_event(raw: bytes, expected_sequence: int, expected_previous: str,
                  task_id: str) -> TaskEvent:
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LedgerIntegrityError("journal contains invalid JSON") from exc
    required = {
        "task_id", "sequence", "event_id", "event_type", "actor",
        "timestamp", "payload", "previous_hash", "event_hash",
    }
    if not isinstance(data, dict) or set(data) != required:
        raise LedgerIntegrityError("journal event has an unexpected schema")
    if (data["task_id"] != task_id or type(data["sequence"]) is not int
            or data["sequence"] != expected_sequence):
        raise LedgerIntegrityError("task identity or event sequence mismatch")
    if data["previous_hash"] != expected_previous:
        raise LedgerIntegrityError("journal hash chain is broken")
    if not isinstance(data["payload"], dict):
        raise LedgerIntegrityError("event payload must be an object")
    if not isinstance(data["event_hash"], str) or not _HASH_RE.fullmatch(data["event_hash"]):
        raise LedgerIntegrityError("invalid event hash")
    fields = {key: value for key, value in data.items() if key != "event_hash"}
    try:
        calculated_hash = _event_hash(fields)
    except (TypeError, ValueError) as exc:
        raise LedgerIntegrityError("event contains non-canonical JSON values") from exc
    if calculated_hash != data["event_hash"]:
        raise LedgerIntegrityError(f"event hash mismatch at sequence {expected_sequence}")
    try:
        _validate_id(data["event_id"], "event_id")
        _validate_id(data["actor"], "actor")
        _validate_timestamp(data["timestamp"])
    except LedgerError as exc:
        raise LedgerIntegrityError(str(exc)) from exc
    if not isinstance(data["event_type"], str) or data["event_type"] not in _ALLOWED_TRANSITIONS:
        raise LedgerIntegrityError("unknown event type")
    return TaskEvent(**data)


def read_ledger(path: str | Path, task_id: str) -> LedgerSnapshot:
    """Read and fully verify a task journal without modifying it."""
    _validate_id(task_id, "task_id")
    ledger = Path(path)
    if ledger.is_symlink():
        raise LedgerIntegrityError("journal symlinks are forbidden")
    if not ledger.exists():
        return LedgerSnapshot((), None, GENESIS_HASH)
    if not ledger.is_file():
        raise LedgerIntegrityError("journal path is not a regular file")
    size = ledger.stat().st_size
    if size > MAX_LEDGER_BYTES:
        raise LedgerIntegrityError("journal exceeds configured size limit")
    content = ledger.read_bytes()
    if not content:
        raise LedgerIntegrityError("empty journal file is invalid")
    if not content.endswith(b"\n"):
        raise LedgerIntegrityError("journal ends with a partial event")
    events: list[TaskEvent] = []
    seen_event_ids: set[str] = set()
    previous = GENESIS_HASH
    for sequence, line in enumerate(content.splitlines(), start=1):
        if not line or len(line) > MAX_EVENT_BYTES:
            raise LedgerIntegrityError("empty or oversized journal event")
        event = _decode_event(line, sequence, previous, task_id)
        if event.event_id in seen_event_ids:
            raise LedgerIntegrityError("duplicate event_id in journal")
        seen_event_ids.add(event.event_id)
        events.append(event)
        previous = event.event_hash
    status = _reduce(events)
    return LedgerSnapshot(tuple(events), status, previous)


def append_event(
    path: str | Path,
    *,
    task_id: str,
    actor: str,
    event_type: str,
    payload: Mapping[str, Any],
    expected_head: str,
    event_id: str,
    timestamp: str | None = None,
    verification_context: VerificationContext | None = None,
    require_v1_evidence: bool = False,
    verification_context_v2: VerificationContextV2 | None = None,
    require_v2_evidence: bool = False,
) -> LedgerSnapshot:
    """Append one event using compare-and-swap on the verified journal head.

    A lock-file collision or stale expected_head is rejected. A process crash
    may leave a lock behind; the implementation intentionally does not delete
    stale locks automatically because ownership cannot be proven safely.

    When verification_context is supplied for task.verification_passed, the
    payload must satisfy UPKB Task Evidence Contract v1 before acquiring the
    lock and under the lock. When require_v1_evidence or verification_context is
    supplied for task.completed, the latest verification event must likewise be
    validated v1 evidence (legacy note-only events fail closed).

    Task Evidence v2 is opt-in. A v2-shaped verification event requires
    verification_context_v2 and is validated before and under the lock. A later
    task.completed event for a v2 verification also requires the same trusted
    v2 context. The caller must obtain expected_independent_verification from
    the read-only GitHub context builder; it must not derive it from the payload.
    Existing v1 and legacy journal behavior remains unchanged by default.
    """
    _validate_id(task_id, "task_id")
    _validate_id(actor, "actor")
    _validate_id(event_id, "event_id")
    if not isinstance(event_type, str) or event_type not in _ALLOWED_TRANSITIONS:
        raise LedgerError("unsupported event type")
    if not isinstance(payload, Mapping):
        raise LedgerError("payload must be an object")
    if not isinstance(expected_head, str) or not _HASH_RE.fullmatch(expected_head):
        raise LedgerError("expected_head must be a SHA-256 hash")
    event_time = _validate_timestamp(
        timestamp or datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    if verification_context is not None and verification_context_v2 is not None:
        raise LedgerError("provide either v1 or v2 verification context, not both")
    if verification_context_v2 is not None and not isinstance(verification_context_v2, VerificationContextV2):
        raise LedgerError("verification_context_v2 must be a VerificationContextV2 instance")
    if require_v1_evidence and require_v2_evidence:
        raise LedgerError("v1 and v2 completion requirements cannot be combined")
    if verification_context_v2 is not None and require_v1_evidence:
        raise LedgerError("v2 verification context cannot be combined with require_v1_evidence")
    if require_v2_evidence and event_type not in {"task.verification_passed", "task.completed"}:
        raise LedgerError("require_v2_evidence only applies to verification or completion events")

    safe_payload = dict(payload)
    try:
        encoded_payload = _canonical(safe_payload)
    except (TypeError, ValueError) as exc:
        raise LedgerError("payload must contain JSON-safe values") from exc
    if len(encoded_payload) > MAX_EVENT_BYTES // 2:
        raise LedgerError("payload exceeds configured size limit")

    if event_type == "task.verification_passed":
        if _claims_v2_verification(safe_payload):
            if not _is_v2_verification_shape(safe_payload):
                raise LedgerError("Task Evidence v2 payload has an invalid shape")
            if verification_context_v2 is None:
                raise LedgerError("Task Evidence v2 verification requires trusted VerificationContextV2")
            v2_errors = _validate_v2_evidence_payload(
                safe_payload, task_id, verification_context_v2
            )
            if v2_errors:
                raise LedgerError(
                    "task verification evidence v2 rejected: " + "; ".join(v2_errors)
                )
        elif require_v2_evidence or verification_context_v2 is not None:
            raise LedgerError("Task Evidence v2 was required but payload is not v2")
        elif verification_context is not None:
            evidence_errors = _validate_v1_evidence_payload(
                safe_payload, task_id, verification_context
            )
            if evidence_errors:
                raise LedgerError(
                    "task verification evidence v1 rejected: " + "; ".join(evidence_errors)
                )
    elif require_v2_evidence and event_type == "task.completed" and verification_context_v2 is None:
        raise LedgerError("Task Evidence v2 completion requires trusted VerificationContextV2")

    ledger = Path(path)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    if ledger.is_symlink():
        raise LedgerIntegrityError("journal symlinks are forbidden")
    lock = ledger.with_name(ledger.name + ".lock")
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        lock_fd = os.open(lock, flags, 0o600)
    except FileExistsError as exc:
        raise ConcurrentWriteError("journal is locked by another or stale writer") from exc

    try:
        _write_all(lock_fd, f"pid={os.getpid()}\n".encode("ascii"))
        os.fsync(lock_fd)
        snapshot = read_ledger(ledger, task_id)
        if snapshot.head_hash != expected_head:
            raise ConcurrentWriteError("journal head changed; reload before retrying")
        if any(event.event_id == event_id for event in snapshot.events):
            raise LedgerError("event_id already exists in journal")
        transitions = _ALLOWED_TRANSITIONS[event_type]
        if snapshot.status not in transitions:
            raise LedgerError(
                f"illegal task transition: {snapshot.status!r} -> {event_type}"
            )
        if event_type == "task.verification_passed":
            if _claims_v2_verification(safe_payload):
                if not _is_v2_verification_shape(safe_payload) or verification_context_v2 is None:
                    raise LedgerError(
                        "Task Evidence v2 verification requires a valid payload and trusted VerificationContextV2 under lock"
                    )
                locked_v2_errors = _validate_v2_evidence_payload(
                    safe_payload, task_id, verification_context_v2
                )
                if locked_v2_errors:
                    raise LedgerError(
                        "task verification evidence v2 rejected under lock: "
                        + "; ".join(locked_v2_errors)
                    )
            elif verification_context is not None:
                locked_errors = _validate_v1_evidence_payload(
                    safe_payload, task_id, verification_context
                )
                if locked_errors:
                    raise LedgerError(
                        "task verification evidence v1 rejected under lock: "
                        + "; ".join(locked_errors)
                    )

        if event_type == "task.completed":
            latest_verif = next(
                (e for e in reversed(snapshot.events) if e.event_type == "task.verification_passed"),
                None,
            )
            if latest_verif is not None and _claims_v2_verification(latest_verif.payload):
                if not _is_v2_verification_shape(latest_verif.payload):
                    raise LedgerError("preceding Task Evidence v2 payload has an invalid shape")
                if verification_context_v2 is None:
                    raise LedgerError(
                        "completion after Task Evidence v2 requires trusted VerificationContextV2"
                    )
                prior_v2_errors = _validate_v2_evidence_payload(
                    latest_verif.payload, task_id, verification_context_v2
                )
                if prior_v2_errors:
                    raise LedgerError(
                        "preceding Task Evidence v2 failed context check: "
                        + "; ".join(prior_v2_errors)
                    )
            elif require_v2_evidence or verification_context_v2 is not None:
                raise LedgerError(
                    "task completion requires a preceding Task Evidence Contract v2 verification"
                )
            elif require_v1_evidence or verification_context is not None:
                if latest_verif is None or not _is_v1_verification_shape(latest_verif.payload):
                    raise LedgerError(
                        "task completion requires validated Task Evidence Contract v1 verification"
                    )
                if verification_context is not None:
                    prior_errors = _validate_v1_evidence_payload(
                        latest_verif.payload, task_id, verification_context
                    )
                    if prior_errors:
                        raise LedgerError(
                            "preceding verification evidence failed context check: "
                            + "; ".join(prior_errors)
                        )
        fields = {
            "task_id": task_id,
            "sequence": len(snapshot.events) + 1,
            "event_id": event_id,
            "event_type": event_type,
            "actor": actor,
            "timestamp": event_time,
            "payload": safe_payload,
            "previous_hash": snapshot.head_hash,
        }
        record = dict(fields)
        record["event_hash"] = _event_hash(fields)
        line = _canonical(record) + b"\n"
        if len(line) > MAX_EVENT_BYTES:
            raise LedgerError("event exceeds configured size limit")
        current_size = ledger.stat().st_size if ledger.exists() else 0
        if current_size + len(line) > MAX_LEDGER_BYTES:
            raise LedgerError("journal exceeds configured size limit")
        open_flags = os.O_CREAT | os.O_APPEND | os.O_WRONLY
        if hasattr(os, "O_NOFOLLOW"):
            open_flags |= os.O_NOFOLLOW
        fd = os.open(ledger, open_flags, 0o600)
        try:
            _write_all(fd, line)
            os.fsync(fd)
        finally:
            os.close(fd)
        return read_ledger(ledger, task_id)
    finally:
        try:
            os.close(lock_fd)
        except OSError:
            pass
        try:
            lock.unlink()
        except FileNotFoundError:
            pass
