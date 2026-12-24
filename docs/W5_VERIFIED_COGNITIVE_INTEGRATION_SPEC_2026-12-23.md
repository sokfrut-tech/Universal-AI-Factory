# W5 — Verified Cognitive Integration (Specification Only)

**Status:** `W5_S0_CONTRACT_FREEZE / NOT_IMPLEMENTED / NOT_VERIFIED`  
**Date:** 2026-12-24  
**Baseline:** `main@f8431641e6bc11e88928bafbd2b1907d45235eb0`  
**Scope:** integrate the existing Scientific Center / World Intelligence W0–W4 foundation, UPKB SQL Core and opt-in Task Evidence v2 into one controlled research cycle. This document does not authorize implementation, autonomous writes, model promotion, or production activation.

## 1. Purpose and non-goals

W5 defines a reproducible loop that turns a research question into bounded hypotheses, evidence-backed experiments, independently reviewed results, and—only after explicit gates—a proposed knowledge update.

The system must never declare its own hypothesis proven. A component that planned, executed, or scored an experiment cannot be the sole authority that verifies its result or promotes knowledge.

W5 is not:
- a new database, second source of truth, or replacement for UPKB SQL Core;
- a new general-purpose orchestrator or unrestricted autonomous agent;
- a full neural JEPA implementation. Existing `jepa_style_transition_baseline` and `DJEPACandidateScorer` retain their documented prototype/ranker boundaries;
- automatic conversion of hypotheses or predictions into facts;
- permission to download model weights, run device benchmarks, deploy services, or change the production provider dispatcher.

## 2. Existing foundation and integration boundary

The design is constrained to reuse:
- **UPKB SQL Core** — authoritative project-scoped research, source, claim, evidence, experiment and artifact records; migrations `0001`–`0006`.
- **World Intelligence W0–W4** — typed assertions, evidence binding, versioning, event history, outcome ranking, causal checks, cognitive control and guarded model-promotion primitives.
- **Task Ledger / Task Evidence v2** — append-only task events and opt-in trusted execution evidence; v2 must remain disabled by default.
- **Scientific Center** — existing query, retrieval and research interfaces; no parallel database or orchestration authority.

Important current boundaries:
1. `WorldKnowledgeStore` still has a standalone SQLite persistence boundary. `UPKBSQLBridge` projects verified assertions into UPKB SQL Core; this is not yet proof that all W5 operations are transactionally atomic across the two stores.
2. UPKB SQL Core migration tests prove that migrations `0001`–`0006` apply and are idempotent. The W5 implementation gate additionally requires a bridge integration test against a database created by the authoritative migration runner, not only a reduced compatibility schema.
3. Task Evidence v2 remains opt-in (`evidence_mode="v1"` by default). PR #66 was merged into `main@fd0e564d830c574c79180f6470debaa3fb2e76ce`, and PR #68 (`HEAD c175bb4bd9f258e59555ccc3eb130e6d86f26239`, merged in `main@f8431641e6bc11e88928bafbd2b1907d45235eb0`) proved the live `pull_request`-triggered default-branch observer run `51538487498` completing all three jobs (`collect` → `verify` → `context`) with `success`.
4. GitHub-reported runner IDs are platform metadata, not cryptographic runner attestation. Ed25519 verifier/provenance-issuer signatures and workflow execution evidence are separate trust claims and must not be conflated. For production Ed25519 signing, the constant-time `cryptography` backend or an isolated signing service is required (the pure-Python fallback is non-constant-time and must not hold production secrets).

## 3. Verified cognitive cycle

```text
Research Planner
  → Hypothesis Engine
  → Evidence Router
  → Experiment Scheduler
  → Execution Adapter
  → Independent Critic
  → Verification Gate
  → Knowledge Publisher (proposal only)
  → Learning Gate
```

Every transition is persisted as an event with immutable identifiers and provenance. The first implementation, when authorized, must be read-only with respect to authoritative knowledge: it may create a run/experiment record in a disposable test database, but it must not publish a new fact or promote a model.

### 3.1 Component responsibilities

