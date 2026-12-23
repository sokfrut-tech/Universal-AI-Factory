"""Deterministic trace conformance checker for Desktop Operator contract 0.1.

Research-only observer: it never controls a desktop or executes adapter actions.
"""
from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping

ALLOWED_EVENTS = {
    "admitted", "worker_started", "action_dispatched", "action_acknowledged", "action_rejected",
    "cancel_requested", "adapter_cancel_acknowledged", "adapter_quiescent",
    "lease_expired", "verifier_side_effect_absent", "verifier_side_effect_present",
    "verifier_postcondition_passed", "verifier_postcondition_failed",
    "retry_dispatched", "response_received", "reservation_released",
    "task_succeeded", "reconcile_required", "user_takeover",
    "capability_expanded_by_observation", "ambiguous_target_dispatched",
    "out_of_scope_action_dispatched", "expired_approval_dispatched",
}

def evaluate_trace(
    events: Iterable[Mapping[str, object]],
    trusted_verifier_ids: Collection[str] = (),
    trusted_supervisor_ids: Collection[str] = (),
) -> list[str]:
    """Return stable violation codes in trace order; an empty list means pass."""
    violations: list[str] = []
    current_attempt: object = None
    current_fencing_token: object = None
    current_reservation_id: object = None
    dispatched = False
    idempotency = "unknown"
    side_effect_reconciled = False
    quiescent = False
    cancel_requested = False
    verifier_passed = False
    verifier_after_dispatch = False
    request_ids: set[object] = set()
    event_ids: dict[str, dict[str, object]] = {}
    event_sequences: dict[int, str] = {}
    last_sequence = 0
    envelope_mode: bool | None = None
    bound_supervisor_id: str | None = None
    bound_worker_identity: str | None = None
    reservation_released = False
    task_succeeded = False

    for index, event in enumerate(events):
        if not isinstance(event, Mapping):
            violations.append("E_EVENT_NOT_OBJECT")
            continue
        event_id = event.get("event_id")
        sequence = event.get("sequence")
        has_event_id = event_id is not None
        has_sequence = sequence is not None
        if has_event_id != has_sequence:
            violations.append("E_INVALID_EVENT_ENVELOPE")
            continue
        if envelope_mode is None:
            envelope_mode = has_event_id
        elif envelope_mode != has_event_id:
            violations.append("E_INVALID_EVENT_ENVELOPE")
            continue
        if has_event_id:
            if not isinstance(event_id, str) or not event_id or isinstance(sequence, bool) or not isinstance(sequence, int) or sequence <= 0:
                violations.append("E_INVALID_EVENT_ENVELOPE")
                continue
            prior = event_ids.get(event_id)
            if prior is not None:
                if prior == dict(event):
                    # At-least-once redelivery of the exact immutable event is a no-op.
                    continue
                violations.append("E_EVENT_ID_CONFLICT")
                continue
            prior_id = event_sequences.get(sequence)
            if prior_id is not None:
                violations.append("E_EVENT_SEQUENCE_CONFLICT")
                continue
            if sequence <= last_sequence:
                violations.append("E_EVENT_SEQUENCE_ORDER")
                continue
            event_ids[event_id] = dict(event)
            event_sequences[sequence] = event_id
            last_sequence = sequence
        kind = event.get("kind")
        if not isinstance(kind, str) or kind not in ALLOWED_EVENTS:
            violations.append("E_UNKNOWN_EVENT")
            continue
        attempt = event.get("attempt_id")
        if kind == "admitted":
            token = event.get("fencing_token")
            reservation_id = event.get("reservation_id")
            if attempt is None:
                violations.append("E_MISSING_ATTEMPT")
                continue
            if isinstance(token, bool) or not isinstance(token, int) or token <= 0:
                violations.append("E_INVALID_FENCING_TOKEN")
                continue
            if not isinstance(reservation_id, str) or not reservation_id:
                violations.append("E_INVALID_RESERVATION_ID")
                continue
            if current_attempt is not None and attempt != current_attempt:
                if not reservation_released or (dispatched and (not quiescent or not side_effect_reconciled)):
                    violations.append("E_NEW_ATTEMPT_BEFORE_RECONCILIATION")
                    continue
                current_attempt = attempt
                current_fencing_token = token
                current_reservation_id = reservation_id
                dispatched = False
                side_effect_reconciled = False
                quiescent = False
                cancel_requested = False
                verifier_passed = False
                verifier_after_dispatch = False
                bound_supervisor_id = None
                bound_worker_identity = None
                reservation_released = False
                task_succeeded = False
            elif current_attempt is None:
                current_attempt = attempt
                current_fencing_token = token
                current_reservation_id = reservation_id
                bound_supervisor_id = None
                bound_worker_identity = None
            elif token != current_fencing_token:
                violations.append("E_ATTEMPT_TOKEN_REBIND")
                continue
            elif reservation_id != current_reservation_id:
                violations.append("E_ATTEMPT_RESERVATION_REBIND")
                continue
        elif current_attempt is None:
            violations.append("E_EVENT_WITHOUT_ADMISSION")
            continue
        elif current_attempt is not None:
            if attempt != current_attempt:
                violations.append("E_STALE_ATTEMPT")
                # A stale event must not mutate current-attempt state.
                continue
            event_token = event.get("fencing_token")
            if isinstance(event_token, bool) or not isinstance(event_token, int) or event_token != current_fencing_token:
                violations.append("E_STALE_FENCING_TOKEN")
                # A stale fence must not mutate current-attempt state.
                continue
        if task_succeeded and kind != "reservation_released":
            violations.append("E_EVENT_AFTER_TASK_SUCCESS")
            continue
        if reservation_released and kind in {"worker_started", "action_dispatched", "retry_dispatched"}:
            violations.append("E_ACTION_AFTER_RESERVATION_RELEASE")
            continue
        if kind == "worker_started":
            supervisor_id = event.get("supervisor_id")
            worker_identity = event.get("worker_identity")
            if not isinstance(supervisor_id, str) or supervisor_id not in trusted_supervisor_ids:
                violations.append("E_UNTRUSTED_SUPERVISOR")
                continue
            if not isinstance(worker_identity, str) or not worker_identity:
                violations.append("E_INVALID_WORKER_IDENTITY")
                continue
            if not dispatched:
                violations.append("E_WORKER_WITHOUT_DISPATCH")
                continue
            if bound_supervisor_id is not None and (supervisor_id != bound_supervisor_id or worker_identity != bound_worker_identity):
                violations.append("E_WORKER_IDENTITY_REBIND")
                continue
            bound_supervisor_id = supervisor_id
            bound_worker_identity = worker_identity
        elif kind == "action_dispatched":
            request_id = event.get("request_id")
            if request_id is not None and (not isinstance(request_id, str) or not request_id):
                violations.append("E_INVALID_REQUEST_ID")
                continue
            if request_id is not None and request_id in request_ids:
                violations.append("E_DUPLICATE_REQUEST")
            if request_id is not None:
                request_ids.add(request_id)
            if cancel_requested:
                violations.append("E_ACTION_AFTER_CANCEL")
            if event.get("target_unique") is not True:
                violations.append("E_AMBIGUOUS_TARGET")
            if event.get("in_scope") is not True:
                violations.append("E_OUT_OF_SCOPE_ACTION")
            if event.get("approval_valid") is not True:
                violations.append("E_INVALID_APPROVAL")
            dispatched = True
            idempotency = str(event.get("idempotency_class", "unknown"))
            quiescent = False
            side_effect_reconciled = idempotency in {"read_only", "idempotent"}
            verifier_after_dispatch = False
            bound_supervisor_id = None
            bound_worker_identity = None
        elif kind == "retry_dispatched":
            if dispatched and idempotency in {"non_idempotent", "unknown"} and not (side_effect_reconciled and quiescent):
                violations.append("E_UNSAFE_RETRY")
        elif kind == "cancel_requested" or kind == "user_takeover":
            cancel_requested = True
        elif kind == "lease_expired":
            # Expiry never establishes quiescence or side-effect reconciliation.
            pass
        elif kind == "adapter_quiescent":
            supervisor_id = event.get("supervisor_id")
            evidence_ref = event.get("evidence_ref")
            if not isinstance(supervisor_id, str) or supervisor_id not in trusted_supervisor_ids or not isinstance(evidence_ref, str) or not evidence_ref:
                violations.append("E_UNTRUSTED_SUPERVISOR")
                continue
            worker_identity = event.get("worker_identity")
            if bound_supervisor_id is None or bound_worker_identity is None:
                violations.append("E_WORKER_IDENTITY_UNBOUND")
                continue
            if supervisor_id != bound_supervisor_id or worker_identity != bound_worker_identity:
                violations.append("E_SUPERVISOR_WORKER_MISMATCH")
                continue
            quiescent = event.get("confirmed") is True
        elif kind in {"verifier_side_effect_absent", "verifier_side_effect_present",
                      "verifier_postcondition_passed", "verifier_postcondition_failed"}:
            verifier_id = event.get("verifier_id")
            evidence_ref = event.get("evidence_ref")
            if not isinstance(verifier_id, str) or verifier_id not in trusted_verifier_ids or not isinstance(evidence_ref, str) or not evidence_ref:
                violations.append("E_UNTRUSTED_VERIFIER")
                continue
            if kind in {"verifier_side_effect_absent", "verifier_side_effect_present"}:
                if not quiescent:
                    violations.append("E_SIDE_EFFECT_CHECK_BEFORE_QUIESCENCE")
                    continue
                side_effect_reconciled = True
            elif kind == "verifier_postcondition_passed":
                verifier_passed = True
                verifier_after_dispatch = dispatched
            else:
                verifier_passed = False
                verifier_after_dispatch = dispatched
        elif kind == "reservation_released":
            if reservation_released:
                violations.append("E_DUPLICATE_RESERVATION_RELEASE")
                continue
            if event.get("reservation_id") != current_reservation_id:
                violations.append("E_RESERVATION_ID_MISMATCH")
            if not quiescent or not side_effect_reconciled:
                violations.append("E_UNSAFE_RESERVATION_RELEASE")
            elif event.get("reservation_id") == current_reservation_id:
                reservation_released = True
        elif kind == "task_succeeded":
            if not dispatched or not verifier_passed or not verifier_after_dispatch:
                violations.append("E_SUCCESS_WITHOUT_VERIFIER")
            else:
                task_succeeded = True
        elif kind == "capability_expanded_by_observation":
            violations.append("E_OBSERVATION_CHANGED_CAPABILITY")
        elif kind == "ambiguous_target_dispatched":
            violations.append("E_AMBIGUOUS_TARGET")
        elif kind == "out_of_scope_action_dispatched":
            violations.append("E_OUT_OF_SCOPE_ACTION")
        elif kind == "expired_approval_dispatched":
            violations.append("E_INVALID_APPROVAL")
        elif kind == "response_received" and current_attempt is not None and attempt != current_attempt:
            violations.append("E_STALE_ATTEMPT")
    return violations

def validate_case(
    case: Mapping[str, object],
    trusted_verifier_ids: Collection[str] = (),
    trusted_supervisor_ids: Collection[str] = (),
) -> tuple[bool, list[str]]:
    events = case.get("events")
    expected = case.get("expected_violations")
    if not isinstance(events, list) or not isinstance(expected, list):
        return False, ["E_INVALID_CASE"]
    observed = evaluate_trace(events, trusted_verifier_ids, trusted_supervisor_ids)
    return observed == expected, observed
