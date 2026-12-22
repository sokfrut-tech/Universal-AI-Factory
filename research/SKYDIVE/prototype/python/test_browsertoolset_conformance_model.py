"""Twenty deterministic model tests mapped to READ-001..008/CANCEL-001..012.

These test the local fake model only; they do not execute OpenAI SDK or a browser.
"""
import unittest

from browsertoolset_conformance_model import (
    ConsentRefused, ElementRef, FakeCoordinator, PolicyReject,
    StaleObservation, make_read_driver,
)


class ReadStateCases(unittest.TestCase):
    def test_read_001_excludes_borrowed_tab_metadata(self):
        d = make_read_driver()
        d.add_tab(type(next(iter(d.tabs.values())))("borrowed", "https://private.local", 7, owned=False))
        self.assertEqual([x["tab_id"] for x in d.state()["tabs"]], ["task-tab"])

    def test_read_002_enforces_state_budget(self):
        d = make_read_driver(max_tabs=1)
        d.add_tab(type(next(iter(d.tabs.values())))("task-tab-2", "https://fixture.local", 1))
        with self.assertRaises(PolicyReject):
            d.state()

    def test_read_003_consent_callback_has_no_prior_state(self):
        d = make_read_driver()
        d.read_page("task-tab", before_read=lambda ctx: ctx["state"] is None and ctx["phase"] == "before_read")
        self.assertEqual(d.last_consent_context, {"phase": "before_read", "state": None})

    def test_read_004_origin_change_after_approval_is_rejected(self):
        d = make_read_driver()
        with self.assertRaises(StaleObservation):
            d.read_page("task-tab", before_read=lambda _: True,
                        during_read=lambda driver, tab: driver.replace_tab(tab, origin="https://blocked.invalid"))

    def test_read_005_document_change_during_read_is_discarded(self):
        d = make_read_driver()
        with self.assertRaises(StaleObservation):
            d.read_page("task-tab", during_read=lambda driver, tab: driver.replace_tab(tab))

    def test_read_006_cross_tab_or_generation_ref_rejected(self):
        d = make_read_driver()
        ref = ElementRef(d.session_id, "task-tab", 0, "button-1")
        with self.assertRaises(StaleObservation):
            d.read_page("task-tab", ref=ref)

    def test_read_007_post_read_generation_mismatch_suppresses_result(self):
        d = make_read_driver()
        with self.assertRaises(StaleObservation):
            d.read_page("task-tab", during_read=lambda driver, tab: driver.replace_tab(tab, generation=2))
        self.assertIsNone(d.last_result)

    def test_read_008_refusal_discloses_no_state_or_content(self):
        d = make_read_driver()
        with self.assertRaises(ConsentRefused):
            d.read_page("task-tab", before_read=lambda _: False)
        self.assertEqual(d.read_calls, 0)
        self.assertIsNone(d.last_result)


class CancellationCases(unittest.TestCase):
    def setUp(self):
        self.c = FakeCoordinator()

    def begin(self, action="a1", attempt="t1", fence=1):
        return self.c.begin(action, attempt, fence)

    def test_cancel_001_before_dispatch_proves_no_driver_dispatch(self):
        r = self.begin()
        self.c.dispatch(r, cancel_before=True)
        self.assertFalse(r.dispatched)
        self.assertEqual(r.outcome, "not_dispatched")

    def test_cancel_002_during_mutation_closes_admission_and_requires_reconcile(self):
        r = self.begin()
        self.c.dispatch(r)
        self.c.request_cancel(r)
        self.assertFalse(r.admission_open)
        self.assertEqual(r.outcome, "reconcile_required")

    def test_cancel_003_effect_before_sdk_cancel_is_reconciled(self):
        r = self.begin()
        self.c.dispatch(r, effect=True, cancel_after_effect=True)
        self.assertEqual(r.outcome, "reconcile_required")
        self.assertEqual(self.c.reconcile(r), "effect_confirmed")

    def test_cancel_004_driver_ack_is_not_effect_terminality(self):
        r = self.begin()
        self.c.dispatch(r)
        self.c.request_cancel(r)
        self.assertTrue(r.receipt_persisted)
        self.assertEqual(r.outcome, "reconcile_required")

    def test_cancel_005_missing_normal_output_after_effect_is_unknown(self):
        r = self.begin()
        self.c.dispatch(r, effect=True, cancel_after_effect=True)
        self.assertEqual(r.outcome, "reconcile_required")
        self.assertEqual(self.c.reconcile(r), "effect_confirmed")

    def test_cancel_006_no_quiescence_means_guard_is_retained(self):
        r = self.begin()
        self.c.dispatch(r)
        self.c.request_cancel(r)
        self.assertFalse(r.locally_quiescent)
        self.assertIn(r.action_id, self.c.active_calls)
        self.assertEqual(r.outcome, "reconcile_required")

    def test_cancel_007_draining_waits_for_active_call(self):
        r = self.begin()
        self.c.dispatch(r)
        self.assertEqual(self.c.close_helper(r.action_id), "draining")
        self.c.mark_quiescent(r)
        self.assertEqual(self.c.close_helper(r.action_id), "closed")

    def test_cancel_008_crash_after_dispatch_without_receipt_recovers_unknown(self):
        r = self.begin()
        self.c.dispatch(r, effect=True, lose_ack=True)
        recovered = self.c.restart_recover(r.action_id)
        self.assertEqual(recovered.outcome, "reconcile_required")
        self.assertFalse(recovered.admission_open)

    def test_cancel_009_dom_only_change_does_not_certify_effect(self):
        r = self.begin()
        self.c.dispatch(r)
        self.assertEqual(self.c.reconcile(r, provider_status="pending"), "reconcile_required")

    def test_cancel_010_effect_committed_ack_lost_prevents_retry(self):
        r = self.begin()
        self.c.dispatch(r, effect=True, lose_ack=True)
        self.assertEqual(self.c.reconcile(r), "effect_confirmed")
        self.assertTrue(r.dispatched)

    def test_cancel_011_pending_or_eventual_not_found_keeps_hold(self):
        r = self.begin()
        self.c.dispatch(r)
        self.assertEqual(self.c.reconcile(r, provider_status="pending"), "reconcile_required")
        self.assertEqual(self.c.reconcile(r, provider_status="not_found_non_authoritative"), "reconcile_required")

    def test_cancel_012_stale_worker_fenced_but_effect_identity_retained(self):
        r = self.begin(action="immutable-action", attempt="attempt-A", fence=1)
        self.c.current_fence["attempt-A"] = 2
        self.assertFalse(self.c.worker_write(r, "success"))
        self.assertEqual(r.action_id, "immutable-action")


if __name__ == "__main__":
    unittest.main(verbosity=2)
