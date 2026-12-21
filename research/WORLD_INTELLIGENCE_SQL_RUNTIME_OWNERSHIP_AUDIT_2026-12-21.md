# World Intelligence SQL Runtime Ownership Audit

**Date:** 2026-12-21  
**Audit status:** STATIC REVIEW COMPLETE / ARCHITECTURE DECISION OPEN  
**Target:** PR #61 HEAD `08860d984ed714121a276139d133821d9d1fd814`  
**SQL Core dependency:** PR #60 HEAD `a97a6b23abef7f07df9320768662d93806264703`  
**Scope:** `scientific_center/world_intelligence.py`, PR #61 migration `0006_world_intelligence_tables.sql`, and the joint PR #60 + #61 migration integration test.

## Executive finding

PR #61's migration `0006` correctly provisions project-scoped World Intelligence and Dual-Graph tables on top of SQL Core migrations `0001–0005`. However, the existing runtime classes `WorldKnowledgeStore` and `DualGraphMemory` still create and write older, standalone SQLite schemas with the same table names but incompatible required columns and semantics.

The current `UPKBSQLBridge` projects world assertions into SQL Core's `projects`, `research`, `sources`, `claims`, and `evidence` tables. It does not write into the four new `0006` tables.

This does **not** invalidate the migration-chain test. It means schema provisioning and runtime persistence integration are separate milestones. Do not describe the `0006` tables as the W0–W4 runtime source of truth until an adapter or explicit future-integration boundary is established.

## Evidence

### 1. `WorldKnowledgeStore` versus `world_assertions`

The standalone runtime DDL in `WorldKnowledgeStore._init_db()` creates `world_assertions` without `project_id`. Its `record()` insertion writes:

```sql
INSERT INTO world_assertions(
  assertion_id, subject, predicate, object_value, layer, status,
  knowledge_category, version, confidence, uncertainty, source,
  method, valid_time, observed_time, superseded_by, evidence_sha256
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
```

Migration `0006` defines `project_id TEXT NOT NULL REFERENCES projects(project_id)` on the same table. If the standalone class is pointed at a database where migration `0006` has already created that table, `CREATE TABLE IF NOT EXISTS` does not transform it, and `record()` omits the required `project_id`. The write therefore fails with a NOT NULL constraint unless the runtime API and insert are changed.

The current `WorldKnowledgeStore.record()` API has no mandatory `project_id` argument, so this is not a one-line column mapping: project scope needs to become part of the store contract.

### 2. `WorldKnowledgeStore` versus `world_events`

The standalone runtime creates `world_events` without `project_id`. Its `_append_event_tx()` inserts:

```sql
INSERT INTO world_events(
  sequence_no, event_id, event_type, actor_id, occurred_at,
  payload_json, previous_hash, event_hash
) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
```

Migration `0006` requires `project_id TEXT NOT NULL REFERENCES projects(project_id)`. The existing insert omits it. In addition, the current event-chain canonical material does not include project identity. A project-scoped design must define whether the event chain is global or per project and include the corresponding scope in hash material, replay, and verification consistently.

### 3. `DualGraphMemory` versus `asset_nodes` and `exploration_edges`

The standalone `asset_nodes` schema has `asset_key TEXT PRIMARY KEY`, `asset_type`, and `attributes_json`. The runtime upsert supplies only those three columns.

Migration `0006` instead requires `project_id`, uses composite primary key `(project_id, asset_key)`, and requires `updated_at`. An upsert without project ID and timestamp cannot satisfy this migrated schema.

The standalone `exploration_edges` insert supplies `task_id`, `action_hash`, `predicted_success`, `actual_success`, and `evidence_sha256`. Migration `0006` additionally requires `project_id` and `created_at`. The current runtime API has no project scope or timestamp parameter for this write.

### 4. Bridge and integration-test boundary

`UPKBSQLBridge.export_store_to_upkb()` writes the assertion projection to the PR #60 base tables `projects`, `research`, `sources`, `claims`, and `evidence`. The inspected method does not insert into `world_assertions`, `world_events`, `asset_nodes`, or `exploration_edges`.

The test `test_p0_b_real_pr60_migration_runner_plus_pr61_0006_integration` uses:
- one temporary SQL Core database for migrations `0001–0006` and the UPKB bridge;
- a separate `world.sqlite` database for `WorldKnowledgeStore`.

It proves the migration chain, bridge projection, integrity, and foreign keys. It does not prove that the W0–W4 runtime classes can use the project-scoped `0006` tables as their own storage.

## Focused SQLite incompatibility reproduction

A minimal in-memory SQLite reproduction was executed using the required columns/constraints from migration `0006` and the same column lists/parameter shapes used by the current runtime insert statements. The four operations failed independently:

