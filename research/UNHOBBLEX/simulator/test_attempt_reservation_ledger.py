import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from attempt_reservation_ledger import AttemptReservationBook, ReservationLedger


class AttemptReservationTests(unittest.TestCase):
    def make_book(self):
        ledger = ReservationLedger(2, 100, {"api": 1})
        return ledger, AttemptReservationBook(ledger)

    def test_expiry_keeps_reservation_until_termination_confirmed(self):
        ledger, book = self.make_book()
        status, _ = book.start("task", 1, 101, 1, 30, "api")
        self.assertEqual(status, "started")
        self.assertEqual(book.expire(101), "expired_fenced")
        self.assertEqual(ledger.snapshot()["used_cpu"], 1)
        self.assertEqual(ledger.snapshot()["used_memory_mb"], 30)
        self.assertEqual(book.confirm_terminated(101), "terminated")
        self.assertEqual(ledger.snapshot()["used_cpu"], 0)

    def test_stale_attempt_cannot_release_new_attempt_reservation(self):
        ledger, book = self.make_book()
        _, old_res = book.start("task", 1, 101, 1, 30, "api")
        book.expire(101)
        self.assertEqual(book.confirm_terminated(101), "terminated")
        _, new_res = book.start("task", 2, 202, 1, 40, "api")
        self.assertNotEqual(old_res, new_res)
        self.assertEqual(ledger.release(old_res, 1), "already_released")
        self.assertEqual(ledger.snapshot()["used_memory_mb"], 40)
        self.assertEqual(ledger.snapshot()["used_cpu"], 1)
        self.assertEqual(book.complete(202), "completed")
        self.assertEqual(ledger.snapshot()["used_memory_mb"], 0)

    def test_duplicate_release_race_releases_exactly_once(self):
        ledger, _ = self.make_book()
        self.assertEqual(ledger.reserve("r1", "task", 1, 1, 30, "api"), "reserved")
        workers = 16
        barrier = Barrier(workers)

        def release_once(_):
            barrier.wait()
            return ledger.release("r1", 1)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(release_once, range(workers)))
        self.assertEqual(results.count("released"), 1)
        self.assertEqual(results.count("already_released"), workers - 1)
        snap = ledger.snapshot()
        self.assertEqual(snap["used_cpu"], 0)
        self.assertEqual(snap["used_memory_mb"], 0)
        self.assertEqual(snap["used_providers"], {})

    def test_owner_mismatch_cannot_release_reservation(self):
        ledger, _ = self.make_book()
        ledger.reserve("r1", "task", 1, 1, 30)
        self.assertEqual(ledger.release("r1", 2), "owner_mismatch")
        self.assertEqual(ledger.snapshot()["used_cpu"], 1)

    def test_capacity_is_reserved_per_attempt(self):
        ledger, _ = self.make_book()
        self.assertEqual(ledger.reserve("r1", "t1", 1, 1, 30, "api"), "reserved")
        self.assertEqual(ledger.reserve("r2", "t2", 1, 1, 30, "api"), "provider_capacity")
        self.assertEqual(ledger.snapshot()["held_reservations"], 1)


if __name__ == "__main__":
    unittest.main()
