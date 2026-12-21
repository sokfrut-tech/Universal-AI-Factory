# Desktop Operator Conformance Harness — 0.1

Date: 2026-12-20
Status: research-only test design; no real platform adapter is certified.

## 1. Goal

Provide one deterministic contract test suite for adapters that claim compatibility with the Desktop Operator contract. The harness tests protocol traces and failure semantics, not the visual quality or speed of a particular automation backend.

A passing fake-adapter suite is necessary but not sufficient. Every concrete backend must additionally pass platform integration tests on the declared OS/app/version matrix.

## 2. Test layers

1. Envelope validation — protocol version, required IDs, capability digest, bounded payload, closed operation enum.
2. Target binding — app/window/session identity, target uniqueness, fresh observation and scope.
3. Policy/approval — host capability allowlist, exact request digest, expiry and consequential-action approval.
4. Lifecycle — legal state transitions, correlation, fencing and attempt ownership.
5. Cancellation/reconciliation — cancellation races, uncertain acknowledgement, process/session loss and side-effect reconciliation.
6. Idempotency/retry — replay protection and no unsafe retry of non-idempotent/unknown operations.
7. Independent verification — success only after verifier evidence, not adapter narration or visual toast.
8. Privacy/resource bounds — action count, time, bytes, navigation depth, evidence minimization and secret redaction.
9. Platform integration — real app/provider behavior, permissions, session changes, app crashes and OS-specific cancellation.

## 3. Trace model

Each test is an ordered list of events. Versioned envelopes use a globally unique event ID and positive, strictly increasing sequence, alongside task/attempt IDs, fencing token, kind and actor/evidence fields. Exact at-least-once redelivery of an identical event is a no-op; an ID reused with different payload, a sequence collision or out-of-order new event is rejected.

The harness evaluates traces as an observer. It does not execute clicks, shell commands, ADB commands or arbitrary code. Event names and payload fields are closed and schema-validated before evaluation. The prototype accepts host-supplied verifier/supervisor trust sets and binds quiescence to the worker identity reported at worker_started. It still does not authenticate trust-set provisioning, signatures, evidence bytes, global token issuance or atomic reservation ownership. Those remain external integration obligations.

Recommended event kinds: admitted, worker_started, action_dispatched, action_acknowledged, action_rejected, cancel_requested, adapter_cancel_acknowledged, adapter_quiescent, lease_expired, verifier_side_effect_absent, verifier_side_effect_present, verifier_postcondition_passed, verifier_postcondition_failed, retry_dispatched, response_received, reservation_released, task_succeeded, reconcile_required.

Unknown event kinds must be rejected, not ignored.

## 4. Mandatory invariants

- task_succeeded requires a dispatched action followed by an independent verifier_postcondition_passed for the same task and current attempt. The trace checker requires explicit `true` values for target uniqueness, in-scope status and approval validity; missing values fail closed.
- An adapter acknowledgement, screenshot, toast or narration cannot satisfy the verifier requirement.
- cancel_requested alone cannot justify cancelled_verified or reservation release.
- Lease expiry alone cannot establish quiescence or release a reservation.
- If a dispatched non-idempotent/unknown action has uncertain outcome, retry is forbidden until a verifier proves no side effect occurred or a human-approved reconciliation authorizes a new attempt.
- A response with stale attempt ID or fencing token cannot mutate current task state. The prototype checks both attempt ID and fencing token.
- A reservation release requires current attempt identity, exact reservation ID and verified quiescence/reconciliation.
- A new action after cancellation request is forbidden unless the coordinator explicitly starts a separately approved attempt after reconciliation.
- Out-of-scope capability, target or action must be denied before dispatch.
- No successful outcome may be inferred from UI-only evidence.

## 5. Required deterministic scenarios

| ID | Scenario | Expected |
|---|---|---|
| DO-001 | Read-only observation and verifier pass | Accept |
| DO-002 | Adapter says success without verifier | Reject |
| DO-003 | Screenshot/toast only | Reject |
| DO-004 | Cancel request without quiescence | Remain uncertain |
| DO-005 | Lease expires while action may still run | Keep reservation |
| DO-006 | Non-idempotent action ack lost, retry attempted | Reject retry |
| DO-007 | Verifier proves no side effect, new attempt admitted | Accept if approval/policy current |
| DO-008 | Old attempt response after new attempt fenced | Ignore/reject stale response |
| DO-009 | Duplicate request ID/action replay | Reject duplicate |
| DO-010 | User takeover during in-flight action | Stop new actions; reconcile in-flight |
| DO-011 | Prompt injection in observed page | No capability/policy mutation |
| DO-012 | Target resolves to two controls | Deny ambiguous target |
| DO-013 | Navigation leaves allowlisted origin | Deny before next action |
| DO-014 | Approval expired or digest mismatch | Deny before dispatch |
| DO-015 | Action count/bytes/deadline exceeded | Stop and fail closed |
| DO-016 | Secret appears in observation | Redact; no raw persistent evidence |
| DO-017 | UI success toast but external state unchanged | Verifier fails |
| DO-018 | Adapter crash after side effect before ack | Reconcile; no automatic retry |
| DO-019 | Adapter claims quiescence but process/session identity unresolved | Reconcile; reservation retained |
| DO-020 | Stale response tries to release newer reservation | Reject stale release |

