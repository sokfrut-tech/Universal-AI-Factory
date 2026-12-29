# Skydive BrowserToolset file-effect receipts — 2026-12-26

Pinned v3.76.1 source review found a closed `BrowserFileOutcome` union for opt-in upload/download: valid pairs completed/completed, refused/none, unknown/unknown, interrupted/none or interrupted/unknown, plus independent cleanup state. File methods require a task-scoped caller-issued grant and separate approval. SDK docs explicitly say file completion does not prove a later business action.

This provides a useful narrow receipt shape for Factory's effect ledger, but not a general exactly-once mechanism. Preserve effect and cleanup independently; unknown remains reconcile-required; subsequent business action needs its own receipt/postcondition.

Also re-confirmed cooperative cancellation: driver calls may continue/effect state after cancellation; `draining` requires awaiting the original call. SDK source accepts keyword-only or positional-or-keyword cancelled parameters, while docs recommend keyword-only; Factory should use the stricter keyword-only contract.

Details: `research/SKYDIVE/BROWSERTOOLSET_FILE_EFFECT_RECEIPTS_AND_CANCELLATION_0.1.md`. Static source/docs review only, no SDK runtime.


## Model-level conformance added — 2026-12-26

Added the 15-case corpus `research/SKYDIVE/BROWSERTOOLSET_FILE_EFFECT_CONFORMANCE_CORPUS_0.1.json`, a pure host-side model `research/SKYDIVE/prototype/python/browser_file_outcome_conformance.py`, and corpus-driven tests `test_browser_file_outcome_conformance.py`. README now documents running both BrowserToolset model suites with unittest discovery.

The cases cover the five valid status/effect pairs; malformed pairs and strict schema failures; bool version rejection; cleanup independence; and a separate business-action verification gate. This is a host-policy model only, not the SDK's own validator or a real file-transfer test. New suite awaits CI verification.


## First CI attempt and correction — 2026-12-26

Run 51908116881 on HEAD 0de219ab688a1607ae14c9c6959f8b0507ce8c8b reached the BrowserToolset synthetic contract step. The new suite exposed a test-harness defect (the inventory assertion attempted to build a set from JSON list pairs, causing TypeError: unhashable type: 'list'); the implementation model itself compiled and the earlier CI steps passed. Corrected the assertion to normalize each JSON pair to a tuple in commit 459991bac064747757392497b1fd1b62e4bb3b2f. A fresh run 51908174911 is now validating that corrected HEAD. This is a test defect found and fixed, not a production/runtime failure.


## Corrected CI result and SDK package gate — 2026-12-26

Rerun attempt 2 of workflow `51908174911` completed SUCCESS on corrected code HEAD `459991bac064747757392497b1fd1b62e4bb3b2f`. All 29 workflow steps succeeded, including UPKB index/schema validation, context generation, Desktop Operator contracts, BrowserToolset prototype compile, and BrowserToolset synthetic conformance contracts. This executes the new 15-case file-effect suite together with the existing 20-case read/cancellation suite. The workflow run is green on that code/index snapshot; two later commits only append journal/checkpoint status, and do not alter model/tests/indexes.

A disposable environment attempt to install exact `openai==3.76.1` under Python 3.13.5 still failed because PyPI DNS resolution is unavailable (`Temporary failure in name resolution`). No SDK package was installed; no SDK runtime test, Playwright, browser, API request, or file transfer was run.


## Final-head CI confirmation — 2026-12-26

Latest PR head `a9545de03a63bee6a71273285d7d0873639e3bd3` was validated by UPKB validation run `51908388443`: SUCCESS. All 29 workflow steps completed successfully, including index/schema validation, context generation, Desktop Operator contracts, BrowserToolset model compile and both synthetic conformance suites. This is the current-head CI confirmation; still not an OpenAI SDK runtime or browser/file-transfer test.


## Upstream file-transfer tests audited — 2026-12-26

Fetched the exact OpenAI Python v3.76.1 dedicated test file `tests/lib/test_browser_files.py`, blob `1a4b2fb42f31866847d475096e9421381be56f6f`. Static audit maps six parametrized test functions: explicit member selection/consent; malformed grant arguments rejected before driver call; terminal outcome snapshot before final state; malformed outcome rejected before final-state read; generic error hiding for hostile keys; and rejection of key aliases.

New audit: `research/SKYDIVE/BROWSERTOOLSET_FILE_TRANSFER_UPSTREAM_TEST_AUDIT_0.1.md`. These upstream tests were inspected but not executed. They show SDK syntax/selection safeguards, not host authorization: task ownership, grant expiry, one-time consumption, file identity, size policy and separate file-owner approval remain application responsibilities. Factory's 15-case model remains host-side only.


## Host-side grant authorization model — 2026-12-26

Added a separate proposed host policy model; it is not an OpenAI SDK contract or production authorization service.

Artifacts:
- `research/SKYDIVE/BROWSERTOOLSET_HOST_FILE_GRANT_AUTHORIZATION_0.1.md`
- `research/SKYDIVE/BROWSERTOOLSET_FILE_GRANT_AUTHORIZATION_CORPUS_0.1.json` — 17 cases GRANT-001..GRANT-017.
- `research/SKYDIVE/prototype/python/browser_file_grant_authorization.py`
- `research/SKYDIVE/prototype/python/test_browser_file_grant_authorization.py`

The model binds a grant to owner, task, direction, file digest, byte limit, expiry and one-use state; separate approval is bound to the same grant and file. It checks all conditions before atomic consume, uses an in-process lock to model a race, and does not restore a grant after dispatch when the effect is unknown. Tests include 2-thread consume race, wrong owner/task/direction, expiry boundary, revocation, prior consumption, file mismatch, size limits and malformed/mismatched approval.

