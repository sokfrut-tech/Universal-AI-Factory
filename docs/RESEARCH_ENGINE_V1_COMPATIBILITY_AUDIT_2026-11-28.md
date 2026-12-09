# Research Engine v1 — compatibility audit

- **Date:** 2026-11-28
- **Status:** READ-ONLY SOURCE INSPECTION
- **Repository:** `sokfrut-tech/Universal-AI-Factory`
- **Inspected ref:** `main` at baseline commit `88c4ef20da973535fa3dbc536b2e221674d1322e`
- **Specification:** [RESEARCH_ENGINE_V1_SPEC_2026-11-28.md](RESEARCH_ENGINE_V1_SPEC_2026-11-28.md)
- **Execution boundary:** no files changed on main; no CI, tests, model calls, workflows, device operations or external dispatch were run.

## 1. Executive result

The current UPKB foundation is suitable for extending into Research Engine v1, but it does not yet implement the required research lifecycle or experiment ledger.

The safest first implementation slice is:
1. add an experiment record schema and index contract;
2. extend research records with claims/evidence and lifecycle metadata in a backward-compatible migration;
3. teach the existing UPKB validator to validate experiment records and research evidence references;
4. add positive/negative contract tests;
5. only after that, connect the local worker and agent exchange.

Do not start by enabling multi-agent dispatch or automatic adoption.

## 2. Compatibility findings

### F-01 — Research records are too shallow for claim-level evidence

**Evidence:** `UPKB/SCHEMA/research.schema.json` requires research_id, project_id, title, source, source_date, project_scope, summary, adoption_status and verification_status. Optional evidence is currently an array of strings. There is no structured claim identity, source type, version reference, per-claim verifier status, or lifecycle status.

**Impact:** a record can carry a summary and a list of links without proving which source supports which claim. The schema cannot reliably distinguish discovery from independent verification.

**Recommendation:** add structured `claims[]` and `sources[]` with stable IDs and explicit source/version metadata. Preserve existing required fields and provide a migration/default policy for legacy records. Do not silently interpret legacy evidence strings as independently verified claims.

### F-02 — Research index is currently empty in inspected main snapshot

**Evidence:** `UPKB/INDEX/RESEARCH_INDEX.json` at inspected ref has `records: []`.

**Impact:** no existing research record migration is needed in this snapshot, but the live branch must be rechecked immediately before implementation. This observation is tied to the inspected commit and may become stale.

**Recommendation:** retain the existing index envelope and populate it only with source-backed records after schema validation.

### F-03 — UPKB validator knows research but has no experiment support

**Evidence:** `UPKB/tools/validate_upkb.py` declares schema names document/checkpoint/environment/task/research/agent/pull_request/agent_report. Its index map includes RESEARCH_INDEX and TASK_INDEX but no EXPERIMENT_INDEX. It validates research records against the current research schema and checks project IDs/duplicate IDs, but does not validate claim-to-source references or experiment relationships.

**Impact:** an experiment schema/index could be added without being enforced by the current validation path unless the validator is extended.

**Recommendation:** add `experiment` to schema loading; add `EXPERIMENT_INDEX` to index loading and identity checks; validate each experiment schema, research_id foreign key, project consistency and artifact metadata. Add cross-reference validation for research claim evidence IDs.

### F-04 — Task lifecycle is not a research lifecycle

**Evidence:** `UPKB/SCHEMA/task.schema.json` has task statuses `active`, `pending`, `completed`, `blocked`, and evidence statuses `VERIFIED`, `REPORTED`, `PLANNED`, `UNKNOWN`.

**Impact:** these task states should not be overloaded with research stages such as CRITIQUE_PENDING, VERIFIED, BENCHMARKED or ADOPTION_REVIEW.

**Recommendation:** keep task status and evidence confidence separate. Add research lifecycle to research records only. Use task records to track work ownership and next actions, not to represent the candidate technology's verification maturity.

### F-05 — Environment registry is reusable, but artifact linkage needs a contract

**Evidence:** `UPKB/SCHEMA/environment.schema.json` records environment_id, project_id, host_type, purpose, status, dependencies and cleanup policy/status. It supports local, remote, android, docker and github-actions host types.

**Impact:** experiment records can reference environment_id rather than duplicating machine metadata. However, the experiment contract still needs exact model/runtime/dataset revisions and artifact hashes/locations.

**Recommendation:** reference environment_id and store experiment-specific pinned versions/configuration in the experiment record. Reuse the existing artifact conventions if present; do not assume that an environment record alone proves an experiment ran.

### F-06 — Local Ollama worker is a draft generator, not a workflow orchestrator