| Runtime operation | Result against the migrated schema |
|---|---|
| `WorldKnowledgeStore.record()` assertion insert | `NOT NULL constraint failed: world_assertions.project_id` |
| `WorldKnowledgeStore._append_event_tx()` event insert | `NOT NULL constraint failed: world_events.project_id` |
| `DualGraphMemory.upsert_asset()` | `NOT NULL constraint failed: asset_nodes.project_id` |
| `DualGraphMemory.record_exploration()` | `NOT NULL constraint failed: exploration_edges.project_id` |

This focused reproducer used the schema constraints and SQL insert shapes inspected from the exact PR #61 source. It is not a full execution of the project test suite and does not change the conclusion that the current separate-database prototype is valid. It confirms that pointing the unchanged runtime writers at a database containing the project-scoped `0006` tables is incompatible.

## Risk classification

**Severity: P1 for a planned single-database runtime; informational/design boundary for the current two-database prototype.**

- If the intended architecture keeps the current separate `world.sqlite` store, this is a documentation and ownership boundary. The standalone runtime and UPKB SQL Core remain separate, with the bridge projecting selected data into the core tables.
- If the intended architecture is one SQL Core database for UPKB + World Intelligence + Dual Graph, the current classes are not schema-compatible. Reusing the same database path can cause runtime write failures because required project-scoped columns are omitted.

No claim is made that the current separate-database prototype is broken.

## Decision options

### Option A — explicitly defer runtime unification

Keep `WorldKnowledgeStore` and `DualGraphMemory` as standalone runtime stores for now. Document migration `0006` as provisioned schema for a future project-scoped adapter, not yet the authoritative runtime persistence layer. Keep the two-database integration test as a migration-and-projection test. This is the lowest-change path.

### Option B — implement project-scoped runtime adapters

Make project identity mandatory at the runtime boundary. Update store APIs, repository SQL, event-chain canonicalization, and bridge contracts to use the `0006` schema. Ensure World Intelligence event integrity is defined either per project or globally with explicit project binding. Update Dual Graph APIs to scope asset keys and exploration edges by project. Add tests against a real database produced by migrations `0001–0006`.

Do not let the runtime classes silently create fallback schemas with the same table names.

## Fail-closed prevention added in PR #61

PR #61 now adds `_reject_upkb_sql_core_connection()` in `scientific_center/world_intelligence.py`.

- Both `WorldKnowledgeStore._init_db()` and `DualGraphMemory._init_db()` call the guard after acquiring their write transaction and before creating any standalone tables.
- The guard rejects a database containing the SQL Core marker tables `projects` or `schema_migrations`, with a clear `RuntimeError` directing callers to a dedicated world-memory database or a project-scoped SQL adapter.
- The check occurs within `BEGIN IMMEDIATE`, so a concurrent migration cannot create the marker tables after the check but before the legacy table DDL in the same store initialization transaction.
- A regression test creates a minimal SQL Core-marked database and verifies both runtime constructors fail closed without creating their legacy table names.
- This is a prevention guard, not a repair/migration for databases already polluted by legacy W0/W4 tables. Such a database still needs an explicit, reviewed recovery/rename/migration before `0006` can be applied.
- A legacy standalone DB with no `projects` or `schema_migrations` marker cannot be identified as a future SQL Core database. Do not reuse the same database path for the standalone runtime and SQL Core bootstrap; retain separate database paths until an explicit adapter is implemented.

The new source/test changes are present at PR #61 head `0b037200416b9333fa1070fc327010db0ee6d636`. Their GitHub CI runs failed before any steps were recorded; the regression test has not yet been executed by CI.

## Required acceptance tests before Option B can be called complete

1. Apply the real PR #60 migrations `0001–0005`, followed by PR #61 migration `0006`, using the actual migration runner.
2. Insert a real project row; instantiate a project-scoped World Knowledge adapter on that same database.
3. Record an assertion and event; close and reopen the adapter; verify query, replay, append-only constraints, and hash-chain integrity.
4. Create two projects with overlapping subject/predicate/asset keys; prove reads, updates, and graph queries never cross project boundaries.
5. Exercise the Dual Graph asset upsert and exploration append against the migrated schema, including required timestamps and FK behavior.
6. Verify attestation export/read, idempotent retry, rollback on failure, and `integrity_check` + `foreign_key_check`.
7. If standalone SQLite databases are supported for upgrade, define and test an explicit data migration. Otherwise, detect the incompatible schema and fail closed with a clear migration-required error.

## Recommendation

Do not change runtime code until the intended storage ownership is selected. For the immediate PR #61 scope, Option A is the safer boundary: retain the existing tested standalone runtime, explicitly label `0006` as future project-scoped storage, and avoid a premature partial migration. Implement Option B as a separate, versioned integration task with a clear data migration and public acceptance tests.

**Current status:** STATIC AUDIT COMPLETE / OPTION A RECOMMENDED FOR THIS PR / OPTION B NOT IMPLEMENTED / NO RUNTIME UNIFICATION CLAIM.