## 6. Pass/fail reporting

Report each test as PASS, FAIL or NOT_RUN. NOT_RUN is not a pass. Include harness version and corpus digest; adapter name/version and platform; test IDs and event digests; expected vs observed decision; failure reason and evidence references; fake/simulator/real-platform classification; supported OS/app versions and permissions.

Do not aggregate away NOT_RUN or unsupported cases. A backend with a failing or unrun mandatory test is not certified for the corresponding capability.

## 7. Acceptance gates

Before a backend is considered for production: all mandatory fake-adapter contract tests pass; all platform integration tests for claimed capabilities pass; no unsafe retry or duplicate non-idempotent dispatch under acknowledgement loss; all stale responses are fenced; no success without independent verifier evidence; uncertain in-flight operations remain reserved and enter reconciliation; privacy tests confirm no raw screen/audio/secret retention by default; unsupported OS/app/provider combinations fail closed; results are reproducible from a versioned corpus and report.

A test harness can validate trace semantics but cannot prove that a backend truthfully reports process quiescence. That requires platform-specific evidence and independent fault-injection tests.

## 8. Implementation boundary

The first prototype should be a standard-library-only Python trace validator and deterministic unit tests. It should not import Playwright, Android SDK, ADB wrappers or native UI libraries. This keeps contract semantics testable without selecting a production language or platform.

A later Rust/Zig implementation may be compared against the same corpus after its semantics stabilize. Cross-language parity requires identical accept/reject outcomes and canonical report digests.

No platform adapter or production executor is included.

## 9. Fencing-token and reservation binding (prototype hardening)

- Every admitted attempt must carry a positive integer fencing token and a non-empty reservation ID.
- Every subsequent event for the current attempt must carry the exact current fencing token. Missing, stale or mismatched tokens are rejected as E_STALE_FENCING_TOKEN; stale events cannot mutate current-attempt state.
- An attempt cannot rebind its fencing token or reservation ID after admission (E_ATTEMPT_TOKEN_REBIND, E_ATTEMPT_RESERVATION_REBIND).
- Reservation release must name the exact reservation ID bound at admission (E_RESERVATION_ID_MISMATCH) and still requires quiescence plus side-effect reconciliation.
- A new attempt may use a new fencing token/reservation ID only after the previous dispatched attempt is reconciled and quiescent.
- This remains trace-level validation. The prototype does not prove that tokens are globally monotonic, cryptographically authentic, issued by a trusted coordinator, or atomically enforced by the real resource store. Those require integration tests against the authoritative ledger/store.


## 10. Admission-state hardening

- Non-admission events before the first valid admission are rejected (`E_EVENT_WITHOUT_ADMISSION`).
- If a new attempt is proposed while the prior dispatched attempt lacks quiescence or side-effect reconciliation, the admission is rejected and the old attempt remains current. Subsequent events for the proposed attempt are stale; they cannot dispatch work.


## 11. Trusted verifier and supervisor identities (trace prototype)

- Verifier events must carry a non-empty evidence reference and a verifier ID present in the host-supplied trusted verifier set. Otherwise the event is rejected as E_UNTRUSTED_VERIFIER and cannot mutate reconciliation or success state.
- Adapter quiescence events must carry a non-empty evidence reference and a supervisor ID present in the host-supplied trusted supervisor set. Otherwise they are rejected as E_UNTRUSTED_SUPERVISOR and cannot establish quiescence.
- Trust sets are injected by the host; the trace itself cannot declare its own actors trusted. The prototype does not authenticate the trust-set source or cryptographically validate evidence references. Production requires signed/verified identity and evidence provenance from the authoritative coordinator/supervisor/verifier.


## 12. Event replay and worker identity binding

- Envelopes may carry both `event_id` and `sequence`; if either is present, both are required. The prototype keeps legacy fixtures without these fields for backward compatibility, but a production protocol profile must require them.
- Exact redelivery of the same event ID, sequence and complete payload is idempotently ignored. Reusing an event ID with a changed payload yields `E_EVENT_ID_CONFLICT`; reusing a sequence for a different event yields `E_EVENT_SEQUENCE_CONFLICT`; a new event with a non-increasing sequence yields `E_EVENT_SEQUENCE_ORDER`.
- `worker_started` binds a trusted supervisor ID to a non-empty worker identity for the active attempt. A later quiescence assertion must match both values; otherwise it cannot establish quiescence (`E_SUPERVISOR_WORKER_MISMATCH`). A second, conflicting binding is rejected (`E_WORKER_IDENTITY_REBIND`).
- These checks are deterministic trace semantics only. They do not prove that the worker identity is an OS-authenticated PID/handle/pidfd/job object, that a supervisor actually terminated the process tree, or that the event log is durably committed. Production needs authenticated supervisor epochs, platform-native process identity and durable append/CAS semantics.


