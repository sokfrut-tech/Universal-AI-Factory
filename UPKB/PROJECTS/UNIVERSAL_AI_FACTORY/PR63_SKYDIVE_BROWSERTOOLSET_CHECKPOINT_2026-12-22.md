# Universal AI Factory — PR #63 Skydive/BrowserToolset checkpoint

> **Status correction — 2026-12-29:** PR #63 was merged on 2026-12-23 at 14:20:53 UTC as merge commit `0ba4f68a8632993bb1de4798282fd1fd1ca158b8` (PR head `027cadc0e8fc3f7ed02e8b1a357d92df1a311bd9`). The earlier OPEN / DRAFT / UNMERGED and CI NOT_RUN statements below are historical, not current. Post-merge UPKB validation run [#1311](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/51354678378) passed; its log confirms BrowserToolset py_compile and all 21 synthetic conformance tests passed on Python 3.12.16. Factory Core & Scientific Center Tests run [#271](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/51354678228) also passed. Current follow-up work is tracked separately in [PR #83](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/83).


Date: 2026-12-22  
Repository: `sokfrut-tech/Universal-AI-Factory`  
Branch: `research/skydive-computer-use-2026-12-20`  
Base: `main` at `301eb46c6b4f6e6c542847eff4283723727cddcb`  
Checkpoint HEAD: `7e98d6916853c9684f7a86b419ff787218ecf5d4`  
PR: [#63](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/63) — OPEN / DRAFT / UNMERGED.

## Completed on this continuation

Added a research-only synthetic BrowserToolset host-boundary model and tests:

- `research/SKYDIVE/prototype/python/browser_toolset_conformance.py`
- `research/SKYDIVE/prototype/python/test_browser_toolset_conformance.py`
- `research/SKYDIVE/BROWSERTOOLSET_SYNTHETIC_CONFORMANCE_HARNESS_0.1.md`

The branch version now covers all 20 design-corpus scenario IDs: READ-001–READ-008 and CANCEL-001–CANCEL-012. It includes consent-context validation, origin re-check after approval, distinct mutation-during-read and final-state-generation checks, cross-tab and stale-generation ref rejection, cancellation/dispatch reconciliation, resource holds and stale-worker fencing. The test module loads the canonical JSON corpus and checks one-to-one ID/classification coverage.

Local isolated verification using Python 3.13 passed 21 tests on the earlier local model snapshot. The branch was subsequently refined (including post-approval origin mutation and a separate final-state TOCTOU case); that exact final branch revision has **not** been rerun locally in this session. Treat the earlier PASS as prototype evidence, not final-HEAD verification.

## CI result

The workflow was extended only with compile and unittest steps for the synthetic harness; existing triggers, permissions, dependencies and other test commands were retained.

Latest push run [#1216](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/51122587899) and PR run [#1217](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/51122599167) on HEAD `7e98d6916853c9684f7a86b419ff787218ecf5d4` completed before any step. Raw Jobs API reports job IDs `157871855709` / `157871895200`, `runner_id=0`, blank runner names and `steps=[]`. CI classification is **NOT_RUN**; this is not a harness test failure and not a pass. No rerun was initiated.

## Evidence boundary / limitations

The local PASS applies only to the in-memory host-boundary model. The harness does not import or execute the OpenAI SDK, launch a browser, access a network, or test a real driver/provider. It does not certify external effects, process isolation, cancellation of a real browser, or exactly-once behavior. The 20-case source corpus remains design-only with respect to SDK/runtime conformance.

PR remains 356 commits ahead / 0 behind `main`, 40 changed files; GitHub currently reports `mergeable=true`. No production code, runtime dependency, user profile, external site/API, secret, database migration, main-branch change, PR merge or deployment was performed.

## Next step

Design a separate local/offline adapter-level test against exact OpenAI Python v3.74.1 and optional Playwright 1.65.3 only after reviewing the sandbox contract. Do not install dependencies or launch a browser until the local-only egress/process boundary is explicit. Keep SDK/runtime tests separate from the host-boundary model.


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


## Pinned upstream SDK and current driver-guide audit — 2026-12-22

- Pinned OpenAI Python v3.74.1 release, published 2026-12-18; exact tag commit `e50441c3e4c1fdd8803d23fc84d7c8dbdf49ee25`.
- Added `research/SKYDIVE/BROWSERTOOLSET_PINNED_SDK_AUDIT_3.74.1.md`; latest audit update commit before this checkpoint is `dbcc7fb8d646c1318b30cc8cf233f36592718d0f`.
- Source blobs recorded in the audit: browser.py `6b7688938b7c5d94196f21511296ca21889955ab`; lifecycle `021a81c55aebf4e830baeba778730234175ed045`; SDK upstream browser tests `4d05211cc23b54aae0b0a7f7f5975db6f64678f5`.
- Current official driver guide confirms: application owns session/permissions/cleanup; ordinary operation outputs include current tab state (including failures); protected read refusal omits state/content; read consent callback gets state=None; tab IDs may be ambient/null for most methods; driver must bound structured-read total size; refs need revalidation; URL callbacks do not enforce redirects/popups/resources; cooperative cancellation cannot force-stop arbitrary driver calls.
- Upstream source includes a sync/async post-handler cancellation regression test; source inspected, not executed here. No SDK package installed, no Factory dependency added, no Playwright/browser process launched, no API key or external network use.
- Current PR #63 remains OPEN / DRAFT / UNMERGED; branch was 367 ahead / 0 behind main at this checkpoint, 41 changed files. Current push run #1239 was queued at the last check; no test result is claimed.
- Exact Factory SDK/browser adapter runtime conformance remains NOT_RUN. The synthetic harness is a separate host-boundary model, not SDK certification.


## Pinned SDK adapter-test plan — 2026-12-22

- Added `research/SKYDIVE/BROWSERTOOLSET_PINNED_SDK_ADAPTER_TEST_PLAN_0.1.md` and indexed it in UPKB Research and Document indexes.
- Exact SDK target: `openai==3.74.1`, tag commit `e50441c3e4c1fdd8803d23fc84d7c8dbdf49ee25`. Pinned source and upstream test blobs are recorded in the existing SDK audit.
- **Playwright pin discrepancy found:** v3.74.1 package metadata pins `playwright==1.65.3` in both `provider-browser` and `browser-demo` extras, while the pinned `docs/browser.md` quickstart still says `1.64.1`. The package-aligned test target is therefore `1.65.3`; the docs/example mismatch is recorded, not silently ignored.
- Proposed next test uses `AsyncBrowserToolset.execute()` directly with a locally constructed `ResponseFunctionToolCall`, synthetic page and loopback-only browser sandbox. No Responses API call or API key is required for this helper-level test.
- Plan includes read-only, post-approval origin mutation, document-generation, cross-tab-ref, post-handler local mutation cancellation, and cleanup tests. Upstream cancellation regression test is source-inspected only; it tests screenshot on sync/async paths, not a mutating click/type.
- No package was installed, no browser launched, no API key or external network used, and no Factory dependency/runtime/production change made.
- Current branch at start of this journal update: `40f8d24c59a216c80117e4cddcb119f5d0dfe148`; PR #63 remains Open / Draft / Unmerged. Exact SDK/browser adapter tests remain **NOT_RUN**.


## Playwright sandbox contract review — 2026-12-22

- Added official Playwright sandbox guidance to the pinned SDK adapter test plan. For the package-aligned Playwright 1.65.3 target: use a fresh non-persistent BrowserContext, no storage_state/profile, service_workers=block, explicit context close before browser close, and downloads disabled.
- Use about:blank + page.set_content() for the first local fixture; avoid external navigation/resources. If routing is later used, context-level routing is preferable; Playwright documents that service-worker-handled requests bypass route interception and page.route() does not catch the first popup request.
- Redirects and other browser network behavior mean Playwright routing and SDK URL callbacks are not authoritative egress controls. OS/container-level egress deny is mandatory; loopback-only allow if a local HTTP server is needed. Keep Chromium sandbox enabled; do not use --no-sandbox.
- Official Playwright docs were inspected; no browser, package or OS network policy was launched/installed. Sandbox isolation is designed, not verified.
- Package pin discrepancy remains: SDK v3.74.1 extras specify playwright==1.65.3; its docs/browser.md quickstart says 1.64.1. Test plan uses 1.65.3.
- Current branch at start of this update: 43c062df4052ed66e90040593ee62c25342f674e; PR #63 remains Open / Draft / Unmerged. Adapter runtime tests remain NOT_RUN.


## Adapter runtime preflight — 2026-12-22

- PR #63 verified before this checkpoint update at HEAD ff38d8f311eb2bbc5e1fd3e1e4c250e32ae0aa3f; OPEN / DRAFT / UNMERGED; base 301eb46c6b4f6e6c542847eff4283723727cddcb.
- Environment preflight: Python 3.13.5; Chromium executable exists at /usr/bin/chromium; installed Playwright is 1.57.0; OpenAI SDK distribution is absent. Exact targets openai==3.74.1 and playwright==1.65.3 are therefore not installed.
- PyPI DNS lookup failed (Temporary failure in name resolution). No package install or browser launch was attempted. Existing Playwright 1.57.0 was not substituted.
- Upstream v3.74.1 cancellation regression test was re-read: sync/async, screenshot handler, cancellation after handler return; no mutating click/type. The exact local mutation-after-handler SDK test remains NOT_RUN.
- Current-head Actions push run #1264 / PR run #1265 both show job status completed/failure but steps=null and no job logs URL. No workflow step ran; classify CI NOT_RUN, not test failure/pass.
- Next: retry exact dependency availability preflight, then execute direct AsyncBrowserToolset.execute() against a synthetic local fixture; independently verify mutation after BrowserCancelledError. Keep this outside Factory runtime.
- No production code, runtime dependency, API key, API call, browser process, profile, external site/provider, SQL migration, main branch or unrelated PR changed.


## Driver-cooperative cancellation audit — 2026-12-22

- Added `research/SKYDIVE/BROWSERTOOLSET_DRIVER_COOPERATIVE_CANCELLATION_AUDIT_0.1.md`.
- Pinned v3.74.1 `_tool_lifecycle.invoke()` inspects method signatures and forwards the `cancelled` predicate only when the signature is inspectable and declares that name. If `inspect.signature()` fails, the helper invokes the method without the predicate. Pinned docs describe keyword-only use; implementation also forwards positional-or-keyword.
- This is cooperative only. A legacy method without the parameter remains callable but cannot be interrupted inside the driver. Transparent wrapper signatures are required for predictable propagation.
- Clarified that `{version,status,effect,cleanup}` is the file-transfer outcome contract only (`upload_file`/`download_file`), not generic click/type/navigation. Host mutation receipts remain separate.
- Six future conformance cases COOP-CANCEL-001..006 are designed, NOT EXECUTED. They cover signature forwarding, opaque wrappers, legacy methods, mutation-after-handler, and pre-dispatch cancellation.
- Runtime remains BLOCKED / NOT_RUN: exact OpenAI SDK unavailable; Playwright 1.57.0 is not substituted for target 1.65.3; PyPI DNS unavailable. No browser/API/profile/external operation.
- No production code, runtime dependency, main, SQL or unrelated PR changed.


## Latest Actions status after cooperative-cancellation audit — 2026-12-22

- Current PR #63 HEAD `48dabbd783ca151bf90df8af25014b29658c0b1e` triggered push run #1282 (`51131414707`) and pull_request run #1283 (`51131426463`). Both jobs completed with failure, but raw Jobs API returned `steps=null` and `logs_url=null` (jobs `157902826725` / `157902864780`). No workflow step/test result is evidenced; classify as **NOT_RUN / pre-step runner-job initialization**, not source-test failure or pass.
- No rerun was initiated. The latest cooperative-cancellation audit and UPKB index commits are documentation-only.


## Follow-up Actions status — checkpoint commit

- Documentation checkpoint HEAD `c4d3851fed0972298f90f7432d67cb43b872e5a5` triggered push run #1285 (`51131556563`) and pull_request run #1286 (`51131563869`). Both jobs (`157903324251` / `157903349869`) completed failure with `steps=null` and `logs_url=null`; no workflow step ran. Classification: **NOT_RUN / pre-step runner-job initialization**, not source-test failure or pass. No rerun initiated.


## Latest workflow observation — final audit checkpoint

- On HEAD `c7c003d8d0b0da1efc4758dd9d68101e497267d6`, push run #1288 (`51131645117`) completed failure with job `157903642187`, `steps=null`, `logs_url=null`; no workflow step ran.
- Pull_request run #1289 (`51131658263`) was still queued at the last observation; its job `157903685645` had no steps/logs yet. No source-test result is available for this head. Do not classify queued work as pass/fail.
- Earlier current-head runs #1282/#1283 and #1285/#1286 also ended before visible steps. No rerun was initiated.
