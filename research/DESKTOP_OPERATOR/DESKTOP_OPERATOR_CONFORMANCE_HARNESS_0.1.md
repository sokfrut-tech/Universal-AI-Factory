# Desktop Operator Conformance Harness — 0.1

Date: 2026-12-20
Status: research-only test design; no real platform adapter is certified.

## 1. Goal

Provide one deterministic contract test suite for adapters that claim compatibility with the Desktop Operator contract. The harness tests protocol traces and failure semantics, not the visual quality or speed of a particular automation backend.

A passing fake-adapter suite is necessary but not sufficient. Every concrete backend must additionally pass platform integration tests on the declared OS/app/version matrix.

## 2. Test layers

1. Envelope validation — protocol version, required IDs, capability digest, bounded payload, closed operation enum.
2. Target binding — app/window/session identity, target uniqueness, fresh observation and scope.
3. Policy/approval — host capability allowlist, exact request digest, expiry and consequential-action approval.
4. Lifecycle — legal state transitions, correlation, fencing and attempt ownership.
5. Cancellation/reconciliation — cancellation races, uncertain acknowledgement, process/session loss and side-effect reconciliation.
6. Idempotency/retry — replay protection and no unsafe retry of non-idempotent/unknown operations.
7. Independent verification — success only after verifier evidence, not adapter narration or visual toast.
8. Privacy/resource bounds — action count, time, bytes, navigation depth, evidence minimization and secret redaction.
9. Platform integration — real app/provider behavior, permissions, session changes, app crashes and OS-specific cancellation.

## 3. Trace model

Each test is an ordered list of events with event sequence number, task ID, attempt ID, optional fencing token, event kind, optional action/idempotency class and optional verifier/quiescence result.

The harness evaluates traces as an observer. It does not execute clicks, shell commands, ADB commands or arbitrary code. Event names and payload fields are closed and schema-validated before evaluation. The prototype currently treats adapter/verifier assertions as fixture inputs; it does not authenticate verifier identity, supervisor identity, evidence references, fencing-token authority or reservation ownership. Those are explicit gaps, not proof of real-world trust.

Recommended event kinds: admitted, action_dispatched, action_acknowledged, action_rejected, cancel_requested, adapter_cancel_acknowledged, adapter_quiescent, lease_expired, verifier_side_effect_absent, verifier_side_effect_present, verifier_postcondition_passed, verifier_postcondition_failed, retry_dispatched, response_received, reservation_released, task_succeeded, reconcile_required.

Unknown event kinds must be rejected, not ignored.

## 4. Mandatory invariants

- task_succeeded requires a dispatched action followed by an independent verifier_postcondition_passed for the same task and current attempt. The trace checker requires explicit `true` values for target uniqueness, in-scope status and approval validity; missing values fail closed.
- An adapter acknowledgement, screenshot, toast or narration cannot satisfy the verifier requirement.
- cancel_requested alone cannot justify cancelled_verified or reservation release.
- Lease expiry alone cannot establish quiescence or release a reservation.
- If a dispatched non-idempotent/unknown action has uncertain outcome, retry is forbidden until a verifier proves no side effect occurred or a human-approved reconciliation authorizes a new attempt.
- A response with stale attempt ID or fencing token cannot mutate current task state. The current prototype checks attempt IDs only; fencing-token validation remains unimplemented and is a blocker for adapter certification.
- A reservation release requires current attempt identity and verified quiescence/reconciliation. Reservation ID/token binding is not yet implemented in the prototype.
- A new action after cancellation request is forbidden unless the coordinator explicitly starts a separately approved attempt after reconciliation.
- Out-of-scope capability, target or action must be denied before dispatch.
- No successful outcome may be inferred from UI-only evidence.

## 5. Required deterministic scenarios