UPKB validation run `52005114902` SUCCESS on HEAD `ca4e47a70b6b29b45be6754f5d2c1247cd36a354`, all 29 steps. This covers the 17 grant cases, 15 file receipt cases and 20 READ/CANCEL cases in synthetic host-side models only. The in-memory lock is not durable or cross-process. No SDK runtime, Playwright, browser, API request or real file transfer.


## Final checkpoint update — 2026-12-26 20:38 UTC

Current UPKB validation run `52005265386` completed SUCCESS on exact HEAD `569ae9b382251432e6d851e300ea750ed1f80b3f`. All 29 steps passed: UPKB index/schema validation, context generation, schema/context contracts, worker mock contracts, Desktop Operator compile/contracts, BrowserToolset model compile and synthetic conformance contracts. This current-head run validates the new 17-case grant model alongside the 15-case receipt model and 20-case READ/CANCEL model, plus the UPKB indexes.

The 17-case grant model itself was first exercised in run `52005114902` (SUCCESS on code/test HEAD `ca4e47a70b6b29b45be6754f5d2c1247cd36a354`). Run `52005265386` then validates the later document/index updates.

PR #79 remains OPEN / DRAFT / UNMERGED. At this checkpoint, branch HEAD `569ae9b382251432e6d851e300ea750ed1f80b3f`, 60 commits ahead / 2 behind main `c7de32dae099be87a17b13b6e00179c97083579d`; merge base `946bc2adc130adf9f5d98818b9a736d071e4aed2`. No rebase or merge.

Exact SDK package installation remains blocked by PyPI DNS; no SDK runtime, Playwright/browser, API request, real file transfer or external provider was used. Host grant model is synthetic and its in-process lock is not durable/cross-process. No production code, runtime dependency, SQL schema, workflow, secret or main branch changed.


## Host grant model refinement — 2026-12-29

- Re-audited the current grant corpus/model/test/README against the earlier CI evidence. Found stale corpus status `DESIGN_ONLY_NOT_EXECUTED` despite its model interpretation already passing CI, and stale README count (14 instead of 17). Corrected corpus status to `MODEL_TESTED_NOT_SDK_OR_PRODUCTION_VERIFIED` and README count to 17.
- Added explicit GRANT-015..017: mismatched approval direction, boolean byte count (reject bool despite Python bool subclassing int), and negative byte count.
- Strengthened denied-request test: a rejected pre-dispatch file identity mismatch must not consume the grant; a subsequent valid request can consume once; another attempt must fail as already consumed.
- Updated host policy document with the verification boundary and pending CI requirement.
- Prior successful runs: 52005114902 on code/test HEAD `ca4e47a70b6b29b45be6754f5d2c1247cd36a354`; 52005265386 on docs/index HEAD `569ae9b382251432e6d851e300ea750ed1f80b3f`; 52005376481 SUCCESS on exact HEAD `daab07fed48d080573abe602ccd516e16ba30cf4` (all 29 steps). These do NOT cover the 2026-12-29 corpus-status/test/README/doc refinements.
- New current branch HEAD after these edits: `7b2af3ce53a3beaafd7aa9fe97770a5d465ce963` at time of note; fresh CI required. PR remains OPEN / DRAFT / UNMERGED; no rebase/merge.
- The in-process lock only models same-process atomicity for callers sharing one GrantStore instance. It is not durable, cross-process or multi-host. Production would require durable transactional consume and explicit crash-boundary design.
- Exact OpenAI SDK runtime remains NOT_RUN because package installation previously failed due PyPI DNS; no Playwright/browser/API key/request/real file transfer. No production code, runtime dependency, SQL, workflow, secret or main changed.


## Final refined host-grant CI result — 2026-12-29

- Run `52587994395` completed SUCCESS on exact PR HEAD `17cfb1198a5026eb03003b308ae887b872b709c6`; all 29 steps passed.
- Passed steps include UPKB index/schema validation, context generation, schema/context contracts, worker mock contracts, Desktop Operator compile/contracts, BrowserToolset model compile and synthetic conformance contracts.
- This run covers the corrected schema-valid index metadata, corpus status `MODEL_TESTED_NOT_SDK_OR_PRODUCTION_VERIFIED`, all 17 GRANT cases, denied-then-valid grant retry assertion, 15 FILE receipt cases and 20 READ/CANCEL cases.
- The immediately preceding run `52587845785` failed only because custom verification status text was written into an enum-constrained UPKB index field. The failure was diagnosed from job logs; both index fields were corrected to schema-valid `REPORTED`, while the more precise model verification state remains in corpus and prose. The corrected HEAD passed in run 52587994395.
- Latest PR state at this checkpoint: OPEN / DRAFT / UNMERGED, HEAD `17cfb1198a5026eb03003b308ae887b872b709c6`, 72 ahead / 2 behind main `c7de32dae099be87a17b13b6e00179c97083579d`, merge base `946bc2adc130adf9f5d98818b9a736d071e4aed2`. No rebase/merge.
- SDK release currency check: GitHub Releases lists v3.76.1 as latest published stable. PR #4552 for 3.77.0 remains OPEN / UNMERGED at last check; keep v3.76.1 pinned until an actual tag/release is published.
- SDK runtime remains NOT_RUN: exact package install failed earlier due PyPI DNS. No Playwright/browser/API request/file transfer. No production code, runtime dependency, SQL, workflow, secret or main changed.
