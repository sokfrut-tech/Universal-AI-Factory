# Research Engine v1 — Phase 1 implementation checkpoint

- **Date:** 2026-11-28
- **Status:** IMPLEMENTED IN FEATURE BRANCH / NOT MERGED
- **Branch:** `docs/research-engine-v1-spec-2026-11-28`
- **Base:** `main@88c4ef20da973535fa3dbc536b2e221674d1322e`
- **Scope:** UPKB research/experiment schemas, indexes, deterministic cross-reference validation and contract tests.
- **Not performed:** no CI/workflow dispatch, no test execution, no model invocation, no agent dispatch, no Android/PC runtime operations, no merge.

## 1. Changes recorded

1. Extended `UPKB/SCHEMA/research.schema.json` while retaining the legacy required fields and accepting legacy research records.
2. Added typed `sources[]` and claim-level `claims[]`, including evidence references, confidence, and verifier identity/status.
3. Added a research lifecycle enum that remains separate from task status and evidence confidence.
4. Added `UPKB/SCHEMA/experiment.schema.json` with baseline, hypothesis, pinned source revisions, environment reference, status, timestamps, metrics, repetitions and artifact SHA-256.
5. Added conditional timestamp requirements for RUNNING and terminal experiment states.
6. Added `UPKB/INDEX/EXPERIMENT_INDEX.json` and registered it in `UPKB/INDEX/MASTER_INDEX.json`.
7. Updated `UPKB/INDEX/RESEARCH_INDEX.json` metadata to document compatibility and evidence semantics.
8. Extended `UPKB/tools/validate_upkb.py` to validate experiment records, unique IDs, project IDs, research/environment foreign keys, claim-to-source references and independent verifier identity.
9. Added schema and integration contract tests in `UPKB/tests/test_upkb_validation.py`.

## 2. Safety and compatibility decisions

- Legacy research records without structured claims/sources remain valid.
- A claim marked `independent_pass` must include at least one evidence reference and a verifier identity.
- If analyst identity is known, verifier identity must be different.
- A research record using the new `lifecycle_status: VERIFIED` must contain claims and all claims must pass independent verification.
- Experiment records must reference an existing research record and use the same project ID.
- Optional environment references must resolve to an existing environment in the same project.
- No existing research records were rewritten or fabricated; the research index remains empty until source-backed records are added.
- No live agent dispatch or worker behavior was changed.

## 3. Contract tests added

Schema tests cover:
- legacy research compatibility;
- typed source and claim records;
- malformed hashes and invalid lifecycle values;
- valid planned experiment;
- invalid artifact hash and missing terminal timestamp;
- independent verification requiring evidence and verifier metadata.

Validator integration tests cover:
- experiment referencing a missing research record;
- claim referencing a missing source;
- same agent incorrectly presented as independent verifier.

## 4. Verification status

**Tests were added but not executed.** No CI run was started. This checkpoint is not a PASS report.

Before merge, run the focused UPKB test suite and validator in an approved environment, inspect all failures, and review the full branch diff. Do not merge based solely on the existence of these tests or schemas.

## 5. Next stage

1. Run static/schema and focused contract tests when explicitly approved.
2. Review migration behavior against any research records added since the base snapshot.
3. Add source-backed seed research records only after each source/version is checked.
4. Then proceed to the local analyst adapter with run IDs, deadline handling and ambiguous-outcome reconciliation. Keep critic/verifier dispatch disabled until a real independent response path is proven.
