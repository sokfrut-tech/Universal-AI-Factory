# Attempt-Scoped Resource Reservation and Release-Race Experiment — 2026-12-20

**Status:** isolated research prototype; no production integration.
**Parent:** [PR #62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)

## Risk being tested

When a worker lease expires, the old worker may still be running. Releasing its CPU, memory or provider reservation at lease expiry can over-admit new work. A late completion or duplicate termination callback must not release a newer attempt's resources or decrement counters twice.

## Prototype

Added a thread-safe reservation ledger:
- Every reservation is uniquely scoped to task ID + attempt ID + fencing token.
- Reserve and release update CPU, memory and provider counters under one lock.
- Release verifies the owning attempt and is idempotent.
- Lease expiry fences the attempt but does not release capacity.
- Capacity is released only after confirmed worker termination (or a valid completion).
- A retry receives a new reservation identity; stale callbacks refer only to the old identity.

## Tests

Five local tests passed:
1. Lease expiry retains resources until termination confirmation.
2. Old attempt release cannot decrement the new attempt's reservation.
3. Sixteen simultaneous release contenders produce exactly one successful release and fifteen idempotent no-ops; counters finish at zero.
4. Attempt-owner mismatch cannot release resources.
5. Provider capacity is reserved independently per attempt.

## Interpretation and limitations

This validates the in-process locking/idempotency contract under a threaded race test. It does **not** prove distributed atomicity, crash recovery, durable reservation reconstruction, exactly-once worker termination, or correctness across multiple coordinator processes. A production implementation would need a durable transactional ledger (or an equivalent compare-and-set / unique-key protocol), recovery reconciliation and worker fencing across process restarts.

No changes to the production executor or its reservation logic are proposed from this prototype alone.

## Reproduction

```bash
python -m unittest -v test_attempt_reservation_ledger.py
```

Local authoring-environment result: **5 tests passed**. This standalone test file is not part of UPKB CI.
