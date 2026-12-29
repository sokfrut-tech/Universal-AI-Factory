# BrowserToolset synthetic conformance harness — 0.1

Date: 2026-12-22  
Status: IMPLEMENTED_AS_RESEARCH_MODEL / GITHUB_ACTIONS_TESTS_PASS / SDK_NOT_TESTED  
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


## Follow-up verification refinement — 2026-12-22

- Refined the existing canonical harness (no duplicate second harness retained). READ-004 now changes origin after the consent approval callback but before content access and asserts content_reads == 0.
- READ-005 covers a document change during content extraction; READ-007 separately changes the document after content extraction but before final state projection, so mixed-generation output is rejected at both boundaries.
- READ-006 now checks both cross-tab reference use and stale document-generation reference use.
- The test module now loads the expected case IDs/classifications and design statuses from the canonical JSON corpus, removing the separate hard-coded classification inventory.
- Removed the duplicate browsertoolset_conformance_model.py and test_browsertoolset_conformance_model.py; the repository retains one canonical model/test pair used by the workflow.
- Current model scenario logic was re-executed in an isolated Python 3.13.5 session: all 20 READ/CANCEL scenario mappings and targeted safety assertions passed. This was a direct scenario-path check using the current committed model logic; it was not a fresh unittest discover run of the committed files. The earlier 21-test unittest/py_compile PASS recorded at HEAD 64369008205fbfc88909fc0c75e64980123b0438 remains evidence for that earlier snapshot only.
- Current HEAD for this checkpoint: f9d98cd8f7ef500267cf36b69a71eedc8501c559; base main 301eb46c6b4f6e6c542847eff4283723727cddcb.
- Current-head push #1222 (51122855269), job 157872797364, and pull_request #1223 (51122867503), job 157872841221, completed with steps=null and no log URL. No CI step ran. CI is NOT_RUN, not source-test failure or pass.
- The exact committed unittest module and workflow compile step remain pending a runner. SDK/browser adapter tests remain out of scope and not executed.
- No production code, runtime dependency, browser, API key, account, external site, network operation, SQL migration, main branch or unrelated PR was changed.


## Post-merge verification and coverage audit — 2026-12-29

PR #63 was merged on 2026-12-23 at merge commit `0ba4f68a8632993bb1de4798282fd1fd1ca158b8`. The current `main` HEAD checked on 2026-12-29 is `c7de32dae099be87a17b13b6e00179c97083579d`; the model, test and harness-report blob SHAs match the merge commit.

The actual UPKB validation job log for run [#1311](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/51354678378), job `158659004292`, records:
- model/test `py_compile`: successful;
- BrowserToolset synthetic suite: **21 tests passed**;
- UPKB test suite: **141 tests passed**;
- Desktop Operator research suite: **147 tests passed**;
- local Ollama worker suite: **15 tests passed**;
- UPKB validator: 15 projects, 79 indexed records, 12 JSON schemas checked.

Factory Core & Scientific Center run [#271](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/51354678228) also completed successfully: 115 core tests, 20 Event Intelligence E0 tests, 141 UPKB tests, and 33 Windows recovery tests passed.

This confirms CI execution of the synthetic model on the merge commit. It does **not** make the 20-case corpus SDK/runtime-verified. A follow-up static coverage audit found model fidelity gaps in READ-002, READ-006, CANCEL-002, CANCEL-004, CANCEL-007, CANCEL-008, CANCEL-010/011 and CANCEL-012. The details and recommended refinements are recorded in `research/SKYDIVE/BROWSERTOOLSET_POST_MERGE_COVERAGE_AUDIT_0.1.md`.

The earlier notes above about a final-branch local rerun being pending and Actions not assigning a runner describe the pre-merge branch state; they are superseded for the merged commit by the successful Actions evidence listed here. The pinned SDK/browser adapter remains untested.
