# BrowserToolset driver-cooperative-cancellation audit — 0.1

Date: 2026-12-22  
Status: PINNED_SOURCE_REVIEW / DESIGN_ADDENDUM / NOT_RUNTIME_VERIFIED  
Scope: PR #63; exact OpenAI Python SDK v3.74.1 driver cancellation seam and current official driver-guide reconciliation.

## 1. Finding

The SDK has two distinct cancellation layers:

1. **SDK dispatch cancellation:** the helper checks the caller predicate before and after the driver method. The post-handler check can raise `BrowserCancelledError` after a mutating method has returned, before the ordinary output/final-state envelope is constructed.
2. **Driver-cooperative cancellation:** the SDK can pass the same predicate into a driver method if that method's inspectable signature declares a parameter named `cancelled`. The driver may poll it during waits or other long-running work.

The second layer is opt-in and cooperative. It is not a forced interrupt, process kill, rollback, or proof that an external effect did not happen.

## 2. Pinned source evidence

Exact upstream release:
- Repository: `openai/openai-python`
- Tag: `v3.74.1`
- Tag commit: `e50441c3e4c1fdd8803d23fc84d7c8dbdf49ee25`
- `src/openai/lib/browser.py` blob: `6b7688938b7c5d94196f21511296ca21889955ab`
- `src/openai/lib/_tool_lifecycle.py` blob: `021a81c55aebf4e830baeba778730234175ed045`
- `docs/browser.md` blob: `e6ed115eda4167fa967fb9d384c37273cc03d8d2`
- `docs/browser-navigation.md` blob: `261b209de2a619155b2b1e9a59cb5ffe668fa72d`

Pinned implementation `invoke(handler, *args, cancelled=...)`:
- obtains `inspect.signature(handler)`;
- if signature inspection raises `TypeError` or `ValueError`, invokes `handler(*args)` without the cancellation keyword;
- otherwise looks for a parameter literally named `cancelled`;
- forwards the predicate by keyword when that parameter is positional-or-keyword or keyword-only and is not already bound by the positional arguments;
- otherwise invokes the handler without it.

The official pinned browser guide documents optional keyword-only `cancelled` on browser driver methods, including `state`, navigation, reads, input and opt-in methods. It says the SDK passes the caller predicate only when the method declares it; existing signatures remain compatible. The implementation is slightly broader than the docs: it also forwards to a positional-or-keyword `cancelled` parameter.

The navigation guide describes `wait_for(action, *, cancelled)` as an example and explicitly warns that a local waiter deadline cannot prove remote work stopped.

## 3. Integration consequences

- A driver that needs prompt cooperative cancellation should expose a transparent, inspectable method signature with an explicit keyword-only `cancelled` parameter and poll it at safe boundaries.
- Decorators/wrappers should preserve their signature metadata (for example, Python `functools.wraps`). An opaque callable whose signature cannot be inspected will not receive the predicate through this SDK helper.
- A driver method without the parameter remains callable for backward compatibility, but the SDK cannot inject the predicate into its internal work. The outer helper may still detect cancellation after the method returns.
- A driver must not treat a true predicate as evidence of no effect if it has already dispatched a click, submit, navigation or external request. Persist the dispatch identity before effectful work and report/reconcile what happened.
- Polling must not introduce unsafe partial effects. For a multi-step method, check cancellation before each new effectful step; after a dispatched step, record its outcome as completed or unknown before stopping.
- Do not use a local timeout or task cancellation to release the browser/session guard. Wait for the original call and independent local-quiescence evidence; reconcile application effects separately.

## 4. File outcome schema scope — important distinction

The four-field result `{version, status, effect, cleanup}` and the statuses `completed/refused/unknown/interrupted` are specifically validated for the SDK's `upload_file` and `download_file` members through `_file_result`. They are not a generic result envelope for `click`, `type`, `navigate`, or arbitrary BrowserToolset methods.

The pinned source's `_action_result` invokes `_file_result` only when the member is in `_FILE_TRANSFERS`. Ordinary browser action methods return a string or `None` (with the SDK's standard state/output handling). Factory must maintain its own durable action/dispatch/effect receipt for browser mutations; it must not assume the file-transfer outcome schema covers them.

## 5. Designed conformance additions — NOT EXECUTED

These are proposed additions to the adapter-level test suite, not changes to the existing 20-case corpus and not test results:

- **COOP-CANCEL-001:** keyword-only `cancelled` is forwarded to an inspectable async driver; driver observes a stop request during a bounded wait and exits without starting the next effectful step.
- **COOP-CANCEL-002:** positional-or-keyword `cancelled` is also forwarded by the pinned implementation; confirm this compatibility behavior without relying on it in the public contract.
- **COOP-CANCEL-003:** legacy method without `cancelled` remains callable; demonstrate that an in-flight blocking operation is not forcibly interrupted by the helper.
- **COOP-CANCEL-004:** opaque wrapper whose signature inspection fails does not receive `cancelled`; host rejects this driver shape for cancellable operations or wraps it with a transparent signature.
- **COOP-CANCEL-005:** cancellation flips after a mutating click returns; helper raises, while independent fixture state confirms the mutation; coordinator records ambiguous/confirmed effect and does not retry.
- **COOP-CANCEL-006:** cancellation is true before dispatch; verify no driver effect begins and durable host evidence supports no-dispatch classification.

Required evidence includes driver invocation counters, dispatch journal receipt, predicate observations, exception/output behavior, fixture system-of-record state, and process/session quiescence. A fake predicate-only model cannot certify real browser interruption.

## 6. Source-level scope and limitations

Reviewed statically at the exact v3.74.1 tag; no SDK import or test suite was executed. No Playwright browser was launched. No API key, Responses API call, user profile, external site/provider or network effect was used. The existing pinned post-handler cancellation upstream test still exercises screenshot, not a mutating click/type. The exact local SDK mutation test remains **BLOCKED / NOT_RUN** because the required SDK is not installed and package-index DNS is unavailable in this environment.

Decision: preserve the existing no-retry/reconcile-required rule. For any future driver, require inspectable cooperative-cancellation signatures where long operations exist, but keep durable host dispatch/effect receipts as the authority.
