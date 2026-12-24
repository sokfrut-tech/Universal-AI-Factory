# W5-S2 — Evidence & Experiment Design: Design Decisions and Acceptance Matrix

**Status:** `S2-A_IN_REVIEW / S2-B_PENDING / ZERO_EXECUTION / ZERO_AUTHORITATIVE_UPKB_WRITES`  
**Date:** 2026-12-24  
**Baseline:** `main@cd33b018317f2cce48d92bec10141d24c1f724a3` (after PR #70 `W5-S1` merge & green post-merge CI)  
**Parent Contract Freeze:** `docs/W5_S0_CONTRACT_FREEZE_2026-12-24.md`

---

## 1. Two-PR Delivery Sequence & Trust Boundaries

`W5-S2` implements the proposal-only **Evidence & Experiment Design** layer in **two sequential, independently audited PRs** to preserve strict trust boundaries between source provenance (`S2-A`) and experiment specification (`S2-B`):

1. **PR 1 — `W5-S2-A` (`EvidenceRouter`):**
   - Inputs: validated `ResearchTask` v1, validated `HypothesisSet` v1, and explicitly supplied in-memory source & evidence candidates.
   - Output: validated `EvidenceBundle` v1 (`factory.w5.evidence-bundle@1`) strictly conforming to the frozen W5-S0 JSON Schema (`additionalProperties: false`).
   - Verified before merge: `S2-01`–`S2-08`, `S2-13`, `S2-14`, `S2-16`–`S2-18`.
2. **PR 2 — `W5-S2-B` (`ExperimentScheduler` — started ONLY after `S2-A` audit & merge):**
   - Inputs: validated `ResearchTask` v1, validated `HypothesisSet` v1, and validated `EvidenceBundle` v1.
   - Output: validated `ExperimentSpec` v1 (`factory.w5.experiment-spec@1`) strictly conforming to the frozen W5-S0 JSON Schema (`additionalProperties: false`).
   - Verified before merge: `S2-09`–`S2-12`, `S2-15` (atomic rollback across `EvidenceRouter` → `ExperimentScheduler` on failure), plus end-to-end `S2-01`–`S2-18` conformance.

### Strict Prohibitions Across All of `W5-S2`
- **NO** modifications to frozen `UPKB/SCHEMA/w5/*.schema.json` or `UPKB/tools/validate_w5_contracts.py`.
- **NO** experiment execution (`W5-S3` requires separate sandbox approval).
- **NO** shell invocation, arbitrary Python execution, or network/web crawling.
- **NO** writes to authoritative UPKB (`0001–0006`), Task Ledger, or `world_events`.
- **NO** new SQL migrations or authoritative tables.
- **NO** change to `PipelineConfig.evidence_mode` default (`"v1"` remains offline default).
- **NO** direct state-machine commits (only the orchestrator commits transitions; `S2` components return proposal artifacts only and cannot transition a task to `RUNNING`, `VERIFIED`, or `PUBLISHED`).
- **NO** automatic promotion of hypotheses to facts and **NO** model optimization or promotion.

---

## 2. Locked Design Decisions (`S2-05`, `S2-06`, `S2-12`)

Because both frozen contracts (`evidence_bundle.schema.json` and `experiment_spec.schema.json`) enforce `additionalProperties: false`, **no new fields are added to the JSON contracts**. Policy metadata lives strictly in internal typed registries and validators, while policy/algorithm versions are bound into `provenance_digest`.

### 2.1 `S2-05` — Versioned License & Source Policy Registry (`license-policy:v1`)
- Every source in `EvidenceBundle.sources[]` carries `license_id` (`string | null` in schema). Presence of `license_id` never implies admissibility.
- **Fail-closed rules enforced by `EvidenceRouter`:**
  1. `license_id is None`, empty/whitespace, ambiguous, or absent from the versioned internal registry → **REJECT** (`PermissionError`).
  2. Each registry entry records:
     - `license_id`: exact canonical SPDX identifier or explicit `LicenseRef-*` ID,
     - `decision`: `"ALLOW"` or `"DENY"`,
     - `allowed_uses`: non-empty tuple of permitted usage scopes (e.g., `"research_analysis"`, `"citation_excerpt"`, `"derivative_summary"`),
     - `redistribution_constraints`: explicit constraint tags,
     - `policy_version`: `"license-policy:v1"`.
  3. Any `DENY` / revoked / restricted license (e.g., `Proprietary`, `ALL-RIGHTS-RESERVED`, `AGPL-3.0-only`, `SSPL-1.0`, `LicenseRef-Restricted-NoAI`, `LicenseRef-Revoked`) → **REJECT**.
  4. If a candidate carries a `document_license_id` (extracted from document header/metadata) that conflicts with `license_id` → **REJECT** (`license_policy_conflict`).
  5. If a candidate requests a `required_use` outside `entry.allowed_uses` → **REJECT**.
  6. Content integrity (`content_sha256`) and URI reachability NEVER substitute for license admissibility.
  7. Both `license_policy_version` and the canonical SHA-256 digest of the active registry rules are included in the internal provenance input hashed into `EvidenceBundle.provenance_digest`.

### 2.2 `S2-06` — Source Independence & `origin:v1` Fingerprinting
- Uses ONLY the frozen `EvidenceBundle` fields: `sources[].independence_group_id`, `independence_groups[].group_id`, `independence_groups[].origin_fingerprint`, and `independence_groups[].source_ids`.
- **Normalization algorithm (`origin:v1`):**
  1. Compute a canonical internal `canonical_origin_identity` object based on upstream provenance (never raw mirror URL alone):
     - **Scientific paper (`doi`):** normalized lowercase DOI (`doi:` / `https://doi.org/` stripped).
     - **Preprint (`preprint`):** canonical repository prefix (e.g., `arxiv`), normalized base identifier, and version (if specified).
     - **Git repository (`git`):** canonical repository identity + normalized artifact path + immutable revision commit SHA.
     - **Dataset (`dataset`):** canonical publisher + dataset identifier + dataset version.
     - **File / artifact (`file`):** established upstream publisher/origin + immutable artifact identifier.
     - **Mirror (`mirror`):** resolves to the canonical upstream origin identity (never the mirror hostname/URL).
  2. Compute:
     `origin_fingerprint = "origin:v1:" + SHA256(canonical_json(canonical_origin_identity))`
  3. **Conservative `content_sha256` fallback:**
     - When upstream origin is unknown, `canonical_origin_identity` binds `{"algorithm": "origin:v1", "kind": "content_sha256_fallback", "content_sha256": <sha256>}` so byte-identical copies collapse into a single `independence_group` rather than masquerading as independent corroboration.
     - If an unknown-origin source is byte-identical (`content_sha256`) to a known-origin source in the same bundle, it is conservatively merged into that known source's `origin_fingerprint`.
     - If two byte-identical sources claim contradictory known upstream origins, routing **fails closed**.
     - Sources with distinct origins and distinct content hashes are **never** merged based on weak lexical or topical similarity.
  4. **Structural invariants verified before emitting `EvidenceBundle`:**
     - Every `source_id` appears in **exactly one** group.
     - `sources[].independence_group_id` matches that group's `group_id`.
     - `source_ids` contains no duplicates and no unknown references.
     - Equal `origin_fingerprint` values are never split across multiple groups; distinct fingerprints are never merged.
     - `origin:v1` version and normalized per-source fingerprints are hashed into `provenance_digest`.
- **Epistemic boundary:** `origin_fingerprint` measures shared provenance only; it does not establish truth or scientific validity.

### 2.3 `S2-12` — Static Fail-Closed Tool Allowlist (Specified Here, Implemented in `S2-B`)
- `ExperimentScheduler` (PR `W5-S2-B`) validates `allowlisted_tool_id` against a static internal registry (never loaded from network, never dynamically mutated, never executing tools in `S2`):
  - Internal entry fields: `tool_id`, `version`, `code_revision` (40-hex commit SHA), `status` (`"ACTIVE"` required), `capabilities`, closed `parameter_schema` (`additionalProperties: false`), `limits` (`max_wall_seconds`, `max_memory_mb`, `max_cost_usd`), `deterministic` (`bool`).
  - Exact `tool_id` match required (no wildcards, no fuzzy resolution).
  - Tool limits MUST NOT exceed `ResearchTask.budget` limits.
  - Rejects shell commands, arbitrary Python code, executable paths, or remote callback URLs in parameters.
  - Emits ONLY `allowlisted_tool_id` inside the frozen `ExperimentSpec` contract (`protocol.steps` remain descriptive strings, never executable shell instructions).

---

## 3. Acceptance Matrix (`S2-01` – `S2-18`)

| ID | Check | Required Behavior | Delivery Slice |
|---|---|---|---|
| `S2-01` | Input contracts | Accept only validated `ResearchTask` v1 + `HypothesisSet` v1 bound to the same task & project | `S2-A` & `S2-B` |
| `S2-02` | Project isolation | Any cross-project source or mismatched `project_id` fails closed (`PermissionError`) | `S2-A` & `S2-B` |
| `S2-03` | Source integrity | Missing/invalid 64-hex `content_sha256`/`artifact_sha256` or byte-digest mismatch fails closed | `S2-A` |
| `S2-04` | Freshness | Expired source or future-skewed timestamp relative to `assembled_at` fails closed | `S2-A` |
| `S2-05` | License policy | `null`, blank, unknown, denied, or conflicting license fails closed against `license-policy:v1` | `S2-A` |
| `S2-06` | Independence | Mirrors and byte-identical copies collapse into one `origin:v1` `independence_group` | `S2-A` |
| `S2-07` | Referential integrity | All `source_id`, `evidence_id`, `group_id`, and `hypothesis_id` references resolve bidirectionally | `S2-A` |
| `S2-08` | Provenance | `EvidenceBundle.provenance_digest` is deterministic and binds inputs + policy/normalizer versions | `S2-A` |
| `S2-09` | Experiment controls | Missing/empty controls fail closed; `ExperimentSpec` not created | `S2-B` |
| `S2-10` | Metrics | Missing `primary: true` metric fails closed | `S2-B` |
| `S2-11` | Budget | `ExperimentSpec.budget` exceeding `ResearchTask.budget` fails closed | `S2-B` |
| `S2-12` | Tool allowlist | Unknown/inactive/unversioned tool or disallowed params fail closed; zero tool calls | `S2-B` |
| `S2-13` | Idempotency | Identical replay returns stored record with zero duplicates | `S2-A` & `S2-B` |
| `S2-14` | Conflict handling | Same `idempotency_key` with altered payload fails closed (`idempotency_key_conflict`) | `S2-A` & `S2-B` |
| `S2-15` | Atomicity | Failure in `ExperimentScheduler` after `EvidenceRouter` rolls back atomically (0 partial records) | `S2-B` |
| `S2-16` | Read-only boundary | Authoritative UPKB (`0001–0006`), SQL migrations, Task Ledger, and `evidence_mode="v1"` untouched | `S2-A` & `S2-B` |
| `S2-17` | State machine | Neither component can commit `RUNNING` or `VERIFIED`; returns proposal artifact only | `S2-A` & `S2-B` |
| `S2-18` | Reproducibility | Identical inputs + seed + explicit timestamp yield identical JSON and digests | `S2-A` & `S2-B` |
