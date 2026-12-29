# BrowserToolset synthetic model hardening — 0.2

Date: 2026-12-29  
Base: `main` at `c7de32dae099be87a17b13b6e00179c97083579d`  
Status: IMPLEMENTED_ON_RESEARCH_BRANCH / CI_PENDING / SDK_NOT_TESTED

## Scope

This is a research-only refinement of the synthetic host-boundary model already merged through PR #63. It changes no production code and does not import the OpenAI SDK or launch a browser.

## Changes

- READ-002 now checks both tab-count and compact UTF-8 JSON serialized-byte budgets. The byte count is measured from the exact compact JSON representation returned by the state projection.
- READ-006 now attempts the action through a guarded dispatch seam and asserts that cross-tab and stale-generation references produce zero action dispatches.
- CANCEL-002 now attempts a second dispatch after cancellation, asserts admission rejection, and preserves the original dispatch record rather than replacing it with the rejected attempt.
- CANCEL-004 separates a driver-return acknowledgement from an authoritative effect and from a durable receipt identifier.
- CANCEL-007 models an active execute call, a close request returning `draining`, and driver closure only after execute completion.
- CANCEL-008 persists the immutable action identity and unknown-outcome status in a temporary SQLite file, discards the original ledger object, reopens a new ledger instance and recovers the same identity/status. This is a durable-store reopen simulation, not an OS process-kill experiment.
- CANCEL-010/011 use an actual retry-decision function: unknown, pending, not-found and effect-confirmed states block retry; only authoritative `terminal_absent` allows it.
- CANCEL-012 rejects a stale worker write while separately reconciling the original immutable action identity against the synthetic system of record.
- Added a direct retry-gate test. Expected suite size is now 22 tests: 20 corpus scenarios, one corpus-inventory test and one retry-policy test.

## Verification boundary

The branch's CI result is pending. Do not claim a test pass until the PR workflow logs show successful compile and unittest steps.

Even after CI passes, this remains a deterministic host-side model. SQLite reopen is not a real process crash or distributed database test; the lifecycle is not a real browser supervisor; the system-of-record is an in-memory fixture. No SDK adapter, Playwright, browser process, profile, external network or provider has been tested. The canonical corpus remains `DESIGN_ONLY_NOT_EXECUTED` at the SDK/runtime boundary.
