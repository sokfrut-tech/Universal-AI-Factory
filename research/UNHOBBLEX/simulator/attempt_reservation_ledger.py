"""Attempt-scoped, idempotent resource reservation ledger.

The lock makes release's check-and-decrement atomic in this in-process model.
It does not model distributed consensus or durable coordinator recovery.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Barrier, Lock


@dataclass
class Reservation:
    reservation_id: str
    task_id: str
    attempt_id: int
    cpu_slots: int
    memory_mb: int
    provider: str | None
    released: bool = False


class ReservationLedger:
    def __init__(self, cpu_capacity, memory_capacity_mb, provider_capacities=None):
        if cpu_capacity <= 0 or memory_capacity_mb <= 0:
            raise ValueError("CPU and memory capacities must be positive")
        self.cpu_capacity = cpu_capacity
        self.memory_capacity_mb = memory_capacity_mb
        self.provider_capacities = dict(provider_capacities or {})
        self.used_cpu = 0
        self.used_memory_mb = 0
        self.used_providers = {}
        self.reservations = {}
        self._lock = Lock()

    def reserve(self, reservation_id, task_id, attempt_id, cpu_slots,
                memory_mb, provider=None):
        if min(cpu_slots, memory_mb, attempt_id) <= 0:
            raise ValueError("attempt and resource costs must be positive")
        with self._lock:
            if reservation_id in self.reservations:
                return "duplicate_reservation"
            if self.used_cpu + cpu_slots > self.cpu_capacity:
                return "cpu_capacity"
            if self.used_memory_mb + memory_mb > self.memory_capacity_mb:
                return "memory_capacity"
            if provider:
                cap = self.provider_capacities.get(provider, 0)
                if self.used_providers.get(provider, 0) >= cap:
                    return "provider_capacity"
            self.reservations[reservation_id] = Reservation(
                reservation_id, task_id, attempt_id, cpu_slots, memory_mb, provider
            )
            self.used_cpu += cpu_slots
            self.used_memory_mb += memory_mb
            if provider:
                self.used_providers[provider] = self.used_providers.get(provider, 0) + 1
            return "reserved"

    def release(self, reservation_id, attempt_id):
        """Atomically release only the exact attempt's reservation, once."""
        with self._lock:
            reservation = self.reservations.get(reservation_id)
            if reservation is None:
                return "unknown_reservation"
            if reservation.attempt_id != attempt_id:
                return "owner_mismatch"
            if reservation.released:
                return "already_released"
            reservation.released = True
            self.used_cpu -= reservation.cpu_slots
            self.used_memory_mb -= reservation.memory_mb
            if reservation.provider:
                self.used_providers[reservation.provider] -= 1
                if self.used_providers[reservation.provider] == 0:
                    del self.used_providers[reservation.provider]
            assert self.used_cpu >= 0 and self.used_memory_mb >= 0
            return "released"

    def snapshot(self):
        with self._lock:
            return {
                "used_cpu": self.used_cpu,
                "used_memory_mb": self.used_memory_mb,
                "used_providers": dict(self.used_providers),
                "held_reservations": sum(not r.released for r in self.reservations.values()),
            }


class AttemptReservationBook:
    def __init__(self, ledger):
        self.ledger = ledger
        self.attempts = {}
        self.current_by_task = {}
        self._lock = Lock()

    def start(self, task_id, attempt_id, fencing_token, cpu_slots, memory_mb, provider=None):
        reservation_id = f"{task_id}:{attempt_id}:{fencing_token}"
        with self._lock:
            if task_id in self.current_by_task:
                return "attempt_already_current", None
            result = self.ledger.reserve(
                reservation_id, task_id, attempt_id, cpu_slots, memory_mb, provider
            )
            if result != "reserved":
                return result, None
            self.attempts[fencing_token] = {
                "task_id": task_id,
                "attempt_id": attempt_id,
                "reservation_id": reservation_id,
                "expired": False,
                "state": "active",
            }
            self.current_by_task[task_id] = fencing_token
            return "started", reservation_id

    def expire(self, fencing_token):
        with self._lock:
            attempt = self.attempts.get(fencing_token)
            if not attempt or attempt["state"] != "active":
                return "unknown_or_terminal"
            attempt["expired"] = True
            return "expired_fenced"

    def complete(self, fencing_token):
        with self._lock:
            attempt = self.attempts.get(fencing_token)
            if (not attempt or attempt["state"] != "active" or attempt["expired"]
                    or self.current_by_task.get(attempt["task_id"]) != fencing_token):
                return "stale_or_unknown"
            result = self.ledger.release(
                attempt["reservation_id"], attempt["attempt_id"]
            )
            if result != "released":
                return result
            attempt["state"] = "completed"
            del self.current_by_task[attempt["task_id"]]
            return "completed"

    def confirm_terminated(self, fencing_token):
        with self._lock:
            attempt = self.attempts.get(fencing_token)
            if not attempt:
                return "unknown_attempt"
            if attempt["state"] == "terminated":
                return "already_terminated"
            if attempt["state"] != "active" or not attempt["expired"]:
                return "termination_not_expected"
            result = self.ledger.release(
                attempt["reservation_id"], attempt["attempt_id"]
            )
            if result != "released":
                return result
            attempt["state"] = "terminated"
            if self.current_by_task.get(attempt["task_id"]) == fencing_token:
                del self.current_by_task[attempt["task_id"]]
            return "terminated"