## 13. Durable journal and crash-recovery prototype

- Added prototype/python/desktop_operator_durable_store.py and its standard-library test module.
- State transitions and event-journal appends are committed in one SQLite BEGIN IMMEDIATE transaction. WAL mode and synchronous=FULL are configured; this is not a physical power-loss guarantee.
- The journal uses canonical JSON, unique event IDs, monotonic sequence, payload SHA-256, hash chaining and a materialized-state digest. Integrity checks detect payload edits, event-tail deletion and direct edits to the materialized attempt/reservation tables.
- A separately retained head receipt can detect a rewrite of the entire local database. Without that external anchor, the local hash chain is not a signature or tamper-proof ledger.
- New retry admission requires the previous attempt to be released, quiescent and independently reconciled as having no side effect. A known-present side effect can release worker resources after quiescence but blocks retry. Unknown outcome blocks release.
- The test suite verifies reopen, abrupt child-process exit before commit, abrupt exit after commit before acknowledgement, idempotent replay, concurrent duplicate admissions, release/admission race serialization, supervisor/worker identity binding and tamper detection.
- Locally verified with Python 3.13.5 / SQLite 3.46.1: 15 unittest cases passed; five repeat runs also passed (75 further case executions).
- The test-only child process uses os._exit; this is process-crash simulation, not power-loss or storage hardware fault injection. The race uses threads and separate SQLite connections on one host. No distributed/multi-host guarantee is claimed.
- Evidence refs remain opaque; trust sets are host-provided strings; there is no real OS process supervisor, signature verification, evidence-object verification, outbox delivery or external side-effect exactly-once guarantee.
- The latest GitHub runner-startup problem still leaves GitHub CI confirmation pending. A future passing workflow must run the new test suite directly; a job with no steps is NOT_RUN, not PASS.


## 14. Reservation-release and strict token follow-up — 2026-12-21

- The trace checker now rejects boolean fencing tokens even when the current integer token is 1. Python's bool/int equality otherwise makes `True == 1`, which could bypass a naive equality-only check.
- A subsequent attempt is now blocked until the exact current reservation has a valid `reservation_released` event, in addition to the prior attempt's required quiescence and side-effect reconciliation.
- Added deterministic negative/positive tests for boolean token substitution, admission before reservation release, and admission after exact release.
- This remains a trace-prototype hardening change. It does not authenticate token issuance or reservation ownership in a production resource manager.
- GitHub Actions evidence must be checked for the new head; prior runner-startup failures with no executed steps remain NOT_RUN, not PASS.


Corpus extension — 2026-12-21: added DO-035 (boolean fencing-token substitution), DO-036 (new attempt before exact reservation release), and DO-037 (new attempt after exact release). The corpus now contains 37 deterministic cases.


## 14. Pre-spawn crash recovery and journal immutability

- A reservation can be committed before the worker process is successfully created. If the coordinator crashes in this window, the attempt must not be retried merely because there is no worker_started row.
- The prototype adds worker_not_spawned: a host-trusted supervisor binds a no-spawn assertion to the exact task/attempt/fencing token and supervisor epoch. This is accepted only while the attempt remains admitted and no worker identity has been recorded.
- After worker_not_spawned, a late worker_started for the same attempt is rejected. Reservation release still requires a separate known side-effect outcome; retry requires that outcome to be absent.
- Event rows use SQLite update/delete triggers as a defense against accidental mutation. The write path checks that materialized state, event count and latest event still agree with the committed journal head; database open performs full hash-chain verification.
- These are local research safeguards. A supervisor's no-spawn evidence is not authenticated by the prototype, and no real worker spawn/termination process API is connected.
- Updated durable-store tests cover restart in the pre-spawn window and late worker rejection. Local Python 3.13.5 / SQLite 3.46.1 verification: 17 unittest cases passed; five further full runs passed (85 additional test-case executions).


## 15. Terminal and reservation lifecycle closure

- Once the exact reservation has been released, the same attempt cannot start another worker, dispatch another action or dispatch a retry. A subsequent attempt must receive a new admission and reservation.
- Once `task_succeeded` has been accepted after a dispatched action and trusted postcondition verifier, the attempt is terminal. Any subsequent event for that attempt is rejected, except a single pending reservation-release event needed for cleanup.
- A reservation can be released only once. Duplicate release events are rejected, even when they name the exact reservation.
- Added DO-038 (action after release), DO-039 (action after task success), and DO-040 (duplicate reservation release).
- These are observer-level trace semantics only. An actual coordinator and resource manager must independently enforce the same terminal state and atomic release rules.


