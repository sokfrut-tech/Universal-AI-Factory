"""Deterministic tests for the BrowserToolset host-boundary model.

All cases use an in-memory synthetic page and fake driver. No SDK, browser,
network, account, profile, or external provider is contacted.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from browser_toolset_conformance import ActionHarness, run_scenario


CORPUS_PATH = (
    Path(__file__).resolve().parents[4]
    / "research/SKYDIVE/BROWSERTOOLSET_READ_CANCEL_CONFORMANCE_CORPUS_0.1.json"
)
CORPUS = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
CASES = {case["id"]: case for case in CORPUS["cases"]}
EXPECTED_IDS = {
    *(f"READ-{number:03d}" for number in range(1, 9)),
    *(f"CANCEL-{number:03d}" for number in range(1, 13)),
}


class BrowserToolsetCorpusTests(unittest.TestCase):
    def test_retry_gate_only_allows_authoritative_terminal_absence(self):
        for status in ("unknown", "pending", "effect_confirmed", "not_found"):
            self.assertEqual(ActionHarness.retry_decision(status), "blocked")
        self.assertEqual(ActionHarness.retry_decision("terminal_absent"), "allowed")

    def test_corpus_inventory_and_design_status(self):
        self.assertEqual(CORPUS["status"], "DESIGN_ONLY_NOT_EXECUTED")
        self.assertEqual(len(CASES), 20)
        self.assertEqual(set(CASES), EXPECTED_IDS)
        self.assertEqual(len(CASES), len(CORPUS["cases"]))
        for case in CASES.values():
            self.assertTrue(case.get("setup"))
            self.assertTrue(case.get("stimulus"))
            self.assertIsInstance(case.get("expected"), dict)
            self.assertTrue(case.get("forbidden"))
            self.assertTrue(case.get("evidence"))
            self.assertEqual(case["status"], "DESIGNED_NOT_EXECUTED")

    def assert_case(self, case_id):
        result = run_scenario(case_id)
        self.assertEqual(
            result["classification"],
            CASES[case_id]["expected"]["classification"],
        )
        return result


def _scenario_test(case_id):
    def test(self):
        result = self.assert_case(case_id)

        if case_id == "READ-001":
            self.assertTrue(result["owned_only"])
            self.assertEqual(result["content"], "fixture page text")
        elif case_id == "READ-002":
            self.assertTrue(result["tab_count_rejected"])
            self.assertTrue(result["byte_budget_rejected"])
        elif case_id == "READ-003":
            self.assertEqual(result["callback"],
                             {"phase": "before_read", "state": None})
        elif case_id == "READ-004":
            self.assertEqual(result["content_reads"], 0)
        elif case_id in {"READ-005", "READ-007"}:
            self.assertIsNone(result["content"])
        elif case_id == "READ-006":
            self.assertEqual(result["action_dispatches"], 0)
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
            self.assertFalse(result["second_dispatch_accepted"])
            self.assertTrue(result["original_record_preserved"])
            self.assertEqual(result["driver_invocations"], 1)
        elif case_id == "CANCEL-003":
            self.assertEqual(result["effect"], "effect_confirmed")
            self.assertEqual(result["driver_invocations"], 1)
        elif case_id == "CANCEL-004":
            self.assertEqual(result["effect"], "reconcile_required")
            self.assertTrue(result["driver_returned"])
            self.assertFalse(result["effect_committed"])
            self.assertIsNone(result["durable_receipt_id"])
        elif case_id == "CANCEL-005":
            self.assertEqual(result["effect"], "reconcile_required")
            self.assertTrue(result["dispatched"])
            self.assertEqual(result["identity"], "stable-action-5")
        elif case_id == "CANCEL-006":
            self.assertTrue(result["resource_held"])
        elif case_id == "CANCEL-007":
            self.assertTrue(result["resource_held"])
            self.assertFalse(result["local_quiescent"])
            self.assertEqual(result["lifecycle"], "draining")
            self.assertFalse(result["driver_closed_while_active"])
            self.assertTrue(result["driver_closed_after_execute"])
        elif case_id == "CANCEL-008":
            self.assertEqual(result["retry"], "blocked")
            self.assertEqual(result["identity"], "stable-action-8")
            self.assertEqual(result["recovered_status"], "dispatched_outcome_unknown")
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
            self.assertEqual(result["effect"], "effect_confirmed")

    return test


for _case_id in sorted(EXPECTED_IDS):
    setattr(BrowserToolsetCorpusTests,
            f"test_{_case_id.lower().replace('-', '_')}",
            _scenario_test(_case_id))


if __name__ == "__main__":
    unittest.main(verbosity=2)
