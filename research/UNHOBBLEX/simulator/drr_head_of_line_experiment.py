"""Deterministic head-of-line blocking experiment for multi-tenant DRR.

This model has no real workers or elapsed-time execution. Each tick offers one
service opportunity per project. Provider capacity is an independent resource.
"""
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class Job:
    task_id: str
    project_id: str
    arrival_tick: int
    provider: str
    ordering_key: str


def simulate(scan_depth: int, ticks: int = 1000, same_lane: bool = False):
    if scan_depth <= 0 or ticks <= 0:
        raise ValueError("scan_depth and ticks must be positive")
    queues = {"A": deque(), "B": deque()}
    waits = {"A": [], "B": []}
    deficits = {"A": 0, "B": 0}
    blocked_head_max_age = 0

    for tick in range(ticks):
        for project in ("A", "B"):
            blocked = project == "A" and tick == 0
            provider = "offline" if blocked else "available"
            if project == "A" and same_lane:
                ordering_key = "serial-chain"
            elif blocked:
                ordering_key = "serial-chain"
            else:
                ordering_key = f"{project}-independent"
            queues[project].append(Job(
                f"{project}-{tick}", project, tick, provider, ordering_key
            ))

        available_slots = 2
        for project in ("A", "B"):
            if not queues[project]:
                deficits[project] = 0
                continue
            deficits[project] += 1
            candidate = None
            for index, job in enumerate(queues[project]):
                if index >= scan_depth:
                    break
                if job.provider != "available" or available_slots <= 0:
                    continue
                earlier = list(queues[project])[:index]
                # Preserve FIFO within a dependency/ordering lane. Only independent
                # work may pass an earlier blocked task.
                if any(prev.ordering_key == job.ordering_key for prev in earlier):
                    continue
                candidate = (index, job)
                break
            if candidate and deficits[project] >= 1:
                index, job = candidate
                del queues[project][index]
                deficits[project] -= 1
                waits[project].append(tick - job.arrival_tick)
                available_slots -= 1

        head = queues["A"][0] if queues["A"] else None
        if head and head.provider == "offline":
            blocked_head_max_age = max(
                blocked_head_max_age, tick - head.arrival_tick
            )

    result = {}
    for project in ("A", "B"):
        values = sorted(waits[project])
        p95 = values[min(len(values) - 1, int(0.95 * len(values)))] if values else None
        result[project] = {
            "completed": len(values),
            "p95_wait_ticks": p95,
            "max_wait_ticks": max(values) if values else None,
            "queued": len(queues[project]),
        }
    result["blocked_head_max_age_ticks"] = blocked_head_max_age
    return result