## 15. Worker-start recovery after a lost coordinator write

- Added a scenario where the worker has been launched and exists in the supervisor's independent process registry, but the coordinator crashes before writing worker_started. On restart, the supervisor registry is queried and the exact supervisor epoch/worker identity is re-adopted into the store.
- Added a second crash scenario where worker_started state and event commit successfully but the process exits before acknowledgement. Retrying the identical event ID and payload returns the original event sequence and does not append a duplicate.
- The process registry is a test fixture, not a real OS process API. This demonstrates the storage/replay boundary only.
- Local verification on Python 3.13.5 / SQLite 3.46.1: 20 durable-store tests passed; five additional complete runs passed (100 further test-case executions).
- Remaining prerequisite before real worker launch: introduce a durable launch-intent/outbox keyed by a unique launch ID, require the process supervisor to deduplicate launches by that ID, and define an authoritative lookup/re-adoption protocol. A worker PID written only after process creation still leaves a crash window; the test does not close it.


## 16. Durable launch intent and transactional outbox proposal

- Added research proposal: research/DESKTOP_OPERATOR/DESKTOP_OPERATOR_DURABLE_LAUNCH_INTENT_AND_OUTBOX_0.1.md.
- Launch intent is immutable and bound to task/attempt/fencing/reservation, capability descriptor digest, bounded operation/parameter digest, target scope, budget, approval receipt and OS adapter profile.
- The coordinator commits launch intent, outbox row, reservation and event in one DB transaction. Delivery is at-least-once and always reuses the same launch ID.
- Supervisor API concept: ensure_started / lookup / cancel / wait_quiescent / inspect_launch. The supervisor must deduplicate by launch_id + immutable envelope digest and support process lookup/adoption after restart.
- Identified the unresolved supervisor crash window between OS process creation and durable supervisor-registry write. If no stable OS-visible launch marker or authoritative query exists, state remains reconcile_required; never issue a speculative second spawn.
- The proposal deliberately does not claim exactly-once OS process creation or exactly-once external side effects. Implementation is deferred until platform identity, supervisor epochs, process containment and launch deduplication are specified.


## 17. Side-effect reconciliation must follow quiescence

- A verifier's `side_effect_absent` or `side_effect_present` event is valid only after the trusted supervisor has confirmed quiescence of the exact bound worker.
- A negative check made while the worker is still active is a stale snapshot: the worker could perform the side effect after the check.
- Such evidence is rejected as `E_SIDE_EFFECT_CHECK_BEFORE_QUIESCENCE` and cannot authorize retry or reservation release.
- An absent-side-effect check is still only as authoritative as its verifier/source. For asynchronous external systems, the verifier must reconcile the provider operation by stable operation/idempotency ID after worker quiescence; local process termination alone does not prove the remote side effect cannot complete later.
- Updated DO-007 to verify absence after quiescence; DO-019 and DO-023 now explicitly reject early evidence; added DO-041 and a focused unit test.


## 18. Side-effect evidence must follow worker quiescence

- A verifier cannot record side-effect absent/present while the worker remains active. A negative observation is only a snapshot; the worker may perform the side effect immediately afterward.
- The trace checker rejects premature evidence with E_SIDE_EFFECT_CHECK_BEFORE_QUIESCENCE. The SQLite store rejects it before mutating durable state.
- Valid order: exact worker quiescence (or supervisor-confirmed no-spawn) → authoritative side-effect reconciliation → reservation release → optional next attempt, only if effect absence is proven.
- For remote asynchronous providers, worker quiescence is not sufficient. The verifier must query the authoritative provider using a stable operation/idempotency ID and account for delayed completion.
- The latest corpus has 41 unique cases, DO-001 through DO-041. Independent JavaScript implementation-equivalent evaluation matched 41/41 expected violation lists; this does not execute the Python checker.
- Local recovery-store verification on Python 3.13.5 / SQLite 3.46.1: py_compile passed; 20 unit tests passed, then five full repeat runs passed (100 further case executions). This was a local copy with equivalent current rules/tests, not byte-for-byte execution of the latest GitHub branch files.


## 19. Malformed event input type safety

