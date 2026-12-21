# Factory DST Harness — Integrated Attempt/Reservation/Outbox Research Experiment

**Date:** 2026-12-21  
**Status:** isolated research prototype; not production code  
**Parent:** [PR #62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)  
**Specification:** [FACTORY_DST_SPEC_0.1.md](FACTORY_DST_SPEC_0.1.md)

## 1. Purpose

Implement the first executable research slice for the Factory DST v0.1 design: atomic task-attempt admission, resource reservation, durable dispatch intent, attempt-scoped compare-and-swap transitions, durable fake-supervisor launch history, and recovery after lost acknowledgements.

This is a new isolated harness. It does not modify or replace `factory_runner/task_ledger.py`, `factory_runner/isolated_executor.py`, FEX, AIFL, or any production executor.

## 2. Components

- `factory_dst_harness.py` — a standard-library Python research model.
- `test_factory_dst_harness.py` — deterministic, threaded, and multiprocess tests.

The operational control store uses one local SQLite file for:
- immutable attempt rows with unique attempt numbers and fencing generations;
- resource reservations;
- dispatch outbox rows and lease generations;
- append-only attempt events protected by SQLite update/delete triggers and a SHA-256 hash chain;
- a durable logical-effect idempotency-key registry that checks the same key is not reused for a different effect digest.

The fake supervisor uses a separate SQLite file to model the external process authority. It stores one durable row per launch key, retains terminal launch outcomes, returns the same record for same-key/same-digest requests, and rejects same-key/different-digest requests. A missing row is `NEVER_SEEN`; an unavailable supervisor is `UNKNOWN`.

The coordinator claims and commits an outbox lease before calling the supervisor. When recording the supervisor response, it checks that the original outbox owner and lease generation still match. A stale coordinator response cannot advance the attempt after a newer lease has been claimed.

## 3. Executed tests

The harness contains 24 unittest cases covering:

1. Atomic creation of attempt + reservation + dispatch intent.
2. Idempotent duplicate submission and conflicting submission-key reuse.
3. Capacity rejection without partial rows.
4. One active attempt per task.
5. Expired outbox lease reclamation with a higher lease generation.
6. Competing threads cannot both claim the same unexpired outbox row.
7. Competing spawned OS processes cannot both claim the same outbox row.
8. Two concurrent submissions with the same idempotency key create exactly one attempt/reservation.
9. A stale coordinator's response is rejected after its outbox lease is replaced.
10. A coordinator process exits after admission commit but before returning an acknowledgement; reopening the database recovers the committed attempt, reservation, and pending outbox row.
11. Coordinator restart after supervisor launch but before acknowledgement adopts the existing worker record.
12. A worker that finishes before acknowledgement is found through its durable terminal receipt, not misclassified as never launched.
13. Confirmed termination produces a durable terminal tombstone and releases resource occupancy.
14. Supervisor `UNKNOWN` leaves the attempt in reconciliation and holds its reservation.
15. Same launch key/same digest is idempotent; same key/different digest is rejected.
16. Logical-effect idempotency keys remain stable across attempts and cannot be reused with a different effect digest.
17. Missing effect key/digest is rejected for idempotent effects.
18. Stale fencing tokens cannot record supervisor observations.
19. Attempt event hash-chain verification and append-only enforcement.
20. Same seeded event schedule produces the same trace digest.

The tests were executed with Python 3.13 using:

```bash
python -m py_compile factory_dst_harness.py test_factory_dst_harness.py
python -W error::ResourceWarning -m unittest -v
```

**Observed result:** 24/24 tests passed. The full suite then passed three additional consecutive quiet runs, also with `ResourceWarning` promoted to errors. `compileall` also completed successfully. No test result from GitHub Actions is claimed in this report.

## 4. Important properties demonstrated by this model

- Attempt + reservation + outbox are committed in one SQLite transaction.
- Fencing generation and attempt identity are separate from logical-effect idempotency identity.
- Launch identity is per attempt; external-effect idempotency identity is per logical side effect and can be preserved across attempts.
- Launch-key terminal records prevent a completed worker from being silently launched again under the same key.
- `UNKNOWN` does not authorize relaunch.
- Resource occupancy is released only after an authoritative terminal supervisor receipt. If effect outcome is unknown, the task remains `reconcile_required`, even though the worker's resource reservation can be released after confirmed termination.
- Replaced outbox lease generations fence late responses from old coordinators.

## 5. Limits — no stronger claim is intended

- This is a separate research model, not shared production transition code. The current production executor is synchronous; no production async supervisor has been introduced.
- `FakeSupervisor` does not launch OS processes, inspect process trees, survive loss of its own registry, or validate Windows/Linux/Android supervisor APIs.
- The multiprocess tests exercise two local processes against one SQLite database file on one host. They do not prove multi-host coordination, network-partition behavior, distributed consensus, power-loss durability under hardware faults, or correctness on network filesystems.
- The process-exit test models a coordinator exiting after the admission method committed and closed its connection but before acknowledgement. It does not kill a process during an open transaction or test torn writes.
- The deterministic event loop proves deterministic scheduling/trace behavior for its own small event sequence. It is not yet a full DST driver that automatically injects D00–D18 faults through all coordinator and supervisor transitions.
- The full D00–D18 matrix is not complete. Cancellation/termination races, DB corruption recovery, provider response cassettes, real SIGKILL at each commit boundary, and OS supervisor adapters remain future work.
- The logical-effect registry is a simplified research contract. A production adapter must scope idempotency keys to the provider/account/capability semantics and prove the provider actually honors deduplication. No exactly-once external side-effect guarantee is made.
- The test module is not yet included in GitHub Actions. Its local pass result is separate from UPKB CI; the recent UPKB jobs have missing step/log records and remain unverified.

## 6. Next work

1. Add the harness tests to an explicit CI job, once runner/job-log availability is understood.
2. Add fault hooks before/after each SQLite commit and prove rollback vs committed-state recovery.
3. Drive D00–D18 through the integrated harness, including cancellation, heartbeat/expiry, result persistence, and termination races.
4. Add invariant checks for capacity conservation, active-attempt uniqueness, lease ownership, terminal immutability, reservation/result consistency, and event-chain verification after every scenario.
5. Only after the model is stable, consider adapting the exact transition functions into a shared coordinator module; do not copy this model into production as-is.

No existing simulator was modified. No production code, `main`, SQL Core PR #60, World Intelligence PR #61, Task Ledger, or synchronous executor was changed.


## Source snapshot identity

The exact local source snapshot used for the reported runs is available as the attached archive `factory_dst_research_2026-12-21.zip`. The archive contains the harness, test module and this experiment report. The source and test modules are attached to this conversation for download; they are not yet tracked as executable files in PR #62. The PR contains this evidence report only.

SHA-256:
- `factory_dst_harness.py`: `af79a06302dc17c35e7438b435de64c99506aeb91cfba8bed14508473ae8f874`
- `test_factory_dst_harness.py`: `7864e096613a1ea83d97153a531e3aedc2b02ee9ac26b8b1b4057ce8d8f87c02`
- `FACTORY_DST_HARNESS_EXPERIMENT_2026-12-21.md`: `5395f34f775ad15dd9375d8c41fbe33c796bb21ff9b862218ee9aed9f6782649`
- Archive `factory_dst_research_2026-12-21.zip`: `45351a0006cbcc47d97d609101673b31257946001ada38525ccf2c92759a2981`
