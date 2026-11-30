"""Chronological splitting by event time; never shuffle."""
from __future__ import annotations

from datetime import datetime
from typing import Sequence

from .schema import Event


def _timestamp(event: Event) -> datetime:
    return datetime.fromisoformat(event.event_time.replace("Z", "+00:00"))


def temporal_split(events: Sequence[Event], train_fraction: float = 0.6,
                  validation_fraction: float = 0.2) -> tuple[list[Event], list[Event], list[Event]]:
    if not 0.0 < train_fraction < 1.0:
        raise ValueError("train_fraction must be between 0 and 1")
    if not 0.0 < validation_fraction < 1.0:
        raise ValueError("validation_fraction must be between 0 and 1")
    if train_fraction + validation_fraction >= 1.0:
        raise ValueError("train and validation fractions must sum to less than 1")
    ordered = sorted(events, key=_timestamp)
    if len(ordered) < 3:
        raise ValueError("at least three events are required for temporal splitting")
    train_end = max(1, min(int(len(ordered) * train_fraction), len(ordered) - 2))
    validation_end = max(train_end + 1, min(int(len(ordered) * (train_fraction + validation_fraction)), len(ordered) - 1))
    return ordered[:train_end], ordered[train_end:validation_end], ordered[validation_end:]