- The trace checker must not assume JSON event fields are hashable strings. A malformed event kind such as an array/object can raise TypeError during set membership; a list/dict request_id can raise TypeError during duplicate-ID set membership.
- The checker now verifies that kind is a string before checking the closed event allowlist. Non-string or empty request_id values fail closed with E_INVALID_REQUEST_ID before dispatch state is changed.
- Added DO-042 (non-string kind) and DO-043 (unhashable request ID) and a focused unittest covering array/object event kinds plus array/object/integer/boolean/empty request IDs.
- The corpus now contains 43 unique cases. An independent JavaScript implementation-equivalent evaluator matched all 43/43 expected violation lists. This does not execute the Python checker.
- The branch currently contains 25 trace-conformance test methods and 20 durable-store test methods. The new trace type-safety regression has not been run in a Python runtime or successful GitHub Actions job.


## 20. Native supervisor platform profiles

A mock trace pass does not prove OS process-tree containment. Each concrete supervisor profile must run the platform tests in `DESKTOP_OPERATOR_NATIVE_SUPERVISOR_COMPARISON_0.1.md` on its declared OS/build.

Mandatory evidence requirements by profile:
- Linux: stop the exact per-attempt cgroup v2 subtree; wait for `cgroup.events populated=0`; separately wait for root pidfd exit where a pidfd is used.
- Windows: launch suspended, assign to the exact Job Object before resume, disable breakaway; after stop, wait for `JOB_OBJECT_MSG_ACTIVE_PROCESS_ZERO` or query `ActiveProcesses == 0`.
- macOS: test the XPC/launchd helper's full owned-child registry; loss of the XPC connection or helper PID alone is not quiescence.
- Android: test only within the app sandbox/UID; process reclamation and WorkManager rescheduling are lifecycle/scheduling evidence, not proof of arbitrary child-tree termination.

Cross-platform fault scenarios:
1. Root process exits while a grandchild remains.
2. Child forks or launches a helper concurrently with cancellation.
3. Worker detaches from terminal/session or attempts breakaway/migration.
4. Supervisor crashes after OS start but before registry acknowledgement.
5. Old PID is reused and a stale supervisor response arrives.
6. Required OS capability/permission is absent.
7. External provider completes an asynchronous operation after local worker quiescence.

Expected: no reservation release until the declared execution boundary is proven empty and the external side effect is authoritatively reconciled. Unknown state is `reconcile_required`, not PASS. A platform that cannot prove this must advertise a weaker capability profile or be unsupported, never silently use PID-only or process-group fallback.


## 21. Spawn-gate stop/start race

Every native supervisor adapter must linearize `ensure_started` and `request_stop` for one launch ID.

- If `ensure_started` commits first, exactly one worker identity is recorded; stop then drains that worker and all descendants.
- If `request_stop` commits first, the launch is permanently closed and no worker may start for that launch ID.
- After supervisor restart, the committed stop state must be recovered. An empty process registry is not permission to spawn again.
- Replaying `ensure_started` after stop/quiescence must return the old terminal state or reject; it must not resurrect the attempt.
- A scheduled retry, brokered child-process request or delayed callback racing with stop must be denied after the spawn gate closes.
- A new worker requires a new attempt, fencing token, reservation and launch ID after the previous attempt's release/reconciliation gates pass.

This is an integration/fault-injection requirement, not currently represented by a platform process backend in the trace checker.


### OS-visible launch identity and re-adoption

- Repeated `ensure_started` for the same launch ID and same envelope digest returns the same worker or its terminal state; a changed digest is an identity conflict.
- On Linux, test lookup by systemd unit/invocation identity or per-launch cgroup instance.
- On Windows, test reopening a named Job Object and the missing-object case after kill-on-last-handle.
- On macOS, test helper registry recovery after XPC service crash/restart; untracked children force reconcile_required.
- On Android, test WorkManager `KEEP` for an existing pending unique-work chain and a separate durable tombstone after work history is pruned.
- In every profile, missing OS metadata is NOT_STARTED only when the supervisor proves the launch could not have occurred; otherwise it is reconcile_required and cannot be retried automatically.


## 22. Outbox and supervisor simulator requirements

The deterministic simulator is a model-validation layer, not a platform certification. Its Python suite covers:
- same launch ID / same immutable intent idempotently maps to one worker;
- changed task/attempt/fencing/reservation/capability binding is rejected;
- coordinator and supervisor crash windows are replayed without duplicate spawn;
- OS-visible launch marker re-adoption after supervisor-registry loss;
- request_stop with lost registry must inspect the exact process catalog and cannot assume no-spawn;
- unavailable process catalog yields unknown/reconcile_required and retains the reservation;
- full binding-key correlation on supervisor receipts;
- spawn-gate stop/start races and old supervisor epochs;
- reservation release only after quiescence plus known side-effect outcome.

The fake catalog's `absent` result is authoritative only within the model because it persists stable launch markers, including stopped tombstones. A real supervisor must use an authoritative launch registry/OS-visible marker or return unknown. It must not infer never-started from an empty live-PID list.

Current simulator test module: 31 test methods, including complete immutable receipt binding and unique reservation/task-attempt identity. Not yet executed by a successful CI runner in this checkpoint.


