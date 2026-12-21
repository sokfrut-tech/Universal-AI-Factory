# Desktop Operator Fake Supervisor + Outbox Simulator — 0.1

Date: 2026-12-21  
Status: deterministic research simulator; no native process control and no production adoption.

## 1. Goal

Exercise the launch-intent/outbox contract across coordinator and supervisor restart, duplicate delivery, lost acknowledgements, stop/start races, supervisor epoch changes and loss of supervisor metadata while a process still exists.

The simulator is intentionally separate from the SQLite coordinator prototype. It is an executable model of the protocol state transitions, not an OS process launcher.

## 2. Components

### Coordinator outbox ledger

Stores an immutable LaunchIntent, dispatch lease, delivery attempt count, worker identity, supervisor epoch, launch state, side-effect reconciliation and reservation state.

Snapshot/restore models durable state surviving a coordinator restart. It is an in-memory test stand-in; the separate SQLite prototype covers local database transaction/reopen behavior.

### FakeSupervisor + SupervisorRegistry

The supervisor registry stores launch ID, immutable intent binding, owner epoch, worker identity, launch-gate state and terminal/reconciliation state. A new supervisor incarnation acquires a strictly newer epoch. Every mutating request from an older incarnation is rejected as StaleSupervisor.

The same registry lock serializes ensure_started and request_stop. This lock is the simulator's linearization point for a launch ID.

### ProcessCatalog

Models an independent OS-visible process catalog keyed by a stable launch marker. The marker is the unique launch ID plus the full immutable intent binding (task, attempt, fencing token, reservation, capability digest and envelope digest).

Its spawn_once operation is idempotent for that marker. This deliberately models the prerequisite that a real platform adapter must establish: an authoritative, stable way to discover/adopt a process after supervisor restart. It does NOT prove that Windows, Linux, macOS or Android can provide this exact behavior without platform-specific work.

If the process catalog is unavailable, the result is unknown. The simulator never interprets unknown as absent and never spawns while it cannot query the catalog.

## 3. Launch lifecycle

1. Coordinator enqueue commits one intent and held reservation in its model.
2. Dispatcher obtains a bounded lease and sends ensure_started with the same launch ID and immutable intent.
3. Supervisor creates or resumes an accepted launch record, checks the process catalog, adopts an existing matching worker or creates one once.
4. Coordinator records the returned worker identity. If the acknowledgement is lost, the next delivery reuses the same launch ID and adopts the same worker.
5. request_stop closes the spawn gate while holding the same supervisor lock used by ensure_started.
6. If start won first, the supervisor finds and drains that worker. If stop won first, it records a terminal no-spawn tombstone. A later delivery cannot reopen the same launch ID.
7. If evidence is unavailable, the state remains reconcile_required and the reservation remains held.
8. Only after a closed/empty process boundary may the verifier reconcile side effects. Reservation release requires a known result. A new attempt requires prior release plus side-effect absence.

## 4. Deterministic crash points

The FakeSupervisor can terminate at three boundaries:

- after_accept_before_spawn: supervisor acceptance is durable in the registry, but no process exists yet;
- after_process_spawn_before_registry_commit: the process catalog has the worker, while the supervisor registry still says accepted;
- after_registry_commit_before_ack: supervisor registry and process catalog agree, but the coordinator has not received the acknowledgement.

Recovery expectation:

| Crash point | Restart lookup | Safe action |
|---|---|---|
| Accepted, before spawn | authoritative catalog says absent | Resume the same launch ID; never allocate a new one |
| Process exists, registry missing worker identity | catalog finds exact launch marker and intent binding | Adopt existing worker; do not spawn again |
| Registry committed, acknowledgement lost | registry/catalog return existing worker | Return same worker identity and receipt |
| Catalog unavailable | unknown | Keep reservation, enter reconcile_required, do not spawn |
| Stop committed before delayed dispatch | closed no-spawn tombstone | Reject delayed launch permanently |
| Start committed before stop | worker exists | Close gate, stop exact worker, prove boundary empty |

## 5. Spawn-gate semantics

