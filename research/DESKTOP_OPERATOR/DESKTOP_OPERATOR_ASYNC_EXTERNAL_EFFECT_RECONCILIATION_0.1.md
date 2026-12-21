# Desktop Operator asynchronous external-effect reconciliation — 0.1

Date: 2026-12-21  
Status: research-only simulator and protocol design; no provider integration or production adoption.

## 1. Problem

A desktop/UI worker may submit an asynchronous request to a remote provider: publish content, create an object, start a job, initiate a payment or trigger another external effect. The local worker can exit or be stopped while:
- the request remains in an outbound queue;
- a network call is still in flight;
- the provider accepted the request but its acknowledgement was lost;
- the provider operation is pending and may complete later;
- cancellation was requested but not authoritatively confirmed.

Therefore local process quiescence is not equivalent to remote-effect quiescence. Releasing CPU/worker resources and releasing the guard against duplicate external effects are separate decisions.

## 2. Two independent resource holds

The coordinator tracks:

1. Worker resource hold — local CPU/memory/worker ownership. It may be released after the exact local worker is quiescent and its process boundary is proven empty.
2. External-effect guard — prevents another attempt from issuing a duplicate or conflicting remote operation. It remains held until outbound dispatch is closed/drained and provider state is authoritative and terminal.

A worker can be stopped while the external-effect guard remains held. This is expected, not a leak.

## 3. Immutable effect intent

Each provider operation is bound to:
- provider ID;
- account/tenant scope;
- task ID and attempt ID;
- monotonic fencing token;
- effect ID;
- provider idempotency key;
- canonical request/payload digest.

The exact same idempotency key must never be reused with a changed account, effect, or request digest. A retry after authoritative no-effect proof creates a new attempt/fence/effect ID/idempotency key. A provider adapter must not silently translate a modified request into the old key.

## 4. Provider state contract

The fake provider models:

- not_submitted: strongly consistent authoritative lookup proves no operation was accepted for this key;
- accepted: provider durably accepted the operation;
- pending: operation is queued/processing remotely;
- cancel_requested: cancellation request was accepted, but no terminal cancellation proof exists;
- succeeded: remote effect occurred;
- failed_terminal: provider operation ended; effect_occurred and retry_safe must be explicit;
- cancelled_verified: provider confirms terminal cancellation and no effect occurred.

A cancel request is not a cancellation result. cancel_requested never permits retry.

Each receipt carries provider/account scope, effect ID, idempotency key, request digest, operation ID, monotonic provider revision, state, effect flag, retry-safe flag and authoritative marker. Older revisions and same-revision content changes are rejected. Repeated identical receipts are idempotent.

## 5. Strong vs eventual provider lookup

- A strong lookup may return not_submitted only if the provider guarantees the idempotency-key lookup is authoritative for the relevant scope and retention interval.
- An eventually consistent “not found” response is unknown. It maps to reconcile_required, not not_submitted.
- If provider availability or evidence is lost, the external-effect guard remains held.
- If the provider accepted a request but the caller crashed before acknowledgement, recovery queries or resubmits using the exact same idempotency key. It never creates a fresh key just because the acknowledgement is missing.

## 6. Outbound dispatch gate: queued and in-flight are separate

A subtle race exists even after the worker stops: a request may already have been queued by the local broker or have a network call in flight.

The simulator models three dispatch collections per effect:
- queued_dispatch_ids: accepted locally but not yet handed to the network;
- in_flight_dispatch_ids: a provider call has started and has not returned;
- completed_dispatch_ids: the local outbound call returned (provider outcome may still be unresolved).

The state transitions are:
1. While the worker is active, it may enqueue a stable dispatch ID.
2. The dispatcher atomically moves that ID from queued to in-flight before making the provider call.
3. Local worker quiescence releases worker resources, but existing queued requests may still be dispatched while the gate is open. No new request may be enqueued after worker quiescence.
4. Closing the provider dispatch gate is monotonic. It prevents new queue admission and new begin-dispatch operations; all unsent queued IDs are cancelled.
5. Existing in-flight calls are allowed to finish. A gate-close attempt while any call remains in-flight returns UnsafeRetry; it does not claim dispatch quiescence.
6. After all in-flight calls finish, a trusted broker/supervisor supplies dispatch-quiescence evidence. The coordinator records the gate closed and dispatch boundary empty.
7. Only then can an authoritative terminal provider receipt release the external-effect guard.

