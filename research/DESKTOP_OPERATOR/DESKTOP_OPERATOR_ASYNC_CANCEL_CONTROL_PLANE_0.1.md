# Desktop Operator asynchronous cancellation control-plane protocol — 0.1

Date: 2026-12-21  
Status: DESIGN_COMPLETE / NOT_IMPLEMENTED / NOT_VERIFIED  
Scope: research-only protocol for durable, asynchronous cancellation requests against an already accepted remote provider operation.

## 1. Why this is a separate protocol

The current external-effect simulator has two distinct planes:

- effect-producing submission, tracked through the provider dispatch gate and its queued/in-flight IDs;
- provider control-plane calls such as query and cancellation, which remain available after effect submission is closed.

The current `FakeAsyncProvider.request_cancel()` changes the provider operation to `cancel_requested` synchronously and returns an operation receipt to the caller. This is useful for state-machine tests, but it does not model a local cancellation intent committed before network delivery, a lost cancel acknowledgement, or a coordinator restart while the cancellation call is in flight.

A cancellation acknowledgement is not proof of cancellation. It means only that the provider accepted or recognized a cancellation command. The external-effect guard remains held until a later authoritative terminal operation receipt proves the outcome.

## 2. Safety invariants

1. **Persist before send.** The immutable cancellation intent and its stable command ID must be durably committed before an outbound cancellation request begins.
2. **Stable retry identity.** Every retry of one cancellation command reuses the same `cancel_id` and canonical command digest. A new ID must not be minted merely because a response was lost.
3. **Immutable binding.** A `cancel_id` is bound to the exact provider, account scope, effect, provider operation ID, idempotency key and request digest. Rebinding is a conflict.
4. **Separate command and operation state.** Local cancellation-delivery state and remote provider-operation state are independent state machines. `acknowledged` is never equivalent to `cancelled_verified`.
5. **No speculative absence.** A timeout, an unavailable provider, a missing command receipt, or an eventually-consistent “not found” response is unknown, not proof that the cancel command or remote operation is absent.
6. **Independent fencing.** Cancellation dispatch leases fence coordinator writes. The provider command ID fences remote duplicate delivery where the provider supports cancellation idempotency. Neither mechanism substitutes for the other.
7. **No accidental submission reopening.** Cancellation delivery may remain available after the effect-producing submit gate is closed, but it cannot reopen that gate or enqueue a new effect-producing request.
8. **Terminal provider authority wins.** A provider's monotonic operation revision determines the terminal operation outcome. A late cancellation-command acknowledgement cannot rewrite a newer `succeeded`, `failed_terminal` or `cancelled_verified` operation receipt.
9. **Fail closed.** If the provider cannot deduplicate cancellation commands and cannot authoritatively query their status, an ambiguous delivery remains `reconcile_required`; the coordinator must not invent a fresh command identity.
10. **Retry requires complete reconciliation.** A new effect attempt is not allowed until local worker quiescence, effect-submit dispatch drain, cancellation-command dispatch drain, and authoritative terminal no-effect provider state are all established.

## 3. Immutable cancellation intent

A future implementation should persist a cancellation intent with at least:

- `cancel_id`: stable local command identity;
- `command_digest`: digest over the canonical cancellation envelope;
- `provider_id` and `account_scope`;
- `effect_id` and original `task_id` / `attempt_id` / fencing token;
- `operation_id`: exact remote operation being cancelled;
- original provider `idempotency_key` and `request_digest`;
- `created_at` or monotonic logical tick;
- command schema/version;
- the authorization and trust-policy reference used to permit cancellation.

The command does not create a new effect and must not carry a replacement payload. Its only target is the already-bound remote operation.

A recommended identity is a persisted coordinator-generated ID scoped to the effect attempt, for example `cancel:<effect_id>:v1`. The string format is illustrative; uniqueness and immutable binding are the contract. Reusing the same ID with a changed command digest is a hard conflict.

## 4. Two independent state machines

