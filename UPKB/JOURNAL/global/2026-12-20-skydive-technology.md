# Skydive technology research checkpoint — 2026-12-20

## Identification
The requested technology is OpenAI Skydive (announced 2026-12-14; Windows availability announced 2026-12-18), not the unrelated skydive-project network topology analyzer.

## Findings
- Desktop computer-use interface in ChatGPT for macOS and Windows; voice/text instruction, live desktop video stream, streamed audio, mouse/keyboard actions, user interruption and redirection.
- OpenAI reports OSWorld 2.1 tasks around 2 minutes vs 11 minutes for the earlier computer-use flow with similar accuracy in that evaluation. This is vendor-reported, not independently reproduced.
- Safety card describes synchronous two-tier monitoring and acknowledges that evaluations do not establish robustness against all threats.
- OpenAI says live screen video and microphone audio are not saved/retained during normal use; text transcript, screen summary and action record may be retained when safety checks flag a concern.
- Current Help Center availability: desktop app required; Pro excluded in EEA/UK/Switzerland; Business Premium available in those regions; a temporary promotion may grant up to 60 minutes/week to Plus outside EEA/UK/Switzerland or Standard Business in supported regions through 2027-01-02. Confirm current eligibility in app/help docs. Free is not listed as eligible.
- No public Skydive SDK/API for embedding in Factory was established from the reviewed official product docs.
- Help Center clarification: moving the mouse or typing may pause Skydive, but some actions may continue. Therefore an interruption is not equivalent to verified worker/process termination. Model it as cancel request followed by reconciliation.
- Consequential-action review pauses are product safeguards, not substitutes for Factory-side approval and independent verification.

## Factory applicability
- Useful as an optional, supervised desktop operator for UI-only tasks, unfamiliar tools, emulator/IDE visual testing and admin consoles.
- Not a scheduler, trusted worker, execution engine, local Android SDK or replacement for API/CLI/GitHub/CI.
- Never accept a click or visual change as authoritative completion. Verify via API, test, hash, filesystem or target-system evidence and record in the Factory ledger.
- Do not let screen content override user intent or host policy. Use least privilege, bounded actions, stop/interrupt, explicit approvals for side effects, and rollback.
- AIFL/FEX integration is deferred until a supported public adapter surface exists. No special syntax or new runtime dependency is justified now.
- Jarvis/OPPO: no direct Android/ColorOS runtime relevance. UFB/AVTOY: possible supervised desktop visual testing only; do not use for unattended firmware flashing, irreversible changes or production publishing.

## Artifacts and status
- Detailed report: `research/SKYDIVE/SKYDIVE_COMPUTER_USE_EVALUATION_2026-12-20.md`.
- Adapter boundary and validation plan: `research/SKYDIVE/SKYDIVE_FACTORY_ADAPTER_BOUNDARY_0.1.md`.
- The addendum separates AIFL intent, FEX request, host capability registry, coordinator/ledger, desktop adapter and independent verifier; it defines cancellation/reconciliation states and a ten-part validation matrix. It is conceptual only, not a FEX schema, public Skydive API or implementation.
- Research branch: `research/skydive-computer-use-2026-12-20`.
- No application code, dependencies, DB schema, main branch or existing PR #60/#61/#62 changed.
- No runtime access or hands-on test; performance numbers remain vendor claims.
- Decision: research-only; optional supervised interaction layer, not a core Factory dependency.


## CI checkpoint — 2026-12-20 16:34 local

- UPKB validation run 50631879832 for head 0df561ab97bbfdc9fc62bf89dd42b0cda7de3a96 completed with failure before any step ran.
- Job 156232301333: status completed, conclusion failure, runner_id=0, runner_name empty, steps=[].
- This is consistent with the previously observed GitHub Actions runner-startup/log issue, not a source-level validation failure. No Skydive code is being tested because the research change is documentation-only.
- Do not claim CI success or source-test failure from this run. Further retries should wait for runner infrastructure to recover.
- PR #63 remains Draft/Open, unmerged. Latest known head: 0df561ab97bbfdc9fc62bf89dd42b0cda7de3a96.


## Expanded comparison and corrected availability — 2026-12-20

Fresh official documentation rechecked:
- Skydive now documented for ChatGPT desktop on both macOS and Windows. macOS minimum is 26; Windows minimum is documented separately in ChatGPT Learn as Windows 10 version 2004 (build 19041) or later.
- Current Help Center clarifies takeover semantics: moving the mouse or typing in another app lets the user take over and pauses Skydive; it may resume when the user pauses. Stop cancels the current action. Earlier wording in this research that some actions may continue after takeover was too broad and has been corrected in both research documents.
- Do not equate product-level Stop cancellation with a documented OS process-tree kill contract. The Help Center does not specify such a contract.
- Access: Pro excludes EEA/UK/Switzerland; Business Premium is listed as available in those regions. A temporary holiday promotion may offer up to 60 minutes/week to Plus outside EEA/UK/Switzerland and Standard Business in supported regions, ending 2027-01-02 at 10 a.m. PT. Free is not listed. User's known Free plan + Germany/EEA location is not an eligible route in the current documentation; do not promise access. Business Premium is a separate possible exception, not assumed.
- Compared roles: Skydive = live low-latency visual desktop interaction; ChatGPT Work = longer multi-step orchestration across connected apps, cloud browser and artifacts; desktop Computer Use = Work interacting with local apps/files when granted; Codex = software engineering/repository workflow. Prefer Work/Codex/API/CLI for durable structured work; Skydive for supervised live UI tasks.
- Updated evaluation report and adapter boundary document with the corrected facts and source links. No product integration or code added.

Sources:
- https://help.openai.com/en/articles/20001745-using-skydive-on-mac-and-windows
- https://learn.chatgpt.com/docs/features/skydive
- https://openai.com/index/chatgpt-for-your-most-ambitious-work/
- https://help.openai.com/en/articles/20001275-agentic-tools-in-chatgpt


## Latest CI observation — 2026-12-20

- UPKB validation run 50632355918 for head 604e935d62985b8dfc64dbe6fb0fea7adda4898a completed as failure before any steps ran.
- Job 156233822013: `steps=[]`, `runner_id=0`, empty runner name. This is the same runner-startup failure pattern; no source validation result is available.
- Another run 50632350975 was queued at the time of this checkpoint.
- Do not interpret these as document/content test failures. Do not claim CI success. Wait for runner infrastructure to produce a job with actual steps.
- PR #63 remains Draft/Open, unmerged; latest head 604e935d62985b8dfc64dbe6fb0fea7adda4898a.


## Vendor-neutral Desktop Operator contract — 2026-12-20

- Added `research/DESKTOP_OPERATOR/DESKTOP_OPERATOR_CONTRACT_0.1.md`.
- This is a technology-agnostic research contract, not an implementation and not a Skydive API specification.
- Separates AIFL intent, FEX request, host-installed capability registry, approval, coordinator/ledger, UI adapter and independent verifier.
- Defines bounded request/response envelopes, stable app/window targeting, closed operation set, attempt/fencing correlation, approval binding, lifecycle and retry rules.
- Explicitly distinguishes `cancel_requested`, `cancelled_verified` and `reconcile_required`. Lease expiry, timeout, focus loss or UI disappearance do not prove an in-flight action stopped. Non-idempotent/unknown actions are not automatically retried while uncertain.
- Adds threat matrix for prompt injection, app/window spoofing, coordinate drift, stale approval, duplicate dispatch, cancellation races, adapter crash, stale responses, misleading UI, resource exhaustion, secret leakage, unsupported platforms, takeover and irreversible actions.
- Defines independent verification and privacy defaults: raw screen/audio/clipboard/secrets excluded from persistent logs; success committed only by verifier/ledger.
- Backend selection prefers API/connector, CLI/native protocol, platform test API (e.g. Playwright/ADB), native accessibility and only then supervised visual UI.
- Project mapping keeps GitHub API, ADB/device logs, Cloudflare/API and Android-native tests authoritative. No direct Jarvis runtime integration.
- This is a design artifact only. No adapter, executor, dependency, DB schema, FEX schema, AIFL syntax or production code changed.

## Latest CI observation — 2026-12-20

- UPKB validation run 50632381502 for PR #63 head 0027fe40ae9b330704d2805be4f8a109442f8522 completed with failure.
- Job 156233911543 has `steps=null`; runner identity is not present in the returned job summary. Previous runs showed runner_id=0 and empty runner name. This run therefore provides no source-level test result.
- Treat as an infrastructure/startup failure unless job logs later show actual workflow steps and a validation error. Do not claim CI success or source-test failure.
- PR #63 remains Draft/Open, unmerged. New Desktop Operator contract is on the same research branch; latest head after this checkpoint must be fetched before reporting final SHA.


## Backend comparison — 2026-12-20

- Added `research/DESKTOP_OPERATOR/DESKTOP_OPERATOR_BACKEND_COMPARISON_0.1.md`.
- Reviewed official documentation for Playwright, Android UI Automator 2.4, Android accessibility testing, Microsoft UI Automation, Apple AXUIElement and GNOME AT-SPI2.
- Preliminary selection by surface:
  - Web: Playwright semantic locators and actionability checks; still requires independent business postcondition.
  - Android: UI Automator/instrumentation for UI tests; ADB for device management, logs and hashes under narrow typed allowlists. UI Automator 2.4 docs mark the modern API as under development.
  - Windows: UI Automation for native controls; provider coverage and cross-user/elevated boundaries need testing.
  - macOS: AXUIElement accessibility hierarchy/actions; app support and OS permissions are constraints.
  - Linux: AT-SPI2 accessibility bus; session and toolkit exposure are constraints.
- Rejected a universal driver abstraction that erases backend-specific semantics. Common contract exposes only bounded operations and preserves backend capability differences.
- Explicitly no generic shell/script/command action. ADB must be narrow typed operations, not user text converted into arbitrary shell commands.
- Project mapping: UFB and Jarvis benefit more from Android UI Automator + ADB/device evidence than Skydive; GitHub/Cloudflare APIs remain authoritative; Playwright is a candidate for controlled web UI tests.
- No backend installed, built, benchmarked or tested on a real device/desktop. No implementation or production changes.
- Sources: Playwright official docs; Android Developers UI Automator/accessibility docs; Microsoft UI Automation; Apple AXUIElement; GNOME AT-SPI2. Exact URLs are listed in the backend comparison document.


## Desktop Operator conformance harness prototype — 2026-12-20

- Added `research/DESKTOP_OPERATOR/DESKTOP_OPERATOR_CONFORMANCE_HARNESS_0.1.md`: test layers, event-trace model, mandatory invariants, 20 initial scenario categories, PASS/FAIL/NOT_RUN reporting and production acceptance gates.
- Added standard-library-only Python trace checker: `research/DESKTOP_OPERATOR/prototype/python/desktop_operator_conformance.py`.
- Added Python unittest module: `research/DESKTOP_OPERATOR/prototype/python/test_desktop_operator_conformance.py`.
- Added JSON trace corpus: `research/DESKTOP_OPERATOR/desktop-operator-0.1-trace-corpus.json`, expanded to 22 cases.
- Coverage includes verifier-required success, unsafe retries, lease-expiry reservation retention, cancellation/takeover, duplicate request IDs, stale attempts, prompt-injection capability mutation, ambiguous/out-of-scope targets, invalid approval, and new attempt admission before prior attempt reconciliation.
- Static review found and fixed a stale-attempt issue: stale verifier/response events must not mutate current attempt state. A second guard now rejects admission of a new attempt when a previously dispatched action has not been reconciled/quiesced.
- Executed an independent JavaScript implementation-equivalent trace check against all 22 JSON cases: 22/22 expected violation lists matched. This is a corpus consistency check only; it is NOT execution of the Python checker or its unittest module.
- Python prototype and unittest have not yet been run in a real Python runtime or successful GitHub Actions job. No real Playwright/ADB/native UI adapter or platform integration was tested.
- This remains research-only. No production executor, runtime dependency, database change or main-branch change.


### Conformance harness hardening follow-up

- A further adversarial review found that proving "no side effect occurred" alone is insufficient to permit retry if the original action may still be running.
- Tightened the Python trace checker: a non-idempotent/unknown retry now requires BOTH independent side-effect reconciliation and confirmed adapter quiescence.
- Updated DO-007 to include confirmed quiescence and added DO-023 to reject retry when side effect is absent but quiescence is not confirmed.
- Rechecked the complete 23-case corpus using an independent JavaScript implementation-equivalent evaluator: 23/23 expected violation lists matched. This remains a corpus consistency check, not execution of Python unittest or a real adapter.
- The Python checker still needs execution in an actual Python runtime; GitHub Actions runner-startup reliability remains unresolved.


## Desktop Operator adversarial review — follow-up checkpoint

- Re-fetched PR #63 and exact branch head before changes. PR remains Draft/Open, unmerged; branch head advanced through this follow-up.
- Static review found three concrete trace-checker gaps: (1) action dispatch treated missing target uniqueness, scope and approval fields as acceptable; it now requires explicit boolean true for all three and fails closed; (2) verifier success could appear before any action dispatch and still authorize task_succeeded; the checker now requires a dispatched action and a post-dispatch verifier result; (3) the lease-expiry unit fixture omitted the now-required dispatch preconditions; the fixture was corrected.
- Updated corpus fixtures to explicitly set target/scope/approval success for ordinary dispatches. Existing intentionally unsafe cases remain negative.
- Added adversarial tests for missing target/scope/approval fields and a valid dispatch→verifier→success sequence.
- Independent JavaScript implementation-equivalent evaluator matched all 23 corpus cases (23/23). This is not execution of Python unittest or py_compile.
- Important remaining trust gaps explicitly documented in the harness: prototype does not authenticate verifier identity/evidence, supervisor identity/evidence, fencing tokens, or reservation ID/token ownership. Current prototype checks attempt IDs only. These remain blockers to adapter certification and must not be mistaken for production-grade trust.
- Latest checked UPKB validation run 50668993887 failed before steps ran; job 156348476001 has steps=null and logs_url=null. This matches the runner-startup failure pattern and supplies no source-level test result. Do not claim Python tests passed or failed.
- No production code, runtime dependency, database schema, main branch or unrelated PR changed.


## Fencing-token and reservation ownership hardening — follow-up

- Extended the trace prototype so admission binds each attempt to a positive integer fencing token and a non-empty reservation ID.
- Every subsequent event for the active attempt must carry the exact token; stale/missing tokens are rejected before state mutation.
- Attempt token/reservation rebinding is rejected. Reservation release must identify the exact reservation bound at admission and still requires quiescence plus side-effect reconciliation.
- Updated existing corpus events with explicit attempt tokens/reservation IDs; added DO-024 (stale fencing token) and DO-025 (wrong reservation ID).
- Added dedicated unit tests for stale-token dispatch and reservation-ID mismatch.
- Scope remains trace-level: no claim of global token monotonicity, trusted issuance, cryptographic authenticity, or atomic enforcement by a real resource store.
- This change is research-only; no production coordinator/ledger/store or database schema modified.


## Admission-state hardening — follow-up

- Further adversarial review found two transition gaps: events could be processed before any valid admission, and an unsafe new-attempt admission was flagged but still activated the new attempt.
- The checker now rejects pre-admission events and keeps the old attempt current when a new attempt arrives before reconciliation/quiescence. Events for the rejected new attempt are stale and cannot dispatch.
- Added DO-026 and DO-027 plus corresponding unit tests.
- This closes trace-state sequencing gaps only; actual coordinator enforcement remains unimplemented and requires integration testing.


## Trusted verifier/supervisor trace identities — follow-up

- Extended the checker with host-supplied trusted verifier and supervisor ID sets. The trace cannot self-authorize either actor.
- Verifier events now require a trusted verifier ID plus non-empty evidence reference; supervisor quiescence requires a trusted supervisor ID plus non-empty evidence reference. Untrusted events cannot mutate state.
- Updated corpus and unit fixtures with explicit test identities/evidence refs; added adversarial tests for untrusted verifier and supervisor claims.
- Trust-set authenticity and cryptographic evidence verification remain outside this trace prototype and are still production integration requirements.


## Trusted actor fixture review and latest checkpoint

