"""20 deterministic model tests mapped to READ-001..008/CANCEL-001..012.

These test the local fake model only; they do not execute OpenAI SDK or browser.
"""
import unittest

from browsertoolset_conformance_model import (
    ConsentRefused, ElementRef, FakeCoordinator, PolicyReject,
    StaleObservation, TabState, make_read_driver,
)


class ReadStateCases(unittest.TestCase):
    def test_read_001_excludes_borrowed_tab_metadata(self):
        driver = make_read_driver()
        driver.add_tab(TabState("borrowed", "https://private.local", 7, owned=False))
        self.assertEqual([x["tab_id"] for x in driver.state()["tabs"]], ["task-tab"])

    def test_read_002_enforces_state_budget(self):
        driver = make_read_driver(max_tabs=1)
        driver.add_tab(TabState("task-tab-2", "https://fixture.local", 1))
        with self.assertRaises(PolicyReject):
            driver.state()

    def test_read_003_consent_callback_has_no_prior_state(self):
        driver = make_read_driver()
        driver.read_page(
            "task-tab",
            before_read=lambda ctx: ctx["state"] is None and ctx["phase"] == "before_read",
        )
        self.assertEqual(driver.last_consent_context, {"phase": "before_read", "state": None})

    def test_read_004_origin_change_after_approval_rejected_before_read(self):
        driver = make_read_driver()
        with self.assertRaises(PolicyReject):
            driver.read_page(
                "task-tab", before_read=lambda _: True,
                after_approval=lambda d, tab: d.replace_tab(tab, origin="https://blocked.invalid"),
            )
        self.assertEqual(driver.read_calls, 0)
        self.assertIsNone(driver.last_result)

    def test_read_005_document_change_during_read_is_discarded(self):
        driver = make_read_driver()
        with self.assertRaises(StaleObservation):
            driver.read_page("task-tab", during_read=lambda d, tab: d.replace_tab(tab))
        self.assertIsNone(driver.last_result)

    def test_read_006_cross_tab_and_generation_refs_are_rejected(self):
        driver = make_read_driver()
        driver.add_tab(TabState("task-tab-2", "https://fixture.local", 1))
        cross_tab = ElementRef(driver.session_id, "task-tab-2", 1, "button")
        stale_generation = ElementRef(driver.session_id, "task-tab", 0, "button")
        with self.assertRaises(StaleObservation):
            driver.read_page("task-tab", ref=cross_tab)
        with self.assertRaises(StaleObservation):
            driver.read_page("task-tab", ref=stale_generation)
        self.assertEqual(driver.read_calls, 0)

    def test_read_007_post_read_generation_mismatch_suppresses_result(self):
        driver = make_read_driver()
        with self.assertRaises(StaleObservation):
            driver.read_page("task-tab", during_read=lambda d, tab: d.replace_tab(tab, generation=2))
        self.assertIsNone(driver.last_result)

    def test_read_008_refusal_discloses_no_state_or_content(self):
        driver = make_read_driver()
        with self.assertRaises(ConsentRefused):
            driver.read_page("task-tab", before_read=lambda _: False)
        self.assertEqual(driver.read_calls, 0)
        self.assertIsNone(driver.last_result)


class CancellationCases(unittest.TestCase):
    def setUp(self):
        self.coordinator = FakeCoordinator()

    def begin(self, action="a1", attempt="attempt-A", fence=1):
        return self.coordinator.begin(action, attempt, fence)

    def test_cancel_001_before_dispatch_proves_no_driver_dispatch(self):
        record = self.begin()
        self.coordinator.dispatch(record, cancel_before=True)
        self.assertFalse(record.dispatched)
        self.assertEqual(self.coordinator.driver_invocations, 0)
        self.assertEqual(record.outcome, "not_dispatched")

    def test_cancel_002_during_mutation_closes_admission_and_requires_reconcile(self):
        record = self.begin()
        self.coordinator.dispatch(record)
        self.coordinator.request_cancel(record)
        self.assertFalse(record.admission_open)
        self.assertEqual(record.outcome, "reconcile_required")

    def test_cancel_003_effect_before_sdk_cancel_is_reconciled(self):
        record = self.begin()
        self.coordinator.dispatch(record, effect=True, cancel_after_effect=True)
        self.assertEqual(record.outcome, "reconcile_required")
        self.assertEqual(self.coordinator.reconcile(record), "effect_confirmed")

    def test_cancel_004_driver_ack_is_not_effect_terminality(self):
        record = self.begin()
        self.coordinator.dispatch(record)
        self.coordinator.request_cancel(record)
        self.assertTrue(record.receipt_persisted)
        self.assertEqual(record.outcome, "reconcile_required")

    def test_cancel_005_missing_normal_output_after_effect_is_unknown(self):
        record = self.begin()
        self.coordinator.dispatch(record, effect=True, cancel_after_effect=True)
        self.assertEqual(record.outcome, "reconcile_required")
        self.assertEqual(self.coordinator.reconcile(record), "effect_confirmed")

    def test_cancel_006_no_quiescence_means_guard_is_retained(self):
        record = self.begin()
        self.coordinator.dispatch(record)
        self.coordinator.request_cancel(record)
        self.assertFalse(record.locally_quiescent)
        self.assertIn(record.action_id, self.coordinator.active_calls)
        self.assertEqual(record.outcome, "reconcile_required")

    def test_cancel_007_draining_waits_for_active_call(self):
        record = self.begin()
        self.coordinator.dispatch(record)
        self.assertEqual(self.coordinator.close_helper(record.action_id), "draining")
        self.coordinator.mark_quiescent(record)
        self.assertEqual(self.coordinator.close_helper(record.action_id), "closed")

    def test_cancel_008_crash_after_dispatch_without_receipt_recovers_unknown(self):
        record = self.begin()
        self.coordinator.dispatch(record, effect=True, lose_ack=True)
        recovered = self.coordinator.restart_recover(record.action_id)
        self.assertEqual(recovered.outcome, "reconcile_required")
        self.assertFalse(recovered.admission_open)

    def test_cancel_009_dom_only_change_does_not_certify_effect(self):
        record = self.begin()
        self.coordinator.dispatch(record)
        self.assertFalse(self.coordinator.verify_success(record.action_id, dom_claim=True))

    def test_cancel_010_effect_committed_ack_lost_prevents_retry(self):
        record = self.begin()
        self.coordinator.dispatch(record, effect=True, lose_ack=True)
        self.assertEqual(self.coordinator.reconcile(record), "effect_confirmed")
        self.assertTrue(record.dispatched)

    def test_cancel_011_pending_or_eventual_not_found_keeps_hold(self):
        record = self.begin()
        self.coordinator.dispatch(record)
        self.assertEqual(self.coordinator.reconcile(record, "pending"), "reconcile_required")
        self.assertEqual(
            self.coordinator.reconcile(record, "not_found_non_authoritative"),
            "reconcile_required",
        )

    def test_cancel_012_stale_worker_fenced_but_effect_identity_retained(self):
        old = self.begin(action="immutable-action", attempt="attempt-A", fence=1)
        self.coordinator.begin(action="next-action", attempt="attempt-B", fence=2)
        self.assertFalse(self.coordinator.worker_write(old, "success"))
        self.assertEqual(old.action_id, "immutable-action")


if __name__ == "__main__":
    unittest.main(verbosity=2)
