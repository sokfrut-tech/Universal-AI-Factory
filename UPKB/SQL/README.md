# UPKB SQL Core v1

This directory defines the normalized SQLite persistence layer for the existing file-backed UPKB. It does not replace the current JSON indexes, evidence artifacts, Task Ledger contract, or Scientific Center pipeline in this migration.

## Design
- SQLite is the first local-first runtime; PostgreSQL remains a future adapter, not a second source of truth.
- Foreign keys are mandatory. The runner enables them per connection.
- JSON columns are validated with SQLite `json_valid`; the runner checks JSON1 support before applying migrations.
- Evidence is source-linked and confidence is separate from lifecycle state.
- Each numbered migration and its SHA-256 journal row are committed atomically under `BEGIN IMMEDIATE`.
- Applied migrations are immutable: checksum drift or missing historical migration files fail closed.
- SQL statements are parsed with SQLite's statement parser, including multi-statement trigger bodies.
- Task events are append-only and hash-linked. Existing `factory_runner/task_ledger.py` remains authoritative for its current JSONL format until a separately reviewed adapter/migration exists.
- Binary artifacts stay outside SQLite; only URI, digest, size and metadata are stored.
- No secrets or raw credentials may be stored.

## Tables
`projects`, `repositories`, `agents`, `sessions`, `tasks`, `task_events`, `decisions`, `research`, `sources`, `claims`, `evidence`, `experiments`, `artifacts`, `checkpoints`, `entity_links`, `schema_migrations`.

## Apply migrations
From repository root:

```bash
python -m UPKB.SQL.migrate --db ./data/upkb.sqlite
python -m unittest UPKB.tests.test_sql_migrations -v
```

The runner creates parent directories, enables foreign keys, validates JSON support, applies pending files in lexical order, and stores checksums. Re-running it is idempotent. It does not import historical project data.

## Deliberate non-goals in v1
- No automatic import of stale or unverified JSON records.
- No automatic writes from agents or production workflows.
- No replacement of UPKB indexes or current task ledger.
- No PostgreSQL service provisioning or network listener.
- No secrets, provider tokens, or personal data.

## Next integration gates
1. Add a migration runner with checksum verification and transaction rollback.
2. Add import/export adapters for current UPKB JSON indexes with provenance-preserving dry-run.
3. Add repository/task/evidence query APIs and project-level access-control tests.
4. Add a read-only compatibility view for current Scientific Center search.
5. Add an explicitly opt-in write adapter only after parity and concurrency tests.
6. Verify backup/restore and corruption recovery before using the DB as production authority.
