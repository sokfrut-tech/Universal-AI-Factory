"""Tests for the Desktop Operator trace conformance checker."""
import json
from pathlib import Path
import unittest

from desktop_operator_conformance import evaluate_trace


class TraceConformanceTests(unittest.TestCase):
    def test_corpus_cases(self):
        path = Path(__file__).resolve().parents[2] / "desktop-operator-0.1-trace-corpus.json"
        corpus = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(corpus["version"], "0.1")
        ids = [case["id"] for case in corpus["cases"]]
        self.assertEqual(len(ids), len(set(ids)))
        for case in corpus["cases"]:
            with self.subTest(case=case["id"]):
                self.assertEqual(evaluate_trace(case["events"]), case["expected_violations"])

    def test_unknown_event_is_rejected(self):
        self.assertEqual(evaluate_trace([{"kind": "execute_arbitrary_code"}]), ["E_UNKNOWN_EVENT"])

    def test_lease_expiry_does_not_allow_release(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "idempotency_class": "non_idempotent"},
            {"kind": "lease_expired", "attempt_id": "a1"},
            {"kind": "reservation_released", "attempt_id": "a1"},
        ]
        self.assertEqual(evaluate_trace(trace), ["E_UNSAFE_RESERVATION_RELEASE"])

    def test_success_needs_verifier(self):
        trace = [{"kind": "admitted", "attempt_id": "a1"}, {"kind": "task_succeeded", "attempt_id": "a1"}]
        self.assertEqual(evaluate_trace(trace), ["E_SUCCESS_WITHOUT_VERIFIER"])

if __name__ == "__main__":
    unittest.main()