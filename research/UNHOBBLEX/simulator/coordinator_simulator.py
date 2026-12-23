"""Deterministic research model of project-level DRR and worker fencing.

No real worker processes are started. CPU cost is an abstract service unit;
CPU slots, memory and provider capacity are independent admission resources.
"""
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, Optional


@dataclass(frozen=True)
class Task:
    task_id: str
    project_id: str
    cpu_cost: int
    memory_mb: int
    payload_bytes: int = 1
    provider: Optional[str] = None
    idempotent: bool = True

    def __post_init__(self):
        if not self.task_id or not self.project_id:
            raise ValueError("task_id and project_id are required")
        if min(self.cpu_cost, self.memory_mb, self.payload_bytes) <= 0:
            raise ValueError("task costs and payload_bytes must be positive")


@dataclass(frozen=True)
class ProjectPolicy:
    quantum: int
    max_queued_tasks: int
    max_queued_bytes: int
    low_watermark_tasks: int
    low_watermark_bytes: int

    def __post_init__(self):
        if min(self.quantum, self.max_queued_tasks, self.max_queued_bytes) <= 0:
            raise ValueError("quantum and queue limits must be positive")
        if not 0 <= self.low_watermark_tasks < self.max_queued_tasks:
            raise ValueError("task low watermark must be below task limit")
        if not 0 <= self.low_watermark_bytes < self.max_queued_bytes:
            raise ValueError("byte low watermark must be below byte limit")


@dataclass(frozen=True)
class ResourceLimits:
    cpu_slots: int
    memory_mb: int
    provider_slots: Dict[str, int] = field(default_factory=dict)


@dataclass
class Attempt:
    task: Task
    attempt_id: int
    fencing_token: int
    lease_expires_at: int
    expired: bool = False
    worker_terminated: bool = False