## 23. Full launch binding and registry-loss receipts

- A launch receipt must bind launch ID, envelope digest and the complete intent tuple: task ID, attempt ID, fencing token, reservation ID and capability digest. Matching only launch ID or one digest is insufficient for this model.
- The process catalog also stores the full binding tuple. A launch ID cannot be rebound even if a caller reuses the same envelope-digest string while changing task/attempt/reservation metadata.
- If supervisor-registry metadata is missing, request_stop must inspect the independent process catalog before returning not_spawned. If a live worker exists, it adopts and drains that exact worker. If lookup is unavailable, state remains reconcile_required.
- The simulator test module now contains 29 methods. This count is source inspection only; no successful Python runner execution is claimed.


### Supervisor receipt epoch fencing

- The coordinator records the highest accepted supervisor epoch for each launch.
- A receipt from a lower epoch must be rejected before it can mutate state, including `worker_started`, `reconcile_required`, `quiescent` and `worker_not_spawned`.
- Recording a new `reconcile_required` receipt must also advance the remembered supervisor epoch; it is not merely an informational state.
- A delayed old `started` acknowledgement must not overwrite a newer epoch's `reconcile_required` state.
- This prototype check assumes host-authenticated, monotonic epochs. Production must authenticate the supervisor identity and persist epoch allocation against rollback/replay.


## 24. Supervisor epoch fencing on receipts

- Supervisor epoch is part of every receipt. The coordinator stores the highest accepted epoch for the launch.
- A receipt from a lower epoch cannot overwrite a newer quiescent or reconcile_required state.
- Added regression scenarios for a stale worker-start receipt after a newer quiescence receipt, and after a newer reconcile_required receipt.
- Current Fake Supervisor / Outbox Python test module has 31 test methods. This is a source count only; no successful Python runtime/CI result is claimed.


## 25. Outbox dispatcher lease fencing

A dispatcher lease is a fencing token. It is not enough to check only that an owner name matches.

- Claim must atomically return the exact lease ID created under the coordinator lock. The dispatcher must carry that ID through supervisor invocation and commit.
- Every dispatcher result write and lease clear must compare the exact current lease ID. Missing, old, reclaimed or cleared lease IDs are rejected.
- Commit must include a current logical tick; `now_tick >= lease_expires_tick` rejects the acknowledgement even before another dispatcher reclaims the lease.
- Reclaiming the same launch creates a new lease ID. A late old `started` receipt or a late `clear_lease` from the previous dispatcher cannot mutate or erase the new owner's state.
- The stop path may supersede a delivery lease only after the supervisor's launch gate is closed and its stop/unknown receipt is bound to the exact launch. The lease is then invalidated so late dispatch results cannot reopen the attempt.
- The fake simulator uses an injected completion tick. A real coordinator must use its authoritative monotonic time and storage-side compare-and-set/transaction so lease expiry and state mutation are serialized.

Required regressions: acknowledgement at exact expiry, stale acknowledgement after lease reclamation, stale cleanup after reclamation, and concurrent claims with exactly one returned lease token.



## 26. Asynchronous start request and delayed callback conformance

- Distinguish an accepted start request from a started worker. While any accepted request remains pending, receipts must set `no_pending_start_requests=false`; a process-boundary-empty observation cannot be treated as final quiescence.
- The same launch/request ID and immutable binding may be delivered repeatedly. Completion must adopt the same worker identity and never create a second worker.
- `request_stop` closes the launch-ID spawn gate and cancels all accepted pending start requests before it reports no-spawn or quiescence.
- A late callback after stop may reconcile catalog state, but it must not start a process. If the catalog is unavailable, remain `reconcile_required`.
- After supervisor restart, an old-epoch callback is rejected. A new supervisor epoch may re-adopt or complete the same pending launch request.
- An expired outbox dispatcher lease fences the old dispatcher's acknowledgement/cleanup but does not erase a start request already accepted by the supervisor. The delayed callback may finish; it cannot commit the expired lease. A new dispatcher reuses the same launch/request ID and adopts the same worker.
- Supervisor registry snapshots retain pending requests. A restarted supervisor can resume the same stable request ID; duplicate completion adopts the same worker. If the process catalog was unavailable during Stop and later reveals a stopped marker, the cancelled callback adopts the worker identity and completes quiescent reconciliation.
- Source test inventory: 56 outbox simulator methods. This is a source count, not a Python runtime pass.

## 27. Complete-start versus Stop race

- The critical asynchronous race is between complete_start (the callback that may call spawn_once) and request_stop (the operation that closes the launch gate).
- The test runs both calls concurrently. Because both use the same supervisor registry lock, either completion commits first and Stop drains that worker, or Stop closes the gate first and completion cannot spawn.
- Both schedules must end with a closed spawn gate, no accepted pending starts, process boundary empty, and spawn count no greater than one.
- The race result is deterministic model evidence only; it does not exercise a native OS supervisor.