The launch gate is monotonic for one launch ID:
- open → closed;
- never closed → open again.

Both start and stop are linearized under one supervisor-owned lock in this simulator. If start wins, exactly one fake worker may exist and stop drains it. If stop wins, no worker may be created later for that launch ID.

A new operation requires a new attempt, higher fencing token, new reservation and new launch ID, after the previous reservation has been released and side-effect absence verified.

A quiescence receipt is accepted only when it binds the launch ID and envelope digest, identifies the exact worker (where a worker existed), records spawn_gate_closed, reports no pending accepted start requests and reports the modeled process boundary empty.

The simulator's no_pending_start_requests=true follows from its synchronous, lock-serialized methods. A real asynchronous supervisor must implement and prove this property rather than copying the constant.

## 6. Supervisor registry loss

The simulator includes the case where the supervisor registry is missing but the independent process catalog still contains a live process. request_stop reconstructs a closed record, queries the process catalog, adopts and stops the exact worker. It does not infer no-spawn from a missing registry row.

If the catalog is unavailable during this recovery, the result remains reconcile_required and reservation held. The same stop request may be retried after authoritative lookup becomes available.

This is important because supervisor metadata loss and OS process existence are independent failure domains.

## 7. Outbox lease semantics

- Delivery is at-least-once.
- A lease prevents concurrent dispatch ownership while valid.
- Lease expiry only permits another dispatcher to retry the same launch ID.
- Lease expiry does not cancel an accepted request, prove worker absence, establish quiescence or release a reservation.
- A retry uses the immutable original intent. A changed envelope or altered task/attempt/fence/reservation under the same launch ID fails with LaunchConflict.

## 8. Scenario tests

The Python test module contains deterministic tests for:
- repeated delivery and same-worker adoption;
- launch-ID digest conflict and full intent-field rebinding;
- coordinator restart before dispatch;
- supervisor crash at accept-before-spawn, spawn-before-registry and registry-before-ack;
- coordinator crash after supervisor acknowledgement;
- unavailable process catalog before and after a worker exists;
- stop-before-start and start-before-stop;
- concurrent start/stop linearization;
- stale supervisor epoch rejection;
- persisted stop-gate recovery after supervisor restart;
- outbox lease expiry and same-ID retry;
- stop reconciliation after supervisor registry loss, including unavailable process catalog;
- reservation release gates, known/unknown side effects and next-attempt admission;
- wrong reservation and incomplete quiescence receipts.

## 9. Boundaries and limitations

This simulator does not:
- create or terminate real OS processes;
- prove native process-tree containment or descendant termination;
- implement an OS-visible stable launch marker;
- implement a real durable supervisor registry or durable SQLite outbox;
- test power loss, filesystem flush guarantees, multi-host partitions or distributed consensus;
- authenticate supervisor identities/epochs or cryptographically verify receipts;
- query external asynchronous providers or prove exactly-once side effects;
- integrate with Skydive or any desktop/mobile UI backend.

The simulator makes the stable process-catalog marker an explicit assumption. If a real platform cannot authoritatively discover a process after a lost spawn acknowledgement, it must return unknown/reconcile_required and retain the reservation. It must not issue a speculative second spawn.

## 10. Decision and next gate

Use this simulator as a protocol test model and executable specification. Do not connect it to production or translate it directly into a native worker launcher.

Next adoption gate:
1. Implement a real platform supervisor registry that durably deduplicates launch IDs.
2. Define stable OS process/containment identity for one platform.
3. Prove discovery/adoption after supervisor restart and spawn acknowledgement loss.
4. Prove stop/start gate monotonicity and no late spawn after stop.
5. Add fault injection around actual OS process creation, registry commit and termination.
6. Reconcile remote provider effects by authoritative operation ID after local worker quiescence.

The fake simulator's passing tests, when run, are necessary protocol evidence but never sufficient to certify a real platform supervisor.


## 11. Full immutable intent binding and supervisor-registry loss