A provider call returning does not imply the provider operation is terminal. It only removes the local in-flight network call. The remote operation still needs query/reconciliation.

## 7. Retry condition

A new attempt is permitted only when all are true:
- local worker is quiescent;
- local worker-resource hold is released;
- provider dispatch gate is closed;
- queued and in-flight dispatch sets are empty;
- provider state is authoritative and terminal;
- provider explicitly confirms effect_occurred=false;
- provider reports retry_safe=true;
- the next attempt has a higher fencing token and new attempt/effect/idempotency identity.

Known success or a terminal failure where an effect occurred blocks retry. Unknown provider state blocks retry. A local timeout or cancellation request is not proof of no effect.

## 8. Success/cancel race

The provider serializes the terminal outcome:
- If success wins, the operation remains succeeded; a later cancellation response cannot rewrite it as cancelled.
- If verified cancellation wins, a later success transition is rejected by the fake provider.
- If cancellation is only requested, the operation remains unresolved and the effect guard remains held.

Real providers may have different semantics; their documented operation state and authoritative receipt rules must be mapped explicitly.

## 9. Executable research model

- prototype/python/desktop_operator_effect_reconciliation_simulator.py
- prototype/python/test_desktop_operator_effect_reconciliation_simulator.py

Components:
- FakeAsyncProvider: idempotency-key map, provider revision, visibility delay, accepted/pending/cancel/success/failure states, crash-after-accept and snapshot/restore.
- EffectCoordinator: trust allowlists, receipt validation, stale-revision protection, separate local-resource and external-effect holds, explicit dispatch queue/in-flight tracking, dispatch-gate closure and guarded retry admission.

The suite is standard-library Python. It does not call an actual provider, send network traffic, run a real worker or authenticate a real provider receipt.

## 10. Trust and evidence limitations

The simulator accepts host-provided trusted provider IDs/account scopes and an opaque dispatch-drain evidence reference. It does not verify provider TLS identities, OAuth scopes, signed receipts, webhook authenticity, idempotency retention policies or evidence object hashes. Production adapters must establish those trust properties from the configured provider/API and auditable broker logs, not from user-visible UI text.

The fake provider's strong not_submitted state is a model assumption. A real provider without strongly consistent idempotency-key lookup must report unknown until authoritative evidence is available.

## 11. Required conformance/fault tests

The test module covers:
- duplicate submissions with same idempotency key and payload digest;
- lost submit acknowledgement and restart reconciliation;
- strong and eventual lookup behavior;
- cancellation requested vs cancellation verified;
- success/cancel terminal race;
- provider revision rollback and same-revision payload changes;
- provider/account scope mismatch and malformed/non-authoritative receipt rejection;
- worker resource release while effect guard remains held;
- queued request dispatched after worker exit;
- dispatch gate closes and cancels unsent queued requests;
- gate closure rejected while provider calls are still in flight;
- terminal provider receipt arriving before the final in-flight call completes;
- retry admission only after local quiescence, dispatch drain, authoritative no-effect terminal result and new attempt identity.

## 12. Decision and adoption gates

This is a research-only contract. Do not connect it to payments, publishing, customer data or production APIs.

Before a real provider adapter:
1. Identify provider-supported idempotency guarantees and retention period.
2. Define authoritative operation lookup and terminal states.
3. Define account/tenant scoping and credential trust.
4. Make outbound dispatcher queue/in-flight state durable and recoverable.
5. Prove gate closure prevents new sends and drains/cancels unsent work.
6. Reconcile already in-flight requests by provider operation ID after crashes.
7. Verify actual effect/no-effect independently before retry.
8. Add provider-specific conformance tests and fault injection.

The model does not claim exactly-once external side effects. It narrows duplicate risk through stable idempotency keys, durable intent, explicit dispatch tracking, authoritative provider reconciliation and fail-closed retry admission.


