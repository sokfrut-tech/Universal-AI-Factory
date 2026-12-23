# BrowserToolset cancellation and effect-reconciliation audit — 0.1

Date: 2026-12-22
Status: SOURCE_REVIEW_ONLY / DESIGN_ADDENDUM / NOT_IMPLEMENTED / NOT_RUNTIME_VERIFIED
Scope: Universal AI Factory PR #63; static review of OpenAI Python SDK BrowserToolset and cross-check against the Desktop Operator cancellation/reconciliation contracts.

## 1. Finding

The SDK's cancellation signal is cooperative control flow, not proof that a browser action did not occur or that the browser session is quiescent.

In both synchronous `BrowserToolset` and asynchronous `AsyncBrowserToolset`, the SDK:
1. checks the supplied cancellation predicate before dispatch;
2. passes the predicate into driver invocation (the driver must cooperate);
3. processes the returned driver result through `_action_result`;
4. `_action_result` performs a cancellation check in a `finally` block;
5. only after that does the SDK fetch a fresh browser state and construct the function-call output.

Consequently, a state-changing driver method can return after performing its effect, then cancellation can be observed by `_action_result` and raise `BrowserCancelledError`. The normal result/state output is then not produced. This is a genuine ambiguous-outcome boundary: the caller sees cancellation, but the action may already have happened.

The SDK's helper `close()` separately stops admission and can report a draining lifecycle while an execute call remains active. It does not terminate the browser, prove driver quiescence, reconcile an application effect, or close a remote operation.

## 2. Required Factory interpretation

Never map SDK `BrowserCancelledError`, task cancellation, timeout, lost response, or helper `draining` directly to `cancelled_verified`, `failed_known`, `effect_absent`, or retry permission.

Use the Factory action/effect lifecycle independently of the SDK call lifecycle:

| Boundary | Factory interpretation |
|---|---|
| Cancellation checked before driver dispatch; durable host record proves no dispatch began | `rejected` / `cancelled_verified` may be possible after confirming no queued dispatch remains |
| Cancellation requested while driver call is in progress | `cancel_requested`; close further action admission, retain attempt/fencing and resource/effect guards |
| Driver returns, then SDK cancellation check raises before output/state is built | `reconcile_required`; effect outcome is unknown |
| Driver call times out, transport disconnects, process crashes, or acknowledgement is lost after dispatch | `reconcile_required`; preserve original action identity and do not retry |
| Browser session becomes locally quiescent | Release only the local worker/session resource after supervisor proof; do not infer remote application-effect termination |
| Independent authoritative evidence establishes the exact postcondition or no-effect terminal outcome | Coordinator may commit the corresponding terminal action/effect state under the existing policy |

A fresh DOM observation is useful for local reconciliation but cannot independently certify a server-side, financial, publication, messaging, or other external effect. Prefer the system-of-record API/receipt or a dedicated fixture state endpoint. If no authoritative source exists, preserve `reconcile_required`.

## 3. Mandatory dispatch envelope and receipt

Before invoking a state-changing BrowserToolset method, the host coordinator should durably persist:
- task, attempt, fencing token, session and action IDs;
- exact operation, tab/document generation, target ref and canonical argument digest;
- observation ID and precondition digest;
- policy/profile digest and approval reference/nonce;
- idempotency/effect classification and deadline;
- a unique dispatch ID and explicit transition to `dispatch_in_flight`.

The driver/host should persist a correlated dispatch receipt as soon as the driver can establish what happened, including when cancellation is observed after the underlying browser call returns. The receipt must distinguish at least:
- `not_dispatched` (proven before dispatch);
- `dispatched_outcome_unknown`;
- `driver_returned` (local call returned; not proof of application success);
- `locally_quiescent`;
- `reconcile_required`.

Do not rely solely on the SDK function-call output as the durable receipt: in the cancellation race described above, the SDK may raise before constructing that output.

## 4. Recovery protocol

