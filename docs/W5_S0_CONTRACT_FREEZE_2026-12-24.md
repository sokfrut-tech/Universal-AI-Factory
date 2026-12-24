# W5-S0 — Contract Freeze (Design / Schema Only)

**Status:** `CONTRACT_FREEZE_IN_REVIEW / NO_RUNTIME_CODE / NOT_PRODUCTION`  
**Date:** 2026-12-24  
**Baseline:** `main@f8431641e6bc11e88928bafbd2b1907d45235eb0` (after PR #68 closing prerequisite gates `G0–G4 = PASS`)  
**Parent Spec:** `docs/W5_VERIFIED_COGNITIVE_INTEGRATION_SPEC_2026-12-23.md`

## 1. Strict Scope Boundary

This document and its accompanying schemas freeze the **W5-S0** data contracts, state transition table, trust boundaries, field mappings, and fail-closed acceptance criteria.

**Explicitly excluded from W5-S0:**
- Zero runtime code for Research Planner, Hypothesis Engine, Evidence Router, Experiment Scheduler, Execution Adapter, Independent Critic, Verification Gate, Knowledge Publisher, or Learning Gate.
- Zero new SQL migrations or database tables (existing UPKB SQL Core migrations `0001`–`0006` remain authoritative and unchanged).
- Zero changes to `PipelineConfig.evidence_mode` default (`"v1"` remains default offline mode).
- Zero writes to authoritative UPKB, zero model downloads, and zero model promotion activation.

## 2. Frozen Contract Inventory (Draft 2020-12, Fail-Closed)

All nine W5 contracts are versioned JSON objects validated against Draft 2020-12 JSON Schemas under `UPKB/SCHEMA/w5/`. Every schema enforces `additionalProperties: false` so unknown fields fail closed unless a new versioned contract revision is introduced.

| Contract | Contract ID | Schema Path | Producer |
|---|---|---|---|
| `ResearchTask` | `factory.w5.research-task@1` | `UPKB/SCHEMA/w5/research_task.schema.json` | Research Planner |
| `HypothesisSet` | `factory.w5.hypothesis-set@1` | `UPKB/SCHEMA/w5/hypothesis_set.schema.json` | Hypothesis Engine |
| `EvidenceBundle` | `factory.w5.evidence-bundle@1` | `UPKB/SCHEMA/w5/evidence_bundle.schema.json` | Evidence Router |
| `ExperimentSpec` | `factory.w5.experiment-spec@1` | `UPKB/SCHEMA/w5/experiment_spec.schema.json` | Experiment Scheduler |
| `ExecutionReceipt` | `factory.w5.execution-receipt@1` | `UPKB/SCHEMA/w5/execution_receipt.schema.json` | Execution Adapter |
| `CriticReport` | `factory.w5.critic-report@1` | `UPKB/SCHEMA/w5/critic_report.schema.json` | Independent Critic |
| `VerificationAttestation` | `factory.w5.verification-attestation@1` | `UPKB/SCHEMA/w5/verification_attestation.schema.json` | Verification Gate |
| `KnowledgeWriteProposal` | `factory.w5.knowledge-write-proposal@1` | `UPKB/SCHEMA/w5/knowledge_write_proposal.schema.json` | Knowledge Publisher |
| `PromotionRequest` | `factory.w5.promotion-request@1` | `UPKB/SCHEMA/w5/promotion_request.schema.json` | Learning Gate |

**Canonical content addressing & pure contract validation layer:**
- Every contract digest is `sha256(canonical_json(payload).encode("utf-8"))` using `sort_keys=True, separators=(",", ":"), ensure_ascii=False`.
- A valid SHA-256 digest proves byte identity only; it never substitutes for cryptographic signature authentication or scientific validity.
- Because JSON Schema alone cannot enforce cross-array referential integrity or numeric comparisons across sibling fields, W5-S0 includes a pure, stateless, zero-side-effect contract validator in `UPKB/tools/validate_w5_contracts.py` (`validate_w5_contract`, `require_valid_w5_contract`). It executes **no W5 runtime logic, no DB writes, and no network/tool calls**, and enforces the following mandatory cross-field invariants fail-closed:
  1. **`ResearchTask`:** `project_id` MUST be present in `scope.allowed_projects`; `success_criteria[].criterion_id` unique; timezone-aware `created_at`.
  2. **`HypothesisSet`:** at least **2** distinct competing hypotheses (`minItems: 2`); unique `hypothesis_id`, `null_hypothesis_id`, `falsifier_id`; zero ID overlap between hypotheses and null hypotheses; every `falsifiers[].target_hypothesis_id` MUST reference an existing `hypothesis_id`; strict `epistemic_status` ↔ `knowledge_category` mapping (`inferred` → `hypothesis`, `predicted`/`counterfactual` → `prediction`).
  3. **`EvidenceBundle`:** unique `source_id`, `evidence_id`, `group_id`; every `evidence_items[].source_id` MUST exist in `sources`; every `sources[].independence_group_id` MUST exist in `independence_groups`; every `independence_groups[].source_ids[]` MUST exist in `sources`; and every `source_id` MUST belong to **exactly one** independence group matching its declared `sources[].independence_group_id` (preventing dangling references and contradictory multi-group membership).
  4. **`ExperimentSpec`:** unique `control_id` and `metric_id`; at least one metric with `primary: true`.
  5. **`ExecutionReceipt`:** timezone-aware `finished_at >= started_at`.
  6. **`PromotionRequest`:** represents an eligible, independently approved promotion candidate only (`independent_approval.approved: true`; rejected evaluations must not emit a `PromotionRequest`); `candidate_digest != champion_digest`; `rollback_plan.champion_backup_sha256 == champion_digest`; zero regression on any domain with `protected: true` (`candidate_score >= champion_score`); calibration non-regression (`candidate_brier <= champion_brier`).

## 3. State Machine & Transition Table

The authoritative machine-readable transition specification lives in `UPKB/SCHEMA/w5/state_transitions.json`. Only the **orchestrator** may commit state transitions; agents return typed contract outputs only.

### 3.1 Allowed Transitions

| ID | From | To | Required Contract | Mandatory Guards (Fail-Closed) |
|---|---|---|---|---|
| `T01` | `DRAFT` | `PLANNED` | `factory.w5.research-task` | `project_id` allowlisted; non-empty `success_criteria`; positive policy-compliant budget |
| `T02` | `PLANNED` | `HYPOTHESES_READY` | `factory.w5.hypothesis-set` | Non-empty `hypotheses`, `null_hypotheses`, and `falsifiers`; no hypothesis marked as `fact` |
| `T03` | `HYPOTHESES_READY` | `EVIDENCE_READY` | `factory.w5.evidence-bundle` | Valid 64-hex source digests; within freshness window; deduplicated `independence_groups`; project-scoped |
| `T04` | `EVIDENCE_READY` | `EXPERIMENT_APPROVED` | `factory.w5.experiment-spec` | Non-empty `controls` and `metrics`; allowlisted tool; budget within task budget |
| `T05` | `EXPERIMENT_APPROVED` | `RUNNING` | `factory.w5.experiment-spec` | Isolated sandbox confirmed; zero production write access; single active execution lock |
| `T06` | `RUNNING` | `EXECUTED` | `factory.w5.execution-receipt` | Valid `input_digest`/`output_digest`; complete `environment_manifest`; `finished_at >= started_at`; tool matches spec |
| `T07` | `EXECUTED` | `CRITIC_REVIEWED` | `factory.w5.critic-report` | Critic identity distinct from executor/author/source; exact `execution_id` match; Ed25519 provenance receipt present |
| `T08` | `CRITIC_REVIEWED` | `VERIFIED` | `factory.w5.verification-attestation` | Critic recommendation `APPROVE_FOR_VERIFICATION` (0 unresolved findings); pre-registered verified externally-pinned non-revoked Ed25519 verifier; Ed25519-signed context-bound provenance receipt (`factory.evidence-provenance-receipt` v2) from trusted externally-pinned issuer; strict identity separation; fresh timestamps; optional Task Evidence v2 freshness gate when enabled |
| `T09` | `CRITIC_REVIEWED` | `REJECTED` | `factory.w5.critic-report` | Rejection reason recorded in append-only ledger; negative result preserved |
| `T10` | `VERIFIED` | `PROPOSAL_READY` | `factory.w5.knowledge-write-proposal` | `proposal_only: true`; exact status-to-category mapping; project scope match; evidence digest match; zero authoritative UPKB write |
| `T11` | `PROPOSAL_READY` | `PUBLISHED` | `factory.w5.knowledge-write-proposal` | Separate explicit publication authorization; gates `G5` & `G6` passed; atomic idempotent `UPKBSQLBridge` transaction |

### 3.2 Explicitly Forbidden Transitions

- `DRAFT → VERIFIED`, `DRAFT → PUBLISHED`
- `PLANNED → VERIFIED`
- `RUNNING → VERIFIED`, `RUNNING → PUBLISHED`, `RUNNING → PROMOTED`
- `EXECUTED → VERIFIED`, `EXECUTED → PUBLISHED`
- `CRITIC_REVIEWED → PUBLISHED`
- `VERIFIED → PUBLISHED` (must emit `KnowledgeWriteProposal` and pass separate publication authorization)
- `REJECTED → VERIFIED`, `REJECTED → PUBLISHED`

## 4. Trust Boundaries, Identity Independence & Freshness Rules

1. **Participant Identity Separation (Enforced Fail-Closed):**
   - For any `VERIFIED` transition (`T08`), the verifier identity `verifier_agent_id` MUST be distinct from ALL of:
     - `issuer_agent_id` (from the Ed25519-signed provenance receipt),
     - `executor_id`, `critic_id`, `author_id` (from BOTH the Ed25519-signed provenance receipt AND the hash-chained `world_events` ledger),
     - `source` / `source_actor_id` and recording `actor_id`.
   - For `CRITIC_REVIEWED` (`T07`), `reviewer_identity` MUST be distinct from `executor_id`, `author_id`, and `source`.
2. **Cryptographic Authentication & External Trust Anchors:**
   - Both `VerificationAttestation` and `factory.evidence-provenance-receipt` (v2) MUST carry Ed25519 signatures verified against:
     1. Pre-registered `agents` registry record (`verifier`: `agent_kind='verifier'`, `trust_level='verified'`; provenance issuer: `agent_kind IN ('service','critic','executor')`, `trust_level='verified'`);
     2. Mandatory external key pin (`pinned_verifier_pubkeys` / `pinned_provenance_issuer_pubkeys`), treating SQLite `agents.metadata_json` as a secondary drift check, never the sole root of trust;
     3. Key revocation checks (`revoked_*_pubkeys` + `ed25519_key_revoked`).
   - **Production crypto requirement:** production private signing keys must use constant-time `cryptography` Ed25519 or an isolated signing service (never the pure-Python fallback).
3. **Freshness & Timestamp Rules (Fail-Closed):**
   - All timestamps (`created_at`, `observed_time`, `issued_at`, `started_at`, `finished_at`, `reviewed_at`, `verified_at`) MUST be timezone-aware ISO-8601 UTC/offset strings. Empty, naive, or unparseable timestamps fail closed.
   - `VerificationAttestation.verified_at` MUST satisfy `observed_time <= verified_at`, `(ref_time - verified_at) <= max_attestation_age_s` (default `86400s`), and `(verified_at - ref_time) <= max_future_skew_s` (default `300s`).
   - When Task Evidence v2 is explicitly opted in (`evidence_mode="v2"`), `consume_trusted_task_evidence_v2_context()` and `run_scientific_center_mvp()` enforce mandatory positive-finite `max_context_age_seconds` (default `86400s`). Default `evidence_mode="v1"` remains offline and untouched.

## 5. Mapping to Existing UPKB SQL Core, World Intelligence & Task Ledger

No new SQL migrations or parallel databases are introduced. Every W5 contract maps cleanly onto existing schemas (`0001`–`0006`), World Intelligence structures, and Task Ledger events:

| W5 Contract | UPKB SQL Core (`0001–0006`) | World Intelligence (`W0–W4`) | Task Ledger / Evidence |
|---|---|---|---|
| `ResearchTask` | `tasks` (`task_id`, `project_id`, `title`, `description`, `acceptance_json`), `research` (`research_id`, `project_id`, `question`) | `world_events` (`actor_id`, `payload_json`) | `task.created` (`task_id`, `project_id`) |
| `HypothesisSet` | `research.conclusions_json` / `claims` (`status='unverified'`) | `world_assertions` (`status IN ('inferred','predicted','counterfactual')`, `knowledge_category IN ('hypothesis','prediction')`, `version`) | `task.claimed` / `task.started` |
| `EvidenceBundle` | `sources` (`source_id`, `project_id`, `source_type`, `canonical_uri`, `observed_at`, `content_sha256`, `license_id`, `provenance_json`), `evidence` | `world_assertions.evidence_sha256` | `artifacts` (`content_sha256`) |
| `ExperimentSpec` | `experiments` (`experiment_id`, `project_id`, `research_id`, `task_id`, `config_json`, `seed`) | `exploration_edges` (`project_id`, `task_id`, `action_hash`) | `task.started` (`payload`) |
| `ExecutionReceipt` | `experiments` (`code_revision`, `started_at`, `completed_at`, `result_json`), `artifacts` (`storage_uri`, `content_sha256`) | `factory.evidence-provenance-receipt` v2 (`build_evidence_provenance_receipt`) | `ExecutionOutcome` / `UAI_JUNIT_LOG_V1` |
| `CriticReport` | `UPKB/SCHEMA/critic_report.schema.json` + `artifacts` (`artifact_type='critic_report'`) | `world_events` (`critic_id`) | `scientific_center.pipeline` Critic Gate |
| `VerificationAttestation` | `agents` (`agent_kind='verifier'`, `trust_level='verified'`), `evidence` (`verifier_agent_id`, `verification_status`) | `VerificationAttestation` (Ed25519) + `UPKBSQLBridge` | `task.verification_passed` (`v1` default / opt-in `v2`) |
| `KnowledgeWriteProposal` | `claims` + `evidence` + `sources` (written ONLY on separate `T11` approval via `UPKBSQLBridge`) | `WorldAssertion` (v2 canonical digest binding `status`, `knowledge_category`, `version`, `superseded_by`) | `task.completed` (proposal digest only in `W5-S1`–`W5-S5`) |
| `PromotionRequest` | `artifacts` + `experiments` + `audit_log` | `ControlledSelfImprovementGate` + `ModelPromotionManager` (inter-process lock + champion rollback) | Separate promotion ledger events in `world_events` |

## 6. Idempotency, Replay & Recovery Rules

1. **Idempotent transitions:** Every state transition carries a deterministic `idempotency_key` (see `state_transitions.json`). Replaying a completed transition with the same key and digest returns the existing state without duplicating rows, proposals, or ledger events (`W5-C12`).
2. **Atomic commit boundaries:** State transitions and their corresponding append-only ledger events commit atomically. Any partial failure rolls back completely (`G2` / `W5-C13`).
3. **Crash recovery:** A process killed between `PROPOSAL_READY` and `PUBLISHED` (or during model switch) must recover strictly to the last committed safe non-published/champion state (`W5-C13`, `W5-C17`).
4. **Read-only entry into W5-S1:** Once W5-S0 is reviewed and merged, `W5-S1` may implement only the read-only Research Planner and Hypothesis Engine slice in memory or isolated disposable test databases, with zero writes to authoritative UPKB.
