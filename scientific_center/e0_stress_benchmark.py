"""Parameter-held-out stress benchmark for Event Intelligence E0.

All generated data are synthetic. Profiles deliberately vary generator
parameters beyond the standard 30-seed benchmark; this is not an independent
real-world dataset or an independent scenario-family evaluation.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import random
import statistics
import sys
from pathlib import Path
from typing import Any, Sequence

_E0_SRC = Path(__file__).resolve().parents[1] / "research" / "EVENT_INTELLIGENCE" / "e0_prototype" / "src"
if str(_E0_SRC) not in sys.path:
    sys.path.insert(0, str(_E0_SRC))

from event_intelligence import evaluate_scenario_holdout, generate_scenario
from event_intelligence.generator import ScenarioBundle, _iso
from event_intelligence.schema import Event, validate_event

PROFILES: tuple[dict[str, Any], ...] = (
    {"profile": "negative_control_dense", "scenario": "negative_control", "base_rate": 0.05},
    {"profile": "delayed_sparse", "scenario": "delayed_direct_effect", "base_rate": 0.0125},
    {"profile": "delayed_dense", "scenario": "delayed_direct_effect", "base_rate": 0.05},
    {"profile": "delayed_missing_duplicate", "scenario": "delayed_direct_effect", "base_rate": 0.03, "missing_fraction": 0.30, "duplicate_fraction": 0.40},
    {"profile": "delayed_severe_missing", "scenario": "delayed_direct_effect", "base_rate": 0.03, "missing_fraction": 0.45, "duplicate_fraction": 0.10},
    {"profile": "latent_common_cause_dense", "scenario": "latent_common_cause", "base_rate": 0.05},
    {"profile": "regime_shift_early", "scenario": "regime_shift", "base_rate": 0.03, "regime_change_fraction": 0.30},
    {"profile": "regime_shift_late", "scenario": "regime_shift", "base_rate": 0.03, "regime_change_fraction": 0.70},
)

METRICS = (
    "precision", "recall", "f1", "false_discoveries",
    "brier_skill_score", "false_alerts_per_1k_events",
    "mean_lead_time_seconds", "causal_overclaim_count",
)


def _summary(values: Sequence[float | int | None]) -> dict[str, Any]:
    clean = [float(value) for value in values if value is not None]
    if not clean:
        return {"n": 0, "mean": None, "median": None, "population_stdev": None, "min": None, "max": None}
    return {
        "n": len(clean),
        "mean": statistics.fmean(clean),
        "median": statistics.median(clean),
        "population_stdev": statistics.pstdev(clean),
        "min": min(clean),
        "max": max(clean),
    }


def parse_seeds(raw: str) -> tuple[int, ...]:
    try:
        seeds = tuple(int(item.strip()) for item in raw.split(",") if item.strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError("seeds must be comma-separated integers") from exc
    if not seeds or len(set(seeds)) != len(seeds):
        raise argparse.ArgumentTypeError("seeds must be non-empty and unique")
    return seeds


def build_stress_report(seeds: Sequence[int]) -> dict[str, Any]:
    seed_values = tuple(int(seed) for seed in seeds)
    if not seed_values or len(set(seed_values)) != len(seed_values):
        raise ValueError("seeds must be non-empty and unique")

    grouped: dict[str, list[dict[str, Any]]] = {p["profile"]: [] for p in PROFILES}
    for seed in seed_values:
        for profile in PROFILES:
            config = {k: v for k, v in profile.items() if k != "profile"}
            scenario = config.pop("scenario")
            bundle = generate_scenario(scenario, seed=seed, **config)
            metrics = evaluate_scenario_holdout(bundle)
            row = {
                "seed": seed,
                "profile": profile["profile"],
                "scenario": scenario,
                "parameters": config,
                "total_events": metrics.total_events,
                "duplicates_removed": metrics.duplicates_removed,
                "train_events": metrics.train_events,
                "validation_events": metrics.validation_events,
                "test_events": metrics.test_events,
                "train_graph": {
                    "precision": metrics.precision,
                    "recall": metrics.recall,
                    "f1": metrics.f1,
                    "false_discoveries": metrics.false_discoveries,
                },
                "test_window": {
                    "brier_skill_score": metrics.brier_skill_score,
                    "false_alerts_per_1k_events": metrics.false_alerts_per_1k_events,
                    "mean_lead_time_seconds": metrics.mean_lead_time_seconds,
                },
                "causal_overclaim_count": metrics.causal_overclaim_count,
                "regime_shift": metrics.regime_shift,
            }
            grouped[profile["profile"]].append(row)

    summaries: dict[str, Any] = {}
    all_runs: list[dict[str, Any]] = []
    for profile_name, rows in grouped.items():
        all_runs.extend(rows)
        summaries[profile_name] = {
            "run_count": len(rows),
            "parameters": rows[0]["parameters"],
            "train_graph_metrics": {
                metric: _summary([row["train_graph"].get(metric) for row in rows])
                for metric in ("precision", "recall", "f1", "false_discoveries")
            },
            "test_window_metrics": {
                metric: _summary([row["test_window"].get(metric) for row in rows])
                for metric in ("brier_skill_score", "false_alerts_per_1k_events", "mean_lead_time_seconds")
            },
            "causal_overclaim_count": _summary([row["causal_overclaim_count"] for row in rows]),
        }
        if rows[0]["scenario"] == "regime_shift":
            errors = [
                abs(float(row["regime_shift"]["change_point_seconds"]) - 3600.0 * float(row["parameters"]["regime_change_fraction"]))
                for row in rows
                if row["regime_shift"] and row["regime_shift"].get("detected") and row["regime_shift"].get("change_point_seconds") is not None
            ]
            summaries[profile_name]["regime_shift"] = {
                "detection_rate": _summary([
                    1.0 if row["regime_shift"] and row["regime_shift"].get("detected") else 0.0
                    for row in rows
                ]),
                "localization_error_seconds": _summary(errors),
            }

    return {
        "schema_version": "1.0.0",
        "benchmark_id": "EVENT-INTELLIGENCE-E0-PARAMETER-HELDOUT-STRESS",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "dataset_scope": "deterministic_synthetic_parameter_holdout_only",
        "seed_policy": "Use seeds disjoint from the standard 1001-1030 benchmark set.",
        "seeds": list(seed_values),
        "profile_count": len(PROFILES),
        "total_runs": len(all_runs),
        "metric_semantics": {
            "train_graph_metrics": "Hypotheses discovered on TRAIN are matched to scenario-level evaluator truth; not TEST-window precision/recall/F1. When scenario truth has no positive edges, positive-class precision/recall/F1 are null; inspect false_discoveries instead.",
            "test_window_metrics": "Brier skill, false alerts and lead time are computed only on chronological TEST events; calibration uses TRAIN plus VALIDATION.",
            "regime_shift": "Change-point diagnostic uses the full series and is not a held-out-only metric.",
            "generalization_boundary": "This is parameter-held-out evaluation within existing synthetic scenario families, not independent scenario-family or real-world validation.",
        },
        "profile_results": summaries,
        "runs": all_runs,
    }




def _iso_to_seconds(value: str) -> float:
    from datetime import datetime
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()

def generate_clustered_family_scenario(
    seed: int, *, linked: bool, latent_common_cause: bool = False
) -> ScenarioBundle:
    """Independent renewal/cluster-process family, not produced by E0's Poisson generator.

    Parent episodes are sampled as a jittered renewal process. Each episode emits
    a small burst of source events; linked cases emit delayed target bursts, while
    negative controls use an independent target-episode process.
    """
    if seed < 0:
        raise ValueError("seed must be non-negative")
    if linked and latent_common_cause:
        raise ValueError("scenario cannot be both direct-linked and latent-confounded")
    rng = random.Random(seed)
    horizon = 3600.0
    episode_count = 42
    source_parents = sorted(
        (horizon * (index + 0.5 + rng.uniform(-0.25, 0.25)) / episode_count)
        for index in range(episode_count)
    )
    target_parents = source_parents if (linked or latent_common_cause) else sorted(
        rng.uniform(0.0, horizon - 30.0) for _ in range(episode_count)
    )
    raw: list[tuple[float, str, dict[str, Any]]] = []
    for episode, parent in enumerate(source_parents):
        for member in range(2):
            t = parent + rng.uniform(-1.5, 1.5)
            if 0.0 <= t < horizon:
                raw.append((t, "source.x", {"process": "renewal_cluster", "episode": episode, "member": member}))
    for episode, parent in enumerate(target_parents):
        for member in range(2):
            delay = 12.0 + rng.uniform(-0.8, 0.8) if (linked or latent_common_cause) else rng.uniform(0.0, 3.0)
            t = parent + delay + rng.uniform(-1.0, 1.0)
            if 0.0 <= t < horizon:
                raw.append((t, "target.y", {"process": "renewal_cluster", "episode": episode, "member": member}))
    # Background events are independent uniform arrivals, deliberately unlike
    # the Poisson inter-arrival generator used by the original E0 scenarios.
    for index in range(16):
        raw.append((rng.uniform(0.0, horizon), "source.x", {"process": "uniform_background", "index": index}))
        raw.append((rng.uniform(0.0, horizon), "target.y", {"process": "uniform_background", "index": index}))
    raw.sort(key=lambda item: (item[0], item[1], json.dumps(item[2], sort_keys=True)))
    events: list[Event] = []
    episode_by_event_id: dict[str, int] = {}
    cluster_by_event_id: dict[str, bool] = {}
    for index, (seconds, event_type, attributes) in enumerate(raw):
        event_id = f"cluster-family-{seed:08d}-{index:08d}"
        event = Event(
            event_id=event_id,
            event_time=_iso(seconds),
            ingest_time=_iso(seconds + rng.uniform(0.0, 2.0)),
            entity_id=event_type.split(".")[0],
            event_type=event_type,
            source="synthetic-e0-independent-cluster-family",
            # No episode, member, or generator-process metadata is exposed to
            # the observed stream. All attribution stays in the truth sidecar.
            attributes={},
        )
        validate_event(event)
        events.append(event)
        if attributes.get("process") == "renewal_cluster" and isinstance(attributes.get("episode"), int):
            episode_by_event_id[event_id] = int(attributes["episode"])
            cluster_by_event_id[event_id] = True
        else:
            cluster_by_event_id[event_id] = False

    source_events_by_episode: dict[int, list[Event]] = {}
    for event in events:
        episode = episode_by_event_id.get(event.event_id)
        if event.event_type == "source.x" and episode is not None:
            source_events_by_episode.setdefault(episode, []).append(event)

    event_labels: list[dict[str, Any]] = []
    for event in events:
        if event.event_type != "target.y":
            continue
        episode_value = episode_by_event_id.get(event.event_id)
        is_positive = False
        cause_event_id = None
        if linked and cluster_by_event_id.get(event.event_id, False) and episode_value is not None:
            candidates = source_events_by_episode.get(episode_value, [])
            target_seconds = _iso_to_seconds(event.event_time)
            valid_causes = [
                source_event for source_event in candidates
                if 10.0 < target_seconds - _iso_to_seconds(source_event.event_time) <= 14.0
            ]
            if valid_causes:
                cause = max(valid_causes, key=lambda source_event: source_event.event_time)
                is_positive = True
                cause_event_id = cause.event_id
        label = {
            "event_id": event.event_id,
            "target_type": event.event_type,
            "is_positive": is_positive,
        }
        if cause_event_id is not None:
            label["cause_event_id"] = cause_event_id
        event_labels.append(label)

    truth = {
        "scenario": (
            "clustered_direct_effect" if linked else
            "clustered_latent_common_cause" if latent_common_cause else
            "clustered_negative_control"
        ),
        "edges": ([{"source": "source.x", "target": "target.y", "lag_seconds": [10.0, 14.0]}] if linked else []),
        "latent_variables": (
            [{"name": "latent.episode", "causes": ["source.x", "target.y"]}]
            if latent_common_cause else []
        ),
        "event_label_contract": {
            "schema_version": "1.0.0",
            "label_unit": "target_event",
            "target_event_types": ["target.y"],
            "labels": event_labels,
            "provenance": "generator-side evaluator-only direct-effect attribution; never copied into observed Event attributes",
        },
    }
    metadata = {
        "scenario": truth["scenario"],
        "seed": seed,
        "horizon_seconds": horizon,
        "time_origin": _iso(0.0),
        "event_count": len(events),
        "generator_family": "stratified_renewal_episode_clusters_v1",
        "ground_truth_separated": True,
    }
    return ScenarioBundle(tuple(events), metadata, truth)


def build_family_heldout_report(seeds: Sequence[int]) -> dict[str, Any]:
    """Evaluate an independently implemented clustered-event family."""
    seed_values = tuple(int(seed) for seed in seeds)
    if not seed_values or len(set(seed_values)) != len(seed_values):
        raise ValueError("seeds must be non-empty and unique")
    rows: list[dict[str, Any]] = []
    for seed in seed_values:
        for linked, latent_common_cause in ((False, False), (False, True), (True, False)):
            bundle = generate_clustered_family_scenario(
                seed, linked=linked, latent_common_cause=latent_common_cause
            )
            metrics = evaluate_scenario_holdout(bundle)
            rows.append({
                "seed": seed,
                "family": bundle.metadata["generator_family"],
                "scenario": bundle.metadata["scenario"],
                "linked": linked,
                "latent_common_cause": latent_common_cause,
                "event_count": metrics.total_events,
                "train_events": metrics.train_events,
                "validation_events": metrics.validation_events,
                "test_events": metrics.test_events,
                "train_graph": {
                    "precision": metrics.precision,
                    "recall": metrics.recall,
                    "f1": metrics.f1,
                    "false_discoveries": metrics.false_discoveries,
                    "discovered_hypotheses": list(metrics.discovered_hypotheses),
                },
                "test_window": {
                    "brier_skill_score": metrics.brier_skill_score,
                    "false_alerts_per_1k_events": metrics.false_alerts_per_1k_events,
                    "mean_lead_time_seconds": metrics.mean_lead_time_seconds,
                },
                "causal_overclaim_count": metrics.causal_overclaim_count,
                "event_level_test": metrics.event_level_test_metrics,
            })
    negative = [row for row in rows if not row["linked"] and not row["latent_common_cause"]]
    confounded = [row for row in rows if row["latent_common_cause"]]
    positive = [row for row in rows if row["linked"]]
    def event_metric_mean(group: list[dict[str, Any]], key: str) -> float | None:
        values = [
            row["event_level_test"][key]
            for row in group
            if row.get("event_level_test") is not None
            and row["event_level_test"].get(key) is not None
        ]
        return statistics.fmean(values) if values else None
    return {
        "schema_version": "1.0.0",
        "benchmark_id": "EVENT-INTELLIGENCE-E0-INDEPENDENT-CLUSTER-FAMILY-HOLDOUT",
        "dataset_scope": "independent_synthetic_generator_family_holdout",
        "generator_family": "stratified_renewal_episode_clusters_v1",
        "seeds": list(seed_values),
        "total_runs": len(rows),
        "scenario_counts": {
            "independent_negative_control": len(negative),
            "latent_common_cause": len(confounded),
            "direct_linked": len(positive),
        },
        "metric_semantics": {
            "train_graph_metrics": "TRAIN-discovered hypotheses matched against evaluator-only scenario truth; not event-level TEST precision/recall/F1. When scenario truth has no positive edges, positive-class precision/recall/F1 are null; inspect false_discoveries instead.",
            "test_window_metrics": "Trigger forecast metrics evaluated on chronological TEST events; calibration uses TRAIN plus VALIDATION.",
            "event_level_test_metrics": "Per-target-event binary precision/recall/F1 on TEST target events only. Event labels are evaluator-only sidecar records and are never passed to discovery or prediction. Positive-class precision/recall/F1 are null when TEST has no positive labels; inspect positive_support and specificity/accuracy instead.",
            "prediction_rule": "A TEST target event is predicted positive when a TRAIN-discovered source->target hypothesis has an observed prior source event in its (lag_low, lag_high] interval.",
            "independence_boundary": "The data generator is separately implemented and uses stratified renewal episode clusters rather than the original Poisson generator. It remains synthetic and uses the same E0 evaluator/baseline.",
            "latent_common_cause": "Both source and target bursts share a hidden episode parent and similar lag, but scenario truth contains no direct source->target edge. Event-level target labels remain negative; any source->target discovery is a confounding false discovery.",
        },
        "negative_control": {
            "false_discoveries_total": sum(row["train_graph"]["false_discoveries"] for row in negative),
            "causal_overclaims_total": sum(row["causal_overclaim_count"] for row in negative),
            "mean_event_level_test_precision": event_metric_mean(negative, "precision"),
            "mean_event_level_test_recall": event_metric_mean(negative, "recall"),
            "mean_event_level_test_f1": event_metric_mean(negative, "f1"),
        },
        "latent_common_cause": {
            "false_discoveries_total": sum(row["train_graph"]["false_discoveries"] for row in confounded),
            "mean_false_discoveries_per_run": statistics.fmean(row["train_graph"]["false_discoveries"] for row in confounded),
            "mean_test_false_alerts_per_1k": statistics.fmean(row["test_window"]["false_alerts_per_1k_events"] for row in confounded),
            "causal_overclaims_total": sum(row["causal_overclaim_count"] for row in confounded),
            "mean_event_level_test_precision": event_metric_mean(confounded, "precision"),
            "mean_event_level_test_recall": event_metric_mean(confounded, "recall"),
            "mean_event_level_test_f1": event_metric_mean(confounded, "f1"),
        },
        "linked_case": {
            "mean_train_graph_f1": statistics.fmean(row["train_graph"]["f1"] for row in positive),
            "mean_test_brier_skill_score": statistics.fmean(row["test_window"]["brier_skill_score"] for row in positive),
            "causal_overclaims_total": sum(row["causal_overclaim_count"] for row in positive),
            "mean_event_level_test_precision": event_metric_mean(positive, "precision"),
            "mean_event_level_test_recall": event_metric_mean(positive, "recall"),
            "mean_event_level_test_f1": event_metric_mean(positive, "f1"),
        },
        "runs": rows,
    }

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=parse_seeds, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    report = build_stress_report(args.seeds)
    encoded = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded, encoding="utf-8")
    print(json.dumps({
        "benchmark_id": report["benchmark_id"],
        "dataset_scope": report["dataset_scope"],
        "seeds": report["seeds"],
        "total_runs": report["total_runs"],
        "profile_results": report["profile_results"],
        "metric_semantics": report["metric_semantics"],
        "output": str(args.output) if args.output else None,
    }, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