1. Close the coordinator's action-admission gate for the attempt; reject new actions and stale fencing tokens.
2. Preserve the exact action/dispatch identity, approval binding and original request digest.
3. Signal cooperative driver cancellation. Do not assume it forcibly interrupts a blocking browser operation.
4. Await the original execute/driver call and helper lifecycle drain where possible. Do not create a replacement session while the old session may still act.
5. Obtain platform/supervisor evidence for local browser-process/session quiescence. If unavailable, keep the local boundary unresolved.
6. Reconcile the action against the strongest independent application source. Treat delayed visibility, eventual consistency, “not found” without authoritative semantics, and missing receipts as unknown.
7. Only after local quiescence and the applicable effect reconciliation may the coordinator release the relevant holds or admit a new attempt. A retry uses a new attempt/fencing token and a new action identity; reuse an original provider idempotency key only for an exact same provider request under that provider's documented idempotency contract.
8. Record the verifier decision separately from the adapter result. Never let a model or page content promote an uncertain action to success.

This is aligned with `DESKTOP_OPERATOR_ASYNC_EXTERNAL_EFFECT_RECONCILIATION_0.1.md` and `DESKTOP_OPERATOR_ASYNC_CANCEL_CONTROL_PLANE_0.1.md`: local worker quiescence, effect-submit drain, cancellation-command drain and authoritative provider terminal state are separate conditions.

## 5. Required negative/fault conformance cases — designed, not executed

- Cancellation is already true before dispatch: driver method is never invoked; durable evidence proves no dispatch.
- Cancellation flips while a delayed click/type method is executing: no second action is admitted; outcome remains unresolved until receipt/reconciliation.
- Driver performs a local fixture mutation and returns; cancellation flips before SDK result processing: SDK raises, but the host records the dispatch and reconciles the fixture mutation rather than retrying.
- Driver returns an acknowledgement after cancellation request: acknowledgement does not imply cancellation or no effect.
- Cancellation occurs after the browser action but before the SDK's fresh state read: no assumption that the absence of a function-call output means no action.
- Driver ignores cooperative cancellation: coordinator retains the attempt/session guard until supervisor evidence proves quiescence or state remains unresolved.
- SDK helper reports draining: caller waits for the active execute call; it does not close/replace the driver prematurely.
- Process/browser crash after dispatch but before receipt persistence: restored coordinator retains `reconcile_required`; it does not issue a duplicate non-idempotent action.
- DOM changes but authoritative application state does not: verifier rejects success.
- Application state changes but acknowledgement is lost: verifier recognizes the effect and prevents duplicate retry.
- External action is pending or lookup is eventually consistent: retain effect guard; no retry.
- A stale worker returns after a newer attempt begins: fencing rejects its coordinator writes; any external outcome is still reconciled under the original immutable action identity.

Acceptance target for a future local-only prototype: zero duplicate non-idempotent dispatches; no false `cancelled_verified`; no success without independent postcondition evidence; no retry while an effect outcome is unknown; every in-flight call ends in proven quiescence plus reconciled effect, or remains visibly `reconcile_required`.

## 6. Source evidence and limitations

Static source reviewed on 2026-12-22:
- OpenAI Python SDK `src/openai/lib/browser.py`, moving `main` branch, blob SHA `6b7688938b7c5d94196f21511296ca21889955ab`.
- Relevant implementation: `_action_result` checks cancellation in `finally`; synchronous `BrowserToolset._dispatch` and asynchronous `AsyncBrowserToolset._dispatch` process the driver result before the final state read/output construction.
- The SDK source snapshot is not a pinned package version and was not installed or executed in this investigation.

Related Factory research:
- `research/DESKTOP_OPERATOR/DESKTOP_OPERATOR_CONTRACT_0.1.md`
- `research/DESKTOP_OPERATOR/DESKTOP_OPERATOR_ASYNC_EXTERNAL_EFFECT_RECONCILIATION_0.1.md`
- `research/DESKTOP_OPERATOR/DESKTOP_OPERATOR_ASYNC_CANCEL_CONTROL_PLANE_0.1.md`
- `research/SKYDIVE/BROWSERTOOLSET_ADAPTER_CONTRACT_0.1.md`
- `research/SKYDIVE/BROWSERTOOLSET_PRE_READ_POLICY_AUDIT_0.1.md`

This document adds no implementation, runtime dependency, browser session, provider/network operation, test result, production capability or main-branch change. All conformance cases above are plans, not executed tests.
