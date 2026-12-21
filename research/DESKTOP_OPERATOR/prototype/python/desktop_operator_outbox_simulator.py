"""Deterministic fake supervisor + transactional-outbox lifecycle simulator.

Research-only state model. It never creates or controls real OS processes.
The ProcessCatalog models a supervisor-visible, stable launch marker. If that
catalog is unavailable, the model remains uncertain and refuses a new spawn.
"""
from __future__ import annotations

import copy
import threading
from dataclasses import dataclass, field
from typing import Literal


class SimulatorError(RuntimeError):
    """Base error for simulator failures."""


class LaunchConflict(SimulatorError):
    """One launch ID was reused with a different immutable envelope."""


class AdmissionConflict(SimulatorError):
    """The task has an unreconciled or unreleased prior attempt."""


class StaleSupervisor(SimulatorError):
    """A superseded supervisor epoch attempted to mutate the registry."""


class StaleLease(SimulatorError):
    """A dispatcher no longer owns the exact unexpired outbox lease."""


class StaleLaunch(SimulatorError):
    """An operation attempted to mutate a terminal or mismatched launch."""


class UnsafeRelease(SimulatorError):
    """The reservation is not safe to release."""


class SimulatedCrash(RuntimeError):
    """Deterministic crash injection at a documented boundary."""


