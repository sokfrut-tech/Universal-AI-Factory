import unittest

from drr_dynamic_arrivals_experiment import simulate


class DynamicArrivalTests(unittest.TestCase):
    def test_visit_cap_two_reduces_backlogged_project_wait(self):
        one = simulate(1, 500)
        two = simulate(2, 500)
        self.assertEqual(one["B"]["p95_wait_ticks"], 317)
        self.assertEqual(two["B"]["p95_wait_ticks"], 161)
        self.assertGreater(two["B"]["completed"], one["B"]["completed"])

    def test_larger_visit_cap_is_not_monotonically_better(self):
        two = simulate(2, 500)
        four = simulate(4, 500)
        self.assertEqual(two["B"]["completed"], 992)
        self.assertEqual(four["B"]["completed"], 974)
        self.assertGreater(four["B"]["p95_wait_ticks"], two["B"]["p95_wait_ticks"])

    def test_arrival_accounting_has_no_lost_tasks(self):
        for cap in (1, 2, 4, 8):
            result = simulate(cap, 500)
            for project in ("A", "B", "C"):
                self.assertEqual(
                    result[project]["arrivals"],
                    result[project]["completed"] + result[project]["queued"],
                )

    def test_repeated_runs_are_deterministic(self):
        self.assertEqual(simulate(2, 200), simulate(2, 200))

    def test_invalid_visit_cap_rejected(self):
        with self.assertRaises(ValueError):
            simulate(0, 100)


if __name__ == "__main__":
    unittest.main()
