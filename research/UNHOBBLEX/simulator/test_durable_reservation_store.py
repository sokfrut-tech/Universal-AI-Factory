import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from durable_reservation_store import DurableReservationStore


class DurableReservationTests(unittest.TestCase):
    def make_store(self, path):
        return DurableReservationStore(path, 2, 100, {"api": 1})

    def test_new_coordinator_instance_reconstructs_held_resources(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "reservations.sqlite"
            first = self.make_store(db)
            self.assertEqual(first.reserve("r1", "task", 1, "fence-1", 1, 30, "api"), "reserved")
            first.expire("r1", "fence-1")
            restarted = self.make_store(db)
            self.assertEqual(restarted.usage(), {"cpu": 1, "memory_mb": 30, "providers": {"api": 1}})
            self.assertEqual(restarted.get_reservation("r1")["worker_state"], "lease_expired")

    def test_expired_reservation_is_held_until_termination_confirmation(self):
        with tempfile.TemporaryDirectory() as td:
            store = self.make_store(Path(td) / "r.sqlite")
            store.reserve("r1", "task", 1, "f1", 1, 30, "api")
            store.expire("r1", "f1")
            self.assertEqual(store.complete("r1", "f1"), "stale_or_expired")
            self.assertEqual(store.usage()["cpu"], 1)
            self.assertEqual(store.confirm_terminated("r1", "f1"), "terminated")
            self.assertEqual(store.usage(), {"cpu": 0, "memory_mb": 0, "providers": {}})

    def test_old_attempt_cannot_release_new_attempt_after_retry(self):
        with tempfile.TemporaryDirectory() as td:
            store = self.make_store(Path(td) / "r.sqlite")
            store.reserve("old", "task", 1, "f1", 1, 30, "api")
            store.expire("old", "f1")
            store.confirm_terminated("old", "f1")
            self.assertEqual(store.reserve("new", "task", 2, "f2", 1, 40, "api"), "reserved")
            self.assertEqual(store.confirm_terminated("old", "f1"), "already_released")
            self.assertEqual(store.complete("old", "f1"), "already_released")
            self.assertEqual(store.usage()["memory_mb"], 40)

    def test_concurrent_termination_confirmation_releases_once(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "race.sqlite"
            store = self.make_store(db)
            store.reserve("r1", "task", 1, "f1", 1, 30, "api")
            store.expire("r1", "f1")
            workers = 12
            barrier = Barrier(workers)

            def confirm(_):
                local = self.make_store(db)
                barrier.wait()
                return local.confirm_terminated("r1", "f1")

            with ThreadPoolExecutor(max_workers=workers) as pool:
                results = list(pool.map(confirm, range(workers)))
            self.assertEqual(results.count("terminated"), 1)
            self.assertEqual(results.count("already_released"), workers - 1)
            self.assertEqual(store.usage(), {"cpu": 0, "memory_mb": 0, "providers": {}})

    def test_second_attempt_cannot_start_before_old_worker_termination(self):
        with tempfile.TemporaryDirectory() as td:
            store = self.make_store(Path(td) / "r.sqlite")
            store.reserve("old", "task", 1, "f1", 1, 30, "api")
            store.expire("old", "f1")
            self.assertEqual(store.reserve("new", "task", 2, "f2", 1, 30, "api"),
                             "task_has_held_attempt")
            store.confirm_terminated("old", "f1")
            self.assertEqual(store.reserve("new", "task", 2, "f2", 1, 30, "api"), "reserved")

    def test_invalid_capacity_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                DurableReservationStore(Path(td) / "r.sqlite", 0, 100)


if __name__ == "__main__":
    unittest.main()
