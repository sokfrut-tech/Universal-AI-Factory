# Durable Reservation Recovery Across Coordinator Restart — 2026-12-20

**Status:** isolated SQLite research prototype; no production integration.
**Parent:** [PR #62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)

## Risk being tested

A coordinator restart must not forget resource reservations while an old worker may still be alive. A new coordinator instance must reconstruct held CPU, memory and provider usage from durable state. An expired lease fences the old attempt, but resources remain reserved until worker termination is confirmed. A stale callback must not release a newer attempt's reservation.

## Prototype

Added `DurableReservationStore`, using SQLite transactions with `BEGIN IMMEDIATE`:
- Reservation rows are uniquely keyed by reservation ID and fencing token.
- A partial unique index permits at most one held attempt per task.
- CPU, memory and provider usage are derived from held rows, not process-local counters.
- Lease expiry changes worker state to `lease_expired` but leaves reservation state held.
- Termination confirmation releases only the exact reservation/token and is idempotent.
- Completion is accepted only for a still-running, unexpired attempt.
- New coordinator instances reopen the same DB and reconstruct resource usage.

## Tests

Six local tests passed:
1. A second store instance reconstructs a held reservation after simulated coordinator restart.
2. Lease expiry retains resources until termination confirmation.
3. A stale old attempt cannot release a newer attempt after retry.
4. Twelve concurrent termination confirmations through separate SQLite connections yield exactly one release and eleven idempotent no-ops.
5. A retry cannot start while the old attempt's reservation remains held.
6. Invalid capacities are rejected.

## Interpretation and limitations

This tests durable state reconstruction across new store instances and SQLite transaction serialization. It does **not** simulate an OS process kill, power loss, filesystem corruption, multiple hosts, network partitions, clock skew, worker process supervision or external resource release. SQLite is a single-host durability model, not a distributed coordinator solution. A production design would need a transactional durable store appropriate to deployment, worker fencing that survives restart, reconciliation of workers that may still be alive, and careful handling of ambiguous termination.

No production executor changes or dependencies are proposed.

## Reproduction

```bash
python -m unittest -v test_durable_reservation_store.py
```

Local authoring-environment result: **6 tests passed**. The UPKB CI workflow does not yet execute this standalone simulator test file.
