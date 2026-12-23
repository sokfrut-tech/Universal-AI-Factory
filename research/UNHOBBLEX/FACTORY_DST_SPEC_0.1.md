# Factory Deterministic Simulation Testing (DST) — Specification 0.1

**Date:** 2026-12-21  
**Status:** research-only design; no runtime implementation or production adoption  
**Parent:** [PR #62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)  
**Branch:** `research/unhobblex-adaptive-execution-2026-12-20`

## 1. Purpose and scope

Define a deterministic test environment for the Factory control plane: task admission, attempt creation, resource reservations, durable dispatch intent, worker-supervisor interaction, result recording, verification handoff, cancellation, and recovery after coordinator restart.

The target is not a new production scheduler. The immediate purpose is to expose correctness gaps in the existing research models and specify the test boundary before any asynchronous execution runtime is considered.

The current `factory_runner/isolated_executor.py` on `main` uses synchronous `subprocess.run(..., timeout=...)` in a disposable workspace. The current `factory_runner/task_ledger.py` on `main` is an append-only, hash-chained task journal with a single-writer lock and expected-head check. The Task Ledger does not spawn or supervise OS processes. Therefore durable asynchronous supervision is a future capability, not a requirement of the current synchronous executor. DST should not be used to justify adding a supervisor unless restart-surviving workers are actually required.

This specification is deliberately limited to an isolated research harness. It does not change `main`, the SQL Core, World Intelligence, the current executor, FEX, or AIFL.

## 2. Source-backed method

Two mature systems provide the most relevant design evidence:

- FoundationDB Flow can run production-oriented code under deterministic simulated execution; its simulator executes a whole cluster in one process, advances simulated time, and models machine, network, and storage failures. See [FoundationDB Simulation and Testing](https://apple.github.io/foundationdb/testing).
- TigerBeetle VOPR replaces nondeterministic clock, network, and disk dependencies; seeded faults include dropping/reordering packets, partitions, and disk faults, and a failure can be replayed from its seed and source revision. It combines simulation with invariants and additional state checkers. See [TigerBeetle VOPR](https://github.com/tigerbeetle/tigerbeetle/blob/main/docs/internals/vopr.md).
- SQLite transactions provide atomic all-or-nothing changes within one transaction, including recovery from process/OS crashes and power interruption according to SQLite's documented guarantees. WAL permits concurrent readers and a writer, but all processes using the WAL database must be on the same host; WAL is not a multi-host database protocol. Attached-database transactions are not atomic as a set in WAL mode. See [SQLite Transactional](https://www.sqlite.org/transactional.html) and [Write-Ahead Logging](https://www.sqlite.org/wal.html).
- The November 17, 2026 DST overview explains the trade-off between message-level and byte-level simulation: a higher-level model is simpler, while lower-level simulation exercises additional framing/transport code. See [Deterministic Simulation Testing](https://martinfowler.com/articles/deterministic-simulation-testing.html).

Factory should borrow the method, not copy a database's architecture. A deterministic single-threaded event loop is useful for exploring control-plane histories; it does not prove correctness under real OS thread scheduling, process crashes, filesystem behavior, or platform supervisor semantics.

## 3. Fresh source audit: issues to carry into DST

The following findings are from a read-only inspection of PR #62 head `9515f1625a61b08d7624a8b8b12048d593d247fc`.

### 3.1 The dispatch test suite has a direct test/code mismatch

`research/UNHOBBLEX/simulator/test_dispatch_crash_recovery.py` calls:

```python
self.supervisor.terminate("launch-1")
```

The current `FakeSupervisor` implementation in `dispatch_crash_recovery.py` does not define `terminate()`. A direct run of that test case therefore raises `AttributeError`. This is a static source finding; the committed test file was not executed in this audit.

The current `.github/workflows/upkb-validation.yml` runs UPKB tests, local Ollama worker tests, and AIFL lexer/parser tests. It does not discover or run the standalone `research/UNHOBBLEX/simulator/test_*.py` modules. A successful UPKB workflow would not establish that these simulator tests pass.

### 3.2 `ABSENT` conflates “never launched” with “not running now”

The current fake supervisor returns `ABSENT` whenever there is no currently running worker. Its `launch()` method can then create a new worker under the same launch key. There is no durable launch-history/tombstone record, and no terminal outcome lookup.

Consequently, a worker can start, perform work, exit before the coordinator records the acknowledgement, and then be launched again after recovery. A stable launch key is not sufficient unless the supervisor durably preserves the launch-key outcome across worker exit and rejects key reuse with a different request.

**Required distinction:** absence of a live process is not proof that the launch key was never used.

The supervisor protocol must not use a generic `ABSENT` result to authorize a retry. It needs an authoritative `NEVER_SEEN` state backed by durable launch history. If the supervisor cannot distinguish never-seen from finished/forgotten/unknown, it must return `UNKNOWN` and the attempt remains in reconciliation.

### 3.3 State transitions are not consistently guarded

- `DispatchLedger.set_state()` updates by task ID and fencing token, but does not check the expected prior state or an allowed transition table.
- `DispatchCoordinator.dispatch()` does not check the row count/result from the transition to `launch_requested` before calling the supervisor.
- `DispatchCoordinator.complete()` performs a read/check followed by a separate state update; it is not one compare-and-swap operation.
- The supervisor's fake lookup-then-launch boundary is not synchronized or proven atomic under two concurrent coordinator instances.

These are race surfaces. The model needs atomic compare-and-swap transitions, and DST must create conflicting event schedules around them.

### 3.4 Attempt history is overwritten

The dispatch table has `task_id` as its primary key. Preparing a later attempt uses `INSERT OR REPLACE` after a terminal state, replacing the previous attempt record. This loses historical attempt state.

The next model should use an immutable attempt identity and preserve each attempt. A separate current-attempt pointer or query can identify the current attempt; it must not delete or replace old attempt history.

### 3.5 Reservation release needs an explicit proof contract

The durable reservation store retains a reservation after lease expiry until termination confirmation, which is a useful safety property. However, `complete(reservation_id, fencing_token)` releases a running reservation without receiving a supervisor terminal receipt, process-tree identity, or result-record reference. The standalone store therefore cannot itself prove that the worker has stopped or that completion belongs to the current attempt.

The integrated protocol must separate:
- **resource occupancy:** release CPU/memory/provider reservation only after the worker/process group is authoritatively terminal, or a confirmed successful completion proves no worker remains;
- **task/effect outcome:** permit retry only when the operation's effect class and durable result/reconciliation status make retry safe.

A worker can be gone while an external side effect remains uncertain. In that case the resource reservation may be released after authoritative process termination, while the task stays `reconcile_required` and is not retried automatically.

## 4. Authority boundaries

Keep these responsibilities distinct:

| Component | Owns | Must not own |
|---|---|---|
| FEX plan | Declarative DAG, capabilities, resource/effect/retry/cancel intent | Runtime attempt state or process authority |
| AIFL compiler | Parse/type/effect/graph checks and lossless FEX lowering, once implemented | Capability permission grants or worker lifecycle |
| Task Ledger JSONL | Existing append-only task/evidence journal and its documented task-level transitions | OS process supervision or attempt-scoped reservation accounting |
| Execution control store (proposed research model) | Attempt state, reservations, dispatch outbox, supervisor observations | Independent duplicate of Task Evidence history |
| Supervisor adapter | Durable launch-key registry, process identity, process-tree state and termination confirmation | Task verification or permission to retry non-idempotent effects |
| DST harness | Deterministic event order, simulated time, fault schedule, replay trace and invariant checks | Production execution or claims of exactly-once side effects |

The Task Ledger currently includes task-level statuses such as `claimed`, `running`, `verified`, and `completed`; the attempt store would contain finer-grained per-attempt state. Before production integration, define which component owns each cross-level transition and how a Task Ledger event is relayed/reconciled. Do not dual-write the same state to JSONL and SQLite and assume the two commits are atomic.

FEX v0.1 is an intent format, not a runtime or transaction protocol. AIFL's current Python parser is syntax-only; semantic validation and FEX lowering remain separate gates. DST may consume only a fully validated plan fixture. It must not execute a plan merely because it parsed.

## 5. Proposed attempt and supervisor contract

### 5.1 Attempt identity and immutable history

Each attempt has:
- stable `attempt_id` (non-reused identifier);
- `task_id`;
- monotonically increasing per-task `attempt_no` / fencing generation;
- unique `fencing_token`;
- stable `launch_key`;
- canonical request digest;
- declared effect/idempotency class;
- state and timestamps/logical ticks;
- optional supervisor identity and terminal receipt.

A later attempt appends a new row. It never replaces an earlier attempt. Every transition is appended to an attempt-history stream or table with monotonic sequence and a link to the attempt. The current attempt is a projection, not the historical record.

### 5.2 State transition contract

The following is a proposed attempt lifecycle, not a production schema:

| Current state | Event | Next state | Guard |
|---|---|---|---|
| prepared | admission transaction committed | dispatch_pending | attempt + reservation + outbox all exist |
| dispatch_pending | outbox lease claimed | launch_requested | CAS on pending state and lease generation |
| launch_requested | supervisor reports running | running | launch key + request digest + worker identity match |
| launch_requested | supervisor reports finished | result_recorded / reconcile_required | durable terminal receipt available |
| launch_requested | supervisor reports unknown | reconcile_required | no launch retry |
| running | heartbeat accepted | running | exact attempt/fencing token/worker identity |
| running | result and exit accepted | result_recorded | authoritative worker terminal observation |
| result_recorded | verification succeeds | completed | required evidence validated |
| result_recorded | known execution failure | failed | terminal receipt and failure classification |
| running | cancellation requested | cancel_requested | current attempt CAS |
| cancel_requested | termination requested | terminating | supervisor accepted request |
| terminating | process-tree termination confirmed | terminated | authoritative termination receipt |
| any nonterminal | ambiguous worker/effect outcome | reconcile_required | fail closed; no blind retry |
| completed/failed/terminated | any stale event | unchanged | terminal attempt is immutable |

A task may receive a new attempt after a failed/terminated attempt only under an explicit retry policy and effect-safety check. A terminal attempt is immutable even when the task itself proceeds to a later attempt.

All transition writes must use compare-and-swap predicates equivalent to:

`task_id + attempt_id + fencing_generation + expected_state`

Where worker identity is relevant, include the exact supervisor identity tuple as well. A zero-row update is a rejected stale/competing transition; callers must not continue to an external side effect after a rejected transition.

### 5.3 Supervisor API contract

Replace ambiguous `lookup() -> ABSENT/RUNNING/UNKNOWN` with a durable launch record whose states distinguish history from current process liveness:

- `NEVER_SEEN`: this launch key has no prior accepted launch record; the supervisor's durable registry can prove that fact.
- `STARTING`: launch was accepted but no running identity has been published yet.
- `RUNNING`: process/group is running with a stable identity.
- `FINISHED_SUCCESS`: the worker finished and a durable outcome/receipt is available.
- `FINISHED_FAILURE`: the worker finished unsuccessfully and a durable outcome/receipt is available.
- `TERMINATED_CONFIRMED`: the process group is confirmed stopped; effect outcome may still be unknown.
- `UNKNOWN`: the supervisor cannot prove any of the above.

The idempotent operation is conceptually `create_or_get(launch_key, request_digest)`:
1. First use creates one durable launch record.
2. Same key + same request digest returns that record, including after worker exit.
3. Same key + different digest is a conflict.
4. Existing terminal launch records are returned, never silently replaced by a new worker.
5. Loss of the supervisor's authoritative registry produces `UNKNOWN`, not `NEVER_SEEN`.

This launch contract prevents duplicate process creation only if the real supervisor can implement it durably. It does **not** make an external side effect exactly-once. External operations still need capability-level idempotency/deduplication or an explicit uncertain-result reconciliation path.

**Key scopes must not be conflated:**
- `launch_key` identifies one worker launch for one attempt. Reuse it for recovery of that same attempt; allocate a new launch key for a new attempt. The supervisor's terminal launch record/tombstone must outlive the maximum retry, coordinator-recovery, backup-restore and replay horizon. If a record has expired or been lost, the answer is UNKNOWN, not NEVER_SEEN.
- An external-effect idempotency key identifies one logical side effect, not one worker process. When the same logical effect is retried in a later attempt, its effect key must remain stable so the provider can deduplicate it. A different logical effect gets a different key. Do not derive the effect key from the attempt number or launch key.
- The canonical request digest for a launch must cover the worker payload, capability/implementation version, and relevant resource/effect contract. Same launch key with a different digest is a conflict. The canonical encoding itself remains undecided pending FEX JCS/CBOR research.

## 6. Transaction and persistence boundary

For the research prototype, use one local SQLite database file for operational attempt state, reservations, and dispatch outbox. Do not use the current pair of independent SQLite files as if they were one transaction.

**Admission transaction (one commit):**
- verify task is eligible and has no active attempt;
- allocate a strictly increasing attempt number/fencing generation;
- insert immutable attempt row;
- insert resource reservation rows;
- insert one dispatch-outbox row with unique launch key/request digest;
- commit.

If capacity is unavailable, no attempt/reservation/outbox record is partially created. Repeating the same submission idempotency key returns the existing accepted result instead of creating another attempt.

**Outbox delivery:**
- claim a pending outbox row with a lease/generation using a guarded update;
- commit the claim;
- call the supervisor outside the SQL transaction;
- record the supervisor observation with a second CAS transaction;
- if the coordinator crashes after the external call, recovery reads the durable launch key and asks the supervisor for the existing record before doing anything else.

Never hold a database write transaction open while calling the supervisor, provider, model, or any other external system.

**Completion/release transaction:**
- persist the supervisor terminal receipt and result/effect receipt;
- transition the exact attempt to a terminal execution state or `reconcile_required`;
- release the attempt's resource reservation only when the worker/process group is authoritatively terminal;
- commit all local state changes together.

Task verification may occur after execution and resource release. A task should not be marked `completed` in the Task Ledger until its existing verification contract is satisfied.

SQLite WAL is a local-host concurrency option, not a multi-host coordination mechanism. The prototype must explicitly reject/avoid shared-network-filesystem WAL deployment and must not describe a single-host SQLite store as distributed consensus.

## 7. Deterministic simulation model

The harness should eventually execute the same domain transition functions used by a real coordinator, with deterministic dependencies injected at the edges. A second hand-written state machine that merely imitates the production rules is insufficient because it can drift.

Required ports/adapters:
- logical clock / timers;
- deterministic ID and entropy provider;
- task/attempt/reservation/outbox store;
- supervisor interface;
- external effect/provider interface;
- evidence/result sink.

The first version can retain a single-threaded event loop ordered by `(logical_tick, sequence_no)`. A seed determines event-choice/fault schedules; every random draw and chosen event is recorded. Explicit schedule permutations must also target known races (submit vs submit, launch vs completion, heartbeat vs expiry) instead of relying only on random exploration.

External provider/model/tool responses are recorded as cassettes keyed by canonical request digest and idempotency key. A repeated run is deterministic only when these external responses are fixed. This guarantees reproducibility of the control-plane trace, not identical fresh LLM inference.

Trace manifest fields:
- scenario ID and schema version;
- seed and deterministic scheduler version;
- source commit SHA and dirty-state indicator;
- capability-profile/config digest;
- initial-state digest;
- external cassette digests;
- ordered event sequence and logical ticks;
- fault-rule IDs and parameters;
- final invariant results and trace digest.

Canonical byte encoding for cross-language trace hashing remains open. Do not assume ordinary language-specific JSON serialization is a stable cross-language canonical format. Compare the existing FEX JCS/CBOR options before freezing the trace wire format.

## 8. Crash-point and race matrix

| ID | Fault/interleaving | Required recovery result |
|---|---|---|
| D00 | crash before admission transaction | no attempt, reservation, or outbox row |
| D01 | crash inside admission transaction before commit | full rollback; no partial admission |
| D02 | commit succeeds, response/ack is lost | reopen finds exactly one attempt + reservation + outbox |
| D03 | same submission arrives concurrently twice | one accepted attempt; duplicate returns same identity |
| D04 | two coordinators claim one outbox row | only one valid lease owner proceeds; stale owner is fenced |
| D05 | crash after outbox claim, before supervisor call | lease recovery reuses same launch key |
| D06 | worker starts, coordinator crashes before acknowledgement | recovery adopts the same durable supervisor record |
| D07 | worker starts and finishes before recovery lookup | terminal receipt is found; never classify as `NEVER_SEEN` |
| D08 | same launch key submitted with different request digest | conflict; no second process |
| D09 | supervisor state cannot be queried | `reconcile_required`; no launch |
| D10 | external side effect succeeds, result receipt commit is lost | query/deduplicate by effect idempotency key; otherwise reconcile, no blind retry |
| D11 | worker heartbeat races lease expiry | one CAS wins; stale generation cannot revive attempt |
| D12 | termination requested but process tree still alive | reservation remains held |
| D13 | process-tree termination confirmed; duplicate confirmation races | one release transition; others are idempotent no-ops |
| D14 | old worker completes after a new attempt exists | stale fencing generation rejected; new attempt untouched |
| D15 | worker acknowledged earlier is now missing, effect outcome unknown | release resources only after termination proof; task remains reconcile-required |
| D16 | DB returns busy/locked | bounded retry of local transaction only; no external call before durable claim |
| D17 | DB integrity/schema verification fails on restart | fail closed; no assumption that queue is empty |
| D18 | crash after terminal result and resource release transaction commits, before caller ack | recovery reads both terminal result and released reservation; no double release |

D07 is a mandatory adversarial test of the current `ABSENT` design. The fake supervisor must retain a terminal tombstone/result for each accepted launch key, or return `UNKNOWN` if it cannot prove the outcome.

## 9. Invariants checked after every event and at quiescence

1. Every accepted task is accounted for as queued, active, terminal, or reconciliation-required.
2. A task has at most one nonterminal attempt.
3. Attempt number/fencing generation strictly increases per task and is never reused.
4. Each attempt has at most one active reservation; reservation identity includes attempt and fencing generation.
5. Each dispatch intent has one stable launch key and request digest; key reuse with a different digest is rejected.
6. A stale fencing generation cannot mutate the current attempt or release its reservation.
7. Terminal attempt states never transition backwards or become active again.
8. An outbox lease owner must still own its lease/generation before invoking or recording dispatch.
9. `UNKNOWN` supervisor state never authorizes launch or retry.
10. A previously accepted launch that has finished is never misreported as `NEVER_SEEN`.
11. Resource reservations remain held while a worker/process group may still be consuming resources; release requires a terminal receipt for the exact attempt.
12. Resource release and local terminal-result recording are one transaction in the integrated store.
13. An ambiguous non-idempotent external effect blocks automatic retry even if the worker has exited.
14. Replaying the same seed, source revision, config, initial state, and external cassettes yields the same control-plane trace digest.

Run quiescent balance checks only after all scheduled events have drained. Live snapshots can be useful diagnostics but should not be assumed globally atomic across independently read state.

## 10. Verification tiers and limits

**Tier A — pure transition/property tests:** enumerate allowed and rejected transition pairs, terminal immutability, fencing monotonicity and effect/retry compatibility.

**Tier B — deterministic simulation:** execute shared transition logic under logical time, explicit fault injection, event replay, external cassettes and state checkers.

**Tier C — real SQLite concurrency/restart tests:** use distinct connections and coordinator processes against one local database file; inject process termination at commit boundaries; inspect DB after reopen. A second Python object reopening a DB is not equivalent to killing the owning process.

**Tier D — host-supervisor adapter tests:** separately validate Windows Job Object/process-tree behavior and Linux pidfd plus cgroup/systemd behavior. pidfd identifies a process, not by itself its full descendant tree. Do not assume these facilities or privileges exist on constrained Android/Linux environments.

**Tier E — end-to-end:** only after a genuine asynchronous worker use case exists and the earlier tiers pass.

DST does not replace real multi-process tests, OS crash/power-loss testing, filesystem validation, model/provider correctness, or sandbox security testing. The synchronous isolated executor remains a separate security boundary.

## 11. Acceptance gates before implementation

- The committed dispatch test is repaired or the mismatched case is removed with a documented reason; all simulator tests run in an explicit CI job.
- The fake supervisor has durable per-launch history and unambiguous `NEVER_SEEN` vs terminal/unknown outcomes.
- Dispatch and completion transitions use guarded CAS; callers check every row count before crossing an external-effect boundary.
- Attempt history is immutable and preserved across retries.
- Reservation and dispatch intent are committed atomically in one research store.
- D00–D18 scenarios pass with reproducible traces.
- Independent review confirms that no exactly-once external side-effect guarantee is claimed.
- The existing Task Ledger and execution-control ownership boundary is documented; no unreviewed dual-write is introduced.
- The harness runs the real shared transition code, not just a parallel reimplementation.
- No production language is selected from these tests; Rust/Zig/Python comparison remains a separate measured decision.

## 12. Current disposition

**Recommended next implementation unit:** one integrated research harness that combines a single SQLite attempt/reservation/outbox store, an append-only attempt history, a durable fake supervisor registry, and a seeded deterministic event loop. Start with D00–D10; then add cancellation/termination races and real multi-process SQLite tests.

Do not yet add a production worker service, change the synchronous executor, migrate Task Ledger, or create a second runtime event database. SQL Core `experiments` and `artifacts` may later catalogue approved run manifests and trace artifacts if/when that SQL Core is adopted; they are not a reason to provision a new production database now.

## References

- FoundationDB, [Simulation and Testing](https://apple.github.io/foundationdb/testing) — deterministic simulated execution, single-threaded cluster simulation, logical time and component failure models.
- TigerBeetle, [Deterministic Simulation Testing / VOPR](https://github.com/tigerbeetle/tigerbeetle/blob/main/docs/internals/vopr.md) — seeded clock/network/disk fault injection, exact replay and invariant checkers.
- SQLite, [Transactional](https://www.sqlite.org/transactional.html) — all-or-nothing transaction guarantees across process/OS/power failure.
- SQLite, [Write-Ahead Logging](https://www.sqlite.org/wal.html) — concurrency benefits and same-host/network-filesystem limitations of WAL.
- Unmesh Joshi, [Deterministic Simulation Testing](https://martinfowler.com/articles/deterministic-simulation-testing.html), 2026-11-17 — deterministic event loops, explicit time, fault injection, replay and simulation boundary trade-offs.