| Component | Responsibility | Must not do |
|---|---|---|
| Research Planner | Convert a question into a bounded `ResearchTask`, scope, constraints, and measurable exit criteria | Assert that the question is answered |
| Hypothesis Engine | Produce a versioned `HypothesisSet`, including alternatives, null hypotheses, assumptions and falsifiers | Promote hypotheses to facts |
| Evidence Router | Resolve sources and evidence by provenance, authority, freshness, independence and project scope | Treat repeated copies of one source as independent evidence |
| Experiment Scheduler | Select a bounded `ExperimentSpec` under time, compute, cost and safety budgets | Execute arbitrary code or exceed approved budgets |
| Execution Adapter | Invoke only allowlisted, approved tools and return an `ExecutionReceipt` | Self-certify success or verification |
| Independent Critic | Inspect protocol adherence, confounders, missing controls, evidence quality and overclaim risk | Reuse the executor's conclusion as its own proof |
| Verification Gate | Validate evidence contracts, independent attestations, reproducibility and acceptance thresholds | Accept a caller-supplied boolean as verification |
| Knowledge Publisher | Build a `KnowledgeWriteProposal` with lineage and target status/category/version | Write directly to the authoritative knowledge store |
| Learning Gate | Evaluate whether a model update is eligible for a separately approved candidate/champion process | Promote weights without independent approval and post-switch verification |

## 4. Typed contracts

All contracts are versioned, JSON-serializable, schema-validated and content-addressed. Unknown fields fail closed unless a specific extension point is versioned.

| Contract | Minimum required fields |
|---|---|
| `ResearchTask` | `task_id`, `project_id`, `question`, `scope`, `constraints`, `success_criteria`, `budget`, `created_by`, `created_at` |
| `HypothesisSet` | `hypothesis_set_id`, `research_task_id`, `hypotheses[]`, `null_hypotheses[]`, `assumptions[]`, `falsifiers[]`, `version` |
| `EvidenceBundle` | `bundle_id`, `hypothesis_id`, `sources[]`, `evidence_items[]`, `independence_groups[]`, `provenance_digest` |
| `ExperimentSpec` | `experiment_id`, `hypothesis_id`, `protocol`, `controls[]`, `metrics[]`, `dataset_fingerprint`, `budget`, `stop_conditions[]` |
| `ExecutionReceipt` | `execution_id`, `experiment_id`, `tool_identity`, `input_digest`, `output_digest`, `environment_manifest`, `started_at`, `finished_at`, `exit_status` |
| `CriticReport` | `critic_report_id`, `execution_id`, `reviewer_identity`, `protocol_findings[]`, `confounders[]`, `overclaim_findings[]`, `recommendation` |
| `VerificationAttestation` | `attestation_id`, `subject_digest`, `evidence_digest`, `verifier_agent_id`, `verifier_key_id`, `signature`, `verified_at`, `revocation_check` |
| `KnowledgeWriteProposal` | `proposal_id`, `assertion_candidate`, `target_status`, `target_category`, `source_lineage[]`, `evidence_digest`, `critic_report_id`, `attestation_id` |
| `PromotionRequest` | `promotion_id`, `candidate_digest`, `champion_digest`, `evaluation_manifest`, `domain_metrics`, `independent_approval`, `rollback_plan` |

The schema must explicitly distinguish observation, derivation, inference, prediction, counterfactual, normative rule, dispute and retraction. Status-to-category mapping remains constrained by World Intelligence contracts. No component may weaken those invariants by writing directly to SQL.

## 5. State machine and trust invariants

The orchestrator owns state transitions. Agents return typed outputs; they do not choose the next authoritative state.

Minimum lifecycle:

```text
DRAFT → PLANNED → HYPOTHESES_READY → EVIDENCE_READY
→ EXPERIMENT_APPROVED → RUNNING → EXECUTED
→ CRITIC_REVIEWED → VERIFIED or REJECTED
→ PROPOSAL_READY → PUBLISHED (separate approval only)
```

Required invariants:
- No agent may transition `RUNNING → VERIFIED`, `RUNNING → PUBLISHED`, or `RUNNING → PROMOTED`.
- `VERIFIED` requires a fresh verifier result over the exact subject/evidence digests and a verifier identity that is pre-registered, trusted, pinned and not revoked.
- The verifier must be independent of the source actor, executor and hypothesis author. Independence must be checked, not asserted by the caller.
- A critic rejection, missing evidence, stale source, digest mismatch, missing control, revoked key, failed signature or budget violation stops the cycle.
- Retractions and supersession preserve history; status, category, version and `superseded_by` must be integrity-bound.
- Knowledge publication is a separate transaction and authorization boundary. The first W5 release emits proposals only.
- Model learning/promotion is a separate gated process; the existing champion must remain recoverable after process interruption or post-switch verification failure.

## 6. Reproducibility and lineage

