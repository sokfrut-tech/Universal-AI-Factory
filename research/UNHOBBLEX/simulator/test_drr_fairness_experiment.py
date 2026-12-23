import unittest

from drr_fairness_experiment import equal_cost_backlog, run_experiment


class DrrFairnessExperimentTests(unittest.TestCase):
    def test_one_task_cap_erases_weighted_share_for_unit_cost_tasks(self):
        weights = {"A": 1, "B": 2, "C": 4}
        result = run_experiment(weights, equal_cost_backlog(weights, 1000), 100, 1)
        self.assertEqual(result["service_units"], {"A": 100, "B": 100, "C": 100})
        self.assertEqual(result["service_shares"], {"A": 1/3, "B": 1/3, "C": 1/3})

    def test_bounded_multi_task_visit_restores_1_2_4_service_ratio(self):
        weights = {"A": 1, "B": 2, "C": 4}
        result = run_experiment(weights, equal_cost_backlog(weights, 1000), 100, 8)
        self.assertEqual(result["service_units"], {"A": 100, "B": 200, "C": 400})
        self.assertEqual(result["service_shares"], {"A": 1/7, "B": 2/7, "C": 4/7})

    def test_large_head_item_accumulates_deficit_without_busy_loop(self):
        result = run_experiment({"A": 2}, {"A": [5, 1]}, 3, 4)
        self.assertEqual(result["service_units"]["A"], 6)
        self.assertEqual(result["task_counts"]["A"], 2)

    def test_empty_project_does_not_accumulate_credit(self):
        result = run_experiment({"A": 1, "B": 4},
                                {"A": [1] * 10, "B": []}, 5, 8)
        self.assertEqual(result["remaining_deficit"]["B"], 0)

    def test_invalid_inputs_are_rejected(self):
        with self.assertRaises(ValueError):
            run_experiment({"A": 0}, {"A": [1]}, 1, 1)
        with self.assertRaises(ValueError):
            run_experiment({"A": 1}, {"A": [0]}, 1, 1)


if __name__ == "__main__":
    unittest.main()
