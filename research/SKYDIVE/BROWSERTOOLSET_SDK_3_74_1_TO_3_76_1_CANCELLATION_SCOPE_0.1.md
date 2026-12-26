# BrowserToolset cancellation scope across OpenAI Python SDK 3.74.1–3.76.1

**Date:** 2026-12-26  
**Status:** RESEARCH_ONLY / STATIC_SOURCE_COMPARISON / NOT_RUNTIME_VERIFIED

## Executive finding

OpenAI Python SDK 3.75.0 added a cancellation fix for the higher-level Responses tool runners: a cancellation predicate is propagated into one SDK request so that retry attempts stop before another HTTP POST is dispatched after cancellation. The fix is specifically about Responses API request retries (for example, retrying a 503 after backoff).

It does **not** change the BrowserToolset action-dispatch cancellation path audited in 3.74.1. Across tags v3.74.1, v3.75.0 and v3.76.1, the exact source blob SHAs for `src/openai/lib/browser.py` and `src/openai/lib/_tool_lifecycle.py` are unchanged. Therefore the previously identified post-handler cancellation ambiguity remains in the reviewed source: a driver mutation can complete, the SDK can then raise BrowserCancelledError, and the normal output/final state can be absent. This is not evidence that the mutation did not happen.

## Exact source comparison

Repository: https://github.com/openai/openai-python

| File | v3.74.1 | v3.75.0 | v3.76.1 |
|---|---|---|---|
| `src/openai/lib/browser.py` | `6b7688938b7c5d94196f21511296ca21889955ab` | same | same |
| `src/openai/lib/_tool_lifecycle.py` | `021a81c55aebf4e830baeba778730234175ed045` | same | same |
| `src/openai/lib/responses_tool_runner.py` | `5e39fbc5aa9628714be31cd7229c8a83e8dab65a` | `77b473a1a0dc8fc1dd946951eef9c1b72e567f84` | same as 3.75.0 |
| `src/openai/_retry.py` | `e323c2be9192d4337a32ac7d7470be8ede7d70b6` | `7321f4adf23480846b73a2b5000871e1111fe963` | same as 3.75.0 |

Tags and upstream commit:
- v3.74.1: https://github.com/openai/openai-python/releases/tag/v3.74.1
- v3.75.0: https://github.com/openai/openai-python/releases/tag/v3.75.0
- v3.76.1: https://github.com/openai/openai-python/releases/tag/v3.76.1
- Fix commit: https://github.com/openai/openai-python/commit/2e6187e21368ab838aa9d866517fe7908d441644

## What changed in 3.75.0

The upstream fix commit message describes a concrete failure: in 3.74.1 a Responses tool runner could send another POST after the caller cancelled during a retry wait (for example, following a 503), potentially discarding a later successful reply.

The 3.75.0 changes:
- add a cancellation scope associated with the specific client/request;
- propagate the runner's stop check into one SDK request;
- check cancellation around retry wait and before a subsequent attempt is dispatched;
- preserve request configuration, custom headers and strict response validation;
- keep nested independent requests on the same client outside the consumed cancellation scope;
- preserve attempted/completed tool-call IDs in the cooperative-stop error.

The upstream commit reports mock-transport tests for sync and async runners, including a stop during retry wait reducing three POST attempts to one. This is upstream-reported test evidence, not a local execution by this project.

## What did not change

The BrowserToolset and lifecycle source blobs are identical in all three tags. The 3.75.0 retry fix is not a BrowserToolset driver fix and does not:
- undo or determine the result of a browser click that already reached the driver;
- guarantee that a cancelled in-flight browser mutation had no effect;
- force-stop an arbitrary driver method;
- supply the missing post-action browser state when cancellation interrupts result construction;
- reconcile local browser state with a remote/business effect.

Accordingly, keep the existing host rule: after cancellation once a mutation may have been dispatched, record the outcome as unknown/reconcile-required until independent state evidence resolves it. Never retry merely because the caller received a cancellation exception.

## Implication for the staged test plan

1. **Stage A remains pinned to openai==3.74.1** when reproducing the original baseline. Use a fake in-memory async driver and SDK-only direct tool dispatch; no Playwright, browser, API key or network request is required for that test.
2. Add a separate **ResponsesToolRunner retry-cancellation regression comparison** if the exact package can be installed: 3.74.1 should reproduce the retry-after-stop behavior and 3.75.0 should stop before the next POST using a mock transport. This is a separate SDK feature from BrowserToolset.
3. For BrowserToolset post-handler cancellation, compare 3.74.1 and 3.76.1 only as a regression guard: identical relevant source means no source-level fix was introduced in these versions.
4. **Stage B** still requires the separately pinned Playwright dependency (package extra says 1.65.3) and an isolated local browser driver. Do not mix that requirement into Stage A.

## Verification boundary

- Performed: exact GitHub tag source fetches for four files across three versions; exact blob SHA comparison; inspected upstream fix commit and its diff/message.
- Not performed: installation/import of openai==3.74.1, 3.75.0 or 3.76.1; SDK runtime test; Playwright install; browser launch; live API request; real provider or personal browser interaction.
- No conclusion is made about versions after 3.76.1 or future fixes.

## Decision

Keep PR #79 research-only and Draft. The new finding narrows the issue taxonomy: **Responses API retry cancellation was fixed in 3.75.0; BrowserToolset post-dispatch effect ambiguity remains in unchanged source through 3.76.1.** The next useful execution is a package-pinned, mock-transport regression test for the ResponsesToolRunner fix, alongside the previously planned SDK-only BrowserToolset fake-driver test.