Every experiment must produce a manifest binding:
- source and evidence identities, canonical URIs, observed timestamps, licenses where applicable, content digests and independence groups;
- hypothesis-set digest, experiment protocol digest, control definitions and metric definitions;
- dataset fingerprint, exact input/output digests, tool and model identifiers, versions and configuration;
- environment/runtime details, seed, resource budget and execution result;
- critic report, verifier identity/key, attestation digest and verification time;
- any resulting knowledge proposal and the exact prior assertion/version it would supersede.

A result without enough information to reproduce or independently audit it remains `UNVERIFIED`; a digest alone proves byte identity, not truth or scientific validity.

## 7. Data ownership and transaction design

- UPKB SQL Core remains the only authoritative project/research/evidence store.
- World Intelligence's local event chain remains an integrity source until an explicitly designed, tested migration removes or formalizes the dual-store boundary.
- Any future SQL projection must be idempotent, project-scoped and recoverable. A partial write must not create an authoritative half-published result.
- Task Ledger events and corresponding task-state transitions must be committed atomically where they share the same database.
- No second event ledger, duplicate research table family, or unbounded artifact store may be introduced.
- W5 may use disposable test databases and temporary artifacts during conformance testing; no production data is in scope.

## 8. Implementation gates — all required before W5 runtime work

| Gate | Required evidence | Current status |
|---|---|---|
| G0 — P3 evidence transport | PR #66 merged and real default-branch observer completes collect → verify → context on a real eligible `pull_request` event | **PASS** — PR #66 merged (`fd0e564d`); PR #68 (`c175bb4`, merged `f8431641`) triggered live default-branch observer `51538487498` (source `pull_request` run `51538383579`) completing `collect` (`159281415232`), `verify` (`159281674507`), and `context` (`159281798877`) all `success` |
| G1 — assertion integrity | Canonical assertion digest binds `status`, `knowledge_category`, `version` and `superseded_by`; tamper tests independently mutate each field | **PASS** — PR #68 (`c175bb4`, merged `f8431641`): versioned v2 digest binds all four epistemic fields + `retracted_content_sha256`, preserves v1 backward compatibility without rewriting append-only ledgers, and verifies per-field tamper rejection on active, retracted, and legacy v1 rows |
| G2 — SQL authority | Run migrations `0001`–`0006` on a fresh temporary DB, then exercise `UPKBSQLBridge` export, replay, retraction, project isolation, idempotency and rollback against that exact migrated schema | **PASS** — PR #68 (`c175bb4`, merged `f8431641`): full `UPKBSQLBridge` conformance verified against fresh DB created by `UPKB/SQL/migrate.py` (`0001`–`0006`) across Ubuntu & Windows (`UPKB SQL Migration Tests` `51538383549`) |
| G3 — verifier trust | Positive and negative Ed25519 tests for preregistered verifier, wrong role/trust, source/actor collision, revoked key, altered evidence, malformed signature and stale attestation | **PASS** — PR #68 (`c175bb4`, merged `f8431641`): fail-closed timestamp/freshness checks, ledger-verified participant tracking, and mandatory Ed25519-signed context-bound provenance receipts (`factory.evidence-provenance-receipt` v2) verified against trusted issuer registry + mandatory external pin + revocation checks |
| G4 — Task Evidence v2 compatibility | Exercise the actual `task_evidence_v2_coordinator` against a live-format trusted context, fail closed on missing/stale context, and verify no default-mode behavior changes | **PASS** — PR #68 (`c175bb4`, merged `f8431641`): live-format `build_trusted_task_evidence_context` → `task_evidence_v2_coordinator` → `run_scientific_center_mvp(evidence_mode="v2")` with mandatory `86400s` freshness enforcement (`51538383579`); offline `v1` remains default |
| G5 — lifecycle and recovery | State-machine property tests, duplicate/replay tests, process-kill recovery and no self-verification/promotion tests | **DESIGNED — NOT EXECUTED** |
| G6 — research quality | Independent benchmark plan for calibration, abstention, falsification, source independence, controls, counterfactuals and unseen entities/tasks/domains | **DESIGNED — NOT EXECUTED** |

Prerequisite gates G0–G4 are closed (`PASS` on `main@f8431641`, verified by CI `51538383579`, `51538383549`, `51538383599` and live observer `51538487498`). W5-S0 Contract Freeze artifacts are frozen in `docs/W5_S0_CONTRACT_FREEZE_2026-12-24.md` and `UPKB/SCHEMA/w5/`. No W5 runtime implementation begins until W5-S0 Contract Freeze is reviewed and merged. G5–G6 must pass before any non-read-only pilot. No production publication or model promotion is authorized by this specification.