### 4.1 Local cancellation-command delivery

The coordinator should persist a per-command state:

| State | Meaning |
|---|---|
| `prepared` | Immutable cancellation intent is committed; no send has begun. |
| `queued` | Command is eligible for the control-plane dispatcher. |
| `in_flight` | A dispatch attempt began; a crash or timeout cannot prove it was not delivered. |
| `acknowledged` | An authenticated provider response confirms the command was accepted or already known. This is not terminal cancellation. |
| `reconcile_required` | Delivery or acknowledgement is uncertain; preserve the same command identity and query/reconcile. |
| `terminal_observed` | The command ledger has been reconciled with the provider's terminal operation state and no command delivery remains outstanding. |

The command state should also record an immutable command digest, current lease ID/owner, attempt count, last dispatch identity, provider command receipt reference and monotonic local revision.

A command may move from `in_flight` to `reconcile_required` after timeout/restart. It must not move directly to “not delivered” based only on the absence of a local acknowledgement.

### 4.2 Remote provider operation

The provider operation retains its own state and revision:

- `accepted`;
- `pending`;
- `cancel_requested`;
- `succeeded`;
- `failed_terminal`;
- `cancelled_verified`;
- authoritative `not_submitted`, only when the provider's lookup contract genuinely proves no submission.

The existing provider revision belongs to this operation state machine. A cancellation-command delivery receipt should have its own correlation identity and, where the provider exposes one, its own command receipt/revision. Do not overload the operation revision to represent local queue delivery.

## 5. Dispatch and acknowledgement protocol

