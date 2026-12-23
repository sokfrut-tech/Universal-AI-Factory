import unittest

from drr_head_of_line_experiment import simulate


class HeadOfLineExperimentTests(unittest.TestCase):
    def test_fifo_head_blocks_independent_eligible_work(self):
        result = simulate(scan_depth=1, ticks=100)
        self.assertEqual(result["A"]["completed"], 0)
        self.assertEqual(result["B"]["completed"], 100)
        self.assertEqual(result["A"]["queued"], 100)
        self.assertEqual(result["blocked_head_max_age_ticks"], 99)

    def test_bounded_bypass_services_independent_tasks(self):
        result = simulate(scan_depth=2, ticks=100)
        self.assertEqual(result["A"]["completed"], 99)
        self.assertEqual(result["B"]["completed"], 100)
        self.assertEqual(result["A"]["queued"], 1)
        self.assertEqual(result["A"]["p95_wait_ticks"], 0)

    def test_bypass_does_not_cross_same_ordering_lane(self):
        result = simulate(scan_depth=8, ticks=100, same_lane=True)
        self.assertEqual(result["A"]["completed"], 0)
        self.assertEqual(result["A"]["queued"], 100)

    def test_increasing_scan_depth_past_first_eligible_does_not_change_result(self):
        self.assertEqual(simulate(2, 100), simulate(8, 100))

    def test_invalid_scan_depth_rejected(self):
        with self.assertRaises(ValueError):
            simulate(0, 10)


if __name__ == "__main__":
    unittest.main()
