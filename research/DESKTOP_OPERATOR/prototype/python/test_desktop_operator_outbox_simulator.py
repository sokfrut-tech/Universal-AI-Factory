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
    PendingDelivery,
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
        self.assertEqual(self.supervisor.ensure_started(self.intent).status, "started")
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
        restarted_supervisor = self.supervisor.restart()
        restarted = OutboxDispatcher(self.ledger, restarted_supervisor)
        self.assertEqual(restarted.deliver("launch-1", "late-dispatcher", 100), "worker_not_spawned")
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)
        with self.assertRaises(StaleSupervisor):
            self.supervisor.lookup(self.intent)
        receipt = restarted_supervisor.lookup(self.intent)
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

    def test_pending_start_request_is_not_reported_as_quiescent(self):
        accepted = self.supervisor.begin_start(self.intent, "request-pending")
        self.assertTrue(accepted.accepted)
        unresolved = self.supervisor.lookup(self.intent)
        self.assertFalse(unresolved.no_pending_start_requests)
        self.assertFalse(unresolved.process_boundary_empty)
        receipt = self.supervisor.complete_start(self.intent, "request-pending")
        self.assertEqual(receipt.status, "started")
        self.assertTrue(receipt.no_pending_start_requests)
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_stop_cancels_pending_start_and_late_callback_cannot_spawn(self):
        pending = self.dispatcher.begin_delivery("launch-1", "dispatcher-A", 0)
        self.assertIsNotNone(pending)
        accepted = self.supervisor.lookup(self.intent)
        self.assertFalse(accepted.no_pending_start_requests)

        self.assertEqual(self.dispatcher.request_stop("launch-1"), "worker_not_spawned")
        terminal = self.supervisor.lookup(self.intent)
        self.assertTrue(terminal.spawn_gate_closed)
        self.assertTrue(terminal.no_pending_start_requests)
        self.assertTrue(terminal.process_boundary_empty)

        with self.assertRaises(StaleLease):
            self.dispatcher.complete_delivery(pending, now_tick=0)
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)
        self.assertEqual(self.ledger.get("launch-1").state, "worker_not_spawned")

    def test_old_dispatcher_callback_cannot_mutate_or_clear_reclaimed_lease(self):
        first = self.dispatcher.begin_delivery("launch-1", "dispatcher-A", 0, lease_ticks=2)
        second = self.dispatcher.begin_delivery("launch-1", "dispatcher-B", 2, lease_ticks=3)
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertNotEqual(first.lease_id, second.lease_id)

        with self.assertRaises(StaleLease):
            self.dispatcher.complete_delivery(first, now_tick=2)
        still_owned = self.ledger.get("launch-1")
        self.assertEqual(still_owned.lease_id, second.lease_id)
        self.assertEqual(still_owned.lease_owner, "dispatcher-B")
        self.assertEqual(still_owned.state, "leased")

        self.assertEqual(self.dispatcher.complete_delivery(second, now_tick=2), "worker_started")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_supervisor_restart_can_complete_pending_request_but_old_epoch_cannot(self):
        request_id = "launch-1:start:v1"
        accepted = self.supervisor.begin_start(self.intent, request_id)
        self.assertTrue(accepted.accepted)
        new_supervisor = self.supervisor.restart()
        with self.assertRaises(StaleSupervisor):
            self.supervisor.complete_start(self.intent, request_id)
        completed = new_supervisor.complete_start(self.intent, request_id)
        self.assertEqual(completed.status, "started")
        self.assertTrue(completed.no_pending_start_requests)
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_multiple_pending_start_callbacks_keep_no_pending_false_until_all_complete(self):
        request_a = "launch-1:start:A"
        request_b = "launch-1:start:B"
        self.assertTrue(self.supervisor.begin_start(self.intent, request_a).accepted)
        self.assertTrue(self.supervisor.begin_start(self.intent, request_b).accepted)
        self.assertFalse(self.supervisor.lookup(self.intent).no_pending_start_requests)

        first = self.supervisor.complete_start(self.intent, request_a)
        self.assertEqual(first.status, "started")
        self.assertFalse(first.no_pending_start_requests)
        identity = first.worker_identity
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

        second = self.supervisor.complete_start(self.intent, request_b)
        self.assertEqual(second.status, "started")
        self.assertTrue(second.no_pending_start_requests)
        self.assertEqual(second.worker_identity, identity)
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_stop_cancels_all_distinct_pending_start_requests(self):
        self.assertTrue(self.supervisor.begin_start(self.intent, "request-A").accepted)
        self.assertTrue(self.supervisor.begin_start(self.intent, "request-B").accepted)
        before_stop = self.supervisor.lookup(self.intent)
        self.assertFalse(before_stop.no_pending_start_requests)

        stopped = self.supervisor.request_stop(self.intent)
        self.assertEqual(stopped.status, "not_spawned")
        self.assertTrue(stopped.no_pending_start_requests)
        first = self.supervisor.complete_start(self.intent, "request-A")
        second = self.supervisor.complete_start(self.intent, "request-B")
        self.assertEqual(first.status, "not_spawned")
        self.assertEqual(second.status, "not_spawned")
        self.assertTrue(second.no_pending_start_requests)
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)

    def test_duplicate_async_start_callback_adopts_same_worker(self):
        request_id = "launch-1:start:v1"
        self.assertTrue(self.supervisor.begin_start(self.intent, request_id).accepted)
        self.assertTrue(self.supervisor.begin_start(self.intent, request_id).accepted)
        first = self.supervisor.complete_start(self.intent, request_id)
        second = self.supervisor.complete_start(self.intent, request_id)
        self.assertEqual(first.status, "started")
        self.assertEqual(second.status, "started")
        self.assertEqual(first.worker_identity, second.worker_identity)
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_expired_callback_may_finish_authorized_start_but_cannot_commit_stale_lease(self):
        pending = self.dispatcher.begin_delivery("launch-1", "dispatcher-A", 0, lease_ticks=2)
        self.assertIsNotNone(pending)
        with self.assertRaises(StaleLease):
            self.dispatcher.complete_delivery(pending, now_tick=2)
        state_after_stale_callback = self.ledger.get("launch-1")
        self.assertEqual(state_after_stale_callback.state, "leased")
        self.assertEqual(state_after_stale_callback.lease_id, pending.lease_id)
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

        retry = self.dispatcher.begin_delivery("launch-1", "dispatcher-B", 2, lease_ticks=3)
        self.assertIsNotNone(retry)
        self.assertNotEqual(retry.lease_id, pending.lease_id)
        self.assertEqual(self.dispatcher.complete_delivery(retry, now_tick=2), "worker_started")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_pending_start_request_survives_supervisor_registry_snapshot_restore(self):
        request_id = "launch-1:start:v1"
        accepted = self.supervisor.begin_start(self.intent, request_id)
        self.assertTrue(accepted.accepted)
        before = self.supervisor.lookup(self.intent)
        self.assertFalse(before.no_pending_start_requests)

        restored_registry = SupervisorRegistry.restore(self.registry.snapshot())
        restored_catalog = ProcessCatalog.restore(self.catalog.snapshot())
        recovered_supervisor = FakeSupervisor(restored_registry, restored_catalog)
        receipt = recovered_supervisor.complete_start(self.intent, request_id)

        self.assertEqual(receipt.status, "started")
        self.assertTrue(receipt.no_pending_start_requests)
        self.assertEqual(restored_catalog.spawn_count["launch-1"], 1)

    def test_cancelled_callback_adopts_stopped_process_when_catalog_recovers(self):
        request_id = "launch-1:start:v1"
        self.supervisor.begin_start(self.intent, request_id)
        self.catalog.available = False
        stopped = self.supervisor.request_stop(self.intent)
        self.assertEqual(stopped.status, "unknown")
        self.assertTrue(stopped.spawn_gate_closed)
        self.assertTrue(stopped.no_pending_start_requests)

        # The worker may have existed and exited while the process catalogue
        # was temporarily unavailable. The late callback must adopt the
        # authoritative stopped marker, not remain permanently unresolved.
        self.catalog.available = True
        self.catalog.spawn_once(self.intent)
        self.catalog.terminate("launch-1", self.catalog.entries["launch-1"].worker_identity)
        recovered = self.supervisor.complete_start(self.intent, request_id)
        self.assertEqual(recovered.status, "quiescent")
        self.assertIsNotNone(recovered.worker_identity)
        self.assertTrue(recovered.spawn_gate_closed)
        self.assertTrue(recovered.no_pending_start_requests)
        self.assertTrue(recovered.process_boundary_empty)
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_racing_async_completion_and_stop_always_closes_process_boundary(self):
        request_id = "launch-1:start:v1"
        self.assertTrue(self.supervisor.begin_start(self.intent, request_id).accepted)
        barrier = threading.Barrier(2)
        outcomes = {}

        def complete():
            barrier.wait()
            outcomes["complete"] = self.supervisor.complete_start(self.intent, request_id)

        def stop():
            barrier.wait()
            outcomes["stop"] = self.supervisor.request_stop(self.intent)

        threads = [threading.Thread(target=complete), threading.Thread(target=stop)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertTrue(all(not thread.is_alive() for thread in threads))

        self.assertIn(outcomes["stop"].status, {"not_spawned", "quiescent"})
        final = self.supervisor.complete_start(self.intent, request_id)
        self.assertIn(final.status, {"not_spawned", "quiescent"})
        self.assertTrue(final.spawn_gate_closed)
        self.assertTrue(final.no_pending_start_requests)
        self.assertTrue(final.process_boundary_empty)
        self.assertLessEqual(self.catalog.spawn_count.get("launch-1", 0), 1)
        self.assertIn(self.catalog.lookup(self.intent)[0], {"absent", "stopped"})
        self.assertTrue(self.registry.records["launch-1"].spawn_gate_closed)
        self.assertFalse(self.supervisor._pending_for_launch("launch-1"))

    def test_racing_async_begin_and_stop_never_spawns_after_gate_closes(self):
        barrier = threading.Barrier(2)
        outcomes = {}

        def begin():
            barrier.wait()
            outcomes["begin"] = self.supervisor.begin_start(
                self.intent, "launch-1:start:v1"
            )

        def stop():
            barrier.wait()
            outcomes["stop"] = self.supervisor.request_stop(self.intent)

        threads = [threading.Thread(target=begin), threading.Thread(target=stop)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertIn(outcomes["stop"].status, {"not_spawned", "quiescent"})
        late = self.supervisor.complete_start(self.intent, "launch-1:start:v1")
        self.assertIn(late.status, {"not_spawned", "quiescent"})
        self.assertTrue(late.spawn_gate_closed)
        self.assertTrue(late.no_pending_start_requests)
        self.assertLessEqual(self.catalog.spawn_count.get("launch-1", 0), 0)
        self.assertIn(self.catalog.lookup(self.intent)[0], {"absent", "stopped"})


    def test_complete_start_rejects_malformed_request_id_before_state_lookup(self):
        accepted = self.supervisor.begin_start(self.intent, "launch-1:start:v1")
        self.assertTrue(accepted.accepted)
        for malformed in ([], {}, 0, False, ""):
            with self.subTest(request_id=malformed):
                with self.assertRaises(ValueError):
                    self.supervisor.complete_start(self.intent, malformed)
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)
        valid = self.supervisor.complete_start(self.intent, "launch-1:start:v1")
        self.assertEqual(valid.status, "started")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_outbox_commit_rejects_lease_without_matching_owner(self):
        lease_id = self.ledger.claim("launch-1", "dispatcher-A", 0, lease_ticks=5)
        self.assertIsInstance(lease_id, str)
        receipt = SupervisorReceipt(
            "launch-1", self.intent.envelope_digest, self.intent.binding_key,
            "started", self.supervisor.epoch, "worker-test", False, True, False,
        )
        entry = self.ledger.entries["launch-1"]
        for invalid_owner in (None, "", "   ", 7, False):
            with self.subTest(owner=invalid_owner):
                entry.lease_owner = invalid_owner
                with self.assertRaises(StaleLease):
                    self.ledger.mark_started(
                        "launch-1", receipt, lease_id=lease_id, now_tick=1
                    )
                self.assertEqual(entry.state, "leased")
                self.assertEqual(entry.lease_id, lease_id)
                self.assertIsNone(entry.worker_identity)
        entry.lease_owner = "dispatcher-A"
        self.ledger.mark_started(
            "launch-1", receipt, lease_id=lease_id, now_tick=2
        )
        self.assertEqual(self.ledger.get("launch-1").state, "worker_started")
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)

    def test_claim_requires_non_empty_string_owner(self):
        for invalid_owner in (None, "", "   ", 0, 7, False):
            with self.subTest(owner=invalid_owner):
                with self.assertRaises(ValueError):
                    self.ledger.claim("launch-1", invalid_owner, 0, lease_ticks=3)
                entry = self.ledger.get("launch-1")
                self.assertEqual(entry.state, "pending")
                self.assertIsNone(entry.lease_id)
                self.assertIsNone(entry.lease_owner)


    def test_complete_delivery_rejects_wrong_nested_intent_type_without_side_effect(self):
        pending = self.dispatcher.begin_delivery("launch-1", "dispatcher-A", 0)
        self.assertIsNotNone(pending)
        forged = PendingDelivery(
            pending.launch_id, pending.lease_id, pending.request_id, None
        )
        with self.assertRaises(TypeError):
            self.dispatcher.complete_delivery(forged, now_tick=0)
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)
        self.assertEqual(self.ledger.get("launch-1").lease_id, pending.lease_id)
        self.assertEqual(self.dispatcher.complete_delivery(pending, now_tick=0), "worker_started")

    def test_ledger_rejects_non_receipt_object_before_state_mutation(self):
        lease_id = self.ledger.claim("launch-1", "dispatcher-A", 0, lease_ticks=3)
        self.assertIsInstance(lease_id, str)
        with self.assertRaises(TypeError):
            self.ledger.mark_started(
                "launch-1", None, lease_id=lease_id, now_tick=1
            )
        entry = self.ledger.get("launch-1")
        self.assertEqual(entry.state, "leased")
        self.assertEqual(entry.lease_id, lease_id)
        self.assertIsNone(entry.worker_identity)

    def test_complete_delivery_rejects_negative_tick_before_supervisor_side_effect(self):
        pending = self.dispatcher.begin_delivery("launch-1", "dispatcher-A", 0)
        self.assertIsNotNone(pending)
        with self.assertRaises(ValueError):
            self.dispatcher.complete_delivery(pending, now_tick=-1)
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)
        self.assertEqual(self.ledger.get("launch-1").lease_id, pending.lease_id)
        self.assertEqual(self.dispatcher.complete_delivery(pending, now_tick=0), "worker_started")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_complete_delivery_rejects_invalid_tick_before_supervisor_side_effect(self):
        pending = self.dispatcher.begin_delivery("launch-1", "dispatcher-A", 0)
        self.assertIsNotNone(pending)
        with self.assertRaises(ValueError):
            self.dispatcher.complete_delivery(pending, now_tick=True)
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)
        self.assertEqual(self.ledger.get("launch-1").lease_id, pending.lease_id)
        self.assertEqual(self.dispatcher.complete_delivery(pending, now_tick=0), "worker_started")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_complete_delivery_rejects_noncanonical_callback_request_id(self):
        pending = self.dispatcher.begin_delivery("launch-1", "dispatcher-A", 0)
        self.assertIsNotNone(pending)
        forged = PendingDelivery(
            pending.launch_id, pending.lease_id, "launch-1:start:forged", pending.intent
        )
        with self.assertRaises(StaleLaunch):
            self.dispatcher.complete_delivery(forged, now_tick=0)
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)
        self.assertEqual(self.dispatcher.complete_delivery(pending, now_tick=0), "worker_started")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_complete_delivery_rejects_intent_rebinding_before_supervisor_side_effect(self):
        pending = self.dispatcher.begin_delivery("launch-1", "dispatcher-A", 0)
        self.assertIsNotNone(pending)
        rebound = make_intent(
            launch_id="launch-1", task_id="other-task", attempt_id="other-attempt",
            fencing_token=91, reservation_id="other-reservation",
            envelope_digest=self.intent.envelope_digest,
        )
        forged = PendingDelivery(
            pending.launch_id, pending.lease_id, pending.request_id, rebound
        )
        with self.assertRaises(LaunchConflict):
            self.dispatcher.complete_delivery(forged, now_tick=0)
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)
        self.assertEqual(self.dispatcher.complete_delivery(pending, now_tick=0), "worker_started")
        self.assertEqual(self.catalog.spawn_count["launch-1"], 1)

    def test_late_delivery_callback_after_reservation_release_is_terminal(self):
        pending = self.dispatcher.begin_delivery("launch-1", "dispatcher-A", 0)
        self.assertIsNotNone(pending)
        self.assertEqual(self.dispatcher.request_stop("launch-1"), "worker_not_spawned")
        self.ledger.reconcile_side_effect("launch-1", "absent")
        self.ledger.release_reservation("launch-1", "reservation-1")
        before = self.ledger.get("launch-1")

        with self.assertRaises(StaleLease):
            self.dispatcher.complete_delivery(pending, now_tick=0)

        after = self.ledger.get("launch-1")
        self.assertEqual(after.state, "released")
        self.assertEqual(after.reservation_state, "released")
        self.assertEqual(after.lease_id, before.lease_id)
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), 0)

    def test_stop_after_reservation_release_is_idempotent_and_terminal(self):
        self.assertEqual(self.dispatcher.request_stop("launch-1"), "worker_not_spawned")
        self.ledger.reconcile_side_effect("launch-1", "absent")
        self.ledger.release_reservation("launch-1", "reservation-1")
        before = self.ledger.get("launch-1")
        spawn_count = self.catalog.spawn_count.get("launch-1", 0)

        self.assertEqual(self.dispatcher.request_stop("launch-1"), "released")
        after = self.ledger.get("launch-1")
        self.assertEqual(after.state, "released")
        self.assertEqual(after.reservation_state, "released")
        self.assertEqual(after.lease_id, before.lease_id)
        self.assertEqual(self.catalog.spawn_count.get("launch-1", 0), spawn_count)


    def test_lookup_reports_pending_when_launch_record_is_missing(self):
        accepted = self.supervisor.begin_start(self.intent, "launch-1:start:v1")
        self.assertTrue(accepted.accepted)
        del self.registry.records["launch-1"]

        receipt = self.supervisor.lookup(self.intent)
        self.assertEqual(receipt.status, "unknown")
        self.assertFalse(receipt.no_pending_start_requests)
        self.assertFalse(receipt.process_boundary_empty)
        self.assertEqual(self.catalog.spawn_count, {})

        # Stop must still find and cancel the surviving pending request.
        stopped = self.supervisor.request_stop(self.intent)
        self.assertEqual(stopped.status, "not_spawned")
        self.assertTrue(stopped.spawn_gate_closed)
        self.assertTrue(stopped.no_pending_start_requests)
        late = self.supervisor.complete_start(self.intent, "launch-1:start:v1")
        self.assertEqual(late.status, "not_spawned")
        self.assertEqual(self.catalog.spawn_count, {})

    def test_complete_start_rejects_malformed_request_id_before_mutation(self):
        for request_id in ("", "   ", None, 17, True):
            with self.subTest(request_id=request_id):
                with self.assertRaises(ValueError):
                    self.supervisor.complete_start(self.intent, request_id)
        self.assertEqual(self.registry.records, {})
        self.assertEqual(self.registry.pending_starts, {})
        self.assertEqual(self.catalog.spawn_count, {})

    def test_matching_lease_id_without_current_owner_cannot_commit(self):
        lease_id = self.ledger.claim("launch-1", "dispatcher-A", 0, lease_ticks=3)
        self.assertIsInstance(lease_id, str)
        self.ledger.entries["launch-1"].lease_owner = None
        receipt = SupervisorReceipt(
            "launch-1", self.intent.envelope_digest, self.intent.binding_key,
            "started", self.supervisor.epoch, "worker-test", False, True, False,
        )

        with self.assertRaises(StaleLease):
            self.ledger.mark_started(
                "launch-1", receipt, lease_id=lease_id, now_tick=1
            )
        current = self.ledger.get("launch-1")
        self.assertEqual(current.state, "leased")
        self.assertEqual(current.lease_id, lease_id)
        self.assertIsNone(current.worker_identity)
        self.assertIsNone(current.lease_owner)
        self.assertEqual(self.catalog.spawn_count, {})

if __name__ == "__main__":
    unittest.main()
