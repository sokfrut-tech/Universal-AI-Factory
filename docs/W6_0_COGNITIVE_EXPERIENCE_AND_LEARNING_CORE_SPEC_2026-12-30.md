# W6-0: Cognitive Experience & Learning Core — Architecture, Dependency Audit & Contract Freeze Specification

- **Status:** `DESIGN_ONLY / CONTRACT_FREEZE_PROPOSAL` (PR 1 of 5: `W6-0`)
- **Date:** `2026-12-30`
- **Verified Baseline `origin/main` SHA:** `87c225387f847b802f27c1f238177b7ec9f173b7` (post-PR-#92 `W5-S3-HANDLER-V2` formal closure)
- **Scope of This PR (`W6-0`):** Strictly **docs-only** — ZERO changes to Python code, JSON Schemas, SQL migrations, CI workflows, or frozen `W5-S0`–`W5-S5` / `W5-S3-HANDLER-V2` / `UPKB` files.
- **Cost & Infrastructure Constraint:** `$0.00` free hosted GitHub Actions CI only (`ubuntu-latest` with `bubblewrap`, `windows-latest` with `AppContainer`).
- **Residual Production Boundary:** `trust_tier="ci_same_host_supervisor"`, `external_anti_rollback=False`. Production unfreeze, autonomous production UPKB writes, and autonomous weight promotion remain explicitly **unauthorized**.

---

## 0. Executive Summary & Problem Statement

With `W5-S0` through `W5-S5` and `W5-S3-HANDLER-V2` (`PR #91`–`#92`) formally closed on `main@87c2253`, Universal AI Factory now has a verified, single-receipt, OS-isolated execution-to-publication-and-promotion governance pipeline:

```text
W5-S1 (Task & Hypotheses) -> W5-S2 (Evidence Routing & Spec Scheduling)
  -> W5-S3 Handler v2 (Real Linux bubblewrap / Windows AppContainer -> 1 ExecutionReceipt v1)
  -> W5-S4 (IndependentCritic [7 checks] -> IndependentVerificationGate [Ed25519 Attestation])
  -> W5-S5-A/B (T10 Staging -> T11 Authorized UPKB SQL Bridge [0001-0006])
  -> W5-S5-C (Separate Promotion Gate: SHADOW -> CANARY -> ACTIVE + Signed Rollback)
```

However, every W5 run is currently **epistemically stateless across episodes**:
1. The factory does not maintain a structured **Cognitive Episode Model** linking context, competing hypotheses, pre-registered predictions, receipts, verdicts, failures, and post-outcome lessons across runs.
2. There is no **Hypothesis Graph** tracking support, refutation, supersession, and causal/structural dependencies between hypotheses over time.
3. There is no context-aware **Evidence Memory** or **Experience Retrieval** layer that distinguishes *exact context equivalence* from *partial analogy* or *incompatible context*.
4. There is no **Contradiction Engine** detecting conflicts between new verified results and prior verified results without silently overwriting history.
5. Failed, refuted, abstained, OOD, or leakage-tainted attempts are rejected cleanly by W5, but are **not indexed as first-class negative experience** to prevent blind repetition.
6. Confidence estimates are not systematically **calibrated against pre-registered predictions** (`ECE` / `Brier` / abstention on insufficient support), and the planner lacks a quantitative **Experiment Prioritizer** selecting the next experiment by expected uncertainty reduction (`VoI`), cost, and risk.

**Goal of W6 (`Cognitive Experience & Learning Core`):** Build a deterministic, fail-closed, provenance-bound experience and learning layer **above and alongside** frozen W5 — enabling cumulative cognitive improvement across episodes while making it **structurally impossible** for unverified beliefs, repeated model assertions, or raw experience memory to masquerade as authoritative UPKB facts or self-promote active models.

---

## 1. Read-Only Repository Audit (`origin/main@87c225387f847b802f27c1f238177b7ec9f173b7`)

All references below were verified directly against committed Git blobs at `origin/main@87c225387f847b802f27c1f238177b7ec9f173b7`.

### 1.1 Existing Frozen W5 Contracts & Modules (Reusable Foundations)
- **Frozen JSON Schemas (`UPKB/SCHEMA/w5/`, Draft 2020-12, registered in `UPKB/tools/validate_upkb.py`):**
  - `research_task.schema.json` (`factory.w5.research-task`)
  - `hypothesis_set.schema.json` (`factory.w5.hypothesis-set`)
  - `evidence_bundle.schema.json` (`factory.w5.evidence-bundle`)
  - `experiment_spec.schema.json` (`factory.w5.experiment-spec`)
  - `execution_receipt.schema.json` (`factory.w5.execution-receipt`)
  - `critic_report.schema.json` (`factory.w5.critic-report`)
  - `verification_attestation.schema.json` (`factory.w5.verification-attestation`)
  - `knowledge_write_proposal.schema.json` (`factory.w5.knowledge-write-proposal`)
  - `promotion_request.schema.json` (`factory.w5.promotion-request`)
  - `state_transitions.json` (`T01`–`T11`, 12 forbidden transitions, `W5-C01`–`W5-C20`)
- **Frozen W5 Python Implementation (`scientific_center/`):**
  - `w5_planner.py`: `ResearchPlanner`, `HypothesisEngine`, `EphemeralW5S1Store`, `run_w5_s1_readonly_slice`
  - `w5_evidence_router.py`: `EvidenceRouter`, `EphemeralW5S2Store`, `OriginIdentity`, license registry & independence groups
  - `w5_experiment_scheduler.py`: `ExperimentScheduler`, `ToolAllowlistRegistry`, `DEFAULT_TOOL_ALLOWLIST_REGISTRY`
  - `w5_execution_auth.py`: Ed25519 signing/verification, `jcs_sha256`, `parse_strict_json`, `build_execution_binding_manifest`, `verify_execution_receipt_dag`
  - `w5_execution_supervisor.py`: `ControlledSandboxSupervisor`, `ExecutionLedgerStore`, `verify_git_worktree_clean`, `_export_git_head_tar_bytes`, `_run_unittest_node_live`
  - `w5_linux_sandbox.py` & `w5_windows_sandbox.py`: Linux `bubblewrap` & Windows `AppContainer` + Win32 Job Object backends with independent literal entrypoint pins
  - `w5_handler_v2.py`: `scientific_center.chronological_holdout_eval_v2` (`2.0.0`), `W5_S3_HANDLER_V2_TOOL_REGISTRY`, `validate_handler_v2_experiment_spec`, unconditional host post-verifier `verify_handler_v2_evidence_diagnostics`
  - `w5_independent_critic.py`: `IndependentCritic`, `CANONICAL_CRITIC_CHECKS` (`CRITIC_CHK_01_S3_DAG`..`CRITIC_CHK_07_OVERCLAIM`), `W5S4TrustBundle`, `CriticPolicy`
  - `w5_verification_gate.py`: `IndependentVerificationGate`, `VerificationDecisionVerifier`, `W5S4ReviewLedgerStore` (TOCTOU/symlink/junction/reparse-point & authoritative-UPKB rejection guards)
  - `w5_knowledge_proposal.py`: `KnowledgeProposalEngine`, `W5S5PublicationStagingStore`, `W5S5TrustBundle`
  - `w5_publication_bridge.py`: `W5S5BridgeExecutorContext`, `PublicationReceiptVerifier`, `verify_upkb_world_integrity`, `UPKB_DDL_MANIFEST_V0006`
  - `w5_promotion_gate.py`: `PromotionEvaluator`, `W5S5PromotionGate`, `W5S5PromotionLedgerStore`, `verify_promotion_receipt`
  - `w5_s5_conformance.py`: Unified 32-node live `git archive <HEAD>` matrix harness

### 1.2 Existing Authoritative UPKB SQL Core & World Intelligence Foundations
- **Frozen SQL Migrations (`UPKB/SQL/migrations/0001–0006`, 57 verified DDL objects in `UPKB_DDL_MANIFEST_V0006`):**
  - `0001_initial_core.sql`: `schema_migrations`, `projects`, `repositories`, `agents`, `sessions`, `tasks`, `task_events`, `decisions`, `research`, `sources`, `claims`, `evidence`, `experiments`, `artifacts`, `checkpoints`, `entity_links`
  - `0002_legacy_record_archive.sql`, `0003_project_repository_links.sql`, `0004_legacy_records_append_only.sql`, `0005_access_audit_log.sql`
  - `0006_world_intelligence_tables.sql`: `world_assertions` (append-only + one-way retract trigger), `world_events` (append-only hash-chain), `asset_nodes`, `exploration_edges`
- **Existing Checkpoint & Core Schemas (`UPKB/SCHEMA/`):**
  - `UPKB/SCHEMA/checkpoint.schema.json` (Draft 2020-12: `checkpoint_id`, `project_id`, `last_successful_step`, `last_commit`, `known_problems`, `active_tasks`, `blocked_tasks`, `pending_tasks`, `next_action`, `evidence`, `verification_status`, `updated_at`, `updated_by`)
  - `UPKB/SCHEMA/task_verification_evidence.schema.json`, `task_verification_evidence_v2.schema.json`, `task_evidence_v2_trusted_context.schema.json`
- **World Intelligence & W0–W4 Modules (`scientific_center/`):**
  - `world_intelligence.py`: `WorldAssertion`, `WorldEvent`, `WorldKnowledgeStore`, `UPKBSQLBridge`, `DualGraphMemory`, `DJEPACandidateScorer`, `compute_brier_score`, `verify_no_split_leakage`
  - `cognitive_system.py`: `ActionConsequencePredictor` (`jepa_style_transition_baseline`), `CausalVerifier`, `CognitiveControlLoop`, `ControlledSelfImprovementGate`, `ModelPromotionManager`
  - `pipeline.py`: `PipelineConfig` (frozen default `evidence_mode = "v1"`)

### 1.3 Honest Audit Disclosure: Absent External / Unmerged Dependencies
Direct `git grep` and `git ls-tree` inspection on `origin/main@87c225387f847b802f27c1f238177b7ec9f173b7` confirms two critical facts:
1. **`FRA-182` recovery governance contracts do NOT currently exist in `origin/main@87c2253`** (`git grep -i "FRA-182" origin/main` returns 0 matches).
2. **`Common Schema Package` does NOT currently exist in `origin/main@87c2253`** (`git grep -i "common.schema" origin/main` returns 0 matches).
3. All open PRs (`#42`–`#47`, `#59`, `#79`, `#82`–`#85`) are **Draft** and unmerged; W6 MUST NOT depend on any unmerged branch.

**Architectural Consequence (Zero Phantom Dependencies):**
- W6 MUST NOT import, cite as implemented, or depend on non-existent `FRA-182` or `Common Schema Package` modules.
- Instead, W6 SHALL:
  1. Reuse **existing, verified** identity/digest/signature primitives from `scientific_center/w5_execution_auth.py` (`jcs_sha256`, `parse_strict_json`, Ed25519 signing/verification) and trust bundles from `w5_independent_critic.py` / `w5_knowledge_proposal.py` (`W5S4TrustBundle`, `W5S5TrustBundle`).
  2. Reuse **existing** crash-recovery patterns from `W5S4ReviewLedgerStore` / `W5S5PromotionLedgerStore` and emit `UPKB/SCHEMA/checkpoint.schema.json`-compatible episode checkpoints.
  3. Reserve **strictly typed, optional, forward-compatible adapter fields** (`recovery_checkpoint_ref`, `reentry_authorization_digest`, `witness_evidence_digest`, `common_identity_schema_version`) on `CognitiveEpisode v1` so that when `FRA-182` or `Common Schema Package` is formally merged into `main` in the future, W6 binds to them additively without breaking `W6` v1 schemas or history.

---

## 2. Hard Freeze Boundaries & Authorization Discipline

### 2.1 Strictly Frozen Components (ZERO Edits Across All of W6)
W6 (`W6-0` through `W6-D`) SHALL NOT modify any of the following frozen components:
1. `UPKB/SCHEMA/w5/*` (all 9 frozen W5 schemas and `state_transitions.json`).
2. `UPKB/SQL/migrations/0001_initial_core.sql` through `0006_world_intelligence_tables.sql` (exact 57-object `UPKB_DDL_MANIFEST_V0006` unchanged).
3. `scientific_center/w5_planner.py`, `w5_evidence_router.py`, `w5_experiment_scheduler.py` (`DEFAULT_TOOL_ALLOWLIST_REGISTRY`), `w5_execution_auth.py`, `w5_execution_supervisor.py`, `w5_linux_sandbox.py`, `w5_windows_sandbox.py`, `w5_handler_v2.py` (all 3 independent literal SHA-256 pins unchanged), `w5_independent_critic.py`, `w5_verification_gate.py`, `w5_knowledge_proposal.py`, `w5_publication_bridge.py`, `w5_promotion_gate.py`, `w5_s5_conformance.py`.
4. `scientific_center/world_intelligence.py`, `scientific_center/cognitive_system.py`, `scientific_center/pipeline.py` (`PipelineConfig.evidence_mode="v1"` default unchanged).
5. Legacy v1 `scientific_center.chronological_holdout_eval` (`1.0.0`).

### 2.2 Authorized Additive Scope for Future W6 Implementation PRs (Only After Separate Per-PR Approval)
No code is authorized by `W6-0` alone. Subsequent PRs (`W6-A`..`W6-D`) will strictly remain additive:
- **NEW** `UPKB/SCHEMA/w6/*.schema.json` (7 Draft 2020-12 contracts) + **ADDITIVE ONLY** registration of `w6/*` names in `SCHEMA_NAMES` inside `UPKB/tools/validate_upkb.py` (zero modifications to existing `SCHEMA_NAMES` entries or validation logic).
- **NEW** `scientific_center/w6_episode_graph.py`, `scientific_center/w6_experience_memory.py`, `scientific_center/w6_learning_prioritizer.py`, `scientific_center/w6_conformance.py`.
- **EXPORTS ONLY** additions in `scientific_center/__init__.py`.
- **NEW** `tests/test_w6_a_episode_graph.py`, `tests/test_w6_b_memory_contradictions.py`, `tests/test_w6_c_calibration_prioritizer.py`, `tests/test_w6_d_cognitive_conformance.py`.
- **CI REGISTRATION ONLY** in `.github/workflows/factory-core-tests.yml` (adding W6 test suites to `windows-recovery-tests`; Linux `core-tests` auto-discovers `tests/test_*.py`).

---

## 3. W6 Architecture: 8 Cognitive Components + Isolated Non-Authoritative Storage

```text
+-----------------------------------------------------------------------------------+
|                        W6 Cognitive Experience & Learning Core                    |
|                                                                                   |
|  [1. CognitiveEpisodeManager] <---> [2. HypothesisGraphEngine]                    |
|          |           ^                       |                                    |
|          v           |                       v                                    |
|  [3. EvidenceMemoryIndex] --------> [4. ContradictionEngine]                      |
|          |                                   |                                    |
|          v                                   v                                    |
|  [5. ExperienceRetriever]           [6. UncertaintyCalibrator]                    |
|          |                                   |                                    |
|          +----------------+------------------+                                    |
|                           v                                                       |
|               [7. ExperimentPrioritizer]  ---> (Next W5-S1/S2 Task Proposal)      |
|                           |                                                       |
|                           v                                                       |
|               [8. LearningReviewGate]     ---> (Candidate Lesson ONLY;            |
|                           |                     NO direct UPKB / weight writes!)  |
+---------------------------|-------------------------------------------------------+
                            |
        +-------------------+-------------------+
        v                                       v
[Isolated W6ExperienceStore]         [Frozen W5 Governance Boundary]
(Non-authoritative SQLite WAL,       - Authoritative UPKB write: ONLY via
 hash-chain, TOCTOU guard,             W5-S3 Handler v2 -> W5-S4 -> W5-S5-A/B (T11)
 rejects 0001-0006 UPKB DBs)         - Calibrator/Prioritizer activation: ONLY via
                                       W5-S5-C (PromotionEvaluator -> PromotionGate)
```

### 3.1 Component Responsibility Matrix

| # | Component | Module (Planned) | Primary Responsibility | Strict Non-Responsibility (Forbidden) |
|---|---|---|---|---|
| 0 | **`W6ExperienceStore`** | `w6_episode_graph.py` | Isolated, non-authoritative SQLite WAL persistence for episodes, graph edges, predictions, contradictions, negative experiences, calibration records, candidate lessons, and append-only event hash-chain with full TOCTOU/symlink/junction/reparse-point defense and `BEGIN IMMEDIATE` authoritative-UPKB (`0001–0006`) DB rejection. | MUST NEVER open, migrate, or write to an authoritative UPKB SQLite DB or mutate active model artifacts. |
| 1 | **`CognitiveEpisodeManager`** | `w6_episode_graph.py` | Owns the lifecycle FSM of a `CognitiveEpisode v1`, binding `ResearchTask`, `HypothesisSet`, `EvidenceBundle`, `ExperimentSpec`, `PreRegisteredPrediction`, `ExecutionReceipt v1`, `CriticReport`, `VerificationAttestation v1` (or `NON_VERIFICATION_AUDIT`), failure taxonomy, and recovery checkpoints. | MUST NEVER execute sandboxed tools or fabricate/modify W5 receipts. |
| 2 | **`HypothesisGraphEngine`** | `w6_episode_graph.py` | Maintains project-scoped directed typed graph of hypotheses, competing alternatives, predictions, supporting/refuting verified episodes, and supersession edges (`SUPPORTS`, `REFUTES`, `SUPERSEDES`, `COMPETES_WITH`, `DEPENDS_ON`, `INCONCLUSIVE_ON`). Enforces DAG acyclicity on `SUPERSEDES` and `DEPENDS_ON`. | MUST NEVER upgrade a hypothesis to `fact` or accept unverified self-loops as support. |
| 3 | **`EvidenceMemoryIndex`** | `w6_experience_memory.py` | Indexes verified W5 evidence artifacts, Handler v2 diagnostics (`leakage_diagnostics`, `ood_diagnostics`, `observed_domains`), independence groups (`origin_fingerprint`), AND first-class negative/refuted/abstained outcomes with full provenance digests. | MUST NEVER strip provenance, merge distinct projects, or discard failed/abstained runs. |
| 4 | **`ContradictionEngine`** | `w6_experience_memory.py` | Detects and records structured contradictions (`DIRECT_NUMERIC_CONFLICT`, `POLARITY_REVERSAL`, `DOMAIN_BOUNDARY_CONFLICT`, `TEMPORAL_DRIFT_CONFLICT`) across verified episodes and active hypotheses without mutating or deleting historical records. | MUST NEVER silently overwrite or auto-retract an earlier verified record in UPKB. |
| 5 | **`ExperienceRetriever`** | `w6_experience_memory.py` | Context-aware deterministic retrieval returning ranked past episodes (both positive and negative) partitioned strictly into `EXACT_CONTEXT_MATCH`, `PARTIAL_CONTEXT_ANALOGY` (with mandatory `context_deltas` and `applicability_warnings`), and rejected `INCOMPATIBLE_CONTEXT`. | MUST NEVER present an analogy as context-equivalent proof or cross `project_id` boundaries. |
| 6 | **`UncertaintyCalibrator`** | `w6_learning_prioritizer.py` | Computes deterministic calibration metrics (Brier Score, equal-width-bin ECE, coverage, overconfidence gap) strictly on **pre-registered** predictions matched to independently verified outcomes, and enforces fail-closed `INSUFFICIENT_EVIDENCE` abstention. | MUST NEVER score post-hoc predictions, treat repeated model text as evidence, or silently activate new calibration parameters without `W5-S5-C`. |
| 7 | **`ExperimentPrioritizer`** | `w6_learning_prioritizer.py` | Ranks candidate next experiments by bounded expected information gain (`VoI` — discriminating competing hypotheses or resolving high-severity contradictions), budget cost, risk, and **anti-repeat penalty/block** against already-refuted approaches lacking a typed `new_rationale`. | MUST NEVER execute experiments or issue `ExecutionAuthorization` tokens. |
| 8 | **`LearningReviewGate`** | `w6_learning_prioritizer.py` | Independent review gate validating synthesized `CandidateLesson v1` records (requiring distinct `experience_synthesizer_id`, `learning_critic_id`, `learning_verifier_id` signed via `W5S5TrustBundle`, full episode traceability, unresolved-contradiction disclosure, and applicability bounds). Emits `CANDIDATE_ONLY` handoff payloads for frozen `W5-S5`. | MUST NEVER write to authoritative UPKB (`authoritative_upkb_committed` MUST be `False`) or promote weights directly. |

---

## 4. Epistemic Type System & 12 Hard Invariants (`W6-I01`–`W6-I12`)

### 4.1 Non-Collapsible Epistemic Lattice
W6 enforces strict type separation. Every object carries an explicit immutable `epistemic_class`:

| `epistemic_class` | Origin / Trust Proof | Allowed Downstream Use | Strictly Forbidden |
|---|---|---|---|
| `verified_execution_evidence` | Bound to verified `ExecutionReceipt v1` + Handler v2 diagnostics + `VerificationAttestation v1 (VERIFIED)` | Supports/refutes hypotheses, feeds calibration & contradiction checks, qualifies for `W5-S5` handoff | Direct UPKB write bypassing `T10`/`T11` |
| `hypothesis` | Generated by `W5-S1` `HypothesisEngine` or proposed in `HypothesisGraph` | Competing explanation, target of predictions & experiments | Self-support, counting as `fact`, raising confidence by repetition |
| `preregistered_prediction` | Committed with `prediction_digest` strictly **before** `ExecutionReceipt.started_at` | Scored against verified outcome by `UncertaintyCalibrator` | Post-hoc creation/editing after execution starts |
| `negative_experience` | Bound to verified `REJECT`/`CHALLENGE`/`ABSTAIN`, OOD, leakage, negative-control fail, or non-zero sandbox exit | Indexed in `EvidenceMemoryIndex`, surfaced by `ExperienceRetriever`, enforces anti-repeat guard in `ExperimentPrioritizer` | Being discarded, hidden, or coerced into `VERIFIED` |
| `contradiction_record` | Emitted by `ContradictionEngine` linking two provenance-bound records | Elevates uncertainty, blocks silent consensus, prioritizes discriminating experiment | Silently deleting/overwriting either conflicting record |
| `candidate_lesson` | Synthesized from verified episodes + contradictions + bounds; reviewed by `LearningReviewGate` | Reusable advisory context (`CANDIDATE_ONLY`) or input to frozen `W5-S5` publication pipeline | Automatic upgrade to authoritative UPKB `fact` or active weights |

### 4.2 Mandatory Invariants (`W6-I01`–`W6-I12`)
- **`W6-I01` (Strict Project Isolation):** Every W6 contract, store query, graph traversal, retrieval, and contradiction check is scoped to a single `project_id` validated against `allowed_projects`. Cross-project edges, reads, or merges fail closed with `PermissionError("w6_project_isolation_violation")`.
- **`W6-I02` (Zero Authoritative Bypass):** `W6ExperienceStore` inspects `sqlite_master` inside `BEGIN IMMEDIATE` BEFORE `PRAGMA journal_mode=WAL` or any DDL and refuses to open any database containing authoritative UPKB (`0001–0006`) or World Intelligence tables (`projects`, `claims`, `evidence`, `world_assertions`, `world_events`, etc.) with zero bytes modified. Every `LearningReviewGate` output hard-sets `authoritative_upkb_committed = False` and `active_weights_mutated = False`.
- **`W6-I03` (Anti-Echo-Chamber / Zero Repetition Weight):** Repeating the same claim, hypothesis, or model text `k` times without a new distinct verified `ExecutionReceipt v1` (`execution_id` + `output_digest`) or a new distinct `SourceCandidate` `independence_group` (`origin_fingerprint`) contributes **exactly `0.0` incremental evidence weight** and MUST NOT change confidence, calibration, or epistemic class.
- **`W6-I04` (Pre-Registration Integrity):** A `PreRegisteredPrediction v1` is valid for calibration ONLY IF `committed_at <= execution_receipt.started_at` (strict UTC ISO-8601 comparison, zero clock-skew forgiveness for post-hoc timestamps) AND its `prediction_digest` is bound into the `CognitiveEpisode` hash-chain prior to `OUTCOME_RECORDED`. Post-hoc predictions are rejected fail-closed (`PermissionError("w6_posthoc_prediction_forbidden")`).
- **`W6-I05` (First-Class Negative Experience & Anti-Repeat Guard):** Failed, refuted, challenged, abstained, OOD, leakage-tainted, and negative-control-failed episodes are permanently recorded as `negative_experience` with exact `failure_category` (`LEAKAGE`, `OOD`, `NEGATIVE_CONTROL_FAIL`, `INSUFFICIENT_SUPPORT`, `SANDBOX_EXIT_ERROR`, `SCIENTIFIC_REFUTATION`, `CRITIC_CHALLENGE`, `VERIFIER_REFUSAL`) and `context_signature`. `ExperimentPrioritizer` blocks re-proposing a matching `(hypothesis_signature, protocol_signature, context_signature)` unless the requester supplies an explicit structured `new_rationale` referencing a changed variable, new independent dataset fingerprint, or resolved confounder.
- **`W6-I06` (Similarity vs. Equivalence Separation):** `ExperienceRetriever` NEVER conflates similar contexts with equivalent contexts. Every retrieved record carries an explicit `match_tier`:
  - `EXACT_CONTEXT_MATCH`: identical `project_id`, identical sorted `domains`, identical `tool_id` + `tool_version`, identical `feature_schema_signature`, and compatible `context_constraints`.
  - `PARTIAL_CONTEXT_ANALOGY`: same `project_id` with non-empty domain/structural overlap but >= 1 mismatch; MUST populate non-empty `context_deltas` and `applicability_warnings`, and carries `equivalence_claim = False`.
  - `INCOMPATIBLE_CONTEXT`: excluded from positive transfer (cross-project rejected outright; disjoint domains / OOD flagged incompatible).
- **`W6-I07` (Non-Destructive Contradiction Preservation):** Detecting a contradiction emits an append-only `ContradictionRecord v1` referencing both immutable episode/evidence digests and marks affected hypotheses as `CONTESTED` in the local `HypothesisGraph`. Neither underlying episode is deleted or overwritten; unresolved `HIGH` contradictions force `UncertaintyCalibrator` to widen uncertainty / block overconfident `CandidateLesson` approval.
- **`W6-I08` (Honest Insufficiency & Abstention):** Whenever effective independent verified observations `< min_calibration_samples` (default `5`), distinct `independence_groups < min_independence_groups` (default `2`), context is `OOD` / `PARTIAL_CONTEXT_ANALOGY` only, or an unresolved `HIGH` contradiction exists, W6 MUST emit explicit `ABSTAIN` / `INSUFFICIENT_EVIDENCE` rather than extrapolating a point estimate or recommending promotion.
- **`W6-I09` (Cryptographic Role Separation):** `LearningReviewGate` requires Ed25519-signed envelopes verified against `W5S5TrustBundle` with pairwise-distinct canonical agent IDs across `episode_author_id`, `experience_synthesizer_id`, `learning_critic_id`, and `learning_verifier_id` (case-insensitive collision check, placeholder ID ban, zero self-review).
- **`W6-I10` (Deterministic Pure-Stdlib Numerics & Canonical Hashing):** All W6 computation uses pure Python stdlib (`math.fsum`, explicit `round(..., 6)`, `allow_nan=False`, rejecting `NaN`/`Inf`/`bool` as numeric), canonical JCS SHA-256 (`jcs_sha256`), and deterministic tie-breaking by canonical ID — guaranteeing bit-identical outputs on Linux and Windows.
- **`W6-I11` (Crash Recovery & Reasoning-History Continuity):** Every episode state transition writes an append-only hash-chained event inside `BEGIN IMMEDIATE` in `W6ExperienceStore`. After an abrupt restart, `recover_episode(episode_id)` verifies the full hash-chain, reconstructs exact reasoning state (active hypotheses, pre-registered predictions, bound receipts, detected contradictions, pending review decisions), rejects silent history tampering, and emits an `UPKB/SCHEMA/checkpoint.schema.json`-compatible checkpoint record.
- **`W6-I12` (Zero-Exemption Conformance & Honest Trust Tier):** Live W6 conformance matrix executes every canonical node `W6-01`–`W6-24` from committed Git `HEAD` (`git -c core.autocrlf=false archive <HEAD>`), enforces zero-exemption `git status --porcelain=v1 --untracked-files=all --ignored`, and honestly declares `trust_tier="ci_same_host_supervisor"` and `external_anti_rollback=False`.

---

## 5. Canonical New W6 Contracts (Planned for `UPKB/SCHEMA/w6/`, Draft 2020-12)

All 7 new schemas MUST specify `"$schema": "https://json-schema.org/draft/2020-12/schema"`, `"additionalProperties": false`, `"contract_version": 1`, strict SHA-256 hex patterns (`^[0-9a-f]{64}$`), and canonical UTC timestamps. None alter any frozen `UPKB/SCHEMA/w5/*` file.

| # | Contract ID | Planned Schema Path | Stage | Key Bound Digests & Mandatory Fields |
|---|---|---|---|---|
| 1 | `factory.w6.cognitive-episode` | `UPKB/SCHEMA/w6/cognitive_episode.schema.json` | `W6-A` | `episode_id`, `project_id`, `state`, `epistemic_class`, `context_profile` (`domains`, `constraints`, `tool_id`, `tool_version`, `feature_schema_signature`), `research_task_digest`, `hypothesis_set_digest`, optional `experiment_spec_digest`, `preregistered_prediction_digest`, `execution_receipt_digest`, `critic_report_digest`, `verification_attestation_digest`, `outcome_status`, `failure_category`, `recovery_checkpoint_ref`, optional `fra182_reentry_authorization_digest`, optional `fra182_witness_evidence_digest`, `created_at`, `updated_at`, `episode_digest`. |
| 2 | `factory.w6.hypothesis-graph-edge` | `UPKB/SCHEMA/w6/hypothesis_graph_edge.schema.json` | `W6-A` | `edge_id`, `project_id`, `from_node_id`, `to_node_id`, `edge_kind` (`SUPPORTS` \| `REFUTES` \| `SUPERSEDES` \| `COMPETES_WITH` \| `DEPENDS_ON` \| `INCONCLUSIVE_ON`), `supporting_episode_id`, `evidence_digest`, `independence_group_id`, `weight_claim` (`0.0` if non-independent), `created_at`, `edge_digest`. |
| 3 | `factory.w6.preregistered-prediction` | `UPKB/SCHEMA/w6/preregistered_prediction.schema.json` | `W6-A` | `prediction_id`, `episode_id`, `project_id`, `hypothesis_id`, `experiment_spec_digest`, `target_metric` (`holdout_f1` \| `brier_score` \| `binary_outcome`), `predicted_probability` (`[0.0, 1.0]`), `predicted_lower`, `predicted_upper`, `uncertainty_note`, `committed_at`, `author_id`, `prediction_digest`. |
| 4 | `factory.w6.contradiction-record` | `UPKB/SCHEMA/w6/contradiction_record.schema.json` | `W6-B` | `contradiction_id`, `project_id`, `contradiction_kind` (`DIRECT_NUMERIC_CONFLICT` \| `POLARITY_REVERSAL` \| `DOMAIN_BOUNDARY_CONFLICT` \| `TEMPORAL_DRIFT_CONFLICT`), `severity` (`LOW` \| `MEDIUM` \| `HIGH`), `episode_a_id`, `episode_a_digest`, `episode_b_id`, `episode_b_digest`, `context_overlap`, `context_deltas`, `metric_delta`, `resolution_status` (`UNRESOLVED` \| `RESOLVED_BY_DISCRIMINATING_EXPERIMENT` \| `SCOPED_TO_DISTINCT_DOMAINS`), `detected_at`, `contradiction_digest`. |
| 5 | `factory.w6.experience-retrieval-result` | `UPKB/SCHEMA/w6/experience_retrieval_result.schema.json` | `W6-B` | `retrieval_id`, `project_id`, `query_context_digest`, `matches[]` (each with `episode_id`, `epistemic_class`, `match_tier` [`EXACT_CONTEXT_MATCH` \| `PARTIAL_CONTEXT_ANALOGY`], `equivalence_claim` [bool, `False` for analogy], `similarity_score`, `context_deltas[]`, `applicability_warnings[]`, `provenance_digest`, `is_negative_experience`), `excluded_incompatible_count`, `insufficient_evidence` (bool), `retrieved_at`, `retrieval_digest`. |
| 6 | `factory.w6.experiment-priority-plan` | `UPKB/SCHEMA/w6/experiment_priority_plan.schema.json` | `W6-C` | `plan_id`, `project_id`, `calibration_snapshot_digest`, `ranked_candidates[]` (each with `candidate_id`, `target_hypothesis_ids[]`, `resolves_contradiction_ids[]`, `expected_info_gain`, `estimated_cost_usd`, `risk_score`, `priority_score`, `anti_repeat_status` [`CLEAR` \| `BLOCKED_REFUTED_NO_NEW_RATIONALE` \| `ALLOWED_WITH_NEW_RATIONALE`], `new_rationale`), `abstain_recommended` (bool), `abstain_reasons[]`, `planned_at`, `plan_digest`. |
| 7 | `factory.w6.candidate-lesson` | `UPKB/SCHEMA/w6/candidate_lesson.schema.json` | `W6-C` | `lesson_id`, `project_id`, `epistemic_class` (const `"candidate_lesson"`), `statement`, `applicability_scope` (`domains[]`, `constraints[]`, `out_of_scope[]`), `supporting_episode_digests[]`, `refuting_or_caveat_episode_digests[]`, `unresolved_contradiction_ids[]`, `calibration_brier`, `calibration_ece`, `experience_synthesizer_id`, `learning_critic_id`, `learning_verifier_id`, `review_verdict` (`APPROVED_CANDIDATE_ONLY` \| `REJECTED` \| `ABSTAIN`), `authoritative_upkb_committed` (const `false`), `active_weights_mutated` (const `false`), `reviewed_at`, `lesson_digest`. |

---

## 6. Cognitive Episode State Machine & Recovery Governance

### 6.1 Allowed Episode State Transitions
```text
OPEN
  --E01--> CONTEXT_RETRIEVED         (ExperienceRetriever query + digest recorded)
  --E02--> PREDICTION_PREREGISTERED  (PreRegisteredPrediction committed BEFORE execution)
  --E03--> EXPERIMENT_BOUND          (ExperimentSpec + binding manifest bound)
  --E04--> OUTCOME_RECORDED          (Verified W5-S3 ExecutionReceipt v1 + W5-S4 Critic/Gate outcome bound)
  --E05--> CONTRADICTIONS_CHECKED    (ContradictionEngine scan complete; records emitted if any)
  --E06--> LESSON_CANDIDATE_REVIEWED (LearningReviewGate independent review complete)
  --E07--> CLOSED_ARCHIVED           (Verified outcome archived; optional handoff payload to W5-S5)

Explicit Non-Success Terminal Branches (First-Class Negative Experience):
  OUTCOME_RECORDED / CONTRADICTIONS_CHECKED --E08--> CLOSED_REFUTED   (REJECT / CHALLENGE / LEAKAGE / NC_FAIL / SANDBOX_ERROR)
  CONTEXT_RETRIEVED / OUTCOME_RECORDED / LESSON_CANDIDATE_REVIEWED --E09--> CLOSED_ABSTAINED (OOD / INSUFFICIENT_EVIDENCE / ABSTAIN)

Crash Recovery Path:
  Any non-terminal state --E10--> INTERRUPTED_RECOVERY_PENDING --E11--> <verified last committed state>
```

### 6.2 Forbidden Transitions (Fail-Closed)
- `OPEN -> OUTCOME_RECORDED` or `OPEN -> LESSON_CANDIDATE_REVIEWED` (skips context retrieval and pre-registration).
- `OUTCOME_RECORDED -> PREDICTION_PREREGISTERED` (post-hoc prediction / HARKing forbidden by `W6-I04`).
- `CLOSED_REFUTED -> CLOSED_ARCHIVED` or `CLOSED_REFUTED -> LESSON_CANDIDATE_REVIEWED` (terminal refuted episode cannot be retroactively promoted to positive verified lesson).
- `CLOSED_ABSTAINED -> LESSON_CANDIDATE_REVIEWED` (abstained episode cannot generate positive lesson).
- Any transition mutating or deleting prior `w6_episode_events` rows (blocked by SQLite `BEFORE UPDATE`/`BEFORE DELETE` triggers + hash-chain replay).

### 6.3 Crash Recovery & Forward Compatibility with Future `FRA-182` / `Common Schema Package`
- Every state transition appends an immutable hash-chained record in `W6ExperienceStore` inside `BEGIN IMMEDIATE` with deterministic `idempotency_key = sha256(project_id|episode_id|transition_id|payload_digest)`.
- `export_episode_checkpoint(episode_id)` emits a valid `UPKB/SCHEMA/checkpoint.schema.json` document referencing the episode hash-chain tip, active/blocked hypotheses, unresolved contradictions, and evidence digests.
- Optional schema slots `recovery_checkpoint_ref`, `fra182_reentry_authorization_digest`, and `fra182_witness_evidence_digest` remain nullable (`null` by default while `FRA-182` is absent from `main`), and when populated MUST be validated as canonical 64-hex SHA-256 digests and included in `episode_digest`.

---

## 7. Deterministic Algorithmic Specifications (Pure Stdlib)

### 7.1 Uncertainty & Calibration (`UncertaintyCalibrator`)
Given `N` matched pairs `(p_i, y_i)` where `p_i in [0, 1]` comes strictly from a valid `PreRegisteredPrediction v1` (`committed_at <= started_at`) and `y_i in {0, 1}` comes strictly from an independently verified W5 outcome:
- **Sufficiency Gate:** If `N < min_calibration_samples` (default `5`) or distinct `independence_groups < 2`: return `status = "INSUFFICIENT_EVIDENCE"`, `abstain = True`, `brier_score = None`, `ece = None`.
- **Brier Score:** `brier = round(math.fsum((p_i - y_i) ** 2 for p_i, y_i in pairs) / N, 6)`.
- **Expected Calibration Error (`ECE`, `B = 5` fixed equal-width bins `[0.0,0.2), ..., [0.8,1.0]`):**
  `ece = round(math.fsum((len(bin_b) / N) * abs(mean_pred_b - mean_obs_b) for non-empty bin_b), 6)`.
- **Overconfidence Gap:** `mean_pred - mean_obs` (positive indicates systematic overconfidence).

### 7.2 Experiment Prioritization (`ExperimentPrioritizer`)
For each candidate experiment `c`:
1. **Anti-Repeat Gate (`W6-I05`):** Compute `approach_signature = jcs_sha256({"hypothesis_sig": ..., "protocol_sig": ..., "context_sig": ...})`. If `EvidenceMemoryIndex` contains a `CLOSED_REFUTED` episode with the same `approach_signature` and `c.new_rationale` is empty or ungrounded -> set `anti_repeat_status = "BLOCKED_REFUTED_NO_NEW_RATIONALE"` and exclude from executable ranking.
2. **Expected Information Gain (`VoI`):** Using binary entropy `H(p) = -(p*log2(p) + (1-p)*log2(1-p))` (with `0*log2(0) = 0`), compute `expected_info_gain = round(max(0.0, H(p_prior) - expected_posterior_entropy), 6)`, plus a bounded `contradiction_bonus` (`+0.25` when `c` directly discriminates an unresolved `HIGH` contradiction).
3. **Priority Score:** `priority_score = round(expected_info_gain + contradiction_bonus - cost_weight * normalized_cost - risk_weight * risk_score, 6)`.
4. **Deterministic Ranking:** Sort descending by `(priority_score, expected_info_gain)`, tie-breaking ascending by `candidate_id`. If all candidates are blocked or exceed budget, return `abstain_recommended = True` with explicit `abstain_reasons`.

### 7.3 Contradiction Detection Taxonomy (`ContradictionEngine`)
Two verified episodes `A` and `B` in the same `project_id` trigger a `ContradictionRecord v1` when their contexts overlap (`EXACT_CONTEXT_MATCH` or overlapping `domains` + same `target_hypothesis_signature`) and any of the following holds:
- `POLARITY_REVERSAL`: `A` supports (`VERIFIED` + criterion met) while `B` refutes (`REJECT` / criterion failed) under `EXACT_CONTEXT_MATCH` (`severity = HIGH`).
- `DIRECT_NUMERIC_CONFLICT`: Same primary metric (`holdout_f1` or `brier_score`) under `EXACT_CONTEXT_MATCH` differs by `|v_A - v_B| > numeric_conflict_threshold` (default `0.15`, `severity = HIGH`).
- `DOMAIN_BOUNDARY_CONFLICT`: Opposing outcomes across partially overlapping contexts with distinct `domains` (`severity = MEDIUM`, guides scoping rather than global refutation).
- `TEMPORAL_DRIFT_CONFLICT`: Same exact context & tool but non-overlapping chronological windows with metric degradation exceeding `drift_threshold` (`severity = MEDIUM` or `HIGH`).

---

## 8. Sequential 5-PR Implementation Roadmap & Acceptance Matrix (`W6-01`–`W6-24`)

### 8.1 Sequential PR Plan
1. **PR 1 (`W6-0` — This PR, docs-only):** `docs/W6_0_COGNITIVE_EXPERIENCE_AND_LEARNING_CORE_SPEC_2026-12-30.md`. Zero code changes. Requires independent GPT `APPROVE` before opening `W6-A`.
2. **PR 2 (`W6-A` — Episode Model, Schemas & Hypothesis Graph):** `UPKB/SCHEMA/w6/*.schema.json` (initial 3 schemas + additive `validate_upkb.py` registration), `scientific_center/w6_episode_graph.py`, `tests/test_w6_a_episode_graph.py` (`W6-01`–`W6-06`).
3. **PR 3 (`W6-B` — Evidence Memory, Context-Aware Retrieval & Contradiction Engine):** Remaining `UPKB/SCHEMA/w6/` schemas (2), `scientific_center/w6_experience_memory.py`, `tests/test_w6_b_memory_contradictions.py` (`W6-07`–`W6-12`).
4. **PR 4 (`W6-C` — Uncertainty Calibration, Experiment Prioritizer & Learning Review Gate):** Remaining `UPKB/SCHEMA/w6/` schemas (2), `scientific_center/w6_learning_prioritizer.py`, `tests/test_w6_c_calibration_prioritizer.py` (`W6-13`–`W6-18`).
5. **PR 5 (`W6-D` — Independent Cognitive Conformance Benchmark & Live 24-Node Matrix):** `scientific_center/w6_conformance.py`, `tests/test_w6_d_cognitive_conformance.py` (`W6-19`–`W6-24` + live 24-unique-node `git archive <HEAD>` matrix verified on Linux `bubblewrap` and Windows `AppContainer`).

### 8.2 Canonical Acceptance Criteria (`W6-01`–`W6-24`)

| Criterion | Stage | Verifies Capability / Invariant |
|---|---|---|
| `W6-01` | `W6-A` | Draft 2020-12 W6 schema validation, closed `additionalProperties: false`, and `validate_upkb.py` PASS with zero edits to `w5/*`. |
| `W6-02` | `W6-A` | `W6ExperienceStore` isolation: WAL, append-only hash-chain, TOCTOU/symlink/junction guard, and fail-closed rejection of authoritative UPKB (`0001–0006`) DBs with zero bytes modified. |
| `W6-03` | `W6-A` | `CognitiveEpisodeManager` full FSM enforcement + rejection of all forbidden transitions (`OPEN->OUTCOME_RECORDED`, `CLOSED_REFUTED->LESSON_CANDIDATE_REVIEWED`, etc.). |
| `W6-04` | `W6-A` | Pre-registration invariant (`W6-I04`): `committed_at <= started_at` passes; post-hoc prediction rejected fail-closed. |
| `W6-05` | `W6-A` | `HypothesisGraphEngine`: typed edges, DAG acyclicity on `SUPERSEDES`/`DEPENDS_ON`, project isolation (`W6-I01`), anti-echo-chamber zero repetition weight (`W6-I03`). |
| `W6-06` | `W6-A` | Crash recovery & checkpointing (`W6-I11`): abrupt crash mid-episode -> deterministic replay, tamper detection, `checkpoint.schema.json` valid export, and optional `FRA-182` digest hooks. |
| `W6-07` | `W6-B` | `EvidenceMemoryIndex`: indexes real `W5-S3 Handler v2` receipts + `W5-S4` verdicts + full provenance digests without dropping failed/abstained runs. |
| `W6-08` | `W6-B` | First-class negative experience preservation (`W6-I05`): `LEAKAGE`, `OOD`, `NEGATIVE_CONTROL_FAIL`, `SCIENTIFIC_REFUTATION`, `SANDBOX_EXIT_ERROR` indexed with failure taxonomy & bounds. |
| `W6-09` | `W6-B` | `ExperienceRetriever` exact vs. analogy separation (`W6-I06`): `EXACT_CONTEXT_MATCH` vs. `PARTIAL_CONTEXT_ANALOGY` (mandatory `context_deltas`, `applicability_warnings`, `equivalence_claim=False`) vs. `INCOMPATIBLE_CONTEXT`. |
| `W6-10` | `W6-B` | Cross-project retrieval & memory isolation (`W6-I01`): zero leakage across `project_id` boundaries. |
| `W6-11` | `W6-B` | `ContradictionEngine` detection across all 4 conflict kinds (`POLARITY_REVERSAL`, `DIRECT_NUMERIC_CONFLICT`, `DOMAIN_BOUNDARY_CONFLICT`, `TEMPORAL_DRIFT_CONFLICT`) with non-destructive history preservation (`W6-I07`). |
| `W6-12` | `W6-B` | Unresolved `HIGH` contradiction marks hypothesis `CONTESTED` and surfaces explicitly in retrieval results. |
| `W6-13` | `W6-C` | `UncertaintyCalibrator` deterministic Brier Score, equal-width-bin ECE, and overconfidence gap on pre-registered verified pairs (`W6-I10`). |
| `W6-14` | `W6-C` | Honest insufficiency abstention (`W6-I08`): `< min_calibration_samples`, `< 2` independence groups, OOD, or unresolved `HIGH` contradiction forces `INSUFFICIENT_EVIDENCE` / `ABSTAIN`. |
| `W6-15` | `W6-C` | `ExperimentPrioritizer` uncertainty-reducing ranking (`VoI` + contradiction discrimination bonus - budget/risk penalties) with deterministic tie-breaking. |
| `W6-16` | `W6-C` | Anti-repeat guard (`W6-I05`): blocks re-proposing an already-refuted approach without `new_rationale`; allows explicitly justified new rationale with audit trail. |
| `W6-17` | `W6-C` | `LearningReviewGate` cryptographic role separation (`W6-I09`): distinct synthesizer/critic/verifier via `W5S5TrustBundle`; rejects self-review, forged sigs, and unverified episode refs. |
| `W6-18` | `W6-C` | Zero direct authority boundary (`W6-I02`): `CandidateLesson v1` hard-enforces `authoritative_upkb_committed=False`, `active_weights_mutated=False`; verified handoff into frozen `W5-S5` only. |
| `W6-19` | `W6-D` | End-to-end cognitive benchmark (positive retrieval + analogy distinction + contradiction resolution) driven by **real OS sandbox `W5-S3 Handler v2` receipts** (zero synthetic execution receipts). |
| `W6-20` | `W6-D` | End-to-end negative benchmark: anti-echo-chamber (10x repeated model claim -> 0 confidence gain), post-hoc prediction rejection, and refuted-approach anti-repeat enforcement. |
| `W6-21` | `W6-D` | End-to-end crash-recovery continuity benchmark: interrupted multi-episode cognitive loop restores exact graph, contradictions, calibration state, and pending review decisions. |
| `W6-22` | `W6-D` | End-to-end governance handoff: `W6` `CandidateLesson v1` -> frozen `W5-S5-A` (`T10`) -> frozen `W5-S5-B` (`T11` on real `0001–0006` DB) verifying zero unauthorized shortcuts. |
| `W6-23` | `W6-D` | Frozen boundaries & regression verification: `W5-S0`–`W5-S5` & `W5-S3-HANDLER-V2` unchanged, `UPKB_DDL_MANIFEST_V0006` = 57 objects, `PipelineConfig.evidence_mode="v1"` untouched. |
| `W6-24` | `W6-D` | Live isolated 24-unique-node (`W6-01`–`W6-24`) `git archive <HEAD>` conformance matrix with zero-exemption clean-worktree enforcement (`--untracked-files=all --ignored`) passing on both Linux `bubblewrap` and Windows `AppContainer`. |

---

## 9. Operational Governance Note (GitHub Branch Protection)

During independent post-merge verification of PR #92 on `main@87c2253`, it was observed that GitHub API currently reports `protected=false` on `main` (status-check enforcement is not enforced at the GitHub repository settings layer on this free personal repository).
- **Mitigation Discipline:** Until repository-level branch protection is explicitly configured by the repository owner as a separate infrastructure task, every W6 PR (`W6-0` through `W6-D`) MUST continue to enforce the strict manual governance gate:
  1. Exact authorized file scope verified via `git diff --name-only origin/main`.
  2. Full hosted GitHub Actions CI PASS on the exact PR HEAD SHA.
  3. Independent GPT `APPROVE` citing the exact PR HEAD SHA and verified CI jobs before any merge.
  4. Post-merge verification of `Factory Core & Scientific Center Tests` AND `Trusted GitHub Actions Evidence Collector` on the exact new `main` merge SHA before formal closure in Issue #16.