- The simulator binds the complete immutable intent tuple: task ID, attempt ID, fencing token, reservation ID, capability digest and envelope digest.
- The supervisor registry and fake OS-visible process catalog store that binding. Reusing the same launch ID and envelope-digest string while changing task/attempt/fence/reservation/capability identity is rejected as a conflict.
- Supervisor receipts carry the same binding tuple. The coordinator checks the full tuple before accepting started, no-spawn or quiescence evidence.
- request_stop after loss of supervisor-registry metadata consults the independent process catalog before returning not_spawned. A found live worker is adopted and drained. If the catalog is unavailable, the result stays unknown and the reservation remains held.
- The current Python test module contains 31 deterministic test methods, including full receipt binding, reservation/attempt uniqueness and registry-loss recovery. Tests are specified but not yet confirmed by a successful Python runtime/CI execution.


## 12. Supervisor receipt epoch fencing

- The coordinator-side outbox records the highest accepted supervisor epoch for each launch.
- A receipt from an older epoch cannot overwrite a newer worker/reconciliation state, even when its launch ID and immutable intent binding are otherwise correct.
- Added deterministic tests for both stale started receipts after quiescence and stale started receipts after a newer reconcile_required state.
- The current simulator test module contains 31 methods. Python execution remains unverified until a runner executes the workflow steps.


## 13. Asynchronous Start callbacks and pending-request cancellation

- Split start into begin_start and complete_start. begin_start persists a launch-scoped request ID and immutable intent binding without creating a process; complete_start may be invoked later as an asynchronous callback.
- Pending start requests are stored in the supervisor-registry snapshot and survive simulated restart. A new supervisor epoch can complete the existing request ID; an older epoch cannot complete it.
- Repeated begin_start with the same launch/request ID and same binding is idempotent. The stable request ID is launch-scoped, so dispatcher retries do not create new independent starts.
- Supervisor receipts compute no_pending_start_requests from the pending-start registry. It is not a constant and remains false while any request for that launch is accepted.
- request_stop closes the spawn gate and atomically marks all accepted pending start requests cancelled while holding the same supervisor lock used by begin_start/complete_start.
- A delayed callback after Stop sees the cancelled request and closed gate. It may inspect/adopt/drain a process that already exists, but it cannot call spawn_once after the gate closes. If the process catalog is unavailable, state remains unknown/reconcile_required and resources remain held.
- The outbox dispatcher is split into begin_delivery and complete_delivery. It carries the exact lease token across the asynchronous boundary; coordinator receipt mutation and lease cleanup still require that exact current token and an unexpired logical commit tick.
- A stale callback after lease expiry/reclamation cannot update coordinator state or clear a newer dispatcher's lease. The supervisor may complete the already-authorized same launch request idempotently; the current lease owner must reconcile/adopt its receipt.
- Current test module: 46 deterministic test methods. This count is source inspection only. No successful Python execution/Actions result is claimed.


## 14. Complete-start versus Stop linearization race

- Added a two-thread race between complete_start (the delayed callback that may create/adopt the worker) and request_stop (the operation that closes the spawn gate).
- Both operations serialize under the same supervisor registry lock. If completion wins, Stop must discover and drain that exact worker. If Stop wins, completion must observe cancellation/closed gate and must not spawn.
- The postcondition is identical for both schedules: gate closed, no accepted pending start requests, process boundary empty, and at most one worker ever created for the launch ID.
- Current Python test module contains 60 test methods. This is source inspection only; runtime/CI execution remains unverified.


## 15. Final async race coverage checkpoint

- Added a direct concurrency race between complete_start (the delayed callback that may spawn/adopt) and request_stop (the gate-closing operation). The shared supervisor lock guarantees one of two safe orders: start completes and Stop drains that exact worker, or Stop cancels the pending request and completion cannot spawn.
- The final state is required to have a closed spawn gate, no accepted pending start requests, an empty process boundary and at most one worker created for the launch ID.
- Current test module contains 60 test methods. This is a source count, not a local Python execution result.


## 16. Idempotent Stop after reservation release