**Evidence:** `workers/local_ollama_worker/local_factory_worker.py`:
- defaults to loopback Ollama at `127.0.0.1:11434` and validates loopback URLs;
- checks model availability through `/api/tags`;
- sends non-streaming `/api/generate` requests with a 240-second urllib timeout;
- retries once without the `think` field only when HTTP 400 is returned;
- rejects responses shorter than 80 characters and marks output as LOCAL_OLLAMA_DRAFT;
- writes the report after generation returns successfully;
- discovers pending inbox tasks by checking whether a substantive report already exists.

**Impact:** the worker is appropriately bounded to local Ollama and explicitly draft-only. It does not provide a complete research state machine, cancellation protocol, durable execution ledger, total task deadline, independent review, or evidence validation. A timeout/transport error can leave the task without a report; a later scan can select it again. The current source inspection does not establish whether Ollama completed generation after a client-side timeout.

**Recommendation:** keep it as a bounded analyst adapter. Add explicit execution records, wall-clock deadline/cancellation semantics and reconciliation for ambiguous outcomes before automatic retry. Keep report writing idempotent and bind each report to a task/run ID and exact input hash. Do not treat timeout as proof of non-execution.

### F-07 — Existing validator provides a strong extension point

**Evidence:** `validate_upkb.py` uses Draft 2020-12 JSON Schema validation, a format checker, duplicate-ID checks and project foreign-key checks. UPKB bootstrap documentation records positive/negative contract testing and fail-closed context building.

**Impact:** Research Engine can add deterministic validation to existing infrastructure rather than creating a separate validator.

**Recommendation:** extend the current validator and its test suite. Keep invalid or ambiguous references as hard failures. Do not weaken existing schemas or context-builder security checks to accommodate new research fields.

## 3. Proposed first implementation slice

### Files likely in scope

- `UPKB/SCHEMA/research.schema.json` — backward-compatible structured claims/sources and lifecycle metadata.
- `UPKB/SCHEMA/experiment.schema.json` — new experiment contract.
- `UPKB/INDEX/EXPERIMENT_INDEX.json` — new index envelope.
- `UPKB/tools/validate_upkb.py` — load/validate experiment schema/index and cross-references.
- `UPKB/tests/test_upkb_validation.py` — schema/index/foreign-key negative cases.
- A focused research contract test file if the existing test layout benefits from separation.

Exact paths and migration details must be rechecked against the current branch immediately before implementation.

### Minimum negative tests

- duplicate research_id and experiment_id;
- unknown project_id;
- experiment referencing a missing research_id;
- experiment and research project_id mismatch;
- claim referencing a missing source/evidence ID;
- empty claim text or empty source locator;
- invalid lifecycle/confidence/adoption enum;
- malformed date-time and URI;
- missing artifact hash where the artifact is declared immutable;
- legacy research record remains valid during the compatibility window;
- unknown fields fail closed where the schema uses additionalProperties=false.

### Minimum positive tests

- legacy research record accepted unchanged during migration;
- new research record with multiple claims and sources accepted;
- experiment linked to a valid research record accepted;
- experiment referencing a registered environment accepted;
- VERIFIED claim requires evidence metadata and verifier outcome;
- REPORTED/UNKNOWN claim remains valid without being promoted to VERIFIED.

## 4. Risks to resolve before coding

1. **Schema compatibility:** decide whether to keep schema version 1.0.0 with optional fields or introduce an explicit record/schema version. Do not silently break existing records.
2. **Evidence semantics:** define what constitutes a primary source and whether evidence is a URL, repository path+commit, artifact ID, or multiple typed locators.
3. **Content integrity:** hashes must refer to fetched content/artifacts, not merely URLs. State when content could not be fetched.
4. **Agent independence:** establish a real second-agent response path before labeling a review independent.
5. **Timeout recovery:** define run IDs, attempt IDs, cancellation and reconciliation before retrying potentially ambiguous tasks.
6. **Artifact retention:** define where logs/artifacts live, access control, and retention without storing secrets or unnecessary user data.
7. **Current branch drift:** re-read main and the target feature branch before any implementation; this audit is a dated snapshot.

## 5. Verification performed

- Read repository tree and inspected the listed source files at main.
- Inspected current JSON schemas and validator implementation.
- Inspected worker timeout, retry, report-writing and pending-task selection paths.
- No tests were run.
- No Ollama request was made.
- No external agent was dispatched.
- No workflow was triggered.
- No Android device or PC environment was accessed.

## 6. Decision

**Status: READY FOR A SMALL SCHEMA/VALIDATOR IMPLEMENTATION PLAN; NOT READY FOR AUTOMATIC RESEARCH DISPATCH.**

The next safe engineering step is to design the backward-compatible research/experiment schema migration and its contract tests. Keep all live agent workflows, local worker runtime behavior, Jarvis code and production settings unchanged until separately reviewed and approved.
