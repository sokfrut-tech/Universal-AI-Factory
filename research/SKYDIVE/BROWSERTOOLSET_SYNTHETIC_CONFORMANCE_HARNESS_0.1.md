# BrowserToolset synthetic conformance harness — 0.1

Date: 2026-12-22  
Status: IMPLEMENTED_AS_RESEARCH_MODEL / LOCAL_TESTS_PASS / SDK_NOT_TESTED  
Scope: host-side read and cancellation safety invariants for the 20-case BrowserToolset design corpus.

## What was added

- `prototype/python/browser_toolset_conformance.py`: deterministic in-memory page, session-owned tab projection, origin and document-generation checks, scoped element refs, durable-dispatch identity, cancellation/admission state, local-quiescence hold, effect reconciliation and stale-worker fencing.
- `prototype/python/test_browser_toolset_conformance.py`: 20 scenario tests (READ-001–READ-008 and CANCEL-001–CANCEL-012) plus one inventory/status test.

## Local verification

An earlier local snapshot of the model passed `py_compile` and 21 `unittest` tests under Python 3.13. The branch was subsequently refined to validate the consent callback context, origin changes after approval, distinct in-read and final-state TOCTOU cases, and corpus-backed test inventory. The exact final branch revision has not been rerun locally in this session; the earlier PASS must not be presented as final-HEAD verification. GitHub Actions currently does not assign a runner, so CI is NOT_RUN.

The scenarios are mapped one-to-one to the canonical JSON corpus and assert bounded same-session state, pre-read consent context, origin rejection after approval but before content access, stale-generation suppression during and after a read, cross-tab/stale ref rejection, refusal privacy, pre-dispatch cancellation, closed admission during in-flight cancellation, post-effect cancellation ambiguity, non-authoritative local acknowledgements, retained resource holds without trusted quiescence, draining semantics, stable identity after a missing receipt, DOM-only verification rejection, lost-ack reconciliation, pending-effect retry blocking and stale-worker fencing.

## Interpretation and limitations

This is a **host-boundary model test**, not an OpenAI SDK conformance test. The fake driver and synthetic page implement the expected safety properties directly. Passing tests show that this small model produces the expected classifications for its fixtures; they do not prove that the SDK, a real driver, browser process, browser profile, network boundary, operating system supervisor, or external application behaves the same way.

In particular:

- No OpenAI SDK package or source was imported or executed.
- No Playwright/browser process, user profile, account, external site, network request, API key or provider was used.
- The cancellation/crash scenarios are deterministic state-model simulations, not process-kill or distributed-system experiments.
- The harness does not certify external side effects or exactly-once behavior.
- The source corpus remains design-only; this harness does not change the corpus status to SDK/runtime verified.

## Next verification boundary

A separate adapter-level test must use a pinned SDK version and an isolated local browser fixture, with no user profile and no external network. That step remains blocked until its exact SDK/driver API and sandbox boundary are pinned and reviewed. Do not connect this model to production or interpret its PASS as permission to retry ambiguous external actions.
