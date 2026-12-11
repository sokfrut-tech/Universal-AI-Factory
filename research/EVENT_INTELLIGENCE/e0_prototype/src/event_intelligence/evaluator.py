"""Held-out chronological evaluator and multi-scenario benchmark for Event Intelligence E0."""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import asdict, dataclass
import math
from typing import Any, Sequence

from .baseline import (
    DEFAULT_TIME_ORIGIN,
    AssociationHypothesis,
    RegimeShiftFinding,
    deduplicate_events,
    detect_regime_shift,
    discover_delayed_associations,
    extract_trigger_outcomes,
    event_seconds,
    _index_times_by_type,
)
from .generator import ScenarioBundle, generate_scenario
from .splits import temporal_split


@dataclass(frozen=True, slots=True)
class HoldoutMetrics:
    scenario: str
    seed: int
    total_events: int
    duplicates_removed: int
    train_events: int
    validation_events: int
    test_events: int
    discovered_hypotheses: tuple[dict[str, Any], ...]
    precision: float | None
    recall: float | None
    f1: float | None
    false_discoveries: int
    false_alerts_per_1k_events: float
    mean_lead_time_seconds: float | None
    brier_score_model: float | None
    brier_score_baseline: float | None
    brier_skill_score: float
    causal_overclaim_count: int
    regime_shift: dict[str, Any] | None = None
    event_level_test_metrics: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["discovered_hypotheses"] = list(self.discovered_hypotheses)
        return payload


def _matches_ground_truth_edge(hypothesis: AssociationHypothesis, edge: dict[str, Any]) -> bool:
    if hypothesis.source_type != edge.get("source") or hypothesis.target_type != edge.get("target"):
        return False
    lag_bounds = edge.get("lag_seconds")
    if not isinstance(lag_bounds, (list, tuple)) or len(lag_bounds) != 2:
        return True
    e_lo, e_hi = float(lag_bounds[0]), float(lag_bounds[1])
    h_lo, h_hi = hypothesis.lag_bin
    return max(h_lo, e_lo) <= min(h_hi, e_hi)


def _calibrate_probability(
    hypothesis: AssociationHypothesis,
    validation_events: Sequence[Any],
    origin: str,
) -> float:
    """Calibrate held-out trigger probability using train + validation without touching test."""
    val_outcomes, _ = extract_trigger_outcomes(
        validation_events,
        hypothesis.source_type,
        hypothesis.target_type,
        hypothesis.lag_bin,
        origin=origin,
    )
    k_val = sum(y for _, y in val_outcomes)
    n_val = len(val_outcomes)
    k_total = hypothesis.positive_triggers + k_val
    n_total = hypothesis.eligible_triggers + n_val
    return min(1.0 - 1e-6, max(1e-6, (k_total + 1.0) / (n_total + 2.0)))



