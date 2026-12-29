# Pinned OpenAI Python BrowserToolset source audit — v3.74.1

Date: 2026-12-22  
Status: PINNED_SOURCE_REVIEW / FAKE_DRIVER_ADAPTER_TESTED / REAL_BROWSER_NOT_TESTED  
Scope: exact upstream SDK release and its BrowserToolset cancellation, read approval, state and lifecycle behavior.

## 1. Pinned upstream identity

- Repository: https://github.com/openai/openai-python
- Release: [v3.74.1](https://github.com/openai/openai-python/releases/tag/v3.74.1), published 2026-12-18.
- Exact tag commit: `e50441c3e4c1fdd8803d23fc84d7c8dbdf49ee25`.
- `pyproject.toml` declares package version `3.74.1`, Python `>=3.10`, Apache-2.0; optional `provider-browser` extra pins `playwright==1.65.3`.
- Pinned source blobs:
  - `src/openai/lib/browser.py`: `6b7688938b7c5d94196f21511296ca21889955ab`.
  - `src/openai/lib/_tool_lifecycle.py`: `021a81c55aebf4e830baeba778730234175ed045`.
  - `tests/lib/test_browser.py`: `4d05211cc23b54aae0b0a7f7f5975db6f64678f5`.
  - `pyproject.toml`: `3522b0f7f68489cb7c15c9fef45b451420df8003`.

This replaces the previous moving-`main` source reference for the next adapter design. No SDK package was installed and no Factory runtime dependency was added.

## 2. Confirmed source behavior

### Caller-owned driver and network boundary

The module header says drivers own the browser and only direct URLs are checked in the helper; network isolation belongs to the driver. The `BrowserDriver` protocol is a caller-owned browser contract. The SDK helper does not provision an isolated browser, profile, process boundary, DNS/IP policy or network namespace.

Source: [browser.py L1-L4](https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/browser.py#L1-L4), [L340-L350](https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/browser.py#L340-L350).

### Member selection is not state redaction

- `members=[...]` is the restrictive selected-member set; unknown, duplicate or non-string entries are rejected.
- `additional_members` is an extension to the default set, not a restrictive allowlist.
- The two arguments cannot be supplied together.
- The generated tool descriptions say results include current tabs.
- `list_tabs` is derived from `state()`; excluding the list-tabs member does not remove state attached to other operation outputs.
- Several powerful members are explicit-only by default, including `run_script`, diagnostics, coordinate/held-key actions and file transfers. Factory must not expose them by default.

Source: [browser.py L1265-L1345](https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/browser.py#L1265-L1345).

### Read approval occurs before state acquisition

For a selected `confirm_reads` member, the SDK constructs `BrowserReadConfirmContext` with `phase="before_read"` and `state=None`, then calls the consent callback before obtaining `driver.state()`. The callback is a consent gate, not an origin, tab or document-generation authorization. A refused read returns a fixed refusal result without exposing page state/content through that path.

The subsequent state/read sequence is not an immutable document lock. Factory driver code must re-resolve the explicit session-owned tab and check origin, target and document generation immediately before reading, then reject mixed-generation results.

Source: [browser.py L340-L345](https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/browser.py#L340-L345), [L1461-L1565](https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/browser.py#L1461-L1565).

### Cancellation can occur after the driver method returns

The synchronous and asynchronous dispatch paths both:
1. obtain a pre-action state;
2. invoke the driver handler;
3. pass the returned value through `_action_result`;
4. check cancellation again;
5. only then obtain the final state and construct the ordinary function-call output.

`_action_result` performs result validation/snapshotting and calls `_check_cancelled(cancelled)` in a `finally` block. Therefore a state-changing driver may return after performing its effect, then the SDK raises `BrowserCancelledError` before the normal output/final-state envelope is constructed. Missing output is not proof of no dispatch or no effect.

The upstream test `test_browser_post_handler_cancel_precedes_output_validation` is parameterized for sync/async and for complete/partial screenshot results. It makes the driver set the cancellation flag before returning, expects `BrowserCancelledError`, and asserts there is no completed/invalid-output diagnostic.

Source: [browser.py L744-L757](https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/browser.py#L744-L757), [sync dispatch L1461-L1628](https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/browser.py#L1461-L1628), [async dispatch L1720-L1898](https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/browser.py#L1720-L1898), [upstream regression test L1655-L1682](https://github.com/openai/openai-python/blob/v3.74.1/tests/lib/test_browser.py#L1655-L1682).

### `close()` means admission closed, not quiescence

The SDK's `ToolLifecycle.close()` sets the closed flag and returns `draining` if a call is active, otherwise `closed`. It does not terminate the active call or forcibly close the caller-owned driver. The BrowserToolset docstring explicitly says to await the current execute call before closing that driver.

Factory must keep the session/resource guard while status is `draining`; local quiescence requires separate evidence from the supervisor/driver lifecycle.

Source: [browser.py L1326-L1328](https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/browser.py#L1326-L1328), [_tool_lifecycle.py L47-L74](https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/_tool_lifecycle.py#L47-L74).

### File transfer outcomes preserve uncertainty

The SDK's file outcome schema allows `interrupted` with effect `none` or `unknown`, and cleanup can remain `pending`. A terminal file-call result is not proof of a later application/business action.

Source: [browser.py L1097-L1125](https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/browser.py#L1097-L1125), [L1200-L1223](https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/browser.py#L1200-L1223).

## 3. Factory integration requirements reaffirmed

1. Pin `openai==3.74.1` for any future adapter-level test; do not use an unpinned `main` branch or floating SDK version.
2. Keep the explicit minimal `members=[...]` allowlist. Do not rely on `additional_members` for least authority.
3. Treat state metadata as an output data surface; scope and sanitize `driver.state()` to the current task session.
4. Treat `confirm_reads` as consent only. Enforce origin, ownership, data class and generation inside trusted driver/host code after approval.
5. Reject null/ambient tab targeting where Factory policy requires an explicit session-owned tab.
6. Treat cancellation after dispatch, missing function-call output, timeout and `draining` as ambiguous until separately reconciled.
7. Hold the resource guard until local driver/session quiescence is proven; independently reconcile application effects before any retry.
8. Keep network egress enforcement outside the SDK URL callback, in the driver/process/network boundary.
9. Do not expose `run_script`, diagnostics, coordinate/held-key methods or file transfer in the first adapter slice.

## 4. Verification limits

This is a pinned source and upstream-test inspection, not an execution of v3.74.1. The upstream regression test source exists, but this audit did not run the upstream SDK test suite. No BrowserToolset, Playwright browser, user profile, API key, external site or provider was used. The Factory synthetic harness remains a separate host-boundary model and is not promoted to SDK conformance.

## 5. Next step

Design a separate local adapter test against exact `openai==3.74.1` and `playwright==1.65.3`, using a disposable synthetic local page and explicit offline/no-external-egress enforcement. First inspect the browser driver guide and choose a compatible, testable driver seam. Do not add the dependency or run browser processes in Factory until the sandbox contract is reviewed.


## 6. Current official driver-guide reconciliation — 2026-12-22

The current OpenAI API guide, [Browser and desktop drivers](https://developers.openai.com/api/docs/guides/tools-computer-use-sdk-drivers), was checked against the pinned source review. It reinforces and adds these host requirements:

- The application owns the browser/desktop session, permissions and cleanup; the SDK dispatches calls but does not own the environment.
- The SDK returns current tab state after ordinary operations, including failures. A refused protected read is the exception and returns a fixed refusal without page state/content.
- State must exclude credentials and private information from titles/URLs. The guide documents legacy URL projection (HTTP(S) origin only; paths, query and fragment excluded), a 2,048-byte UTF-8 reported-value limit, and V1 title truncation at 1,024 UTF-8 bytes. These bounds do not replace data-class/privacy policy.
- The default browser helper exposes 18 methods when implemented and derives `list_tabs`; six additional scoped/pointer methods and diagnostics/scripts/file methods are opt-in. Factory should expose only its explicit minimal allowlist.
- Null tab IDs are accepted for most methods; `type` with null target and `key` use current focus. For page-specific consent, bind the original target and reject ambient-focus operations.
- The SDK does not cap total structured-read element count, option count, page-text size or full report size. Driver-owned work, element and byte budgets remain mandatory.
- Element/scope refs must be invalidated when tab, document, generation or visibility changes; recheck immediately before mutation.
- URL approval checks only requested navigation. Redirects, popups, page scripts and embedded resources require a separate browser/environment egress policy.
- `run_script` executes with page privileges; file methods need separate one-use task-scoped file approval. Keep all of these disabled in the initial adapter.
- Cooperative `cancelled` callbacks cannot forcibly stop arbitrary in-progress driver methods or undo effects. A `draining` helper must remain owned until the original call completes.

This is documentation reconciliation, not a runtime test. It does not change the pinned v3.74.1 source identity or authorize installing dependencies.


## Runtime test boundary update — 2026-12-29

The pinned SDK was executed in GitHub Actions against an in-memory fake driver using exact `openai==3.74.1`. UPKB validation run [#1388](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/52589080922) passed five adapter tests: exact package version, sync and async post-handler mutation followed by `BrowserCancelledError`, and sync/async pre-dispatch cancellation. This upgrades the prior static source review to a narrow SDK/fake-driver runtime test. It does not test Playwright, a real browser process, an external application or network side effects.