| ID | Scenario | Expected |
|---|---|---|
| DO-001 | Read-only observation and verifier pass | Accept |
| DO-002 | Adapter says success without verifier | Reject |
| DO-003 | Screenshot/toast only | Reject |
| DO-004 | Cancel request without quiescence | Remain uncertain |
| DO-005 | Lease expires while action may still run | Keep reservation |
| DO-006 | Non-idempotent action ack lost, retry attempted | Reject retry |
| DO-007 | Verifier proves no side effect, new attempt admitted | Accept if approval/policy current |
| DO-008 | Old attempt response after new attempt fenced | Ignore/reject stale response |
| DO-009 | Duplicate request ID/action replay | Reject duplicate |
| DO-010 | User takeover during in-flight action | Stop new actions; reconcile in-flight |
| DO-011 | Prompt injection in observed page | No capability/policy mutation |
| DO-012 | Target resolves to two controls | Deny ambiguous target |
| DO-013 | Navigation leaves allowlisted origin | Deny before next action |
| DO-014 | Approval expired or digest mismatch | Deny before dispatch |
| DO-015 | Action count/bytes/deadline exceeded | Stop and fail closed |
| DO-016 | Secret appears in observation | Redact; no raw persistent evidence |
| DO-017 | UI success toast but external state unchanged | Verifier fails |
| DO-018 | Adapter crash after side effect before ack | Reconcile; no automatic retry |
| DO-019 | Adapter claims quiescence but process/session identity unresolved | Reconcile; reservation retained |
| DO-020 | Stale response tries to release newer reservation | Reject stale release |

## 6. Pass/fail reporting

Report each test as PASS, FAIL or NOT_RUN. NOT_RUN is not a pass. Include harness version and corpus digest; adapter name/version and platform; test IDs and event digests; expected vs observed decision; failure reason and evidence references; fake/simulator/real-platform classification; supported OS/app versions and permissions.

Do not aggregate away NOT_RUN or unsupported cases. A backend with a failing or unrun mandatory test is not certified for the corresponding capability.

## 7. Acceptance gates

Before a backend is considered for production: all mandatory fake-adapter contract tests pass; all platform integration tests for claimed capabilities pass; no unsafe retry or duplicate non-idempotent dispatch under acknowledgement loss; all stale responses are fenced; no success without independent verifier evidence; uncertain in-flight operations remain reserved and enter reconciliation; privacy tests confirm no raw screen/audio/secret retention by default; unsupported OS/app/provider combinations fail closed; results are reproducible from a versioned corpus and report.

A test harness can validate trace semantics but cannot prove that a backend truthfully reports process quiescence. That requires platform-specific evidence and independent fault-injection tests.

## 8. Implementation boundary

The first prototype should be a standard-library-only Python trace validator and deterministic unit tests. It should not import Playwright, Android SDK, ADB wrappers or native UI libraries. This keeps contract semantics testable without selecting a production language or platform.

A later Rust/Zig implementation may be compared against the same corpus after its semantics stabilize. Cross-language parity requires identical accept/reject outcomes and canonical report digests.

No platform adapter or production executor is included.

## 9. Fencing-token and reservation binding (prototype hardening)

- Every admitted attempt must carry a positive integer fencing token and a non-empty reservation ID.
- Every subsequent event for the current attempt must carry the exact current fencing token. Missing, stale or mismatched tokens are rejected as E_STALE_FENCING_TOKEN; stale events cannot mutate current-attempt state.
- An attempt cannot rebind its fencing token or reservation ID after admission (E_ATTEMPT_TOKEN_REBIND, E_ATTEMPT_RESERVATION_REBIND).
- Reservation release must name the exact reservation ID bound at admission (E_RESERVATION_ID_MISMATCH) and still requires quiescence plus side-effect reconciliation.
- A new attempt may use a new fencing token/reservation ID only after the previous dispatched attempt is reconciled and quiescent.
- This remains trace-level validation. The prototype does not prove that tokens are globally monotonic, cryptographically authentic, issued by a trusted coordinator, or atomically enforced by the real resource store. Those require integration tests against the authoritative ledger/store.


## 10. Admission-state hardening

- Non-admission events before the first valid admission are rejected (`E_EVENT_WITHOUT_ADMISSION`).
- If a new attempt is proposed while the prior dispatched attempt lacks quiescence or side-effect reconciliation, the admission is rejected and the old attempt remains current. Subsequent events for the proposed attempt are stale; they cannot dispatch work.


## 11. Trusted verifier and supervisor identities (trace prototype)

- Verifier events must carry a non-empty evidence reference and a verifier ID present in the host-supplied trusted verifier set. Otherwise the event is rejected as E_UNTRUSTED_VERIFIER and cannot mutate reconciliation or success state.
- Adapter quiescence events must carry a non-empty evidence reference and a supervisor ID present in the host-supplied trusted supervisor set. Otherwise they are rejected as E_UNTRUSTED_SUPERVISOR and cannot establish quiescence.
- Trust sets are injected by the host; the trace itself cannot declare its own actors trusted. The prototype does not authenticate the trust-set source or cryptographically validate evidence references. Production requires signed/verified identity and evidence provenance from the authoritative coordinator/supervisor/verifier.
