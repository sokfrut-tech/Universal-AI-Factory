# Desktop Operator durable event journal and recovery model — 0.1

Date: 2026-12-21  
Status: research-only SQLite prototype; no production adoption.

## 1. Purpose

Test whether admission, attempt fencing, reservation ownership, supervisor/worker identity, side-effect reconciliation and event history can survive process restart without splitting state from its audit record.

This is a local, single-host SQLite model. It is not a distributed coordinator, a real process supervisor, or a certification of power-loss durability.

## 2. Transaction boundary

Each state-changing operation uses a new SQLite connection and BEGIN IMMEDIATE. The following changes occur in the same transaction:
- the materialized attempt/reservation state transition;
- the immutable event row;
- the event sequence and hash-chain head;
- the resulting materialized-state digest in the journal head;
- an immutability trigger for event rows and a pre-write check that the current materialized state/head still agree.

A transaction commits all of these or none. SQLite is configured for WAL mode and synchronous=FULL; actual durability still depends on the OS, filesystem, storage device, controller and their flush guarantees.

## 3. Journal envelope and integrity

Every committed event has:
- monotonically increasing database sequence;
- unique event_id;
- closed event type;
- canonical JSON payload;
- SHA-256 payload digest;
- previous event hash;
- digest of the resulting materialized state;
- event hash binding sequence, event ID/type, payload digest, state digest and predecessor hash.

Exact duplicate event ID + event type + canonical payload returns the original sequence. Reusing the ID with different content fails closed.

The materialized-state digest covers ordered rows from task_fences, attempts and reservations. Integrity verification checks:
- contiguous event sequence;
- canonical payload encoding and event envelope agreement;
- payload digests and complete hash chain;
- journal-head sequence/hash;
- current materialized state against the last committed state digest;
- pre-write checks for state/head mismatch, event count mismatch and tail/head mismatch.

An external head receipt (sequence, event_hash, state_digest) can be retained separately and supplied during verification. Without an out-of-band anchor, an attacker with write access to the whole database could rewrite the events, materialized tables and local head consistently. The hash chain is tamper-evident against partial/accidental edits, not a signature or a tamper-proof ledger.

Evidence references are opaque identifiers. The prototype does not fetch or hash the evidence objects themselves, verify signatures, establish issuer authenticity or prove that a reference points to truthful evidence.

## 4. Attempt and reservation rules

- Fencing token must be a positive integer and strictly increase for each task.
- A task can have at most one held reservation in this store.
- Worker start is bound to a host-trusted supervisor ID, supervisor epoch and opaque worker identity.
- Quiescence must match that exact supervisor, epoch and worker identity.
- A reservation cannot be released until worker quiescence is confirmed and the side-effect outcome is independently reported as absent or present.
- Unknown keeps the reservation held; later trusted evidence may refine unknown to a known outcome.
- A new attempt is admitted only after the prior reservation is released and side-effect absence is established.
- If the side effect is present, worker resources can be released after quiescence, but automatic retry of the same task is blocked.
- If admission committed but no worker was spawned, a trusted supervisor can record worker_not_spawned for the exact attempt. A later worker_started is rejected. An independent side-effect-absence result is still required before reservation release and retry.

The trusted identity sets are supplied by the host. This prototype does not establish how the host loads or protects them.

## 5. Recovery and race experiments

The test suite includes:
- close/reopen reconstruction of active attempt and reservation state;
- coordinator restart after the supervisor started a worker but before the worker_started journal entry was committed; simulated supervisor-registry lookup re-adopts the exact process identity;
- worker_started transaction committed but acknowledgement lost; exact replay returns the original event sequence without duplicating the journal entry;
- abrupt child-process exit after all SQL mutations but before commit: both state and event remain absent after reopen;
- abrupt child-process exit immediately after commit but before the caller receives acknowledgement: state and event survive, and replay with the same event ID returns the original sequence without duplication;
- concurrent duplicate admissions using separate SQLite connections;
- concurrent old-reservation release versus new-attempt admission;
- restart after admission but before worker launch, supervisor-confirmed no-spawn recovery, and rejection of a late worker start;
- immutable-event triggers and refusal to absorb a materialized-state edit into a later event;
- worker identity/supervisor epoch mismatches and two independent supervisors bound to different tasks;
- unknown/present/absent side-effect transitions;
- hash-chain, tail-deletion and materialized-state tampering checks.