@dataclass(frozen=True)
class LaunchIntent:
    task_id: str
    attempt_id: str
    fencing_token: int
    reservation_id: str
    launch_id: str
    envelope_digest: str
    capability_digest: str

    def __post_init__(self) -> None:
        for name in ("task_id", "attempt_id", "reservation_id", "launch_id",
                     "envelope_digest", "capability_digest"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if isinstance(self.fencing_token, bool) or not isinstance(self.fencing_token, int) or self.fencing_token <= 0:
            raise ValueError("fencing_token must be a positive integer")

    @property
    def binding_key(self) -> tuple[str, str, int, str, str, str]:
        return (
            self.task_id, self.attempt_id, self.fencing_token,
            self.reservation_id, self.capability_digest, self.envelope_digest,
        )


@dataclass
class CatalogEntry:
    envelope_digest: str
    binding_key: tuple[str, str, int, str, str, str]
    worker_identity: str
    alive: bool = True


class ProcessCatalog:
    """Fake authoritative launch catalog with stable active/stopped markers.

    In this simulator, "absent" means no launch marker was ever committed.
    A real adapter must not infer that from live-PID enumeration: it needs a
    durable launch marker or must return unknown/reconcile_required.
    """

    def __init__(self) -> None:
        self.entries: dict[str, CatalogEntry] = {}
        self.spawn_count: dict[str, int] = {}
        self.available = True
        self.lock = threading.RLock()

    def lookup(self, intent: LaunchIntent) -> tuple[str, str | None]:
        with self.lock:
            if not self.available:
                return "unknown", None
            entry = self.entries.get(intent.launch_id)
            if entry is None:
                return "absent", None
            if entry.envelope_digest != intent.envelope_digest or entry.binding_key != intent.binding_key:
                return "conflict", entry.worker_identity
            return ("running" if entry.alive else "stopped"), entry.worker_identity

    def spawn_once(self, intent: LaunchIntent) -> str | None:
        with self.lock:
            if not self.available:
                return None
            entry = self.entries.get(intent.launch_id)
            if entry is not None:
                if entry.envelope_digest != intent.envelope_digest or entry.binding_key != intent.binding_key:
                    raise LaunchConflict("launch marker already belongs to another immutable intent")
                return entry.worker_identity
            self.spawn_count[intent.launch_id] = self.spawn_count.get(intent.launch_id, 0) + 1
            identity = f"fake-worker:{intent.launch_id}:{self.spawn_count[intent.launch_id]}"
            self.entries[intent.launch_id] = CatalogEntry(
                intent.envelope_digest, intent.binding_key, identity, True
            )
            return identity

    def terminate(self, launch_id: str, worker_identity: str) -> bool:
        with self.lock:
            if not self.available:
                return False
            entry = self.entries.get(launch_id)
            if entry is None or entry.worker_identity != worker_identity:
                return False
            entry.alive = False
            return True

    def snapshot(self) -> dict[str, object]:
        with self.lock:
            return {
                "entries": copy.deepcopy(self.entries),
                "spawn_count": dict(self.spawn_count),
                "available": self.available,
            }

    @classmethod
    def restore(cls, snapshot: dict[str, object]) -> "ProcessCatalog":
        catalog = cls()
        catalog.entries = copy.deepcopy(snapshot["entries"])
        catalog.spawn_count = dict(snapshot["spawn_count"])
        catalog.available = bool(snapshot["available"])
        return catalog


@dataclass
class SupervisorRecord:
    envelope_digest: str
    binding_key: tuple[str, str, int, str, str, str]
    state: Literal["accepted", "running", "reconcile_required", "worker_not_spawned", "quiescent"]
    owner_epoch: int
    worker_identity: str | None = None
    spawn_gate_closed: bool = False
    closing_epoch: int | None = None


@dataclass
class PendingStart:
    binding_key: tuple[str, str, int, str, str, str]
    request_id: str
    accepted_epoch: int
    state: Literal["accepted", "cancelled", "completed"] = "accepted"


@dataclass(frozen=True)
class StartRequestReceipt:
    launch_id: str
    request_id: str
    binding_key: tuple[str, str, int, str, str, str]
    supervisor_epoch: int
    accepted: bool
    terminal_state: str | None = None


class SupervisorRegistry:
    """Durable-state stand-in shared by supervisor incarnations."""

    def __init__(self) -> None:
        self.records: dict[str, SupervisorRecord] = {}
        self.pending_starts: dict[tuple[str, str], PendingStart] = {}
        self.active_epoch = 0
        self.lock = threading.RLock()

    def acquire_epoch(self) -> int:
        with self.lock:
            self.active_epoch += 1
            return self.active_epoch

    def snapshot(self) -> dict[str, object]:
        with self.lock:
            return {
                "records": copy.deepcopy(self.records),
                "pending_starts": copy.deepcopy(self.pending_starts),
                "active_epoch": self.active_epoch,
            }

    @classmethod
    def restore(cls, snapshot: dict[str, object]) -> "SupervisorRegistry":
        registry = cls()
        registry.records = copy.deepcopy(snapshot["records"])
        registry.pending_starts = copy.deepcopy(snapshot.get("pending_starts", {}))
        registry.active_epoch = int(snapshot["active_epoch"])
        return registry


@dataclass(frozen=True)
class SupervisorReceipt:
    launch_id: str
    envelope_digest: str
    binding_key: tuple[str, str, int, str, str, str]
    status: Literal["started", "not_spawned", "quiescent", "unknown"]
    supervisor_epoch: int
    worker_identity: str | None
    spawn_gate_closed: bool
    no_pending_start_requests: bool
    process_boundary_empty: bool


class FakeSupervisor:
    """Linearizes start/stop on a per-registry lock and launch-ID gate."""

    def __init__(self, registry: SupervisorRegistry, catalog: ProcessCatalog) -> None:
        self.registry = registry
        self.catalog = catalog
        self.epoch = registry.acquire_epoch()

    def restart(self) -> "FakeSupervisor":
        return FakeSupervisor(self.registry, self.catalog)

    def _check_epoch(self) -> None:
        if self.epoch != self.registry.active_epoch:
            raise StaleSupervisor(
                f"supervisor epoch {self.epoch} was superseded by {self.registry.active_epoch}"
            )

    def _pending_for_launch(self, launch_id: str) -> list[PendingStart]:
        return [
            pending for (pending_launch_id, _), pending in self.registry.pending_starts.items()
            if pending_launch_id == launch_id and pending.state == "accepted"
        ]

    def _receipt(self, intent: LaunchIntent, record: SupervisorRecord,
                 status: str, empty: bool) -> SupervisorReceipt:
        no_pending = not self._pending_for_launch(intent.launch_id)
        return SupervisorReceipt(
            launch_id=intent.launch_id,
            envelope_digest=intent.envelope_digest,
            binding_key=intent.binding_key,
            status=status,  # type: ignore[arg-type]
            supervisor_epoch=self.epoch,
            worker_identity=record.worker_identity,
            spawn_gate_closed=record.spawn_gate_closed,
            no_pending_start_requests=no_pending,
            process_boundary_empty=empty,
        )

    def begin_start(self, intent: LaunchIntent, request_id: str) -> StartRequestReceipt:
        """Persist acceptance of a start request without creating a process yet."""
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("request_id must be a non-empty string")
        with self.registry.lock:
            self._check_epoch()
            record = self.registry.records.get(intent.launch_id)
            if record is None:
                record = SupervisorRecord(intent.envelope_digest, intent.binding_key, "accepted", self.epoch)
                self.registry.records[intent.launch_id] = record
            elif record.envelope_digest != intent.envelope_digest or record.binding_key != intent.binding_key:
                raise LaunchConflict("launch ID is already bound to another immutable intent")

            key = (intent.launch_id, request_id)
            existing = self.registry.pending_starts.get(key)
            if existing is not None:
                if existing.binding_key != intent.binding_key:
                    raise LaunchConflict("start request ID is bound to another immutable launch")
                if existing.state == "accepted" and not record.spawn_gate_closed:
                    return StartRequestReceipt(
                        intent.launch_id, request_id, intent.binding_key, self.epoch, True
                    )
                terminal = (
                    "not_spawned" if record.state == "worker_not_spawned" else
                    "quiescent" if record.state == "quiescent" else
                    "started" if record.state == "running" else "unknown"
                )
                return StartRequestReceipt(
                    intent.launch_id, request_id, intent.binding_key, self.epoch, False, terminal
                )

            if record.spawn_gate_closed or record.state in {"worker_not_spawned", "quiescent"}:
                terminal = "not_spawned" if record.state == "worker_not_spawned" else (
                    "quiescent" if record.state == "quiescent" else "unknown"
                )
                return StartRequestReceipt(
                    intent.launch_id, request_id, intent.binding_key, self.epoch, False, terminal
                )
            if record.state == "running":
                return StartRequestReceipt(
                    intent.launch_id, request_id, intent.binding_key, self.epoch, False, "started"
                )

            record.owner_epoch = self.epoch
            record.state = "accepted"
            self.registry.pending_starts[key] = PendingStart(
                binding_key=intent.binding_key,
                request_id=request_id,
                accepted_epoch=self.epoch,
                state="accepted",
            )
            return StartRequestReceipt(
                intent.launch_id, request_id, intent.binding_key, self.epoch, True
            )

    def complete_start(self, intent: LaunchIntent, request_id: str,
                       crash_at: str | None = None) -> SupervisorReceipt:
        """Complete a previously accepted start after an arbitrary delay/callback."""
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("request_id must be a non-empty string")
        allowed = {None, "after_process_spawn_before_registry_commit", "after_registry_commit_before_ack"}
        if crash_at not in allowed:
            raise ValueError("unknown completion crash point")
        with self.registry.lock:
            self._check_epoch()
            record = self.registry.records.get(intent.launch_id)
            if record is None or record.binding_key != intent.binding_key:
                raise StaleLaunch("launch intent has no matching supervisor record")
            record.owner_epoch = self.epoch
            key = (intent.launch_id, request_id)
            pending = self.registry.pending_starts.get(key)

            if pending is None:
                if record.spawn_gate_closed:
                    status = "not_spawned" if record.state == "worker_not_spawned" else (
                        "quiescent" if record.state == "quiescent" else "unknown"
                    )
                    return self._receipt(intent, record, status, status in {"not_spawned", "quiescent"})
                if record.state == "running":
                    return self._receipt(intent, record, "started", False)
                raise StaleLaunch("unknown start request ID")
            if pending.binding_key != intent.binding_key:
                raise LaunchConflict("pending start request is bound to another immutable intent")

            if pending.state == "cancelled" or record.spawn_gate_closed:
                pending.state = "cancelled"
                catalog_state, worker = self.catalog.lookup(intent)
                if catalog_state == "unknown":
                    record.state = "reconcile_required"
                    return self._receipt(intent, record, "unknown", False)
                if catalog_state == "conflict":
                    raise LaunchConflict("catalog launch marker digest mismatch")
                if catalog_state == "running":
                    if record.worker_identity is not None and record.worker_identity != worker:
                        record.state = "reconcile_required"
                        return self._receipt(intent, record, "unknown", False)
                    record.worker_identity = worker
                    if not self.catalog.terminate(intent.launch_id, worker or ""):
                        record.state = "reconcile_required"
                        return self._receipt(intent, record, "unknown", False)
                    catalog_state, worker = self.catalog.lookup(intent)
                if catalog_state == "stopped" and worker is not None:
                    if record.worker_identity is not None and record.worker_identity != worker:
                        record.state = "reconcile_required"
                        return self._receipt(intent, record, "unknown", False)
                    record.worker_identity = worker
                    record.state = "quiescent"
                    return self._receipt(intent, record, "quiescent", True)
                if catalog_state == "absent" and record.worker_identity is None:
                    record.state = "worker_not_spawned"
                    return self._receipt(intent, record, "not_spawned", True)
                record.state = "reconcile_required"
                return self._receipt(intent, record, "unknown", False)

            if pending.state == "completed":
                catalog_state, worker = self.catalog.lookup(intent)
                if catalog_state == "running" and worker == record.worker_identity:
                    return self._receipt(intent, record, "started", False)
                if catalog_state == "stopped" and worker == record.worker_identity:
                    if record.spawn_gate_closed:
                        record.state = "quiescent"
                        return self._receipt(intent, record, "quiescent", True)
                    record.state = "reconcile_required"
                return self._receipt(intent, record, "unknown", False)

            catalog_state, worker = self.catalog.lookup(intent)
            if catalog_state == "conflict":
                raise LaunchConflict("OS-visible launch marker has a different immutable binding")
            if catalog_state == "unknown":
                record.state = "reconcile_required"
                return self._receipt(intent, record, "unknown", False)
            if catalog_state == "stopped":
                record.worker_identity = worker
                record.state = "reconcile_required"
                pending.state = "completed"
                return self._receipt(intent, record, "unknown", False)
            if catalog_state == "running":
                worker_identity = worker
            else:
                worker_identity = self.catalog.spawn_once(intent)
                if worker_identity is None:
                    record.state = "reconcile_required"
                    return self._receipt(intent, record, "unknown", False)
                if crash_at == "after_process_spawn_before_registry_commit":
                    raise SimulatedCrash("crash after OS process creation, before supervisor registry commit")

            record.worker_identity = worker_identity
            record.state = "running"
            pending.state = "completed"
            if crash_at == "after_registry_commit_before_ack":
                raise SimulatedCrash("crash after worker identity commit, before acknowledgement")
            return self._receipt(intent, record, "started", False)

    def ensure_started(self, intent: LaunchIntent, crash_at: str | None = None) -> SupervisorReceipt:
        """Compatibility path that accepts and immediately completes one start request."""
        allowed = {None, "after_accept_before_spawn",
                   "after_process_spawn_before_registry_commit",
                   "after_registry_commit_before_ack"}
        if crash_at not in allowed:
            raise ValueError("unknown crash injection point")
        request_id = f"{intent.launch_id}:start:v1"
        accepted = self.begin_start(intent, request_id)
        if not accepted.accepted:
            return self.complete_start(intent, request_id)
        if crash_at == "after_accept_before_spawn":
            raise SimulatedCrash("crash after supervisor accepted launch ID, before process creation")
        return self.complete_start(
            intent, request_id,
            crash_at if crash_at != "after_accept_before_spawn" else None,
        )

    def lookup(self, intent: LaunchIntent) -> SupervisorReceipt:
        with self.registry.lock:
            self._check_epoch()
            record = self.registry.records.get(intent.launch_id)
            if record is None:
                # A process without a committed launch record cannot be trusted/adopted.
                # Pending requests may nevertheless survive a partial registry restore.
                no_pending = not self._pending_for_launch(intent.launch_id)
                return SupervisorReceipt(
                    intent.launch_id, intent.envelope_digest, intent.binding_key, "unknown",
                    self.epoch, None, False, no_pending, False,
                )
            if record.envelope_digest != intent.envelope_digest or record.binding_key != intent.binding_key:
                raise LaunchConflict("launch ID is already bound to another immutable intent")
            if record.spawn_gate_closed:
                if record.state == "worker_not_spawned":
                    return self._receipt(intent, record, "not_spawned", True)
                if record.state == "quiescent":
                    return self._receipt(intent, record, "quiescent", True)
                return self._receipt(intent, record, "unknown", False)
            catalog_state, worker = self.catalog.lookup(intent)
            if catalog_state == "unknown":
                record.state = "reconcile_required"
                return self._receipt(intent, record, "unknown", False)
            if catalog_state == "conflict":
                raise LaunchConflict("catalog launch marker digest mismatch")
            if catalog_state == "running":
                record.worker_identity = worker
                record.owner_epoch = self.epoch
                record.state = "running"
                return self._receipt(intent, record, "started", False)
            if catalog_state == "stopped":
                record.worker_identity = worker
                record.owner_epoch = self.epoch
                record.state = "reconcile_required"
                return self._receipt(intent, record, "unknown", False)
            return self._receipt(intent, record, "unknown", False)

    def request_stop(self, intent: LaunchIntent) -> SupervisorReceipt:
        """Close the launch gate first, then drain an already-created worker."""
        with self.registry.lock:
            self._check_epoch()
            record = self.registry.records.get(intent.launch_id)
            if record is None:
                # The supervisor registry can be lost independently of the OS
                # launch marker. Reconstruct the closed record, then inspect the
                # authoritative catalog before claiming that no worker existed.
                record = SupervisorRecord(
                    intent.envelope_digest, intent.binding_key, "accepted", self.epoch
                )
                self.registry.records[intent.launch_id] = record
            if record.envelope_digest != intent.envelope_digest or record.binding_key != intent.binding_key:
                raise LaunchConflict("launch ID is already bound to another immutable intent")
            if record.state == "worker_not_spawned":
                return self._receipt(intent, record, "not_spawned", True)
            if record.state == "quiescent":
                return self._receipt(intent, record, "quiescent", True)

            # This is the linearization point: no later ensure_started can pass the gate.
            record.spawn_gate_closed = True
            record.closing_epoch = self.epoch
            record.owner_epoch = self.epoch
            for (pending_launch_id, _), pending in self.registry.pending_starts.items():
                if pending_launch_id == intent.launch_id and pending.state == "accepted":
                    pending.state = "cancelled"
            catalog_state, worker = self.catalog.lookup(intent)
            if catalog_state == "unknown":
                record.state = "reconcile_required"
                return self._receipt(intent, record, "unknown", False)
            if catalog_state == "conflict":
                raise LaunchConflict("catalog launch marker digest mismatch")
            if catalog_state == "absent":
                if record.worker_identity is None:
                    record.state = "worker_not_spawned"
                    return self._receipt(intent, record, "not_spawned", True)
                record.state = "reconcile_required"
                return self._receipt(intent, record, "unknown", False)
            if record.worker_identity is not None and record.worker_identity != worker:
                record.state = "reconcile_required"
                return self._receipt(intent, record, "unknown", False)
            record.worker_identity = worker
            if catalog_state == "running":
                stopped = self.catalog.terminate(intent.launch_id, worker or "")
                if not stopped:
                    record.state = "reconcile_required"
                    return self._receipt(intent, record, "unknown", False)
            final_state, final_worker = self.catalog.lookup(intent)
            if final_state == "stopped" and final_worker == record.worker_identity:
                record.state = "quiescent"
                return self._receipt(intent, record, "quiescent", True)
            record.state = "reconcile_required"
            return self._receipt(intent, record, "unknown", False)


@dataclass
class OutboxEntry:
    intent: LaunchIntent
    state: Literal["pending", "leased", "worker_started", "reconcile_required",
                   "worker_not_spawned", "quiescent", "released"] = "pending"
    lease_owner: str | None = None
    lease_id: str | None = None
    lease_expires_tick: int = -1
    delivery_attempts: int = 0
    worker_identity: str | None = None
    supervisor_epoch: int | None = None
    side_effect_outcome: Literal["unknown", "absent", "present"] = "unknown"
    reservation_state: Literal["held", "released"] = "held"
    last_receipt: SupervisorReceipt | None = None


class OutboxLedger:
    """Coordinator-side durable-state stand-in with explicit snapshot/restore."""

    def __init__(self) -> None:
        self.entries: dict[str, OutboxEntry] = {}
        self.lock = threading.RLock()

    def enqueue(self, intent: LaunchIntent) -> OutboxEntry:
        with self.lock:
            existing = self.entries.get(intent.launch_id)
            if existing is not None:
                if existing.intent != intent:
                    raise LaunchConflict("launch ID reused with a changed immutable intent")
                return copy.deepcopy(existing)
            if any(entry.intent.reservation_id == intent.reservation_id
                   for entry in self.entries.values()):
                raise LaunchConflict("reservation ID is already bound to another launch")
            if any((entry.intent.task_id, entry.intent.attempt_id) ==
                   (intent.task_id, intent.attempt_id) for entry in self.entries.values()):
                raise LaunchConflict("task/attempt pair is already bound to another launch")
            previous = [entry for entry in self.entries.values()
                        if entry.intent.task_id == intent.task_id]
            if previous:
                prior = max(previous, key=lambda item: item.intent.fencing_token)
                if intent.fencing_token <= prior.intent.fencing_token:
                    raise StaleLaunch("fencing token must increase for a new attempt")
                if prior.reservation_state != "released" or prior.side_effect_outcome != "absent":
                    raise AdmissionConflict("previous attempt is not safely released with side-effect absence")
            entry = OutboxEntry(intent)
            self.entries[intent.launch_id] = entry
            return copy.deepcopy(entry)

    def get(self, launch_id: str) -> OutboxEntry:
        with self.lock:
            if launch_id not in self.entries:
                raise KeyError(launch_id)
            return copy.deepcopy(self.entries[launch_id])

    def claim(self, launch_id: str, owner: str, now_tick: int,
              lease_ticks: int = 3) -> str | None:
        """Atomically claim and return the exact fencing lease ID, or None."""
        if not isinstance(launch_id, str) or not launch_id.strip():
            raise ValueError("launch_id must be a non-empty string")
        if not isinstance(owner, str) or not owner.strip():
            raise ValueError("owner must be a non-empty string")
        if isinstance(now_tick, bool) or not isinstance(now_tick, int) or now_tick < 0:
            raise ValueError("now_tick must be a non-negative integer")
        if isinstance(lease_ticks, bool) or not isinstance(lease_ticks, int) or lease_ticks <= 0:
            raise ValueError("lease_ticks must be a positive integer")
        with self.lock:
            entry = self.entries[launch_id]
            if entry.state in {"worker_started", "worker_not_spawned", "quiescent", "released"}:
                return None
            if entry.lease_owner is not None and now_tick < entry.lease_expires_tick:
                return None
            entry.lease_owner = owner
            entry.lease_id = f"{launch_id}:{owner}:{entry.delivery_attempts + 1}"
            entry.lease_expires_tick = now_tick + lease_ticks
            entry.delivery_attempts += 1
            if entry.state == "pending":
                entry.state = "leased"
            return entry.lease_id

    @staticmethod
    def _clear_lease_entry(entry: OutboxEntry) -> None:
        entry.lease_owner = None
        entry.lease_id = None
        entry.lease_expires_tick = -1
        if entry.state == "leased":
            entry.state = "pending"

    @staticmethod
    def _validate_lease(entry: OutboxEntry, lease_id: str | None,
                        now_tick: int | None, force: bool = False) -> None:
        if force:
            return
        if not isinstance(lease_id, str) or not lease_id:
            raise StaleLease("coordinator write requires an explicit lease ID or forced supervisor transition")
        if not isinstance(entry.lease_id, str) or not entry.lease_id or lease_id != entry.lease_id:
            raise StaleLease("lease has already been cleared or superseded")
        if not isinstance(entry.lease_owner, str) or not entry.lease_owner.strip():
            raise StaleLease("current lease owner is missing or invalid")
        if now_tick is None:
            raise StaleLease("dispatcher acknowledgement must supply its commit tick")
        if isinstance(now_tick, bool) or not isinstance(now_tick, int) or now_tick < 0:
            raise ValueError("now_tick must be a non-negative integer")
        if now_tick >= entry.lease_expires_tick:
            raise StaleLease("dispatcher lease expired before acknowledgement commit")

    def clear_lease(self, launch_id: str, lease_id: str | None = None,
                    now_tick: int | None = None, *, force: bool = False) -> None:
        with self.lock:
            entry = self.entries[launch_id]
            self._validate_lease(entry, lease_id, now_tick, force)
            self._clear_lease_entry(entry)

    def mark_started(self, launch_id: str, receipt: SupervisorReceipt, *,
                     lease_id: str | None = None, now_tick: int | None = None,
                     force: bool = False) -> None:
        with self.lock:
            entry = self.entries[launch_id]
            self._validate_receipt(entry, receipt)
            self._validate_lease(entry, lease_id, now_tick, force)
            if receipt.status != "started" or not receipt.worker_identity:
                raise StaleLaunch("started receipt must include a worker identity")
            if entry.state in {"worker_not_spawned", "quiescent", "released"}:
                raise StaleLaunch("terminal outbox entry cannot become running")
            if entry.worker_identity is not None and entry.worker_identity != receipt.worker_identity:
                raise LaunchConflict("coordinator already recorded a different worker identity")
            if force:
                self._clear_lease_entry(entry)
            entry.worker_identity = receipt.worker_identity
            entry.supervisor_epoch = receipt.supervisor_epoch
            entry.last_receipt = receipt
            entry.state = "worker_started"

    def mark_reconcile_required(self, launch_id: str, receipt: SupervisorReceipt, *,
                                lease_id: str | None = None, now_tick: int | None = None,
                                force: bool = False) -> None:
        with self.lock:
            entry = self.entries[launch_id]
            self._validate_receipt(entry, receipt)
            self._validate_lease(entry, lease_id, now_tick, force)
            if entry.state not in {"worker_not_spawned", "quiescent", "released"}:
                if force:
                    self._clear_lease_entry(entry)
                entry.last_receipt = receipt
                entry.supervisor_epoch = receipt.supervisor_epoch
                entry.state = "reconcile_required"

    def mark_worker_not_spawned(self, launch_id: str, receipt: SupervisorReceipt, *,
                                lease_id: str | None = None, now_tick: int | None = None,
                                force: bool = False) -> None:
        with self.lock:
            entry = self.entries[launch_id]
            self._validate_receipt(entry, receipt)
            self._validate_lease(entry, lease_id, now_tick, force)
            if receipt.status != "not_spawned" or not (
                receipt.spawn_gate_closed and receipt.no_pending_start_requests
                and receipt.process_boundary_empty
            ):
                raise UnsafeRelease("no-spawn receipt does not prove a closed launch gate and empty process boundary")
            if entry.worker_identity is not None:
                raise StaleLaunch("a launch with a recorded worker cannot become no-spawn")
            if entry.state == "released":
                raise StaleLaunch("released launch is terminal")
            if force:
                self._clear_lease_entry(entry)
            entry.last_receipt = receipt
            entry.supervisor_epoch = receipt.supervisor_epoch
            entry.state = "worker_not_spawned"

    def mark_quiescent(self, launch_id: str, receipt: SupervisorReceipt, *,
                       lease_id: str | None = None, now_tick: int | None = None,
                       force: bool = False) -> None:
        with self.lock:
            entry = self.entries[launch_id]
            self._validate_receipt(entry, receipt)
            self._validate_lease(entry, lease_id, now_tick, force)
            if receipt.status != "quiescent" or not (
                receipt.spawn_gate_closed and receipt.no_pending_start_requests
                and receipt.process_boundary_empty
            ):
                raise UnsafeRelease("quiescence receipt lacks spawn-gate closure or process-boundary proof")
            if entry.worker_identity is None or entry.worker_identity != receipt.worker_identity:
                raise StaleLaunch("quiescence does not identify the coordinator-bound worker")
            if force:
                self._clear_lease_entry(entry)
            entry.last_receipt = receipt
            entry.supervisor_epoch = receipt.supervisor_epoch
            entry.state = "quiescent"

    def reconcile_side_effect(self, launch_id: str, outcome: str) -> None:
        if outcome not in {"unknown", "absent", "present"}:
            raise ValueError("outcome must be unknown, absent or present")
        with self.lock:
            entry = self.entries[launch_id]
            if entry.state not in {"worker_not_spawned", "quiescent"}:
                raise UnsafeRelease("side-effect reconciliation requires closed/empty worker boundary")
            if entry.side_effect_outcome in {"absent", "present"} and entry.side_effect_outcome != outcome:
                raise StaleLaunch("a known side-effect outcome cannot be reversed")
            entry.side_effect_outcome = outcome  # unknown can later become a known result

    def release_reservation(self, launch_id: str, reservation_id: str) -> None:
        with self.lock:
            entry = self.entries[launch_id]
            if entry.intent.reservation_id != reservation_id:
                raise StaleLaunch("reservation ID does not match launch intent")
            if entry.reservation_state == "released":
                raise StaleLaunch("reservation already released")
            if entry.state not in {"worker_not_spawned", "quiescent"}:
                raise UnsafeRelease("worker boundary is not closed and empty")
            if entry.side_effect_outcome not in {"absent", "present"}:
                raise UnsafeRelease("side-effect outcome is still unknown")
            entry.reservation_state = "released"
            entry.state = "released"

    def snapshot(self) -> dict[str, object]:
        with self.lock:
            return {"entries": copy.deepcopy(self.entries)}

    @classmethod
    def restore(cls, snapshot: dict[str, object]) -> "OutboxLedger":
        ledger = cls()
        ledger.entries = copy.deepcopy(snapshot["entries"])
        return ledger

    @staticmethod
    def _validate_receipt(entry: OutboxEntry, receipt: SupervisorReceipt) -> None:
        if not isinstance(receipt, SupervisorReceipt):
            raise TypeError("receipt must be a SupervisorReceipt")
        if (
            receipt.launch_id != entry.intent.launch_id
            or receipt.envelope_digest != entry.intent.envelope_digest
            or receipt.binding_key != entry.intent.binding_key
        ):
            raise LaunchConflict("supervisor receipt is not bound to this exact immutable launch intent")
        epoch = receipt.supervisor_epoch
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch <= 0:
            raise StaleSupervisor("supervisor receipt must carry a positive integer epoch")
        if entry.supervisor_epoch is not None and epoch < entry.supervisor_epoch:
            raise StaleSupervisor("receipt from an older supervisor epoch cannot mutate the outbox")


@dataclass(frozen=True)
class PendingDelivery:
    launch_id: str
    lease_id: str
    request_id: str
    intent: LaunchIntent


class OutboxDispatcher:
    def __init__(self, ledger: OutboxLedger, supervisor: FakeSupervisor) -> None:
        self.ledger = ledger
        self.supervisor = supervisor

    def begin_delivery(self, launch_id: str, owner: str, now_tick: int,
                       lease_ticks: int = 3) -> PendingDelivery | None:
        """Claim an outbox lease and durably submit the same launch-scoped request."""
        lease_id = self.ledger.claim(launch_id, owner, now_tick, lease_ticks)
        if lease_id is None:
            return None
        intent = self.ledger.get(launch_id).intent
        request_id = f"{launch_id}:start:v1"
        self.supervisor.begin_start(intent, request_id)
        return PendingDelivery(launch_id, lease_id, request_id, intent)

    def complete_delivery(self, pending: PendingDelivery, now_tick: int,
                          crash_at_supervisor: str | None = None,
                          crash_after_supervisor_ack: bool = False) -> str:
        """Complete a delayed supervisor callback and fence its coordinator write."""
        if isinstance(now_tick, bool) or not isinstance(now_tick, int):
            raise ValueError("now_tick must be an integer")
        if now_tick < 0:
            raise ValueError("now_tick must be non-negative")
        if not isinstance(pending, PendingDelivery):
            raise TypeError("pending must be a PendingDelivery")
        if not isinstance(pending.intent, LaunchIntent):
            raise TypeError("pending.intent must be a LaunchIntent")
        if not isinstance(pending.launch_id, str) or not pending.launch_id.strip():
            raise ValueError("pending.launch_id must be a non-empty string")
        if not isinstance(pending.request_id, str) or not pending.request_id.strip():
            raise ValueError("pending.request_id must be a non-empty string")
        if pending.launch_id != pending.intent.launch_id:
            raise LaunchConflict("pending delivery launch ID does not match immutable intent")
        if pending.request_id != f"{pending.launch_id}:start:v1":
            raise StaleLaunch("pending delivery has an unknown or non-canonical start request ID")
        current_entry = self.ledger.get(pending.launch_id)
        if current_entry.intent != pending.intent:
            raise LaunchConflict("pending delivery intent does not match coordinator outbox")
        if not isinstance(pending.lease_id, str) or not pending.lease_id:
            raise StaleLease("pending delivery must carry its exact outbox lease ID")
        receipt = self.supervisor.complete_start(
            pending.intent, pending.request_id, crash_at=crash_at_supervisor
        )
        if crash_after_supervisor_ack:
            raise SimulatedCrash("coordinator crashed after supervisor acknowledgement, before ledger commit")
        launch_id = pending.launch_id
        lease_id = pending.lease_id
        if receipt.status == "started":
            self.ledger.mark_started(launch_id, receipt, lease_id=lease_id, now_tick=now_tick)
        elif receipt.status == "not_spawned":
            self.ledger.mark_worker_not_spawned(
                launch_id, receipt, lease_id=lease_id, now_tick=now_tick
            )
        elif receipt.status == "quiescent" and receipt.worker_identity:
            current = self.ledger.get(launch_id)
            if current.worker_identity is None:
                self.ledger.mark_started(launch_id, SupervisorReceipt(
                    receipt.launch_id, receipt.envelope_digest, receipt.binding_key, "started",
                    receipt.supervisor_epoch, receipt.worker_identity, False, True, False,
                ), lease_id=lease_id, now_tick=now_tick)
            self.ledger.mark_quiescent(
                launch_id, receipt, lease_id=lease_id, now_tick=now_tick
            )
        else:
            self.ledger.mark_reconcile_required(
                launch_id, receipt, lease_id=lease_id, now_tick=now_tick
            )
        self.ledger.clear_lease(launch_id, lease_id=lease_id, now_tick=now_tick)
        return self.ledger.get(launch_id).state

    def deliver(self, launch_id: str, owner: str, now_tick: int,
                lease_ticks: int = 3, crash_at_supervisor: str | None = None,
                crash_after_supervisor_ack: bool = False,
                completion_tick: int | None = None) -> str:
        pending = self.begin_delivery(launch_id, owner, now_tick, lease_ticks)
        if pending is None:
            return self.ledger.get(launch_id).state
        if crash_at_supervisor == "after_accept_before_spawn":
            raise SimulatedCrash("crash after supervisor accepted launch ID, before process creation")
        commit_tick = now_tick if completion_tick is None else completion_tick
        if isinstance(commit_tick, bool) or not isinstance(commit_tick, int):
            raise ValueError("completion_tick must be an integer")
        if commit_tick < now_tick:
            raise ValueError("completion_tick cannot precede the claim tick")
        return self.complete_delivery(
            pending, commit_tick,
            crash_at_supervisor=crash_at_supervisor,
            crash_after_supervisor_ack=crash_after_supervisor_ack,
        )

    def request_stop(self, launch_id: str) -> str:
        current = self.ledger.get(launch_id)
        if current.state == "released" or current.reservation_state == "released":
            # A released launch is terminal. Repeated Stop is an idempotent
            # read and must not ask the supervisor to rewrite terminal state.
            return "released"
        intent = current.intent
        receipt = self.supervisor.request_stop(intent)
        if receipt.status == "not_spawned":
            self.ledger.mark_worker_not_spawned(launch_id, receipt, force=True)
        elif receipt.status == "quiescent":
            current = self.ledger.get(launch_id)
            if current.worker_identity is None:
                self.ledger.mark_started(launch_id, SupervisorReceipt(
                    receipt.launch_id, receipt.envelope_digest, receipt.binding_key, "started",
                    receipt.supervisor_epoch, receipt.worker_identity,
                    False, True, False,
                ), force=True)
            self.ledger.mark_quiescent(launch_id, receipt, force=True)
        else:
            self.ledger.mark_reconcile_required(launch_id, receipt, force=True)
        self.ledger.clear_lease(launch_id, force=True)
        return self.ledger.get(launch_id).state
