from __future__ import annotations

import json
from pathlib import Path

import pytest

from event_intelligence import Event, generate_scenario, temporal_split, validate_event, write_scenario


def test_scenario_generation_is_reproducible() -> None:
    first = generate_scenario("delayed_direct_effect", seed=41)
    second = generate_scenario("delayed_direct_effect", seed=41)
    assert [event.to_dict() for event in first.events] == [event.to_dict() for event in second.events]
    assert first.metadata == second.metadata
    assert first.ground_truth == second.ground_truth


def test_three_scenarios_keep_truth_out_of_metadata() -> None:
    for name in ("negative_control", "delayed_direct_effect", "latent_common_cause"):
        bundle = generate_scenario(name, seed=7)
        assert bundle.metadata["ground_truth_separated"] is True
        assert "edges" not in bundle.metadata
        assert "latent_variables" not in bundle.metadata


def test_write_scenario_separates_input_and_truth(tmp_path) -> None:
    bundle = generate_scenario("latent_common_cause", seed=12)
    paths = write_scenario(bundle, tmp_path)
    assert "input" in Path(paths["events"]).parts
    assert "evaluator_only" in Path(paths["ground_truth"]).parts
    with open(paths["events"], encoding="utf-8") as handle:
        event_text = handle.read()
    assert "hidden_common_driver" not in event_text
    with open(paths["ground_truth"], encoding="utf-8") as handle:
        truth = json.load(handle)
    assert truth["latent_variables"][0]["name"] == "hidden_common_driver"


def test_temporal_split_is_ordered_and_disjoint() -> None:
    events = generate_scenario("delayed_direct_effect", seed=22).events
    train, validation, test = temporal_split(events)
    assert train and validation and test
    stamps = [[event.event_time for event in part] for part in (train, validation, test)]
    assert max(stamps[0]) <= min(stamps[1])
    assert max(stamps[1]) <= min(stamps[2])


def test_schema_rejects_timezone_naive_timestamp() -> None:
    event = Event("e1", "2026-01-01T00:00:00", "2026-01-01T00:00:01Z",
                  "system", "test.event", "test", {})
    with pytest.raises(ValueError):
        validate_event(event)


def test_schema_rejects_invalid_confidence() -> None:
    event = Event("e2", "2026-01-01T00:00:00Z", "2026-01-01T00:00:01Z",
                  "system", "test.event", "test", {}, confidence=1.5)
    with pytest.raises(ValueError):
        validate_event(event)

def test_negative_control_has_no_causal_ground_truth() -> None:
    bundle = generate_scenario("negative_control", seed=19)
    assert bundle.ground_truth["edges"] == []
    assert bundle.ground_truth["latent_variables"] == []


def test_delayed_effect_has_one_graph_level_edge() -> None:
    bundle = generate_scenario("delayed_direct_effect", seed=19)
    assert bundle.ground_truth["edges"] == [
        {"source": "source.x", "target": "target.y", "lag_seconds": [11.0, 13.0]}
    ]


def test_ingest_time_is_distinct_from_event_time() -> None:
    bundle = generate_scenario("negative_control", seed=5)
    assert any(event.event_time != event.ingest_time for event in bundle.events)
    ingest_times = [event.ingest_time for event in bundle.events]
    assert any(left > right for left, right in zip(ingest_times, ingest_times[1:]))
