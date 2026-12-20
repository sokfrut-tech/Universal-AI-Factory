# Durable Dispatch Crash-Window and Worker Reconciliation Experiment — 2026-12-20

**Status:** deterministic research model; no production integration.
**Parent:** [PR #62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)

## Failure windows

A durable resource reservation and an OS process spawn cannot normally be committed in one atomic transaction. A coordinator may stop:
1. after writing a dispatch intent but before spawning;
2. after the supervisor starts a worker but before the coordinator records its identity;
3. while the supervisor is unavailable during recovery;
4. after a worker is adopted, when the observed process identity no longer matches the recorded identity;
5. after completion, when a stale coordinator tries to redispatch the terminal attempt.

## Model

Added a SQLite dispatch-intent ledger and an abstract supervisor:
- A task attempt is durably prepared with a unique fencing token and launch key.
- The coordinator records `launch_requested` before calling the supervisor.
- The supervisor's launch operation is idempotent by launch key; recovery first looks up that key and adopts an already-running worker instead of starting another.
- A supervisor result of `UNKNOWN` moves the attempt to `reconcile_required`; the coordinator does not launch a duplicate while process state is uncertain.
- Relaunch before a worker has been acknowledged is allowed only after the supervisor authoritatively reports `ABSENT`. If an acknowledged worker later becomes absent, the attempt is held for outcome reconciliation rather than blindly relaunched.
- Worker identity is the tuple (boot ID, PID, process start ticks), not PID alone.
- Terminal attempts cannot be redispatched or recovered as active.
- Completion checks both fencing token and exact recorded worker identity.

## Tests

Nine scenario-equivalent cases passed in a separate local Python harness implementing the same transition rules, including a new acknowledged-worker-disappeared case. The committed unittest module was authored but not executed directly from the repository runtime:
1. Crash after durable prepare, before spawn.
2. Crash after spawn, before coordinator acknowledgement; recovery adopts the same worker.
3. Supervisor unavailable; intent remains held for reconciliation.
4. Relaunch only after authoritative absence.
5. Process identity mismatch causes a hold, not an unsafe retry.
6. Old fencing token cannot complete a newer attempt.
7. Wrong process identity cannot complete.
8. Completed attempt cannot be redispatched.\n9. A previously acknowledged worker that is now absent is held for outcome reconciliation and is not blindly relaunched.

## Interpretation and limits

The key contract is **idempotent launch by stable launch key plus authoritative lookup**. If the real supervisor cannot guarantee these semantics, the coordinator must keep the attempt in an uncertain/reconciliation state rather than assume that a missing acknowledgement means the worker did not start.

This model's `FakeSupervisor` is an in-memory deterministic stand-in. It does not launch OS processes, survive its own restart, prove exactly-once execution, handle multi-host partitions, or validate PID/start-time semantics on Linux/Windows/Android. The test named "crash" recreates the coordinator and reopens SQLite; it is not an OS process-kill/power-loss test. A production integration needs a real host supervisor/service manager with durable launch identity and authoritative process enumeration.

No production executor changes or new dependencies are proposed. The committed tests are standalone and are not part of UPKB CI. The harness run is not evidence that the committed test file itself executed.

## Reproduction

```bash
python -m unittest -v test_dispatch_crash_recovery.py
```


## Mapping to the current Factory architecture

A read-only inspection of PR #61's branch `feat/world-intelligence-w0-w1-and-artex-audit-2026-12-17` found:
- `factory_runner/isolated_executor.py` invokes the verification command synchronously with `subprocess.run(..., timeout=...)` inside a disposable workspace. It documents that OS/container network namespace enforcement is a separate review boundary. In the inspected implementation there is no durable launch key, worker identity record or supervisor reconciliation protocol.
- `factory_runner/task_ledger.py` is explicitly a storage-only append-only task journal with one-writer lock semantics. It does not own process spawning or worker lifecycle.

This separation is appropriate: the research coordinator must not be silently inserted into the Task Ledger or treated as a security sandbox. If Factory later adopts asynchronous durable workers, the dispatch/supervisor contract should be a separate component with explicit ownership and tests. The present synchronous executor may not need this machinery unless execution is moved across a restart boundary.

These observations are from the PR #61 branch snapshot, not a fresh main-branch integration audit. No PR #61 files were changed.