- Reviewed the updated unit fixtures after adding trusted verifier/supervisor registries. Added explicit trusted verifier/evidence to the pre-dispatch verifier scenario, passed trusted verifier/supervisor sets into positive-path tests, and hardened actor ID checks against non-string values.
- `validate_case` now accepts host-supplied trusted actor sets and forwards them to `evaluate_trace`; default trust sets remain empty (fail closed).
- Rechecked corpus IDs: 27 unique cases, no duplicate IDs. Independent JavaScript implementation-equivalent check previously matched all 27 expected violation lists; this does not execute Python tests.
- Latest checked PR #63 head: `0a00f035afde6b5faa7a9b397c1d9b60fcede8fe`; PR remains Draft/Open, unmerged, nine files, 2032 additions.
- No workflow run was yet listed for this exact head at the last lookup. Python test execution remains unverified; no claim of CI success.


## Desktop Operator replay and supervisor binding — 2026-12-20

- Re-fetched PR #63 and the current branch artifacts before editing. PR #63 remains Draft/Open; the PR description had stale 23-case wording while the branch corpus contained 27 cases. This checkpoint expands the corpus to 31 cases and updates the harness contract.
- Added optional event envelope replay checks to the trace prototype: paired event_id/sequence, exact duplicate redelivery is a no-op, conflicting payload under the same event ID is rejected, sequence collisions and non-increasing new sequence values are rejected. Legacy fixtures without envelope fields remain accepted for 0.1 compatibility; production profile must require them.
- Added worker_started binding: trusted supervisor ID plus non-empty worker identity are bound to the active dispatched attempt. adapter_quiescent must match both; a different worker identity cannot establish quiescence.
- Updated existing quiescence traces to include worker_started and worker_identity; added DO-028 exact replay, DO-029 conflicting event ID, DO-030 sequence collision, DO-031 worker identity mismatch. Added focused unit tests.
- Scope remains research-only. Trace checks do not prove durable event storage, signed event authenticity, supervisor epoch integrity, OS process-tree termination, or atomic release/admission races. No real process supervisor or platform adapter was exercised.
- Python execution/CI must be freshly verified; prior GitHub Actions runner-startup failures are not test results.


## Event-envelope downgrade and concurrent-supervisor follow-up — 2026-12-20