def evaluate_event_level_test_predictions(
    bundle: ScenarioBundle,
    hypotheses: Sequence[AssociationHypothesis],
    history_events: Sequence[Any],
    test_events: Sequence[Any],
    *,
    origin: str,
) -> dict[str, Any] | None:
    """Score target-event predictions against evaluator-only labels on TEST only.

    Labels live exclusively in ScenarioBundle.ground_truth. They are never
    passed to discovery, calibration, or prediction. A prediction is positive
    when a TRAIN-discovered hypothesis has at least one observed source event
    in its lag window before the TEST target event.
    """
    contract = bundle.ground_truth.get("event_label_contract")
    if contract is None:
        return None
    if not isinstance(contract, dict) or contract.get("schema_version") != "1.0.0":
        raise ValueError("unsupported event_label_contract schema")
    if contract.get("label_unit") != "target_event":
        raise ValueError("event_label_contract label_unit must be target_event")
    target_types = contract.get("target_event_types")
    labels = contract.get("labels")
    if not isinstance(target_types, list) or not target_types or not all(isinstance(x, str) and x for x in target_types):
        raise ValueError("event_label_contract target_event_types must be non-empty strings")
    if not isinstance(labels, list):
        raise ValueError("event_label_contract labels must be an array")

    events_by_id = {event.event_id: event for event in bundle.events}
    known_event_ids = set(events_by_id)
    label_by_id: dict[str, bool] = {}
    for item in labels:
        if not isinstance(item, dict):
            raise ValueError("event label must be an object")
        event_id = item.get("event_id")
        target_type = item.get("target_type")
        is_positive = item.get("is_positive")
        if not isinstance(event_id, str) or event_id not in known_event_ids:
            raise ValueError("event label references an unknown event_id")
        if event_id in label_by_id:
            raise ValueError("duplicate event label")
        if target_type not in target_types:
            raise ValueError("event label target_type is not declared")
        if events_by_id[event_id].event_type != target_type:
            raise ValueError("event label target_type does not match referenced event")
        if not isinstance(is_positive, bool):
            raise ValueError("event label is_positive must be boolean")
        cause_event_id = item.get("cause_event_id")
        if is_positive:
            if not isinstance(cause_event_id, str) or not cause_event_id:
                raise ValueError("positive event label must reference a cause_event_id")
            if cause_event_id not in known_event_ids:
                raise ValueError("event label references an unknown cause_event_id")
            cause_event = events_by_id[cause_event_id]
            target_event = events_by_id[event_id]
            if cause_event_id == event_id or event_seconds(cause_event, origin=origin) >= event_seconds(target_event, origin=origin):
                raise ValueError("cause_event_id must reference a distinct earlier event")
        elif cause_event_id is not None:
            raise ValueError("negative event label must not reference cause_event_id")
        label_by_id[event_id] = is_positive

    all_target_ids = {
        event.event_id for event in bundle.events if event.event_type in set(target_types)
    }
    if all_target_ids != set(label_by_id):
        raise ValueError("event labels must cover every and only declared target event")

    times_by_type, _, _ = _index_times_by_type(history_events, origin=origin)
    test_targets = [event for event in test_events if event.event_type in set(target_types)]
    y_true: list[int] = []
    y_pred: list[int] = []
    for target in test_targets:
        target_time = event_seconds(target, origin=origin)
        predicted = False
        for hypothesis in hypotheses:
            if hypothesis.target_type != target.event_type:
                continue
            source_times = times_by_type.get(hypothesis.source_type, [])
            lo, hi = hypothesis.lag_bin
            # Match baseline's interval convention: (lo, hi] seconds.
            left = bisect_left(source_times, target_time - hi)
            right = bisect_left(source_times, target_time - lo)
            if right > left:
                predicted = True
                break
        y_true.append(1 if label_by_id[target.event_id] else 0)
        y_pred.append(1 if predicted else 0)

    tp = sum(1 for truth, pred in zip(y_true, y_pred) if truth == 1 and pred == 1)
    fp = sum(1 for truth, pred in zip(y_true, y_pred) if truth == 0 and pred == 1)
    fn = sum(1 for truth, pred in zip(y_true, y_pred) if truth == 1 and pred == 0)
    tn = sum(1 for truth, pred in zip(y_true, y_pred) if truth == 0 and pred == 0)
    positive_support = tp + fn
    predicted_positive_support = tp + fp
    # Positive-class precision/recall/F1 are undefined when the TEST split
    # contains no positive labels. Do not turn a vacuous all-negative result
    # into a misleading perfect positive-class score.
    precision = (
        tp / predicted_positive_support
        if predicted_positive_support
        else (0.0 if positive_support else None)
    )
    recall = tp / positive_support if positive_support else None
    if positive_support:
        resolved_precision = precision if precision is not None else 0.0
        resolved_recall = recall if recall is not None else 0.0
        f1 = (
            2.0 * resolved_precision * resolved_recall / (resolved_precision + resolved_recall)
            if resolved_precision + resolved_recall
            else 0.0
        )
    else:
        f1 = None
    specificity = tn / (tn + fp) if tn + fp else 1.0
    accuracy = (tp + tn) / len(y_true) if y_true else 0.0
    return {
        "metric_scope": "chronological_TEST_target_events_only",
        "label_contract_version": contract["schema_version"],
        "label_unit": "target_event",
        "target_event_types": list(target_types),
        "test_target_events": len(y_true),
        "positive_labels": sum(y_true),
        "positive_support": positive_support,
        "negative_support": len(y_true) - positive_support,
        "predicted_positives": sum(y_pred),
        "predicted_positive_support": predicted_positive_support,
        "empty_positive_class": sum(y_true) == 0,
        "empty_positive_prediction_set": sum(y_pred) == 0,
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

def evaluate_scenario_holdout(
    bundle: ScenarioBundle,
    *,
    train_fraction: float = 0.6,
    validation_fraction: float = 0.2,
    fdr_alpha: float = 0.01,
    alert_threshold: float = 0.5,
    detect_shift: bool = True,
) -> HoldoutMetrics:
    """Run leak-free chronological train/validation/test evaluation on a ScenarioBundle."""
    scenario = str(bundle.metadata.get("scenario", bundle.ground_truth.get("scenario", "unknown")))
    seed = int(bundle.metadata.get("seed", 0))
    origin = str(bundle.metadata.get("time_origin", DEFAULT_TIME_ORIGIN))

    train_raw, val_raw, test_raw = temporal_split(
        bundle.events,
        train_fraction=train_fraction,
        validation_fraction=validation_fraction,
    )
    train_events, dup_train = deduplicate_events(train_raw)
    val_events, dup_val = deduplicate_events(val_raw)
    test_events, dup_test = deduplicate_events(test_raw)
    duplicates_removed = dup_train + dup_val + dup_test

    hypotheses = discover_delayed_associations(
        train_events,
        fdr_alpha=fdr_alpha,
        origin=origin,
    )

    causal_overclaims = sum(
        1
        for h in hypotheses
        if h.claim_type != "predictive_association" or h.causal_identifiable
    )

    gt_edges = list(bundle.ground_truth.get("edges", ()))
    matched_edge_indices: set[int] = set()
    false_discoveries = 0
    for hyp in hypotheses:
        matched_any = False
        for idx, edge in enumerate(gt_edges):
            if _matches_ground_truth_edge(hyp, edge):
                matched_edge_indices.add(idx)
                matched_any = True
        if not matched_any:
            false_discoveries += 1

    tp = len(matched_edge_indices)
    if gt_edges:
        precision = tp / len(hypotheses) if hypotheses else 0.0
        recall = tp / len(gt_edges)
        f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0.0 else 0.0
    else:
        # With no positive ground-truth edges, graph precision/recall/F1 do not
        # measure positive-edge recovery. Keep false_discoveries as the
        # meaningful negative-control metric and mark positive-class scores
        # undefined rather than reporting vacuous perfect scores.
        precision = 0.0 if hypotheses else None
        recall = None
        f1 = None

    # Evaluate calibrated trigger forecasts against out-of-sample train climatology on test_events
    sq_err_model: list[float] = []
    sq_err_base: list[float] = []
    all_leads: list[float] = []
    false_alerts = 0

    for hyp in hypotheses:
        p_model = _calibrate_probability(hyp, val_events, origin=origin)
        p_base = min(1.0 - 1e-6, max(1e-6, hyp.background_prob))
        test_outcomes, test_leads = extract_trigger_outcomes(
            test_events,
            hyp.source_type,
            hyp.target_type,
            hyp.lag_bin,
            origin=origin,
            min_lead_time_eval=True,
        )
        all_leads.extend(test_leads)
        for _, y in test_outcomes:
            sq_err_model.append((p_model - y) ** 2)
            sq_err_base.append((p_base - y) ** 2)
            if p_model >= alert_threshold and y == 0:
                false_alerts += 1

    if sq_err_model:
        brier_model = math.fsum(sq_err_model) / len(sq_err_model)
        brier_base = math.fsum(sq_err_base) / len(sq_err_base)
        brier_skill = (1.0 - brier_model / brier_base) if brier_base > 0.0 else 0.0
    else:
        brier_model = None
        brier_base = None
        brier_skill = 0.0

    false_alerts_per_1k = (false_alerts * 1000.0 / len(test_events)) if test_events else 0.0
    mean_lead = (math.fsum(all_leads) / len(all_leads)) if all_leads else None

    regime_finding_dict: dict[str, Any] | None = None
    if detect_shift:
        deduped_full, _ = deduplicate_events(bundle.events)
        target_hyp = hypotheses[0] if hypotheses else None
        shift_src = target_hyp.source_type if target_hyp else "source.x"
        shift_dst = target_hyp.target_type if target_hyp else "target.y"
        shift_bin = target_hyp.lag_bin if target_hyp else (10.0, 15.0)
        finding: RegimeShiftFinding = detect_regime_shift(
            deduped_full,
            source_type=shift_src,
            target_type=shift_dst,
            lag_bin=shift_bin,
            origin=origin,
        )
        regime_finding_dict = finding.to_dict()

    event_level_metrics = None
    if bundle.ground_truth.get("event_label_contract") is not None:
        deduped_history, _ = deduplicate_events(bundle.events)
        event_level_metrics = evaluate_event_level_test_predictions(
            bundle,
            hypotheses,
            deduped_history,
            test_events,
            origin=origin,
        )

    return HoldoutMetrics(
        scenario=scenario,
        seed=seed,
        total_events=len(bundle.events),
        duplicates_removed=duplicates_removed,
        train_events=len(train_events),
        validation_events=len(val_events),
        test_events=len(test_events),
        discovered_hypotheses=tuple(h.to_dict() for h in hypotheses),
        precision=precision,
        recall=recall,
        f1=f1,
        false_discoveries=false_discoveries,
        false_alerts_per_1k_events=false_alerts_per_1k,
        mean_lead_time_seconds=mean_lead,
        brier_score_model=brier_model,
        brier_score_baseline=brier_base,
        brier_skill_score=brier_skill,
        causal_overclaim_count=causal_overclaims,
        regime_shift=regime_finding_dict,
        event_level_test_metrics=event_level_metrics,
    )


def run_e0_benchmark(
    seeds: Sequence[int] = (11, 29, 41),
) -> dict[str, Any]:
    """Run deterministic E0 benchmark across standard and faulty scenarios."""
    per_run: list[dict[str, Any]] = []
    for seed in seeds:
        configs: list[tuple[str, dict[str, Any]]] = [
            ("negative_control", {}),
            ("delayed_direct_effect", {}),
            (
                "delayed_direct_effect_faulty",
                {"scenario": "delayed_direct_effect", "missing_fraction": 0.15, "duplicate_fraction": 0.25},
            ),
            ("latent_common_cause", {}),
            ("regime_shift", {}),
        ]
        for label, extra in configs:
            gen_kwargs = dict(extra)
            scenario_name = str(gen_kwargs.pop("scenario", label))
            bundle = generate_scenario(scenario_name, seed=seed, **gen_kwargs)
            metrics = evaluate_scenario_holdout(bundle)
            row = metrics.to_dict()
            row["benchmark_label"] = label
            per_run.append(row)

    delayed_rows = [r for r in per_run if r["benchmark_label"] == "delayed_direct_effect"]
    faulty_rows = [r for r in per_run if r["benchmark_label"] == "delayed_direct_effect_faulty"]
    neg_rows = [r for r in per_run if r["benchmark_label"] == "negative_control"]
    shift_rows = [r for r in per_run if r["benchmark_label"] == "regime_shift"]

    def _mean(vals: Sequence[float]) -> float:
        return math.fsum(vals) / len(vals) if vals else 0.0

    shift_errors = [
        abs(float(r["regime_shift"]["change_point_seconds"]) - 1800.0)
        for r in shift_rows
        if r.get("regime_shift") and r["regime_shift"].get("detected") and r["regime_shift"].get("change_point_seconds") is not None
    ]

    summary = {
        "seeds": list(seeds),
        "total_runs": len(per_run),
        "negative_control_false_discoveries": sum(r["false_discoveries"] for r in neg_rows),
        "delayed_mean_f1": _mean([r["f1"] for r in delayed_rows]),
        "delayed_mean_brier_skill_score": _mean([r["brier_skill_score"] for r in delayed_rows]),
        "faulty_mean_f1": _mean([r["f1"] for r in faulty_rows]),
        "faulty_mean_brier_skill_score": _mean([r["brier_skill_score"] for r in faulty_rows]),
        "regime_shift_detection_rate": _mean(
            [1.0 if (r.get("regime_shift") and r["regime_shift"].get("detected")) else 0.0 for r in shift_rows]
        ),
        "regime_shift_mean_localization_error_seconds": _mean(shift_errors) if shift_errors else None,
        "total_causal_overclaims": sum(r["causal_overclaim_count"] for r in per_run),
    }
    return {"summary": summary, "runs": per_run}
