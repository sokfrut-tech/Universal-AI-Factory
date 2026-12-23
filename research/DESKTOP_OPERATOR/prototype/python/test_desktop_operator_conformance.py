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
                self.assertEqual(evaluate_trace(case["events"], trusted_verifier_ids={"verifier-test"}, trusted_supervisor_ids={"supervisor-test", "supervisor-other"}), case["expected_violations"])

    def test_unknown_event_is_rejected(self):
        self.assertEqual(evaluate_trace([{"kind": "execute_arbitrary_code"}]), ["E_UNKNOWN_EVENT"])

    def test_lease_expiry_does_not_allow_release(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 301, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 301, "idempotency_class": "non_idempotent",
             "target_unique": True, "in_scope": True, "approval_valid": True},
            {"kind": "lease_expired", "attempt_id": "a1", "fencing_token": 301},
            {"kind": "reservation_released", "attempt_id": "a1", "fencing_token": 301, "reservation_id": "res-a1"},
        ]
        self.assertEqual(evaluate_trace(trace, trusted_verifier_ids={"verifier-test"}, trusted_supervisor_ids={"supervisor-test"}), ["E_UNSAFE_RESERVATION_RELEASE"])

    def test_action_dispatch_requires_explicit_target_scope_and_approval(self):
        base = {"kind": "action_dispatched", "attempt_id": "a1", "request_id": "r1",
                "idempotency_class": "read_only", "fencing_token": 301}
        for field, code in (("target_unique", "E_AMBIGUOUS_TARGET"),
                            ("in_scope", "E_OUT_OF_SCOPE_ACTION"),
                            ("approval_valid", "E_INVALID_APPROVAL")):
            event = dict(base, target_unique=True, in_scope=True, approval_valid=True)
            event.pop(field)
            self.assertEqual(evaluate_trace([{"kind": "admitted", "attempt_id": "a1", "fencing_token": 301, "reservation_id": "res-a1"}, event]), [code])

    def test_success_requires_dispatch_before_verifier(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 301, "reservation_id": "res-a1"},
            {"kind": "verifier_postcondition_passed", "attempt_id": "a1", "fencing_token": 301,
             "verifier_id": "verifier-test", "evidence_ref": "evidence://unit/pre-dispatch"},
            {"kind": "task_succeeded", "attempt_id": "a1", "fencing_token": 301},
        ]
        self.assertEqual(
            evaluate_trace(trace, trusted_verifier_ids={"verifier-test"}),
            ["E_SUCCESS_WITHOUT_VERIFIER"],
        )

    def test_valid_dispatch_then_verifier_can_succeed(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 301, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 301, "request_id": "r1",
             "idempotency_class": "read_only", "target_unique": True,
             "in_scope": True, "approval_valid": True},
            {"kind": "verifier_postcondition_passed", "attempt_id": "a1", "fencing_token": 301,
             "verifier_id": "verifier-test", "evidence_ref": "evidence://unit/postcondition"},
            {"kind": "task_succeeded", "attempt_id": "a1", "fencing_token": 301},
        ]
        self.assertEqual(evaluate_trace(trace, trusted_verifier_ids={"verifier-test"}), [])

    def test_events_before_admission_are_rejected(self):
        self.assertEqual(evaluate_trace([{"kind": "task_succeeded", "attempt_id": "a1",
                                          "fencing_token": 1}]), ["E_EVENT_WITHOUT_ADMISSION"])

    def test_new_attempt_is_not_activated_before_old_attempt_reconciliation(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 501, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 501,
             "request_id": "r1", "idempotency_class": "non_idempotent",
             "target_unique": True, "in_scope": True, "approval_valid": True},
            {"kind": "admitted", "attempt_id": "a2", "fencing_token": 502, "reservation_id": "res-a2"},
            {"kind": "action_dispatched", "attempt_id": "a2", "fencing_token": 502,
             "request_id": "r2", "idempotency_class": "read_only",
             "target_unique": True, "in_scope": True, "approval_valid": True},
        ]
        self.assertEqual(evaluate_trace(trace), [
            "E_NEW_ATTEMPT_BEFORE_RECONCILIATION", "E_STALE_ATTEMPT"
        ])

    def test_stale_fencing_token_cannot_dispatch(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 401, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 400,
             "request_id": "stale", "idempotency_class": "read_only",
             "target_unique": True, "in_scope": True, "approval_valid": True},
        ]
        self.assertEqual(evaluate_trace(trace), ["E_STALE_FENCING_TOKEN"])

    def test_reservation_release_must_match_exact_reservation(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 402, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 402,
             "request_id": "r1", "idempotency_class": "read_only",
             "target_unique": True, "in_scope": True, "approval_valid": True},
            {"kind": "worker_started", "attempt_id": "a1", "fencing_token": 402,
             "supervisor_id": "supervisor-test", "worker_identity": "worker-a"},
            {"kind": "adapter_quiescent", "attempt_id": "a1", "fencing_token": 402, "confirmed": True,
             "supervisor_id": "supervisor-test", "worker_identity": "worker-a",
             "evidence_ref": "supervisor-evidence://unit"},
            {"kind": "reservation_released", "attempt_id": "a1", "fencing_token": 402, "reservation_id": "res-other"},
        ]
        self.assertEqual(evaluate_trace(trace, trusted_supervisor_ids={"supervisor-test"}), ["E_RESERVATION_ID_MISMATCH"])

    def test_untrusted_verifier_cannot_reconcile_side_effect(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 601, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 601,
             "request_id": "r1", "idempotency_class": "non_idempotent",
             "target_unique": True, "in_scope": True, "approval_valid": True},
            {"kind": "worker_started", "attempt_id": "a1", "fencing_token": 601,
             "supervisor_id": "supervisor-test", "worker_identity": "worker-a"},
            {"kind": "verifier_side_effect_absent", "attempt_id": "a1", "fencing_token": 601,
             "verifier_id": "untrusted", "evidence_ref": "evidence://fake"},
            {"kind": "adapter_quiescent", "attempt_id": "a1", "fencing_token": 601,
             "confirmed": True, "supervisor_id": "supervisor-test", "worker_identity": "worker-a",
             "evidence_ref": "supervisor://ok"},
            {"kind": "retry_dispatched", "attempt_id": "a1", "fencing_token": 601},
        ]
        self.assertEqual(evaluate_trace(trace, trusted_supervisor_ids={"supervisor-test"}),
                         ["E_UNTRUSTED_VERIFIER", "E_UNSAFE_RETRY"])

    def test_untrusted_supervisor_cannot_confirm_quiescence(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 602, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 602,
             "request_id": "r1", "idempotency_class": "non_idempotent",
             "target_unique": True, "in_scope": True, "approval_valid": True},
            {"kind": "adapter_quiescent", "attempt_id": "a1", "fencing_token": 602,
             "confirmed": True, "supervisor_id": "untrusted", "worker_identity": "worker-a",
             "evidence_ref": "supervisor://fake"},
            {"kind": "verifier_side_effect_absent", "attempt_id": "a1", "fencing_token": 602,
             "verifier_id": "verifier-test", "evidence_ref": "evidence://unit/absent"},
            {"kind": "retry_dispatched", "attempt_id": "a1", "fencing_token": 602},
        ]
        self.assertEqual(evaluate_trace(trace, trusted_verifier_ids={"verifier-test"}),
                         ["E_UNTRUSTED_SUPERVISOR", "E_SIDE_EFFECT_CHECK_BEFORE_QUIESCENCE", "E_UNSAFE_RETRY"])

    def test_exact_event_replay_is_idempotent(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 801, "reservation_id": "res-a1", "event_id": "e1", "sequence": 1},
            {"kind": "task_succeeded", "attempt_id": "a1", "fencing_token": 801, "event_id": "e2", "sequence": 2},
            {"kind": "task_succeeded", "attempt_id": "a1", "fencing_token": 801, "event_id": "e2", "sequence": 2},
        ]
        self.assertEqual(evaluate_trace(trace), ["E_SUCCESS_WITHOUT_VERIFIER"])

    def test_conflicting_event_replay_is_rejected(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 802, "reservation_id": "res-a1", "event_id": "e1", "sequence": 1},
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 802, "reservation_id": "res-a1", "event_id": "e1", "sequence": 1, "tampered": True},
        ]
        self.assertEqual(evaluate_trace(trace), ["E_EVENT_ID_CONFLICT"])

    def test_supervisor_must_match_started_worker_identity(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 803, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 803, "request_id": "r1",
             "idempotency_class": "non_idempotent", "target_unique": True, "in_scope": True, "approval_valid": True},
            {"kind": "worker_started", "attempt_id": "a1", "fencing_token": 803,
             "supervisor_id": "supervisor-test", "worker_identity": "worker-A"},
            {"kind": "adapter_quiescent", "attempt_id": "a1", "fencing_token": 803, "confirmed": True,
             "supervisor_id": "supervisor-test", "worker_identity": "worker-B", "evidence_ref": "supervisor://wrong-worker"},
        ]
        self.assertEqual(evaluate_trace(trace, trusted_supervisor_ids={"supervisor-test"}),
                         ["E_SUPERVISOR_WORKER_MISMATCH"])

    def test_mixed_legacy_and_versioned_envelopes_are_rejected(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 804, "reservation_id": "res-a1",
             "event_id": "e1", "sequence": 1},
            {"kind": "task_succeeded", "attempt_id": "a1", "fencing_token": 804},
        ]
        self.assertEqual(evaluate_trace(trace), ["E_INVALID_EVENT_ENVELOPE"])

    def test_success_needs_verifier(self):
        trace = [{"kind": "admitted", "attempt_id": "a1", "fencing_token": 301, "reservation_id": "res-a1"}, {"kind": "task_succeeded", "attempt_id": "a1", "fencing_token": 301}]
        self.assertEqual(evaluate_trace(trace), ["E_SUCCESS_WITHOUT_VERIFIER"])


    def test_boolean_fencing_token_is_rejected_even_when_current_token_is_one(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 1, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": True,
             "request_id": "r1", "idempotency_class": "read_only",
             "target_unique": True, "in_scope": True, "approval_valid": True},
        ]
        self.assertEqual(evaluate_trace(trace), ["E_STALE_FENCING_TOKEN"])

    def test_new_attempt_requires_exact_reservation_release(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 901, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 901, "request_id": "r1",
             "idempotency_class": "read_only", "target_unique": True, "in_scope": True, "approval_valid": True},
            {"kind": "worker_started", "attempt_id": "a1", "fencing_token": 901,
             "supervisor_id": "supervisor-test", "worker_identity": "worker-a"},
            {"kind": "adapter_quiescent", "attempt_id": "a1", "fencing_token": 901, "confirmed": True,
             "supervisor_id": "supervisor-test", "worker_identity": "worker-a", "evidence_ref": "q://a"},
            {"kind": "verifier_side_effect_absent", "attempt_id": "a1", "fencing_token": 901,
             "verifier_id": "verifier-test", "evidence_ref": "effect://absent"},
            {"kind": "admitted", "attempt_id": "a2", "fencing_token": 902, "reservation_id": "res-a2"},
        ]
        self.assertEqual(evaluate_trace(trace, trusted_verifier_ids={"verifier-test"},
                                         trusted_supervisor_ids={"supervisor-test"}),
                         ["E_NEW_ATTEMPT_BEFORE_RECONCILIATION"])

    def test_new_attempt_after_exact_release_is_allowed(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 911, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 911, "request_id": "r1",
             "idempotency_class": "read_only", "target_unique": True, "in_scope": True, "approval_valid": True},
            {"kind": "worker_started", "attempt_id": "a1", "fencing_token": 911,
             "supervisor_id": "supervisor-test", "worker_identity": "worker-a"},
            {"kind": "adapter_quiescent", "attempt_id": "a1", "fencing_token": 911, "confirmed": True,
             "supervisor_id": "supervisor-test", "worker_identity": "worker-a", "evidence_ref": "q://a"},
            {"kind": "verifier_side_effect_absent", "attempt_id": "a1", "fencing_token": 911,
             "verifier_id": "verifier-test", "evidence_ref": "effect://absent"},
            {"kind": "reservation_released", "attempt_id": "a1", "fencing_token": 911, "reservation_id": "res-a1"},
            {"kind": "admitted", "attempt_id": "a2", "fencing_token": 912, "reservation_id": "res-a2"},
        ]
        self.assertEqual(evaluate_trace(trace, trusted_verifier_ids={"verifier-test"},
                                         trusted_supervisor_ids={"supervisor-test"}), [])


    def test_action_cannot_dispatch_after_reservation_release(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 1001, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 1001, "request_id": "r1",
             "idempotency_class": "non_idempotent", "target_unique": True, "in_scope": True, "approval_valid": True},
            {"kind": "worker_started", "attempt_id": "a1", "fencing_token": 1001,
             "supervisor_id": "supervisor-test", "worker_identity": "worker-a"},
            {"kind": "adapter_quiescent", "attempt_id": "a1", "fencing_token": 1001, "confirmed": True,
             "supervisor_id": "supervisor-test", "worker_identity": "worker-a", "evidence_ref": "q://a"},
            {"kind": "verifier_side_effect_absent", "attempt_id": "a1", "fencing_token": 1001,
             "verifier_id": "verifier-test", "evidence_ref": "effect://absent"},
            {"kind": "reservation_released", "attempt_id": "a1", "fencing_token": 1001, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 1001, "request_id": "r2",
             "idempotency_class": "read_only", "target_unique": True, "in_scope": True, "approval_valid": True},
        ]
        self.assertEqual(evaluate_trace(trace, trusted_verifier_ids={"verifier-test"},
                                         trusted_supervisor_ids={"supervisor-test"}),
                         ["E_ACTION_AFTER_RESERVATION_RELEASE"])

    def test_no_action_after_task_success(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 1002, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 1002, "request_id": "r1",
             "idempotency_class": "read_only", "target_unique": True, "in_scope": True, "approval_valid": True},
            {"kind": "verifier_postcondition_passed", "attempt_id": "a1", "fencing_token": 1002,
             "verifier_id": "verifier-test", "evidence_ref": "postcondition://passed"},
            {"kind": "task_succeeded", "attempt_id": "a1", "fencing_token": 1002},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 1002, "request_id": "r2",
             "idempotency_class": "read_only", "target_unique": True, "in_scope": True, "approval_valid": True},
        ]
        self.assertEqual(evaluate_trace(trace, trusted_verifier_ids={"verifier-test"}),
                         ["E_EVENT_AFTER_TASK_SUCCESS"])

    def test_duplicate_reservation_release_is_rejected(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 1003, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 1003, "request_id": "r1",
             "idempotency_class": "read_only", "target_unique": True, "in_scope": True, "approval_valid": True},
            {"kind": "worker_started", "attempt_id": "a1", "fencing_token": 1003,
             "supervisor_id": "supervisor-test", "worker_identity": "worker-a"},
            {"kind": "adapter_quiescent", "attempt_id": "a1", "fencing_token": 1003, "confirmed": True,
             "supervisor_id": "supervisor-test", "worker_identity": "worker-a", "evidence_ref": "q://a"},
            {"kind": "verifier_side_effect_absent", "attempt_id": "a1", "fencing_token": 1003,
             "verifier_id": "verifier-test", "evidence_ref": "effect://absent"},
            {"kind": "reservation_released", "attempt_id": "a1", "fencing_token": 1003, "reservation_id": "res-a1"},
            {"kind": "reservation_released", "attempt_id": "a1", "fencing_token": 1003, "reservation_id": "res-a1"},
        ]
        self.assertEqual(evaluate_trace(trace, trusted_verifier_ids={"verifier-test"},
                                         trusted_supervisor_ids={"supervisor-test"}),
                         ["E_DUPLICATE_RESERVATION_RELEASE"])


    def test_malformed_kind_and_request_id_types_fail_closed(self):
        self.assertEqual(evaluate_trace([{"kind": []}]), ["E_UNKNOWN_EVENT"])
        self.assertEqual(evaluate_trace([{"kind": {}}]), ["E_UNKNOWN_EVENT"])
        admitted = {"kind": "admitted", "attempt_id": "a1", "fencing_token": 1101,
                    "reservation_id": "res-a1"}
        base = {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 1101,
                "idempotency_class": "read_only", "target_unique": True,
                "in_scope": True, "approval_valid": True}
        for invalid_request_id in ([], {}, 7, True, ""):
            with self.subTest(request_id=invalid_request_id):
                event = dict(base, request_id=invalid_request_id)
                self.assertEqual(evaluate_trace([admitted, event]), ["E_INVALID_REQUEST_ID"])

    def test_side_effect_absence_requires_quiescence_first(self):
        trace = [
            {"kind": "admitted", "attempt_id": "a1", "fencing_token": 1004, "reservation_id": "res-a1"},
            {"kind": "action_dispatched", "attempt_id": "a1", "fencing_token": 1004, "request_id": "r1",
             "idempotency_class": "non_idempotent", "target_unique": True, "in_scope": True, "approval_valid": True},
            {"kind": "verifier_side_effect_absent", "attempt_id": "a1", "fencing_token": 1004,
             "verifier_id": "verifier-test", "evidence_ref": "effect://too-early"},
        ]
        self.assertEqual(evaluate_trace(trace, trusted_verifier_ids={"verifier-test"}),
                         ["E_SIDE_EFFECT_CHECK_BEFORE_QUIESCENCE"])

if __name__ == "__main__":
    unittest.main()