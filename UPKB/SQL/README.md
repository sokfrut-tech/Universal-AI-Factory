# UPKB SQL Core v1

This directory defines the normalized SQLite persistence layer for the existing file-backed UPKB. It does not replace the current JSON indexes, evidence artifacts, Task Ledger contract, or Scientific Center pipeline in this migration.

## Design
- SQLite is the first local-first runtime; PostgreSQL remains a future adapter, not a second source of truth.
- Foreign keys are mandatory. The runner enables them per connection.
- JSON columns are validated with SQLite `json_valid`; the runner checks JSON1 support before applying migrations.
- Evidence is source-linked and confidence is separate from lifecycle state.
- The five numbered migrations create 19 tables; each migration and its SHA-256 journal row are committed atomically under `BEGIN IMMEDIATE`. The migration journal is re-read only after acquiring the write reservation, so concurrent bootstraps serialize instead of racing on the same version.
- Applied migrations are immutable: checksum drift or missing historical migration files fail closed.
- SQL statements are parsed with SQLite's statement parser, including multi-statement trigger bodies.
- Task events are append-only and hash-linked. Existing `factory_runner/task_ledger.py` remains authoritative for its current JSONL format until a separately reviewed adapter/migration exists.
- Binary artifacts stay outside SQLite; only URI, digest, size and metadata are stored.
- No secrets or raw credentials may be stored.

## Tables
`projects`, `repositories`, `agents`, `sessions`, `tasks`, `task_events`, `decisions`, `research`, `sources`, `claims`, `evidence`, `experiments`, `artifacts`, `checkpoints`, `entity_links`, `project_repositories`, `legacy_records`, `schema_migrations`, `access_audit_log`.

## Create the local project database

From a clean checkout, first inspect the import plan without creating a database:

```bash
python -m UPKB.SQL.bootstrap --root . --db ./data/upkb.sqlite
```

When the plan is acceptable, create the database and import the checked-in indexes:

```bash
python -m UPKB.SQL.bootstrap --root . --db ./data/upkb.sqlite --apply
```

If the database already exists, bootstrap requires a separate, non-existing backup destination before it will apply:

```bash
python -m UPKB.SQL.bootstrap --root . --db ./data/upkb.sqlite --apply --backup-before-apply ./backups/upkb-before.sqlite
```

The SQLite file is local runtime state and is intentionally not committed to Git. CI only tests disposable databases; it does not provision a production database.

## Apply migrations
From repository root:

```bash
python -m UPKB.SQL.migrate --db ./data/upkb.sqlite
python -m unittest UPKB.tests.test_sql_migrations UPKB.tests.test_sql_import UPKB.tests.test_sql_reader UPKB.tests.test_scientific_center_sql_adapter -v
python -m UPKB.SQL.import_legacy --root . --db /tmp/upkb-import-dry-run.sqlite
python -m unittest UPKB.tests.test_sql_reader -v
```

The runner creates parent directories, enables foreign keys, validates JSON support, applies pending files in lexical order, and stores checksums. Re-running it is idempotent. The legacy importer defaults to dry-run and reports source hashes, record counts and normalized projections without creating a database or writing rows. Only the explicit `--apply` flag writes data. The importer normalizes projects, shared repository links, agents, document/research sources, tasks, research records and project checkpoints. It also normalizes only explicitly structured `research.claims[]` entries, their nested `evidence[]` records and `EXPERIMENT_INDEX.json` records. It never promotes free-text research summaries or legacy `research.evidence` URI lists into verified claims. Missing claim status defaults to `unverified`; evidence defaults to `UNVERIFIED`/`context`; experiments default to `planned`. Project-to-task/research/checkpoint/claim/experiment graph links are created, and every index record remains verbatim in the append-only `legacy_records` archive. Task status is a current-state projection only: no synthetic task event history is generated. The current checked-in legacy indexes contain no structured claim/evidence objects and no experiment records, so the real-index import correctly produces zero rows in those three tables; fixture tests prove that explicit structured records are normalized when supplied.

## Read-only project queries

Agents and the Scientific Center can use `UPKB.SQL.query.ProjectKnowledgeReader` to retrieve a bounded project context or search within one authorized project. The reader requires a non-empty `allowed_projects` set, opens SQLite with `mode=ro`, enables `query_only`, uses parameterized SQL and refuses cross-project requests. It exposes no arbitrary SQL execution or write methods. Example:

```python
from UPKB.SQL.query import ProjectKnowledgeReader

reader = ProjectKnowledgeReader("./data/upkb.sqlite", allowed_projects={"UNIVERSAL_AI_FACTORY"})
context = reader.get_project_context("UNIVERSAL_AI_FACTORY", limit=20)
hits = reader.search_project("UNIVERSAL_AI_FACTORY", "task evidence", limit=10)
```

Scientific Center now has an optional, feature-flagged read-only adapter for this seam. It is disabled by default; existing JSON retrieval (sql_fts, vector_tfidf, graph_links) remains active and unchanged. Enable it only by setting PipelineConfig.sql_reader_enabled=True and PipelineConfig.sql_database_path to an existing migrated database. If the configured database is missing or unreadable, the SQL adapter is reported as degraded and JSON retrieval continues. SQL hits are merged into the existing RRF ranking, deduplicated against same-project JSON records, and project-scoped before scoring. The SQL hit's source_sha256 is a canonical row-snapshot fingerprint, not a hash of the SQLite database file (WAL sidecars may be present).

## Project access audit

Use `AuditedProjectKnowledgeService` as the application boundary for project reads. It requires an explicit actor identity and kind, delegates to the existing allowlisted read-only reader, and records allowed, denied and failed context/search requests. The audit writer stores a SHA-256 of search text rather than the raw query, serializes writes under `BEGIN IMMEDIATE`, and maintains a previous-hash/event-hash chain. The audit table has append-only update/delete triggers. The audit writer refuses to create a database or operate on a symlink. This is a local service seam for a future MCP/API adapter; it does not expose a network listener or grant provider access.

## Verified backup and restore

Use the online backup API so committed WAL content is included in a consistent snapshot:

```bash
python -m UPKB.SQL.backup backup --db ./data/upkb.sqlite --output ./backups/upkb.sqlite
python -m UPKB.SQL.backup restore --backup ./backups/upkb.sqlite --db ./data/upkb-restored.sqlite
```

Both operations run SQLite `integrity_check` and `foreign_key_check`, require a recorded UPKB migration history, stage the output in the destination directory and publish it atomically. Restore never overwrites an existing destination unless `--overwrite` is supplied. The module does not run automatically and no production database is created by CI; tests use disposable temporary databases.

## Deliberate non-goals in v1
- No automatic import of stale or unverified JSON records.
- No automatic writes from agents or production workflows.
- No replacement of UPKB indexes or current task ledger.
- No PostgreSQL service provisioning or network listener.
- No secrets, provider tokens, or personal data.

## Next integration gates
1. Populate claim/evidence/experiment rows only when authoritative structured source records exist; do not infer missing claims from summaries or free-text references.
2. Complete SQL/JSON parity and failure-mode validation for the optional Scientific Center adapter; the runtime remains opt-in.
3. Add MCP/API transport around the audited service, with transport-level authentication, authorization and request throttling.
4. Add an explicitly opt-in write adapter only after parity and concurrency tests.
5. Verify backup/restore and corruption recovery before using the DB as production authority.
