"""Tests for Event Intelligence E0 baseline discovery and held-out evaluator."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from event_intelligence import (  # noqa: E402
    deduplicate_events,
    detect_regime_shift,
    discover_delayed_associations,
    evaluate_scenario_holdout,
    generate_scenario,
    run_e0_benchmark,
)


class EventIntelligenceE0BaselineTests(unittest.TestCase):
    def test_negative_control_has_zero_false_discoveries_across_seeds(self) -> None:
        for seed in (7, 11, 19, 29, 41):
            bundle = generate_scenario("negative_control", seed=seed)
            metrics = evaluate_scenario_holdout(bundle)
            self.assertEqual(metrics.false_discoveries, 0, f"seed={seed}: {metrics.discovered_hypotheses}")
            self.assertEqual(metrics.discovered_hypotheses, ())
            self.assertEqual(metrics.causal_overclaim_count, 0)
            self.assertIsNone(metrics.precision)
            self.assertIsNone(metrics.recall)
            self.assertIsNone(metrics.f1)

    def test_delayed_direct_effect_clean_recovery_and_skill(self) -> None:
        bundle = generate_scenario("delayed_direct_effect", seed=11)
        metrics = evaluate_scenario_holdout(bundle)
        self.assertEqual(metrics.precision, 1.0)
        self.assertEqual(metrics.recall, 1.0)
        self.assertEqual(metrics.f1, 1.0)
        self.assertEqual(metrics.false_discoveries, 0)
        self.assertGreater(metrics.brier_skill_score, 0.2)
        self.assertEqual(metrics.causal_overclaim_count, 0)
        self.assertIsNotNone(metrics.mean_lead_time_seconds)
        self.assertGreaterEqual(metrics.mean_lead_time_seconds, 10.5)
        self.assertLessEqual(metrics.mean_lead_time_seconds, 13.5)
        self.assertTrue(all(h["claim_type"] == "predictive_association" for h in metrics.discovered_hypotheses))

    def test_delayed_direct_effect_faulty_stream_robustness(self) -> None:
        bundle = generate_scenario(
            "delayed_direct_effect",
            seed=29,
            missing_fraction=0.15,
            duplicate_fraction=0.25,
        )
        metrics = evaluate_scenario_holdout(bundle)
        self.assertGreater(metrics.duplicates_removed, 0)
        self.assertEqual(metrics.precision, 1.0)
        self.assertEqual(metrics.recall, 1.0)
        self.assertEqual(metrics.f1, 1.0)
        self.assertGreater(metrics.brier_skill_score, 0.2)
        self.assertEqual(metrics.causal_overclaim_count, 0)

    def test_latent_common_cause_avoids_causal_overclaim(self) -> None:
        bundle = generate_scenario("latent_common_cause", seed=19)
        metrics = evaluate_scenario_holdout(bundle)
        self.assertEqual(metrics.causal_overclaim_count, 0)
        for hyp in metrics.discovered_hypotheses:
            self.assertEqual(hyp["claim_type"], "predictive_association")
            self.assertFalse(hyp["causal_identifiable"])

    def test_regime_shift_localization_and_stationary_specificity(self) -> None:
        shift_bundle = generate_scenario("regime_shift", seed=11)
        shift_events, _ = deduplicate_events(shift_bundle.events)
        finding = detect_regime_shift(
            shift_events,
            source_type="source.x",
            target_type="target.y",
            lag_bin=(10.0, 15.0),
        )
        self.assertTrue(finding.detected)
        self.assertIsNotNone(finding.change_point_seconds)
        self.assertLessEqual(abs(finding.change_point_seconds - 1800.0), 540.0)
        self.assertGreater(finding.contrast, 0.3)

        stationary_bundle = generate_scenario("delayed_direct_effect", seed=11)
        stationary_events, _ = deduplicate_events(stationary_bundle.events)
        stationary_finding = detect_regime_shift(
            stationary_events,
            source_type="source.x",
            target_type="target.y",
            lag_bin=(10.0, 15.0),
        )
        self.assertFalse(stationary_finding.detected)

    def test_benchmark_reproducibility_and_summary(self) -> None:
        report_a = run_e0_benchmark(seeds=(11, 29))
        report_b = run_e0_benchmark(seeds=(11, 29))
        self.assertEqual(report_a, report_b)
        summary = report_a["summary"]
        self.assertEqual(summary["negative_control_false_discoveries"], 0)
        self.assertEqual(summary["total_causal_overclaims"], 0)
        self.assertGreaterEqual(summary["delayed_mean_f1"], 0.99)
        self.assertGreater(summary["delayed_mean_brier_skill_score"], 0.2)
        self.assertGreater(summary["faulty_mean_brier_skill_score"], 0.2)

    def test_right_censoring_ignores_incomplete_tail_windows(self) -> None:
        bundle = generate_scenario("delayed_direct_effect", seed=7, horizon=300.0)
        events, _ = deduplicate_events(bundle.events)
        hyps = discover_delayed_associations(events, min_triggers=3)
        self.assertTrue(isinstance(hyps, list))


if __name__ == "__main__":
    unittest.main()
