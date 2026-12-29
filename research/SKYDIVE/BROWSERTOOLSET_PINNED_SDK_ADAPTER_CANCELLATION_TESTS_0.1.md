# Pinned BrowserToolset SDK adapter cancellation tests — 0.1

Date: 2026-12-29  
Status: SDK_FAKE_DRIVER_TESTS_PASS / CI_VERIFIED / REAL_BROWSER_NOT_TESTED  
Target: `openai==3.74.1`, upstream tag `v3.74.1`, commit `e50441c3e4c1fdd8803d23fc84d7c8dbdf49ee25`.

## Purpose

The earlier synthetic host-boundary model tests Factory-side invariants without importing the SDK. This small second layer executes the pinned SDK itself against an in-memory fake driver to test one narrow SDK boundary: a driver mutation can complete before the SDK raises `BrowserCancelledError` and suppresses the ordinary function-call output.

## Tests

File: `research/SKYDIVE/prototype/python/pinned_sdk_browsertoolset_adapter_tests.py`

Five unittest cases cover:

1. Exact installed distribution version is `3.74.1`.
2. Sync `BrowserToolset`: fake `click()` commits a fixture effect, sets cancellation, returns; SDK then raises `BrowserCancelledError`. Test asserts the effect remains, one driver call occurred, no final state read occurred, and the final diagnostic is action/cancelled rather than completed.
3. Async `AsyncBrowserToolset`: same post-handler mutation/cancellation boundary.
4. Sync and async pre-dispatch cancellation do not invoke state or click handlers.

The test deliberately declares a `cancelled` parameter on each fake click handler. This exercises the pinned SDK's cooperative cancellation forwarding seam. The fake handler does not call the predicate itself; it records the effect and returns, allowing the SDK's post-handler cancellation check to run.

## CI integration

The UPKB validation workflow installs only the exact SDK distribution for this research test step, compiles the test module, and runs the four adapter tests. This is a CI-only test dependency; no Factory runtime dependency or application code is added.

## Isolation and limits

- No Playwright package or browser process is used.
- No API client is created; no API key or provider request is needed.
- The driver is an in-memory Python object; no external site, local server, profile, filesystem mutation or network request is performed by the test.
- The effect is a synthetic fixture list append, not a real application side effect.
- A passing test confirms this SDK release can raise cancellation after the fake driver has committed its simulated mutation. It does not prove a specific browser driver, OS process, remote application or external service behaves identically.
- It does not establish exactly-once semantics or authorize retries. After dispatch, a cancellation exception still requires authoritative reconciliation before retry.
- CI verification: UPKB validation run [#1388](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/52589080922) completed successfully on 2026-12-29. It installed `openai==3.74.1`, compiled this module, and ran all five tests successfully (0 failures/errors). The log shows both sync and async mutation-before-cancellation cases passing, both pre-dispatch cases passing, and the exact-version assertion passing.

## References

- Pinned source audit: `research/SKYDIVE/BROWSERTOOLSET_PINNED_SDK_AUDIT_3.74.1.md`
- Adapter test plan: `research/SKYDIVE/BROWSERTOOLSET_PINNED_SDK_ADAPTER_TEST_PLAN_0.1.md`
- Upstream implementation: https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/browser.py
- Upstream lifecycle helper: https://github.com/openai/openai-python/blob/v3.74.1/src/openai/lib/_tool_lifecycle.py
- Upstream regression test: https://github.com/openai/openai-python/blob/v3.74.1/tests/lib/test_browser.py
