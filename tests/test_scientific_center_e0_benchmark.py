"""Contract tests for the repeatable E0 held-out benchmark report."""
from __future__ import annotations

import unittest

from scientific_center.e0_benchmark import _describe, build_report, parse_seed_list


class E0BenchmarkReportTests(unittest.TestCase):
    def test_seed_parser_rejects_empty_and_duplicates(self):
        self.assertEqual(parse_seed_list("11, 29,41"), (11, 29, 41))
        with self.assertRaises(Exception):
            parse_seed_list("")
        with self.assertRaises(Exception):
            parse_seed_list("11,11")

    def test_descriptive_statistics_handle_missing_values(self):
        result = _describe([1, 2, None, 3])
        self.assertEqual(result["n"], 3)
        self.assertEqual(result["mean"], 2.0)
        self.assertEqual(result["median"], 2.0)
        self.assertEqual(result["min"], 1.0)
        self.assertEqual(result["max"], 3.0)
        self.assertEqual(_describe([None])["n"], 0)

    def test_real_e0_runs_are_reported_with_metric_semantics(self):
        report = build_report((17, 23), commit_sha="1" * 40)
        self.assertEqual(report["total_runs"], 10)
        self.assertEqual(report["dataset_scope"], "deterministic_synthetic_only")
        self.assertEqual(report["commit_sha"], "1" * 40)
        self.assertEqual(
            set(report["scenario_results"]),
            {
                "negative_control",
                "delayed_direct_effect",
                "delayed_direct_effect_faulty",
                "latent_common_cause",
                "regime_shift",
            },
        )
        for result in report["scenario_results"].values():
            self.assertEqual(result["run_count"], 2)
            self.assertIn("f1", result["metrics"])
            self.assertIn("brier_skill_score", result["metrics"])
        self.assertIn("not metrics computed from TEST-window labels", report["metric_semantics"]["precision_recall_f1"])
        self.assertIn("TEST partition", report["metric_semantics"]["brier_skill_score"])
        self.assertIn("Full-series", report["metric_semantics"]["regime_shift_detection_rate"])


if __name__ == "__main__":
    unittest.main()
