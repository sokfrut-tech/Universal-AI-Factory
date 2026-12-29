# 2026-12-29 — PR #63 Skydive post-merge verification and model audit

- Fresh GitHub check: PR #63 is CLOSED/MERGED at `0ba4f68a8632993bb1de4798282fd1fd1ca158b8` (2026-12-23 14:20:53 UTC). Its old research branch no longer exists.
- Current `main` is `c7de32dae099be87a17b13b6e00179c97083579d`. The BrowserToolset model, test and harness report blobs on current main exactly match those at the PR merge commit.
- Retrieved actual Actions logs, not just run conclusions:
  - UPKB validation #1311 / run `51354678378`, job `158659004292`: py_compile PASS; BrowserToolset 21/21; UPKB 141/141; Desktop Operator research 147/147; local Ollama worker 15/15; validator 15 projects, 79 indexed records, 12 schemas.
  - Factory Core & Scientific Center #271 / run `51354678228`: core 115/115; Event Intelligence E0 20/20; UPKB 141/141; Windows recovery 33/33.
- Static review found that the passing synthetic harness does not fully implement every corpus oracle. Main gaps: READ-002 byte-budget branch; READ-006 action-dispatch count; CANCEL-002 second-dispatch rejection and original-record preservation; CANCEL-004 durable receipt semantics; CANCEL-007 active execute/close lifecycle; CANCEL-008 actual durable restart recovery; CANCEL-010/011 real retry gate; CANCEL-012 separate reconciliation of original effect.
- These are model/test fidelity gaps, not evidence of a production vulnerability. The 21-test PASS is valid for the merged in-memory model only. The canonical corpus remains DESIGN_ONLY_NOT_EXECUTED for SDK/runtime conformance.
- Added `research/SKYDIVE/BROWSERTOOLSET_POST_MERGE_COVERAGE_AUDIT_0.1.md` and reconciled the harness report with actual Actions evidence.
- No production/runtime code, dependency, workflow, secret, database, external provider or main branch was modified in this continuation.
- Follow-up: create a small, isolated model-only PR to close the coverage gaps; preserve the pinned SDK adapter test as a separate gated task.
