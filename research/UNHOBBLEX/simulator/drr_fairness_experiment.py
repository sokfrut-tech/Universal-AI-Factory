"""Deterministic DRR fairness experiment; abstract service units, no workers."""
from collections import deque
from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class WorkItem:
    cost: int


def run_experiment(weights: dict[str, int], costs: dict[str, Iterable[int]],
                   rounds: int, max_tasks_per_visit: int) -> dict:
    if rounds <= 0 or max_tasks_per_visit <= 0:
        raise ValueError("rounds and max_tasks_per_visit must be positive")
    if set(weights) != set(costs) or not weights:
        raise ValueError("weights and cost queues must have identical non-empty keys")
    queues = {}
    for project, values in costs.items():
        values = list(values)
        if any(not isinstance(v, int) or v <= 0 for v in values):
            raise ValueError("all service costs must be positive integers")
        queues[project] = deque(WorkItem(v) for v in values)
    if any(not isinstance(w, int) or w <= 0 for w in weights.values()):
        raise ValueError("all DRR quanta must be positive integers")

    deficit = {p: 0 for p in weights}
    service = {p: 0 for p in weights}
    tasks_done = {p: 0 for p in weights}
    no_service_streak = {p: 0 for p in weights}
    max_no_service_streak = {p: 0 for p in weights}
    waiting_rounds = {p: 0 for p in weights}

    for _round in range(rounds):
        for project in weights:
            if not queues[project]:
                deficit[project] = 0
                no_service_streak[project] = 0
                continue
            deficit[project] += weights[project]
            served = 0
            while (queues[project] and served < max_tasks_per_visit
                   and queues[project][0].cost <= deficit[project]):
                item = queues[project].popleft()
                deficit[project] -= item.cost
                service[project] += item.cost
                tasks_done[project] += 1
                served += 1
            if served:
                no_service_streak[project] = 0
            else:
                no_service_streak[project] += 1
                max_no_service_streak[project] = max(
                    max_no_service_streak[project], no_service_streak[project])
            if queues[project]:
                waiting_rounds[project] += 1

    total = sum(service.values())
    shares = {p: service[p] / total if total else 0.0 for p in weights}
    return {
        "service_units": service,
        "task_counts": tasks_done,
        "service_shares": shares,
        "max_no_service_streak_rounds": max_no_service_streak,
        "waiting_project_rounds": waiting_rounds,
        "remaining_tasks": {p: len(q) for p, q in queues.items()},
        "remaining_deficit": deficit,
        "max_tasks_per_visit": max_tasks_per_visit,
        "rounds": rounds,
    }


def equal_cost_backlog(weights: dict[str, int], tasks_per_project: int,
                       task_cost: int = 1) -> dict[str, list[int]]:
    if tasks_per_project <= 0 or task_cost <= 0:
        raise ValueError("task count and task cost must be positive")
    return {p: [task_cost] * tasks_per_project for p in weights}
