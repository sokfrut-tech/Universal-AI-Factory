# BrowserToolset cancellation signature compatibility audit — 0.1

Date: 2026-12-25  
Repository: `sokfrut-tech/Universal-AI-Factory`  
Status: RESEARCH_ONLY / STATIC_SOURCE_AUDIT + PYTHON_INTROSPECTION_EXPERIMENT / NOT_SDK_RUNTIME_VERIFIED  
OpenAI Python SDK pin: `v3.74.1`, tag commit `e50441c3e4c1fdd8803d23fc84d7c8dbdf49ee25`

## Scope

Follow-up to the merged Skydive/BrowserToolset research in PR #63. This note narrows the driver cancellation contract: when the SDK forwards its cooperative cancellation predicate to driver methods, and how Python wrappers can silently prevent that forwarding.

No OpenAI SDK package was installed or imported. No browser was launched. The experiment below reproduces the exact `invoke()` source logic against Python callables; it is not an execution of OpenAI SDK v3.74.1.

## Source-backed behavior

Pinned source: `src/openai/lib/_tool_lifecycle.py`, blob SHA `021a81c55aebf4e830baeba778730234175ed045`.

The SDK's `invoke(handler, *args, cancelled=...)`:

1. Calls `inspect.signature(handler)`.
2. If signature inspection raises `TypeError` or `ValueError`, calls `handler(*args)` without the cancellation predicate.
3. Otherwise looks up a parameter literally named `cancelled`.
4. Injects the predicate as a keyword only if that parameter is `KEYWORD_ONLY` or `POSITIONAL_OR_KEYWORD`, and it was not already bound by the positional arguments.
5. Calls the handler without injection for all other signatures.

Consequences:

- Recommended driver shape: `def click(self, action, *, cancelled: Callable[[], bool] | None = None): ...`.
- A positional-or-keyword `cancelled` parameter is also supported.
- A positional-only `cancelled` parameter is not injected. If it is required, the handler call can fail with `TypeError`.
- A decorator using `functools.wraps` normally preserves an inspectable wrapped signature.
- A wrapper exposing only `(*args, **kwargs)` without a preserved `__wrapped__` signature hides the named parameter; the SDK does not infer that `**kwargs` accepts cancellation and does not inject it.
- A driver method that does not receive the predicate can still run, but it cannot cooperatively observe this SDK cancellation signal.

The SDK's pinned `browser.py` source blob is `6b7688938b7c5d94196f21511296ca21889955ab`. In `_dispatch()`, the SDK invokes the handler, then passes the returned result to `_action_result()`. `_action_result()` checks cancellation in a `finally` block. If cancellation became true after the handler's effect but before result processing completes, `BrowserCancelledError` can take precedence over a successful handler return. The subsequent post-action `state()` read is not reached on that exception path. Thus the caller may receive neither a normal tool output nor the post-action browser state, even though the driver may already have changed the page.

This is not a rollback protocol and is not proof that the action had no effect.

## Local Python introspection experiment

Environment: Python 3.13.5. The experiment reproduced the exact `invoke()` signature-selection logic from the pinned source and exercised representative callables. Results:

| Handler shape | Predicate forwarded? | Observation |
|---|---:|---|
| Keyword-only `cancelled` | Yes | Expected callback identity observed |
| Positional-or-keyword `cancelled` | Yes | Expected callback identity observed |
| Positional-only `cancelled` | No | Required positional-only form raised `TypeError` |
| Decorator preserving signature with `functools.wraps` | Yes | Underlying handler received callback |
| Opaque decorator exposing only `*args, **kwargs` | No | Underlying handler received no callback |

This verifies Python introspection behavior under a local reproduction of the source algorithm. It does **not** verify the SDK package, its dispatch stack, or a real browser action.

## Adapter requirements

For a future Factory adapter:

1. Define every effectful handler with an explicit keyword-only `cancelled` parameter.
2. Preserve signatures through decorators and dependency-injection wrappers; do not rely on opaque `*args, **kwargs` wrappers.
3. Add a conformance check that introspects every registered effectful handler and fails closed if the cancellation parameter is absent or not keyword-capable.
4. Add a test proving the exact predicate reaches the driver and can be polled between bounded sub-steps.
5. Persist a stable action/attempt identity before dispatch. Record dispatch and effect receipts separately.
6. If cancellation is observed after dispatch, classify the effect as unknown/reconcile-required unless authoritative evidence proves terminal absence. Do not retry merely because the SDK raised `BrowserCancelledError`.
7. Because the SDK may not return post-action state on this path, obtain independent reconciliation evidence from the driver/system of record; do not infer success or absence from the exception alone.

## Future conformance cases — designed, not executed

