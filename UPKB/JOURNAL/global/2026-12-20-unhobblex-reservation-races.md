# UPKB Research Checkpoint — Attempt-scoped reservation release races — 2026-12-20

- **Research ID:** `UNHOBBLEX-ADAPTIVE-EXECUTION-001`
- **Parent PR:** [#62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)
- **Branch:** `research/unhobblex-adaptive-execution-2026-12-20`

Added a thread-safe in-process reservation ledger with unique reservation identity per task/attempt/fencing token. Reservation release verifies attempt ownership and is idempotent under a lock. Lease expiry fences the attempt but retains CPU/memory/provider reservations until worker termination is explicitly confirmed. A retry gets a new reservation ID.

Five local tests passed, including a 16-thread concurrent duplicate-release race: exactly one caller released the reservation, 15 received already-released, and all resource counters returned to zero. Also tested stale attempt release after a new attempt acquired resources, owner mismatch, provider capacity and expiry retention.

Important limit: this is an in-process lock model, not proof of distributed atomicity, durable coordinator recovery or multi-process correctness. Production needs transactional persistence / compare-and-set, fencing across restart and reconciliation. No production executor changes.

Evidence:
- `research/UNHOBBLEX/ATTEMPT_SCOPED_RESERVATION_RACE_EXPERIMENT_2026-12-20.md`
- `research/UNHOBBLEX/simulator/attempt_reservation_ledger.py`
- `research/UNHOBBLEX/simulator/test_attempt_reservation_ledger.py`

Next: model coordinator restart with an old worker still alive, durable reservation reconstruction and stale completion after a new attempt has completed.


## Prior UPKB CI result

Run [50614745076](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/50614745076) for the preceding head `c20182898873c66c3e33fa1e0375885346c40e84` completed successfully. It validates indexes, checkpoint context packets and schema/context/Ollama mock contracts; it does not execute this checkpoint's standalone threaded reservation tests.
