# Universal AI Factory — Skydive BrowserToolset follow-up checkpoint

Date: 2026-12-25  
Repository: `sokfrut-tech/Universal-AI-Factory`  
Follow-up branch: `research/skydive-sdk-runtime-followup-2026-12-25`  
Base main at branch creation: `946bc2adc130adf9f5d98818b9a736d071e4aed2`  
Previous research PR: [#63](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/63), merged 2026-12-23  
PR #63 merge commit: `0ba4f68a8632993bb1de4798282fd1fd1ca158b8`

## Completed in this continuation

1. Reconciled earlier stale PR #63 status: PR is CLOSED / MERGED, not open.
2. Verified post-merge CI: UPKB validation run `51354678378` passed, including compile and unittest steps for the BrowserToolset synthetic conformance model. Factory Core & Scientific Center Tests run `51354678228` passed, including core and Windows recovery jobs.
3. Rechecked local environment: Python 3.13.5; Chromium at `/usr/bin/chromium`; Playwright 1.57.0 installed (not target 1.65.3); OpenAI SDK absent; no exact OpenAI 3.74.1 / Playwright 1.65.3 cached artifacts found in inspected pip cache locations; PyPI DNS unavailable. No install or browser launch attempted.
4. Added source-backed audit `research/SKYDIVE/BROWSERTOOLSET_CANCELLATION_SIGNATURE_COMPATIBILITY_0.1.md`.

## New technical finding

At pinned OpenAI Python v3.74.1, `_tool_lifecycle.invoke()` forwards the cancellation predicate only when `inspect.signature(handler)` succeeds and the handler has a parameter named `cancelled` whose kind is KEYWORD_ONLY or POSITIONAL_OR_KEYWORD. If signature inspection raises TypeError/ValueError, the handler is invoked without the predicate. A wrapper exposing only `(*args, **kwargs)` without preserving the wrapped signature also hides the named parameter. A positional-only `cancelled` parameter is not injected.

A local Python 3.13.5 experiment reproduced this exact source algorithm against representative callables: keyword-only, positional-or-keyword and functools.wraps-preserved wrapper received the predicate; opaque wrapper did not; positional-only required parameter raised TypeError. This is a Python introspection experiment, not an OpenAI SDK runtime test.

Pinned browser.py confirms `_action_result()` checks cancellation in `finally` after the handler returns. If cancellation has become true, BrowserCancelledError takes precedence before post-action `state()` is read. A driver side effect may already have occurred while the caller receives no normal result and no post-action state. This must be reconciled, not automatically retried.

## New designed cases

SIG-CANCEL-001..007 cover signature forwarding, wrapper behavior, adapter startup rejection and mutation-before-cancellation outcome. They are DESIGN_ONLY / NOT_EXECUTED at the SDK boundary.

## Still blocked

The exact adapter runtime test remains NOT_RUN. Required pins are `openai==3.74.1` and `playwright==1.65.3`; OpenAI SDK is absent, exact wheel cache was not found, and PyPI DNS failure prevents installing exact versions. Do not substitute Playwright 1.57.0. No Responses API request or API key is needed for the planned helper-level test, but exact packages must be present.

## Next action

When package access is available, use a disposable environment only. Test direct `AsyncBrowserToolset.execute()` with a synthetic local page and a mutating click handler. Independently assert page mutation after BrowserCancelledError, and test that the cancellation predicate reaches each registered handler. Keep post-dispatch cancellation reconcile-required unless authoritative evidence establishes terminal absence. No Factory runtime integration until this evidence exists.

## Change boundary

Research documentation only. No production source, runtime dependency, workflow, SQL schema, secret, API key, browser profile, external provider, deployment, or main branch changed.


## Follow-up PR created — 2026-12-25

- Draft PR #79: https://github.com/sokfrut-tech/Universal-AI-Factory/pull/79
- Branch HEAD at PR creation: `6fa839ed36feafa6b388f7209c0b731345484d3f`; base main `946bc2adc130adf9f5d98818b9a736d071e4aed2`.
- PR state OPEN / DRAFT / UNMERGED; GitHub reports mergeable=true at last read.
- No push or pull_request Actions runs were listed at the first post-creation query. Recheck after GitHub workflow dispatch settles; no CI result is claimed here.

## Follow-up — 2026-12-26: narrowed SDK runtime dependency gate

A fresh read of pinned OpenAI Python v3.74.1 `browser.py` and `_tool_lifecycle.py` established that BrowserToolset does not import Playwright. `AsyncBrowserToolset` accepts a supplied async driver. Thus the first exact SDK runtime test does not require Playwright or Chromium: use a fake in-memory async driver with `state()` and `click(..., *, cancelled=None)`, mutate state, flip cancellation after mutation, and assert the mutation remains while `BrowserCancelledError` is raised and post-action state is skipped.

Revised gates:
- Stage A: exact `openai==3.74.1` package plus its dependencies; SDK-only fake-driver test. No API key, network request, Playwright, or browser required.
- Stage B: exact `playwright==1.65.3` plus isolated Chromium fixture for separate driver integration.

This reduces the immediate dependency blocker from two exact packages to the OpenAI SDK package and its dependencies. PyPI DNS is still unavailable, so Stage A and B remain NOT_RUN. No package installation, browser launch, repo runtime code, or production integration occurred in this continuation.
