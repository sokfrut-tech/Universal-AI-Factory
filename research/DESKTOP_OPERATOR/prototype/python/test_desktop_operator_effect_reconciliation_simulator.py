"""Tests for remote asynchronous effect reconciliation and separate resource holds."""
from __future__ import annotations

import unittest

from desktop_operator_effect_reconciliation_simulator import (
    EffectCoordinator,
    EffectIntent,
    FakeAsyncProvider,
    InvalidProviderReceipt,
    ProviderConflict,
    ProviderCrash,
    ProviderReceipt,
    StaleProviderReceipt,
    UnsafeRetry,
)


def make_intent(
    *, provider_id="provider-A", account_scope="account-A",
    task_id="task-1", attempt_id="attempt-1", fencing_token=1,
    effect_id="effect-1", idempotency_key="idem-1",
    request_digest="sha256:request-v1",
):
    return EffectIntent(
        provider_id=provider_id,
        account_scope=account_scope,
        task_id=task_id,
        attempt_id=attempt_id,
        fencing_token=fencing_token,
        effect_id=effect_id,
        idempotency_key=idempotency_key,
        request_digest=request_digest,
    )


def make_coordinator():
    return EffectCoordinator(
        trusted_provider_ids={"provider-A"},
        trusted_account_scopes={"account-A"},
    )


class RemoteEffectReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.intent = make_intent()
        self.provider = FakeAsyncProvider("provider-A", "account-A")
        self.coordinator = make_coordinator()
        self.coordinator.register(self.intent)

    def test_submit_deduplicates_same_idempotency_key_and_intent(self):
        first = self.coordinator.submit("effect-1", self.provider, 0)
        second = self.coordinator.submit("effect-1", self.provider, 1)
        self.assertEqual(first.operation_id, second.operation_id)
        self.assertEqual(first.provider_revision, second.provider_revision)
        self.assertEqual(len(self.provider.operations), 1)
        self.assertEqual(second.provider_state, "accepted")

    def test_lost_provider_ack_is_reconciled_without_duplicate_submission(self):
        with self.assertRaises(ProviderCrash):
            self.coordinator.submit("effect-1", self.provider, 0, crash_after_accept=True)
        uncertain = self.coordinator.get("effect-1")
        self.assertEqual(uncertain.state, "reconcile_required")
        self.assertTrue(uncertain.effect_guard_held)
        self.assertEqual(len(self.provider.operations), 1)

        recovered = self.coordinator.reconcile("effect-1", self.provider, 0)
        self.assertEqual(recovered.provider_state, "accepted")
        self.assertIsNotNone(recovered.operation_id)
        self.assertEqual(len(self.provider.operations), 1)

    def test_duplicate_submit_after_lost_ack_returns_same_operation(self):
        with self.assertRaises(ProviderCrash):
            self.coordinator.submit("effect-1", self.provider, 0, crash_after_accept=True)
        retry = self.coordinator.submit("effect-1", self.provider, 1)
        self.assertEqual(retry.provider_state, "accepted")
        self.assertEqual(len(self.provider.operations), 1)

    def test_provider_visibility_lag_is_unknown_not_proof_of_no_submission(self):
        provider = FakeAsyncProvider(
            "provider-A", "account-A", visibility_delay_ticks=10
        )
        coordinator = make_coordinator()
        coordinator.register(self.intent)
        with self.assertRaises(ProviderCrash):
            coordinator.submit("effect-1", provider, 0, crash_after_accept=True)

        hidden = coordinator.reconcile("effect-1", provider, 0)
        self.assertEqual(hidden.state, "reconcile_required")
        self.assertTrue(hidden.effect_guard_held)
        self.assertEqual(hidden.provider_state, None)

        quiescent = coordinator.mark_worker_quiescent("effect-1")
        self.assertFalse(quiescent.worker_resources_held)
        self.assertTrue(quiescent.effect_guard_held)
        self.assertFalse(coordinator.retry_permitted("effect-1"))

        visible = coordinator.reconcile("effect-1", provider, 10)
        self.assertEqual(visible.provider_state, "accepted")
        self.assertTrue(visible.effect_guard_held)
        self.assertFalse(coordinator.retry_permitted("effect-1"))

    def test_accepted_provider_operation_advances_to_pending_idempotently(self):
        accepted = self.coordinator.submit("effect-1", self.provider, 0)
        self.assertEqual(accepted.provider_state, "accepted")
        first = self.provider.mark_pending(self.intent)
        self.assertEqual(first.status, "pending")
        applied = self.coordinator.apply_receipt("effect-1", first)
        self.assertEqual(applied.provider_state, "pending")
        repeated = self.provider.mark_pending(self.intent)
        self.assertEqual(repeated.revision, first.revision)
        self.assertEqual(repeated.status, "pending")
        self.coordinator.apply_receipt("effect-1", repeated)
        self.assertEqual(len(self.provider.operations), 1)

    def test_worker_resource_can_release_while_remote_effect_guard_stays_held(self):
        pending = self.coordinator.submit("effect-1", self.provider, 0)
        self.assertEqual(pending.provider_state, "accepted")
        state = self.coordinator.mark_worker_quiescent("effect-1")
        self.assertFalse(state.worker_resources_held)
        self.assertTrue(state.effect_guard_held)
        self.assertFalse(self.coordinator.retry_permitted("effect-1"))
        with self.assertRaises(UnsafeRetry):
            self.coordinator.require_retry_permitted("effect-1")

    def test_remote_success_after_worker_exit_is_terminal_and_blocks_retry(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        self.coordinator.mark_worker_quiescent("effect-1")
        self.coordinator.confirm_provider_dispatch_quiescent("effect-1", "dispatch-drained://success")
        success = self.provider.settle_success(self.intent)
        state = self.coordinator.apply_receipt("effect-1", success)
        self.assertEqual(state.state, "succeeded")
        self.assertTrue(state.effect_occurred)
        self.assertFalse(state.worker_resources_held)
        self.assertFalse(state.effect_guard_held)
        self.assertFalse(self.coordinator.retry_permitted("effect-1"))

    def test_cancel_control_request_remains_available_after_effect_submit_gate_closes(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        self.coordinator.mark_worker_quiescent("effect-1")
        self.coordinator.confirm_provider_dispatch_quiescent(
            "effect-1", "dispatch-drain://closed"
        )
        with self.assertRaises(UnsafeRetry):
            self.coordinator.submit("effect-1", self.provider, 1)

        cancel = self.coordinator.request_cancel("effect-1", self.provider)
        self.assertEqual(cancel.provider_state, "cancel_requested")
        self.assertTrue(cancel.provider_dispatch_gate_closed)
        self.assertTrue(cancel.effect_guard_held)
        self.assertEqual(cancel.queued_dispatch_ids, set())
        self.assertEqual(cancel.in_flight_dispatch_ids, set())

        verified = self.provider.settle_cancelled(self.intent)
        final = self.coordinator.apply_receipt("effect-1", verified)
        self.assertEqual(final.provider_state, "cancelled_verified")
        self.assertTrue(final.provider_dispatch_gate_closed)
        self.assertFalse(final.effect_guard_held)
        self.assertTrue(self.coordinator.retry_permitted("effect-1"))

    def test_cancel_requested_is_not_cancelled_verified(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        cancel = self.coordinator.request_cancel("effect-1", self.provider)
        self.assertEqual(cancel.provider_state, "cancel_requested")
        self.coordinator.mark_worker_quiescent("effect-1")
        state = self.coordinator.get("effect-1")
        self.assertTrue(state.effect_guard_held)
        self.assertFalse(self.coordinator.retry_permitted("effect-1"))

    def test_verified_cancellation_releases_effect_guard_and_allows_new_attempt(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        self.coordinator.request_cancel("effect-1", self.provider)
        self.coordinator.mark_worker_quiescent("effect-1")
        self.coordinator.confirm_provider_dispatch_quiescent("effect-1", "dispatch-drained://cancel")
        cancelled = self.provider.settle_cancelled(self.intent)
        state = self.coordinator.apply_receipt("effect-1", cancelled)
        self.assertEqual(state.state, "cancelled_verified")
        self.assertFalse(state.effect_occurred)
        self.assertFalse(state.effect_guard_held)
        self.assertTrue(self.coordinator.retry_permitted("effect-1"))

        next_intent = make_intent(
            attempt_id="attempt-2", fencing_token=2,
            effect_id="effect-2", idempotency_key="idem-2",
            request_digest="sha256:request-v2",
        )
        admitted = self.coordinator.admit_retry("effect-1", next_intent)
        self.assertEqual(admitted.state, "intent_registered")
        self.assertEqual(admitted.intent.fencing_token, 2)

    def test_success_wins_cancel_race_and_cannot_be_rewritten_as_cancelled(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        self.coordinator.request_cancel("effect-1", self.provider)
        success = self.provider.settle_success(self.intent)
        accepted = self.coordinator.apply_receipt("effect-1", success)
        self.assertEqual(accepted.provider_state, "succeeded")
        cancellation = self.provider.settle_cancelled(self.intent)
        final = self.coordinator.apply_receipt("effect-1", cancellation)
        self.assertEqual(final.provider_state, "succeeded")
        self.assertTrue(final.effect_occurred)
        self.assertFalse(self.coordinator.retry_permitted("effect-1"))

    def test_verified_cancel_wins_and_later_success_is_rejected(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        self.coordinator.request_cancel("effect-1", self.provider)
        cancelled = self.provider.settle_cancelled(self.intent)
        self.coordinator.apply_receipt("effect-1", cancelled)
        with self.assertRaises(ProviderConflict):
            self.provider.settle_success(self.intent)
        self.assertEqual(self.coordinator.get("effect-1").provider_state, "cancelled_verified")

    def test_terminal_failure_without_effect_can_be_retry_safe(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        failed = self.provider.settle_failure(
            self.intent, effect_occurred=False, retry_safe=True
        )
        state = self.coordinator.apply_receipt("effect-1", failed)
        self.assertEqual(state.provider_state, "failed_terminal")
        self.assertTrue(state.effect_guard_held)
        self.assertFalse(self.coordinator.retry_permitted("effect-1"))
        self.coordinator.mark_worker_quiescent("effect-1")
        still_guarded = self.coordinator.get("effect-1")
        self.assertTrue(still_guarded.effect_guard_held)
        self.assertFalse(self.coordinator.retry_permitted("effect-1"))
        self.coordinator.confirm_provider_dispatch_quiescent("effect-1", "dispatch-drained://failed-no-effect")
        self.assertFalse(self.coordinator.get("effect-1").effect_guard_held)
        self.assertTrue(self.coordinator.retry_permitted("effect-1"))

    def test_terminal_failure_with_effect_blocks_retry(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        failed = self.provider.settle_failure(
            self.intent, effect_occurred=True, retry_safe=False
        )
        self.coordinator.apply_receipt("effect-1", failed)
        self.coordinator.mark_worker_quiescent("effect-1")
        self.coordinator.confirm_provider_dispatch_quiescent("effect-1", "dispatch-drained://failed-with-effect")
        state = self.coordinator.get("effect-1")
        self.assertTrue(state.effect_occurred)
        self.assertFalse(state.effect_guard_held)
        self.assertFalse(self.coordinator.retry_permitted("effect-1"))
        with self.assertRaises(UnsafeRetry):
            self.coordinator.admit_retry(
                "effect-1",
                make_intent(attempt_id="attempt-2", fencing_token=2,
                            effect_id="effect-2", idempotency_key="idem-2"),
            )

    def test_strongly_consistent_not_submitted_is_retry_safe_only_after_quiescence(self):
        receipt = self.provider.query(self.intent, 0)
        self.assertIsNotNone(receipt)
        state = self.coordinator.apply_receipt("effect-1", receipt)
        self.assertEqual(state.provider_state, "not_submitted")
        self.assertTrue(state.effect_guard_held)
        self.assertFalse(self.coordinator.retry_permitted("effect-1"))
        self.coordinator.mark_worker_quiescent("effect-1")
        self.assertFalse(self.coordinator.retry_permitted("effect-1"))
        self.coordinator.confirm_provider_dispatch_quiescent("effect-1", "dispatch-drained://not-submitted")
        self.assertTrue(self.coordinator.retry_permitted("effect-1"))

    def test_weakly_consistent_absence_never_becomes_not_submitted(self):
        weak = FakeAsyncProvider(
            "provider-A", "account-A", strongly_consistent_lookup=False
        )
        coordinator = make_coordinator()
        coordinator.register(self.intent)
        self.assertEqual(coordinator.reconcile("effect-1", weak, 0).state, "reconcile_required")
        coordinator.mark_worker_quiescent("effect-1")
        state = coordinator.get("effect-1")
        self.assertTrue(state.effect_guard_held)
        self.assertFalse(coordinator.retry_permitted("effect-1"))

    def test_repeated_cancel_request_is_idempotent_and_does_not_increment_revision(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        first = self.coordinator.request_cancel("effect-1", self.provider)
        second = self.coordinator.request_cancel("effect-1", self.provider)
        self.assertEqual(first.provider_revision, second.provider_revision)
        self.assertEqual(first.provider_state, "cancel_requested")
        self.assertEqual(second.provider_state, "cancel_requested")

    def test_unavailable_provider_keeps_effect_guard_after_worker_quiescence(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        self.provider.available = False
        state = self.coordinator.reconcile("effect-1", self.provider, 1)
        self.assertEqual(state.state, "reconcile_required")
        self.coordinator.mark_worker_quiescent("effect-1")
        state = self.coordinator.get("effect-1")
        self.assertFalse(state.worker_resources_held)
        self.assertTrue(state.effect_guard_held)
        self.assertFalse(self.coordinator.retry_permitted("effect-1"))

    def test_old_provider_revision_cannot_rewrite_pending_as_not_submitted(self):
        accepted = self.coordinator.submit("effect-1", self.provider, 0)
        stale = ProviderReceipt(
            "provider-A", "account-A", "effect-1", "idem-1",
            "sha256:request-v1", None, 0, "not_submitted", False, True, True,
        )
        with self.assertRaises(StaleProviderReceipt):
            self.coordinator.apply_receipt("effect-1", stale)
        self.assertEqual(self.coordinator.get("effect-1").provider_revision,
                         accepted.provider_revision)
        self.assertEqual(self.coordinator.get("effect-1").provider_state, "accepted")

    def test_same_revision_with_different_content_is_rejected(self):
        accepted = self.coordinator.submit("effect-1", self.provider, 0)
        forged = ProviderReceipt(
            "provider-A", "account-A", "effect-1", "idem-1",
            "sha256:request-v1", accepted.operation_id, accepted.provider_revision,
            "cancel_requested", False, False, True,
        )
        with self.assertRaises(StaleProviderReceipt):
            self.coordinator.apply_receipt("effect-1", forged)

    def test_duplicate_authoritative_receipt_clears_temporary_reconcile_overlay(self):
        accepted = self.coordinator.submit("effect-1", self.provider, 0)
        with self.coordinator.lock:
            self.coordinator.records["effect-1"].state = "reconcile_required"
        recovered = self.coordinator.apply_receipt("effect-1", accepted.last_receipt)
        self.assertEqual(recovered.state, "accepted")
        self.assertEqual(recovered.provider_revision, accepted.provider_revision)

    def test_untrusted_provider_and_account_scope_are_rejected_at_registration(self):
        with self.assertRaises(ProviderConflict):
            self.coordinator.register(make_intent(provider_id="provider-B"))
        with self.assertRaises(ProviderConflict):
            self.coordinator.register(make_intent(account_scope="account-B"))

    def test_tampered_provider_account_scope_is_rejected_in_receipt(self):
        accepted = self.coordinator.submit("effect-1", self.provider, 0)
        receipt = ProviderReceipt(
            accepted.last_receipt.provider_id, "account-B",
            accepted.last_receipt.effect_id, accepted.last_receipt.idempotency_key,
            accepted.last_receipt.request_digest, accepted.operation_id,
            accepted.provider_revision, "accepted", False, False, True,
        )
        with self.assertRaises(ProviderConflict):
            self.coordinator.apply_receipt("effect-1", receipt)

    def test_malformed_provider_status_type_fails_closed(self):
        forged = ProviderReceipt(
            "provider-A", "account-A", "effect-1", "idem-1",
            "sha256:request-v1", "op-1", 1, [], False, False, True,
        )
        with self.assertRaises(InvalidProviderReceipt):
            self.coordinator.apply_receipt("effect-1", forged)

    def test_non_authoritative_receipt_cannot_change_effect_state(self):
        forged = ProviderReceipt(
            "provider-A", "account-A", "effect-1", "idem-1",
            "sha256:request-v1", None, 0, "not_submitted", False, True, False,
        )
        with self.assertRaises(InvalidProviderReceipt):
            self.coordinator.apply_receipt("effect-1", forged)
        self.assertEqual(self.coordinator.get("effect-1").state, "intent_registered")

    def test_nonterminal_provider_state_cannot_claim_retry_safety(self):
        forged = ProviderReceipt(
            "provider-A", "account-A", "effect-1", "idem-1",
            "sha256:request-v1", "op-1", 1, "pending", False, True, True,
        )
        with self.assertRaises(InvalidProviderReceipt):
            self.coordinator.apply_receipt("effect-1", forged)

    def test_idempotency_key_reuse_with_changed_digest_is_rejected(self):
        self.provider.submit(self.intent, 0)
        altered = make_intent(request_digest="sha256:altered")
        with self.assertRaises(ProviderConflict):
            self.provider.submit(altered, 1)

    def test_queued_provider_submission_can_finish_after_worker_stop_until_dispatch_gate_closes(self):
        first = self.coordinator.submit("effect-1", self.provider, 0)
        self.coordinator.queue_provider_dispatch("effect-1", "queued-send-after-worker")
        self.coordinator.mark_worker_quiescent("effect-1")
        # The dispatch ID was committed before worker exit, so the broker may
        # finish it afterwards; provider idempotency prevents a second effect.
        second = self.coordinator.dispatch_queued_provider_request(
            "effect-1", self.provider, "queued-send-after-worker", 1
        )
        self.assertEqual(first.operation_id, second.operation_id)
        self.assertEqual(len(self.provider.operations), 1)
        self.assertTrue(second.worker_quiescent)
        self.assertTrue(second.effect_guard_held)
        self.coordinator.confirm_provider_dispatch_quiescent("effect-1", "dispatch-drained://queued")
        with self.assertRaises(UnsafeRetry):
            self.coordinator.submit("effect-1", self.provider, 2)
        self.assertEqual(len(self.provider.operations), 1)

    def test_retry_admission_requires_new_attempt_fence_effect_and_idempotency_key(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        failed = self.provider.settle_failure(
            self.intent, effect_occurred=False, retry_safe=True
        )
        self.coordinator.apply_receipt("effect-1", failed)
        self.coordinator.mark_worker_quiescent("effect-1")
        self.coordinator.confirm_provider_dispatch_quiescent("effect-1", "dispatch-drained://retry")
        next_intent = make_intent(
            attempt_id="attempt-2", fencing_token=2,
            effect_id="effect-2", idempotency_key="idem-2",
            request_digest="sha256:request-v2",
        )
        admitted = self.coordinator.admit_retry("effect-1", next_intent)
        self.assertEqual(admitted.intent.binding_key, next_intent.binding_key)
        with self.assertRaises(ProviderConflict):
            self.coordinator.admit_retry("effect-1", make_intent(
                attempt_id="attempt-2", fencing_token=2,
                effect_id="effect-1", idempotency_key="idem-2",
            ))
        with self.assertRaises(ProviderConflict):
            self.coordinator.admit_retry("effect-1", make_intent(
                attempt_id="attempt-2", fencing_token=1,
                effect_id="effect-3", idempotency_key="idem-3",
            ))

    def test_provider_registry_snapshot_restore_preserves_idempotency_mapping(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        restored = FakeAsyncProvider.restore(self.provider.snapshot())
        second = restored.submit(self.intent, 1)
        self.assertEqual(second.operation_id, self.coordinator.get("effect-1").operation_id)
        self.assertEqual(len(restored.operations), 1)

    def test_dispatch_gate_closes_admission_but_waits_for_inflight_send_to_finish(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        self.coordinator.queue_provider_dispatch("effect-1", "slow-send")
        self.coordinator.mark_worker_quiescent("effect-1")
        self.coordinator.begin_provider_dispatch("effect-1", "slow-send")

        with self.assertRaises(UnsafeRetry):
            self.coordinator.confirm_provider_dispatch_quiescent(
                "effect-1", "dispatch-drained://not-yet"
            )
        partially_closed = self.coordinator.get("effect-1")
        self.assertTrue(partially_closed.provider_dispatch_gate_closed)
        self.assertIn("slow-send", partially_closed.in_flight_dispatch_ids)
        with self.assertRaises(UnsafeRetry):
            self.coordinator.queue_provider_dispatch("effect-1", "late-send")
        with self.assertRaises(UnsafeRetry):
            self.coordinator.begin_provider_dispatch("effect-1", "slow-send")

        # The already-started network request may still return a provider ACK.
        provider_receipt = self.provider.submit(self.intent, 1)
        self.coordinator.complete_provider_dispatch("effect-1", "slow-send")
        self.coordinator.apply_receipt("effect-1", provider_receipt)
        drained = self.coordinator.confirm_provider_dispatch_quiescent(
            "effect-1", "dispatch-drained://verified-empty"
        )
        self.assertFalse(drained.in_flight_dispatch_ids)
        self.assertTrue(drained.provider_dispatch_gate_closed)
        self.assertTrue(drained.effect_guard_held)
        self.coordinator.apply_receipt("effect-1", self.provider.settle_success(self.intent))
        self.assertFalse(self.coordinator.get("effect-1").effect_guard_held)

    def test_terminal_provider_receipt_cannot_release_guard_while_dispatch_is_in_flight(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        self.coordinator.queue_provider_dispatch("effect-1", "slow-duplicate-send")
        self.coordinator.mark_worker_quiescent("effect-1")
        self.coordinator.begin_provider_dispatch("effect-1", "slow-duplicate-send")
        with self.assertRaises(UnsafeRetry):
            self.coordinator.confirm_provider_dispatch_quiescent(
                "effect-1", "dispatch-drained://premature"
            )
        # The provider may report terminal success while another local request
        # is still in-flight. The effect guard must remain until that call ends.
        terminal = self.provider.settle_success(self.intent)
        intermediate = self.coordinator.apply_receipt("effect-1", terminal)
        self.assertEqual(intermediate.provider_state, "succeeded")
        self.assertTrue(intermediate.effect_guard_held)
        self.assertFalse(self.coordinator.retry_permitted("effect-1"))

        self.coordinator.complete_provider_dispatch("effect-1", "slow-duplicate-send")
        final = self.coordinator.confirm_provider_dispatch_quiescent(
            "effect-1", "dispatch-drained://verified-empty"
        )
        self.assertFalse(final.effect_guard_held)
        self.assertFalse(final.in_flight_dispatch_ids)
        self.assertFalse(self.coordinator.retry_permitted("effect-1"))

    def test_dispatch_gate_cancels_queued_unsent_dispatches(self):
        self.coordinator.queue_provider_dispatch("effect-1", "unsent-A")
        self.coordinator.queue_provider_dispatch("effect-1", "unsent-B")
        self.coordinator.mark_worker_quiescent("effect-1")
        closed = self.coordinator.confirm_provider_dispatch_quiescent(
            "effect-1", "dispatch-gate://closed"
        )
        self.assertEqual(closed.queued_dispatch_ids, set())
        self.assertEqual(closed.cancelled_dispatch_ids, {"unsent-A", "unsent-B"})
        with self.assertRaises(UnsafeRetry):
            self.coordinator.begin_provider_dispatch("effect-1", "unsent-A")
        self.assertEqual(self.provider.operations, {})

    def test_dispatch_gate_cannot_close_before_worker_quiescence(self):
        with self.assertRaises(UnsafeRetry):
            self.coordinator.confirm_provider_dispatch_quiescent(
                "effect-1", "dispatch-drained://too-early"
            )
        self.assertFalse(self.coordinator.get("effect-1").provider_dispatch_gate_closed)

    def test_not_submitted_snapshot_does_not_release_guard_while_outbound_request_in_flight(self):
        not_submitted = self.provider.query(self.intent, 0)
        self.coordinator.apply_receipt("effect-1", not_submitted)
        self.coordinator.queue_provider_dispatch("effect-1", "queued-send-1")
        self.coordinator.mark_worker_quiescent("effect-1")
        self.assertTrue(self.coordinator.get("effect-1").effect_guard_held)
        self.assertFalse(self.coordinator.retry_permitted("effect-1"))

        # A request queued before worker exit may still begin and finish.
        accepted = self.coordinator.dispatch_queued_provider_request(
            "effect-1", self.provider, "queued-send-1", 1
        )
        self.assertEqual(accepted.provider_state, "accepted")
        self.coordinator.confirm_provider_dispatch_quiescent(
            "effect-1", "dispatch-drained://all-sends-finished"
        )
        self.assertTrue(self.coordinator.get("effect-1").effect_guard_held)
        self.assertFalse(self.coordinator.retry_permitted("effect-1"))

        self.coordinator.apply_receipt("effect-1", self.provider.settle_success(self.intent))
        final = self.coordinator.get("effect-1")
        self.assertEqual(final.provider_state, "succeeded")
        self.assertFalse(final.effect_guard_held)
        self.assertFalse(self.coordinator.retry_permitted("effect-1"))

    def test_dispatch_gate_evidence_is_required_and_cannot_be_rebound(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        self.coordinator.mark_worker_quiescent("effect-1")
        with self.assertRaises(ValueError):
            self.coordinator.confirm_provider_dispatch_quiescent("effect-1", "")
        self.coordinator.confirm_provider_dispatch_quiescent("effect-1", "dispatch-drained://one")
        with self.assertRaises(ProviderConflict):
            self.coordinator.confirm_provider_dispatch_quiescent("effect-1", "dispatch-drained://different")
        self.assertTrue(self.coordinator.get("effect-1").provider_dispatch_gate_closed)

    def test_dispatch_identifier_types_fail_closed_without_mutating_queue(self):
        for malformed in ([], {}, 1, True, ""):
            with self.subTest(dispatch_id=malformed):
                with self.assertRaises(ValueError):
                    self.coordinator.queue_provider_dispatch("effect-1", malformed)
                with self.assertRaises(ValueError):
                    self.coordinator.begin_provider_dispatch("effect-1", malformed)
                with self.assertRaises(ValueError):
                    self.coordinator.complete_provider_dispatch("effect-1", malformed)
        self.assertEqual(self.coordinator.get("effect-1").queued_dispatch_ids, set())
        self.assertEqual(self.coordinator.get("effect-1").in_flight_dispatch_ids, set())

    def test_effect_id_type_is_validated_on_receipt_query_and_cancel_paths(self):
        accepted = self.coordinator.submit("effect-1", self.provider, 0)
        self.assertEqual(accepted.provider_state, "accepted")
        for malformed in ([], {}, 1, True, ""):
            with self.subTest(effect_id=malformed):
                with self.assertRaises(ValueError):
                    self.coordinator.apply_receipt(malformed, accepted.last_receipt)
                with self.assertRaises(ValueError):
                    self.coordinator.reconcile(malformed, self.provider, 1)
                with self.assertRaises(ValueError):
                    self.coordinator.request_cancel(malformed, self.provider)
        self.assertEqual(self.coordinator.get("effect-1").provider_state, "accepted")
        self.assertEqual(self.provider.operations and len(self.provider.operations), 1)

    def test_effect_id_type_is_validated_before_dictionary_lookup(self):
        for malformed in ([], {}, 1, True, ""):
            with self.subTest(effect_id=malformed):
                with self.assertRaises(ValueError):
                    self.coordinator.queue_provider_dispatch(malformed, "dispatch")
                with self.assertRaises(ValueError):
                    self.coordinator.retry_permitted(malformed)
        self.assertEqual(self.coordinator.get("effect-1").state, "intent_registered")

    def test_inflight_dispatch_survives_coordinator_snapshot_restore(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        self.coordinator.queue_provider_dispatch("effect-1", "dispatch-survives-restart")
        self.coordinator.mark_worker_quiescent("effect-1")
        self.coordinator.begin_provider_dispatch("effect-1", "dispatch-survives-restart")
        restored = EffectCoordinator.restore(
            self.coordinator.snapshot(),
            trusted_provider_ids={"provider-A"},
            trusted_account_scopes={"account-A"},
        )
        with self.assertRaises(UnsafeRetry):
            restored.confirm_provider_dispatch_quiescent(
                "effect-1", "dispatch-drain://still-inflight"
            )
        state = restored.get("effect-1")
        self.assertTrue(state.provider_dispatch_gate_closed)
        self.assertEqual(state.in_flight_dispatch_ids, {"dispatch-survives-restart"})
        restored.complete_provider_dispatch("effect-1", "dispatch-survives-restart")
        drained = restored.confirm_provider_dispatch_quiescent(
            "effect-1", "dispatch-drain://after-recovery"
        )
        self.assertEqual(drained.in_flight_dispatch_ids, set())
        self.assertTrue(drained.provider_dispatch_gate_closed)

    def test_restore_requires_explicit_trusted_provider_and_account_allowlists(self):
        snapshot = self.coordinator.snapshot()
        with self.assertRaises(TypeError):
            EffectCoordinator.restore(snapshot)
        with self.assertRaises(ValueError):
            EffectCoordinator.restore(
                snapshot, trusted_provider_ids=set(), trusted_account_scopes={"account-A"}
            )
        with self.assertRaises(ValueError):
            EffectCoordinator.restore(
                snapshot, trusted_provider_ids={"provider-A"}, trusted_account_scopes=set()
            )

    def test_effect_coordinator_snapshot_restore_preserves_separate_holds(self):
        self.coordinator.submit("effect-1", self.provider, 0)
        self.coordinator.mark_worker_quiescent("effect-1")
        restored = EffectCoordinator.restore(
            self.coordinator.snapshot(),
            trusted_provider_ids={"provider-A"},
            trusted_account_scopes={"account-A"},
        )
        state = restored.get("effect-1")
        self.assertFalse(state.worker_resources_held)
        self.assertTrue(state.effect_guard_held)
        self.assertFalse(restored.retry_permitted("effect-1"))


if __name__ == "__main__":
    unittest.main()