1. Validate the existing `EffectIntent`, trusted provider/account scope and exact provider `operation_id`.
2. Commit the immutable cancellation intent and stable `cancel_id` before network I/O.
3. Claim a bounded lease for that exact command. A competing dispatcher may only reclaim it according to a monotonic fencing rule.
4. Persist `in_flight` before invoking the provider adapter.
5. Send the cancellation command using the same stable `cancel_id` on every retry. If the provider supports an idempotency header/key for cancellation, use it; otherwise use a provider-specific query/reconciliation contract before resending an ambiguous request.
6. Validate the command acknowledgement against provider, account, operation ID, cancellation ID and command digest. A valid acknowledgement moves only the command ledger to `acknowledged`; the operation may still be `cancel_requested` or even already terminal.
7. Apply a provider operation receipt through the existing immutable-intent and monotonic-revision checks. A command acknowledgement alone must never set `effect_occurred=false`, `retry_safe=true), clear the external-effect guard or authorize a new attempt.
8. If the response is lost, persist/recover `reconcile_required`; query the operation and, where supported, query the cancellation command by `cancel_id`. If safe, replay the identical `cancel_id`; do not create a replacement ID.
9. After cancellation dispatch has no queued or in-flight calls, perform a fresh authoritative provider-operation reconciliation. If the provider is still pending or visibility is uncertain, retain the guard.
10. Record `terminal_observed` only after the command boundary is drained/reconciled and the provider operation is authoritatively terminal.

## 6. Separate gates and retry predicate

There are three different admission/drain boundaries:

- **Effect-submit gate:** controls new effect-producing requests. It is monotonic closed after worker shutdown.
- **Cancellation-control gate:** controls new cancellation commands for the already-known operation. It may remain open after effect-submit closure. It must not create a new effect-producing send.
- **Cancellation dispatch boundary:** tracks queued and in-flight cancellation calls. An ambiguous in-flight call remains outstanding until provider-specific reconciliation establishes its result.

A safe retry predicate should require all existing external-effect conditions plus:

- cancellation-control admission is closed for the previous effect;
- no cancellation command is queued or in flight;
- every ambiguous command delivery is reconciled by stable `cancel_id` or authoritative provider state;
- a fresh authoritative operation receipt is terminal;
- `effect_occurred=false` and `retry_safe=true`;
- the next attempt has a higher fencing token and new attempt, effect ID and provider idempotency key.

A provider `cancel_requested` receipt is non-terminal and never permits retry. A provider `succeeded` receipt blocks retry even if a cancellation command was accepted earlier.

## 7. Crash and race matrix

| Failure boundary | Required recovery |
|---|---|
| Before cancellation intent commit | No cancellation send is authorized. |
| After intent commit, before send | Recover the same prepared command and dispatch the same `cancel_id`. |
| After local `in_flight` commit, before network call | Treat as ambiguous until the dispatcher/supervisor proves the call was never issued; otherwise reconcile. |
| Provider accepts cancellation, response is lost | Query by operation/`cancel_id` or replay the same idempotent command. Never mint a new ID. |
| Acknowledgement received, coordinator crashes before commit | Recover by querying/replaying the same `cancel_id`; apply only a validated provider receipt. |
| Provider success wins before cancellation | Operation state remains `succeeded`; cancellation acknowledgement cannot rewrite it; retry is blocked. |
| Cancellation is accepted but remains pending | Command may be acknowledged; operation and effect guard remain unresolved. |
| Provider confirms terminal cancellation | `cancelled_verified` can satisfy the no-effect provider condition, but only after local dispatch/cancel-command boundaries are drained. |
| Provider is unavailable or lookup is eventually consistent | Keep `reconcile_required`; do not treat “not found” as no effect. |
| Old dispatcher returns after lease reclamation | It may not mutate or clear the current coordinator lease. Its remote delivery, if any, remains the same immutable `cancel_id` and must be reconciled. |

## 8. Required conformance tests — designed, not executed

A future implementation should include at least:

1. intent is durably recorded before a cancellation dispatch can begin;
2. same `cancel_id` plus same digest is idempotent across concurrent dispatchers;
3. same `cancel_id` plus changed operation or command digest is rejected;
4. provider accepts cancel, acknowledgement is lost, and recovery observes the same cancellation request without a new command ID;
5. coordinator restart with an in-flight cancel retains the dispatch boundary and effect guard;
6. cancellation acknowledgement does not change `cancel_requested` into `cancelled_verified` or release the guard;
7. provider success racing cancellation remains terminal success regardless of late cancel acknowledgement;
8. stale dispatcher lease cannot commit or clear a newer lease;
9. cancellation remains callable after the effect-submit gate closes, without reopening or adding effect-producing dispatches;
10. cancellation-control gate closure is rejected while a command call is in flight;
11. final authoritative query after command drain observes the provider's monotonic terminal revision;
12. weakly consistent “not found”, provider outage and malformed command receipts remain unknown/fail-closed;
13. retry is blocked while any cancel command is queued, in flight or unreconciled;
14. retry is admitted only after all worker, effect-submit, cancel-command and provider no-effect conditions hold.

These are design requirements only. They are not test results.

## 9. Provider adapter requirements and non-goals

A production provider adapter must document:

- whether cancellation commands have provider-side idempotency;
- whether cancellation requests can be queried by stable command ID;
- whether operation lookup is authoritative and its visibility/retention interval;
- provider/account authentication, tenant isolation and signed response/webhook validation;
- how operation revisions and terminal races are ordered;
- how in-flight network requests survive or are reconciled after process restart.

If a provider offers neither idempotent cancellation nor a reliable query for ambiguous cancellation requests, the adapter must expose that limitation and retain `reconcile_required`; it must not claim exactly-once cancellation.

This design does not implement a provider API, persist a production outbox, send network traffic, authenticate receipts or perform payments/publication/customer-data operations. It does not change the existing fake simulator implementation.

## 10. Decision

Adopt this protocol as the next research boundary before implementing asynchronous cancellation in the FakeAsyncProvider/EffectCoordinator model. Keep the current synchronous fake cancellation behavior unchanged until the command ledger, provider adapter semantics and fault tests are specified together.

Status: **DESIGN_COMPLETE / NOT_IMPLEMENTED / NOT_VERIFIED**.
