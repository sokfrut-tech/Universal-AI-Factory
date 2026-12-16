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
`projects`, `repositories`, `agents`, `sessions`, `tasks`, `task_events`, `decisions`, `research`, `sources`, `claims`, `evidence`, `experiments`, `artifacts`, `checkpoints`, `entity_links`, `project_repositories`, `legacy_records`, `schema_migrations`.

## Apply migrations
From repository root:

```bash
python -m UPKB.SQL.migrate --db ./data/upkb.sqlite
python -m unittest UPKB.tests.test_sql_migrations UPKB.tests.test_sql_import -v
python -m UPKB.SQL.import_legacy --root . --db /tmp/upkb-import-dry-run.sqlite
```

The runner creates parent directories, enables foreign keys, validates JSON support, applies pending files in lexical order, and stores checksums. Re-running it is idempotent. The legacy importer defaults to dry-run and reports source hashes, record counts and normalized projections without creating a database or writing rows. Only the explicit `--apply` flag writes data. The current import slice normalizes projects, shared repository links, agents, document/research sources, tasks, research records and project checkpoints. It builds project-to-task/research/checkpoint graph links and preserves every index record verbatim in the append-only `legacy_records` archive. Task status is a current-state projection only: no synthetic task event history is generated.

## Deliberate non-goals in v1
- No automatic import of stale or unverified JSON records.
- No automatic writes from agents or production workflows.
- No replacement of UPKB indexes or current task ledger.
- No PostgreSQL service provisioning or network listener.
- No secrets, provider tokens, or personal data.

## Next integration gates
1. Normalize claim-level evidence and experiments without weakening independent verification requirements.
2. Add query APIs and project-level access-control tests.
3. Add a read-only compatibility view for current Scientific Center search.
4. Add an explicitly opt-in write adapter only after parity and concurrency tests.
5. Verify backup/restore and corruption recovery before using the DB as production authority.