- OutboxDispatcher.request_stop now reads the coordinator entry first. If the reservation or launch state is already released, it returns released without invoking the supervisor.
- This prevents a second Stop from trying to write worker_not_spawned/quiescent onto an already terminal coordinator record.
- Regression confirms the reservation state, outbox state and spawn count remain unchanged on repeated Stop.
- Current outbox test module contains 60 methods. Source count only; no Python runtime pass is claimed.


## 17. Callback envelope validation

- complete_delivery validates the callback before invoking complete_start: current logical tick must be an integer (bool rejected), PendingDelivery must bind launch ID to its immutable intent, request ID must match the launch-scoped canonical start request, and the callback must carry a non-empty lease ID.
- This prevents malformed time values, a rebound intent or a forged request ID from triggering a supervisor completion side effect.
- Added three focused tests for invalid tick, noncanonical request ID and intent rebinding. Current outbox test module contains 60 methods; source count only, not a Python runtime pass.


## 18. Malformed async callback and lease-owner guards

- FakeSupervisor.complete_start now rejects non-string, empty and whitespace-only request IDs before forming the pending-start registry key.
- OutboxDispatcher.complete_delivery rejects a PendingDelivery whose nested intent is not a LaunchIntent, or whose launch/request/lease fields do not match the canonical immutable coordinator entry, before invoking supervisor completion.
- OutboxLedger._validate_receipt rejects objects that are not SupervisorReceipt before reading fields.
- The lease validator requires both the exact active lease ID and a non-empty current lease owner, plus a non-negative integer commit tick before expiry.
- Added negative tests for malformed request IDs, non-LaunchIntent pending payload, non-receipt values and a stale matching lease ID with missing owner.
- Current test source contains 60 unique methods. This is a source inventory only; no Python runtime pass is claimed.


## 19. Partial supervisor registry loss with pending request

- The supervisor lookup path now derives no_pending_start_requests from the pending-start registry even when the primary launch record is missing.
- If the record is absent but an accepted pending request survives in a partial snapshot, lookup returns unknown with no_pending_start_requests=false and process_boundary_empty=false; it cannot be mistaken for quiescence.
- A subsequent Stop reconstructs the launch record, cancels the surviving pending request and reconciles the process catalog. The delayed completion then observes the closed gate and cannot spawn.
- Added a regression covering record loss with surviving pending-start metadata, lookup truthfulness, Stop cancellation and late callback.
- Current outbox test source contains 60 unique methods. Source inventory only; no Python runtime pass is claimed.


## 20. Negative logical tick must be rejected before supervisor completion

- complete_delivery now rejects negative now_tick values before calling FakeSupervisor.complete_start. The ledger's later commit-time check is retained as a second boundary.
- Regression proves a negative tick creates no worker, leaves the current lease intact, and a subsequent valid tick can complete the same pending delivery exactly once.
- Current test source contains 60 unique methods. This is a source inventory only; no Python runtime pass is claimed.


## 21. Multiple pending starts for one launch ID

- The supervisor may receive duplicate/redundant start requests with distinct request IDs for the same immutable launch. All must converge to one worker identity.
- Completing one request must not report no_pending_start_requests=true while another accepted request remains.
- Completing the remaining request adopts the same worker identity and only then reports no pending requests. Spawn count remains one.
- Added a regression for two accepted request IDs, sequential callbacks, dynamic pending count and same-worker adoption.
- Current outbox test source contains 60 unique methods. Source inventory only; no Python runtime pass is claimed.


## 22. Late callback after reservation release

- A PendingDelivery may remain in memory after Stop, side-effect reconciliation and reservation release have completed.
- The supervisor sees the closed launch gate and returns the terminal no-spawn/quiescent state; the coordinator rejects the old callback because its lease was invalidated by the forced Stop/release path.
- The late callback cannot change the released reservation/outbox state and cannot trigger a new process.
- Added a regression for the full sequence Stop → side-effect absent → release → late complete_delivery. It must raise StaleLease with state unchanged and spawn count zero.
- Current outbox test source contains 60 unique methods. Source count only; no Python runtime pass is claimed.
