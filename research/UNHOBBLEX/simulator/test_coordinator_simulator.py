"""Deterministic tests for the research-only coordinator simulator."""
import unittest

from coordinator_simulator import Coordinator, ProjectPolicy, ResourceLimits, Task


def policy(quantum=2, tasks=10, byte_limit=1000, low_tasks=2, low_bytes=500):
    return ProjectPolicy(quantum, tasks, byte_limit, low_tasks, low_bytes)


class CoordinatorSimulatorTests(unittest.TestCase):
    def test_round_robin_project_service(self):
        c = Coordinator({"A": policy(), "B": policy()}, ResourceLimits(2, 100))
        for i in range(3):
            self.assertTrue(c.submit(Task(f"a{i}", "A", 2, 10))[0])
            self.assertTrue(c.submit(Task(f"b{i}", "B", 2, 10))[0])
        attempts = c.dispatch(0)
        self.assertEqual({a.task.project_id for a in attempts}, {"A", "B"})
        self.assertEqual(len(attempts), 2)

    def test_large_task_accumulates_deficit_without_busy_loop(self):
        c = Coordinator({"A": policy(quantum=2)}, ResourceLimits(1, 100))
        c.submit(Task("large", "A", 5, 10))
        self.assertEqual(c.dispatch(0), [])
        self.assertEqual(c.deficits["A"], 2)
        self.assertEqual(c.dispatch(1), [])
        self.assertEqual(c.deficits["A"], 4)
        self.assertEqual(len(c.dispatch(2)), 1)

    def test_memory_admission_does_not_block_another_project(self):
        c = Coordinator({"A": policy(), "B": policy()}, ResourceLimits(1, 10))
        c.submit(Task("too-big", "A", 1, 11))
        c.submit(Task("fits", "B", 1, 5))
        self.assertEqual([a.task.task_id for a in c.dispatch(0)], ["fits"])

    def test_backpressure_counts_active_work_until_completion(self):
        c = Coordinator({"A": policy(tasks=2, low_tasks=0)}, ResourceLimits(1, 100))
        c.submit(Task("x", "A", 1, 10))
        c.submit(Task("y", "A", 1, 10))
        self.assertEqual(c.submit(Task("z", "A", 1, 10))[1], "project_backpressure")
        x = c.dispatch(0)[0]
        self.assertEqual(c.submit(Task("z", "A", 1, 10))[1], "project_backpressure")
        self.assertEqual(c.complete(x.fencing_token, 0), "completed")
        self.assertEqual(c.submit(Task("z", "A", 1, 10))[1], "project_backpressure")
        y = c.dispatch(1)[0]
        self.assertEqual(c.complete(y.fencing_token, 1), "completed")
        self.assertTrue(c.submit(Task("z", "A", 1, 10))[0])

    def test_expired_worker_reservation_waits_for_confirmed_termination(self):
        c = Coordinator({"A": policy()}, ResourceLimits(1, 100), lease_ticks=2)
        c.submit(Task("retry", "A", 1, 10))
        attempt = c.dispatch(0)[0]
        self.assertEqual(c.complete(attempt.fencing_token, 2), "stale_or_unknown")
        self.assertEqual(c.used_cpu, 1)
        self.assertEqual(c.confirm_worker_terminated(attempt.fencing_token, 2), "requeued")
        self.assertEqual(c.used_cpu, 0)

    def test_retry_uses_new_token_and_rejects_late_old_result(self):
        c = Coordinator({"A": policy()}, ResourceLimits(1, 100), lease_ticks=2)
        c.submit(Task("retry", "A", 1, 10))
        old = c.dispatch(0)[0]
        c.confirm_worker_terminated(old.fencing_token, 2)
        new = c.dispatch(3)[0]
        self.assertEqual(new.attempt_id, 2)
        self.assertNotEqual(old.fencing_token, new.fencing_token)
        self.assertEqual(c.complete(old.fencing_token, 3), "stale_or_unknown")
        self.assertEqual(c.complete(new.fencing_token, 3), "completed")

    def test_non_idempotent_task_becomes_uncertain_not_retried(self):
        c = Coordinator({"A": policy()}, ResourceLimits(1, 100), lease_ticks=1)
        c.submit(Task("side-effect", "A", 1, 10, idempotent=False))
        attempt = c.dispatch(0)[0]
        self.assertEqual(c.confirm_worker_terminated(attempt.fencing_token, 1), "uncertain")
        self.assertEqual(c.terminal["side-effect"], "uncertain")
        self.assertEqual(c.submit(Task("side-effect", "A", 1, 10))[1], "duplicate_task_id")

    def test_lease_is_enforced_without_intermediate_scheduler_tick(self):
        c = Coordinator({"A": policy()}, ResourceLimits(1, 100), lease_ticks=1)
        c.submit(Task("deadline", "A", 1, 10))
        attempt = c.dispatch(0)[0]
        self.assertEqual(c.complete(attempt.fencing_token, 1), "stale_or_unknown")
        self.assertEqual(c.used_cpu, 1)

    def test_provider_capacity_is_independent_resource(self):
        c = Coordinator({"A": policy(), "B": policy()},
                        ResourceLimits(2, 100, {"api": 1}))
        c.submit(Task("p1", "A", 1, 10, provider="api"))
        c.submit(Task("p2", "B", 1, 10, provider="api"))
        first = c.dispatch(0)
        self.assertEqual(len(first), 1)
        self.assertEqual(c.used_providers["api"], 1)
        c.complete(first[0].fencing_token, 0)
        self.assertEqual(len(c.dispatch(1)), 1)

    def test_global_queue_limit_is_enforced(self):
        c = Coordinator({"A": policy(), "B": policy()}, ResourceLimits(1, 100),
                        global_queue_tasks=1, global_queue_bytes=100)
        self.assertTrue(c.submit(Task("one", "A", 1, 10))[0])
        self.assertEqual(c.submit(Task("two", "B", 1, 10))[1], "global_queue_limit")

    def test_duplicate_queued_task_id_is_rejected(self):
        c = Coordinator({"A": policy()}, ResourceLimits(1, 100))
        self.assertTrue(c.submit(Task("same", "A", 1, 10))[0])
        self.assertEqual(c.submit(Task("same", "A", 1, 10))[1], "duplicate_task_id")


if __name__ == "__main__":
    unittest.main()
