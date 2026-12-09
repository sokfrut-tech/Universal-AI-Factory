"""Repeatable, synthetic-only held-out benchmark runner for Event Intelligence E0."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
from typing import Any, Sequence

_E0_SRC = Path(__file__).resolve().parents[1] / "research" / "EVENT_INTELLIGENCE" / "e0_prototype" / "src"
if str(_E0_SRC) not in sys.path:
    sys.path.insert(0, str(_E0_SRC))

from event_intelligence import run_e0_benchmark

_LABELS = (
    "negative_control",
    "delayed_direct_effect",
    "delayed_direct_effect_faulty",
    "latent_common_cause",
    "regime_shift",
)
_METRIC_FIELDS = (
    "precision", "recall", "f1", "brier_skill_score",
    "false_alerts_per_1k_events", "mean_lead_time_seconds",
    "false_discoveries", "causal_overclaim_count",
)


def parse_seed_list(raw: str) -> tuple[int, ...]:
    try:
        seeds = tuple(int(part.strip()) for part in raw.split(",") if part.strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError("seeds must be comma-separated integers") from exc
    if not seeds:
        raise argparse.ArgumentTypeError("at least one seed is required")
    if len(set(seeds)) != len(seeds):
        raise argparse.ArgumentTypeError("seeds must be unique")
    return seeds


def _describe(values: Sequence[float | int | None]) -> dict[str, Any]:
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


def _commit_sha() -> str | None:
    candidate = os.environ.get("GITHUB_SHA", "").strip()
    if re.fullmatch(r"[0-9a-fA-F]{40}", candidate):
        return candidate.lower()
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True,
            check=False, timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = proc.stdout.strip()
    return value.lower() if proc.returncode == 0 and re.fullmatch(r"[0-9a-fA-F]{40}", value) else None


def build_report(seeds: Sequence[int], commit_sha: str | None = None) -> dict[str, Any]:
    seed_values = tuple(int(seed) for seed in seeds)
    if not seed_values or len(set(seed_values)) != len(seed_values):
        raise ValueError("seeds must be non-empty and unique")

    benchmark = run_e0_benchmark(seeds=seed_values)
    runs = benchmark["runs"]
    by_label: dict[str, list[dict[str, Any]]] = {label: [] for label in _LABELS}
    for row in runs:
        label = row.get("benchmark_label")
        if label not in by_label:
            raise ValueError(f"unexpected E0 benchmark label: {label!r}")
        by_label[label].append(row)

    scenario_results: dict[str, Any] = {}
    for label, rows in by_label.items():
        metrics = {
            field: _describe([row.get(field) for row in rows])
            for field in _METRIC_FIELDS
        }
        if label == "regime_shift":
            detected = [
                row.get("regime_shift", {}).get("change_point_seconds")
                for row in rows if row.get("regime_shift", {}).get("detected")
            ]
            errors = [abs(float(value) - 1800.0) for value in detected if value is not None]
            metrics["regime_shift_detection_rate"] = _describe([
                1.0 if row.get("regime_shift", {}).get("detected") else 0.0
                for row in rows
            ])
            metrics["regime_shift_localization_error_seconds"] = _describe(errors)
        scenario_results[label] = {"run_count": len(rows), "metrics": metrics}

    return {
        "schema_version": "1.0.0",
        "benchmark_id": "EVENT-INTELLIGENCE-E0-HELDOUT",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "commit_sha": commit_sha,
        "dataset_scope": "deterministic_synthetic_only",
        "seeds": list(seed_values),
        "total_runs": len(runs),
        "metric_semantics": {
            "precision_recall_f1": (
                "Graph-discovery metrics: hypotheses discovered from TRAIN events are "
                "matched against scenario-level evaluator ground truth. These are not "
                "metrics computed from TEST-window labels."
            ),
            "brier_skill_score": (
                "Forecast calibration on the chronological TEST partition; forecast "
                "probabilities are calibrated using TRAIN plus VALIDATION."
            ),
            "false_alerts_per_1k_events": "False alerts counted on the chronological TEST partition.",
            "mean_lead_time_seconds": "Lead time measured on the chronological TEST partition.",
            "false_discoveries": "Discovered graph hypotheses unmatched to scenario-level evaluator ground truth.",
            "causal_overclaim_count": "Count of discovered hypotheses violating the predictive-association-only claim contract.",
            "regime_shift_detection_rate": "Full-series regime-shift diagnostic; not a held-out-only metric.",
        },
        "scenario_results": scenario_results,
        "legacy_summary": benchmark["summary"],
        "runs": runs,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=parse_seed_list, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    report = build_report(args.seeds, commit_sha=_commit_sha())
    encoded = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded, encoding="utf-8")
    print(json.dumps({
        "benchmark_id": report["benchmark_id"],
        "commit_sha": report["commit_sha"],
        "dataset_scope": report["dataset_scope"],
        "seeds": report["seeds"],
        "total_runs": report["total_runs"],
        "scenario_results": report["scenario_results"],
        "metric_semantics": report["metric_semantics"],
        "output": str(args.output) if args.output else None,
    }, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
