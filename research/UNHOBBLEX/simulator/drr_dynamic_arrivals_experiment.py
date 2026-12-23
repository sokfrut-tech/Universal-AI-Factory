"""Deterministic DRR queueing experiment with dynamic arrivals.

All costs and service slots are abstract units. This is not a wall-clock benchmark.
"""
from collections import deque


def simulate(visit_cap: int, ticks: int = 500):
    if visit_cap <= 0 or ticks <= 0:
        raise ValueError("visit_cap and ticks must be positive")
    quanta = {"A": 1, "B": 2, "C": 4}
    queues = {p: deque() for p in quanta}
    deficits = {p: 0 for p in quanta}
    waits = {p: [] for p in quanta}
    arrivals = {p: 0 for p in quanta}
    service_units = {p: 0 for p in quanta}
    max_pending_age = {p: 0 for p in quanta}
    sequence = 0
    projects = list(quanta)

    for tick in range(ticks):
        arrivals_now = []
        if tick % 7 == 0:
            arrivals_now.append(("A", 5))
        arrivals_now.extend([("B", 1)] * 3)
        if tick % 10 == 0:
            arrivals_now.extend([("C", 2)] * 8)

        for project, cost in arrivals_now:
            sequence += 1
            queues[project].append((sequence, cost, tick))
            arrivals[project] += 1

        global_slots = 4
        rotation = tick % len(projects)
        for offset in range(len(projects)):
            project = projects[(rotation + offset) % len(projects)]
            if not queues[project] or global_slots <= 0:
                continue
            deficits[project] += quanta[project]
            served = 0
            while (queues[project] and served < visit_cap and global_slots > 0
                   and queues[project][0][1] <= deficits[project]):
                _, cost, arrived_at = queues[project].popleft()
                deficits[project] -= cost
                waits[project].append(tick - arrived_at)
                service_units[project] += cost
                served += 1
                global_slots -= 1

        for project in projects:
            if queues[project]:
                max_pending_age[project] = max(
                    max_pending_age[project], tick - queues[project][0][2]
                )

    result = {}
    for project in projects:
        values = sorted(waits[project])
        p95 = values[min(len(values) - 1, int(0.95 * len(values)))] if values else None
        result[project] = {
            "arrivals": arrivals[project],
            "completed": len(values),
            "queued": len(queues[project]),
            "service_units": service_units[project],
            "p95_wait_ticks": p95,
            "max_wait_ticks": max(values) if values else None,
            "max_pending_age_ticks": max_pending_age[project],
            "remaining_deficit": deficits[project],
        }
    return result
