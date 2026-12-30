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
1. The factory does not maintain a structured **Cognitive Episode Model** linking context, competing hypotheses, cryptographically pre-registered predictions, receipts, verdicts, operational failures, scientific refutations, and post-outcome candidate lessons across runs.
2. There is no **Hypothesis Graph** tracking support, refutation, supersession, and dependencies between hypotheses over time.
3. There is no context-aware **Evidence Memory** or **Experience Retrieval** layer that distinguishes *exact context equivalence* from *partial analogy* or *incompatible context*.
4. There is no **Contradiction Engine** detecting conflicts between new verified results and prior verified results without silently overwriting history.
5. Scientific negative outcomes (refuted, challenged, leaked, failed negative control) and operational failures (sandbox exit errors, authorization failures, verifier operational refusals) are rejected cleanly by W5, but are **not separately indexed** to prevent blind repetition without confusing infrastructure crashes with scientific falsification.
6. Uncertainty estimates are not systematically **calibrated against cryptographically pre-registered predictions** (separating binary probability scoring rules from continuous metric interval scoring rules), and the planner lacks a quantitative **Experiment Prioritizer** selecting the next experiment by expected uncertainty reduction (`VoI`), cost, and risk.

**Goal of W6 (`Cognitive Experience & Learning Core`):** Build a deterministic, fail-closed, provenance-bound experience and learning layer **above and alongside** frozen W5 — enabling cumulative cognitive improvement across episodes while making it **structurally impossible** for unverified beliefs, repeated model assertions, operational crashes, or raw experience memory to masquerade as authoritative UPKB facts or self-promote active models.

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
  - `w5_experiment_scheduler.py`: `ExperimentScheduler`, `ToolAllowlistRegistry`, `DEFAULT_TOOL_ALLOWLIST_REGISTRY` (notably hashes declarative `protocol.steps` into `protocol_digest`)
  - `w5_execution_auth.py`: Ed25519 signing/verification, `jcs_sha256`, `parse_strict_json`, `build_execution_binding_manifest`, `verify_execution_receipt_dag`
  - `w5_execution_supervisor.py`: `ControlledSandboxSupervisor`, `ExecutionLedgerStore`, `verify_git_worktree_clean`, `_export_git_head_tar_bytes`, `_run_unittest_node_live`
  - `w5_linux_sandbox.py` & `w5_windows_sandbox.py`: Linux `bubblewrap` & Windows `AppContainer` + Win32 Job Object backends with independent literal entrypoint pins
  - `w5_handler_v2.py`: `scientific_center.chronological_holdout_eval_v2` (`2.0.0`), `W5_S3_HANDLER_V2_TOOL_REGISTRY`, `validate_handler_v2_experiment_spec`, unconditional host post-verifier `verify_handler_v2_evidence_diagnostics`
  - `w5_independent_critic.py`: `IndependentCritic`, `CANONICAL_CRITIC_CHECKS` (`CRITIC_CHK_01_S3_DAG`..`CRITIC_CHK_07_OVERCLAIM`), `W5S4TrustBundle`, `CriticPolicy`
  - `w5_verification_gate.py`: `IndependentVerificationGate`, `VerificationDecisionVerifier`, `W5S4ReviewLedgerStore` (TOCTOU/symlink/junction/reparse-point & authoritative-UPKB rejection guards)
  - `w5_knowledge_proposal.py`: `KnowledgeProposalEngine`, `W5S5PublicationStagingStore`, `W5S5TrustBundle` (7 S5 roles: `proposal_author`, `publication_authorizer`, `bridge_executor`, `candidate_author`, `promotion_evaluator`, `promotion_authorizer`, `post_switch_verifier` + embedded `W5S4TrustBundle`), `_ASSERTION_CANDIDATE_KEYS`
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
Direct `git grep` and `git ls-tree` inspection on `origin/main@87c225387f847b802f27c1f238177b7ec9f173b7` confirms:
1. **`FRA-182` recovery governance contracts do NOT currently exist in `origin/main@87c2253`** (`git grep -i "FRA-182" origin/main` returns 0 matches).
2. **`Common Schema Package` does NOT currently exist in `origin/main@87c2253`** (`git grep -i "common.schema" origin/main` returns 0 matches).
3. All open PRs (`#42`–`#47`, `#59`, `#79`, `#82`–`#85`) are **Draft** and unmerged; W6 MUST NOT depend on any unmerged branch.

**Architectural Consequence (Zero Phantom Dependencies):**
- W6 MUST NOT import, cite as implemented, or depend on non-existent `FRA-182` or `Common Schema Package` modules.
- Instead, W6 SHALL:
  1. Reuse **existing, verified** identity/digest/signature primitives from `scientific_center/w5_execution_auth.py` (`jcs_sha256`, `parse_strict_json`, Ed25519 signing/verification) and bind an additive **`W6TrustBundle`** directly to `W5S5TrustBundle.bundle_digest` (Section 4.3).
  2. Reuse **existing** crash-recovery patterns from `W5S4ReviewLedgerStore` / `W5S5PromotionLedgerStore` and emit `UPKB/SCHEMA/checkpoint.schema.json`-compatible episode checkpoints.
  3. Reserve **exactly four unified, nullable, forward-compatible optional fields** on `CognitiveEpisode v1` (consistent across Sections 1.3, 5.1, and 6.3):
     - `recovery_checkpoint_ref` (`string | null`, 64-hex SHA-256 of exported `checkpoint.schema.json`)
     - `fra182_reentry_authorization_digest` (`string | null`, 64-hex SHA-256)
     - `fra182_witness_evidence_digest` (`string | null`, 64-hex SHA-256)
     - `common_identity_schema_version` (`string | null`, semantic version string when adopted; `null` while absent from `main`)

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
|                        (Authenticated by Additive W6TrustBundle)                  |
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
|               [8. LearningReviewGate]     ---> (CandidateLesson v1 ONLY;          |
|                           |                     Handoff Adapter -> Frozen W5-S5)  |
+---------------------------|-------------------------------------------------------+
                            |
        +-------------------+-------------------+
        v                                       v
[Isolated W6ExperienceStore]         [Frozen W5 Governance Boundary]
(Non-authoritative SQLite WAL,       - Authoritative UPKB write: ONLY via
 hash-chain, TOCTOU guard,             CandidateLesson Adapter -> Frozen W5-S5-A/B
 rejects 0001-0006 UPKB DBs)           (KnowledgeProposalEngine -> UPKBSQLBridge)
                                     - Calibrator/Prioritizer activation: ONLY via
                                       Frozen W5-S5-C (PromotionEvaluator -> Gate)
