"""Parameter-held-out stress benchmark for Event Intelligence E0.

All generated data are synthetic. Profiles deliberately vary generator
parameters beyond the standard 30-seed benchmark; this is not an independent
real-world dataset or an independent scenario-family evaluation.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import statistics
import sys
from pathlib import Path
from typing import Any, Sequence

_E0_SRC = Path(__file__).resolve().parents[1] / "research" / "EVENT_INTELLIGENCE" / "e0_prototype" / "src"
if str(_E0_SRC) not in sys.path:
    sys.path.insert(0, str(_E0_SRC))

from event_intelligence import evaluate_scenario_holdout, generate_scenario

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
            "train_graph_metrics": "Hypotheses discovered on TRAIN are matched to scenario-level evaluator truth; not TEST-window precision/recall/F1.",
            "test_window_metrics": "Brier skill, false alerts and lead time are computed only on chronological TEST events; calibration uses TRAIN plus VALIDATION.",
            "regime_shift": "Change-point diagnostic uses the full series and is not a held-out-only metric.",
            "generalization_boundary": "This is parameter-held-out evaluation within existing synthetic scenario families, not independent scenario-family or real-world validation.",
        },
        "profile_results": summaries,
        "runs": all_runs,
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