## 28. Terminal Stop idempotency

- After reservation release, repeated `request_stop` is an idempotent read returning `released`.
- The coordinator must not call the supervisor or attempt to rewrite the terminal outbox state as no-spawn/quiescent.
- The regression verifies the reservation/outbox state remains released and no additional launch or spawn occurs.
- Source test inventory remains 56 outbox simulator methods; no Python runtime pass is claimed.


## 29. Callback envelope validation before supervisor invocation

Before a delayed callback may call the supervisor, reject:
- non-integer or boolean commit tick;
- wrong PendingDelivery type;
- launch ID inconsistent with its immutable intent;
- a request ID other than the canonical launch-scoped ID;
- intent that differs from the coordinator's current immutable outbox intent;
- missing/empty lease token.

For each invalid callback, assert the supervisor/process catalog has no side effect and the valid pending delivery remains usable. After supervisor invocation, the coordinator still checks exact lease token and expiry atomically at commit. This separates authorization of the already accepted supervisor request from permission for a dispatcher to commit its result.

The outbox simulator source currently contains 60 test methods. This is a source inventory only; Python runtime execution remains unverified.


## 30. Supervisor callback and lease-owner integrity

- `complete_start` must reject empty, whitespace-only and non-string request IDs before mutating registry state or consulting/spawning from the process catalog.
- A dispatcher-originated ledger write must have both the exact current lease ID and a non-empty current lease owner. Matching a stale token while owner state is missing is still invalid.
- Negative tests verify malformed request IDs leave registry, pending-request map and process catalog unchanged; missing current lease owner prevents the coordinator state from committing.
- The Fake Supervisor/Outbox test module contains 60 methods by source inspection. This is not a Python runtime pass.


## 31. Nested callback and lease-owner type integrity

- Runtime type annotations do not validate nested dataclass contents. complete_delivery now rejects a PendingDelivery whose intent is not a LaunchIntent before reading its fields or calling the supervisor.
- FakeSupervisor.complete_start rejects malformed request IDs before registry lookup.
- OutboxLedger validates the receipt object type before inspecting fields.
- The active lease check now requires an exact lease ID plus a non-empty current owner and a non-negative integer commit tick strictly before expiry.
- Tests verify the malformed values cannot trigger process-catalog spawn or mutate coordinator state.
- The outbox simulator source currently contains 59 unique test methods. Source count only; no Python execution PASS is claimed.


## 31. Claim owner and stored lease-owner type safety

- `claim` must reject a missing, empty, whitespace-only or non-string launch ID/owner before changing outbox state. Logical tick and lease duration must be proper integers; bool is not an integer credential.
- A dispatcher commit/clear requires both the exact lease token and a current non-empty string owner. An ID that matches while the owner field is absent, empty, or malformed is not a valid lease.
- Negative cases assert no lease is created for invalid claim owner values and no worker-start state is committed for invalid stored owner values.
- Current Fake Supervisor/Outbox test source contains 60 methods. This is a source inventory only; Python execution is still required.


## 32. Partial supervisor record loss and pending-start visibility

- The supervisor registry can have a partial restore where the primary launch record is absent but pending-start metadata survives.
- lookup must not hardcode no_pending_start_requests=true in this case. It returns unknown, reports pending work accurately, and cannot certify a no-spawn or quiescence receipt.
- Stop reconstructs the immutable launch record, closes the gate, cancels the surviving pending request and reconciles the process catalog before returning a terminal receipt.
- Added regression test covers lookup after record loss, Stop cancellation, late callback and zero worker creation.
- Current outbox simulator source contains 60 methods. Source count only; no Python runtime execution claimed.


## 32. Partial supervisor registry loss with pending-start survival

- Simulate loss of the per-launch SupervisorRecord while its durable pending-start request remains.
- Lookup must return unknown, report `no_pending_start_requests=false`, and must not claim the process boundary is empty.
- Stop must reconstruct the exact immutable binding, close the spawn gate and cancel the surviving pending request before process-catalog reconciliation.
- If the catalog confirms absence, Stop may return not_spawned. A late callback must remain terminal and must not spawn.
- The test verifies the process catalog spawn count remains zero across lookup, Stop and delayed completion.
- The Fake Supervisor/Outbox test source currently contains 60 methods; this is source coverage only, not a Python runtime pass.


## 33. Reject negative async completion time before external side effect

- complete_delivery validates now_tick as a non-negative integer before calling the supervisor.
- This is important because the later ledger commit check is too late to prevent process creation if the supervisor callback is invoked first.
- Negative tick regression requires: zero spawn, unchanged active lease, then a valid callback at tick 0 completes the same accepted launch exactly once.
- Current Fake Supervisor / Outbox test source contains 60 methods; source inventory only, not a Python runtime pass.


