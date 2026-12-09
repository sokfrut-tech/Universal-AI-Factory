"""Independent reference scorer for E0 evaluator-only event labels.

This module deliberately does not import the production E0 event-level scorer.
It recomputes TEST target-event predictions and confusion metrics from the
sidecar label contract, TRAIN-discovered hypotheses, and observed event stream.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Sequence


def _seconds(event: Any) -> float:
    timestamp = datetime.fromisoformat(event.event_time.replace("Z", "+00:00"))
    return timestamp.timestamp()


def score_event_level_test_independently(
    bundle: Any,
    hypotheses: Sequence[dict[str, Any]],
    history_events: Sequence[Any],
    test_events: Sequence[Any],
) -> dict[str, Any]:
    """Independently recompute target-event TEST predictions and metrics."""
    contract = bundle.ground_truth.get("event_label_contract")
    if not isinstance(contract, dict) or contract.get("schema_version") != "1.0.0":
        raise ValueError("missing or unsupported event label contract")
    target_types = contract.get("target_event_types")
    labels = contract.get("labels")
    if contract.get("label_unit") != "target_event" or not isinstance(target_types, list):
        raise ValueError("invalid event label contract")
    if not isinstance(labels, list):
        raise ValueError("event labels must be an array")

    known_ids = {event.event_id for event in bundle.events}
    truth_by_id: dict[str, bool] = {}
    for item in labels:
        if not isinstance(item, dict):
            raise ValueError("event label must be an object")
        event_id = item.get("event_id")
        if not isinstance(event_id, str) or event_id not in known_ids:
            raise ValueError("event label references an unknown event")
        if event_id in truth_by_id:
            raise ValueError("duplicate event label")
        if item.get("target_type") not in target_types:
            raise ValueError("event label has undeclared target type")
        if not isinstance(item.get("is_positive"), bool):
            raise ValueError("event label outcome must be boolean")
        truth_by_id[event_id] = item["is_positive"]

    target_ids = {
        event.event_id for event in bundle.events if event.event_type in target_types
    }
    if set(truth_by_id) != target_ids:
        raise ValueError("event labels must cover all and only target events")

    source_times: dict[str, list[float]] = {}
    for event in history_events:
        source_times.setdefault(event.event_type, []).append(_seconds(event))
    for values in source_times.values():
        values.sort()

    y_true: list[int] = []
    y_pred: list[int] = []
    for target in test_events:
        if target.event_type not in target_types:
            continue
        target_time = _seconds(target)
        predicted = False
        for hypothesis in hypotheses:
            if hypothesis.get("target_type") != target.event_type:
                continue
            bounds = hypothesis.get("lag_bin")
            if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
                raise ValueError("hypothesis has invalid lag_bin")
            lower, upper = float(bounds[0]), float(bounds[1])
            if lower >= upper:
                raise ValueError("hypothesis lag_bin must be increasing")
            if any(
                lower < target_time - source_time <= upper
                for source_time in source_times.get(str(hypothesis.get("source_type")), ())
            ):
                predicted = True
                break
        y_true.append(int(truth_by_id[target.event_id]))
        y_pred.append(int(predicted))

    tp = sum(t == 1 and p == 1 for t, p in zip(y_true, y_pred))
    fp = sum(t == 0 and p == 1 for t, p in zip(y_true, y_pred))
    fn = sum(t == 1 and p == 0 for t, p in zip(y_true, y_pred))
    tn = sum(t == 0 and p == 0 for t, p in zip(y_true, y_pred))
    positive_support = tp + fn
    predicted_positive_support = tp + fp
    precision = tp / predicted_positive_support if predicted_positive_support else (0.0 if positive_support else None)
    recall = tp / positive_support if positive_support else None
    if positive_support:
        p_value = precision if precision is not None else 0.0
        r_value = recall if recall is not None else 0.0
        f1 = 2.0 * p_value * r_value / (p_value + r_value) if p_value + r_value else 0.0
    else:
        f1 = None
    specificity = tn / (tn + fp) if tn + fp else 1.0
    accuracy = (tp + tn) / len(y_true) if y_true else 0.0
    return {
        "test_target_events": len(y_true),
        "positive_support": positive_support,
        "negative_support": len(y_true) - positive_support,
        "predicted_positive_support": predicted_positive_support,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "specificity": specificity,
        "accuracy": accuracy,
    }
