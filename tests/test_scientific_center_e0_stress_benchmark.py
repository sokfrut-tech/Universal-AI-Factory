"""Tests for the parameter-held-out synthetic E0 stress benchmark."""
from __future__ import annotations

import unittest

from scientific_center.e0_stress_benchmark import PROFILES, build_stress_report, parse_seeds


class E0StressBenchmarkTests(unittest.TestCase):
    def test_seed_parser_rejects_empty_and_duplicates(self):
        self.assertEqual(parse_seeds("2001, 2002"), (2001, 2002))
        with self.assertRaises(Exception):
            parse_seeds("")
        with self.assertRaises(Exception):
            parse_seeds("2001,2001")

    def test_profiles_cover_distinct_parameter_regimes(self):
        names = {profile["profile"] for profile in PROFILES}
        self.assertEqual(len(names), 8)
        self.assertIn("delayed_sparse", names)
        self.assertIn("delayed_missing_duplicate", names)
        self.assertIn("latent_common_cause_dense", names)
        self.assertIn("regime_shift_late", names)

    def test_real_runs_keep_train_and_test_metrics_distinct(self):
        report = build_stress_report((2001, 2002))
        self.assertEqual(report["total_runs"], 16)
        self.assertEqual(report["dataset_scope"], "deterministic_synthetic_parameter_holdout_only")
        self.assertEqual(set(report["profile_results"]), {p["profile"] for p in PROFILES})
        for result in report["profile_results"].values():
            self.assertEqual(result["run_count"], 2)
            self.assertIn("f1", result["train_graph_metrics"])
            self.assertIn("brier_skill_score", result["test_window_metrics"])
            self.assertIn("false_alerts_per_1k_events", result["test_window_metrics"])
        self.assertIn("not TEST-window", report["metric_semantics"]["train_graph_metrics"])
        self.assertIn("chronological TEST", report["metric_semantics"]["test_window_metrics"])
        self.assertIn("not independent scenario-family", report["metric_semantics"]["generalization_boundary"])


if __name__ == "__main__":
    unittest.main()
