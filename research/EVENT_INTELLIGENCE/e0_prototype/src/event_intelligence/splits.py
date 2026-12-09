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

    groups: list[list[Event]] = []
    for event in ordered:
        stamp = _timestamp(event)
        if not groups or _timestamp(groups[-1][0]) != stamp:
            groups.append([event])
        else:
            groups[-1].append(event)
    if len(groups) < 3:
        raise ValueError("at least three distinct event timestamps are required")

    cumulative = [0]
    for group in groups:
        cumulative.append(cumulative[-1] + len(group))

    train_target = len(ordered) * train_fraction
    validation_target = len(ordered) * (train_fraction + validation_fraction)
    train_boundary = min(
        range(1, len(groups) - 1),
        key=lambda index: abs(cumulative[index] - train_target),
    )
    validation_boundary = min(
        range(train_boundary + 1, len(groups)),
        key=lambda index: abs(cumulative[index] - validation_target),
    )

    train = [event for group in groups[:train_boundary] for event in group]
    validation = [
        event for group in groups[train_boundary:validation_boundary] for event in group
    ]
    test = [event for group in groups[validation_boundary:] for event in group]
    return train, validation, test
