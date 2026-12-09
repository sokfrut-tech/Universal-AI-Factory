"""Tests for the parameter-held-out synthetic E0 stress benchmark."""
from __future__ import annotations

import unittest

from scientific_center.e0_stress_benchmark import (
    PROFILES,
    build_family_heldout_report,
    build_stress_report,
    generate_clustered_family_scenario,
    parse_seeds,
)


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


    def test_independent_cluster_family_is_not_the_poisson_generator(self):
        bundle = generate_clustered_family_scenario(3001, linked=True)
        self.assertEqual(bundle.metadata["generator_family"], "stratified_renewal_episode_clusters_v1")
        self.assertTrue(bundle.metadata["ground_truth_separated"])
        self.assertEqual(bundle.ground_truth["edges"][0]["lag_seconds"], [10.0, 14.0])
        self.assertTrue(all(event.source == "synthetic-e0-independent-cluster-family" for event in bundle.events))

    def test_independent_family_holdout_runs_real_evaluator(self):
        report = build_family_heldout_report((3001, 3002))
        self.assertEqual(report["total_runs"], 4)
        self.assertEqual(report["dataset_scope"], "independent_synthetic_generator_family_holdout")
        self.assertEqual(report["generator_family"], "stratified_renewal_episode_clusters_v1")
        self.assertEqual(report["negative_control"]["false_discoveries_total"], 0)
        self.assertEqual(report["negative_control"]["causal_overclaims_total"], 0)
        self.assertEqual(report["linked_case"]["causal_overclaims_total"], 0)
        self.assertGreaterEqual(report["linked_case"]["mean_train_graph_f1"], 0.8)
        self.assertIn("not event-level TEST", report["metric_semantics"]["train_graph_metrics"])


if __name__ == "__main__":
    unittest.main()
