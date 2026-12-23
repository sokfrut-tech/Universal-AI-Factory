# UPKB Research Checkpoint — Durable reservation recovery across coordinator restart — 2026-12-20

- **Research ID:** `UNHOBBLEX-ADAPTIVE-EXECUTION-001`
- **Parent PR:** [#62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)
- **Branch:** `research/unhobblex-adaptive-execution-2026-12-20`

Added an SQLite-backed reservation store. Each mutation uses `BEGIN IMMEDIATE`; held reservation rows are the source of truth for CPU, memory and provider usage. A partial unique index allows at most one held attempt per task. Lease expiry marks the attempt `lease_expired` but retains the reservation. Only exact reservation ID + fencing token + confirmed termination releases it. Completion is rejected after expiry. New store instances reopen the same DB and reconstruct held capacity.

Six local tests passed:
- New store instance reconstructs held reservations.
- Expiry retains resources until termination confirmation.
- Stale old attempt cannot release new attempt's reservation.
- 12 concurrent termination confirmations on separate SQLite connections produce exactly one release and 11 idempotent no-ops.
- Retry is blocked until old worker termination.
- Invalid capacities rejected.

Scope limitation: simulated restart means a second store/coordinator instance opening the same SQLite file, not an actual process kill or power-loss test. SQLite is not distributed consensus; no multiple-host/network partition proof, worker process supervision or filesystem fault injection. No production executor changes.

Evidence:
- `research/UNHOBBLEX/DURABLE_RESERVATION_RECOVERY_EXPERIMENT_2026-12-20.md`
- `research/UNHOBBLEX/simulator/durable_reservation_store.py`
- `research/UNHOBBLEX/simulator/test_durable_reservation_store.py`

Next: test crash windows between worker spawn, durable reservation commit, worker heartbeat and termination confirmation; define reconciliation of unknown workers after restart.
