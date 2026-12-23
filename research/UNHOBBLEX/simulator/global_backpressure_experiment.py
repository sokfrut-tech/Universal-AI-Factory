"""Global count/byte hysteresis gate with queued+active accounting."""
from collections import deque


class GlobalBackpressure:
    def __init__(self, high_tasks, low_tasks, high_bytes, low_bytes,
                 hard_tasks, hard_bytes):
        if not (0 <= low_tasks < high_tasks <= hard_tasks):
            raise ValueError("task thresholds must satisfy 0 <= low < high <= hard")
        if not (0 <= low_bytes < high_bytes <= hard_bytes):
            raise ValueError("byte thresholds must satisfy 0 <= low < high <= hard")
        self.high_tasks = high_tasks
        self.low_tasks = low_tasks
        self.high_bytes = high_bytes
        self.low_bytes = low_bytes
        self.hard_tasks = hard_tasks
        self.hard_bytes = hard_bytes
        self.items = {}
        self.active = set()
        self.paused = False
        self.events = []

    @property
    def outstanding_bytes(self):
        return sum(self.items.values())

    def _refresh(self, tick):
        count = len(self.items)
        size = self.outstanding_bytes
        if self.paused:
            if count <= self.low_tasks and size <= self.low_bytes:
                self.paused = False
                self.events.append((tick, "resume", count, size))
        elif count >= self.high_tasks or size >= self.high_bytes:
            self.paused = True
            self.events.append((tick, "pause", count, size))

    def submit(self, item_id, size_bytes, tick):
        self._refresh(tick)
        if self.paused:
            return "global_backpressure"
        if item_id in self.items:
            return "duplicate_id"
        if size_bytes <= 0:
            raise ValueError("size_bytes must be positive")
        if (len(self.items) + 1 > self.hard_tasks
                or self.outstanding_bytes + size_bytes > self.hard_bytes):
            return "global_hard_limit"
        self.items[item_id] = size_bytes
        self._refresh(tick)
        return "accepted"

    def mark_active(self, item_id):
        if item_id not in self.items:
            return "unknown_item"
        self.active.add(item_id)
        return "active"

    def complete(self, item_id, tick):
        if item_id not in self.items:
            return "unknown_item"
        del self.items[item_id]
        self.active.discard(item_id)
        self._refresh(tick)
        return "completed"

    def snapshot(self):
        return {
            "outstanding_tasks": len(self.items),
            "outstanding_bytes": self.outstanding_bytes,
            "active_tasks": len(self.active),
            "paused": self.paused,
        }


def simulate_hysteresis(low_tasks, ticks=200, arrivals_per_tick=3, workers=2):
    gate = GlobalBackpressure(
        high_tasks=12, low_tasks=low_tasks,
        high_bytes=120, low_bytes=low_tasks * 10,
        hard_tasks=16, hard_bytes=160,
    )
    queue = deque()
    active = []
    accepted = 0
    paused_ticks = 0
    max_outstanding = 0
    for tick in range(ticks):
        for item_id in active:
            gate.complete(item_id, tick)
        active = []
        if gate.paused:
            paused_ticks += 1
        for seq in range(arrivals_per_tick):
            item_id = f"{tick}-{seq}"
            status = gate.submit(item_id, 10, tick)
            if status != "accepted":
                break
            queue.append(item_id)
            accepted += 1
            max_outstanding = max(max_outstanding, gate.snapshot()["outstanding_tasks"])
        for _ in range(min(workers, len(queue))):
            item_id = queue.popleft()
            gate.mark_active(item_id)
            active.append(item_id)
    return {
        "transitions": len(gate.events),
        "pause_events": sum(1 for e in gate.events if e[1] == "pause"),
        "resume_events": sum(1 for e in gate.events if e[1] == "resume"),
        "accepted": accepted,
        "paused_ticks": paused_ticks,
        "max_outstanding": max_outstanding,
        "final": gate.snapshot(),
    }