## 13. Explicit outbound queue and in-flight accounting

The Fake EffectCoordinator now models local dispatch lifecycle, rather than accepting a single external "drained" assertion:

- queue_provider_dispatch(effect_id, dispatch_id) records a dispatch before the network call. New queue entries are rejected after local worker quiescence or gate closure.
- begin_provider_dispatch moves one pre-existing ID from queued to in-flight. A queued dispatch may start after worker exit because it was durably queued before that exit, but cannot begin after the gate closes.
- complete_provider_dispatch removes exactly one in-flight ID and records local completion. This proves only that the local call returned; the remote provider operation may still be accepted/pending.
- confirm_provider_dispatch_quiescent first closes dispatch admission and cancels every unsent queued ID. If any in-flight call remains, it raises UnsafeRetry and leaves the gate closed. Once all in-flight IDs have completed, the same method may record the dispatch-quiescence evidence reference.
- An already-started outbound call may return a provider receipt after the gate is closed. That receipt can update remote operation state, but it does not reopen dispatch admission.

The effect guard is released only when all conditions are simultaneously true:
1. worker_quiescent;
2. provider_dispatch_gate_closed;
3. queued_dispatch_ids is empty;
4. in_flight_dispatch_ids is empty;
5. the provider receipt is authoritative and terminal.

retry_permitted repeats these checks and additionally requires effect_occurred=false and retry_safe=true.

The coordinator snapshot preserves the queued/in-flight/completed/cancelled dispatch ID collections. A coordinator restart with an in-flight call keeps the effect guard held; a restored dispatcher may complete/drain the exact old dispatch ID and then confirm quiescence.

The dispatch_quiescence_evidence_ref remains a test fixture input. It is not authenticated, signed, or tied to a real network broker/process boundary in this prototype.

## 14. Runtime input validation

- Effect IDs and dispatch IDs must be non-empty strings before map/set use.
- EffectCoordinator.restore requires explicit non-empty trusted provider and account-scope allowlists.
- Provider receipts are runtime type-checked; status must be a string in the closed state set; authoritative must be the literal boolean true.
- No malformed ID, receipt or snapshot value should be treated as evidence of absent work.

Current effect-reconciliation test module contains 42 methods. This is a source inventory only; no Python runtime pass is claimed.


## 15. Effect ID validation across public coordinator paths

The coordinator now validates effect_id before dictionary access in receipt application, provider reconciliation and cancellation requests, in addition to registration, get, dispatch, retry and release checks. Malformed arrays, objects, integers, booleans and empty values fail closed with ValueError instead of causing an unhandled TypeError or accidental state lookup.

The test module contains 41 unique methods. This is a source inventory only; no Python runtime pass is claimed.


## 16. Submission gate versus provider control plane

The dispatch gate in this model protects effect-producing submit calls. Read-only provider queries and cancellation requests are control-plane operations against an existing operation; they do not create a new effect and do not reopen submission admission.

The fake provider models cancellation synchronously. A production adapter must separately track cancellation command delivery/acknowledgement and reconcile it by provider operation ID after lost responses. A cancellation request or its HTTP acknowledgement is still not terminal cancellation proof. Only an authoritative provider state such as cancelled_verified can satisfy the no-effect terminal condition.

## 17. Current test source inventory

The effect-reconciliation test module contains 42 unique unittest methods. The Fake Supervisor / Outbox test module contains 60. These are source counts only; no successful Python runtime execution is claimed.


## 18. Cancellation control plane after effect-submit gate closure

Closing the effect-producing submit gate does not prohibit a cancellation command for an already-known provider operation. The cancellation call is a control-plane request, not a new effect submission:
- the submit gate remains closed;
- no queued/in-flight effect submission is reopened;
- the provider cancellation status remains cancel_requested until an authoritative terminal result arrives;
- the effect guard remains held until cancelled_verified or another authoritative terminal outcome is received.

The fake provider models this control-plane call synchronously. A production adapter must separately persist/correlate cancellation requests and reconcile lost cancellation acknowledgements by provider operation ID.

The effect-reconciliation test module now contains 42 unique methods. This is a source inventory only; no Python runtime pass is claimed.