```

### 3.1 Component Responsibility Matrix

| # | Component | Module (Planned) | Primary Responsibility | Strict Non-Responsibility (Forbidden) |
|---|---|---|---|---|
| 0 | **`W6ExperienceStore`** | `w6_episode_graph.py` | Isolated, non-authoritative SQLite WAL persistence for episodes, graph edges, predictions, contradictions, scientific negative experiences, operational failure records, calibration snapshots, candidate lessons, and append-only event hash-chain with full TOCTOU/symlink/junction/reparse-point defense and `BEGIN IMMEDIATE` authoritative-UPKB (`0001–0006`) DB rejection. | MUST NEVER open, migrate, or write to an authoritative UPKB SQLite DB or mutate active model artifacts. |
| 1 | **`CognitiveEpisodeManager`** | `w6_episode_graph.py` | Owns the lifecycle FSM of a `CognitiveEpisode v1`, binding `ResearchTask`, `HypothesisSet`, `EvidenceBundle`, `ExperimentSpec`, cryptographically committed `PreRegisteredPrediction v1`, `ExecutionReceipt v1`, `CriticReport`, `VerificationAttestation v1` (or `NON_VERIFICATION_AUDIT` / operational failure telemetry), and recovery checkpoints. | MUST NEVER execute sandboxed tools or fabricate/modify W5 receipts. |
| 2 | **`HypothesisGraphEngine`** | `w6_episode_graph.py` | Maintains project-scoped directed typed graph of hypotheses, competing alternatives, predictions, supporting/refuting verified episodes, and supersession edges (`SUPPORTS`, `REFUTES`, `SUPERSEDES`, `COMPETES_WITH`, `DEPENDS_ON`, `INCONCLUSIVE_ON`). Enforces DAG acyclicity on `SUPERSEDES` and `DEPENDS_ON`. | MUST NEVER upgrade a hypothesis to `fact`, accept unverified self-loops as support, or emit `REFUTES` from an operational failure. |
| 3 | **`EvidenceMemoryIndex`** | `w6_experience_memory.py` | Indexes verified W5 evidence artifacts, Handler v2 diagnostics (`leakage_diagnostics`, `ood_diagnostics`, `observed_domains`), independence groups (`origin_fingerprint`), scientific negative outcomes (`CLOSED_REFUTED` / `CLOSED_ABSTAINED`), AND segregated operational failure records (`CLOSED_OPERATIONAL_FAILURE`) with full provenance digests. | MUST NEVER strip provenance, merge distinct projects, discard failed/abstained runs, or conflate operational crashes with scientific refutation. |
| 4 | **`ContradictionEngine`** | `w6_experience_memory.py` | Detects and records structured contradictions (`DIRECT_NUMERIC_CONFLICT`, `POLARITY_REVERSAL`, `DOMAIN_BOUNDARY_CONFLICT`, `TEMPORAL_DRIFT_CONFLICT`) across verified episodes and active hypotheses without mutating or deleting historical records. | MUST NEVER silently overwrite or auto-retract an earlier verified record in UPKB. |
| 5 | **`ExperienceRetriever`** | `w6_experience_memory.py` | Context-aware deterministic retrieval returning ranked past episodes partitioned strictly into `EXACT_CONTEXT_MATCH`, `PARTIAL_CONTEXT_ANALOGY` (with mandatory `context_deltas` and `applicability_warnings`), and rejected `INCOMPATIBLE_CONTEXT`. | MUST NEVER present an analogy as context-equivalent proof or cross `project_id` boundaries. |
| 6 | **`UncertaintyCalibrator`** | `w6_learning_prioritizer.py` | Computes strictly segregated deterministic calibration metrics on **cryptographically pre-registered** predictions matched to independently verified outcomes: (a) Brier Score / equal-width-bin ECE / overconfidence gap ONLY for `binary_event_probability`; (b) MAE / RMSE / empirical interval coverage ONLY for `continuous_metric_interval`. Enforces fail-closed `INSUFFICIENT_EVIDENCE` abstention. | MUST NEVER mix binary probability and continuous metric scoring, score post-hoc predictions, treat operational failures as `y=0`, or activate new parameters without `W5-S5-C`. |
| 7 | **`ExperimentPrioritizer`** | `w6_learning_prioritizer.py` | Ranks candidate next experiments by bounded expected information gain (`VoI` — discriminating competing hypotheses or resolving high-severity contradictions), budget cost, risk, and **anti-repeat guard** against scientifically refuted approaches (`CLOSED_REFUTED`) lacking a typed `new_rationale`. | MUST NEVER execute experiments or issue `ExecutionAuthorization` tokens. |
| 8 | **`LearningReviewGate`** | `w6_learning_prioritizer.py` | Independent review gate validating synthesized `CandidateLesson v1` records using dedicated `W6TrustBundle` Ed25519 keys (`episode_author`, `experience_synthesizer`, `learning_critic`, `learning_verifier`). Emits `CANDIDATE_ONLY` lessons and passes strictly typed inputs to the `CandidateLesson -> W5-S5` Handoff Adapter (Section 5.3). | MUST NEVER write to authoritative UPKB (`authoritative_upkb_committed=False`) or promote weights directly. |

---

## 4. Epistemic Type System, Trust Model & 12 Hard Invariants (`W6-I01`–`W6-I12`)

### 4.1 Non-Collapsible Epistemic Lattice
W6 enforces strict type separation. Every object carries an explicit immutable `epistemic_class`:

| `epistemic_class` | Origin / Trust Proof | Allowed Downstream Use | Strictly Forbidden |
|---|---|---|---|
| `verified_execution_evidence` | Bound to verified `ExecutionReceipt v1` + Handler v2 diagnostics + `VerificationAttestation v1 (VERIFIED)` | Supports/refutes hypotheses, feeds calibration & contradiction checks, qualifies for `W5-S5` handoff | Direct UPKB write bypassing `T10`/`T11` |
| `hypothesis` | Generated by `W5-S1` `HypothesisEngine` or proposed in `HypothesisGraph` | Competing explanation, target of predictions & experiments | Self-support, counting as `fact`, raising confidence by repetition |
| `preregistered_prediction` | Signed by `episode_author` (`W6TrustBundle`) and committed into `ExperimentSpec.protocol.steps` (`preregistered_prediction_digest=<64-hex>`) **before** `ExecutionAuthorization` | Scored against verified outcome by `UncertaintyCalibrator` under its strict `prediction_kind` | Post-hoc creation/editing after authorization/execution starts |
| `negative_experience` | Bound to verified scientific negative outcomes (`CLOSED_REFUTED`: `REJECT`/`CHALLENGE`/`LEAKAGE`/`NEGATIVE_CONTROL_FAIL`; or `CLOSED_ABSTAINED`: `OOD`/`ABSTAIN`/`INSUFFICIENT_SUPPORT`) | Indexed in `EvidenceMemoryIndex`, surfaced by `ExperienceRetriever`; `CLOSED_REFUTED` enforces anti-repeat guard | Being discarded, hidden, or coerced into `VERIFIED` |
| `operational_failure_record` | Bound to pre-receipt authorization failure, sandbox non-zero exit/quota/timeout (`ExecutionTelemetryEnvelope v2 execution_succeeded=False`), or `VerificationDecisionEnvelope v1 (verdict="REFUSED")` | Indexed separately for operational diagnostics and retry hygiene | Creating `REFUTES` edges in `HypothesisGraph`, entering calibration as `y=0`, or treating infra crashes as scientific falsification |
| `contradiction_record` | Emitted by `ContradictionEngine` linking two provenance-bound records | Elevates uncertainty, blocks silent consensus, prioritizes discriminating experiment | Silently deleting/overwriting either conflicting record |
| `candidate_lesson` | Synthesized from verified episodes + contradictions + bounds; reviewed via `LearningReviewGate` (`W6TrustBundle`) | Reusable advisory context (`CANDIDATE_ONLY`) or input to `CandidateLesson -> W5-S5` Adapter (Section 5.3) | Automatic upgrade to authoritative UPKB `fact` or active weights |

### 4.2 Additive `W6TrustBundle` & Explicit Cryptographic Role Binding
Frozen `W5S5TrustBundle` (`scientific_center/w5_knowledge_proposal.py`) pins seven S5-specific roles (`proposal_author`, `publication_authorizer`, `bridge_executor`, `candidate_author`, `promotion_evaluator`, `promotion_authorizer`, `post_switch_verifier`) plus its embedded `W5S4TrustBundle`. It does **not** define W6 cognitive roles.

Rather than overloading S5 keys or relying on unauthenticated agent IDs, W6 introduces an **additive, root-authenticated, deeply frozen `W6TrustBundle`** (`__slots__`, recursive `MappingProxyType`, Ed25519 root signature verified against `pinned_trust_root_pubkeys`, `trust_bundle_version`, `trust_bundle_epoch`, `issued_at`, `expires_at`, `max_age_seconds`, `revocation_snapshot_version`, `revocation_snapshot_seq`, `revoked_w6_key_ids`, `revoked_w6_pubkeys`) that:
1. Cryptographically binds `s5_trust_bundle_digest = s5_trust_bundle.bundle_digest` (linking W6 trust anchors to the active W5 trust root without editing `W5S5TrustBundle`).
2. Explicitly pins four disjoint W6 Ed25519 role maps (`agent_id -> {key_id: pubkey_hex}`, with `key_id == sha256(pubkey_hex)`):
   - **`pinned_episode_author_pubkeys`** (`episode_author`): signs `CognitiveEpisode` transitions and `PreRegisteredPrediction v1` commitments.
   - **`pinned_experience_synthesizer_pubkeys`** (`experience_synthesizer`): signs proposed `CandidateLesson v1` drafts.
   - **`pinned_learning_critic_pubkeys`** (`learning_critic`): signs independent critique envelopes auditing applicability bounds, analogy caveats, and unresolved contradictions.
   - **`pinned_learning_verifier_pubkeys`** (`learning_verifier`): signs final `LearningReviewEnvelope` verdicts (`APPROVED_CANDIDATE_ONLY` | `REJECTED` | `ABSTAIN`).
3. Enforces strict separation: within any `LearningReviewGate` evaluation, `episode_author_id`, `experience_synthesizer_id`, `learning_critic_id`, and `learning_verifier_id` MUST have pairwise-distinct canonical ASCII agent IDs (case-insensitive collision check, placeholder ID ban) AND pairwise-distinct Ed25519 public keys.

### 4.3 Mandatory Invariants (`W6-I01`–`W6-I12`)
- **`W6-I01` (Strict Project Isolation):** Every W6 contract, store query, graph traversal, retrieval, and contradiction check is scoped to a single `project_id` validated against `allowed_projects`. Cross-project edges, reads, or merges fail closed with `PermissionError("w6_project_isolation_violation")`.
- **`W6-I02` (Zero Authoritative Bypass):** `W6ExperienceStore` inspects `sqlite_master` inside `BEGIN IMMEDIATE` BEFORE `PRAGMA journal_mode=WAL` or any DDL and refuses to open any database containing authoritative UPKB (`0001–0006`) or World Intelligence tables (`projects`, `claims`, `evidence`, `world_assertions`, `world_events`, etc.) with zero bytes modified. Every `LearningReviewGate` output hard-sets `authoritative_upkb_committed = False` and `active_weights_mutated = False`.
- **`W6-I03` (Anti-Echo-Chamber / Zero Repetition Weight):** Repeating the same claim, hypothesis, or model text `k` times without a new distinct verified `ExecutionReceipt v1` (`execution_id` + `output_digest`) or a new distinct `SourceCandidate` `independence_group` (`origin_fingerprint`) contributes **exactly `0.0` incremental evidence weight** and MUST NOT change confidence, calibration, or epistemic class.
- **`W6-I04` (Cryptographic Pre-Registration Integrity — Anti-Backdating of Signed Commitment):** A `PreRegisteredPrediction v1` is valid for calibration ONLY IF ALL four conditions hold:
  1. The `episode_author` signs the prediction payload with its pinned Ed25519 key in `W6TrustBundle` (`signature_algorithm = "Ed25519"`), producing the complete signed object `signed_prediction` (containing `prediction_payload_digest = jcs_sha256(unsigned_prediction)`, `committed_at`, `episode_author_id`, `episode_author_key_id`, `signature_algorithm`, and `signature`) and its full-envelope digest **`signed_prediction_digest = jcs_sha256(signed_prediction)`**.
  2. The bound frozen `ExperimentSpec.protocol.steps` contains **exactly one** canonical token matching `^.*\bpreregistered_prediction_digest=([0-9a-f]{64})\b.*$` whose digest equals **`signed_prediction_digest`** (NOT merely `prediction_payload_digest`). Because frozen `w5_experiment_scheduler.py` hashes normalized `protocol.steps` directly into `protocol_digest` -> `ExecutionBindingManifest.execution_request_digest`, the pre-execution commitment binds the **complete Ed25519 signature, key ID, algorithm, and `committed_at`** before authorization.
  3. The signed `ExecutionAuthorization` (signed by W5 `authorizer`) and signed `ExecutionTelemetryEnvelope v2` (`factory.w5.execution-telemetry-envelope`, `contract_version: 2`, signed by W5 `attestor`) bind that exact `protocol_digest` and `experiment_spec_digest` — cryptographically proving that the valid Ed25519-signed prediction already existed **before** execution authorization and sandbox launch (blocking post-authorization signing of a pre-committed unsigned draft), without modifying any frozen W5 contract.
  4. `committed_at <= authorization.issued_at <= execution_receipt.started_at`, AND `signed_prediction_digest` is committed in `W6ExperienceStore` prior to `OUTCOME_RECORDED`.
  Any violation fails closed (`PermissionError("w6_preregistration_binding_invalid")`).
  *(Residual trust disclosure: under `ci_same_host_supervisor`, collusion of all local signing keys is out-of-scope; under honest independent W5/W6 key holders, both post-execution backdating and post-authorization signing are cryptographically blocked.)*
- **`W6-I05` (Segregated Negative Experience & Operational Failure Discipline):**
  - Scientific negative outcomes (`CLOSED_REFUTED`: `LEAKAGE`, `NEGATIVE_CONTROL_FAIL`, `SCIENTIFIC_REFUTATION`, `CRITIC_CHALLENGE`) and epistemic abstentions (`CLOSED_ABSTAINED`: `OOD`, `INSUFFICIENT_SUPPORT`, `SCIENTIFIC_ABSTAIN`) are preserved as `negative_experience`.
  - Operational failures (`CLOSED_OPERATIONAL_FAILURE`: `AUTH_PRECHECK_FAILURE`, `SANDBOX_LAUNCH_ERROR`, `SANDBOX_EXIT_ERROR`, `SANDBOX_QUOTA_OR_TIMEOUT`, `VERIFIER_OPERATIONAL_REFUSAL`) are preserved as `operational_failure_record` and **MUST NEVER** emit `REFUTES` edges in `HypothesisGraph` or enter calibration as `y=0`.
  - `ExperimentPrioritizer` blocks re-proposing a matching `(hypothesis_signature, protocol_signature, context_signature)` from `CLOSED_REFUTED` unless the requester supplies an explicit structured `new_rationale` referencing a changed variable, new independent `dataset_fingerprint`, or resolved confounder.
- **`W6-I06` (Similarity vs. Equivalence Separation):** `ExperienceRetriever` NEVER conflates similar contexts with equivalent contexts. Every retrieved record carries an explicit `match_tier`:
  - `EXACT_CONTEXT_MATCH`: identical `project_id`, identical sorted `domains`, identical `tool_id` + `tool_version`, identical `feature_schema_signature`, and compatible `context_constraints`.
  - `PARTIAL_CONTEXT_ANALOGY`: same `project_id` with non-empty domain/structural overlap but >= 1 mismatch; MUST populate non-empty `context_deltas` and `applicability_warnings`, and carries `equivalence_claim = False`.
  - `INCOMPATIBLE_CONTEXT`: excluded from positive transfer (cross-project rejected outright; disjoint domains / OOD flagged incompatible).
- **`W6-I07` (Non-Destructive Contradiction Preservation):** Detecting a contradiction emits an append-only `ContradictionRecord v1` referencing both immutable episode/evidence digests and marks affected hypotheses as `CONTESTED` in `HypothesisGraph`. Neither underlying episode is deleted or overwritten; unresolved `HIGH` contradictions block overconfident `CandidateLesson` approval and `W5-S5` handoff.
- **`W6-I08` (Honest Insufficiency & Abstention):** Whenever effective independent verified observations `< min_calibration_samples` (default `5`), distinct `independence_groups < min_independence_groups` (default `2`), context is `OOD` / `PARTIAL_CONTEXT_ANALOGY` only, or an unresolved `HIGH` contradiction exists, W6 MUST emit explicit `ABSTAIN` / `INSUFFICIENT_EVIDENCE`.
- **`W6-I09` (Cryptographic Role Separation via `W6TrustBundle`):** `LearningReviewGate` verifies Ed25519 signatures and distinct role keys/IDs against `W6TrustBundle` across `episode_author`, `experience_synthesizer`, `learning_critic`, and `learning_verifier` (zero self-review, zero unauthenticated agent-ID checks).
- **`W6-I10` (Deterministic Pure-Stdlib Numerics & Canonical Hashing):** All W6 computation uses pure Python stdlib (`math.fsum`, explicit `round(..., 6)`, `allow_nan=False`, rejecting `NaN`/`Inf`/`bool` as numeric), canonical JCS SHA-256 (`jcs_sha256`), and deterministic tie-breaking by canonical ID — guaranteeing bit-identical outputs on Linux and Windows.
- **`W6-I11` (Honest Crash Recovery & Local Tamper-Detection Scope):**
  - **Guaranteed locally (`ci_same_host_supervisor`):** Every episode transition writes an append-only hash-chained `W6EpisodeEventRecord` inside `BEGIN IMMEDIATE` with deterministic `idempotency_key`. After an abrupt process crash, `recover_episode(episode_id)` verifies the complete hash-chain AND replays all events against materialized tables (detecting in-place SQLite tampering even if triggers are dropped), restores unfinished reasoning state without duplicating transitions, and exports an `UPKB/SCHEMA/checkpoint.schema.json`-compatible checkpoint.
  - **Explicitly NOT guaranteed while `external_anti_rollback=False`:** Protection against a privileged host administrator restoring the entire local SQLite file to an earlier, internally self-consistent snapshot (full-store rollback). Every recovery report and conformance report MUST explicitly declare `full_store_rollback_protected = False` and `external_anti_rollback = False` until an external immutable witness/anchor exists.
- **`W6-I12` (Zero-Exemption Conformance & Honest Trust Tier):** Live W6 conformance matrix executes every canonical node `W6-01`–`W6-24` from committed Git `HEAD` (`git -c core.autocrlf=false archive <HEAD>`), enforces zero-exemption `git status --porcelain=v1 --untracked-files=all --ignored`, and honestly declares `trust_tier="ci_same_host_supervisor"`, `external_anti_rollback=False`, and `full_store_rollback_protected=False`.

---

## 5. Canonical Contracts, Internal Storage Records & W5-S5 Handoff Adapter

### 5.1 Public JSON Schema Contracts (7 Draft 2020-12 Schemas Planned in `UPKB/SCHEMA/w6/`)
All 7 public schemas MUST specify `"$schema": "https://json-schema.org/draft/2020-12/schema"`, `"additionalProperties": false`, `"contract_version": 1`, strict SHA-256 hex patterns (`^[0-9a-f]{64}$`), and canonical UTC timestamps. None alter any frozen `UPKB/SCHEMA/w5/*` file.

| # | Contract ID | Planned Schema Path | Stage | Key Bound Digests & Mandatory Fields |
|---|---|---|---|---|
| 1 | `factory.w6.cognitive-episode` | `UPKB/SCHEMA/w6/cognitive_episode.schema.json` | `W6-A` | `episode_id`, `project_id`, `state`, `epistemic_class`, `context_profile` (`domains`, `constraints`, `tool_id`, `tool_version`, `feature_schema_signature`), `research_task_digest`, `hypothesis_set_digest`, optional `experiment_spec_digest`, `signed_prediction_digest`, `execution_authorization_digest`, `execution_telemetry_digest`, `execution_receipt_digest`, `critic_report_digest`, `verification_decision_digest`, `verification_attestation_digest`, `outcome_status`, `failure_category`, `recovery_checkpoint_ref` (nullable), `fra182_reentry_authorization_digest` (nullable), `fra182_witness_evidence_digest` (nullable), `common_identity_schema_version` (nullable), `episode_author_id`, `episode_author_key_id`, `signature_algorithm`, `signature`, `created_at`, `updated_at`, `episode_digest`. |
| 2 | `factory.w6.hypothesis-graph-edge` | `UPKB/SCHEMA/w6/hypothesis_graph_edge.schema.json` | `W6-A` | `edge_id`, `project_id`, `from_node_id`, `to_node_id`, `edge_kind` (`SUPPORTS` \| `REFUTES` \| `SUPERSEDES` \| `COMPETES_WITH` \| `DEPENDS_ON` \| `INCONCLUSIVE_ON`), `supporting_episode_id`, `supporting_episode_state` (forbids `CLOSED_OPERATIONAL_FAILURE` on `SUPPORTS`/`REFUTES`), `evidence_digest`, `independence_group_id`, `weight_claim` (`0.0` if non-independent), `created_at`, `edge_digest`. |
| 3 | `factory.w6.preregistered-prediction` | `UPKB/SCHEMA/w6/preregistered_prediction.schema.json` | `W6-A` | `prediction_id`, `episode_id`, `project_id`, `hypothesis_id`, `prediction_kind` (`binary_event_probability` \| `continuous_metric_interval`), `target_observable` (binary: `criterion_met` \| `beats_negative_control` \| `hypothesis_verified`; continuous: `holdout_f1` \| `brier_score`), `predicted_probability` (required iff binary; `null` iff continuous), `predicted_point` / `predicted_lower` / `predicted_upper` / `nominal_coverage` (in `{0.50, 0.80, 0.90, 0.95}`, required iff continuous; `null` iff binary), `uncertainty_note`, `committed_at`, `episode_author_id`, `episode_author_key_id`, `signature_algorithm` (const `"Ed25519"`), `signature`, `prediction_payload_digest` (`jcs_sha256` of unsigned body), `signed_prediction_digest` (`jcs_sha256` of complete signed envelope including `signature`, `episode_author_key_id`, `signature_algorithm`, and `committed_at`). |
| 4 | `factory.w6.contradiction-record` | `UPKB/SCHEMA/w6/contradiction_record.schema.json` | `W6-B` | `contradiction_id`, `project_id`, `contradiction_kind` (`DIRECT_NUMERIC_CONFLICT` \| `POLARITY_REVERSAL` \| `DOMAIN_BOUNDARY_CONFLICT` \| `TEMPORAL_DRIFT_CONFLICT`), `severity` (`LOW` \| `MEDIUM` \| `HIGH`), `episode_a_id`, `episode_a_digest`, `episode_b_id`, `episode_b_digest`, `context_overlap`, `context_deltas`, `metric_delta`, `resolution_status` (`UNRESOLVED` \| `RESOLVED_BY_DISCRIMINATING_EXPERIMENT` \| `SCOPED_TO_DISTINCT_DOMAINS`), `detected_at`, `contradiction_digest`. |
| 5 | `factory.w6.experience-retrieval-result` | `UPKB/SCHEMA/w6/experience_retrieval_result.schema.json` | `W6-B` | `retrieval_id`, `project_id`, `query_context_digest`, `matches[]` (each with `episode_id`, `epistemic_class`, `match_tier` [`EXACT_CONTEXT_MATCH` \| `PARTIAL_CONTEXT_ANALOGY`], `equivalence_claim` [bool, `False` for analogy], `similarity_score`, `context_deltas[]`, `applicability_warnings[]`, `provenance_digest`, `is_negative_experience`, `is_operational_failure`), `excluded_incompatible_count`, `insufficient_evidence` (bool), `retrieved_at`, `retrieval_digest`. |
| 6 | `factory.w6.experiment-priority-plan` | `UPKB/SCHEMA/w6/experiment_priority_plan.schema.json` | `W6-C` | `plan_id`, `project_id`, `calibration_snapshot_digest`, `ranked_candidates[]` (each with `candidate_id`, `target_hypothesis_ids[]`, `resolves_contradiction_ids[]`, `expected_info_gain`, `estimated_cost_usd`, `risk_score`, `priority_score`, `anti_repeat_status` [`CLEAR` \| `BLOCKED_REFUTED_NO_NEW_RATIONALE` \| `ALLOWED_WITH_NEW_RATIONALE`], `new_rationale`), `abstain_recommended` (bool), `abstain_reasons[]`, `planned_at`, `plan_digest`. |
| 7 | `factory.w6.candidate-lesson` | `UPKB/SCHEMA/w6/candidate_lesson.schema.json` | `W6-C` | `lesson_id`, `project_id`, `epistemic_class` (const `"candidate_lesson"`), `target_subject`, `target_predicate`, `target_layer` (8 valid UPKB layers), `statement`, `applicability_scope` (`domains[]`, `constraints[]`, `out_of_scope[]`), `supporting_episode_digests[]`, `primary_verified_episode_id`, `refuting_or_caveat_episode_digests[]`, `unresolved_contradiction_ids[]`, `unresolved_high_contradiction_count`, `primary_calibration_kind` (`binary_event_probability` \| `continuous_metric_interval`), `binary_calibration_snapshot_digest` (nullable; required if `primary_calibration_kind == "binary_event_probability"`), `continuous_calibration_snapshot_digest` (nullable; required if `primary_calibration_kind == "continuous_metric_interval"`), `episode_author_id`, `experience_synthesizer_id`, `learning_critic_id`, `learning_verifier_id`, `review_verdict` (`APPROVED_CANDIDATE_ONLY` \| `REJECTED` \| `ABSTAIN`), `authoritative_upkb_committed` (const `false`), `active_weights_mutated` (const `false`), `w6_trust_bundle_digest`, `review_signatures` (`synthesizer_sig`, `critic_sig`, `verifier_sig`), `reviewed_at`, `lesson_digest`. |

### 5.2 Strictly Typed Internal Storage Structures (Non-Public `W6ExperienceStore` Records)
Two additional deterministic structures are stored internally inside `W6ExperienceStore` (strictly validated in Python with exact key sets, `allow_nan=False`, and `jcs_sha256` digests, rather than registered as external UPKB schemas):
1. **`W6EpisodeEventRecord` (`w6_episode_events` table):**
   - Fields: `sequence_no`, `event_id`, `project_id`, `episode_id`, `transition_id`, `idempotency_key`, `actor_id`, `actor_role`, `occurred_at`, `payload_json`, `previous_hash`, `event_hash` (`sha256` over canonical record including `previous_hash`).
   - Protected by SQLite `BEFORE UPDATE` and `BEFORE DELETE` abort triggers plus full-replay verification in `W6ExperienceStore.verify_integrity()`.
2. **`W6CalibrationSnapshot` (`w6_calibration_snapshots` table):**
   - Fields: `snapshot_id`, `project_id`, `prediction_kind` (`binary_event_probability` | `continuous_metric_interval`), `sample_count`, `independence_group_count`, `status` (`CALIBRATED` | `INSUFFICIENT_EVIDENCE`), `brier_score` (nullable; binary only), `ece` (nullable; binary only), `overconfidence_gap` (nullable; binary only), `mae` (nullable; continuous only), `rmse` (nullable; continuous only), `empirical_coverage` (nullable; continuous only), `per_nominal_coverage_stats` (nullable list of `{nominal_coverage, count, empirical_coverage, abs_error}`; continuous only), `aggregate_interval_calibration_error` (nullable; continuous only), `max_group_interval_error` (nullable; continuous only), `matched_episode_digests[]`, `computed_at`, `calibration_snapshot_digest` (`jcs_sha256` referenced by `ExperimentPriorityPlan.calibration_snapshot_digest` and `CandidateLesson`).

### 5.3 Deterministic `CandidateLesson v1 -> Frozen W5-S5` Handoff Adapter
W6 NEVER writes to UPKB directly. To propose an approved `CandidateLesson v1` for authoritative UPKB publication, W6 defines a read-only adapter `build_w5_s5_proposal_inputs_from_candidate_lesson(...)` (implemented in `W6-C`) targeting the exact frozen signature of `KnowledgeProposalEngine.create_proposal(...)` (`scientific_center/w5_knowledge_proposal.py:2833-2872`).

#### 5.3.1 Required Input Structure: `W6PrimaryVerifiedW5Bundle`
The caller MUST supply a frozen typed bundle `W6PrimaryVerifiedW5Bundle` holding the **real, unmodified** upstream W5-S3 + W5-S4 artifacts for `candidate_lesson.primary_verified_episode_id` (zero synthetic reconstruction):
- `decision_envelope: Mapping[str, Any]` (signed W5-S4 `VerificationDecisionEnvelope v1` with `verdict == "VERIFIED"`)
- `verification_attestation: Mapping[str, Any]` (signed W5-S4 `VerificationAttestation v1`)
- `research_task: Mapping[str, Any]` (`factory.w5.research-task`)
- `hypothesis_set: Mapping[str, Any]` (`factory.w5.hypothesis-set`)
- `evidence_bundle: Mapping[str, Any]` (`factory.w5.evidence-bundle`)
- `experiment_spec: Mapping[str, Any]` (`factory.w5.experiment-spec`)
- `manifest: Mapping[str, Any]` (`ExecutionBindingManifest`)
- `execution_receipt: Mapping[str, Any]` (`factory.w5.execution-receipt`, real OS sandbox Handler v2 receipt)
- `raw_provenance_receipt: str` (signed W5-S3 provenance receipt JSON string, `contract_version: 2`)
- `telemetry_envelope: Mapping[str, Any]` (signed W5-S3 `ExecutionTelemetryEnvelope v2` — `factory.w5.execution-telemetry-envelope`, `contract_version: 2`)
- `source_actor_provenance: Mapping[str, Any]` (signed W5 source actor provenance)
- `recording_provenance: Mapping[str, Any]` (signed W5 execution recording provenance)
- `critic_report: Mapping[str, Any]` (`factory.w5.critic-report`)
- `critic_review_envelope: Mapping[str, Any]` (signed W5-S4 `CriticReviewEnvelope v1`)
- `input_artifacts: Mapping[str, bytes]` (raw staged dataset bytes)
- `output_artifacts: Mapping[str, bytes]` (raw Handler v2 output bytes)

#### 5.3.2 Fail-Closed Preconditions (Abort with `PermissionError`, Zero Staging/UPKB Writes)
1. `candidate_lesson["review_verdict"] == "APPROVED_CANDIDATE_ONLY"` and `authoritative_upkb_committed is False`.
2. All `W6TrustBundle` signatures (`synthesizer_sig`, `critic_sig`, `verifier_sig`) verify cleanly with pairwise-distinct agents and Ed25519 keys.
3. `candidate_lesson["unresolved_high_contradiction_count"] == 0` (any unresolved `HIGH` contradiction hard-blocks proposal generation).
4. **Strict Calibration Snapshot Sufficiency & Selection Rule:**
   - The adapter selects the primary `W6CalibrationSnapshot` strictly via `candidate_lesson["primary_calibration_kind"]`:
     - If `"binary_event_probability"`: MUST load the snapshot matching `binary_calibration_snapshot_digest` and verify `prediction_kind == "binary_event_probability"`.
     - If `"continuous_metric_interval"`: MUST load the snapshot matching `continuous_calibration_snapshot_digest` and verify `prediction_kind == "continuous_metric_interval"`.
   - The primary snapshot MUST have `status == "CALIBRATED"`. If a secondary snapshot digest is also attached on `candidate_lesson`, it MUST ALSO have `status == "CALIBRATED"`. If **any** bound snapshot has `status == "INSUFFICIENT_EVIDENCE"` (or digest mismatch), the adapter MUST abort fail-closed (`PermissionError("w6_handoff_insufficient_calibration_evidence")`).
5. Every upstream digest in `W6PrimaryVerifiedW5Bundle` (`research_task`, `hypothesis_set`, `experiment_spec`, `execution_receipt`, `critic_report`, `verification_attestation`) MUST match the stored `CognitiveEpisode` record for `primary_verified_episode_id` in `W6ExperienceStore`.
6. **Mandatory Verified `source_epistemic_basis` Extraction (W5-C15 Compliance):** The adapter MUST parse `primary_bundle.output_artifacts["experiment_metrics_output.json"]` via strict JSON (`parse_strict_json`), extract `claimed_epistemic_status`, validate it against frozen `VALID_EMPIRICAL_BASES`, and bind `verified_artifact_basis = claimed_epistemic_status`. If `experiment_metrics_output.json` is absent, malformed, or lacks a valid `claimed_epistemic_status`, the adapter MUST abort fail-closed (`PermissionError("w6_handoff_missing_verified_epistemic_basis")`). The adapter MUST NEVER fabricate or escalate `source_epistemic_basis` from `CandidateLesson` fields.

#### 5.3.3 Exact Deterministic Confidence & Epistemic Status Rules
- **Confidence Formula (Segregated by `primary_calibration_kind`, ZERO undefined `calibration_error`):**
  - If `primary_calibration_kind == "binary_event_probability"`:
    `raw_conf = round(1.0 - max(snapshot.ece, max(snapshot.overconfidence_gap, 0.0)), 6)`
  - If `primary_calibration_kind == "continuous_metric_interval"`:
    `raw_conf = round(max(0.0, snapshot.empirical_coverage - snapshot.aggregate_interval_calibration_error), 6)`
  - `has_caveats = bool(candidate_lesson["refuting_or_caveat_episode_digests"] or candidate_lesson["unresolved_contradiction_ids"])`
  - `caveat_cap = 0.90 if has_caveats else 0.95`
  - `confidence = round(min(max(raw_conf, 0.0), caveat_cap), 6)`
  - `uncertainty = round(1.0 - confidence, 6)` (guaranteed within `[0.0, 1.0]`)
- **Epistemic `target_status` & `target_category` Mapping (Exact `EPISTEMIC_STATUS_TO_CATEGORY` & `W5-C15` Parity in Frozen `w5_knowledge_proposal.py:182-198`):**
  - If `len(unresolved_contradiction_ids) > 0` (`LOW`/`MEDIUM` only; `HIGH` already blocked): `target_status = "disputed"`, `target_category = "hypothesis"`.
  - Else if `len(refuting_or_caveat_episode_digests) > 0` OR `verified_artifact_basis not in {"observed", "derived"}`: `target_status = "inferred"`, `target_category = "hypothesis"` (enforcing `W5-C15`: a non-empirical basis can NEVER be escalated to `target_category = "fact"`).
  - Else (`verified_artifact_basis in {"observed", "derived"}`, zero contradictions, zero caveats): `target_status = "observed"` (if `len(supporting_episode_digests) == 1`) or `"derived"` (if `len(supporting_episode_digests) > 1`), `target_category = "fact"`.

#### 5.3.4 Complete Argument Mapping Table to Frozen `KnowledgeProposalEngine.create_proposal(...)`

| Frozen `create_proposal()` Argument | Adapter Mapping / Passthrough Rule |
|---|---|
| `decision_envelope`, `verification_attestation`, `research_task`, `hypothesis_set`, `evidence_bundle`, `experiment_spec`, `manifest`, `execution_receipt`, `raw_provenance_receipt`, `telemetry_envelope`, `source_actor_provenance`, `recording_provenance`, `critic_report`, `critic_review_envelope`, `input_artifacts`, `output_artifacts` | **Verbatim passthrough** from `W6PrimaryVerifiedW5Bundle` (zero mutation, zero synthetic regeneration; all digests cross-checked against `primary_verified_episode_id`). |
| `expected_input_digest` | `primary_bundle.execution_receipt["input_digest"]` |
| `expected_output_digest` | `primary_bundle.execution_receipt["output_digest"]` |
| `assertion_candidate` | Exact frozen `_ASSERTION_CANDIDATE_KEYS`: `subject = target_subject`, `predicate = target_predicate`, `layer = target_layer`, `object_value = canonical JSON({statement, lesson_digest, applicability_scope, refuting_or_caveat_episode_digests, unresolved_contradiction_ids})`, `version = 1` (`ASSERT_NEW`) or `expected_active_version + 1` (`SUPERSEDE_REVISION`), `confidence` & `uncertainty` per Section 5.3.3, `valid_time = observed_time = execution_receipt["finished_at"]`, `supersedes_assertion_id = None` or `expected_active_assertion_id`. |
| `target_status`, `target_category` | Per exact `EPISTEMIC_STATUS_TO_CATEGORY` & `W5-C15` rule in Section 5.3.3. |
| `source_epistemic_basis` | Exact `verified_artifact_basis` extracted fail-closed from `primary_bundle.output_artifacts["experiment_metrics_output.json"]["claimed_epistemic_status"]` (Section 5.3.2 Precondition 6; guaranteed identical to the verified output artifact so `_extract_verified_empirical_basis()` never encounters a mismatch or unverified escalation). |
| `source_lineage` | Exact 1-to-1 `tuple(src["source_id"] for src in primary_bundle.evidence_bundle["sources"])` (matching frozen `_validate_source_lineage_exact`). |
| `operation_kind`, `expected_active_version`, `expected_active_assertion_id` | Explicit caller-specified `ASSERT_NEW` (`0`, `None`) or `SUPERSEDE_REVISION` (`>=1`, active ID). |
| `reason` | Deterministic audit string embedding `lesson_id` and `lesson_digest`. |
| `extra_upstream_participant_ids` | `(episode_author_id, experience_synthesizer_id, learning_critic_id, learning_verifier_id)` — enforces W5-S5 role separation between all 4 W6 roles and W5 `proposal_author`. |
| `task_evidence_v2_context` | Optional verbatim passthrough (`None` under default `evidence_mode="v1"`). |

Any contract mismatch, signature error, or policy violation aborts fail-closed with zero rows written to `W5S5PublicationStagingStore` and zero bytes modified in authoritative UPKB.

---

## 6. Cognitive Episode State Machine & Recovery Governance

### 6.1 Allowed Episode State Transitions
```text
OPEN
  --E01--> CONTEXT_RETRIEVED         (ExperienceRetriever query + digest recorded)
  --E02--> PREDICTION_PREREGISTERED  (Signed PreRegisteredPrediction committed BEFORE ExperimentSpec)
  --E03--> EXPERIMENT_BOUND          (ExperimentSpec with exact preregistered_prediction_digest token + Authorization bound)
  --E04--> OUTCOME_RECORDED          (Verified W5-S3 ExecutionReceipt v1 + W5-S4 Critic/Gate outcome bound)
  --E05--> CONTRADICTIONS_CHECKED    (ContradictionEngine scan complete; ContradictionRecords emitted if any)
  --E06--> LESSON_CANDIDATE_REVIEWED (LearningReviewGate independent review complete)
  --E07--> CLOSED_ARCHIVED           (Verified outcome archived; optional handoff adapter to frozen W5-S5)

Scientific Negative & Epistemic Abstention Terminal Branches (`epistemic_class = "negative_experience"`):
  OUTCOME_RECORDED / CONTRADICTIONS_CHECKED --E08--> CLOSED_REFUTED   (Verified Critic REJECT/CHALLENGE: LEAKAGE, NEGATIVE_CONTROL_FAIL, SCIENTIFIC_REFUTATION)
  CONTEXT_RETRIEVED / OUTCOME_RECORDED / CONTRADICTIONS_CHECKED / LESSON_CANDIDATE_REVIEWED
                                            --E09--> CLOSED_ABSTAINED (OOD, INSUFFICIENT_SUPPORT, SCIENTIFIC_ABSTAIN, unresolved HIGH contradiction)

Operational / Pre-Receipt Failure Terminal Branch (`epistemic_class = "operational_failure_record"`):
  OPEN / CONTEXT_RETRIEVED / PREDICTION_PREREGISTERED / EXPERIMENT_BOUND / OUTCOME_RECORDED
                                            --E10--> CLOSED_OPERATIONAL_FAILURE
    Minimum signed provenance required per source state (fail-closed if omitted):
      * From OPEN                    -> `episode_id`, `project_id`, `research_task_digest`, `hypothesis_set_digest`,
                                        `failure_category="PRE_CONTEXT_OPERATIONAL_ERROR"`, `error_code`,
                                        Ed25519 signature of `episode_author` (`W6TrustBundle`) on the transition event.
      * From CONTEXT_RETRIEVED       -> all OPEN fields + `retrieval_digest`,
                                        `failure_category="PRE_PREDICTION_OPERATIONAL_ERROR"`.
      * From PREDICTION_PREREGISTERED-> all CONTEXT_RETRIEVED fields + `signed_prediction_digest`,
                                        `failure_category="PRE_SPEC_OPERATIONAL_ERROR"`.
      * From EXPERIMENT_BOUND        -> all PREDICTION_PREREGISTERED fields + `experiment_spec_digest` +
                                        (a) pre-launch auth/binding failure: optional `authorization_digest` + `failure_category="AUTH_PRECHECK_FAILURE"`, OR
                                        (b) sandbox launch/exit/quota/timeout failure: signed W5 `ExecutionTelemetryEnvelope v2`
                                            (`execution_succeeded=False`) + `ExecutionReceipt v1` (if emitted).
      * From OUTCOME_RECORDED        -> all EXPERIMENT_BOUND fields + signed W5 `ExecutionReceipt v1` +
                                        signed W5 `VerificationDecisionEnvelope v1` (`verdict="REFUSED"`, `verification_attestation=None`,
                                        `failure_category="VERIFIER_OPERATIONAL_REFUSAL"`).
    Hard rule: CLOSED_OPERATIONAL_FAILURE NEVER creates `REFUTES` edges and NEVER enters calibration as `y=0`.

Crash Recovery Path:
  Any non-terminal state --E11--> INTERRUPTED_RECOVERY_PENDING --E12--> <verified last committed non-terminal state>
```

### 6.2 Forbidden Transitions (Fail-Closed)
- `OPEN -> OUTCOME_RECORDED` or `OPEN -> LESSON_CANDIDATE_REVIEWED` (skips context retrieval and cryptographic pre-registration).
- `EXPERIMENT_BOUND -> PREDICTION_PREREGISTERED` or `OUTCOME_RECORDED -> PREDICTION_PREREGISTERED` (post-hoc prediction / HARKing forbidden by `W6-I04`).
- `CLOSED_REFUTED -> CLOSED_ARCHIVED` or `CLOSED_REFUTED -> LESSON_CANDIDATE_REVIEWED` (terminal scientifically refuted episode cannot become positive verified lesson).
- `CLOSED_ABSTAINED -> LESSON_CANDIDATE_REVIEWED` (abstained episode cannot generate positive lesson).
- `CLOSED_OPERATIONAL_FAILURE -> CLOSED_REFUTED` or `CLOSED_OPERATIONAL_FAILURE -> LESSON_CANDIDATE_REVIEWED` (operational failure cannot be reclassified as scientific falsification or positive lesson).
- Any mutation or deletion of prior `w6_episode_events` rows (blocked by SQLite triggers + hash-chain full replay).

### 6.3 Crash Recovery & Forward Compatibility with Future `FRA-182` / `Common Schema Package`
- Every state transition appends an immutable hash-chained `W6EpisodeEventRecord` inside `BEGIN IMMEDIATE` with deterministic `idempotency_key = sha256(project_id|episode_id|transition_id|payload_digest)`.
- `export_episode_checkpoint(episode_id)` emits a valid `UPKB/SCHEMA/checkpoint.schema.json` document referencing the episode hash-chain tip, active/blocked hypotheses, unresolved contradictions, and evidence digests.
- The four unified nullable forward-compatibility slots (`recovery_checkpoint_ref`, `fra182_reentry_authorization_digest`, `fra182_witness_evidence_digest`, `common_identity_schema_version`) default to `null` while absent from `main`, and when populated MUST be validated (64-hex SHA-256 / strict semver) and bound into `episode_digest`.
- Consistent with `W6-I11`, recovery verification guarantees local hash-chain integrity and materialized-state consistency, while explicitly reporting `full_store_rollback_protected = False` and `external_anti_rollback = False`.

---

## 7. Deterministic Algorithmic Specifications (Pure Stdlib)

### 7.1 Strictly Segregated Uncertainty & Calibration (`UncertaintyCalibrator`)
`UncertaintyCalibrator` NEVER mixes `binary_event_probability` predictions with `continuous_metric_interval` predictions; each `prediction_kind` produces its own `W6CalibrationSnapshot`:

1. **Sufficiency Gate (Both Kinds):** Exclude any `CLOSED_OPERATIONAL_FAILURE` or unverified/post-hoc prediction. If valid matched count `N < min_calibration_samples` (default `5`) or distinct `independence_groups < 2`: emit `status = "INSUFFICIENT_EVIDENCE"`, `abstain = True`, all numeric metrics `None`.
2. **Mode A — `binary_event_probability`** (pairs `(p_i, y_i)` with `p_i in [0.0, 1.0]`, observed binary outcome `y_i in {0, 1}` for `criterion_met` | `beats_negative_control` | `hypothesis_verified`):
   - **Brier Score:** `brier_score = round(math.fsum((p_i - y_i) ** 2 for p_i, y_i in pairs) / N, 6)`.
   - **Expected Calibration Error (`ECE`, `B = 5` fixed equal-width bins `[0.0,0.2), ..., [0.8,1.0]`):**
     `ece = round(math.fsum((len(bin_b) / N) * abs(mean_pred_b - mean_obs_b) for non-empty bin_b), 6)`.
   - **Overconfidence Gap:** `overconfidence_gap = round(mean_pred - mean_obs, 6)`.
   - Continuous fields (`mae`, `rmse`, `empirical_coverage`, `per_nominal_coverage_stats`, `aggregate_interval_calibration_error`, `max_group_interval_error`) MUST be `None`.
3. **Mode B — `continuous_metric_interval`** (tuples `(point_i, lower_i, upper_i, nominal_i, v_obs_i)` where `v_obs_i` is the verified continuous metric `holdout_f1` or `brier_score` from `experiment_metrics_output.json` and `nominal_i` is restricted to discrete canonical levels `VALID_NOMINAL_COVERAGES = {0.50, 0.80, 0.90, 0.95}`):
   - **Stratified Per-Nominal Sufficiency Rule (Zero Cross-Level Cancellation):** Partition all `N` observations into exact strata `G` keyed by `nominal_i`. If ANY non-empty stratum `g` has sample count `n_g < min_group_samples` (default `5`), the entire snapshot MUST fail closed to `status = "INSUFFICIENT_EVIDENCE"`, `abstain = True`, all numeric metrics `None` (preventing an under-sampled stratum from hiding inside a larger aggregate).
   - **Per-Stratum Coverage & Absolute Error:** For each stratum `g` with nominal level `alpha_g` and `n_g >= min_group_samples`:
     - `empirical_coverage_g = round(math.fsum(1.0 for ... in g if lower_i <= v_obs_i <= upper_i) / n_g, 6)`
     - `abs_error_g = round(abs(empirical_coverage_g - alpha_g), 6)`
     - Store `{nominal_coverage: alpha_g, count: n_g, empirical_coverage: empirical_coverage_g, abs_error: abs_error_g}` in `per_nominal_coverage_stats` (sorted ascending by `nominal_coverage`).
   - **Aggregate Metrics (Computed Only When All Strata Pass Sufficiency):**
     - **MAE:** `mae = round(math.fsum(abs(point_i - v_obs_i) for ...) / N, 6)`
     - **RMSE:** `rmse = round(math.sqrt(math.fsum((point_i - v_obs_i) ** 2 for ...) / N), 6)`
     - **Overall Empirical Coverage:** `empirical_coverage = round(math.fsum(1.0 for ... if lower_i <= v_obs_i <= upper_i) / N, 6)`
     - **Stratified Weighted Absolute Interval Calibration Error (prevents under-coverage at `0.90` from cancelling over-coverage at `0.50`):**
       `aggregate_interval_calibration_error = round(math.fsum((n_g / N) * abs_error_g for g in G), 6)`
     - **Worst-Stratum Error:** `max_group_interval_error = round(max(abs_error_g for g in G), 6)`
   - Binary fields (`brier_score`, `ece`, `overconfidence_gap`) MUST be `None`.

### 7.2 Experiment Prioritization (`ExperimentPrioritizer`)
For each candidate experiment `c`:
1. **Anti-Repeat Gate (`W6-I05`):** Compute `approach_signature = jcs_sha256({"hypothesis_sig": ..., "protocol_sig": ..., "context_sig": ...})`. If `EvidenceMemoryIndex` contains a `CLOSED_REFUTED` episode (NOT `CLOSED_OPERATIONAL_FAILURE`) with the same `approach_signature` and `c.new_rationale` is empty or ungrounded -> set `anti_repeat_status = "BLOCKED_REFUTED_NO_NEW_RATIONALE"` and exclude from executable ranking.
2. **Expected Information Gain (`VoI`):** Using binary entropy `H(p) = -(p*log2(p) + (1-p)*log2(1-p))` (with `0*log2(0) = 0`), compute `expected_info_gain = round(max(0.0, H(p_prior) - expected_posterior_entropy), 6)`, plus a bounded `contradiction_bonus` (`+0.25` when `c` directly discriminates an unresolved `HIGH` contradiction).
3. **Priority Score:** `priority_score = round(expected_info_gain + contradiction_bonus - cost_weight * normalized_cost - risk_weight * risk_score, 6)`.
4. **Deterministic Ranking:** Sort descending by `(priority_score, expected_info_gain)`, tie-breaking ascending by `candidate_id`. If all candidates are blocked or exceed budget, return `abstain_recommended = True` with explicit `abstain_reasons`.

### 7.3 Contradiction Detection Taxonomy (`ContradictionEngine`)
Two verified episodes `A` and `B` in the same `project_id` (excluding `CLOSED_OPERATIONAL_FAILURE`) trigger a `ContradictionRecord v1` when their contexts overlap (`EXACT_CONTEXT_MATCH` or overlapping `domains` + same `target_hypothesis_signature`) and any of the following holds:
- `POLARITY_REVERSAL`: `A` supports (`VERIFIED` + criterion met) while `B` refutes (`CLOSED_REFUTED` / criterion failed) under `EXACT_CONTEXT_MATCH` (`severity = HIGH`).
- `DIRECT_NUMERIC_CONFLICT`: Same primary metric (`holdout_f1` or `brier_score`) under `EXACT_CONTEXT_MATCH` differs by `|v_A - v_B| > numeric_conflict_threshold` (default `0.15`, `severity = HIGH`).
- `DOMAIN_BOUNDARY_CONFLICT`: Opposing outcomes across partially overlapping contexts with distinct `domains` (`severity = MEDIUM`, guides scoping rather than global refutation).
- `TEMPORAL_DRIFT_CONFLICT`: Same exact context & tool but non-overlapping chronological windows with metric degradation exceeding `drift_threshold` (`severity = MEDIUM` or `HIGH`).

---

## 8. Sequential 5-PR Implementation Roadmap & Acceptance Matrix (`W6-01`–`W6-24`)

### 8.1 Sequential PR Plan
1. **PR 1 (`W6-0` — This PR, docs-only):** `docs/W6_0_COGNITIVE_EXPERIENCE_AND_LEARNING_CORE_SPEC_2026-12-30.md`. Zero code changes. Requires independent GPT `APPROVE` before opening `W6-A`.
2. **PR 2 (`W6-A` — Episode Model, `W6TrustBundle`, Schemas & Hypothesis Graph):** `UPKB/SCHEMA/w6/*.schema.json` (initial 3 schemas + additive `validate_upkb.py` registration), `scientific_center/w6_episode_graph.py`, `tests/test_w6_a_episode_graph.py` (`W6-01`–`W6-06`).
3. **PR 3 (`W6-B` — Evidence Memory, Context-Aware Retrieval & Contradiction Engine):** Remaining `UPKB/SCHEMA/w6/` schemas (2), `scientific_center/w6_experience_memory.py`, `tests/test_w6_b_memory_contradictions.py` (`W6-07`–`W6-12`).
4. **PR 4 (`W6-C` — Segregated Uncertainty Calibration, Experiment Prioritizer, `LearningReviewGate` & `W5-S5` Handoff Adapter):** Remaining `UPKB/SCHEMA/w6/` schemas (2), `scientific_center/w6_learning_prioritizer.py`, `tests/test_w6_c_calibration_prioritizer.py` (`W6-13`–`W6-18`).
5. **PR 5 (`W6-D` — Independent Cognitive Conformance Benchmark & Live 24-Node Matrix):** `scientific_center/w6_conformance.py`, `tests/test_w6_d_cognitive_conformance.py` (`W6-19`–`W6-24` + live 24-unique-node `git archive <HEAD>` matrix verified on Linux `bubblewrap` and Windows `AppContainer`).

### 8.2 Canonical Acceptance Criteria (`W6-01`–`W6-24`)

| Criterion | Stage | Verifies Capability / Invariant |
|---|---|---|
| `W6-01` | `W6-A` | Draft 2020-12 W6 schema validation, closed `additionalProperties: false`, unified nullable optional fields, and `validate_upkb.py` PASS with zero edits to `w5/*`. |
| `W6-02` | `W6-A` | `W6ExperienceStore` isolation: WAL, append-only `W6EpisodeEventRecord` hash-chain, TOCTOU/symlink/junction guard, and fail-closed rejection of authoritative UPKB (`0001–0006`) DBs with zero bytes modified. |
| `W6-03` | `W6-A` | `CognitiveEpisodeManager` full FSM enforcement (including segregated `CLOSED_REFUTED`, `CLOSED_ABSTAINED`, and pre-receipt/runtime `CLOSED_OPERATIONAL_FAILURE`) + rejection of all forbidden transitions. |
| `W6-04` | `W6-A` | Cryptographic pre-registration (`W6-I04`): signed `PreRegisteredPrediction v1` bound via `signed_prediction_digest` in `ExperimentSpec.protocol.steps` -> `protocol_digest` -> `ExecutionAuthorization` & `ExecutionTelemetryEnvelope v2`; backdated/post-hoc predictions rejected fail-closed. |
| `W6-05` | `W6-A` | `HypothesisGraphEngine` & `W6TrustBundle`: typed edges, DAG acyclicity on `SUPERSEDES`/`DEPENDS_ON`, project isolation (`W6-I01`), anti-echo-chamber zero repetition weight (`W6-I03`), and rejection of `REFUTES` from `CLOSED_OPERATIONAL_FAILURE`. |
| `W6-06` | `W6-A` | Crash recovery & tamper detection (`W6-I11`): abrupt crash mid-episode -> deterministic replay, direct SQLite tamper detection after trigger drop, `checkpoint.schema.json` export, and honest `full_store_rollback_protected=False` / `external_anti_rollback=False`. |
| `W6-07` | `W6-B` | `EvidenceMemoryIndex`: indexes real `W5-S3 Handler v2` receipts + `W5-S4` verdicts + full provenance digests without dropping failed/abstained runs. |
| `W6-08` | `W6-B` | Segregated negative experience & operational failure indexing (`W6-I05`): scientific failures (`LEAKAGE`, `NEGATIVE_CONTROL_FAIL`, `SCIENTIFIC_REFUTATION`) vs. abstentions (`OOD`, `INSUFFICIENT_SUPPORT`) vs. operational failures (`AUTH_PRECHECK_FAILURE`, `SANDBOX_EXIT_ERROR`, `VERIFIER_OPERATIONAL_REFUSAL`). |
| `W6-09` | `W6-B` | `ExperienceRetriever` exact vs. analogy separation (`W6-I06`): `EXACT_CONTEXT_MATCH` vs. `PARTIAL_CONTEXT_ANALOGY` (mandatory `context_deltas`, `applicability_warnings`, `equivalence_claim=False`) vs. `INCOMPATIBLE_CONTEXT`. |
| `W6-10` | `W6-B` | Cross-project retrieval & memory isolation (`W6-I01`): zero leakage across `project_id` boundaries. |
| `W6-11` | `W6-B` | `ContradictionEngine` detection across all 4 conflict kinds (`POLARITY_REVERSAL`, `DIRECT_NUMERIC_CONFLICT`, `DOMAIN_BOUNDARY_CONFLICT`, `TEMPORAL_DRIFT_CONFLICT`) with non-destructive history preservation (`W6-I07`). |
| `W6-12` | `W6-B` | Unresolved `HIGH` contradiction marks hypothesis `CONTESTED`, surfaces in retrieval, and excludes `CLOSED_OPERATIONAL_FAILURE` from false contradiction triggers. |
| `W6-13` | `W6-C` | `UncertaintyCalibrator` strictly segregated scoring (`W6-I10`): Brier/ECE/overconfidence ONLY on `binary_event_probability`; MAE/RMSE/empirical coverage ONLY on `continuous_metric_interval`; mixed-kind scoring rejected fail-closed; typed `W6CalibrationSnapshot` digests. |
| `W6-14` | `W6-C` | Honest insufficiency abstention (`W6-I08`): `< min_calibration_samples`, `< 2` independence groups, OOD, or unresolved `HIGH` contradiction forces `INSUFFICIENT_EVIDENCE` / `ABSTAIN`. |
| `W6-15` | `W6-C` | `ExperimentPrioritizer` uncertainty-reducing ranking (`VoI` + contradiction discrimination bonus - budget/risk penalties) bound to `calibration_snapshot_digest` with deterministic tie-breaking. |
| `W6-16` | `W6-C` | Anti-repeat guard (`W6-I05`): blocks re-proposing a `CLOSED_REFUTED` approach without `new_rationale`, allows explicitly justified `new_rationale`, and does NOT misclassify `CLOSED_OPERATIONAL_FAILURE` as scientific refutation. |
| `W6-17` | `W6-C` | `LearningReviewGate` cryptographic role separation via `W6TrustBundle` (`W6-I09`): distinct pinned Ed25519 keys & IDs for `episode_author`, `experience_synthesizer`, `learning_critic`, `learning_verifier`; rejects self-review, revoked keys, and forged signatures. |
| `W6-18` | `W6-C` | Zero direct authority boundary (`W6-I02`) & `CandidateLesson -> W5-S5` Handoff Adapter (Section 5.3): `authoritative_upkb_committed=False`, `active_weights_mutated=False`, unresolved `HIGH` contradiction blocks handoff, caveats preserved in `_ASSERTION_CANDIDATE_KEYS`. |
| `W6-19` | `W6-D` | End-to-end cognitive benchmark (positive retrieval + analogy distinction + contradiction resolution + segregated calibration) driven by **real OS sandbox `W5-S3 Handler v2` receipts** (zero synthetic execution receipts). |
| `W6-20` | `W6-D` | End-to-end adversarial benchmark: anti-echo-chamber (10x repeated model claim -> 0 confidence gain), backdated/post-hoc prediction rejection, operational-failure non-refutation, and refuted-approach anti-repeat enforcement. |
| `W6-21` | `W6-D` | End-to-end crash-recovery continuity benchmark: interrupted multi-episode cognitive loop restores exact graph, contradictions, calibration snapshots, and pending review decisions while reporting honest `full_store_rollback_protected=False`. |
| `W6-22` | `W6-D` | End-to-end governance handoff: `W6` `CandidateLesson v1` -> `build_w5_s5_proposal_inputs_from_candidate_lesson` -> frozen `W5-S5-A` (`T10`) -> frozen `W5-S5-B` (`T11` on real `0001–0006` DB) verifying zero unauthorized shortcuts. |
| `W6-23` | `W6-D` | Frozen boundaries & regression verification: `W5-S0`–`W5-S5` & `W5-S3-HANDLER-V2` unchanged, `UPKB_DDL_MANIFEST_V0006` = 57 objects, `PipelineConfig.evidence_mode="v1"` untouched. |
| `W6-24` | `W6-D` | Live isolated 24-unique-node (`W6-01`–`W6-24`) `git archive <HEAD>` conformance matrix with zero-exemption clean-worktree enforcement (`--untracked-files=all --ignored`) passing on both Linux `bubblewrap` and Windows `AppContainer`. |

---

## 9. Operational Governance Note (GitHub Branch Protection)

During independent post-merge verification of PR #92 on `main@87c2253`, it was observed that GitHub API currently reports `protected=false` on `main` (status-check enforcement is not enforced at the GitHub repository settings layer on this free personal repository).
- **Mitigation Discipline:** Until repository-level branch protection is explicitly configured by the repository owner as a separate infrastructure task, every W6 PR (`W6-0` through `W6-D`) MUST continue to enforce the strict manual governance gate:
  1. Exact authorized file scope verified via `git diff --name-only origin/main`.
  2. Full hosted GitHub Actions CI PASS on the exact PR HEAD SHA (for all code/schema PRs `W6-A`–`W6-D`).
  3. Independent GPT `APPROVE` citing the exact PR HEAD SHA before any merge.
  4. Post-merge verification of `Factory Core & Scientific Center Tests` AND `Trusted GitHub Actions Evidence Collector` on the exact new `main` merge SHA before formal closure in Issue #16.
