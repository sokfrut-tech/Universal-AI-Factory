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
- Relaunch is allowed only after the supervisor authoritatively reports `ABSENT`.
- Worker identity is the tuple (boot ID, PID, process start ticks), not PID alone.
- Terminal attempts cannot be redispatched or recovered as active.
- Completion checks both fencing token and exact recorded worker identity.

## Tests

Eight local deterministic tests passed:
1. Crash after durable prepare, before spawn.
2. Crash after spawn, before coordinator acknowledgement; recovery adopts the same worker.
3. Supervisor unavailable; intent remains held for reconciliation.
4. Relaunch only after authoritative absence.
5. Process identity mismatch causes a hold, not an unsafe retry.
6. Old fencing token cannot complete a newer attempt.
7. Wrong process identity cannot complete.
8. Completed attempt cannot be redispatched.

## Interpretation and limits

The key contract is **idempotent launch by stable launch key plus authoritative lookup**. If the real supervisor cannot guarantee these semantics, the coordinator must keep the attempt in an uncertain/reconciliation state rather than assume that a missing acknowledgement means the worker did not start.

This model's `FakeSupervisor` is an in-memory deterministic stand-in. It does not launch OS processes, survive its own restart, prove exactly-once execution, handle multi-host partitions, or validate PID/start-time semantics on Linux/Windows/Android. The test named "crash" recreates the coordinator and reopens SQLite; it is not an OS process-kill/power-loss test. A production integration needs a real host supervisor/service manager with durable launch identity and authoritative process enumeration.

No production executor changes or new dependencies are proposed. Tests are standalone and are not part of UPKB CI.

## Reproduction

```bash
python -m unittest -v test_dispatch_crash_recovery.py
```