The crash tests use child processes terminating via os._exit, not a physical power cut or storage-controller fault. The admission/release race test uses concurrent threads and distinct per-operation SQLite connections in one process. It demonstrates SQLite transaction serialization for this local model, not multi-host coordination or distributed fencing.

## 6. Executable prototype

- prototype/python/desktop_operator_durable_store.py
- prototype/python/test_desktop_operator_durable_store.py

Standard library only. No desktop automation packages, external services or new runtime dependency.

Verification performed locally on Python 3.13.5 / SQLite 3.46.1:
- py_compile of the implementation and test module — passed.
- unittest — 20 tests passed.
- Repeated the 19-test suite five additional fresh runs — all passed (100 further test-case executions).

GitHub Actions has not yet independently confirmed these tests. The repository's recent workflow jobs have failed before executing steps (runner startup returned no steps); such runs are not source-test results.

## 7. Known limitations / production gates

Not implemented or proven:
- OS-specific authenticated worker identity (Windows Job Object/process handle, Linux pidfd/cgroup/systemd, macOS process-group/launchd contract, Android restrictions).
- actual process-tree termination, descendant containment, worker heartbeat transport or supervisor failover;
- a durable, idempotent launch-intent/outbox keyed by launch ID and a supervisor API that can query/re-adopt a process after coordinator restart; the current recovery test uses a simulated external supervisor registry;
- multiple hosts, network partitions, distributed consensus or cross-host reservation fencing;
- outbox delivery, consumer offsets, exactly-once external side effects or external provider reconciliation;
- power-loss/storage-controller fault injection and filesystem guarantees;
- signatures, trusted key rotation/revocation, evidence-object hashing and external head-anchor management;
- capacity limits across tasks, CPU/memory overcommit policy, deadlines, cancellation propagation and quota arbitration;
- database migration/backup/restore/compaction policy and long-running journal performance;
- proof that a trusted supervisor's worker_not_spawned assertion is truthful or that a delayed spawn cannot occur outside the enforced adapter protocol.

Decision: useful as a bounded recovery reference and test fixture. It is not ready to replace Factory's ledger/coordinator or to own real worker processes.


## 8. Side-effect verification ordering

The store now rejects `record_side_effect_reconciliation` until the attempt has a verified quiescence record. This applies both to a real worker and to the `worker_not_spawned` recovery path, where the supervisor has confirmed that no worker was launched.

Why this order matters:

1. A verifier checks that an external side effect is absent.
2. The worker is still running and may perform the side effect after the check.
3. The coordinator later observes quiescence and could incorrectly treat the old absence result as current, release the reservation and admit a retry.

The pre-quiescence result is therefore not accepted into durable state. The worker must first be confirmed quiescent; only then can the trusted verifier record `absent`, `present` or `unknown`. Unknown still blocks release. A later authoritative absence result can resolve unknown; a known outcome cannot be silently changed to its opposite.

The same order is enforced in the trace checker: premature `verifier_side_effect_absent/present` events receive `E_SIDE_EFFECT_CHECK_BEFORE_QUIESCENCE`.

This closes a stale-evidence window in the local coordinator model, but it does not prove that a remote asynchronous provider cannot complete an already accepted request after the worker exits. A production verifier must query the authoritative provider using a stable operation or idempotency identifier and account for delayed completion.

Regression coverage:
- SQLite: reject side-effect evidence before quiescence; accept it after quiescence.
- Trace: reject premature side-effect evidence; retain the valid post-quiescence path.
- Corpus: DO-007 reordered; DO-019 and DO-023 updated; DO-041 added.


## 9. Latest local verification after evidence-ordering fix

On Python 3.13.5 / SQLite 3.46.1, the local recovery prototype and its 20-case test module passed py_compile and unittest. The 20-test suite then passed five additional consecutive full runs (100 further test-case executions).

The local verification copy was updated to include the same current side-effect-before-quiescence rejection rule and matching 20 test scenarios. It was not verified byte-for-byte identical to the latest GitHub blobs. GitHub Actions remains NOT_RUN where the job ends before any step executes; a successful CI result is still outstanding.
