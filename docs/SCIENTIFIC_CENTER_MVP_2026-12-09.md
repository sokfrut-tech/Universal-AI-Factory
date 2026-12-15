# Scientific Center MVP (`FRA-251` + `FRA-252` Consolidation)

**Date:** 2026-12-09
**Project:** `UNIVERSAL_AI_FACTORY`
**Status:** IMPLEMENTED & TESTED LOCALLY (CI verification in progress via PR)

## Purpose

Consolidate the design concepts from `FRA-251` (contract consistency, event protocol, durable recovery) and `FRA-252` (Federated Query Intelligence) with existing `Universal-AI-Factory` modules into a working, zero-cost, 100% local end-to-end research pipeline backed by deterministic tests.

## Implemented Architecture

1. **Strict Task Evidence v1 Ledger Gate (`factory_runner/task_ledger.py`):**
   - Adds `VerificationContext` and wires `UPKB/tools/validate_task_evidence.py` into `append_event(...)`.
   - When `verification_context` or `require_v1_evidence=True` is supplied, `task.verification_passed` fails closed if the payload violates `UPKB/SCHEMA/task_verification_evidence.schema.json` or commit/host/check bindings, and `task.completed` rejects note-only legacy verifications.
   - Preserves byte-for-byte backward compatibility with existing historical journals and adds `audit_verification_status(snapshot)` (`v1_verified`, `verification_unproven`, `unverified`).

2. **Federated Read-Only Query Engine (`scientific_center/federated_query.py`):**
   - Queries UPKB indexes (`PROJECT_INDEX`, `DOCUMENT_INDEX`, `TASK_INDEX`, `RESEARCH_INDEX`, `CHECKPOINT_INDEX`) across three local deterministic adapters:
     - `sql_fts` (in-memory SQLite FTS5 `unicode61` with parameterized `LIKE` fallback);
     - `vector_tfidf` (pure stdlib TF-IDF cosine ranking);
     - `graph_links` (entity/dependency/evidence link expansion).
   - Enforces `allowed_projects` access control prior to indexing and again before returning results (fails closed when empty).
   - Merges rankings using Reciprocal Rank Fusion (`1 / (60 + rank)`), preserves SHA-256 source provenance, and degrades gracefully when individual adapters fail.

3. **8-Stage End-to-End Pipeline & CLI (`scientific_center/pipeline.py`, `scientific_center/cli.py`):**
   - Executes: query validation → federated search → hypothesis synthesis → Event Intelligence E0 experiment plan → isolated synthetic execution (`research/EVENT_INTELLIGENCE/e0_prototype`) → schema-validated Critic & Verification reports (`analyst != critic != verifier`) + `validate_task_evidence` v1 check → JSON/Markdown report output → hash-chained `task_ledger.jsonl` persistence and audit verification.

## Verification Commands

```bash
python -m unittest discover -s tests -p "test_*.py" -v
PYTHONPATH=research/EVENT_INTELLIGENCE/e0_prototype/src pytest research/EVENT_INTELLIGENCE/e0_prototype/tests -v
python UPKB/tools/validate_upkb.py
python -m unittest discover -s UPKB/tests -p "test_*.py" -v
python -m scientific_center.cli --query "task ledger evidence gate" --project UNIVERSAL_AI_FACTORY --output-dir /tmp/sc_mvp_out
```

## Boundaries

- **Default v1 mode:** zero external network calls and zero paid model/API usage; no automatic writes to `UPKB` or downstream project repositories.
- **Opt-in v2 mode:** requires an explicit observer run ID, explicit base/tested commit SHAs and read-only GitHub Actions credentials (or an injected read-only API client); it consumes trusted observer artifacts and writes only the local task ledger under the existing v2 gate.
- V2 is not enabled by default and is not live until the trusted evidence observer workflow is present on the repository default branch.
- All pipeline report and experiment outputs remain strictly scoped inside `output_dir`; the v2 coordinator's GitHub reads are external and separately controlled.
