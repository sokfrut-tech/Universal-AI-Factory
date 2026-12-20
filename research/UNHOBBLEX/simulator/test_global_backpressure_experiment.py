import unittest

from global_backpressure_experiment import GlobalBackpressure, simulate_hysteresis


class GlobalBackpressureTests(unittest.TestCase):
    def test_wide_hysteresis_reduces_pause_resume_chatter(self):
        narrow = simulate_hysteresis(low_tasks=11)
        wide = simulate_hysteresis(low_tasks=4)
        self.assertEqual(narrow["transitions"], 381)
        self.assertEqual(wide["transitions"], 43)
        self.assertLess(wide["transitions"], narrow["transitions"])

    def test_active_work_counts_toward_global_watermark(self):
        gate = GlobalBackpressure(2, 0, 20, 0, 4, 40)
        self.assertEqual(gate.submit("x", 10, 0), "accepted")
        self.assertEqual(gate.mark_active("x"), "active")
        self.assertEqual(gate.snapshot()["outstanding_tasks"], 1)
        self.assertEqual(gate.snapshot()["active_tasks"], 1)

    def test_resume_requires_both_count_and_byte_low_watermarks(self):
        gate = GlobalBackpressure(2, 0, 20, 5, 4, 40)
        gate.submit("a", 10, 0)
        gate.submit("b", 10, 0)
        self.assertTrue(gate.paused)
        gate.complete("a", 1)
        self.assertTrue(gate.paused)
        gate.complete("b", 2)
        self.assertFalse(gate.paused)

    def test_hard_limit_is_distinct_from_backpressure(self):
        gate = GlobalBackpressure(3, 1, 30, 10, 4, 40)
        for i in range(3):
            self.assertEqual(gate.submit(str(i), 10, 0), "accepted")
        self.assertEqual(gate.submit("overflow", 10, 0), "global_backpressure")

    def test_invalid_watermark_order_rejected(self):
        with self.assertRaises(ValueError):
            GlobalBackpressure(2, 2, 20, 10, 4, 40)


if __name__ == "__main__":
    unittest.main()
