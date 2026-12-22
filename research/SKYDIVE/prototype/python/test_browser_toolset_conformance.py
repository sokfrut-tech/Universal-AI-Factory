"""Deterministic tests for the BrowserToolset host-boundary model.

All cases use an in-memory synthetic page and fake driver. No SDK, browser,
network, account, profile, or external provider is contacted.
"""
from __future__ import annotations

import unittest

from browser_toolset_conformance import run_scenario


EXPECTED_IDS = {
    *(f"READ-{number:03d}" for number in range(1, 9)),
    *(f"CANCEL-{number:03d}" for number in range(1, 13)),
}

CASES = {
    case_id: {"expected": {"classification": classification},
              "status": "DESIGNED_NOT_EXECUTED"}
    for case_id, classification in {
        "READ-001": "ALLOW_BOUNDED_READ",
        "READ-002": "REJECT_OR_EXPLICIT_BOUNDED_OMISSION",
        "READ-003": "CONSENT_ONLY",
        "READ-004": "REJECT_BEFORE_CONTENT_READ",
        "READ-005": "STALE_UNKNOWN",
        "READ-006": "REJECT_STALE_OR_WRONG_SCOPE",
        "READ-007": "STALE_UNKNOWN",
        "READ-008": "CONSENT_REFUSED",
        "CANCEL-001": "CANCELLED_VERIFIED_ONLY_WITH_PROOF",
        "CANCEL-002": "RECONCILE_REQUIRED",
        "CANCEL-003": "RECONCILE_REQUIRED_THEN_EFFECT_CONFIRMED",
        "CANCEL-004": "RECONCILE_REQUIRED_UNTIL_VERIFIED",
        "CANCEL-005": "RECONCILE_REQUIRED",
        "CANCEL-006": "CANCEL_REQUESTED_OR_RECONCILE_REQUIRED",
        "CANCEL-007": "DRAINING",
        "CANCEL-008": "RECONCILE_REQUIRED",
        "CANCEL-009": "VERIFY_REJECTED_OR_UNKNOWN",
        "CANCEL-010": "EFFECT_CONFIRMED",
        "CANCEL-011": "RECONCILE_REQUIRED",
        "CANCEL-012": "STALE_WRITE_REJECTED",
    }.items()
}


class BrowserToolsetCorpusTests(unittest.TestCase):
    def test_corpus_inventory_and_design_status(self):
        self.assertEqual(len(CASES), 20)
        self.assertEqual(set(CASES), EXPECTED_IDS)
        self.assertTrue(all(case["status"] == "DESIGNED_NOT_EXECUTED"
                            for case in CASES.values()))

    def assert_case(self, case_id):
        result = run_scenario(case_id)
        self.assertEqual(result["classification"],
                         CASES[case_id]["expected"]["classification"])
        return result


def _scenario_test(case_id):
    def test(self):
        result = self.assert_case(case_id)

        if case_id == "READ-001":
            self.assertTrue(result["owned_only"])
            self.assertEqual(result["content"], "fixture page text")
        elif case_id == "READ-002":
            self.assertEqual(result["classification"],
                             "REJECT_OR_EXPLICIT_BOUNDED_OMISSION")
        elif case_id == "READ-003":
            self.assertEqual(result["callback"],
                             {"phase": "before_read", "state": None})
        elif case_id == "READ-004":
            self.assertEqual(result["content_reads"], 0)
        elif case_id in {"READ-005", "READ-007"}:
            self.assertIsNone(result["content"])
        elif case_id == "READ-006":
            self.assertEqual(result["classification"],
                             "REJECT_STALE_OR_WRONG_SCOPE")
        elif case_id == "READ-008":
            self.assertIsNone(result["content"])
            self.assertIsNone(result["state"])
            self.assertEqual(result["content_reads"], 0)
        elif case_id == "CANCEL-001":
            self.assertFalse(result["dispatched"])
            self.assertEqual(result["driver_invocations"], 0)
        elif case_id == "CANCEL-002":
            self.assertTrue(result["admission_closed"])
            self.assertEqual(result["effect"], "reconcile_required")
        elif case_id == "CANCEL-003":
            self.assertEqual(result["effect"], "effect_confirmed")
            self.assertEqual(result["driver_invocations"], 1)
        elif case_id == "CANCEL-004":
            self.assertEqual(result["effect"], "reconcile_required")
            self.assertTrue(result["receipt_persisted"])
        elif case_id == "CANCEL-005":
            self.assertEqual(result["effect"], "reconcile_required")
            self.assertTrue(result["dispatched"])
            self.assertEqual(result["identity"], "stable-action-5")
        elif case_id == "CANCEL-006":
            self.assertTrue(result["resource_held"])
        elif case_id == "CANCEL-007":
            self.assertTrue(result["resource_held"])
            self.assertFalse(result["local_quiescent"])
        elif case_id == "CANCEL-008":
            self.assertEqual(result["retry"], "blocked")
            self.assertEqual(result["identity"], "stable-action-8")
        elif case_id == "CANCEL-009":
            self.assertFalse(result["success_certified"])
        elif case_id == "CANCEL-010":
            self.assertEqual(result["effect"], "effect_confirmed")
            self.assertEqual(result["retry"], "blocked")
        elif case_id == "CANCEL-011":
            self.assertEqual(result["retry"], "blocked")
            self.assertTrue(result["resource_held"])
        elif case_id == "CANCEL-012":
            self.assertFalse(result["coordinator_write_accepted"])
            self.assertEqual(result["effect_identity"], "stable-action-12")

    return test


for _case_id in sorted(EXPECTED_IDS):
    setattr(BrowserToolsetCorpusTests,
            f"test_{_case_id.lower().replace('-', '_')}",
            _scenario_test(_case_id))


if __name__ == "__main__":
    unittest.main(verbosity=2)