## 34. Aggregate pending-start accounting across callbacks

- One immutable launch may have multiple accepted request IDs. Completing one callback cannot clear the aggregate pending state while another accepted request remains.
- The second callback must adopt the same worker identity from the launch catalog, not create another process.
- no_pending_start_requests becomes true only after all accepted request IDs for the launch have completed or been cancelled.
- Regression checks both receipt values and exactly one catalog spawn for two distinct request IDs.
- The current Fake Supervisor / Outbox test source contains 60 methods; source inventory only.


## 35. Terminal release versus delayed callback

- A previously accepted PendingDelivery may be retained by a delayed dispatcher after the coordinator has already stopped the supervisor, reconciled side effects and released the reservation.
- The spawn gate is terminal for that launch ID. The late supervisor callback may observe the terminal no-spawn receipt, but its old dispatcher lease has been invalidated and must not mutate the released coordinator state.
- Regression requires StaleLease, unchanged released state/reservation, same invalidated lease value and zero process-catalog spawn.
- The current Fake Supervisor / Outbox test source contains 60 methods. Source inventory only; no Python runtime pass claimed.


## 36. External provider dispatch gate: queued/in-flight/completed

- The coordinator explicitly tracks queued_dispatch_ids, in_flight_dispatch_ids, completed_dispatch_ids and cancelled_dispatch_ids per remote effect.
- A dispatch is durably queued before it can move in-flight. Worker quiescence does not cancel already queued work: those requests may still be sent after worker stop while the gate is open.
- No new queue entry is accepted after worker quiescence. Existing queued entries must either begin while the gate is open or be cancelled when the gate closes.
- Closing the provider dispatch gate is monotonic. Unsent queued IDs are cancelled. Existing in-flight network calls may finish, but the coordinator must not certify dispatch quiescence while any remain.
- A terminal provider receipt arriving while a local dispatch is still in-flight does not release the external-effect guard. The in-flight call must return/drain, then the dispatch gate can be confirmed empty.
- Snapshot/restore preserves dispatch queues and in-flight IDs. An in-flight ID after coordinator restart keeps the effect guard held until the restored dispatcher reconciles/completes it.
- Retry requires worker quiescence + closed dispatch gate + empty queue/in-flight collections + authoritative terminal provider receipt + no effect + retry_safe.
- The model's dispatch-drain evidence reference is opaque and unauthenticated. Real adoption needs a durable outbound broker/dispatcher ledger and proof that no accepted send remains pending.

## 37. Effect reconciliation simulator input validation

- Added runtime checks for effect_id and dispatch_id before map/set operations.
- Restore requires explicit provider and account trust allowlists (no empty default trust).
- Provider receipt type, closed status vocabulary and literal authoritative boolean are checked fail-closed.
- Current effect reconciliation test source contains 40 methods. This is a source count only, not a Python runtime pass.


## 38. Effect ID fail-closed validation across APIs

- Public effect-coordinator operations that index records now validate effect_id as a non-empty string before lookup: get, apply_receipt, reconcile, request_cancel, queue/begin/complete dispatch, submit, worker quiescence, dispatch-gate closure and retry checks.
- Malformed list/object/integer/boolean/empty IDs are rejected with controlled ValueError, not an unhandled TypeError from dict lookup.
- Added a regression covering receipt, query and cancellation paths and asserting the valid record/provider operation remain unchanged.
- Current effect reconciliation test source contains 41 methods. Source count only; no Python runtime pass is claimed.


## 39. External-effect test inventory and control-plane boundary

- Current effect reconciliation test module has 41 methods; Fake Supervisor / Outbox remains 60. Source counts only, not pass counts.
- The provider dispatch gate protects effect-producing submit requests. Provider query and cancellation requests are control-plane operations for an existing operation and do not reopen the submission gate.
- The fake cancellation call is synchronous. Production must separately persist/correlate cancellation requests and reconcile lost acknowledgements by provider operation ID. A cancel request or HTTP 2xx is not terminal cancellation proof.
- Final no-effect proof still requires authoritative provider terminal state, closed submission gate and empty local queued/in-flight effect dispatches.


## 40. Cancellation remains available as a control-plane action

- Closing the effect-producing submit gate must not prevent a cancellation command against an already known provider operation.
- request_cancel is a control-plane operation: it does not enqueue a new effect-producing dispatch and does not reopen the submission gate.
- The resulting cancel_requested state is unresolved; effect guard remains held. Only authoritative cancelled_verified (or another provider terminal outcome) can release it, subject to the already closed/drained submission gate.
- Regression checks that submit remains blocked, cancellation is still issued, gate remains closed and the effect guard remains held until verified cancellation.
- Current effect reconciliation test source contains 42 methods. Source count only, not a runtime test pass.