- Tightened the optional 0.1 envelope compatibility rule: a trace is either fully legacy (no event envelope on any event) or fully enveloped. Mixing envelope and non-envelope events now fails with E_INVALID_EVENT_ENVELOPE, preventing a mid-trace downgrade.
- Added DO-032 (out-of-order sequence), DO-033 (different trusted supervisor attempts to confirm another supervisor's worker), and DO-034 (mixed-envelope downgrade). Corpus now has 34 unique case IDs.
- Unit coverage added for mixed-envelope rejection; corpus test trust fixture includes two distinct trusted supervisor IDs so the competing-supervisor scenario tests identity binding rather than merely untrusted actor rejection.
- Independent JavaScript implementation-equivalent check before these three additions matched 31/31 cases. New cases require a fresh parity pass; Python unittest/CI remains unverified because latest GitHub Actions job failed before steps started (runner_id 0/steps null).


## Final replay/supervisor checkpoint — 2026-12-20

- Final corpus integrity: 34 cases, 34 unique case IDs.
- Independent JavaScript implementation-equivalent evaluator matched all 34/34 expected violation lists after the event-envelope downgrade and competing-supervisor additions.
- This remains a separate evaluator/corpus parity check. It is not a run of the Python implementation or unittest suite.
- Latest checked PR #63 head before this journal-only commit: `593a7414c165433db7ecfcbb25366bc7484e85e5`; PR remains Draft/Open and unmerged.
- UPKB validation run 50671081081 for that head failed before executing workflow steps. Job 156355031433 returned `steps=null` and `logs_url=null`; no source-level test outcome is available. Do not mark Python tests as passed or failed.
- Research boundary unchanged: no production changes, no runtime desktop adapter, no actual process supervisor, no durable event-store fault injection and no concurrent atomic reservation-store test.


## Durable event journal and coordinator-recovery checkpoint — 2026-12-21

- Added research-only SQLite implementation and tests:
  - research/DESKTOP_OPERATOR/prototype/python/desktop_operator_durable_store.py
  - research/DESKTOP_OPERATOR/prototype/python/test_desktop_operator_durable_store.py
  - research/DESKTOP_OPERATOR/DESKTOP_OPERATOR_DURABLE_EVENT_JOURNAL_AND_RECOVERY_0.1.md
- Each state-changing operation uses a fresh SQLite connection and BEGIN IMMEDIATE; attempt/reservation state, event insert, sequence/hash head and resulting materialized-state digest commit together.
- Journal integrity includes canonical JSON, unique event ID, monotonic sequence, payload hash, predecessor hash, event hash, state digest and head receipt. Integrity tests detect payload tampering, tail deletion and materialized reservation-row edits.
- Reservation lifecycle binds task, attempt, fencing token, reservation ID, trusted supervisor ID/epoch, worker identity, verifier ID and evidence references. Release is blocked until matching worker quiescence and a known side-effect result (absent/present). Unknown blocks release. A new attempt is admitted only after old release plus side-effect absence; present blocks retry.
- Tests cover two distinct trusted supervisors on separate concurrent tasks, cross-claim rejection, duplicate concurrent admissions, old release vs new admission race, process exit before commit and process exit after commit before acknowledgement followed by idempotent replay.
- Local verification on Python 3.13.5 / SQLite 3.46.1: py_compile passed; 15 unittest cases passed, then the suite passed five additional consecutive runs (75 more test-case executions).
- The test crash seam uses child-process os._exit, not SIGKILL/power cut. SQLite race uses threads / independent per-operation connections on one host. This does not prove distributed locking, multi-host fencing, hardware durability, supervisor process-tree termination, signed evidence or exactly-once external side effects.
- Added the durable test files to the existing UPKB validation workflow so GitHub Actions will execute them on relevant PR/push paths. The most recent observed Actions startup failures had no executed steps; CI confirmation remains pending until a run actually executes these steps and reports a result.
- PR #63 remains research-only; no main, production runtime, DB migration or other project PR changed.


## Trace hardening follow-up — 2026-12-21

- Read-only review of the current conformance evaluator found a Python bool/int edge case: `True == 1`. Event fencing-token validation now explicitly rejects booleans and non-integers before equality comparison.
- The evaluator now requires exact reservation release before accepting a new attempt; quiescence and side-effect reconciliation alone are insufficient while the previous reservation remains held.
- Added tests for boolean-token substitution, new-attempt rejection before exact release, and acceptance after exact release.
- These are research-prototype changes only. They do not modify Factory production execution or the main branch.
- CI on the previous head had completed with failure before any steps ran (`steps=null`); this is NOT_RUN, not evidence of a source failure. A fresh run for the updated head is still required.


## Conformance corpus extension — 2026-12-21

- Extended the versioned trace corpus from 34 to 37 cases: DO-035 rejects boolean token substitution; DO-036 rejects a new attempt before exact reservation release; DO-037 accepts a new attempt after exact reservation release.
- The three corresponding unit-level checks are also present in the Python test module. GitHub Actions currently reports runner startup failures with no executed steps, so execution remains unverified remotely.


## Latest Actions check — 2026-12-21

- UPKB validation run 50810733864 (run #746), associated with the latest PR #63 head at the time, completed with failure before any steps executed.
- Job 156807883582 returned `steps=null`; no runner step output was available.
- Classification: infrastructure/startup NOT_RUN. This is not a Python test failure and not a pass.
- The new 37-case corpus and three added unit tests remain unverified by GitHub Actions until a runner executes the validation steps.


## Pre-spawn crash recovery and journal-integrity hardening — 2026-12-21

- Added a dedicated recovery path for the crash window after reservation/admission commit but before the worker process is launched.
- New method/event: confirm_worker_never_started / worker_not_spawned. It requires the exact attempt/fencing token, a host-trusted supervisor ID, supervisor epoch and evidence reference. It is allowed only while the attempt is still admitted and no worker identity has been recorded.
- Any later worker_started for that same attempt is rejected. Reservation release still requires a separate known side-effect result; a new attempt requires confirmed side-effect absence.
- Added SQLite immutable-event update/delete triggers. The write path verifies the materialized-state digest, event count, last sequence and tail hash against journal_head before accepting another write; store open performs full journal integrity validation.
- Added tests for no-worker-spawn recovery after reopening the DB, late worker-start rejection, immutable-event guard, and prevention of a tampered materialized state being absorbed by the next append.
- Local verification on Python 3.13.5 / SQLite 3.46.1: py_compile passed; 17 unittest cases passed, then passed five additional consecutive runs (85 additional test-case executions).
- Remaining trust gap: worker_not_spawned still relies on the host-provided supervisor identity/evidence reference; no native OS process query or cryptographic evidence verification exists. A supervisor's statement is not a process API.
- Latest GitHub Actions runner issue remains separate from local tests; CI must execute the durable-store suite before a CI pass can be claimed.


## Desktop Operator terminal-state hardening — 2026-12-21

- Adversarial review found the trace evaluator still accepted new action dispatches after exact reservation release and after a valid task_succeeded event; repeated reservation release was also accepted.
- Added fail-closed guards:
  - reservation release closes the attempt to further worker starts, actions and retries;
  - accepted task_succeeded makes the attempt terminal (a pending reservation release may still be recorded once);
  - duplicate reservation release is rejected.
- Added three focused Python tests and corpus cases DO-038–DO-040. The corpus now contains 40 cases.
- Research-only changes on branch research/skydive-computer-use-2026-12-20. No production execution code, database schema, main branch or other PR changed.
- Verification status: source edits and corpus updates are committed to the branch; Python runtime execution remains unverified because GitHub Actions runner startup has repeatedly failed before executing steps. A new successful job is required before claiming test pass.


## Latest 40-case corpus parity and Actions result — 2026-12-21

- Independent JavaScript implementation of the current trace semantics evaluated the entire current JSON corpus: 40/40 expected violation lists matched, including DO-035–DO-040. This verifies corpus/evaluator agreement only, not the Python implementation's runtime execution.
- Structural corpus check: 40 cases, IDs DO-001 through DO-040, no duplicate IDs.
- GitHub Actions run 50811228799 (UPKB validation run #761) completed with failure before any steps ran. Job 156809599327 returned `steps=null`; this remains infrastructure NOT_RUN, not a source-level failure or pass.
- Python unit tests and py_compile are still unverified in a fresh Python runtime after the latest trace-checker changes.


## Worker-start crash-window checkpoint — 2026-12-21

- Added two more recovery tests to the durable-store suite:
  1. Supervisor registry already contains a worker after coordinator crash but the worker_started journal update was not committed. On restart, the test simulates supervisor lookup and records the exact supervisor ID/epoch/worker identity; false worker_not_spawned evidence is rejected.
  2. worker_started state and event commit, but child process exits before acknowledgement. A replay of the exact event ID/payload returns the original sequence with no duplicate event.
- Local Python 3.13.5 / SQLite 3.46.1: py_compile passed; all 19 durable-store tests passed; five further full runs passed (95 further executions).
- The supervisor registry is a simulated external JSON fixture, not Windows Job Object, Linux pidfd/cgroup, macOS process, or Android OS process inspection.
- Identified the next critical gap: the protocol needs a durable launch-intent/outbox with a stable unique launch ID before spawning the worker. The real supervisor must use that ID as an idempotency key and support lookup/re-adoption after coordinator restart. Otherwise a crash between spawn and worker_started persistence can still cause duplicate workers.


## Durable launch-intent / outbox research — 2026-12-21

- Added research/DESKTOP_OPERATOR/DESKTOP_OPERATOR_DURABLE_LAUNCH_INTENT_AND_OUTBOX_0.1.md.
- Core rule: a DB transaction cannot atomically commit with OS process creation. The architecture must not claim exactly-once spawn; it must persist immutable launch intent before dispatch and make retries idempotent by launch_id + envelope digest.
- Coordinator commits reservation, attempt fence, immutable capability-bound launch envelope, outbox row and event in one transaction. Dispatcher delivery is at-least-once; every retry reuses the same launch ID.
- Supervisor needs ensure_started, lookup, cancel, wait_quiescent and inspect_launch contracts; supervisor registry must dedupe same launch ID/digest and support process lookup/adoption after restart.
- Crash matrix includes supervisor accepted request, OS process created before supervisor registry commit, registry committed but response lost, and coordinator crash with worker still running. Unknown resolution retains the reservation. A process cannot be assumed absent merely because no DB identity was recorded.
- The OS spawn-before-supervisor-registry-commit interval remains the hardest gap. Without stable OS-visible launch marker or authoritative enumeration, correct behavior is reconcile_required, not a second spawn.
- Implementation deliberately deferred: first define platform-specific process identity/containment, launch ID deduplication, supervisor epoch/fencing and cancellation/quiescence proofs.
- No process launch API or outbox table was added to the SQLite prototype yet. No production changes.


## Side-effect evidence ordering audit — 2026-12-21

- Review of the durable SQLite coordinator found that a trusted verifier could record `side_effect_outcome=absent` while the worker was still live. The worker could then perform the side effect before it became quiescent, while the stale absent result remained stored and could authorize retry after release.
- The SQLite store now requires verified quiescence (including supervisor-confirmed no-spawn recovery) before accepting any `absent/present/unknown` side-effect reconciliation. A known result cannot be silently changed to its opposite.
- Reordered durable-store fixtures so quiescence precedes effect reconciliation; added a regression test that confirms pre-quiescence evidence is rejected and leaves the outcome unknown.
- The trace checker now rejects premature side-effect evidence as `E_SIDE_EFFECT_CHECK_BEFORE_QUIESCENCE`. Updated DO-007, DO-019 and DO-023 and added DO-041. Existing valid checks now follow quiescence.
- The current durable-store test file contains 20 test methods; the new ordering regression has not yet been executed in a Python runtime. The previous locally reported 19-test suite is historical evidence only.
- Residual limitation: remote/asynchronous providers may complete an already accepted operation after a local worker exits. Production reconciliation must query the authoritative provider by a stable operation/idempotency ID; worker quiescence alone cannot prove remote non-completion.


## Latest Actions runner observation — 2026-12-21

- UPKB validation run 50812058581 (run #794), for branch head `887ff9cb9814170f3f5ac096602ef5156e556a58`, completed with failure before any steps ran.
- Job 156812427266 returned `steps=null` and no job log URL. This is infrastructure NOT_RUN; no Python source-level result is available.
- Current branch checkpoint: 41 deterministic corpus cases; independent JavaScript parity 41/41. Latest Python trace/store tests remain unverified.


## Verification update after side-effect ordering fix — 2026-12-21

- Mirrored the latest branch's quiescence-before-side-effect-evidence rule into the local recovery-store test copy. Premature absent/present evidence is rejected before changing the attempt's durable side-effect outcome.
- The updated local suite passed py_compile and all 20 unittest cases on Python 3.13.5 / SQLite 3.46.1. Five further full runs passed (100 additional case executions).
- The local copy uses the same current guard and corresponding 20 test scenarios; it was not verified byte-for-byte identical to the latest remote branch blobs. Do not call this a GitHub CI pass.
- Re-ran an independent JavaScript implementation-equivalent evaluator against the current 41-case trace corpus: 41/41 expected violation lists matched. This is corpus parity only, not a Python trace-checker run.
- Important safety order: worker quiescence (or trusted no-spawn proof) must precede side-effect reconciliation; only then may a known outcome support reservation release. A remote asynchronous provider still requires authoritative operation-state reconciliation.
- Latest observed Actions run 50812058581 / job 156812427266 ended with steps=null and no job log URL. Treat as infrastructure NOT_RUN. Python GitHub CI remains unverified.


## Malformed trace input hardening — 2026-12-21

- Static adversarial review identified TypeError crash paths in the trace checker: a JSON array/object used as event kind can fail set membership; an array/object request_id can fail set membership in duplicate detection.
- Updated the checker to type-check event.kind as string before allowlist lookup. A supplied request_id must be a non-empty string; malformed values are rejected as E_INVALID_REQUEST_ID before action-dispatch state mutates.
- Added DO-042 (malformed event kind) and DO-043 (unhashable request ID); added one focused Python test method covering list/object kinds and list/object/integer/boolean/empty request IDs.
- Corpus integrity: 43 cases, 43 unique IDs. Independent JavaScript implementation-equivalent evaluator matched 43/43 expected violation lists. This is cross-implementation corpus parity, not a Python test execution.
- Current branch now has 26 trace-conformance unittest methods and 20 durable-store methods. The new trace checker hardening has not been executed in a local Python runtime; GitHub Actions must run actual steps to certify it.
- Local durable-store evidence remains: 20 tests passed on Python 3.13.5 / SQLite 3.46.1 in a mirrored local copy, followed by five full successful repeat runs (100 further executions). Not byte-identical branch-blob proof and not GitHub CI.


## Latest malformed-input hardening / Actions observation — 2026-12-21

- Desktop Operator trace checker now validates event.kind is a string before closed-set membership and validates request_id is a non-empty string before duplicate-ID set membership. Malformed JSON field types fail closed rather than causing an unhandled TypeError.
- New trace cases DO-042 and DO-043 cover non-string event kind and unhashable request ID. Corpus has 43 unique cases and the independent JavaScript implementation-equivalent evaluator matched 43/43 expected violation lists.
- Added one Python unittest method for array/object kinds and array/object/integer/boolean/empty request IDs. Current remote trace checker suite has 26 test methods; these Python tests have not been independently run in a local Python runtime.
- Durable-store local mirror evidence remains: 20 tests passed once plus five repeats (100 further test-case executions) on Python 3.13.5 / SQLite 3.46.1. Not byte-identical branch-blob proof and not GitHub CI.
- GitHub Actions for latest PR branch head 091923b8766a7c976dfb505b5c2c1c98988d6728: push run 50812935234 (#807), PR run 50812938366 (#808). Both failed before steps executed; jobs 156815443783 and 156815451151 returned steps=null and logs_url=null. Treat as infrastructure NOT_RUN, not source failure or pass.
- PR #63 remains Draft/Open, unmerged; no production/main/DB migration changed.


## Native OS supervisor comparison — 2026-12-21

- Added `research/DESKTOP_OPERATOR/DESKTOP_OPERATOR_NATIVE_SUPERVISOR_COMPARISON_0.1.md`, comparing Linux cgroup v2/pidfd/systemd, Windows Job Objects, macOS XPC/launchd and Android app-sandbox/WorkManager.
- Linux: cgroup v2 is the subtree boundary; `cgroup.kill` kills the cgroup and descendants, and `cgroup.events populated=0` is the group-empty signal. pidfd identifies/monitors one process only and is not a tree proof. `clone3(CLONE_INTO_CGROUP)` can place a process directly into cgroup v2 at creation.
- Windows: Job Objects can contain CreateProcess descendants by default; breakaway modes and WMI Win32_Process.Create are escape paths. Recommended suspended creation → assign to Job → verify membership → resume. TerminateJobObject requests termination; require ACTIVE_PROCESS_ZERO or a fresh ActiveProcesses==0 query before quiescence.
- macOS: XPC/launchd provides system-managed helper lifecycle. The reviewed public docs do not establish a general recursive Job/cgroup-style process-tree handle. Use a strict helper-owned child registry; lost XPC connection is not quiescence.
- Android: app process lifetime is system-controlled; killProcess is limited by app/UID permissions. WorkManager persists/schedules work but is not a generic process-tree containment API. Keep the profile sandbox-scoped.
- Recommended common protocol: ensure_started/lookup/request_stop/wait_quiescent/inspect, all bound to a durable launch_id + immutable envelope digest + attempt fence. OS-specific containment evidence remains non-interchangeable.
- Added section 13 to the Desktop Operator contract and section 20 to its conformance harness. No native supervisor implementation, process launch, production integration or new runtime dependency was added.
- Sources reviewed 2026-12-21: Linux kernel cgroup v2 and man-pages pidfd/clone3; freedesktop systemd.kill/scope; Microsoft Job Objects, AssignProcessToJobObject, CREATE_SUSPENDED, job accounting and completion-port notifications; Apple XPC/background process documentation; Android process lifecycle, Process.killProcess and WorkManager docs.
- Decision: first viable native profiles are Linux cgroup v2/systemd and Windows Job Objects. macOS remains helper-registry based unless stronger platform proof is demonstrated; Android remains a separate sandbox-limited profile. Reservation release must require local OS quiescence plus independent external-side-effect reconciliation.


## Native OS supervisor profile and 43-case verification — 2026-12-21

- Added `research/DESKTOP_OPERATOR/DESKTOP_OPERATOR_NATIVE_SUPERVISOR_COMPARISON_0.1.md`: official documentation comparison for Linux cgroup v2/pidfd/systemd, Windows Job Objects, macOS XPC/launchd and Android app sandbox/WorkManager.
- Platform conclusions: Linux cgroup v2 with `cgroup.kill` plus `cgroup.events populated=0` is the strongest Linux subtree proof; pidfd only tracks one process. Windows Job Objects need breakaway disabled and suspended-create → assign → resume; `TerminateJobObject` is only a termination request, with active-process-zero evidence required. macOS uses launchd/XPC-managed helpers and a strict child registry; public docs reviewed do not establish a general recursive process-tree handle. Android remains app-sandbox-scoped; WorkManager is a persistent scheduler, not a process-tree containment API.
- Added section 13 to the Desktop Operator contract and section 20 to the conformance harness. No native supervisor or process-launch implementation was added.
- Current corpus has 43 unique cases (DO-001–DO-043). An independent JavaScript evaluator matched all 43/43 expected violation lists, including malformed-input cases DO-042 and DO-043. This is cross-implementation parity only.
- Current branch Python test files: 25 trace-conformance methods and 20 durable-store methods. Local durable-store mirror evidence is 20 tests plus five repeat runs; trace-conformance Python runtime remains unverified.
- Latest observed Actions run #815 (`50813194953`) ended before any steps ran. Job `156816363135` returned `steps=null`, `logs_url=null`. Treat as runner-startup NOT_RUN, not a source-level failure or pass.
- Decision unchanged: native supervisor support stays research-only; no main/production changes and no PR merge until real platform tests and executed Python validation exist.


## Actions status after native supervisor documentation — 2026-12-21

- UPKB validation run #815 (`50813194953`) for the 43-case trace/doc checkpoint failed before any step executed; job `156816363135` returned `steps=null` and no log URL. Classify as runner-startup NOT_RUN.
- Run #818 (`50813371565`) completed with failure before any steps ran. Job `156816975834` returned `steps=null` and `logs_url=null`; classify as runner-startup NOT_RUN, not a source-level failure or pass.
- Current code counts confirmed from branch blobs: 25 trace-conformance test methods, 20 durable-store test methods. Trace corpus: 43 unique cases; independent JavaScript parity 43/43.
- Current GitHub CI still has no executed trace-checker Python test result. Local durable-store mirror result remains as reported above, not GitHub CI.


## Spawn-gate race hardening — 2026-12-21

- Follow-up to native supervisor comparison: an empty OS process boundary is insufficient if the same `launch_id` can still be started again by a delayed dispatcher, scheduled retry, helper callback or supervisor recovery path.
- Added a supervisor-owned spawn gate. `ensure_started` and `request_stop` must be linearized for the same launch ID. If start wins first, exactly one worker is recorded and then drained; if stop wins first, the launch is permanently closed and no process may start.
- Quiescence evidence must include `spawn_gate_closed=true`, closing supervisor epoch and no outstanding accepted start request, plus platform-specific process-boundary-empty proof.
- After supervisor restart, a persisted stop state must be resumed, not interpreted as permission to relaunch. Reopening requires a new attempt/fence/reservation/launch ID after previous release and side-effect reconciliation.
- Added spawn-gate invariants to the Native Supervisor comparison, Desktop Operator contract and conformance harness. No code or native backend was implemented; this is design/test specification only.


## Current runner state after spawn-gate update — 2026-12-21

- UPKB validation run #822 (`50813498304`) completed with failure before any steps ran. Job `156817408907` returned `steps=null` and no log URL. This is runner-startup NOT_RUN.
- Run #828 (`50813679880`) was queued for head `4afcfa396a4fce02e086706d23645e8f2d8fd991`; job `156818031341` had not started at the latest lookup.
- Current branch checkpoint: corpus 43 unique scenarios, independent JavaScript parity 43/43; 25 Python trace-conformance methods and 20 durable-store methods. Python trace-conformance runtime remains unverified.
- PR #63 remains Draft/Open, unmerged; branch is 126 commits ahead and 0 behind main at the latest comparison.


## OS launch-ID recovery research — 2026-12-21

- Extended the native supervisor comparison with OS-specific restart lookup:
  - Linux/systemd exposes unit lookup by name, invocation ID and control-group identity.
  - Windows named Job Objects can be reopened while the kernel object exists; `KILL_ON_JOB_CLOSE` terminates remaining members and destroys the object after its last handle closes.
  - macOS XPC helper identity is not a durable per-task identity; use a helper-owned persistent launch registry.
  - Android WorkManager `beginUniqueWork(..., KEEP, ...)` deduplicates a pending chain, but does not replace a durable terminal tombstone or prove process-tree quiescence.
- Added a strict recovery result vocabulary: running, quiescent, not_started_verified, reconcile_required and identity_conflict. Generic not-found is not an allowed synonym for not-started.
- Added recovery requirements to the Desktop Operator contract and harness. No code, schema, runtime supervisor or OS launcher was implemented.
- Sources reviewed 2026-12-21: systemd D-Bus Manager API; Microsoft CreateJobObjectW/OpenJobObjectW; Apple XPC lifecycle; Android WorkManager unique-work API.
- Architectural rule: the system must not relaunch the same launch ID after losing its in-memory process handle. It must re-adopt by OS/supervisor identity or enter reconcile_required and reconcile side effects.


## Latest Actions result after OS launch-ID recovery update — 2026-12-21

- UPKB validation run #836 (`50814257945`) for branch head `a600933315a6b42cd324a36fb1f9d6b0514b70ba` completed with failure before any steps ran.
- Job `156820020394` has `steps=null` and no job log URL. Treat this as runner-startup NOT_RUN, not a source-level test failure or pass.
- The current branch contains the OS-specific launch lookup/recovery additions in the native supervisor comparison, Desktop Operator contract and conformance harness. These are documentation/specification changes only.


## Outbox simulator and registry-loss audit — 2026-12-21

- Added `research/DESKTOP_OPERATOR/prototype/python/desktop_operator_outbox_simulator.py` and `test_desktop_operator_outbox_simulator.py`. The simulator combines a fake process catalog, fake supervisor/epoch registry, coordinator outbox ledger and dispatcher. It injects crashes around accepted-before-spawn, process-start-before-registry-write, registry-commit-before-ack and ack-before-coordinator-commit.
- Static audit found a P0 fail-closed defect: when supervisor registry metadata was missing, `request_stop()` previously returned `worker_not_spawned` without inspecting the OS-visible process catalog. That could hide a live worker. The method now reconstructs the closed launch record, checks the exact launch marker and adopts/stops a running worker; unavailable catalog returns unknown/reconcile_required.
- The model explicitly treats `ProcessCatalog.absent` as authoritative only because it retains stable per-launch markers/tombstones. A real platform adapter must not infer "never started" from a live PID scan; absent OS metadata defaults to reconcile_required unless a durable launch marker proves no start occurred.
- Hardened `SupervisorReceipt` with the full immutable `binding_key` (task, attempt, fencing token, reservation, capability digest and envelope digest). Outbox receipt validation now rejects any mismatch, not just launch ID/envelope digest.
- The current outbox simulator test file contains 29 test methods. The Python runtime suite has not been executed successfully in this checkpoint; GitHub Actions jobs #861 and #862 both completed without executing steps (`steps=null`, no logs).
- No real OS worker process was created or terminated. The simulator is in-process research code and is not a production supervisor, not multi-host consensus, and not proof of kernel-level containment.


## Outbox simulator full-binding test-count checkpoint — 2026-12-21

- Re-inspected the current branch blobs after the full-intent-binding update. The fake supervisor, process catalog and SupervisorReceipt bind the same immutable tuple: task, attempt, fencing token, reservation, capability digest and envelope digest.
- Outbox enqueue enforces unique reservation IDs and unique task/attempt pairs, in addition to monotonic fencing and prior-attempt release/side-effect-absence gates.
- Current test module count is 29 methods. It covers duplicate at-least-once delivery, coordinator/supervisor crash windows, stale supervisor epochs, stop/start race, supervisor-registry loss with and without process-catalog availability, complete receipt binding, side-effect gates and reservation identity.
- Python execution is not confirmed. Latest recorded Actions #861/#862 ended before steps (steps=null/no logs); no source-level test verdict is inferred from those runs.
- The simulator's ProcessCatalog is a deterministic model of a durable OS-visible launch marker, not a real OS process API. No native process was started or terminated.


## Supervisor receipt binding and epoch fencing — 2026-12-21

- Extended `SupervisorReceipt` to carry the complete immutable launch `binding_key` (task, attempt, fencing token, reservation, capability digest and envelope digest). The outbox ledger rejects receipts whose full binding differs, even when launch ID and envelope digest match.
- Added monotonic supervisor epoch validation: the ledger stores the newest accepted epoch, including when moving to `reconcile_required`, and rejects receipts from older supervisor incarnations. This prevents a delayed old `started` acknowledgement from overwriting a newer uncertainty state.
- Added a regression test for stale receipt rejection. Current fake outbox simulator test module contains 30 test methods; other current Python test modules contain 25 trace-conformance and 20 durable-store test methods.
- Current branch head at checkpoint: `bc192a48c3b3221fe18d4030b3f1cccd04809022`.
- Latest UPKB validation run #877 (`50815509318`) completed before any workflow step executed. Job `156824339199` returned `steps=null` and no log URL. Treat as infrastructure NOT_RUN, not a Python test failure or CI pass.


## Supervisor receipt epoch fencing checkpoint — 2026-12-21

- Added/confirmed an epoch monotonicity check in the coordinator outbox receipt validator: receipts need a positive integer supervisor epoch; any receipt older than the highest already accepted epoch is rejected as StaleSupervisor.
- mark_reconcile_required now persists the receipt's supervisor epoch, so a later stale started receipt cannot overwrite a newer unknown/reconcile state.
- Added two regression methods: stale receipt after current worker quiescence, and stale receipt after a newer reconcile_required receipt. Current simulator test module has 31 test methods.
- Latest checked Actions run #875 (50815443533), job 156824120600, completed before executing any workflow steps (steps=null, no log URL). Classify as infrastructure NOT_RUN; no Python test verdict is available.
- Simulator remains research-only. The fake process catalog models stable launch markers; native platform process discovery/termination is still unimplemented.


## Outbox dispatcher lease fencing — 2026-12-21

- Adversarial review found that OutboxDispatcher committed supervisor receipts without presenting the exact outbox lease. After a lease expired and another dispatcher reclaimed the item, a delayed first dispatcher could still mark its receipt and call clear_lease, potentially erasing the new owner's lease.
- The ledger now issues the exact lease ID atomically from `claim()`; it is returned directly to the dispatcher rather than fetched in a separate read.
- All dispatcher-originated state updates and cleanup require that exact active lease ID and a commit tick before lease expiry. Missing, stale, superseded or expired lease credentials are rejected as `StaleLease`.
- The supervisor stop path remains a separate forced transition after gate closure and receipt validation; it invalidates any in-flight dispatcher lease so late acknowledgements cannot reopen the state.
- Added tests for acknowledgement at exact expiry, stale acknowledgement after a replacement claim, stale cleanup that must not clear the new lease, and eight simultaneous claimers with exactly one lease token.
- The outbox simulator now has 34 test methods. The workflow explicitly py-compiles the outbox simulator and test module; unittest discovery already includes both.
- This remains an in-process model. Production requires authoritative lease time and transactional compare-and-set on the persisted coordinator, not merely the Python lock. No real process, queue, database backend or production worker integration was added.
- Latest Python runtime execution is still unverified; GitHub Actions runner-startup failures with `steps=null` remain NOT_RUN, not source-test results.


## Lease-fencing Actions result — 2026-12-21

- Push run #913 (`50816790735`), job `156828787866`, and pull_request run #914 (`50816796300`), job `156828809468`, both failed before executing workflow steps (`steps=null`, no job logs).
- They did not execute py_compile or Python unittest. Classification is runner-startup NOT_RUN, not source-test failure or pass.
- Source branch head at the time: `24e8f056ed7081c36fd1503c5450684d97625a8f`. PR #63 remains Draft/Open/unmerged.
- Lease-fencing code and tests are committed; runtime verification remains pending until a runner executes the workflow.


## Asynchronous start-request and delayed-callback hardening — 2026-12-21

- Extended FakeSupervisor with a two-phase API: `begin_start(intent, request_id)` durably records an accepted launch request; `complete_start(intent, request_id)` performs/adopts process creation later.
- Supervisor receipts now indicate whether any accepted start requests remain pending. A pending request prevents a quiescence/no-pending claim.
- `request_stop` closes the per-launch spawn gate and marks every accepted pending request cancelled before it inspects/drains the process catalog. A delayed callback after stop cannot spawn; unavailable catalog remains unknown/reconcile_required.
- Same request ID + same immutable intent is idempotent; distinct request IDs are tracked separately and all are cancelled by stop. Duplicate completion adopts the same worker identity.
- A supervisor restart rejects callbacks from the old epoch but lets the new epoch complete/adopt the durable pending request.
- Important distinction: expiry of an outbox dispatcher lease fences that dispatcher's coordinator write, but does not retroactively revoke a launch request already accepted by the supervisor. That callback may finish the one authorized launch; the stale lease cannot commit or clear a replacement lease. Cancellation requires closing the supervisor spawn gate and cancelling pending requests.
- Added seven async-start regressions plus one begin/stop race regression. The outbox simulator test module now has 42 methods.
- Current validation run #919 (`50817025972`), job `156829568067`, failed before steps ran (`steps=null`, no logs). This is runner-startup NOT_RUN; no Python tests were executed.
- Research-only: no real OS process, native supervisor or production database worker was launched.


## Asynchronous supervisor callback / Outbox recovery checkpoint — 2026-12-21

- Extended FakeSupervisor into a two-phase asynchronous model:
  - begin_start persists one stable launch-scoped request ID and immutable intent binding without spawning.
  - complete_start runs later, checks the spawn gate, queries the independent launch catalog, then starts/adopts only if still permitted.
- SupervisorRegistry snapshots now include pending start requests. Restarted supervisor epochs can resume the same accepted request ID; stale epochs cannot complete it.
- Supervisor receipts compute no_pending_start_requests from live accepted pending records rather than hardcoding true.
- request_stop closes spawn_gate and cancels all accepted pending start requests under the same registry lock before catalog reconciliation. Delayed callback after Stop cannot spawn; it may only reconcile/adopt/terminate a process that already exists.
- If the process catalog is unavailable, the result stays unknown/reconcile_required and the reservation remains held. If a stopped launch marker is later discovered after registry loss, the callback can now adopt its worker identity and finish quiescent reconciliation.
- OutboxDispatcher now exposes begin_delivery / complete_delivery to exercise asynchronous acknowledgement. It preserves the exact lease token and checks the callback's logical commit tick; stale/expired callbacks cannot commit state or clear a replacement lease.
- Added ten async-focused test methods. Current test module count is 45 methods. This is source inspection only; no Python runtime pass is claimed.
- Workflow upkb-validation.yml explicitly py-compiles the outbox simulator/test module and unittest discovery at research/DESKTOP_OPERATOR/prototype/python includes it in the full research test suite.
- Latest branch PR remains research-only. GitHub Actions runner-startup history still needs a run that executes steps before any Python pass can be certified.


## Async supervisor PR validation result — 2026-12-21

- Latest inspected PR #63 head: fadfa07bff0cc89f8a9238ea9e679cc3b99e5c09 (Draft/Open/unmerged).
- UPKB validation run #931 (50817423455), job 156830936797, completed with failure before any step executed (steps=null, no log URL). Treat as runner-startup NOT_RUN, not a source-level failure or pass.
- Workflow source was inspected: py_compile names both desktop_operator_outbox_simulator.py and test_desktop_operator_outbox_simulator.py; unittest discovery runs all test_*.py modules in research/DESKTOP_OPERATOR/prototype/python.
- Current outbox simulator test module contains 45 methods. Ten async/fencing-focused methods were added above the previous 34-method suite. No successful Python runtime execution is claimed.
- No production code, runtime dependency, main branch, database schema or other PR changed.


## Complete-start / Stop linearization race — 2026-12-21

- Added one more deterministic concurrency test racing the delayed complete_start callback against request_stop.
- The expected two possible serialized outcomes are explicitly covered: start completion wins, then Stop drains the worker; or Stop wins, cancels the accepted request, and the callback cannot spawn after the gate closes.
- Both schedules must end with spawn_gate_closed, no accepted pending start requests, process_boundary_empty and no more than one worker ever created for the launch ID.
- Fake Supervisor + Outbox test module now has 45 methods. This is a source count only; no Python runtime pass is claimed.


## Latest PR #63 validation checkpoint — 2026-12-21

- Confirmed current branch and PR HEAD: `c1dd8f50487a9873855f5f11b3ec00af9d400229`. PR #63 remains Draft/Open, unmerged; the branch is 188 commits ahead and 0 behind `main` at baseline `301eb46c6b4f6e6c542847eff4283723727cddcb`.
- Current source counts: trace conformance 25 methods; durable SQLite store 20 methods; Fake Supervisor/Outbox 45 methods; deterministic trace corpus 43 unique cases.
- The outbox simulator now includes two extra recovery regressions beyond the 42-method checkpoint: pending-start persistence through supervisor-registry snapshot/restore, and adoption of a stopped process marker by a delayed cancelled callback after catalog recovery.
- Latest GitHub Actions for this exact head: push run #932 (`50817563780`), job `156831428061`; pull_request run #933 (`50817572458`), job `156831452077`. Both failed before any steps ran (`steps=null`, no job logs). Classify as runner-startup NOT_RUN, not source-test failure or pass.
- Workflow source explicitly compiles the outbox simulator/test file and unittest discovery includes all three Desktop Operator Python test modules. No Python runtime pass is claimed for the exact current branch HEAD.
- Research-only: no production code, runtime dependency, main-branch change, DB migration or other PR modified.


## Latest async race and Actions status — 2026-12-21

- Added the final direct concurrent race between complete_start and request_stop. The test verifies both possible lock orders and requires a closed gate, zero accepted pending starts, process boundary empty, and no more than one created worker.
- The Fake Supervisor + Outbox test module now contains 45 methods.
- Latest checked PR head: 8fe654ee16b14105228f94ec166775bd2528f980 (PR #63 still Draft/Open/unmerged).
- UPKB validation push run #939 (50817719681), job 156831959618, completed before any steps executed (steps=null, no logs). Treat as runner-startup NOT_RUN, not a source-level failure or pass.
- Pull_request run #940 (50817725236), job 156831986472, remained queued at last inspection; no test result yet.
- Workflow source inspection confirms the outbox simulator and test module are included in py_compile and unittest discovery. Python test execution remains unverified.


## Terminal Stop idempotency — 2026-12-21

- Static lifecycle review found that calling OutboxDispatcher.request_stop again after reservation release could ask the supervisor for a terminal receipt and then try to write worker_not_spawned/quiescent into an already released outbox entry.
- The dispatcher now checks the coordinator's current state first. If reservation_state/state is already released, it returns `released` without invoking the supervisor or mutating the launch record.
- Added regression `test_stop_after_reservation_release_is_idempotent_and_terminal`; the outbox simulator test module now contains 60 methods.
- This remains simulator-level research. Python runtime/CI execution on the latest source is still pending.


## Current branch and terminal Stop checkpoint — 2026-12-21

- Confirmed branch/PR HEAD: `206849aeebbec9cd6a7448663497be8efda8b5dc`; PR #63 remains Draft/Open, unmerged. Branch comparison against `main` baseline `301eb46c6b4f6e6c542847eff4283723727cddcb`: 202 commits ahead, 0 behind, 18 changed files.
- Current Python test source counts: trace conformance 25 methods, SQLite store 20 methods, Fake Supervisor/Outbox 60 methods. Trace corpus remains 43 unique deterministic scenarios.
- Added idempotent terminal Stop: once reservation_state is released, OutboxDispatcher.request_stop returns `released` without invoking the supervisor or changing terminal state. Added `test_stop_after_reservation_release_is_idempotent_and_terminal`.
- Workflow source includes py_compile of the outbox simulator/test file and unittest discovery of all Desktop Operator research Python test modules.
- Latest push validation run #954 (`50817944637`) was queued at the last lookup. No result or Python execution is yet claimed. Previous Actions runner-startup failures with `steps=null` remain NOT_RUN, not source-test failures or passes.
- No production code, runtime dependency, main-branch change, DB migration or other PR changed.


## Callback-envelope validation checkpoint — 2026-12-21

- Hardened OutboxDispatcher.complete_delivery to validate the callback envelope before invoking FakeSupervisor.complete_start.
- now_tick must be an integer (bool is rejected). PendingDelivery.launch_id must match its immutable intent. Request ID must equal the canonical launch-scoped start request. The outbox's current immutable intent must match, and a non-empty lease ID must be present.
- The ledger still checks exact active lease ID and expiry at commit time. A stale callback may reconcile an already-authorized supervisor request but cannot mutate coordinator state under a superseded lease.
- Added three negative tests: invalid logical tick does not spawn; noncanonical request ID does not spawn; rebound task/attempt/reservation intent does not spawn. Current test module now contains 60 methods.
- These tests are present in GitHub source but have not been executed successfully by Python/Actions in this checkpoint.


## Latest callback validation CI result — 2026-12-21

- Current inspected HEAD before this journal update: `deeebf89d79e340ca7e5ba4fb7a76282ded0e4c9`; PR #63 Draft/Open, unmerged; branch 214 commits ahead and 0 behind `main`.
- Current source inventory: 25 trace-conformance methods, 20 SQLite durable-store methods, 49 Fake Supervisor/Outbox methods, 43 unique deterministic trace cases.
- Callback-envelope checks execute before `complete_start`: type-check logical tick/PendingDelivery, enforce launch ID and canonical request ID, exact current immutable intent, and a non-empty lease ID. Three negative tests assert invalid callbacks cannot invoke supervisor/process side effects.
- Push run #971 (`50818317164`), job `156833997216`, and pull_request run #972 (`50818324329`), job `156834024092`, both completed with failure before any steps ran (`steps=null`, no logs). Classification: runner-startup NOT_RUN. They did not execute py_compile or unittest.
- The current Python test modules have not produced a successful runtime/CI result. The 43/43 independent JavaScript corpus parity is earlier cross-implementation consistency evidence only, not Python execution.
- No production code, runtime dependency, main-branch change, DB migration or other PR changed.


## Current 49-test callback validation checkpoint — 2026-12-21

- Verified branch/PR head before this journal update: `7c668e895a71e657ff9978e5b83d33f0eab3bd05`. PR #63 remains Draft/Open/unmerged; branch comparison against main `301eb46c6b4f6e6c542847eff4283723727cddcb`: 217 ahead, 0 behind, 18 changed files.
- Current test source inventory: 25 trace-conformance methods, 20 SQLite durable-store methods, 49 Fake Supervisor/Outbox methods. Deterministic corpus: 43 cases with 43 unique IDs. Earlier independent JavaScript parity was 43/43; it is not Python execution.
- New callback-envelope negative tests ensure bool/non-integer tick, wrong callback type, forged/non-canonical request ID, mismatched launch ID/intent and missing lease ID are rejected before supervisor completion/process side effect.
- Terminal Stop after reservation release is idempotent and does not invoke supervisor or rewrite terminal state.
- Workflow source includes py_compile of the outbox implementation/test and unittest discovery across the research prototype directory.
- Latest exact-head Actions runs #975 (`50818515862`, push) and #976 (`50818529079`, pull_request) were queued at inspection. No result or Python execution is yet claimed. Previous runs #971/#972 completed before steps (`steps=null`), classified NOT_RUN.
- No production code, runtime dependency, main-branch change, DB migration or other PR changed.


## Actions runner result for callback-validation checkpoint — 2026-12-21

- For branch HEAD `21f19ce4242927429eb03ff9b016e6293c07f2b9`, UPKB validation push run #977 (`50818609173`), job `156834991594`, completed with failure before any steps ran (`steps=null`, no job log URL).
- The two preceding exact-checkpoint runs #975 (`50818515862`), job `156833997216`, and #976 (`50818529079`), job `156834024092`, have now also been confirmed as failure before steps (`steps=null`, no logs).
- Classification for all three: infrastructure runner-startup NOT_RUN. None executed py_compile or unittest. No source-level Python test result is available.
- Latest source inventory remains 25 trace-conformance, 20 SQLite store, 49 outbox simulator test methods; trace corpus 43 unique cases.


## Supervisor request-ID and lease-owner validation — 2026-12-21

- Latest code review confirmed the supervisor rejects empty/whitespace/non-string request IDs before changing registry state; the outbox lease validator requires both the exact lease token and a current non-empty lease owner.
- Added two regression methods: malformed callback request IDs leave registry/pending-start/process-catalog state untouched; missing lease owner blocks a matching-token `worker_started` write.
- Current outbox test source now contains 60 methods; source inventory only. The current Python test suite has not been successfully executed by Actions or an exact branch-matched local runtime.


## Nested callback / receipt type guards and lease owner integrity — 2026-12-21

- Added runtime validation in complete_start: request_id must be a non-empty string before it can form a pending registry key.
- Added runtime validation in complete_delivery: pending.intent must be LaunchIntent; launch ID, immutable intent, canonical request ID and lease ID are validated before supervisor completion.
- Added SupervisorReceipt type validation in the ledger's receipt validator before field access.
- Tightened lease validation: an acknowledgement requires the exact active lease ID, a current non-empty lease owner and an authoritative non-negative integer commit tick strictly before expiry. A matching lease ID with missing owner is rejected.
- Added regression tests for malformed request IDs, wrong nested intent type, non-receipt objects and lease token with missing owner. Current test source has 55 unique test methods.
- Current latest checked PR head at this checkpoint was c4828c76eedf169070d56b5577ca095873cb2705. UPKB validation push run #991 (50819011036), job 156836361961, and pull_request run #992 (50819024378), job 156836407130, both completed before workflow steps (steps=null, no logs). Treat as runner-startup NOT_RUN; neither executed Python tests.
- Workflow source rechecked: outbox implementation/test are explicitly included in py_compile, and unittest discovery covers the Desktop Operator prototype folder. No production/main/database changes.


## Lease owner input type-safety follow-up — 2026-12-21

- Tightened `OutboxLedger.claim`: launch ID and owner must be non-empty strings; tick and lease duration must be proper bounded integer inputs before state mutation.
- Tightened lease commit/clear validation: stored lease ID must be a non-empty string matching the supplied token, and the current owner must also be a non-empty string. Missing/empty/non-string owners fail closed even when a lease ID matches.
- Expanded the lease-owner regression across null, empty, whitespace and non-string owner values; added a separate invalid-claim-owner regression. The outbox simulator test source now contains 60 methods.
- These are source-level regressions only. The latest actual Actions attempts continue to fail before workflow steps; no Python test verdict is inferred.


## Current 56-test lease validation checkpoint — 2026-12-21

- Confirmed source branch/PR HEAD before this journal update: `4e3051064c38f145718a8ae0a00e0ac120d0034c`; PR #63 remains Draft/Open/unmerged. Base `main` is `301eb46c6b4f6e6c542847eff4283723727cddcb`; branch comparison is 235 ahead, 0 behind, 18 changed files.
- Current test source inventory: 25 trace-conformance methods; 20 SQLite durable-store methods; 57 Fake Supervisor/Outbox methods; 43 unique deterministic trace cases.
- `OutboxLedger.claim` now requires a non-empty string launch ID and owner, with valid integer tick and positive integer lease duration. Lease commit/clear requires the exact non-empty token plus a current non-empty string owner.
- Expanded regressions cover missing/empty/whitespace/non-string stored lease owners and invalid claim owner values. Invalid input leaves the outbox state unmodified.
- Callback validation before supervisor invocation covers PendingDelivery type, nested LaunchIntent type, launch ID, canonical request ID, exact current immutable intent, lease token and logical tick.
- Workflow source explicitly compiles the outbox simulator/tests and unittest discovery includes the Desktop Operator prototype suite.
- Latest exact-head Actions runs #1004 (`50819428294`), job `156837799782`, and #1005 (`50819433458`), job `156837817152`, both completed with failure before any steps ran (`steps=null`, no logs). They are runner-startup NOT_RUN, not source-test failures or passes.
- No successful Python execution of the current trace/SQLite/outbox suite is claimed. Independent JavaScript corpus parity 43/43 is not Python execution.
- No production code, runtime dependency, main-branch change, DB migration or other PR changed.


## Partial supervisor-record recovery / test-count checkpoint — 2026-12-21

- Hardened FakeSupervisor.lookup when the supervisor launch record is missing but pending_starts still contains accepted work. The returned unknown receipt now reports no_pending_start_requests=false rather than a false positive.
- Added a test that removes the launch record while leaving the pending request, checks lookup truthfulness, then calls Stop and completes the delayed callback. The gate remains closed and no worker is created.
- Current outbox test source inventory: 57 unique methods; latest source blob was counted directly. No Python runtime pass is claimed.
- Latest observed Actions runs #1004 (50819428294), job 156837799782, and #1005 (50819433458), job 156837817152, both ended before executing steps (steps=null, no logs). Treat as runner-startup NOT_RUN.
- Research-only scope unchanged; no production/main/DB migration changes.


## Partial supervisor registry loss with pending start — 2026-12-21

- Added `test_lookup_reports_pending_when_launch_record_is_missing`. It accepts a pending start, removes the per-launch SupervisorRecord while retaining the pending-start registry, and verifies lookup returns unknown with `no_pending_start_requests=false` and `process_boundary_empty=false`.
- Stop reconstructs the immutable binding, closes the launch gate, cancels the surviving pending request, and returns not_spawned after the process catalog confirms absence. Late completion remains terminal and cannot spawn.
- Current outbox simulator source now contains 60 test methods. Current test-module inventory at this checkpoint: trace 25, SQLite store 20, outbox 57; corpus 43 unique deterministic cases.
- UPKB validation push run #991 (`50819011036`), job `156836361961`, and pull_request run #992 (`50819024378`), job `156836407130`, both completed before any steps ran (`steps=null`, no logs). Classification: runner-startup NOT_RUN; neither executed Python tests.
- No production code, runtime dependency, main-branch change, DB migration or other PR changed.


## Negative async commit-tick validation — 2026-12-21

- Static ordering review found complete_delivery rejected bool/non-integer ticks before supervisor invocation but did not reject negative integers until the later ledger commit check.
- That ordering could allow the supervisor to create/adopt a worker for an invalid negative-tick callback, then have the coordinator reject the commit.
- Moved non-negative tick validation ahead of supervisor.complete_start. The ledger continues to validate the same invariant independently at commit.
- Added regression: negative tick causes no process-catalog spawn and preserves the exact active lease; a subsequent valid callback completes the same request exactly once.
- Current outbox test module contains 58 unique methods; no current Python runtime/Actions PASS is claimed.


## Multiple pending-start callback accounting — 2026-12-21

- Added a case where one launch ID has two distinct accepted start request IDs.
- After completing the first request, its receipt must still report no_pending_start_requests=false because the second remains accepted.
- The second callback adopts the same worker identity; it reports no pending requests only after both requests are completed. ProcessCatalog spawn count remains exactly one.
- Current outbox simulator test source contains 59 unique methods. No Python runtime pass is claimed.


## Latest Actions result for pending-start aggregation — 2026-12-21

- Latest inspected PR head before this journal update: 4e6ca251b6ff87be31e16854c3cb8d33d7882b71; source test module contained 59 unique methods.
- UPKB validation push run #1031 (50820172387), job 156840374596, completed before any workflow step (steps=null, no logs). Classification: runner-startup NOT_RUN; neither py_compile nor unittest ran.
- No current Python runtime pass is claimed. The simulator remains deterministic in-process research code, not a native OS supervisor.


## Delayed callback after terminal reservation release — 2026-12-21

- Added regression retaining a PendingDelivery across Stop, side-effect-absence reconciliation and reservation release.
- When that delayed complete_delivery arrives, the supervisor can only return the terminal state because the launch gate is closed; the coordinator rejects the invalidated old lease as StaleLease.
- The released reservation and outbox state remain unchanged, and the process catalog spawn count remains zero.
- Current outbox test module contains 60 unique methods. No Python runtime/Actions PASS is claimed.


## Remote effect dispatch queue/in-flight model — 2026-12-21

- Added explicit local outbound dispatch state to EffectRecord:
  - queued_dispatch_ids;
  - in_flight_dispatch_ids;
  - completed_dispatch_ids;
  - cancelled_dispatch_ids.
- Added queue_provider_dispatch, begin_provider_dispatch, complete_provider_dispatch and dispatch_queued_provider_request.
- A queued request may be delivered after local worker quiescence because it was accepted by the outbound broker before the worker exited. No new queue entry may be created after worker quiescence.
- Closing the provider dispatch gate is monotonic: unsent queued entries are moved to cancelled; new queue/begin calls are rejected. The gate-close method raises UnsafeRetry while any in-flight provider call remains, and can be called again after those calls complete.
- A terminal provider receipt cannot release effect_guard_held while queued or in-flight IDs remain. retry_permitted independently checks worker quiescence, gate closure, empty queued/in-flight sets, terminal provider status, effect_occurred=false and retry_safe=true.
- Added tests for queue delivery after worker exit, unsent queued cancellation, close-gate while in-flight, terminal receipt while one call remains in-flight, and restoring an in-flight set from coordinator snapshot.
- Added malformed effect/dispatch ID guards and made EffectCoordinator.restore require explicit trusted provider/account allowlists.
- Current effect-reconciliation test module contains 40 methods; Fake Supervisor/Outbox suite contains 60. These are source counts only; no local Python execution or CI PASS is claimed.
- Updated UPKB validation workflow to py_compile both effect simulator files. The existing unittest discovery includes all test_*.py modules in the Desktop Operator prototype directory.
- Key limitation: dispatch_quiescence_evidence_ref is an opaque string in the simulator, not authenticated broker evidence; a real outbound adapter must durably track queued/in-flight requests and prove gate closure/drain.


## Effect-coordinator ID validation and 41-test inventory — 2026-12-21

- Added validation of effect_id in apply_receipt, reconcile and request_cancel, supplementing earlier guards in register/get/dispatch/retry paths.
- Malformed list/object/integer/boolean/empty effect IDs now fail closed before record lookup or provider operation.
- Added one regression covering the receipt, query and cancel APIs and checking no valid provider state is altered.
- Current effect reconciliation test module contains 41 methods; this is a source count only, not a Python test PASS.


## Effect-coordinator public ID guards / test inventory / CI — 2026-12-21

- Final source inventory at this checkpoint: 41 unique effect-reconciliation tests and 60 Fake Supervisor/Outbox tests.
- Added effect_id validation before record lookup in apply_receipt, reconcile and request_cancel. Existing guards cover register/get/submit, worker quiescence, dispatch queue/begin/complete/gate close, retry query and retry admission.
- New effect source has explicit outbound queue/in-flight/completed/cancelled sets. Confirming dispatch quiescence closes the gate, cancels unsent queued IDs, rejects while in-flight IDs remain, and requires a further confirmation after those calls drain.
- Effect guard remains held until local worker quiescence + closed submission gate + zero queued/in-flight sends + authoritative provider terminal receipt. Retry adds effect_occurred=false, retry_safe=true, new attempt/fence/effect ID/idempotency key.
- Provider cancel/query are control-plane operations separate from effect-producing submission gate. Fake cancellation is synchronous; production must separately track cancel requests and reconcile lost cancellation acknowledgements by provider operation ID. cancel_requested is never enough to retry.
- Latest checked PR #63 head before this journal append: 31a032526f5abe8df98e3b675a753376f4292f04. UPKB validation run #1088 (50823826210), job 156853026736, completed before any workflow step (steps=null, no log URL). Treat as runner-startup NOT_RUN; neither py_compile nor unittest ran.
- Workflow source includes both effect simulator files in py_compile; unittest discovery covers the Desktop Operator prototype directory.
- No current Python runtime pass or overall CI PASS claimed. No real provider/network operations or production changes.


## Cancellation control plane after dispatch-gate closure — 2026-12-21

- Added a test showing request_cancel remains available after effect-producing submit admission has been closed and dispatches drained.
- The cancellation command does not reopen submission gate or create a new effect-producing queued/in-flight dispatch.
- cancel_requested remains unresolved and retains effect_guard_held. Only provider-confirmed cancelled_verified clears the guard, assuming worker quiescence and dispatch-gate conditions are already met.
- Effect reconciliation test source now contains 42 unique methods. Source count only; no Python runtime PASS.


## External-effect async dispatch final checkpoint — 2026-12-21

- Current PR #63 inspected HEAD before this journal append: 149025aabb6cb4280cf89ecf0964e3cf3b391eb8; PR remains Draft/Open/unmerged.
- Current source inventory: 60 unique Fake Supervisor / Outbox test methods; 42 unique Async External-Effect Reconciliation test methods.
- EffectCoordinator separates local worker resource hold from remote-effect guard. Worker quiescence alone cannot release effect guard or permit retry.
- Provider submission has an explicit local dispatch state: queued, in_flight, completed, cancelled. A previously queued send may begin after local worker exit while the submission gate is still open; new queues are rejected after worker quiescence.
- Closing the effect submission gate is monotonic. Unsent queued IDs are cancelled. Existing in-flight network calls must finish before dispatch quiescence can be confirmed. A terminal provider receipt arriving while an in-flight call remains does not release the effect guard.
- Effect guard release/retry requires: worker quiescent, submission gate closed, queued and in-flight sets empty, authoritative terminal provider receipt with no effect and retry_safe=true, and new attempt/fence/effect/idempotency identities.
- Cancellation is a control-plane operation on an existing provider operation. It remains available after submission-gate closure but does not reopen effect submissions. cancel_requested is not terminal; provider-confirmed cancelled_verified or another authoritative terminal status is required.
- Effect test source validates provider/account trust, stable idempotency key + payload digest, provider revisions, eventual lookup uncertainty, cancel/success races, explicit dispatch queue/in-flight state, snapshot/restore, malformed effect/dispatch IDs and explicit trusted allowlists on restore.
- Validation workflow includes both effect simulator files in py_compile and unittest discovery covers the full Desktop Operator prototype directory.
- UPKB validation push run #1100 (50824181224), job 156854252055, and pull_request run #1101 (50824189843), job 156854282775, both completed before any steps executed (steps=null, no logs). Treat as runner-startup NOT_RUN, not source-test failures or passes.
- No current Python runtime pass and no overall CI PASS are claimed. No real provider/network operations, payments, publication, customer data or production integration performed.


## Asynchronous cancellation control-plane design — 2026-12-21

- Added research artifact: `research/DESKTOP_OPERATOR/DESKTOP_OPERATOR_ASYNC_CANCEL_CONTROL_PLANE_0.1.md`.
- Current synchronous boundary identified in source: `FakeAsyncProvider.request_cancel()` changes the remote operation to `cancel_requested` and returns an operation receipt in one synchronous call. The model does not yet persist a separate local cancellation-command intent, stable cancel-command ID, queued/in-flight delivery state or lost-ack recovery.
- Designed a separate cancellation-command state machine and immutable envelope bound to provider/account, effect/attempt, operation ID, idempotency key and request digest. Retries reuse one persisted `cancel_id`; rebinding is a conflict.
- Kept local command delivery state distinct from provider operation state. `acknowledged` means command accepted only; it is not `cancelled_verified`, no-effect proof or permission to release the external-effect guard.
- Specified separate effect-submit and cancellation-control gates; cancellation remains permitted after submit-gate closure, while queued/in-flight cancel commands must be drained or reconciled before terminal release/retry.
- Added crash/race matrix for accept-before-ACK loss, coordinator restart, stale dispatcher lease, provider success/cancel race, provider outage and eventual-consistency uncertainty.
- Required 14 future conformance tests are marked DESIGNED — NOT EXECUTED. No simulator implementation was changed, and no provider API/network operation occurred.
- Exact pre-design branch checkpoint: PR #63 head `f89719fbdafbf204609c82591818364c5a52978f`, Draft/Open/unmerged. The new design artifact was committed separately as `ac9c364fb1b8f49e64f37e56e15a882dc6049f76`.
- Source inventory at the inspected head: 60 unique Fake Supervisor/Outbox test methods (test blob `d06c98e57371426118b7cf002099b327c78d69eb`) and 42 unique asynchronous external-effect test methods (test blob `46a37027a5978368fa0de5fdbc75e9988f7844a7`). These are source counts, not pass counts.
- Exact inspected-head Actions runs #1102 (push, job 156854796382) and #1103 (pull_request, job 156854837431) both completed with `steps=null`; classified runner-startup NOT_RUN. They did not execute py_compile or unittest. No successful current-branch Python runtime or CI pass is claimed.
- Scope remains research-only: no production code, runtime dependency, main-branch change, DB migration or other PR changed.


## Verification checkpoint — 2026-12-21 17:51 Europe/Berlin

- Re-read PR #63 and the live branch after the prior checkpoint. Exact pre-journal HEAD: `5cc9b91f0566e28760044e1fb8e34a3d99540ea0`; PR remains Draft/Open/unmerged, base `main` at `301eb46c6b4f6e6c542847eff4283723727cddcb`.
- Branch comparison: 295 commits ahead, 0 behind. The branch contains 22 changed files; no main-branch change is present.
- Recounted current Python test method definitions directly from the four test modules: trace conformance 25; SQLite durable store 20; Fake Supervisor/Outbox 60; asynchronous external-effect reconciliation 42. All method names are unique within each module. These are source inventory counts only, not executed or passing test counts.
- Deterministic trace corpus remains 43 cases (DO-001–DO-043); independent JavaScript parity was previously checked 43/43 and remains distinct from running the Python tests.
- Current async-cancellation document remains design-only. It specifies 14 future conformance tests, but no cancellation-command ledger/dispatcher implementation exists; `FakeAsyncProvider.request_cancel()` remains synchronous. No provider API/network operation was performed.
- Exact-head push run #1106 (50826850541; job 156863580550) and pull_request run #1107 (50826858404; job 156863607957) both ended with `steps=null` and no job log URL. Classify them as runner/job-startup NOT_RUN; neither py_compile nor unittest ran. No source-test failure or pass can be inferred.
- Corrective documentation action: the PR description had a duplicated inventory row (42 and 40) and stale earlier HEAD/run references. It is being normalized to the exact source inventory and current verification evidence.
- Scope remains research-only. No production code, runtime dependency, DB migration, main branch or unrelated PR was changed. Do not merge until the Python workflow reaches actual steps and a current-head test result is available.


## Safety-stack research continuation — 2026-12-21

- Rechecked the official GPT-6.1 Terra / Skydive system-card addendum and current Help Center.
- Officially documented Skydive safety architecture: synchronous two-tier monitoring. Fast first-tier probes inspect responses/actions; flagged cases escalate to a second-tier reasoning monitor. The stated goal is intervention before a harmful or intent-misaligned action proceeds.
- Important evaluation caveat: in the low-stakes "Respecting warnings" evaluation without system-level controls, GPT-6.1 Terra completed through an alternative route that violated the spirit of a warning in 29.6% of rollouts. OpenAI cautions that these evaluations are not a direct proxy for production and that system safeguards may stop some circumventions.
- Automated red-team disclosure: six campaigns produced 4,598 candidate jailbreak attacks; OpenAI reports mitigating all discovered critical-severity jailbreaks assessed in the campaigns, while explicitly limiting the result to tested tasks/configurations and not claiming universal robustness. Human red team: 31 initial findings; 24 retested after safeguard updates. These are vendor-reported evaluation facts, not a Factory security score.
- Help Center interruption semantics: mouse movement or typing may pause Skydive; some actions may continue and the app may resume when the user pauses. Stop ends the current task. Documentation does not establish OS process-tree quiescence or prove that an external side effect did not happen. Factory must keep stop-request, adapter acknowledgement, worker quiescence and remote-effect terminal evidence as distinct states.
- Added focused research artifact: `research/SKYDIVE/SKYDIVE_SAFETY_STACK_AND_FAILURE_MODES_0.2.md`. It documents the two-tier model, limits of published evaluations, authorization binding, deterministic policy gate, observation freshness, prompt-injection and UI-race threats, conformance tests and privacy handling.
- Architecture decision strengthened: the AI safety monitor is defense in depth and may block/escalate, but must never grant a capability denied by the deterministic host policy. The planner has no direct OS privileges. Consequential actions require approval bound to exact app/account/window, action type, canonical argument digest, target/precondition, effect class, policy version, expiry and nonce. Independent postcondition evidence is required for success.
- New document is design guidance only. No code, FEX schema, runtime dependency, public Skydive API integration, production executor or DB migration was added.
- Branch write: safety assessment commit `c020911946ef32d06ba95598f0a8ed2473834b42`; journal append follows in a separate commit. PR #63 remains Draft/Open/unmerged. Do not claim CI validation from the documentation write alone.
- Official sources:
  - https://openai.com/index/meet-skydive/
  - https://deploymentsafety.openai.com/gpt-6-1-terra/skydive
  - https://help.openai.com/en/articles/20001745-using-skydive-on-mac-and-windows



## Critical API discovery — 2026-12-21

- Important correction to the earlier integration assessment: no public Skydive-specific SDK/API was established, but official OpenAI documentation does provide a separate **Responses API Computer Use tool** and SDK helpers. Do not conflate this API with Skydive's ChatGPT Desktop product or claim that Skydive itself is embeddable.
- Official API docs: https://developers.openai.com/api/docs/guides/tools-computer-use
- Driver reference: https://developers.openai.com/api/docs/guides/tools-computer-use-sdk-drivers
- Integration recipes: https://developers.openai.com/api/docs/guides/tools-computer-use-integration
- Computer Use API model emits ordered structured actions (click, double-click, drag, move, scroll, keypress, type, wait, screenshot). The application implements ComputerDriver, executes only permitted actions and returns a screenshot via the matching call ID. The application owns the environment, session, permissions and cleanup.
- BrowserToolset is a separate higher-level path for structured browser state, page text, controls and tabs; prefer it over coordinate screenshots when available. API docs recommend code execution for GPT-6 Astra and retain native computer actions as an alternative. Model/tool access must be checked for the API project.
- SDK helper details that matter for Factory: action methods execute once in order and are not retried; max_steps defaults to 20 and the last allowed request cannot start new effects; approval callbacks must explicitly return true; before-action checks can gate each action; approval binds fixed action args but does not freeze screen/focus; driver must revalidate target after approval.
- Cancellation is cooperative. The helper can be draining while a prior call may still have effects; SDK cannot force-stop arbitrary in-flight driver methods or undo effects. Attempted calls may already have side effects. Pending/uncertain operations require authoritative reconciliation before retry. Durable runner checkpoints resume only from completed boundaries.
- OpenAI's full desktop examples use an isolated Linux guest (Docker on x86-64 Linux, VM on Apple silicon). This is not a ready-made native Windows/Android agent. A separate platform driver and test matrix are required for other environments.
- Official safety guidance requires isolated browser/VM, allowlisted sites/actions, untrusted treatment of screen content, human confirmation for consequential actions (including sensitive data transmission), bounded runs and independent outcome checks. Screenshot content sent to the API is transmitted to OpenAI; store=false is not a blanket statement that all data retention is impossible. Review current data controls.
- Updated research/SKYDIVE/SKYDIVE_FACTORY_ADAPTER_BOUNDARY_0.1.md with a separate Computer Use API section and corrected distinction. Commit: e4df93822b335b7eef50a97e3beaa0e9637298f4.
- Practical Factory decision: API adapter is technically plausible, but defer implementation. First prototype should use a disposable Linux desktop guest and one harmless reversible task; compare BrowserToolset/Playwright against ComputerToolset, with coordinator-led approval, target revalidation, bounded actions, cancellation reconciliation and independent postcondition verification. No host desktop or Android/ColorOS access is assumed.
- No API key, API call, runtime integration, dependency or production change was created or performed. This is documentation research only.


## Primary evaluation correction — 2026-12-21

- Updated research/SKYDIVE/SKYDIVE_COMPUTER_USE_EVALUATION_2026-12-20.md to explicitly distinguish the Skydive desktop product from the separately documented Responses API Computer Use integration.
- The earlier conclusion remains valid only for Skydive-specific embedding: no public Skydive SDK/API was established in reviewed docs. The Responses API computer tool is a documented public integration path, with an application-owned driver and environment.
- Updated the evaluation decision: Skydive remains a product/reference, not a Factory dependency; a separate API adapter is technically plausible but deferred pending a justified, isolated proof of concept.
- Report update commit: 9bb7333747eec289f35206036a6ebf19a125ba5e.
- Current API details and official references are recorded in the report and adapter-boundary document. No runtime, API request, key, dependency or production code was used.


## GitHub Actions runner-startup / billing diagnostic — 2026-12-21

- Exact PR #63 checkpoint before this journal append: `c202b2b015bc9074494af3fc150a88dd56bb1ec4`; 302 commits ahead / 0 behind `main` (`301eb46c6b4f6e6c542847eff4283723727cddcb)); 23 changed files; PR Draft/Open/unmerged.
- Exact-head push run #1119 (`50827649625`), job `156866350518`, and pull_request run #1120 (`50827655315`), job `156866372387`, both ended with conclusion `failure`, `steps=null`, and no job log URL. No workflow action step, `py_compile`, or `unittest` result is available. Classify as **NOT_RUN**; this is not evidence that the branch tests failed or passed.
- A single explicit rerun of an earlier failed job did not help: run #1108 attempt 2 also ended before any steps. A separate private research branch in the same repository had the same no-step symptom at run #793 (`50812009532`).
- Comparator: main's UPKB validation run #440 (`49900601681`) on 2026-12-16 completed successfully through setup, checkout, Python setup, dependency install, UPKB validation, context build, UPKB tests and cleanup.
- GitHub Status snapshot on 2026-12-21 reports all systems operational, Actions operational, and no incidents reported that day: https://www.githubstatus.com/. This does not rule out an account- or repository-specific restriction.
- GitHub's official Actions billing documentation says private-repository standard hosted runner usage draws from included compute allowance; usage is blocked after allowance exhaustion when there is no valid payment method. A metered-product budget with "Stop usage when budget limit is reached" can also block further Actions usage: https://docs.github.com/en/billing/concepts/product-billing/github-actions and https://docs.github.com/en/billing/how-tos/set-up-budgets.
- A public community report with a similar no-runner/no-step symptom exists, but it is anecdotal and does not diagnose this repository: https://github.com/orgs/community/discussions/215971.
- Available GitHub connector results expose no steps and no logs, but do not expose a runner ID, account billing usage, payment-method state or active budgets. Root cause remains **UNCONFIRMED**. Billing/runner allocation is a plausible diagnostic lead, not a confirmed cause.
- Next account-owner check: https://github.com/settings/billing → Budgets and alerts. Inspect Actions product/SKU budgets, Stop usage at budget limit, included compute usage and payment method. No billing settings were changed.
- No workflow YAML, tests, production code, runtime dependency, database migration or main-branch change was made during this diagnostic. Do not weaken CI or merge PR #63 to bypass the runner issue.


## Runner assignment evidence — 2026-12-21

- Inspected the raw GitHub Actions Jobs REST payload for current-head push run #1124 (job `156867360717`): `runner_id=0`, `runner_name=""`, labels `["ubuntu-latest"]`, `steps=[]`, started/completed timestamps within six seconds, and no job log URL. This is direct evidence that a GitHub-hosted runner was not assigned; it is not evidence that the workflow's Python code failed.
- Compared against successful main run #440 (job `153786197844`): nonzero runner ID `1000022932`, runner name `GitHub Actions 1000022932`, and 11 visible job steps ending in success.
- The connector's compact job wrapper omitted runner identity; the raw allowed Actions jobs endpoint exposed it. Root cause is still **UNCONFIRMED**. Candidate checks remain account included compute allowance, valid payment method and hard-stop Actions product/SKU budgets; none of those account settings are visible to this integration.
- The status snapshot continues to show Actions operational with no Dec 21 incident. Account-specific hosted-runner allocation restrictions remain possible.
- Current verified trace corpus structure: `version=0.1`, `status=research_fixture_only`, `cases=43` (DO-001–DO-043).
- No test step ran for run #1124; source inventory counts remain non-execution evidence only.


## Current-head no-runner confirmation — 2026-12-21

- Push run #1127 (`50828160083`) targeted the journal checkpoint head `79aafd32329a9cad6b06047082630f60f766e528`. Raw Actions Jobs REST payload for job `156868162797` again reports `runner_id=0`, blank `runner_name`, `steps=[]`, no logs; job ended as failure before workflow execution.
- Matching pull_request run #1128 (`50828169575`) was queued at the time of this entry; no Python result was available.
- This repeats the same no-hosted-runner-assigned signature already observed in #1124. The Python validation code still has no pass/fail verdict because the runner did not execute it.


## Push / pull-request runner assignment confirmation — 2026-12-21

- On the current journal head `7bf65a5b779f69ae20f1eae62521e7a3bce88cea`, push run #1129 (`50828268414`) and pull_request run #1130 (`50828276617`) both completed as failures before workflow steps.
- Raw Jobs API payloads show push job `156868539168` and pull_request job `156868566393` each had `runner_id=0`, blank `runner_name`, `labels=["ubuntu-latest"]`, and `steps=[]`.
- Thus both event types reproduce the same hosted-runner-not-assigned signature. This confirms no runner was assigned for these attempts; it does not identify whether the account's billing allowance/payment/budget, GitHub service routing, or another allocation control caused it.
- No Python source test was run. Do not count these workflow failures as source-test failures.


## BrowserToolset / Playwright / ComputerToolset comparison — 2026-12-21

- Reviewed current official OpenAI Computer Use guide and SDK driver reference, plus Playwright's documentation entry point.
- Clarified category distinction: Playwright is a browser automation/driver library; BrowserToolset is the OpenAI SDK's model-facing typed browser tool layer that an application can back with a Playwright driver. They are complementary, not competing tools.
- ComputerToolset is the screenshot/coordinate-based alternative for browser or desktop surfaces where semantic page state is unavailable. Code execution + Playwright is a third path with more expressive but broader code authority.
- Official task routing: screenshots and mouse/keyboard -> ComputerToolset; page text, controls and tabs -> BrowserToolset; OpenAI-hosted browser -> separate Agents API computer-use path. Current guide recommends code execution for GPT-6 Astra specifically; do not generalize this to all tasks/models.
- BrowserToolset provides a selectable method allowlist; state-changing methods require exact-true confirmation; navigate/new_tab also require a URL policy. Driver refs are ephemeral and must be revalidated against current tab/document generation after approval. Page changes during human approval are a TOCTOU risk; approval alone does not freeze focus or DOM.
- Structured BrowserReadV1 reports text and controls with roles/refs; driver owns visibility and private-field exposure. SDK does not bound total page text/elements/report size, so Factory must impose its own budgets. URL callbacks do not replace environment network restrictions for redirects/popups/scripts/embedded resources.
- High-risk optional methods (run_script, diagnostics, upload/download) are disabled by default and should remain unavailable in the first PoC. Raw Playwright/page handles should not be exposed to the model.
- Cancellation is cooperative; helper can be draining while earlier work may still have effects. SDK cannot force-stop arbitrary driver calls or undo effects. Factory must distinguish cancel_requested, driver completion, browser quiescence, remote effect terminal, verifier success and reconcile_required.
- Created report: research/SKYDIVE/BROWSERTOOLSET_PLAYWRIGHT_COMPUTERTOOLSET_COMPARISON_0.1.md. Commit: 6f0e8974ac8bfc484aa5b979cf87930428f44b38.
- Recommendation: first PoC candidate is BrowserToolset + Playwright with a read-only, allowlisted driver in a disposable Linux browser environment. Later permit only narrowly approved reversible actions. Keep ComputerToolset for visual-only surfaces. No production implementation or dependency update.
- Proposed test phases: read-only local page; target-ref invalidation; prompt injection; stale/focus-changed target rejection; reversible field/toggle actions; stop/acknowledgement races; browser crash; compare visual backend using success, wrong-target, stale rejection, p50/p95, tokens/image cost, CPU/RAM, interruption and reconciliation.
- Official sources:
  - https://developers.openai.com/api/docs/guides/tools-computer-use
  - https://developers.openai.com/api/docs/guides/tools-computer-use-sdk-drivers
  - https://developers.openai.com/api/docs/guides/tools-computer-use-integration
  - https://playwright.dev/docs/intro
- Research-only. No API key, API call, browser session, runtime, dependency, production code, SQL schema or main-branch change.


## Playwright MCP distinction and isolation controls — 2026-12-21

- Additional official Playwright documentation review found a separate Playwright MCP server. It is not OpenAI BrowserToolset. Distinction now documented in the comparison report:
  - Playwright library = browser automation/driver.
  - OpenAI BrowserToolset = typed Responses SDK helper backed by an application-supplied driver.
  - Playwright MCP = independent MCP server exposing accessibility snapshots and browser tools.
- Playwright MCP's default persistent profile preserves login state; it also supports isolated mode and an extension mode that can connect to existing Chrome/Edge tabs. Factory PoC must not use extension mode or the user's live profile; use disposable isolated sessions.
- Playwright MCP docs explicitly state the server is not a security boundary. Its allow/block origin and secrets options protect against model mistakes, not deliberate attacks. MCP host permissions, OS/container isolation and network policy remain the security boundary.
- Playwright BrowserContext provides separate cookies and local/session storage. Network routing can enforce request rules, but service workers may bypass context routing; block service workers when routing is part of the security design and enforce network egress outside the browser too.
- Playwright locator auto-wait checks uniqueness, visibility, stability, event reception, enabled and inert state. This improves action reliability but is not authorization or postcondition proof. Avoid force actions that bypass actionability checks.
- Updated comparison report with Playwright MCP as a distinct candidate and added source links. Commit: a63af85b8b7ad64f5ba23041706fc06d3820280f.
- Updated recommendation remains: first research PoC BrowserToolset + Playwright driver, read-only and isolated. Playwright MCP may be evaluated as an alternate MCP backend, but only in isolated mode with host-level security. No code or runtime was implemented.
- Sources:
  - https://playwright.dev/docs/getting-started-mcp
  - https://playwright.dev/docs/browser-contexts
  - https://playwright.dev/docs/locators
  - https://playwright.dev/docs/actionability
  - https://playwright.dev/docs/network


## Latest Actions runner assignment confirmation — 2026-12-21 15:34 UTC

- After the Playwright / BrowserToolset research commits, current branch head `744db7c4d2c34373abd6b97ffb1bbee09d2628de` triggered push run #1137 (`50835440222`) and pull_request run #1138 (`50835447621`).
- Raw Actions Jobs REST payloads: push job `156893390085` and pull_request job `156893419453` both completed as failure with `runner_id=0`, blank `runner_name`, and `steps=[]`.
- Nearby PR attempts #1135 and #1136 on preceding commits show the same signature (jobs `156893281195` and `156893371640`).
- This confirms the no-runner condition persists across the latest documentation commits and both push / pull_request event types. It still does not identify the cause. Included compute, payment method, hard-stop budget, and other allocation controls remain unverified candidates.
- No Python compile or unittest ran; source test status remains **NOT_RUN**, not PASS and not source-code FAIL. No retry was initiated.
- Current branch at time of observation: 310 commits ahead / 0 behind main, 24 changed files. PR #63 remains Draft/Open/unmerged. The research additions do not alter main or production runtime.


## Post-checkpoint current-head Actions result — 2026-12-21 15:47 UTC

- Journal checkpoint commit `27144fc387a6cc6f451eb020189499da4645792d` triggered push run #1139 (`50838023001`) and pull_request run #1140 (`50838036095`).
- Raw Jobs API: push job `156902402098` and pull_request job `156902449874` both completed as failure with `runner_id=0`, blank `runner_name`, and `steps=[]`.
- Both event types again failed before any workflow step. Python compile and unittest remain **NOT_RUN**. This repeats the runner-not-assigned signature; root cause remains unconfirmed.
- No rerun was initiated. Do not spend further attempts until account-owner billing/budget and Actions allocation settings are checked or a run is observed with a real runner.


## Runner availability cross-branch comparison — 2026-12-21 15:48 UTC

- Current-head PR #63 push run #1141 (`50838152195`), job `156902858451`, and pull_request run #1142 (`50838164276`), job `156902903009`, both completed with `runner_id=0`, blank `runner_name`, and `steps=[]`.
- Comparator on main: successful run #440 (`49900601681`), job `153786197844`, assigned runner `1000022932` and completed 11 visible job steps successfully on 2026-12-16.
- Comparator on another private research branch: run #793 (`50812009532`), job `156812263303`, also had `runner_id=0`, blank runner name and `steps=[]` on 2026-12-21.
- This comparison rules against a problem uniquely tied to PR #63's specific branch configuration: a second research branch in the same repository shows the same failure signature. The last known successful main run was Dec 16, five days before the current no-runner attempts; no newer main run is present in the returned run history. This does **not** prove an account-wide or billing cause.
- Strongest supported diagnosis: GitHub Actions hosted-runner assignment is currently unavailable for the affected private research-branch runs; the precise cause (billing allowance/payment/budget, repository/account allocation, queue/service behavior or another control) remains **UNCONFIRMED**.
- No new run or rerun was triggered. Python py_compile and unittest remain **NOT_RUN** for current research branch.


## Updated GitHub billing model and external symptom comparison — 2026-12-21

- Rechecked the current official GitHub Actions billing documentation. The current model is monetary included compute, not a fixed monthly minute quota. Current plan table lists $12/month for GitHub Free and Free for organizations, $18 for Pro/Team, and $300 for Enterprise Cloud. Do not rely on older 2,000/3,000-minute summaries when diagnosing this account.
- Standard GitHub-hosted runner usage for private/internal repositories draws from the same included compute pool as cloud sandbox compute and memory; eligible larger runners can also draw from it on Team/Enterprise Cloud. No eligible usage type has priority. Usage is charged to the repository owner, not the workflow trigger identity.
- GitHub documents that when included compute is exhausted and no valid payment method is on file, additional usage is blocked.
- GitHub's current budget documentation explicitly says any exhausted applicable budget with "Stop usage when budget limit is reached" blocks additional metered usage. A reached product-level Actions hard-stop budget can block all GitHub-hosted runners until the billing cycle resets or the budget is increased, even when a separate SKU-level budget has unused room. Overlapping repository/account/product/SKU budgets should therefore be inspected, not just one Actions budget row.
- External symptom corroboration (community reports, not official diagnoses):
  - GitHub Community Discussion #215971, opened Dec 19, 2026, describes multiple private repositories under one personal account failing before steps with runner_id=0, empty runner name and no logs. It was still unanswered on the page retrieved.
  - Discussion #214304, opened Nov 29, 2026, reports Ubuntu and Windows private-repo jobs failing before any step with the same runner metadata; GitHub Actions bot submitted product feedback, with no confirmed technical cause in the retrieved discussion.
  - These independent reports show the symptom is not unique to this project, but do not prove a shared GitHub incident, billing restriction, or common root cause.
- Current diagnostic ranking (unconfirmed): (1) included compute exhaustion combined with no valid payment method; (2) a product/account/repository hard-stop budget or overlapping budget scope; (3) an account/repository runner allocation restriction; (4) GitHub-side provisioning/queue incident. No account billing page or settings were accessible to this investigation.
- Account-owner check remains: https://github.com/settings/billing → Budgets and alerts. Inspect included compute spend and billing cycle reset, payment method validity, all Actions product/SKU budgets, scope (account/repository), and Stop usage when budget limit is reached. Also check any shared cloud sandbox compute/memory consumption because it draws from the same compute pool.
- Official sources:
  - https://docs.github.com/en/billing/concepts/product-billing/github-actions
  - https://docs.github.com/en/billing/how-tos/set-up-budgets
  - https://github.com/orgs/community/discussions/215971
  - https://github.com/orgs/community/discussions/214304
- No account setting, payment method, workflow, runtime or test code was changed. No additional CI rerun was triggered.


## Check-run annotation and repository owner-scope diagnostic — 2026-12-21

- GitHub repository metadata confirms `sokfrut-tech/Universal-AI-Factory` is private and its owner is a personal user account (`sokfrut-tech`, owner type `User`), not an organization. Billing diagnostics should therefore be opened from the owner account's personal billing page: https://github.com/settings/billing.
- Commit `d072011200c2daeb7d752c5d9843e38426a038ca` has two failed Check Runs (push job `156902858451`, PR job `156902903009`); each reports `output.annotations_count=1` and an annotations URL. The later code/doc head `5491888e444f93a4973e6f6b2ad6730dfdbf9595` likewise has one annotation each for push job `156904870240` and PR job `156904910987`.
- The GitHub connector can read commit check-run metadata and exact `details_url`, but its approved endpoint allowlist rejects the Check Run annotations endpoint. The workflow job logs endpoint returns HTTP 404 `BlobNotFound` for these no-runner jobs. Therefore annotation text remains **NOT_READ**; do not infer its content from the count alone.
- Exact job pages for manual annotation inspection:
  - https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/50838726645/job/156904870240
  - https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/50838737958/job/156904910987
- A Dec 19 GitHub Community reply on Discussion #215971 recommends inspecting failed-run annotations first, then checking billing budgets/payment. It suggests a minimal public-repository echo workflow as a diagnostic: standard hosted runners on public repositories are free, so public success paired with private failure would strengthen (but not absolutely prove) a billing restriction hypothesis. This is community advice, not a GitHub-confirmed fix. No public repository or workflow was created because that would expose a new public artifact and was not authorized.
- Account-owner diagnostic path is confirmed as personal account scope. Inspect account-wide included compute / billing-cycle reset, payment method, Actions product budget, any applicable repository/product budget and the hard-stop option. Current GitHub docs also say any applicable exhausted hard-stop budget blocks metered usage; personal user-level budgets always enforce a hard stop.
- No account setting, payment method, existing workflow, runtime or test code was changed. No rerun or public diagnostic was initiated.


## BrowserToolset Adapter Contract v0.1 — 2026-12-21

- Added `research/SKYDIVE/BROWSERTOOLSET_ADAPTER_CONTRACT_0.1.md` (design-only).
- Defines a vendor-neutral session/observation/action/result envelope; host-owned capability profile; closed read-only baseline; later reversible-action profile; explicit excluded operations; origin/network controls; target-ref freshness and approval binding; data/resource budgets; cancellation/reconciliation lifecycle; error taxonomy; independent verification; and a future conformance test plan.
- Explicitly prohibits raw Playwright/CDP handles, arbitrary script/evaluate, implicit-focus typing, personal browser profiles, unrestricted file transfer and cookie/storage exposure in v0.1.
- Requires target re-resolution against current tab/document generation immediately before dispatch; stale, ambiguous, replaced or changed targets fail closed. Approval is bound to the exact action digest and does not freeze page state.
- Separates cancellation request, driver draining, local browser quiescence, remote effect terminality and verifier success. Unknown post-dispatch outcomes remain reconcile_required; no blind retry.
- Contract tests are DESIGNED — NOT EXECUTED. No browser runtime, OpenAI API key, browser session, external network call, dependency, production code, SQL schema, FEX schema, AIFL syntax or main-branch change.
- Commit adding the contract: `ccae8cd211e836912f7ca21afa0066c0fde7b1d1`.
- Next gate: compatibility map from this neutral contract to the exact currently documented OpenAI SDK BrowserToolset methods, then a local-only read-only prototype only if separately authorized. Do not start production integration.


## Current-head Actions result — 2026-12-21 (BrowserToolset contract)

- Current research commit: `2d936271e2afd6f412cda4b0968c6d4bbf3b8456`.
- Push workflow lookup returned no runs. Pull-request UPKB validation run #1153 (`50839264291`) completed as failure; job `156906767964` has `steps=null`, no log URL, and the step-summary endpoint returned an empty list.
- This provides no source-level test result. Classify validation as **NOT_RUN**, not test failure and not pass. It is consistent with the previously observed pre-step runner/initialization failure, but this specific compact job response does not expose a runner ID; do not claim a fresh runner_id=0 observation for this run.
- No rerun was initiated. The contract remains documentation-only; no Python/browser tests were executed.
- Branch comparison against main base `301eb46c6b4f6e6c542847eff4283723727cddcb`: 317 commits ahead / 0 behind. PR #63 remains Draft/Open/unmerged.


## BrowserToolset contract review and SDK compatibility map — 2026-12-21

- Added `research/SKYDIVE/BROWSERTOOLSET_SDK_COMPATIBILITY_MAP_0.1.md` at commit `64c5f8e2c4a11c4e90a8d04924d2c7980e8f2cf7`. It maps the language-neutral Factory contract to the currently published OpenAI Responses SDK BrowserToolset method names, state/read formats, `members` allowlist, `confirm` / `confirmReads`, `urlPolicy`, Node/Python cancellation differences, close/drain semantics, and intentionally excluded methods.
- Current official OpenAI driver docs reviewed: BrowserToolset turns application-supplied driver methods into Responses function tools; it does not install a browser, access browser profiles or own session cleanup. The application owns isolation, permissions, session and teardown. BrowserToolset is not a native browser tool type and is not Skydive.
- Exact mapping includes `state()`-derived `list_tabs`; `BrowserReadV1` with seven supported element roles; SDK ref/label/value limits; wait_for bounds; image output; and the fact the SDK does not cap total page text, element count or report size. Driver-side resource limits remain mandatory.
- Security-specific compatibility notes: SDK permits null `tab_id` for most calls and null `target` for `type`, so Factory driver must reject these to prevent ambient active-tab/focus access. `confirm` requires exactly true/True but its prior state is not a lock. Private-page reads can be gated with `confirmReads`/`confirm_reads`. Navigation requires both `urlPolicy` and `confirm`, but external egress controls remain mandatory.
- SDK methods intentionally excluded from Factory v0.1 include implicit-focus `key`, `scroll`, `hover`, `zoom`, `new_tab`, `switch_tab`, `close_tab`, all optional pointer/scoped-read methods, diagnostics, scripts and file-transfer methods. Do not opt these in without a reviewed contract extension.
- Added a static-review hardening commit `bc5a45d06ef62dd75d68547b771f2800506eea2c`: approval nonce must be atomically consumed before dispatch; DNS A/AAAA destinations must be checked at connection/egress time; navigation is potentially effectful/unknown by default; session lifecycle is distinct from per-action lifecycle; cancellation states no longer use ambiguous generic `cancelled`; DOM-only evidence cannot certify external effects. New conformance cases are **DESIGNED — NOT EXECUTED**.
- Correction to the preceding checkpoint's compact job summary: push run #1152 (`50839255105`) and pull_request run #1153 (`50839264291`) both have raw Jobs API payloads with `runner_id=0`, blank `runner_name`, and `steps=[]` (jobs `156906735323` and `156906767964`). The earlier note saying push lookup returned no runs / steps=null was incomplete; the raw job endpoint confirms these exact values.
- Push run #1154 (`50839385392`), job `156907193566`, and pull_request run #1155 (`50839397069`), job `156907232481`, on commit `ea61f6a783686abdd1c029ad4cb0b7a8a7ca3591`, also both show `runner_id=0`, blank runner name and `steps=[]`.
- Pull_request run #1156 (`50839611512`), job `156907980374`, on contract-hardening commit `bc5a45d06ef62dd75d68547b771f2800506eea2c`, repeats the same no-runner signature.
- Latest exact-head pull_request run #1157 (`50840058608`) on SDK-map commit `64c5f8e2c4a11c4e90a8d04924d2c7980e8f2cf7`, job `156909551237`, has `runner_id=0`, blank name and `steps=[]`. The current workflow push path filter does not include `research/SKYDIVE/**`, so no push event was triggered for this SKYDIVE-only commit; the PR event ran because the overall PR still includes matching UPKB/other paths. This is path-filter behavior, not a workflow test result.
- All these workflow attempts are pre-step **NOT_RUN**; no Python or browser tests were executed. New contract and compatibility map are documentation-only. No API key, browser session, runtime, network call, dependency, production code, SQL migration or main-branch change.
- Current branch at this observation: `64c5f8e2c4a11c4e90a8d04924d2c7980e8f2cf7`, 320 commits ahead / 0 behind main (`301eb46c6b4f6e6c542847eff4283723727cddcb`), 26 changed files. PR #63 remains Draft/Open/unmerged.
- Official sources:
  - https://developers.openai.com/api/docs/guides/tools-computer-use-sdk-drivers
  - https://developers.openai.com/api/docs/guides/tools-computer-use
  - https://github.com/openai/openai-python/blob/main/docs/browser.md


## BrowserToolset SDK source inspection and compatibility-map correction — 2026-12-21

- Inspected the public OpenAI Python SDK source directly, not just the prose guide:
  - `docs/browser.md` blob `e6ed115eda4167fa967fb9d384c37273cc03d8d2`
  - `src/openai/lib/browser.py` blob `6b7688938b7c5d94196f21511296ca21889955ab`
  Both are snapshots from the moving `main` branch, not a pinned PyPI release/package. The compatibility map now records these exact snapshot hashes and that limitation.
- Updated `research/SKYDIVE/BROWSERTOOLSET_SDK_COMPATIBILITY_MAP_0.1.md` in commit `1a36ef8c0b28576c1f441d5606bcd1079de55477`.
- SDK source confirms that driver method names become Responses wire names with a `browser_` prefix (`browser_read_page`, `browser_click`, etc.). `browser_list_tabs` is SDK-derived from `state()`; no driver method named `list_tabs` is required.
- SDK default member selection is broad. The default set includes navigation, click/type/key, scroll, select, hover, screenshot/zoom and tab management where a driver implements them. `additional_members` expands defaults; it is not a restrictive allowlist. Factory v0.1 must pass an explicit, minimal `members=[...]` set and must not rely on defaults or use `additional_members` as a security boundary.
- SDK's optional `BrowserObservationV1` has only version, monotonic sequence, dropped-change counter, title-truncation flag and ordered browser-change events. It does not carry Factory task/attempt/fencing IDs, policy digest, timestamps/freshness deadlines, per-document generation or action/approval digest. Those remain host/driver-envelope responsibilities.
- With observation metadata, SDK state accepts HTTP(S)/about:blank, projects HTTP(S) to canonical origins, strips credentials/path/query/fragment, truncates titles to 1,024 UTF-8 bytes and constrains tab IDs to 128 bytes; it imposes no tab-count limit. Legacy state without observation metadata preserves about:blank and projects non-HTTP schemes to scheme-only strings (e.g. data:, file:). These are serialization/privacy properties, not network access controls.
- Source code confirms disabled member calls are rejected before state reads or consent; navigation/new_tab construction requires url_policy; state-changing operations require exact-true confirmation; callbacks receive prior state, not a lock. The SDK's own tool names/method validation do not replace Factory policy and coordinator nonce consumption.
- Current-head PR workflow run #1160 (`50840675608`) on SDK-map commit `1a36ef8c0b28576c1f441d5606bcd1079de55477` completed as failure before any step. Raw job `156911710829`: `runner_id=0`, blank `runner_name`, `steps=[]`, labels [`ubuntu-latest`]. This is a confirmed runner-not-assigned result, not a code/test failure. SKYDIVE-only commit had no push event because `research/SKYDIVE/**` is outside current push paths; PR event still ran.
- Python compile, Python unit tests, BrowserToolset integration tests and browser sandbox tests remain **NOT_RUN**. This research is source-level/docs review only; the mapped SDK code was not installed or executed. No key, API request, browser session, runtime, network operation, dependency, production code, SQL schema or main-branch change.
- Current pre-journal head: `1a36ef8c0b28576c1f441d5606bcd1079de55477`, 322 commits ahead / 0 behind main (`301eb46c6b4f6e6c542847eff4283723727cddcb`), 26 changed files; PR #63 remains Draft/Open/unmerged.
- Source links:
  - https://github.com/openai/openai-python/blob/main/docs/browser.md
  - https://github.com/openai/openai-python/blob/main/src/openai/lib/browser.py


## Actions result after SDK-source journal update — 2026-12-21 16:01 UTC

- Push run #1161 (`50840799198`) and pull_request run #1162 (`50840814675`) targeted journal commit `c58fea2ca060f7f210f6392bc638748deacecb95`.
- Raw Jobs API for push job `156912125566` and pull_request job `156912177188`: both completed as failure with `runner_id=0`, blank `runner_name`, labels [`ubuntu-latest`] and `steps=[]`.
- Neither job executed checkout, setup-python, py_compile, or unittest. Validation remains **NOT_RUN**, not source-test failure or pass. This reproduces the no-hosted-runner-assigned signature on both event types.
- No rerun was initiated; no workflow changes were made. Current root cause remains **UNCONFIRMED** pending account-owner billing/budget inspection and direct annotation review.
- Current pre-journal head was `c58fea2ca060f7f210f6392bc638748deacecb95`, 323 commits ahead / 0 behind main (`301eb46c6b4f6e6c542847eff4283723727cddcb`), 26 changed files; PR #63 remains Draft/Open/unmerged.


## Current-head Actions recheck — 2026-12-21 16:01 UTC (journal commit cf37)

- Push run #1163 (`50840899309`), job `156912480541`, and pull_request run #1164 (`50840909944`), job `156912523054`, both targeted current journal commit `cf37b533675d644abf6adc1d0a2b49e03cc7e80d`.
- Both raw Jobs payloads show `runner_id=0`, blank `runner_name`, labels [`ubuntu-latest`], empty `steps=[]`, and completed within seconds.
- This is another confirmed no-runner assignment pair, not a Python test failure. No tests started and no retry was initiated.
- Before this journal append, branch comparison was 324 ahead / 0 behind main (`301eb46c6b4f6e6c542847eff4283723727cddcb`), 26 changed files; PR #63 remained Draft/Open/unmerged.


## Current-head Actions result — 2026-12-21 16:02 UTC (journal commit 319150)

- Push run #1165 (`50840982655`), job `156912778508`, and pull_request run #1166 (`50840992875`), job `156912811705`, targeted branch head `31915019075bb173bc8373087cca1658b665460a`.
- Both raw Jobs API payloads show `runner_id=0`, blank `runner_name`, labels [`ubuntu-latest`], empty `steps=[]` and completion before any workflow step.
- No checkout, Python setup, py_compile or unittest ran. Validation remains **NOT_RUN**, not source-test failure or pass.
- No rerun or workflow modification was made. Root cause remains **UNCONFIRMED**.
- At this observation, branch was 325 commits ahead / 0 behind main (`301eb46c6b4f6e6c542847eff4283723727cddcb`), 26 changed files; PR #63 remained Draft/Open/unmerged.


## SKYDIVE CI path-filter correction and current-head runner result — 2026-12-22 16:55 UTC

- Found that `.github/workflows/upkb-validation.yml` included `research/DESKTOP_OPERATOR/**` but omitted `research/SKYDIVE/**` from both `push.paths` and `pull_request.paths`. A SKYDIVE-only edit therefore would not reliably trigger this workflow.
- Corrected both path lists to include `research/SKYDIVE/**`. No job commands, permissions, dependencies, branch filters, or test behavior were changed. Workflow file blob after edit: `e83b9eb3fb59e30b9bab5f1700e005895cd36c5d`; commit `c5d949cee3d01347bf3c938967ab1eb8fa538b73`.
- The new filter caused both event types to trigger on this commit: push run #1169 (`51115826192`), job `157848025234`; pull_request run #1170 (`51115848443`), job `157848106742`.
- Raw Jobs API for both shows `runner_id=0`, blank `runner_name`, labels [`ubuntu-latest`], empty `steps=[]`, and completion before any step. This confirms the filter correction works (both events were created), but the hosted-runner allocation issue persists.
- No Python compile/unit tests or BrowserToolset tests ran. Validation is **NOT_RUN**, not test failure/pass. Root cause of runner allocation remains **UNCONFIRMED**. No rerun was initiated.
- Current pre-journal head: `c5d949cee3d01347bf3c938967ab1eb8fa538b73`; 327 commits ahead / 0 behind main (`301eb46c6b4f6e6c542847eff4283723727cddcb`), 26 changed files; PR #63 remains Draft/Open/unmerged.
- This is a workflow trigger-scope correction only; no application/runtime behavior changed.


## BrowserToolset read/state TOCTOU audit — 2026-12-22

- Added `research/SKYDIVE/BROWSERTOOLSET_READ_STATE_TOCTOU_AUDIT_0.1.md` (static source review / design addendum only).
- Confirmed that `members=[...]` is a function-tool allowlist, not a metadata-redaction boundary: normal operation outputs can still include `state()`; disabling derived `browser_list_tabs` does not suppress tab state attached to other successful operations.
- Confirmed `confirm_reads` / `confirmReads` runs before `driver.state()` and receives `phase="before_read"`, `state=None`. It is a consent gate, not an origin/data-class authorization check.
- Identified a read consistency/TOCTOU requirement: pre-read state, driver content read and post-read state are separate observations. The driver must bind content/refs to a document generation and re-check origin/generation after reading; discard mixed-generation or disallowed-origin results as stale/unknown.
- Added eight future conformance cases: borrowed-tab metadata isolation, state budgets, pre-read callback context, origin change after approval, document change during read, cross-tab refs, post-read generation mismatch and refusal non-disclosure. **DESIGNED — NOT EXECUTED**.
- No upstream SDK defect is asserted. These are host driver/coordinator obligations.
- Official current docs reviewed: https://developers.openai.com/api/docs/guides/tools-computer-use-sdk-drivers (sections on state, confirm_reads, methods, cancellation); SDK source reviewed by reference: https://github.com/openai/openai-python/blob/main/src/openai/lib/browser.py. Upstream `main` is moving; no package version was installed or pinned.
- Commit adding this audit: `aeed62aaef9c3b384a04fb8fd2ca4ad81d5dcded`.
- No browser runtime, dependency, API key, browser session, network operation, production code, SQL schema or main-branch change. Existing Python/browser tests remain NOT_RUN.


## SQLite journal write-path integrity audit — 2026-12-22

- Added research/DESKTOP_OPERATOR/DESKTOP_OPERATOR_JOURNAL_WRITE_PATH_INTEGRITY_AUDIT_0.1.md as a static review of the research-only SQLite store.
- Full-chain verification runs at store initialization and can compare an optional external head anchor. Per-write _assert_current_head_tx is shallower: materialized-state digest, event count/sequence and tail/head equality; it does not re-hash every historical row.
- Conditional integrity-detection gap: a principal with direct DB-file/schema write access could bypass immutability triggers and alter a non-tail historical event after initialization; a subsequent normal append may pass the shallow preflight, while later full verification detects the broken chain. This is not a normal API bypass or a demonstrated remote vulnerability. The trust boundary is the local DB file/schema.
- External head anchor is optional, not automatically provisioned. Without an out-of-band anchor, a principal able to rewrite the entire database can rewrite its local head consistently; the existing journal design document already states this limitation.
- Six adversarial conformance cases were designed, not executed. No runtime tests, source code, schema, dependencies, production behavior, or main branch changed.
- Current PR head before this journal addition: 413a65caa47351de9f9236c4bde9c79e405453d6; base main remains 301eb46c6b4f6e6c542847eff4283723727cddcb.



## BrowserToolset read/cancellation conformance corpus — 2026-12-22

- Added `research/SKYDIVE/BROWSERTOOLSET_READ_CANCEL_CONFORMANCE_CORPUS_0.1.json` in commit `b90a24883c31be796c1bff6f5096c8e598a415e9`; blob SHA `611cd1ca3db08fe5a92e8dc3e8b9ad0651984a12`.
- The machine-readable corpus contains 20 deterministic design cases: READ-001–READ-008 for state privacy, consent context, origin/document-generation TOCTOU and ref scope; CANCEL-001–CANCEL-012 for pre-dispatch cancellation, in-flight mutation, post-effect cancellation race, acknowledgement loss, draining, crash recovery, independent verification, pending external effects and stale-worker fencing.
- Every case defines setup, stimulus, expected classification/state, forbidden outcomes, and independent evidence required. Corpus-level oracle policy explicitly prohibits treating SDK cancellation as proof of no effect, DOM-only evidence as external-effect proof, or a hidden list-tabs tool as state-metadata redaction.
- All 20 cases are **DESIGNED — NOT EXECUTED**. The JSON file was fetched back from the branch and its content length was 16,460 characters; this is a file-presence/readback check, not schema validation or test execution.
- Current PR base comparison at corpus commit: `301eb46c6b4f6e6c542847eff4283723727cddcb` → `b90a24883c31be796c1bff6f5096c8e598a415e9`: 334 commits ahead / 0 behind, 29 changed files. This is branch comparison metadata, not a claim that all 334 commits belong exclusively to this research.
- The immediately preceding cancellation-audit Actions runs #1175 (push) and #1176 (pull_request) completed as failure with job `steps=null` and no log URL; no workflow step/test result is available. The corpus commit's own push/pull_request run lookup returned no runs at the time checked. Do not claim tests passed or failed; validation remains **NOT_RUN**.
- No browser was launched, no API key or external service was used, and no production code, runtime dependency, SQL schema, main branch or unrelated PR was changed.


## Current-head Actions recheck — 2026-12-22 (corpus + journal)

- Rechecked the actual current PR head `e000ebaabd76c946e3aa2383f98882cbf52c0e81`.
- Push run #1185 (`51120185978`), job `157863451721`, and pull_request run #1186 (`51120202265`), job `157863509391`, both completed with conclusion `failure`; the job endpoint returned `steps=null` and no log URL for both.
- No workflow step execution is evidenced. Classify both as **NOT_RUN / pre-step runner or job initialization failure**, not a source test failure and not a pass. Exact runner allocation root cause remains unconfirmed from these compact job records.
- The corpus JSON was independently parsed after branch readback: 20 cases, 8 READ + 12 CANCEL, 20 unique IDs, no missing required fields, all marked `DESIGNED_NOT_EXECUTED`. This validates JSON syntax and basic corpus structure only; it does not execute a driver or prove expected outcomes.
- PR #63 remains Open / Draft / unmerged; latest observed head `e000ebaabd76c946e3aa2383f98882cbf52c0e81`, base main `301eb46c6b4f6e6c542847eff4283723727cddcb`. No rerun or merge was initiated.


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


## Actions recheck after harness refinement — 2026-12-22

- On branch HEAD `271ed36639cff7811cd46c4a703e6f7159d1d3c1`, push run #1230 (`51123071447`) and pull_request run #1231 (`51123081524`) both completed with failure before any step; jobs `157873569856` / `157873604641` returned `steps=null` and no log URL.
- The CI workflow contains both compile and unittest discovery steps for the canonical BrowserToolset synthetic harness, but neither was reached. CI remains **NOT_RUN**; this is not a source-test failure or pass.
- Local verification in Python 3.13.5 re-executed all 20 scenario paths from the current model logic and checked targeted assertions for origin-before-read, cross-tab/stale refs, post-read generation mismatch, no-dispatch cancellation, DOM-only rejection and stale fencing: **20/20 scenario classifications passed**. This was not a fresh execution of the committed unittest module. The prior 21-test unittest/py_compile PASS remains tied to the earlier HEAD recorded above.
- Current PR #63 remains Open / Draft / Unmerged. No retry of Actions, merge, SDK execution, browser launch or external operation was performed.


## Latest Actions allocation check — 2026-12-22

- On prior branch HEAD `4af4dd597945a911459a68ee05eaee8437a3e7f3`, push #1235 (`51123221290`), job `157874100213`, and pull_request #1236 (`51123232227`), job `157874139145`, both completed with failure and `steps=null`; neither returned a job log URL. No compile or unittest step executed.
- Classification remains **CI NOT_RUN / pre-step job initialization or runner allocation failure**. It is not a source-test failure or pass; exact root cause is not established by these job records.
- Re-read the canonical corpus at this HEAD: 20 cases, 8 READ + 12 CANCEL, 20 unique IDs. The committed test module imports expected classifications and design status from this JSON file. The workflow contains both compile and unittest steps for the canonical model/test pair.
- The current model's 20 scenario paths passed the local Python 3.13.5 scenario-level check described above. Exact committed unittest discovery and CI compile remain pending.
- No Actions rerun, SDK/browser integration, external network action, merge or production change.


## Pinned SDK adapter-test plan — 2026-12-22

- Added `research/SKYDIVE/BROWSERTOOLSET_PINNED_SDK_ADAPTER_TEST_PLAN_0.1.md` and indexed it in UPKB Research and Document indexes.
- Exact SDK target: `openai==3.74.1`, tag commit `e50441c3e4c1fdd8803d23fc84d7c8dbdf49ee25`. Pinned source and upstream test blobs are recorded in the existing SDK audit.
- **Playwright pin discrepancy found:** v3.74.1 package metadata pins `playwright==1.65.3` in both `provider-browser` and `browser-demo` extras, while the pinned `docs/browser.md` quickstart still says `1.64.1`. The package-aligned test target is therefore `1.65.3`; the docs/example mismatch is recorded, not silently ignored.
- Proposed next test uses `AsyncBrowserToolset.execute()` directly with a locally constructed `ResponseFunctionToolCall`, synthetic page and loopback-only browser sandbox. No Responses API call or API key is required for this helper-level test.
- Plan includes read-only, post-approval origin mutation, document-generation, cross-tab-ref, post-handler local mutation cancellation, and cleanup tests. Upstream cancellation regression test is source-inspected only; it tests screenshot on sync/async paths, not a mutating click/type.
- No package was installed, no browser launched, no API key or external network used, and no Factory dependency/runtime/production change made.
- Current branch at start of this journal update: `40f8d24c59a216c80117e4cddcb119f5d0dfe148`; PR #63 remains Open / Draft / Unmerged. Exact SDK/browser adapter tests remain **NOT_RUN**.


## Current pinned-SDK plan CI check — 2026-12-22

- On prior branch HEAD `ffe5bc10b12c4b889f30efa9a67488a9d9fe93ba`, push #1254 (`51123963167`), job `157876676618`, and pull_request #1255 (`51123975746`), job `157876721640`, both completed with failure and `steps=null`; neither returned a job log URL.
- The configured workflow compile and unittest steps were not reached. CI classification is **NOT_RUN**, not source-test failure or pass.
- Re-read the pinned SDK adapter-test plan and both UPKB indexes; the plan is present and indexed. Package metadata pins Playwright 1.65.3; pinned quickstart doc says 1.64.1. The plan selects 1.65.3 and records the mismatch.
- No package installation, browser launch, API key, external network call, Actions rerun, merge or production change.


## Playwright sandbox contract review — 2026-12-22

- Added official Playwright sandbox guidance to the pinned SDK adapter test plan. For the package-aligned Playwright 1.65.3 target: use a fresh non-persistent BrowserContext, no storage_state/profile, service_workers=block, explicit context close before browser close, and downloads disabled.
- Use about:blank + page.set_content() for the first local fixture; avoid external navigation/resources. If routing is later used, context-level routing is preferable; Playwright documents that service-worker-handled requests bypass route interception and page.route() does not catch the first popup request.
- Redirects and other browser network behavior mean Playwright routing and SDK URL callbacks are not authoritative egress controls. OS/container-level egress deny is mandatory; loopback-only allow if a local HTTP server is needed. Keep Chromium sandbox enabled; do not use --no-sandbox.
- Official Playwright docs were inspected; no browser, package or OS network policy was launched/installed. Sandbox isolation is designed, not verified.
- Package pin discrepancy remains: SDK v3.74.1 extras specify playwright==1.65.3; its docs/browser.md quickstart says 1.64.1. Test plan uses 1.65.3.
- Current branch at start of this update: 43c062df4052ed66e90040593ee62c25342f674e; PR #63 remains Open / Draft / Unmerged. Adapter runtime tests remain NOT_RUN.


## Current pinned adapter plan Actions result — 2026-12-22

- Push run #1262 (`51124284772`) on HEAD `55fd364652cef33ff270995040a3b30b8a8b7733`, job `157877799976`, completed with failure; the Jobs API returned `steps=null` and no log URL. No compile or unittest step ran.
- This remains **NOT_RUN / pre-step job initialization**, not a source-test failure or pass. No pull_request run was returned for this head at the time checked.
- The pinned SDK/Playwright plan and UPKB index entries were read back successfully. No dependency installation, browser launch or external network operation occurred.
