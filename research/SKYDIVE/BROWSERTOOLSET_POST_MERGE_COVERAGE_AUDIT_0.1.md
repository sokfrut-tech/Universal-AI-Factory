# BrowserToolset synthetic harness — post-merge coverage audit 0.1

Date: 2026-12-29  
Audited source commit: `0ba4f68a8632993bb1de4798282fd1fd1ca158b8` (PR #63 merge commit)  
Current main checked: `c7de32dae099be87a17b13b6e00179c97083579d`  
Scope: static review of the merged in-memory model, its 21-test suite, the canonical 20-case corpus and the actual GitHub Actions logs.

## Result

The merged model and tests are present unchanged on current `main` (matching blob SHAs for the model, test module and harness report). GitHub Actions executed the suite successfully at the merge commit:

- UPKB validation run [#1311](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/51354678378), job `158659004292`: compile step passed; BrowserToolset unittest suite **21 passed**; UPKB tests **141 passed**; Desktop Operator research tests **147 passed**; local Ollama worker tests **15 passed**; UPKB validation reported 15 projects, 79 indexed records and 12 JSON schemas checked.
- Factory Core & Scientific Center run [#271](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/51354678228): core unittest suite **115 passed**, Event Intelligence E0 **20 passed**, UPKB tests **141 passed**; Windows recovery job **33 passed**.
- Both workflows and all reported jobs completed successfully.

This upgrades the status of the **synthetic model tests** from NOT_RUN to CI-verified PASS for the exact merged commit. It does not upgrade the corpus to SDK/runtime conformance.

## Coverage gaps found in the merged model

These are test-model fidelity gaps, not evidence of a production vulnerability or an OpenAI SDK defect.

| Case | What the merged scenario currently does | Missing proof / refinement |
|---|---|---|
| READ-002 | Forces `max_tabs=0`, so the tab-count guard rejects. | Does not exercise `max_state_bytes`; size is calculated as the sum of Python `str(item)` byte lengths, not the serialized JSON payload size. Add byte-budget and exact serialization tests. |
| READ-006 | Rejects a cross-tab ref and a stale-generation ref. | Does not execute a protected action after resolution or assert an action-dispatch counter remains zero. |
| CANCEL-002 | Closes admission and observes reconciliation-required. | Does not attempt a second dispatch. In the current model, a rejected later call would replace `self.record`, potentially losing the first dispatch record. Preserve the original record and test second-dispatch rejection. |
| CANCEL-004 | Sets `receipt_persisted=True` directly on an in-memory record. | This is not durable persistence and does not separately model driver-return acknowledgement versus independently verified effect state. |
| CANCEL-007 | Returns the `DRAINING` classification while local_quiescent is false. | Does not model an active execute call, close request, execute completion or driver-close ordering. |
| CANCEL-008 | Reads the action ID from the same live `actions.record` object and labels retry blocked. | Does not simulate coordinator restart or durable intent recovery. The existing report's phrase “stable identity after a missing receipt” is a scenario label, not a demonstrated persistence/recovery result. |
| CANCEL-010 / 011 | Returns the literal string `retry="blocked"`; case 011 manually sets status to pending. | No retry-decision function is invoked. Add a gate that blocks unknown/pending/confirmed outcomes and only permits retry after authoritative terminal absence under the same immutable identity. |
| CANCEL-012 | Rejects a stale coordinator write and returns the original action ID. | Does not perform a separate authoritative effect reconciliation for the original action after rejecting the stale worker result. |

## Interpretation

The 21 passing tests establish that the current deterministic fixture code follows its own expected branches and corpus classifications. They do not independently implement all evidence or lifecycle oracles described by the corpus. In particular, they are not 20 end-to-end conformance tests against an independent driver, durable coordinator, supervisor, SDK or browser.

The canonical corpus remains `DESIGN_ONLY_NOT_EXECUTED` with respect to the SDK/runtime boundary. The pinned OpenAI Python v3.74.1 source audit remains static source inspection only. No OpenAI SDK package, Playwright/browser, user profile, external network or provider was executed in these workflows.

## Recommended next work

1. Keep the existing merged harness as a lightweight smoke model; do not relabel it as SDK conformance.
2. In a separate reviewed PR, tighten the synthetic model for READ-002, CANCEL-002, CANCEL-004, CANCEL-007, CANCEL-008, CANCEL-010/011 and CANCEL-012, with explicit assertions for the missing invariants above.
3. Only after that, proceed to the pinned v3.74.1 adapter-level test plan using a disposable local browser fixture, no user profile and no external network. Treat SDK/runtime testing as a separate gate.

No code, workflow, runtime dependency, main-branch file, database, production environment or external account was changed during this audit.
