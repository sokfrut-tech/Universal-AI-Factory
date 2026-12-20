import tempfile
import unittest
from pathlib import Path

from dispatch_crash_recovery import DispatchCoordinator, DispatchLedger, FakeSupervisor


class DispatchCrashRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "dispatch.sqlite"
        self.ledger = DispatchLedger(self.path)
        self.supervisor = FakeSupervisor()
        self.coordinator = DispatchCoordinator(self.ledger, self.supervisor)
        self.assertEqual(self.ledger.prepare("task", 1, "token-1", "launch-1"), "prepared")

    def tearDown(self):
        self.tmp.cleanup()

    def test_crash_after_prepare_before_spawn(self):
        restarted = DispatchCoordinator(DispatchLedger(self.path), self.supervisor)
        self.assertEqual(restarted.recover("task", "token-1"), "adopted")
        self.assertEqual(len(self.supervisor.workers), 1)

    def test_crash_after_spawn_before_ack_adopts_existing_worker(self):
        self.supervisor.launch("launch-1")
        restarted = DispatchCoordinator(DispatchLedger(self.path), self.supervisor)
        self.assertEqual(restarted.recover("task", "token-1"), "adopted")
        self.assertEqual(len(self.supervisor.workers), 1)

    def test_unavailable_supervisor_holds_reservation_intent(self):
        self.supervisor.available = False
        self.assertEqual(self.coordinator.dispatch("task", "token-1"), "reconcile_required")
        self.assertEqual(self.ledger.get("task")["state"], "reconcile_required")
        self.assertEqual(self.coordinator.recover("task", "token-1"), "reconcile_required")

    def test_relaunch_only_after_authoritative_absence(self):
        self.supervisor.available = False
        self.coordinator.dispatch("task", "token-1")
        self.supervisor.available = True
        self.assertEqual(self.coordinator.recover("task", "token-1"), "adopted")
        self.assertEqual(len(self.supervisor.workers), 1)

    def test_running_worker_identity_mismatch_enters_hold(self):
        self.coordinator.dispatch("task", "token-1")
        self.supervisor.workers["launch-1"]["pid"] += 1
        self.assertEqual(self.coordinator.recover("task", "token-1"), "identity_mismatch_hold")
        self.assertEqual(self.ledger.get("task")["state"], "reconcile_required")

    def test_missing_acknowledged_worker_is_not_blindly_relaunched(self):
        self.coordinator.dispatch("task", "token-1")
        self.supervisor.terminate("launch-1")
        self.assertEqual(self.coordinator.recover("task", "token-1"), "worker_missing_hold")
        self.assertEqual(self.ledger.get("task")["state"], "reconcile_required")
        self.assertEqual(len(self.supervisor.workers), 1)

    def test_old_fencing_token_cannot_complete_new_attempt(self):
        self.coordinator.dispatch("task", "token-1")
        old = self.ledger.get("task")
        identity = (old["worker_boot_id"], old["worker_pid"], old["worker_start_ticks"])
        self.ledger.set_state("task", "token-1", "completed")
        self.assertEqual(self.ledger.prepare("task", 2, "token-2", "launch-2"), "prepared")
        self.coordinator.dispatch("task", "token-2")
        self.assertEqual(self.coordinator.complete("task", "token-1", identity), "stale")

    def test_wrong_process_identity_cannot_complete(self):
        self.coordinator.dispatch("task", "token-1")
        row = self.ledger.get("task")
        wrong = (row["worker_boot_id"], row["worker_pid"] + 1, row["worker_start_ticks"])
        self.assertEqual(self.coordinator.complete("task", "token-1", wrong), "stale")

    def test_terminal_attempt_cannot_be_redispatched(self):
        self.coordinator.dispatch("task", "token-1")
        self.ledger.set_state("task", "token-1", "completed")
        self.assertEqual(self.coordinator.dispatch("task", "token-1"), "terminal_attempt")
        self.assertEqual(self.coordinator.recover("task", "token-1"), "terminal_attempt")
        self.assertEqual(len(self.supervisor.workers), 1)


if __name__ == "__main__":
    unittest.main()
