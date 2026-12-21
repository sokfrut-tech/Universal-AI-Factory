"""Tests for the deterministic Fake Supervisor + Outbox lifecycle simulator."""
from __future__ import annotations

import threading
import unittest

from desktop_operator_outbox_simulator import (
    AdmissionConflict,
    FakeSupervisor,
    LaunchConflict,
    LaunchIntent,
    OutboxDispatcher,
    OutboxLedger,
    ProcessCatalog,
    SimulatedCrash,
    StaleLaunch,
    StaleLease,
    StaleSupervisor,
    SupervisorReceipt,
    SupervisorRegistry,
    UnsafeRelease,
)


def make_intent(
    launch_id: str = "launch-1",
    task_id: str = "task-1",
    attempt_id: str = "attempt-1",
    fencing_token: int = 1,
    reservation_id: str = "reservation-1",
    envelope_digest: str = "sha256:envelope-v1",
) -> LaunchIntent:
    return LaunchIntent(
        task_id=task_id,
        attempt_id=attempt_id,
        fencing_token=fencing_token,
        reservation_id=reservation_id,
        launch_id=launch_id,
        envelope_digest=envelope_digest,
        capability_digest="sha256:capability-v1",
    )


class OutboxSimulatorTests(unittest.TestCase):
    def setUp(self):
        self.intent = make_intent()
        self.ledger = OutboxLedger()
        self.ledger.enqueue(self.intent)
        self.catalog = ProcessCatalog()
        self.registry = SupervisorRegistry()
        self.supervisor = FakeSupervisor(self.registry, self.catalog)
        self.dispatcher = OutboxDispatcher(self.ledger, self.supervisor)

    def test_at_least_once_delivery_reuses_one_launch_and_one_worker(self):
        self.assertEqual(self.dispatcher.deliver("launch-1", "dispatcher-A", 0), "worker_started")
        identity = self.ledger.get("launch-1").worker_identity
        restarted_supervisor = self.supervisor.restart()
        restored_dispatcher = OutboxDispatcher(self.ledger, restarted_supervisor)
        self.assertEqual(restored_dispatcher.deliver("launch-1", "dispatcher-B", 10), "worker_started")
        self.assertEqual(self.ledger.get("launch-1").worker_identity, identity)
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_launch_id_cannot_be_reused_with_different_envelope(self):
        other = make_intent(envelope_digest="sha256:different")
        with self.assertRaises(LaunchConflict):
            self.ledger.enqueue(other)
        with self.assertRaises(LaunchConflict):
            self.supervisor.ensure_started(other)

    def test_same_launch_digest_cannot_rebind_task_attempt_or_reservation(self):
        self.assertEqual(self.supervisor.ensure_started(self.intent).status, "started")
        rebound = make_intent(
            launch_id="launch-1", task_id="other-task", attempt_id="other-attempt",
            fencing_token=99, reservation_id="other-reservation",
            envelope_digest=self.intent.envelope_digest,
        )
        with self.assertRaises(LaunchConflict):
            self.supervisor.ensure_started(rebound)
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_reservation_and_task_attempt_identity_are_unique(self):
        reused_reservation = make_intent(
            launch_id="launch-2", task_id="other-task", attempt_id="other-attempt",
            fencing_token=1, reservation_id="reservation-1",
        )
        with self.assertRaises(LaunchConflict):
            self.ledger.enqueue(reused_reservation)
        reused_attempt = make_intent(
            launch_id="launch-2", task_id="task-1", attempt_id="attempt-1",
            fencing_token=2, reservation_id="reservation-2",
        )
        with self.assertRaises(LaunchConflict):
            self.ledger.enqueue(reused_attempt)

    def test_coordinator_restart_after_outbox_commit_before_delivery(self):
        restored_ledger = OutboxLedger.restore(self.ledger.snapshot())
        restored_registry = SupervisorRegistry.restore(self.registry.snapshot())
        restored_catalog = ProcessCatalog.restore(self.catalog.snapshot())
        recovered_supervisor = FakeSupervisor(restored_registry, restored_catalog)
        recovered = OutboxDispatcher(restored_ledger, recovered_supervisor)
        self.assertEqual(recovered.deliver("launch-1", "recovered-dispatcher", 0), "worker_started")
        self.assertEqual(restored_catalog.spawn_count["launch-1"], 1)
        self.assertEqual(restored_ledger.get("launch-1").reservation_state, "held")

    def test_supervisor_crash_after_accept_before_spawn_recovers_same_launch(self):
        with self.assertRaises(SimulatedCrash):
            self.dispatcher.deliver(
                "launch-1", "dispatcher-A", 0,
                crash_at_supervisor="after_accept_before_spawn",
            )
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)
        restored_ledger = OutboxLedger.restore(self.ledger.snapshot())
        restored_registry = SupervisorRegistry.restore(self.registry.snapshot())
        restored_catalog = ProcessCatalog.restore(self.catalog.snapshot())
        recovered = OutboxDispatcher(
            restored_ledger, FakeSupervisor(restored_registry, restored_catalog)
        )
        self.assertEqual(recovered.deliver("launch-1", "dispatcher-B", 3), "worker_started")
        self.assertEqual(restored_catalog.spawn_count["launch-1"], 1)

    def test_supervisor_crash_after_os_spawn_before_registry_commit_adopts_process(self):
        with self.assertRaises(SimulatedCrash):
            self.dispatcher.deliver(
                "launch-1", "dispatcher-A", 0,
                crash_at_supervisor="after_process_spawn_before_registry_commit",
            )
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)
        record = self.registry.records["launch-1"]
        self.assertEqual(record.state, "accepted")
        self.assertIsNone(record.worker_identity)

        restored_ledger = OutboxLedger.restore(self.ledger.snapshot())
        restored_registry = SupervisorRegistry.restore(self.registry.snapshot())
        restored_catalog = ProcessCatalog.restore(self.catalog.snapshot())
        recovered = OutboxDispatcher(
            restored_ledger, FakeSupervisor(restored_registry, restored_catalog)
        )
        self.assertEqual(recovered.deliver("launch-1", "dispatcher-B", 3), "worker_started")
        self.assertEqual(restored_catalog.spawn_count["launch-1"], 1)
        self.assertEqual(
            restored_ledger.get("launch-1").worker_identity,
            restored_catalog.entries["launch-1"].worker_identity,
        )

    def test_supervisor_crash_after_registry_commit_before_ack_is_idempotent(self):
        with self.assertRaises(SimulatedCrash):
            self.dispatcher.deliver(
                "launch-1", "dispatcher-A", 0,
                crash_at_supervisor="after_registry_commit_before_ack",
            )
        self.assertEqual(self.registry.records["launch-1"].state, "running")
        restored_ledger = OutboxLedger.restore(self.ledger.snapshot())
        restored_registry = SupervisorRegistry.restore(self.registry.snapshot())
        restored_catalog = ProcessCatalog.restore(self.catalog.snapshot())
        recovered = OutboxDispatcher(
            restored_ledger, FakeSupervisor(restored_registry, restored_catalog)
        )
        self.assertEqual(recovered.deliver("launch-1", "dispatcher-B", 3), "worker_started")
        self.assertEqual(restored_catalog.spawn_count["launch-1"], 1)

    def test_coordinator_ack_loss_after_supervisor_success_does_not_duplicate(self):
        with self.assertRaises(SimulatedCrash):
            self.dispatcher.deliver(
                "launch-1", "dispatcher-A", 0, crash_after_supervisor_ack=True
            )
        self.assertEqual(self.ledger.get("launch-1").state, "leased")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)
        restarted = OutboxDispatcher(self.ledger, self.supervisor.restart())
        self.assertEqual(restarted.deliver("launch-1", "dispatcher-B", 3), "worker_started")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_unknown_process_catalog_keeps_launch_uncertain_and_reservation_held(self):
        self.catalog.available = False
        self.assertEqual(self.dispatcher.deliver("launch-1", "dispatcher-A", 0), "reconcile_required")
        entry = self.ledger.get("launch-1")
        self.assertEqual(entry.reservation_state, "held")
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)
        self.catalog.available = True
        self.assertEqual(self.dispatcher.deliver("launch-1", "dispatcher-A", 1), "worker_started")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_unknown_lookup_after_spawn_recovers_by_adoption_not_second_spawn(self):
        with self.assertRaises(SimulatedCrash):
            self.dispatcher.deliver(
                "launch-1", "dispatcher-A", 0,
                crash_at_supervisor="after_process_spawn_before_registry_commit",
            )
        self.catalog.available = False
        restored = OutboxDispatcher(self.ledger, self.supervisor.restart())
        self.assertEqual(restored.deliver("launch-1", "dispatcher-B", 3), "reconcile_required")
        self.assertEqual(self.ledger.get("launch-1").reservation_state, "held")
        self.catalog.available = True
        self.assertEqual(restored.deliver("launch-1", "dispatcher-B", 4), "worker_started")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_stop_wins_before_start_and_persisted_gate_blocks_late_delivery(self):
        self.assertEqual(self.dispatcher.request_stop("launch-1"), "worker_not_spawned")
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)
        restarted = OutboxDispatcher(self.ledger, self.supervisor.restart())
        self.assertEqual(restarted.deliver("launch-1", "late-dispatcher", 100), "worker_not_spawned")
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)
        receipt = self.supervisor.lookup(self.intent)
        self.assertTrue(receipt.spawn_gate_closed)
        self.assertTrue(receipt.process_boundary_empty)

    def test_start_wins_then_stop_drains_worker_and_closes_gate(self):
        self.assertEqual(self.dispatcher.deliver("launch-1", "dispatcher-A", 0), "worker_started")
        identity = self.ledger.get("launch-1").worker_identity
        self.assertEqual(self.dispatcher.request_stop("launch-1"), "quiescent")
        self.assertEqual(self.ledger.get("launch-1").worker_identity, identity)
        self.assertFalse(self.catalog.entries["launch-1"].alive)
        receipt = self.supervisor.lookup(self.intent)
        self.assertTrue(receipt.spawn_gate_closed)
        self.assertTrue(receipt.no_pending_start_requests)
        self.assertTrue(receipt.process_boundary_empty)
        self.assertEqual(receipt.status, "quiescent")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_delayed_dispatch_adopts_worker_already_quiescent_at_supervisor(self):
        started = self.supervisor.ensure_started(self.intent)
        self.assertEqual(started.status, "started")
        stopped = self.supervisor.request_stop(self.intent)
        self.assertEqual(stopped.status, "quiescent")
        # Coordinator missed both acknowledgements; its outbox still says pending.
        self.assertEqual(self.ledger.get("launch-1").state, "pending")
        recovered = OutboxDispatcher(self.ledger, self.supervisor.restart())
        self.assertEqual(recovered.deliver("launch-1", "late-dispatcher", 0), "quiescent")
        entry = self.ledger.get("launch-1")
        self.assertEqual(entry.worker_identity, started.worker_identity)
        self.assertEqual(entry.state, "quiescent")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_start_stop_race_is_linearized_and_never_relaunches(self):
        outcomes = []
        barrier = threading.Barrier(2)

        def start():
            barrier.wait()
            outcomes.append(self.supervisor.ensure_started(self.intent).status)

        def stop():
            barrier.wait()
            outcomes.append(self.supervisor.request_stop(self.intent).status)

        threads = [threading.Thread(target=start), threading.Thread(target=stop)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        record = self.registry.records["launch-1"]
        self.assertTrue(record.spawn_gate_closed)
        self.assertIn(record.state, {"worker_not_spawned", "quiescent"})
        self.assertLessEqual(self.catalog.spawn_count.get("launch-1", 0), 1)
        catalog_state, _ = self.catalog.lookup(self.intent)
        self.assertIn(catalog_state, {"absent", "stopped"})
        late = self.supervisor.ensure_started(self.intent)
        self.assertIn(late.status, {"not_spawned", "quiescent"})
        self.assertLessEqual(self.catalog.spawn_count.get("launch-1", 0), 1)

    def test_old_supervisor_epoch_cannot_start_after_restart(self):
        old = self.supervisor
        new = old.restart()
        with self.assertRaises(StaleSupervisor):
            old.ensure_started(self.intent)
        self.assertEqual(new.ensure_started(self.intent).status, "started")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_stop_state_survives_supervisor_registry_restart(self):
        self.dispatcher.request_stop("launch-1")
        registry_copy = SupervisorRegistry.restore(self.registry.snapshot())
        catalog_copy = ProcessCatalog.restore(self.catalog.snapshot())
        recovered_supervisor = FakeSupervisor(registry_copy, catalog_copy)
        receipt = recovered_supervisor.ensure_started(self.intent)
        self.assertEqual(receipt.status, "not_spawned")
        self.assertTrue(receipt.spawn_gate_closed)
        self.assertEqual(catalog_copy.spawn_count.get("launch-1", 0), 0)

    def test_registry_loss_does_not_hide_live_process_from_stop_recovery(self):
        started = self.supervisor.ensure_started(self.intent)
        self.assertEqual(started.status, "started")
        # Simulate supervisor registry loss while the OS-visible marker survives.
        lost_registry = SupervisorRegistry()
        recovering_supervisor = FakeSupervisor(lost_registry, self.catalog)
        recovering_dispatcher = OutboxDispatcher(self.ledger, recovering_supervisor)
        self.assertEqual(recovering_dispatcher.request_stop("launch-1"), "quiescent")
        entry = self.ledger.get("launch-1")
        self.assertEqual(entry.worker_identity, started.worker_identity)
        self.assertEqual(entry.state, "quiescent")
        self.assertFalse(self.catalog.entries["launch-1"].alive)
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_registry_loss_with_unavailable_process_catalog_stays_uncertain(self):
        self.supervisor.ensure_started(self.intent)
        lost_registry = SupervisorRegistry()
        recovering_supervisor = FakeSupervisor(lost_registry, self.catalog)
        recovering_dispatcher = OutboxDispatcher(self.ledger, recovering_supervisor)
        self.catalog.available = False
        self.assertEqual(recovering_dispatcher.request_stop("launch-1"), "reconcile_required")
        self.assertEqual(self.ledger.get("launch-1").reservation_state, "held")
        self.catalog.available = True
        self.assertEqual(recovering_dispatcher.request_stop("launch-1"), "quiescent")
        self.assertFalse(self.catalog.entries["launch-1"].alive)
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_expired_outbox_lease_retries_same_launch_id(self):
        self.assertTrue(self.ledger.claim("launch-1", "dispatcher-A", 0, lease_ticks=3))
        self.assertFalse(self.ledger.claim("launch-1", "dispatcher-B", 2, lease_ticks=3))
        self.assertEqual(self.ledger.get("launch-1").reservation_state, "held")
        recovered = OutboxDispatcher(self.ledger, self.supervisor)
        self.assertEqual(recovered.deliver("launch-1", "dispatcher-B", 3), "worker_started")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)
        self.assertEqual(self.ledger.get("launch-1").delivery_attempts, 2)

    def test_uncertain_stop_retains_reservation_until_supervisor_can_prove_boundary(self):
        with self.assertRaises(SimulatedCrash):
            self.dispatcher.deliver(
                "launch-1", "dispatcher-A", 0,
                crash_at_supervisor="after_process_spawn_before_registry_commit",
            )
        self.catalog.available = False
        restarted = OutboxDispatcher(self.ledger, self.supervisor.restart())
        self.assertEqual(restarted.request_stop("launch-1"), "reconcile_required")
        self.assertEqual(self.ledger.get("launch-1").reservation_state, "held")
        self.catalog.available = True
        self.assertEqual(restarted.request_stop("launch-1"), "quiescent")
        self.ledger.reconcile_side_effect("launch-1", "absent")
        self.ledger.release_reservation("launch-1", "reservation-1")
        self.assertEqual(self.ledger.get("launch-1").reservation_state, "released")
        self.assertFalse(self.catalog.entries["launch-1"].alive)

    def test_release_requires_quiescence_and_known_side_effect_outcome(self):
        self.assertEqual(self.dispatcher.request_stop("launch-1"), "worker_not_spawned")
        with self.assertRaises(UnsafeRelease):
            self.ledger.release_reservation("launch-1", "reservation-1")
        self.ledger.reconcile_side_effect("launch-1", "unknown")
        with self.assertRaises(UnsafeRelease):
            self.ledger.release_reservation("launch-1", "reservation-1")
        self.ledger.reconcile_side_effect("launch-1", "absent")
        self.ledger.release_reservation("launch-1", "reservation-1")
        self.assertEqual(self.ledger.get("launch-1").state, "released")

    def test_present_side_effect_releases_worker_slot_but_blocks_retry(self):
        self.assertEqual(self.dispatcher.deliver("launch-1", "dispatcher-A", 0), "worker_started")
        self.dispatcher.request_stop("launch-1")
        self.ledger.reconcile_side_effect("launch-1", "present")
        self.ledger.release_reservation("launch-1", "reservation-1")
        next_intent = make_intent(
            launch_id="launch-2", task_id="task-1", attempt_id="attempt-2",
            fencing_token=2, reservation_id="reservation-2",
        )
        with self.assertRaises(AdmissionConflict):
            self.ledger.enqueue(next_intent)

    def test_new_attempt_requires_old_release_and_side_effect_absence(self):
        self.assertEqual(self.dispatcher.request_stop("launch-1"), "worker_not_spawned")
        self.ledger.reconcile_side_effect("launch-1", "absent")
        self.ledger.release_reservation("launch-1", "reservation-1")
        next_intent = make_intent(
            launch_id="launch-2", task_id="task-1", attempt_id="attempt-2",
            fencing_token=2, reservation_id="reservation-2",
        )
        self.ledger.enqueue(next_intent)
        self.assertEqual(self.ledger.get("launch-2").state, "pending")

    def test_wrong_reservation_id_cannot_release(self):
        self.assertEqual(self.dispatcher.request_stop("launch-1"), "worker_not_spawned")
        self.ledger.reconcile_side_effect("launch-1", "absent")
        with self.assertRaises(StaleLaunch):
            self.ledger.release_reservation("launch-1", "wrong-reservation")

    def test_stale_supervisor_epoch_receipt_cannot_mutate_newer_outbox_state(self):
        started = self.supervisor.ensure_started(self.intent)
        self.ledger.mark_started("launch-1", started, force=True)
        old_epoch = self.supervisor.epoch
        newer = self.supervisor.restart()
        stopped = newer.request_stop(self.intent)
        self.ledger.mark_quiescent("launch-1", stopped, force=True)
        forged_old = SupervisorReceipt(
            "launch-1", self.intent.envelope_digest, self.intent.binding_key, "started",
            old_epoch, started.worker_identity, False, True, False,
        )
        with self.assertRaises(StaleSupervisor):
            self.ledger.mark_started("launch-1", forged_old)

    def test_invalid_quiescence_receipt_cannot_close_worker_boundary(self):
        self.assertEqual(self.dispatcher.deliver("launch-1", "dispatcher-A", 0), "worker_started")
        bad = SupervisorReceipt(
            "launch-1", self.intent.envelope_digest, self.intent.binding_key, "quiescent",
            self.supervisor.epoch, self.ledger.get("launch-1").worker_identity,
            False, True, True,
        )
        with self.assertRaises(UnsafeRelease):
            self.ledger.mark_quiescent("launch-1", bad, force=True)



    def test_stop_after_supervisor_registry_loss_adopts_and_drains_catalog_worker(self):
        started = self.supervisor.ensure_started(self.intent)
        self.assertEqual(started.status, "started")
        identity = started.worker_identity
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

        # Simulate lost supervisor metadata while the OS-visible launch marker survives.
        recovered_supervisor = FakeSupervisor(SupervisorRegistry(), self.catalog)
        receipt = recovered_supervisor.request_stop(self.intent)

        self.assertEqual(receipt.status, "quiescent")
        self.assertEqual(receipt.worker_identity, identity)
        self.assertTrue(receipt.spawn_gate_closed)
        self.assertTrue(receipt.no_pending_start_requests)
        self.assertTrue(receipt.process_boundary_empty)
        self.assertFalse(self.catalog.entries["launch-1"].alive)
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)
        self.assertEqual(recovered_supervisor.ensure_started(self.intent).status, "quiescent")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_stop_after_registry_loss_and_unknown_catalog_never_claims_not_spawned(self):
        recovered_supervisor = FakeSupervisor(SupervisorRegistry(), self.catalog)
        self.catalog.available = False
        receipt = recovered_supervisor.request_stop(self.intent)

        self.assertEqual(receipt.status, "unknown")
        self.assertTrue(receipt.spawn_gate_closed)
        self.assertFalse(receipt.process_boundary_empty)
        self.assertEqual(recovered_supervisor.lookup(self.intent).status, "unknown")
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)


    def test_supervisor_receipt_must_match_full_immutable_launch_binding(self):
        wrong_binding = (
            "other-task", self.intent.attempt_id, self.intent.fencing_token,
            self.intent.reservation_id, self.intent.capability_digest,
            self.intent.envelope_digest,
        )
        forged = SupervisorReceipt(
            "launch-1", self.intent.envelope_digest, wrong_binding, "started",
            self.supervisor.epoch, "fake-worker:launch-1:1",
            False, True, False,
        )
        with self.assertRaises(LaunchConflict):
            self.ledger.mark_started("launch-1", forged)


    def test_stale_supervisor_receipt_cannot_overwrite_newer_reconcile_state(self):
        old_epoch = self.supervisor.epoch
        current_supervisor = self.supervisor.restart()
        current_receipt = SupervisorReceipt(
            "launch-1", self.intent.envelope_digest, self.intent.binding_key, "unknown",
            current_supervisor.epoch, None, True, True, False,
        )
        self.ledger.mark_reconcile_required("launch-1", current_receipt, force=True)
        stale_started = SupervisorReceipt(
            "launch-1", self.intent.envelope_digest, self.intent.binding_key, "started",
            old_epoch, "worker-from-old-epoch", False, True, False,
        )

        with self.assertRaises(StaleSupervisor):
            self.ledger.mark_started("launch-1", stale_started)
        current = self.ledger.get("launch-1")
        self.assertEqual(current.state, "reconcile_required")
        self.assertEqual(current.supervisor_epoch, current_supervisor.epoch)


    def test_expired_dispatcher_ack_is_rejected_at_commit_deadline(self):
        with self.assertRaises(StaleLease):
            self.dispatcher.deliver(
                "launch-1", "dispatcher-A", 0, lease_ticks=3, completion_tick=3
            )

        current = self.ledger.get("launch-1")
        self.assertEqual(current.state, "leased")
        self.assertEqual(current.lease_owner, "dispatcher-A")
        self.assertIsNone(current.worker_identity)
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

        recovered = OutboxDispatcher(self.ledger, self.supervisor)
        self.assertEqual(
            recovered.deliver("launch-1", "dispatcher-B", 3), "worker_started"
        )
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_stale_dispatcher_cannot_commit_or_clear_reclaimed_lease(self):
        lease_a = self.ledger.claim("launch-1", "dispatcher-A", 0, lease_ticks=3)
        self.assertIsInstance(lease_a, str)
        receipt_a = self.supervisor.ensure_started(self.intent)

        # The old lease expires and a second dispatcher reclaims the same launch.
        lease_b = self.ledger.claim("launch-1", "dispatcher-B", 3, lease_ticks=3)
        self.assertIsInstance(lease_b, str)
        self.assertNotEqual(lease_a, lease_b)
        receipt_b = self.supervisor.ensure_started(self.intent)
        self.ledger.mark_started(
            "launch-1", receipt_b, lease_id=lease_b, now_tick=3
        )

        # A late acknowledgement and a late cleanup from dispatcher A are fenced.
        with self.assertRaises(StaleLease):
            self.ledger.mark_started(
                "launch-1", receipt_a, lease_id=lease_a, now_tick=3
            )
        with self.assertRaises(StaleLease):
            self.ledger.clear_lease("launch-1", lease_id=lease_a)

        current = self.ledger.get("launch-1")
        self.assertEqual(current.state, "worker_started")
        self.assertEqual(current.lease_id, lease_b)
        self.assertEqual(current.lease_owner, "dispatcher-B")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

        self.ledger.clear_lease("launch-1", lease_id=lease_b, now_tick=3)
        self.assertIsNone(self.ledger.get("launch-1").lease_id)


    def test_concurrent_claimers_receive_only_one_exact_lease_token(self):
        barrier = threading.Barrier(8)
        results = []

        def contender(index: int) -> None:
            barrier.wait()
            results.append(
                self.ledger.claim("launch-1", f"dispatcher-{index}", 10, lease_ticks=5)
            )

        threads = [threading.Thread(target=contender, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)

        self.assertTrue(all(not thread.is_alive() for thread in threads))
        tokens = [token for token in results if token is not None]
        self.assertEqual(len(tokens), 1)
        current = self.ledger.get("launch-1")
        self.assertEqual(current.lease_id, tokens[0])
        self.assertEqual(current.delivery_attempts, 1)

if __name__ == "__main__":
    unittest.main()
