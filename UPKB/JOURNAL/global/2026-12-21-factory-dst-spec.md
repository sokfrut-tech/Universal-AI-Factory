# UPKB Research Checkpoint — Factory DST specification v0.1 — 2026-12-21

- **Research ID:** `FACTORY-DST-001`
- **Parent PR:** [#62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)
- **Branch:** `research/unhobblex-adaptive-execution-2026-12-20`
- **Specification:** [FACTORY_DST_SPEC_0.1.md](../../../../research/UNHOBBLEX/FACTORY_DST_SPEC_0.1.md)
- **Initial spec commit:** `a295640106cfcab990d9db80577db1e03afe289e`  
**Latest spec amendment:** `1bac80e72b84d5f8ce659f800f7e78d107df32ff`

## Findings from source audit

Read-only review of PR #62 head `9515f1625a61b08d7624a8b8b12048d593d247fc` found:

1. `test_dispatch_crash_recovery.py` invokes `FakeSupervisor.terminate()`, but the current fake supervisor has no such method. Direct execution of that scenario will fail with `AttributeError`; this is static source evidence, not a local test execution.
2. The fake supervisor returns `ABSENT` whenever there is no currently running worker. It has no durable launch tombstone or terminal result, and `launch()` can reuse the same key after prior worker exit. This conflates NEVER_SEEN with not-running and can permit duplicate process/effect execution after a lost acknowledgement.
3. `DispatchLedger.set_state()` has no expected-state predicate/transition table. `dispatch()` ignores the result of its `launch_requested` update before calling the external supervisor. `complete()` does a read then a separate update rather than one CAS.
4. `prepare()` uses one row per task and `INSERT OR REPLACE`, so a new attempt overwrites terminal history.
5. The durable reservation store has no integrated proof-carrying completion contract tying release to exact supervisor terminal receipt/process identity.
6. UPKB validation does not run standalone `research/UNHOBBLEX/simulator/test_*.py` tests. The latest push run for the reviewed head, [50624445585](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/50624445585), failed but exposes `steps=null`; log download returns `BlobNotFound`. No source-level diagnosis can be claimed from that runner failure.

## Design decisions for the research spec

- Distinguish supervisor states `NEVER_SEEN`, `STARTING`, `RUNNING`, durable terminal success/failure, `TERMINATED_CONFIRMED`, and `UNKNOWN`. Lack of a live process is not proof that a launch key was never used.
- Use durable launch identity + request digest. Same key/same digest returns the same record even after exit; same key/different digest is a conflict. If the supervisor cannot prove history, return UNKNOWN and fail closed.
- Preserve immutable attempt history; every transition CAS includes task ID, attempt ID, fencing generation and expected state.
- Commit attempt + reservation + dispatch outbox in one local SQLite transaction; invoke supervisor/provider only after the commit and outside the database transaction.
- Release resource occupancy only after authoritative process-tree termination/completion. Keep the task in reconciliation when external side-effect outcome is unknown; resource release and retry eligibility are separate decisions.
- Keep Task Ledger as its existing append-only task/evidence contract; keep process/attempt state in a separate operational domain. Do not dual-write duplicate state across JSONL and SQLite without a single owner and reconciliation protocol.
- DST must eventually execute the same shared domain transition functions as the real coordinator. Deterministic simulation alone does not prove OS thread scheduling, process-crash, power-loss, or real supervisor correctness.
- SQLite WAL is single-host only and must not be presented as distributed consensus.

## Research basis

Primary sources reviewed 2026-12-21:
- FoundationDB deterministic simulated execution and single-threaded cluster simulation: https://apple.github.io/foundationdb/testing
- TigerBeetle VOPR seeded clock/network/disk fault injection, exact replay and invariant checking: https://github.com/tigerbeetle/tigerbeetle/blob/main/docs/internals/vopr.md
- SQLite atomic transaction guarantee: https://www.sqlite.org/transactional.html
- SQLite WAL same-host limitation and multi-database atomicity caveat: https://www.sqlite.org/wal.html
- DST boundary trade-offs, dated 2026-11-17: https://martinfowler.com/articles/deterministic-simulation-testing.html

## Next step

Implement only an integrated research harness after reviewing this spec:
1. One SQLite research store containing immutable attempts, resource reservations and dispatch outbox.
2. Durable FakeSupervisor launch registry with NEVER_SEEN vs terminal outcomes and request-digest conflicts.
3. CAS transition API shared by simulation and intended runtime.
4. Deterministic event loop and trace replay for D00–D10; then D11–D18 cancellation, termination, expiry and recovery races.
5. Separate real multi-connection/multiprocess tests and later host-supervisor adapter tests.

No production executor, main, SQL Core PR #60, World Intelligence PR #61, Task Ledger or FEX/AIFL runtime was modified. Only the research specification was added to PR #62; no simulator code or tests were changed in this checkpoint.


## Key-scope clarification — 2026-12-21

- `launch_key` is per worker attempt and remains stable only while recovering that same attempt. Its supervisor tombstone/terminal record must outlive the full recovery/replay horizon; missing history means `UNKNOWN`, never `NEVER_SEEN`.
- External-effect idempotency key is per logical side effect and must remain stable across retries/attempts of that same effect. It must not be derived from `attempt_id` or `launch_key`.
- A launch request digest must bind the worker payload, capability/implementation version and relevant effect/resource contract. Reusing the same launch key with a different digest is a conflict.


## UPKB validation attempts after index updates — 2026-12-21

The following push-triggered UPKB validation runs were observed on the research branch:
- [50811598185](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/50811598185) for index commit `690970d8d9209d960fbca48d7436998d00e30e7b`
- [50811808839](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/50811808839) for index commit `df890c059007b81c20b68b3d26e5686829dc815d`
- [50811832444](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/50811832444) for current HEAD `9405da36d7b69f636f216e37175bb8b56cd246a9`

All three runs ended with failure, but their sole `validate` job has `steps=null`; fetching each job log returns `BlobNotFound`. Therefore the failure cannot be attributed to index/schema/content checks. Both updated index files were successfully parsed as JSON and the expected records were read back, but full UPKB schema validation remains unverified. No retry was initiated because the available evidence points to missing job records/logs rather than a source-level diagnostic.