class Coordinator:
    """Single-threaded model; the caller explicitly advances time and completions."""

    def __init__(self, policies: Dict[str, ProjectPolicy], limits: ResourceLimits,
                 lease_ticks: int = 10, global_queue_tasks: int = 1000,
                 global_queue_bytes: int = 10_000_000):
        if not policies or lease_ticks <= 0:
            raise ValueError("policies and positive lease_ticks are required")
        if limits.cpu_slots <= 0 or limits.memory_mb <= 0:
            raise ValueError("CPU and memory limits must be positive")
        if any(v < 0 for v in limits.provider_slots.values()):
            raise ValueError("provider slot limits cannot be negative")
        if min(global_queue_tasks, global_queue_bytes) <= 0:
            raise ValueError("global queue limits must be positive")
        self.policies = dict(policies)
        self.limits = limits
        self.lease_ticks = lease_ticks
        self.global_queue_tasks = global_queue_tasks
        self.global_queue_bytes = global_queue_bytes
        self.queues: Dict[str, Deque[Task]] = {p: deque() for p in policies}
        self.deficits = {p: 0 for p in policies}
        self.order = list(policies)
        self.cursor = 0
        self.paused = {p: False for p in policies}
        self.active: Dict[int, Attempt] = {}
        self.current_by_task: Dict[str, int] = {}
        self.queued_ids = set()
        self.attempt_counts: Dict[str, int] = {}
        self.terminal: Dict[str, str] = {}
        self.next_token = 1
        self.used_cpu = 0
        self.used_memory = 0
        self.used_providers: Dict[str, int] = {}
        self.now = 0

    def _project_outstanding(self, project_id):
        tasks = list(self.queues[project_id])
        tasks.extend(a.task for a in self.active.values()
                     if a.task.project_id == project_id)
        return len(tasks), sum(t.payload_bytes for t in tasks)

    def _global_outstanding(self):
        tasks = [t for q in self.queues.values() for t in q]
        tasks.extend(a.task for a in self.active.values())
        return len(tasks), sum(t.payload_bytes for t in tasks)

    def submit(self, task: Task):
        if task.project_id not in self.policies:
            return False, "unknown_project"
        if (task.task_id in self.current_by_task or task.task_id in self.queued_ids
                or task.task_id in self.terminal):
            return False, "duplicate_task_id"
        p = self.policies[task.project_id]
        project_n, project_bytes = self._project_outstanding(task.project_id)
        global_n, global_bytes = self._global_outstanding()
        if self.paused[task.project_id]:
            return False, "project_backpressure"
        if project_n + 1 > p.max_queued_tasks or project_bytes + task.payload_bytes > p.max_queued_bytes:
            self.paused[task.project_id] = True
            return False, "project_queue_limit"
        if global_n + 1 > self.global_queue_tasks or global_bytes + task.payload_bytes > self.global_queue_bytes:
            return False, "global_queue_limit"
        self.queues[task.project_id].append(task)
        self.queued_ids.add(task.task_id)
        if project_n + 1 >= p.max_queued_tasks or project_bytes + task.payload_bytes >= p.max_queued_bytes:
            self.paused[task.project_id] = True
        return True, "accepted"

    def _refresh_backpressure(self, project_id):
        p = self.policies[project_id]
        count, size = self._project_outstanding(project_id)
        if self.paused[project_id] and count <= p.low_watermark_tasks and size <= p.low_watermark_bytes:
            self.paused[project_id] = False

    def _fits(self, task):
        if self.used_cpu >= self.limits.cpu_slots:
            return False
        if self.used_memory + task.memory_mb > self.limits.memory_mb:
            return False
        if task.provider:
            cap = self.limits.provider_slots.get(task.provider, 0)
            if self.used_providers.get(task.provider, 0) >= cap:
                return False
        return True

    def _reserve(self, task):
        self.used_cpu += 1
        self.used_memory += task.memory_mb
        if task.provider:
            self.used_providers[task.provider] = self.used_providers.get(task.provider, 0) + 1

    def _release(self, task):
        self.used_cpu -= 1
        self.used_memory -= task.memory_mb
        if task.provider:
            self.used_providers[task.provider] -= 1
            if self.used_providers[task.provider] == 0:
                del self.used_providers[task.provider]
        assert self.used_cpu >= 0 and self.used_memory >= 0

    def _expire_due(self, now):
        for attempt in self.active.values():
            if not attempt.expired and now >= attempt.lease_expires_at:
                attempt.expired = True  # Fence immediately; retain reservations until termination is confirmed.

    def dispatch(self, now: int):
        if now < self.now:
            raise ValueError("time cannot move backwards")
        self.now = now
        self._expire_due(now)
        result = []
        # One quantum per project visit and at most one task/project/tick.
        # Large tasks accrue deficit over ticks, avoiding a busy wait.
        for offset in range(len(self.order)):
            project = self.order[(self.cursor + offset) % len(self.order)]
            queue = self.queues[project]
            if not queue:
                self.deficits[project] = 0
                self._refresh_backpressure(project)
                continue
            task = queue[0]
            if not self._fits(task):
                continue  # Resource waits do not earn service credit.
            self.deficits[project] += self.policies[project].quantum
            if task.cpu_cost > self.deficits[project]:
                continue
            queue.popleft()
            self.queued_ids.remove(task.task_id)
            self.deficits[project] -= task.cpu_cost
            self._refresh_backpressure(project)
            attempt_no = self.attempt_counts.get(task.task_id, 0) + 1
            self.attempt_counts[task.task_id] = attempt_no
            token = self.next_token
            self.next_token += 1
            attempt = Attempt(task, attempt_no, token, now + self.lease_ticks)
            self.active[token] = attempt
            self.current_by_task[task.task_id] = token
            self._reserve(task)
            result.append(attempt)
        self.cursor = (self.cursor + 1) % len(self.order)
        return result

    def complete(self, fencing_token: int, now: int):
        if now < self.now:
            raise ValueError("time cannot move backwards")
        self.now = now
        self._expire_due(now)
        attempt = self.active.get(fencing_token)
        if (not attempt or attempt.expired
                or self.current_by_task.get(attempt.task.task_id) != fencing_token):
            return "stale_or_unknown"
        self._release(attempt.task)
        del self.active[fencing_token]
        del self.current_by_task[attempt.task.task_id]
        self.terminal[attempt.task.task_id] = "completed"
        self._refresh_backpressure(attempt.task.project_id)
        return "completed"

    def confirm_worker_terminated(self, fencing_token: int, now: int):
        if now < self.now:
            raise ValueError("time cannot move backwards")
        self.now = now
        self._expire_due(now)
        attempt = self.active.get(fencing_token)
        if not attempt:
            return "unknown_attempt"
        if not attempt.expired:
            return "lease_not_expired"
        self._release(attempt.task)
        del self.active[fencing_token]
        del self.current_by_task[attempt.task.task_id]
        if attempt.task.idempotent:
            self.queues[attempt.task.project_id].appendleft(attempt.task)
            self.queued_ids.add(attempt.task.task_id)
            self._refresh_backpressure(attempt.task.project_id)
            return "requeued"
        self.terminal[attempt.task.task_id] = "uncertain"
        self._refresh_backpressure(attempt.task.project_id)
        return "uncertain"

    def snapshot(self):
        queued = [t for q in self.queues.values() for t in q]
        outstanding_n, outstanding_bytes = self._global_outstanding()
        return {
            "queued_tasks": len(queued),
            "queued_bytes": sum(t.payload_bytes for t in queued),
            "outstanding_tasks": outstanding_n,
            "outstanding_bytes": outstanding_bytes,
            "used_cpu_slots": self.used_cpu,
            "used_memory_mb": self.used_memory,
            "used_provider_slots": dict(self.used_providers),
            "deficits": dict(self.deficits),
            "paused_projects": sorted(p for p, paused in self.paused.items() if paused),
            "active_attempts": sorted(self.active),
            "terminal": dict(self.terminal),
        }