- SIG-CANCEL-001: keyword-only predicate is forwarded.
- SIG-CANCEL-002: positional-or-keyword predicate is forwarded.
- SIG-CANCEL-003: `functools.wraps` wrapper preserves predicate forwarding.
- SIG-CANCEL-004: opaque wrapper fails the adapter's startup signature gate.
- SIG-CANCEL-005: positional-only parameter is rejected by adapter validation before dispatch.
- SIG-CANCEL-006: driver commits a synthetic local mutation, cancellation flips before handler return, SDK exception path is reconciled as effect-unknown rather than retried.
- SIG-CANCEL-007: SDK exception path omits post-action state; adapter must not treat it as a negative observation.

All seven are DESIGN_ONLY / NOT_EXECUTED at the SDK boundary.

## Environment and dependency gate

- Python 3.13.5 available.
- Chromium executable exists at `/usr/bin/chromium`.
- Installed Playwright is `1.57.0`; required test target remains `1.65.3`.
- OpenAI SDK distribution is absent.
- No exact cached artifacts for `openai==3.74.1` or `playwright==1.65.3` were found in the inspected pip cache locations.
- PyPI DNS lookup previously failed with `Temporary failure in name resolution`.
- No substitute package versions were installed; no browser launched; no API key or Responses API request used.

## PR #63 closure evidence

PR #63 was merged on 2026-12-23 at merge commit `0ba4f68a8632993bb1de4798282fd1fd1ca158b8`.

On that merge commit:
- UPKB validation run `51354678378` completed successfully; its job included successful steps for compiling and running the BrowserToolset synthetic conformance contracts.
- Factory Core & Scientific Center Tests run `51354678228` completed successfully, including core and Windows recovery jobs.

These CI results validate the merged repository workflows and synthetic model. They do not execute the pinned OpenAI SDK adapter test described above.

## References

- OpenAI Python v3.74.1 release: https://github.com/openai/openai-python/releases/tag/v3.74.1
- Pinned lifecycle source: https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/_tool_lifecycle.py
- Pinned BrowserToolset source: https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/browser.py
- Merged PR #63: https://github.com/sokfrut-tech/Universal-AI-Factory/pull/63
- Merge commit: https://github.com/sokfrut-tech/Universal-AI-Factory/commit/0ba4f68a8632993bb1de4798282fd1fd1ca158b8

## Change boundary

Research documentation only. No Factory runtime, production source, dependency manifest, SQL schema, workflow, secret, API key, browser profile, external provider, or deployment changed.

## Follow-up source audit — 2026-12-26: SDK-only test boundary

A second pass over the exact v3.74.1 source narrows the dependency requirement for the first runtime test:

- `browser.py` imports the SDK's own modules and `httpx2`, but does not import Playwright. `AsyncBrowserToolset` accepts an application-supplied async driver; it is not coupled to a Playwright implementation.
- The SDK's `AsyncBrowserToolset._dispatch()` calls the registered driver handler via `invoke(..., cancelled=...)`, then `_action_result()` checks cancellation in `finally`. Only after that does it obtain the post-action state. If `_action_result()` raises `BrowserCancelledError`, that post-action state path is skipped.
- Therefore the first exact SDK runtime test can use a minimal in-memory fake async driver with `state()` and `click(..., *, cancelled=None)`. It can mutate an in-memory page-state variable, flip cancellation after the mutation, and assert both the persisted mutation and the raised `BrowserCancelledError`. This exercises the actual pinned SDK dispatch and cancellation path without Playwright, Chromium, a browser profile, API key, or network request.
- Playwright `1.65.3` is only needed for a later separate driver-integration test, not for the SDK helper-level cancellation test. This corrects the earlier over-broad dependency gate; it does not remove the need for the exact `openai==3.74.1` package and its declared runtime dependencies.

### Revised staged verification

1. **Stage A — SDK-only:** obtain/install `openai==3.74.1` and its normal dependencies in a disposable environment; no Playwright requirement. Run `AsyncBrowserToolset.execute()` with the fake async driver, verify callback forwarding, mutation-before-cancellation, `BrowserCancelledError`, missing post-action state, and reconcile-required classification.
2. **Stage B — driver integration:** separately obtain `playwright==1.65.3` and run a local isolated browser fixture with Chromium. This validates the Playwright adapter/driver, not the SDK's cancellation core.

Source references: pinned `browser.py` blob `6b7688938b7c5d94196f21511296ca21889955ab`; pinned `_tool_lifecycle.py` blob `021a81c55aebf4e830baeba778730234175ed045`. This is static source evidence and a revised test design only. Neither Stage A nor Stage B has been executed. PyPI DNS remains unavailable; no package was installed and no browser launched.