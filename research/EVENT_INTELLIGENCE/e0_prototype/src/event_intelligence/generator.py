"""Deterministic synthetic event scenarios with evaluator-only ground truth."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
from typing import Any

from .schema import Event, validate_event

_EPOCH = datetime(2026, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True, slots=True)
class ScenarioBundle:
    events: tuple[Event, ...]
    metadata: dict[str, Any]
    ground_truth: dict[str, Any]


def _poisson_times(rate: float, horizon: float, rng: random.Random) -> list[float]:
    if rate <= 0:
        return []
    values: list[float] = []
    current = 0.0
    while True:
        current += rng.expovariate(rate)
        if current >= horizon:
            return values
        values.append(current)


def _iso(seconds: float) -> str:
    return (_EPOCH + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def generate_scenario(
    name: str,
    seed: int,
    horizon: float = 3600.0,
    base_rate: float = 0.025,
    missing_fraction: float = 0.0,
    duplicate_fraction: float = 0.0,
    regime_change_fraction: float = 0.5,
) -> ScenarioBundle:
    """Generate an event stream with controlled observation faults.

    Discovery receives only observed events and public metadata. The hidden
    causal graph and latent drivers remain in ground_truth for evaluation.
    """
    allowed = {
        "negative_control",
        "delayed_direct_effect",
        "latent_common_cause",
        "regime_shift",
    }
    if name not in allowed:
        raise ValueError(f"unknown scenario: {name}")
    if horizon <= 0 or base_rate <= 0:
        raise ValueError("horizon and base_rate must be positive")
    for field_name, fraction in (
        ("missing_fraction", missing_fraction),
        ("duplicate_fraction", duplicate_fraction),
        ("regime_change_fraction", regime_change_fraction),
    ):
        if not 0.0 <= fraction < 1.0:
            raise ValueError(f"{field_name} must be in [0, 1)")

    rng = random.Random(seed)
    raw: list[tuple[float, str, dict[str, Any]]] = []
    truth: dict[str, Any] = {"scenario": name, "edges": [], "latent_variables": []}
    regime_change_at = horizon * regime_change_fraction

    if name == "negative_control":
        raw.extend(
            (t, "source.x", {"generator": "independent"})
            for t in _poisson_times(base_rate, horizon, rng)
        )
        raw.extend(
            (t, "target.y", {"generator": "independent"})
            for t in _poisson_times(base_rate, horizon, rng)
        )
    elif name in {"delayed_direct_effect", "regime_shift"}:
        edge: dict[str, Any] = {
            "source": "source.x",
            "target": "target.y",
            "lag_seconds": [11.0, 13.0],
        }
        if name == "regime_shift":
            edge["active_from_seconds"] = regime_change_at
            edge["active_until_seconds"] = horizon
        truth["edges"] = [edge]
        for t in _poisson_times(base_rate, horizon, rng):
            raw.append((t, "source.x", {"generator": "source"}))
            effect_is_active = name == "delayed_direct_effect" or t >= regime_change_at
            if effect_is_active:
                target_time = t + 12.0 + rng.uniform(-1.0, 1.0)
                if target_time < horizon:
                    raw.append((target_time, "target.y", {"generator": "direct_effect"}))
        raw.extend(
            (t, "target.y", {"generator": "background"})
            for t in _poisson_times(base_rate * 0.15, horizon, rng)
        )
    else:
        for t in _poisson_times(base_rate * 0.55, horizon, rng):
            source_time = t + 2.0 + rng.uniform(-0.4, 0.4)
            target_time = t + 18.0 + rng.uniform(-0.8, 0.8)
            if source_time < horizon:
                raw.append((source_time, "source.x", {"generator": "observed_source"}))
            if target_time < horizon:
                raw.append((target_time, "target.y", {"generator": "observed_target"}))
        raw.extend(
            (t, "source.x", {"generator": "background"})
            for t in _poisson_times(base_rate * 0.1, horizon, rng)
        )
        raw.extend(
            (t, "target.y", {"generator": "background"})
            for t in _poisson_times(base_rate * 0.1, horizon, rng)
        )
        truth["latent_variables"] = [
            {"name": "hidden_common_driver", "causes": ["source.x", "target.y"]}
        ]

    raw.sort(key=lambda item: (item[0], item[1], json.dumps(item[2], sort_keys=True)))
    generated_events: list[Event] = []
    for index, (event_time, event_type, attributes) in enumerate(raw):
        event = Event(
            event_id=f"{name}-{seed:08d}-{index:08d}",
            event_time=_iso(event_time),
            ingest_time=_iso(event_time + rng.uniform(0.0, 3.0)),
            entity_id=event_type.split(".")[0],
            event_type=event_type,
            source="synthetic-e0",
            attributes=attributes,
        )
        validate_event(event)
        generated_events.append(event)

    observed_events = [
        event for event in generated_events if rng.random() >= missing_fraction
    ]
    missing_count = len(generated_events) - len(observed_events)

    duplicates: list[Event] = []
    for index, event in enumerate(observed_events):
        if rng.random() < duplicate_fraction:
            original_ingest = datetime.fromisoformat(
                event.ingest_time.replace("Z", "+00:00")
            )
            delay = (original_ingest - _EPOCH).total_seconds() + 5.0 + rng.uniform(0.0, 10.0)
            duplicates.append(
                Event(
                    event_id=f"{event.event_id}-dup-{index:08d}",
                    event_time=event.event_time,
                    ingest_time=_iso(delay),
                    entity_id=event.entity_id,
                    event_type=event.event_type,
                    source=event.source,
                    attributes=event.attributes,
                    confidence=event.confidence,
                    schema_version=event.schema_version,
                )
            )
    observed_events.extend(duplicates)
    observed_events.sort(key=lambda event: (event.event_time, event.event_id))
    for event in observed_events:
        validate_event(event)

    metadata = {
        "scenario": name,
        "seed": seed,
        "horizon_seconds": horizon,
        "base_rate": base_rate,
        "generated_event_count": len(generated_events),
        "event_count": len(observed_events),
        "missing_event_count": missing_count,
        "duplicate_event_count": len(duplicates),
        "missing_fraction": missing_fraction,
        "duplicate_fraction": duplicate_fraction,
        "time_origin": _iso(0.0),
        "ground_truth_separated": True,
    }
    if name == "regime_shift":
        metadata["regime_change_at_seconds"] = regime_change_at

    return ScenarioBundle(tuple(observed_events), metadata, truth)


def write_scenario(bundle: ScenarioBundle, output_dir: str | Path) -> dict[str, str]:
    """Write observed input and evaluator-only truth to separate directories."""
    root = Path(output_dir)
    input_dir = root / "input"
    evaluator_dir = root / "evaluator_only"
    input_dir.mkdir(parents=True, exist_ok=True)
    evaluator_dir.mkdir(parents=True, exist_ok=True)

    events_path = input_dir / "events.jsonl"
    with events_path.open("w", encoding="utf-8", newline="\\n") as handle:
        for event in bundle.events:
            handle.write(json.dumps(event.to_dict(), sort_keys=True, ensure_ascii=False) + "\\n")
    metadata_path = input_dir / "metadata.json"
    metadata_path.write_text(
        json.dumps(bundle.metadata, indent=2, sort_keys=True) + "\\n",
        encoding="utf-8",
    )
    truth_path = evaluator_dir / "ground_truth.json"
    truth_path.write_text(
        json.dumps(bundle.ground_truth, indent=2, sort_keys=True) + "\\n",
        encoding="utf-8",
    )
    return {
        "events": str(events_path),
        "metadata": str(metadata_path),
        "ground_truth": str(truth_path),
    }
