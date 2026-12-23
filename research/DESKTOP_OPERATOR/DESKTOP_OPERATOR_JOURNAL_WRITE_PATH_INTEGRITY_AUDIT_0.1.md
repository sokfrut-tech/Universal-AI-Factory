# Desktop Operator journal write-path integrity audit — 0.1

Date: 2026-12-22
Scope: static source review of the research-only SQLite coordinator store at the PR #63 head. No implementation change and no runtime test.

## Finding

The store has two different integrity-check depths:

- SQLiteCoordinatorStore.__init__() calls verify_integrity(), which walks the complete event sequence, validates canonical payloads and payload hashes, checks every predecessor link, recomputes each event hash, and compares the journal head and materialized-state digest. It can also compare the head against an optional out-of-band expected_head.
- Each later _write() transaction calls _assert_current_head_tx(). That preflight checks the current materialized-state digest, event count versus head sequence, and the final event hash versus the stored head. It does not re-walk historical event rows or recompute the full predecessor chain and payload digests.

The schema also creates UPDATE/DELETE triggers for event immutability. Those triggers protect ordinary SQL writes while they remain installed; they are not an authorization boundary against a principal that can alter the database schema or file.

## Consequence and scope

If a database-file writer can bypass/drop the immutability triggers and alter a non-tail historical event after a store instance has already completed initialization, the next _write() preflight may not detect that historical edit when event count, tail/head, and materialized state remain unchanged. The write path can append a new event. A subsequent full verify_integrity() will detect the broken historical payload/hash chain.

This is a conditional integrity-detection gap, not evidence of a remotely exploitable vulnerability or of a normal store API bypass. It requires direct database-level mutation beyond the intended API. The current design document already states that a principal able to rewrite the whole database can rewrite the local head consistently unless an external head anchor is retained.

## Required distinction

- Full-chain verification on open: implemented.
- Shallow consistency preflight before each transaction: implemented.
- Full-chain verification before every append: not implemented.
- Out-of-band head anchoring: supported as an optional verification input, not automatically provisioned or persisted by this prototype.
- Cryptographic authenticity of events or evidence issuers: not implemented.

## Recommended conformance cases (designed, not executed)

1. Open a store and complete initialization verification.
2. Through a separate connection, drop the event immutability trigger and alter a non-tail event payload without changing the tail, event count, journal head, or materialized tables.
3. Attempt a normal state-changing store operation.
4. Record whether the operation is allowed to append and whether full verification then rejects the chain.
5. Repeat with an external expected-head anchor and confirm that rewriting the local journal/head cannot silently replace the anchor.
6. Confirm that ordinary API-level UPDATE/DELETE attempts remain rejected while triggers are intact.

The design decision depends on the threat model. If arbitrary local database writers are in scope, the coordinator should fail closed on detected chain damage before further appends and rely on a separately protected head anchor for rollback/rewrite detection. If the database file and schema are within the trusted computing base, document that assumption and preserve startup verification plus filesystem/process access controls; avoid claiming the hash chain is tamper-proof.

## Evidence reviewed

- research/DESKTOP_OPERATOR/prototype/python/desktop_operator_durable_store.py — _assert_current_head_tx, _write, verify_integrity.
- research/DESKTOP_OPERATOR/DESKTOP_OPERATOR_DURABLE_EVENT_JOURNAL_AND_RECOVERY_0.1.md — transaction boundary, integrity claims, and explicit external-anchor limitation.
- Current source review only. No Python compile, unit test, mutation experiment, production code change, database migration, or main-branch change.
