"""Chronological splitting by event time; never shuffle or split tied timestamps."""
from __future__ import annotations

from datetime import datetime
from typing import Sequence

from .schema import Event


def _timestamp(event: Event) -> datetime:
    return datetime.fromisoformat(event.event_time.replace("Z", "+00:00"))


def temporal_split(
    events: Sequence[Event],
    train_fraction: float = 0.6,
    validation_fraction: float = 0.2,
) -> tuple[list[Event], list[Event], list[Event]]:
    if not 0.0 < train_fraction < 1.0:
        raise ValueError("train_fraction must be between 0 and 1")
    if not 0.0 < validation_fraction < 1.0:
        raise ValueError("validation_fraction must be between 0 and 1")
    if train_fraction + validation_fraction >= 1.0:
        raise ValueError("train and validation fractions must sum to less than 1")
    ordered = sorted(events, key=_timestamp)
    if len(ordered) < 3:
        raise ValueError("at least three events are required for temporal splitting")

    # Keep every identical event_time in one partition to prevent timestamp leakage.
    groups: list[list[Event]] = []
    for event in ordered:
        stamp = _timestamp(event)
        if not groups or _timestamp(groups[-1][0]) != stamp:
            groups.append([event])
        else:
            groups[-1].append(event)
    if len(groups) < 3:
        raise ValueError("at least three distinct event timestamps are required")

    total = len(ordered)
    train_target = total * train_fraction
    validation_target = total * (train_fraction + validation_fraction)
    train: list[Event] = []
    validation: list[Event] = []
    test: list[Event] = []
    cumulative = 0
    for group in groups:
        if cumulative < train_target and len(train) == 0 or (
            cumulative < train_target and len(train) + len(group) <= train_target
        ):
            train.extend(group)
        elif cumulative < validation_target and len(validation) == 0 or (
            cumulative < validation_target and len(train) + len(validation) + len(group) <= validation_target
        ):
            validation.extend(group)
        else:
            test.extend(group)
        cumulative += len(group)

    # Very large tied groups can overshoot a target. Require all partitions nonempty.
    if not train or not validation or not test:
        raise ValueError("timestamp groups do not permit three non-empty chronological partitions")
    return train, validation, test