## 9. Conformance acceptance matrix

The following tests are design requirements only. They have **not** been executed as a W5 suite.

| ID | Scenario | Expected result |
|---|---|---|
| W5-C01 | Planner emits a task without project scope or success criteria | Reject |
| W5-C02 | Hypothesis set omits null hypothesis or falsifier | Reject or remain incomplete |
| W5-C03 | Multiple URLs resolve to the same underlying source | One independence group; no false corroboration |
| W5-C04 | Evidence is stale, unlicensed where license is required, or digest-mismatched | Reject evidence bundle |
| W5-C05 | Experiment lacks a control or predeclared metric | Cannot enter approved state |
| W5-C06 | Executor returns success but receipt digest or environment manifest is missing | Reject receipt |
| W5-C07 | Executor attempts to mark its own result verified | Reject illegal transition |
| W5-C08 | Critic and executor/source identities collide | Reject independent review |
| W5-C09 | Verifier is absent, unregistered, untrusted or has a revoked key | Reject attestation |
| W5-C10 | Attestation signature or subject/evidence digest is altered | Reject attestation |
| W5-C11 | Assertion status/category/version/supersession is changed without matching integrity update | Integrity verification fails |
| W5-C12 | Duplicate event, retry or replay of a completed execution | Idempotent result; no duplicate publication |
| W5-C13 | Process is killed between proposal and approval | Recover to a safe non-published state |
| W5-C14 | Knowledge proposal targets another project | Reject project-scope violation |
| W5-C15 | A hypothesis is proposed as a fact without qualifying independent evidence | Reject publication |
| W5-C16 | Candidate model improves aggregate score but regresses a protected domain | No promotion |
| W5-C17 | Post-switch model verification fails | Restore champion and append rollback event |
| W5-C18 | Task Evidence v2 context is missing, stale or from the wrong source job | Fail closed; preserve v1/offline default |
| W5-C19 | Evidence report contains a valid digest but false or inadequate test semantics | Do not claim semantic truth from digest alone |
| W5-C20 | New entity/task/domain is outside training/evaluation support | Abstain or mark out-of-distribution; no unsupported confidence |

## 10. Staged delivery plan after gates

1. **W5-S0 — Contract freeze:** review this specification, publish schemas and state-transition table, and map each field to existing UPKB / World Intelligence / Task Ledger fields. No runtime code.
2. **W5-S1 — Read-only planner slice:** build Research Planner and Hypothesis Engine outputs in memory or isolated disposable test databases/fixtures; no writes to authoritative UPKB.
3. **W5-S2 — Evidence and experiment design:** Evidence Router and Experiment Scheduler produce immutable proposals; all sources and controls are fingerprinted.
4. **W5-S3 — Controlled execution:** allowlisted Execution Adapter in a sandbox with explicit budget and approval; no production tools.
5. **W5-S4 — Independent review:** Critic and Verification Gate consume exact receipts; prove identity separation and fail-closed behavior.
6. **W5-S5 — Proposal-only publishing:** create a KnowledgeWriteProposal and compare it with UPKB SQL Core; no authoritative publish until separately authorized.
7. **W5-S6 — Learning gate:** only after independent evaluation, champion/candidate approval, rollback and recovery conformance; model promotion remains disabled by default.

## 11. Decision record

- **Current W5 status:** W5-S0 Contract Freeze (`DESIGN / CONTRACT ONLY`, see `docs/W5_S0_CONTRACT_FREEZE_2026-12-24.md` and `UPKB/SCHEMA/w5/`).
- **Prerequisite gates G0–G4:** `PASS` (`PR #68` merged in `main@f8431641e6bc11e88928bafbd2b1907d45235eb0`).
- **Current implementation status:** not started (zero W5 runtime code).
- **Current conformance status:** schema/contract tests executed for W5-S0; runtime conformance `W5-C01–C20` designed, not executed.
- **Current production status:** not enabled (`evidence_mode="v1"` remains default).
- **Next permitted engineering work:** complete independent review and merge of W5-S0 Contract Freeze; only after W5-S0 merges, begin `W5-S1` read-only planner slice (no writes to authoritative UPKB).
- **Forbidden shortcut:** treating successful unit tests, GitHub job conclusions, SHA-256 digests, a self-issued critic report or a platform-reported runner ID as proof of scientific truth or independent attestation.
