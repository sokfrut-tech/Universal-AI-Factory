# W5-S5-0 — Controlled Knowledge Publication & Self-Improvement Governance: Design, Threat Model, and Security Freeze

**Status:** `W5_S5_0_DESIGN_AND_SECURITY_FREEZE / NO_RUNTIME_CODE / NOT_IMPLEMENTED / NOT_VERIFIED`  
**Date:** 2026-12-30  
**Baseline:** `main@c7de32dae099be87a17b13b6e00179c97083579d` (after PR #78, #80, #81 formally closing `W5-S4` with green post-merge CI `51847425515` + `51847985012`)  
**Parent Contract Freeze:** `docs/W5_S0_CONTRACT_FREEZE_2026-12-24.md`  
**Predecessor Verification Spec:** `docs/W5_S4_INDEPENDENT_CRITIC_AND_VERIFIER_SPEC_2026-12-24.md`

---

## 1. Strict Scope Boundary & Foundational Separation Principle

**Core Architectural Principle:**  
**Verification (`W5-S4`) ≠ Knowledge Proposal (`T10`) ≠ Explicit Publication Authorization ≠ Authoritative Publication (`T11`) ≠ Self-Improvement / System Promotion.**  
These are distinct privilege domains and MUST NEVER be collapsed into a single automatic operation. Passing `W5-S4` verification never grants write access to authoritative UPKB SQL Core, and publishing knowledge into UPKB never grants permission to alter Factory models, agents, prompts, policies, code, or trust anchors.

This `W5-S5-0` document freezes:
1. Threat Model, trust boundaries, and honest verification-status / trust-tier disclosure.
2. Multi-role Trust & Identity Model (`W5S5TrustBundle` including `candidate_author`, canonical ASCII IDs, pairwise disjointness, trusted clock).
3. **`T10` Contract** — Controlled Knowledge Write Proposals (non-authoritative staging only).
4. **`T11` Contract** — Explicit Publication Boundary exclusively via `UPKBSQLBridge` with a normative column-by-column SQL Field Mapping against frozen `0001–0006` migrations.
5. **Transaction Model** — Single-transaction authoritative commit + built-in `world_events` hash-chained transactional outbox on frozen `0001–0006` tables, optimistic CAS revision checks, idempotency, crash/`SIGKILL` recovery, and UPKB-native integrity verification.
6. **Separate Self-Improvement / Promotion Gate Contract** — Independent governance over 6 target areas (with `access_and_permissions` forbidden to automated agents), domain-specific `PromotionRequest v1` semantics, and a durable 6-state crash-safe promotion recovery protocol.
7. **Data Lineage Model**, **State Machine** (allowed & forbidden transitions), **Failure Matrix**, **12 Security Invariants (`S5-SEC-01`–`S5-SEC-12`)**, **32-criterion Acceptance Matrix (`S5-01`–`S5-32`)**, and the **5-PR Sequential Delivery Plan (`W5-S5-0` → `A` → `B` → `C` → `D`)**.

**Explicitly excluded from `W5-S5-0`:**
- **ZERO** runtime code (`scientific_center/`, `factory_runner/`, `tests/`, `.github/workflows/` untouched).

**Frozen Components Preserved Across the Entire `W5-S5` Phase (ZERO Modifications Without Separate Approved RFC):**
- Frozen `UPKB/SCHEMA/w5/*.schema.json` (specifically `knowledge_write_proposal.schema.json` and `promotion_request.schema.json` remain untouched with `additionalProperties: false`).
- Frozen `UPKB/SCHEMA/w5/state_transitions.json` and `UPKB/tools/validate_w5_contracts.py`.
- Frozen `W5-S1`, `W5-S2`, `W5-S3` Receipt DAG, `W5-S4` Critic/Verification Gate, and existing `WorldKnowledgeStore` (including its `_reject_upkb_sql_core_connection()` boundary).
- Authoritative **UPKB SQL Core migrations `0001–0006`** (`projects`, `research`, `sources`, `claims`, `evidence`, `decisions`, `world_assertions`, `world_events`, `agents`, `experiments`, `artifacts`, `entity_links`, `checkpoints`, and all protective triggers) remain **unchanged** — `W5-S5` requires **ZERO** new authoritative UPKB SQL migrations.
- `PipelineConfig.evidence_mode = "v1"` remains the untouched offline default.

---

## 2. Threat Model & Verification-Status / Trust-Tier Disclosure

### 2.1 Adversary Classes & Compromised Components
| Threat ID | Adversary / Failure Scenario | Targeted Asset / Boundary | Required Mitigation |
|---|---|---|---|
| **TH-S5-01** | Direct authoritative UPKB write bypassing `UPKBSQLBridge` (from Planner, Executor, Critic, Verifier, Proposal Engine, or Self-Improvement module) | Authoritative UPKB SQL Core (`0001–0006`) | Single writer architecture (`S5-SEC-01`, `S5-SEC-02`): `T10` writes only to isolated `W5S5PublicationStagingStore` (which rejects any UPKB/World Intelligence DB with 0 bytes modified); only `UPKBSQLBridge` holds authoritative publish logic. |
| **TH-S5-02** | Self-approval / role collusion (Author, Executor, Critic, Verifier, Proposal Author, or Bridge Executor authorizes its own publication; or Candidate Author approves its own promotion) | Publication & Promotion authorization gates | Strict pairwise ASCII ID + Ed25519 key disjointness across ALL roles including `candidate_author` (`S5-SEC-04`, `S5-SEC-05`); `W5-S4` Critic & Verifier keys have zero `PublicationAuthorizer` or `PromotionAuthorizer` authority. |
| **TH-S5-03** | Arbitrary SQL injection, schema bypass, or trigger circumvention inside proposal payload | UPKB SQL Core integrity & triggers | Closed allowlist of 3 typed operations (`ASSERT_NEW`, `SUPERSEDE_REVISION`, `COMPENSATE_RETRACT`), strictly parameterized SQL, zero SQL strings accepted from proposals (`S5-SEC-03`), strict `0001–0006` FK and trigger enforcement. |
| **TH-S5-04** | Replay, expired/revoked key or grant, or trust-bundle rollback (`epoch`/`revocation_seq` downgrade) | Publication & Promotion replay / revocation safety | Single-use `authorization_id` + `nonce`, monotonic `W5S5TrustBundle` watermarks, atomic pre-commit freshness & revocation re-check, deterministic `idempotency_key` (`S5-SEC-06`, `S5-SEC-07`). |
| **TH-S5-05** | Concurrent publication race / lost update / stale `expected_active_version` | Active knowledge revision in `world_assertions` | `BEGIN IMMEDIATE` serialization + transactional `expected_active_version` / `expected_active_assertion_id` CAS check + `idempotency_key` uniqueness (`S5-SEC-07`). |
| **TH-S5-06** | Process crash or `SIGKILL` mid-publication or mid-promotion leaving split-brain state (data written without audit event, event without data, or unverified switched active artifact) | Authoritative UPKB + staging/promotion ledgers + active model artifact | Single SQLite transaction writing data + `world_events` outbox event atomically (`S5-SEC-11`); deterministic `recover_inflight_publications()`; 6-state durable `recover_inflight_promotions()` across filesystem + SQLite Promotion Ledger. |
| **TH-S5-07** | Epistemic corruption (hypothesis promoted to `fact`, unverified evidence labeled `VERIFIED`, or history erased via `DELETE` instead of compensating revision) | Epistemic soundness & audit lineage | Frozen `target_status -> target_category` enforcement (`knowledge_write_proposal.schema.json`), mandatory verified S4 `VerificationAttestation v1 (verdict="VERIFIED")`, append-only history & compensating retraction only (`S5-SEC-08`). |
| **TH-S5-08** | Self-improvement privilege escalation (agent modifies its own `PromotionPolicy`, `W5S5TrustBundle`, trust roots, tool allowlist, safety checks, or promotes a regressing/unsafe candidate) | Factory governance, safety, and model quality | Separate `W5-S5-C` Promotion Gate with immutable externally pinned policy & trust root; `access_and_permissions` strictly off-limits to automated agents (`S5-SEC-09`); mandatory holdout, negative control, OOD, safety, and calibration non-regression checks. |
| **TH-S5-09** | Symlink / NTFS junction / `-wal` / `-shm` sidecar redirection, A→B→A TOCTOU DB swap, or pre-seeded DB with no-op triggers | Isolated staging & promotion SQLite ledgers | Inherit full `W5-S4-B` OS-level protection: parent/DB/sidecar reparse-point rejection, Linux `/proc/self/fd` opened-FD inode proof, Windows non-`FILE_SHARE_DELETE` handle lock, and strict versioned DDL + trigger verification before WAL/DDL. |

### 2.2 Explicit Verification Lifecycle Status & Trust-Tier Disclosure
To prevent conflating design specifications with verified runtime evidence, every `W5-S5` security property tracks one of four explicit lifecycle statuses:
- `SPECIFIED_NOT_IMPLEMENTED` — frozen in `W5-S5-0`; no runtime code or test evidence exists yet.
- `IMPLEMENTED_NOT_VERIFIED` — runtime code written; awaiting hosted CI & independent audit.
- `IMPLEMENTED_VERIFIED_IN_CI` — verified live under `trust_tier="ci_same_host_supervisor"` on Linux + Windows hosted CI with independent `APPROVE`.
- `PRODUCTION_VERIFIED` — requires `trust_tier="isolated_privileged_service"` (separate OS/service isolation, HSM/constant-time signing, external monotonic anti-rollback service with `external_anti_rollback=True`); **unavailable and fail-closed (`PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE`) throughout `W5-S5`**.

| Security Property | Current Status in `W5-S5-0` | Target Status at `W5-S5-D` (`ci_same_host_supervisor`) | Production Requirement (`isolated_privileged_service`) |
|---|---|---|---|
| Cryptographic JCS, Ed25519 signatures, digest lineage & role/key disjointness | `SPECIFIED_NOT_IMPLEMENTED` | `IMPLEMENTED_VERIFIED_IN_CI` | `PRODUCTION_VERIFIED` (HSM / isolated constant-time signing) |
| Single-transaction UPKB atomicity, `world_events` outbox, CAS revision check, crash recovery | `SPECIFIED_NOT_IMPLEMENTED` | `IMPLEMENTED_VERIFIED_IN_CI` | `PRODUCTION_VERIFIED` |
| Staging/Promotion ledger OS FD/handle TOCTOU & strict schema/trigger guards | `SPECIFIED_NOT_IMPLEMENTED` | `IMPLEMENTED_VERIFIED_IN_CI` | `PRODUCTION_VERIFIED` |
| Durable 6-state Promotion Gate switch & idempotent `SIGKILL` rollback | `SPECIFIED_NOT_IMPLEMENTED` | `IMPLEMENTED_VERIFIED_IN_CI` | `PRODUCTION_VERIFIED` |
| Separate OS/service privilege boundary preventing compromised caller from opening authoritative UPKB file directly | `SPECIFIED_NOT_IMPLEMENTED` | **NOT PROVEN** (shared CI host OS user — explicit residual risk) | `PRODUCTION_VERIFIED` (Bridge-owned OS service user only) |
| External monotonic anti-rollback checkpoint / revocation service (`external_anti_rollback=True`) | `SPECIFIED_NOT_IMPLEMENTED` | **NOT PROVEN** (`external_anti_rollback=False`) | `PRODUCTION_VERIFIED` (`isolated_privileged_service` / `external_anti_rollback=True` fail closed until integrated) |

---

## 3. Trust, Identity & Root-Authenticated `W5S5TrustBundle` Model

### 3.1 Canonical Agent Identity & Disjoint Role Matrix (13 Roles)
All agent IDs inherit `W5-S4`'s strict canonical ASCII format `^[A-Za-z0-9][A-Za-z0-9._:-]{1,127}$` (case-insensitive collision checks; zero non-ASCII, Unicode confusables, whitespace, or placeholders `TBD`/`UNKNOWN`/`PENDING`/`NONE`/`NULL`). Unified 64-hex key IDs: `key_id = sha256(pubkey_hex.encode("ascii")).hexdigest()`.

| Role | Stage | Authority | Strict Disjointness Requirement |
|---|---|---|---|
| **Trust Root** (`trust_root_id`) | `S4`/`S5` | Signs `W5S5TrustBundle` offline/externally | Disjoint ID & pubkey from ALL operational roles. |
| **Author / Planner / Source Actors** | `S1`/`S2` | Creates task, hypotheses, evidence | Cannot act as Critic, Verifier, Publication Authorizer, Bridge Executor, Promotion Evaluator, or Promotion Authorizer. |
| **Authorizer / Executor / Attestor / Provenance Issuer** | `S3` | Executes & attests sandbox run | Cannot act as Critic, Verifier, Publication Authorizer, Bridge Executor, or Promotion Authorizer. |
| **Independent Critic** (`reviewer_identity`) | `S4-A` (`T07`) | Scientific review (`CriticReport v1`) | **ZERO** publication or promotion authority (`S5-SEC-05`). |
| **Independent Verifier** (`verifier_agent_id`) | `S4-B` (`T08`) | Verification (`VerificationAttestation v1`) | **ZERO** publication or promotion authority (`S5-SEC-05`). |
| **Proposal Author / Publisher** (`proposal_author_id`) | `S5-A` (`T10`) | Emits signed proposal-only `KnowledgeWriteProposal v1` + `KnowledgeProposalEnvelope v1` into staging | Cannot act as `Publication Authorizer` (`S5-SEC-04`); holds zero write access to authoritative UPKB (`S5-SEC-01`). |
| **Publication Authorizer** (`publication_authorizer_id`) | `S5-B` (`T11` grant) | Issues single-use signed `PublicationAuthorization v1` after independent review of `T10` proposal + `G5`/`G6` gates | Pairwise disjoint (ID & key) from Author/Planner, Source Actors, S3 Authorizer/Executor/Attestor/Issuer, Critic, Verifier, Proposal Author, AND Bridge Executor (`S5-SEC-04`, `S5-SEC-05`). |
| **Bridge Executor** (`bridge_executor_id`) | `S5-B` (`T11` commit) | Sole runtime authorized to execute typed allowlisted writes via `UPKBSQLBridge` and sign `PublicationReceipt v1` | Pairwise disjoint (ID & key) from Proposal Author, Publication Authorizer, Critic, Verifier, Executor, Author/Planner. |
| **Promotion Candidate Author** (`candidate_author_id`) | `S5-C` | Produces candidate model/agent/policy/code artifact and signs `CandidateArtifactProvenance v1` binding `candidate_digest` to its identity | Pre-registered in `W5S5TrustBundle.pinned_candidate_author_pubkeys`; pairwise disjoint (ID & key) from `Promotion Evaluator`, `Promotion Authorizer`, `Post-Switch Verifier`, `Trust Root`, and all other roles (`S5-SEC-04`, `S5-SEC-09`). |
| **Independent Promotion Evaluator** (`promotion_evaluator_id`) | `S5-C` | Runs isolated holdout/negative-control/OOD/safety/calibration benchmarks & signs `PromotionGovernanceEnvelope v1` | Disjoint (ID & key) from Candidate Author & Promotion Authorizer; cannot edit `PromotionPolicy` or trust roots. |
| **Promotion Authorizer** (`promotion_authorizer_id`) | `S5-C` | Issues single-use `PromotionAuthorization v1` (and `PromotionRevocation v1`) | Disjoint (ID & key) from Candidate Author, Promotion Evaluator, Post-Switch Verifier, and all `T10`/`T11` publication roles. |
| **Post-Switch Verifier** (`post_switch_verifier_id`) | `S5-C` | Independently verifies newly switched active artifact and signs `PostSwitchVerificationAttestation v1`; triggers automatic rollback on failure | Disjoint (ID & key) from Candidate Author & Promotion Authorizer. |

### 3.2 Root-Authenticated `W5S5TrustBundle` & Exclusive Trusted Clock
- **Composition:** `W5S5TrustBundle` composes frozen `W5S4TrustBundle` (zero edits to `w5_independent_critic.py`) and adds **all seven** pinned non-empty role key maps:
  1. `pinned_proposal_author_pubkeys`
  2. `pinned_publication_authorizer_pubkeys`
  3. `pinned_bridge_executor_pubkeys`
  4. `pinned_candidate_author_pubkeys` *(mandatory registration binding `candidate_author_id` → `key_id` → Ed25519 pubkey, subject to revocation, intra-role uniqueness, and cross-role disjointness)*
  5. `pinned_promotion_evaluator_pubkeys`
  6. `pinned_promotion_authorizer_pubkeys`
  7. `pinned_post_switch_verifier_pubkeys`
  plus revocation sets (`revoked_s5_key_ids`, `revoked_s5_pubkeys`, `revoked_proposal_ids`, `revoked_publication_auth_ids`, `revoked_promotion_ids`) and the Trust-Root-pinned `upkb_ddl_manifest_jcs_sha256` (`"262927319845890cde908893f01c475724861742fada3b5acde479e116abc5b4"`, binding the authoritative `0001–0006` DDL integrity manifest cryptographically to the Ed25519 Trust Root).
- **Recursive Deep Freeze & Root Signature:** Recursively deep-frozen (`MappingProxyType`/`tuple`/`frozenset`, `__slots__`); enforces cross-role canonical ASCII agent-ID & Ed25519 pubkey disjointness across **ALL** roles (Trust Root + all `S3`/`S4`/`S5` roles, including `candidate_author`) plus intra-role pubkey uniqueness; authenticated by root Ed25519 signature under domain tag `factory.w5.s5-trust-bundle.v1`.
- **RFC 8785 JCS + Domain Separation Tags:**
  - `factory.w5.s5-trust-bundle.v1`
  - `factory.w5.knowledge-proposal-envelope.v1`
  - `factory.w5.publication-authorization.v1`
  - `factory.w5.publication-receipt.v1`
  - `factory.w5.candidate-artifact-provenance.v1`
  - `factory.w5.promotion-governance-envelope.v1`
  - `factory.w5.promotion-authorization.v1`
  - `factory.w5.promotion-revocation.v1`
  - `factory.w5.post-switch-verification-attestation.v1`
  - `factory.w5.promotion-receipt.v1`
- **Exclusive Trusted Clock (Zero Caller Bypass):** Every `W5-S5` component uses ONLY its internal constructor-bound `self._clock()` (default `_utc_now_iso`). ZERO public verify/propose/publish/promote APIs may accept caller-supplied `reference_time`, `trusted_clock_dt`, or per-call skew overrides. Bounded skew (`max_cross_domain_clock_skew_s <= 5.0`, `max_future_skew_s <= 300.0`) lives strictly in immutable policies. Clock regression (`t2 < t1`) or clock failure aborts fail-closed (`PermissionError("clock_regression")` / `RuntimeError("trusted_clock_unavailable")`).

---

## 4. `T10` Contract — Controlled Knowledge Write Proposals (Proposal-Only)

### 4.1 Frozen `KnowledgeWriteProposal v1` + Mandatory Companion `KnowledgeProposalEnvelope v1`
- **Frozen `KnowledgeWriteProposal v1` (`UPKB/SCHEMA/w5/knowledge_write_proposal.schema.json`, untouched):**
  Must pass `require_valid_w5_contract(...)`. Enforces `proposal_only: true`, closed `assertion_candidate` (`subject`, `predicate`, `object_value`, `layer`, `version >= 1`, `confidence`, `uncertainty`, `valid_time`, `observed_time`, optional `supersedes_assertion_id`), strict `target_status -> target_category` mapping (`observed`/`derived -> fact`; `inferred`/`disputed -> hypothesis`; `predicted`/`counterfactual -> prediction`; `normative -> normative_rule`; `retracted -> retracted`), `source_lineage`, `evidence_digest`, `critic_report_id`, `attestation_id`, `created_at`.
- **Mandatory Companion `KnowledgeProposalEnvelope v1` (`factory.w5.knowledge-proposal-envelope@1`, `additionalProperties: false`):**
  - Identity & Immutable Versioning: `envelope_id`, `proposal_id`, `proposal_jcs_sha256`, `proposal_canonical_sha256`, `proposal_version` (`int >= 1`; corrections ALWAYS emit a new immutable `proposal_id` + incremented `proposal_version` referencing `supersedes_proposal_id`, never mutating an existing proposal).
  - Typed Change Specification (**ZERO raw SQL**):
    - `operation_kind`: closed enum `"ASSERT_NEW"` | `"SUPERSEDE_REVISION"` | `"COMPENSATE_RETRACT"`;
    - `expected_active_version`: `int >= 0` (`0` iff `ASSERT_NEW`; `>= 1` iff `SUPERSEDE_REVISION` or `COMPENSATE_RETRACT`, where `assertion_candidate.version == expected_active_version + 1`);
    - `expected_active_assertion_id`: `null` iff `operation_kind == "ASSERT_NEW"`, required non-empty existing `assertion_id` iff `SUPERSEDE_REVISION` or `COMPENSATE_RETRACT` (matching `assertion_candidate.supersedes_assertion_id`);
    - `reason` (non-empty rationale), `risk_tier` (`"low"` | `"medium"` | `"high"`), `impact_scope` (closed typed object: `project_id`, `layer`, `subject`, `predicate`, `affects_downstream_rules: bool`), `required_approval_policy_digest` (64-hex).
  - Full Verified Upstream Lineage Bindings (`S1`–`S4`):
    - `project_id`, `research_task_id`, `research_task_digest`, `hypothesis_id`, `hypothesis_set_digest`, `evidence_bundle_id`, `evidence_bundle_digest`, `evidence_bundle_provenance_digest`, `source_actor_provenance_digest`, `experiment_spec_digest`, `allowlisted_tool_id`, `execution_id`, `execution_receipt_digest`, `provenance_receipt_sha256`, `critic_report_id`, `critic_report_jcs_sha256`, `critic_review_envelope_digest`, `attestation_id`, `attestation_jcs_sha256`, `verification_decision_envelope_digest`, `evidence_digest` (matching `VerificationAttestation.evidence_digest` identically!).
  - **Normative Alignment with Frozen `state_transitions.json` Idempotency Keys (`P2-01`):**
    - `task_id` in `state_transitions.json` is normatively defined as identical to `ResearchTask.task_id` (`== KnowledgeProposalEnvelope.research_task_id`).
    - `proposal_digest` in `state_transitions.json` (`T10`) is normatively defined as `canonical_contract_digest(KnowledgeWriteProposal v1)` (`== KnowledgeProposalEnvelope.proposal_canonical_sha256`).
    - Therefore:
      - `T10 idempotency_key = sha256(f"{research_task_id}|PROPOSAL_READY|{proposal_canonical_sha256}".encode("utf-8")).hexdigest()`
      - `T11 idempotency_key = sha256(f"{research_task_id}|PUBLISHED|{proposal_id}".encode("utf-8")).hexdigest()`
  - Lifecycle, Validity & Signatures:
    - `created_at` (matching `proposal.created_at`), `expires_at` (`> created_at`), `max_age_seconds` (`> 0`, finite), `idempotency_key`, `proposal_author_id`, `proposal_author_key_id`, `trust_bundle_version`, `trust_bundle_epoch`, `revocation_snapshot_seq`, `trust_tier`, `external_anti_rollback`, `proposed_transition: "T10_VERIFIED_TO_PROPOSAL_READY"`, `state_committed: false`, `authoritative_upkb_written: false`, `signature_algorithm: "Ed25519"`, `signature`.

### 4.2 `T10` Proposal Engine Preconditions & Non-Authoritative Staging (`W5S5PublicationStagingStore`)
Before signing a `T10` proposal, `KnowledgeProposalEngine` MUST independently verify:
1. `W5S5TrustBundle` root sig, monotonic watermarks, freshness, and non-revoked `proposal_author` key.
2. Verified `W5-S4` `VerificationDecisionEnvelope v1` (`decision_kind == "VERIFIED_PROPOSAL"`, `verdict == "VERIFIED"`) + `VerificationAttestation v1 (verdict="VERIFIED")` + `CriticReviewEnvelope v1 (recommendation="APPROVE_FOR_VERIFICATION")` + `W5-S3` provenance linkage (rejecting any `REJECTED`/`CHALLENGE`/`ABSTAIN`/`REFUSED` execution!).
3. Strict epistemic guard (`W5-C15`): `target_status -> target_category` MUST match `knowledge_write_proposal.schema.json`, and an `inferred` hypothesis cannot be promoted to `fact` without explicit observed/derived empirical grounds permitted by `ProposalPolicy`.
4. Exact `source_lineage` binding: `sorted(proposal.source_lineage)` MUST equal `sorted(s["source_id"] for s in evidence_bundle["sources"])` (zero dangling or fabricated source IDs).
5. Project scope isolation (`W5-C13`): `project_id` MUST match `ResearchTask`, `HypothesisSet`, `EvidenceBundle`, `ExecutionReceipt`, `CriticReport`, and `VerificationAttestation`.
6. **Isolated Staging Storage (`W5S5PublicationStagingStore`):** Persists immutable `w5_s5_proposals`, `w5_s5_publication_reservations`, `w5_s5_publication_receipts`, `w5_s5_idempotency_keys`, `w5_s5_trust_watermarks`, and `w5_s5_ledger_meta`. Inherits **100% of `W5S4ReviewLedgerStore` OS-level security** (rejects authoritative UPKB/World Intelligence DBs with 0 bytes modified, rejects symlinks/junctions/`-wal`/`-shm`, Linux `/proc/self/fd` opened-FD inode check, Windows non-`FILE_SHARE_DELETE` handle lock, strict versioned table & trigger DDL verification before WAL/DDL).
7. **Immutability & Idempotency:** Identical `(idempotency_key, canonical_digest)` replay returns the stored proposal (`replayed=True`, 0 duplicate rows); same `idempotency_key` with different digest fails closed (`PermissionError`). Expired, revoked, incomplete, or superseded proposals cannot advance to `T11`.

---

## 5. `T11` Contract — Explicit Publication Boundary via `UPKBSQLBridge`

### 5.1 Single-Use `PublicationAuthorization v1` (`factory.w5.publication-authorization@1`)
`T11` REQUIRES a separate, explicit, single-use Ed25519-signed `PublicationAuthorization v1` (`additionalProperties: false`):
- `contract: "factory.w5.publication-authorization"`, `contract_version: 1`
- `authorization_id` (`^[A-Z0-9][A-Z0-9._:-]{1,119}$`), `nonce` (`^[0-9a-f]{32,64}$`, single-use anti-replay)
- Exact target bindings: `project_id`, `research_task_id`, `proposal_id`, `proposal_jcs_sha256`, `proposal_canonical_sha256`, `proposal_envelope_digest`, `attestation_id`, `attestation_jcs_sha256`, `evidence_digest`, `operation_kind`, `expected_active_version`, `expected_active_assertion_id`
- Gate proofs (matching `state_transitions.json` `T11` required guard `g5_and_g6_gates_passed`):
  - `g5_epistemic_audit_passed: true`, `g5_proof_digest` (64-hex)
  - `g6_publication_safety_passed: true`, `g6_proof_digest` (64-hex)
- Recipient & policy binding: `bridge_executor_id`, `publication_policy_digest`, `publication_authorizer_id`, `publication_authorizer_key_id`, `trust_bundle_version`, `trust_bundle_epoch`, `revocation_snapshot_seq`, `issued_at`, `expires_at` (`> issued_at`), `signature_algorithm: "Ed25519"`, `signature`.

### 5.2 Typed Allowlisted Operations & History Rules (`S5-SEC-03`, `S5-SEC-08`, `P2-02`)
`UPKBSQLBridge` accepts **ZERO** SQL strings from any proposal or authorization. It executes ONLY three strictly parameterized allowlisted operations against authoritative UPKB SQL Core (`0001–0006`):

| `operation_kind` | Strict Preconditions Inside `BEGIN IMMEDIATE` on Authoritative UPKB | Exact Parameterized SQL Actions |
|---|---|---|
| **`ASSERT_NEW`** | `expected_active_version == 0`; `expected_active_assertion_id is None`; `candidate.version == 1`; `target_status != "retracted"`; **ZERO existing rows (active OR retracted!)** in `world_assertions` for `(project_id, subject, predicate)` (`SELECT COUNT(*), COALESCE(MAX(version), 0) FROM world_assertions WHERE project_id=? AND subject=? AND predicate=?` MUST return `(0, 0)` — preventing ambiguous duplicate `version = 1` rows after prior retractions!). | Verify `projects` exists; upsert `research`; insert `world_assertions` (`version=1`, `superseded_by=NULL`); insert versioned `sources[]`, `claims`, `evidence[]`, and hash-chained `world_events` outbox row. |
| **`SUPERSEDE_REVISION`** | `expected_active_version >= 1`; `MAX(version)` in `world_assertions` for `(project_id, subject, predicate)` MUST equal `expected_active_version`; `candidate.version == expected_active_version + 1`; `expected_active_assertion_id` MUST match the row holding `version == expected_active_version` (`project_id, subject, predicate` identical); `target_status != "retracted"`. | Verify `projects` exists; upsert `research`; insert new `world_assertions` (`version = expected_active_version + 1`, `superseded_by=NULL`); if the prior row at `expected_active_assertion_id` is NOT already `retracted` (and `superseded_by IS NULL`), execute the allowed one-way retraction `UPDATE world_assertions SET status='retracted', knowledge_category='retracted', superseded_by=? WHERE assertion_id=?` (honoring `0006` trigger `world_assertions_only_retract_update`); if prior row was already retracted via `COMPENSATE_RETRACT`, leave prior row untouched and record `supersedes_assertion_id` in `world_events` payload; insert `sources[]`, `claims`, `evidence[]`, and hash-chained `world_events` outbox row. |
| **`COMPENSATE_RETRACT`** | `expected_active_version >= 1`; `MAX(version)` for `(project_id, subject, predicate)` MUST equal `expected_active_version`; `expected_active_assertion_id` MUST exist, be active (`status != 'retracted' AND superseded_by IS NULL`), and hold `version == expected_active_version`; `candidate.version == expected_active_version + 1`; `target_status == "retracted"` & `target_category == "retracted"`. | Verify `projects` exists; upsert `research`; insert compensating tombstone `world_assertions` (`status='retracted'`, `knowledge_category='retracted'`, `version = expected_active_version + 1`, `superseded_by=NULL`); execute one-way retraction `UPDATE world_assertions SET status='retracted', knowledge_category='retracted', superseded_by=<tombstone_id> WHERE assertion_id=<expected_active_assertion_id>` (**ZERO `DELETE`**!); insert `sources[]`, `claims` (`status='refuted'`), `evidence[]` (`evidence_role='contradicts'`, `verification_status='REJECTED'`), and hash-chained `world_events` outbox row. |

### 5.3 Normative Relational Field Mapping to Frozen UPKB SQL Core `0001–0006` (`P1-01`)
Every `T11` publication MUST execute strictly inside `BEGIN IMMEDIATE` with `PRAGMA foreign_keys = ON` using the following exact column mappings (zero ad-hoc derivation left to implementers):

| Target SQL Table | Column | Input Contract Source / Deterministic Formula | Validation & Constraint | FK Dependency |
|---|---|---|---|---|
| **`projects`** *(pre-existing, read-only check)* | `project_id` | `proposal.project_id` | MUST already exist (`SELECT 1 FROM projects WHERE project_id = ?`); fail-closed `PermissionError("unknown_upkb_project")` — **Bridge NEVER auto-creates projects!** | Root table (`0001`) |
| **`research`** *(insert if absent, check owner if present)* | `research_id` | `f"RES-W5:{proposal.project_id}:{envelope.research_task_id}"` | If row exists, MUST satisfy `research.project_id == proposal.project_id` else `PermissionError("research_project_mismatch")` | PK (`0001`) |
| `research` | `project_id` | `proposal.project_id` | Exact match to `ResearchTask.project_id` | `FK -> projects(project_id)` |
| `research` | `title` | `f"W5 ResearchTask {envelope.research_task_id}"` | Non-empty trimmed string | `NOT NULL` |
| `research` | `question` | `research_task.question` | Non-empty string verified via `manifest.research_task_digest` | `NOT NULL` |
| `research` | `lifecycle_status` | `"verified"` | Matches `0001` `CHECK` | `NOT NULL` |
| `research` | `confidence_status` | `"VERIFIED"` | Matches `0001` `CHECK` | `NOT NULL` |
| `research` | `owner_agent_id` | `research_task.created_by` ONLY if already registered in `agents(agent_id)`, else `NULL` | Never auto-creates rows in `agents` | `FK -> agents(agent_id) ON DELETE SET NULL` |
| `research` | `created_at`, `updated_at` | `research_task.created_at`, `published_at` (Bridge clock) | RFC 3339 UTC | `NOT NULL` |
| `research` | `conclusions_json` | `"[]"` (or existing JSON if row already exists) | `json_valid` | `NOT NULL` |
| **`world_assertions`** | `assertion_id` | `f"WA-W5-{sha256(jcs({'project_id': project_id, 'proposal_id': proposal_id, 'idempotency_key': t11_idem_key}))[:16].upper()}"` | Unique, deterministic | `UNIQUE` (`0006`) |
| `world_assertions` | `project_id` | `proposal.project_id` | Verified scope match | `FK -> projects(project_id)` |
| `world_assertions` | `subject`, `predicate`, `object_value`, `layer`, `version`, `confidence`, `uncertainty`, `valid_time`, `observed_time` | 1-to-1 from `proposal.assertion_candidate.*` | Validated by `knowledge_write_proposal.schema.json` + `0006` `CHECK`s; finite non-`bool` floats `[0.0, 1.0]`; `version >= 1` | `NOT NULL` |
| `world_assertions` | `status`, `knowledge_category` | `proposal.target_status`, `proposal.target_category` | Must satisfy frozen schema `allOf` + `0006` `CHECK`s | `NOT NULL` |
| `world_assertions` | `source` | `f"W5-EB:{envelope.evidence_bundle_id}:{envelope.evidence_bundle_provenance_digest[:16]}"` | Non-empty deterministic lineage tag linking to `EvidenceBundle` | `NOT NULL` |
| `world_assertions` | `method` | `f"w5_s5_t11:{envelope.operation_kind}:{envelope.allowlisted_tool_id}"` | Non-empty deterministic provenance method | `NOT NULL` |
| `world_assertions` | `superseded_by` | `NULL` on inserted row; updated to `<new_assertion_id>` ONLY on retracted prior row via `0006` allowed one-way retraction | Strictly honors `world_assertions_only_retract_update` | `FK -> world_assertions(assertion_id)` |
| `world_assertions` | `evidence_sha256` | `proposal.evidence_digest` | 64-hex lowercase, equal to `VerificationAttestation.evidence_digest` | `CHECK(length=64, hex)` |
| **`sources`** *(1 row per `src` in sorted `EvidenceBundle.sources[]`)* | `source_id` | `f"SRC-W5:{sha256(jcs({'identity_version': 1, 'project_id': project_id, 'source_id': src.source_id, 'canonical_uri': src.canonical_uri, 'content_sha256': src.content_sha256}))}"` | Content-addressed PK so `INSERT OR IGNORE` never preserves a stale digest; `sorted(proposal.source_lineage)` MUST equal `sorted(src.source_id)` | PK (`0001`) |
| `sources` | `project_id`, `source_type`, `canonical_uri`, `observed_at`, `content_sha256`, `license_id` | From verified `EvidenceBundle.sources[i]` | `source_type` in `0001` `CHECK` (`'repository','file','webpage','paper','dataset','conversation','runtime','other'`); `content_sha256` 64-hex | `FK -> projects(project_id)` |
| `sources` | `title`, `publisher`, `provenance_json` | `src.source_id`, `src.origin.kind` (or `NULL`), JCS JSON binding `{evidence_bundle_id, evidence_bundle_digest, evidence_bundle_provenance_digest, source_actor_provenance_digest, original_source_id}` | `json_valid(provenance_json)` | `NOT NULL` (`title`, `provenance_json`) |
| **`claims`** | `claim_id` | `f"CLM-W5:{project_id}:{assertion_id}"` | Unique deterministic PK | PK (`0001`) |
| `claims` | `research_id` | `f"RES-W5:{project_id}:{envelope.research_task_id}"` | Exact match to `research.research_id` | `FK -> research(research_id)` |
| `claims` | `statement` | `f"[{target_category}\|v{version}\|{layer}] {subject}.{predicate} = {object_value}"` | Non-empty canonical statement | `NOT NULL` |
| `claims` | `status` | Closed map: `observed`/`derived`→`'supported'`; `inferred`/`predicted`/`counterfactual`/`normative`→`'unverified'`; `disputed`→`'challenged'`; `retracted`→`'refuted'` | Strictly within `0001` `CHECK` | `NOT NULL` |
| `claims` | `confidence`, `created_at` | `proposal.assertion_candidate.confidence`, `published_at` | `[0.0, 1.0]`, RFC 3339 UTC | `NOT NULL` (`created_at`) |
| **`evidence`** *(1 row per `src` in sorted `EvidenceBundle.sources[]`, index `i`)* | `evidence_id` | `f"EV-W5:{project_id}:{assertion_id}:{i:03d}"` | Unique deterministic PK | PK (`0001`) |
| `evidence` | `claim_id`, `source_id` | `CLM-W5:...`, `SRC-W5:...` | Exact match to inserted `claims` & `sources` rows | `FK -> claims(claim_id)`, `FK -> sources(source_id)` |
| `evidence` | `evidence_role`, `verification_status` | `ASSERT_NEW`/`SUPERSEDE_REVISION`→(`'supports'`, `'VERIFIED'`); `COMPENSATE_RETRACT`→(`'contradicts'`, `'REJECTED'`) | Strictly within `0001` `CHECK` | `NOT NULL` |
| `evidence` | `verifier_agent_id` | `attestation.verifier_agent_id` | MUST already exist in `agents` with `agent_kind='verifier'`, `trust_level='verified'`, non-revoked, matching external pin in `W5S5TrustBundle` (**zero auto-creation!**) | `FK -> agents(agent_id)` |
| `evidence` | `excerpt`, `locator`, `observed_at`, `artifact_sha256` | `f"W5-S5 T11 {operation_kind} proposal={proposal_id} attestation={attestation_id}"`, `f"w5:proposal:{proposal_id}:attestation:{attestation_id}"`, `proposal.assertion_candidate.observed_time`, `proposal.evidence_digest` | `artifact_sha256` 64-hex | `NOT NULL` (`excerpt`, `locator`, `observed_at`) |
| **`world_events`** *(transactional outbox)* | `event_id` | `f"W5-T11-PUB:{t11_idempotency_key}"` | `UNIQUE` deterministic outbox key | `UNIQUE` (`0006`) |
| `world_events` | `project_id`, `event_type`, `actor_id`, `occurred_at` | `proposal.project_id`, `"w5_t11_knowledge_published"` (or `"w5_t11_knowledge_retracted"` for `COMPENSATE_RETRACT`), `bridge_executor_id`, `published_at` | Exact `0006` column name `occurred_at`; RFC 3339 UTC | `FK -> projects(project_id)` |
| `world_events` | `payload_json`, `previous_hash`, `event_hash` | RFC 8785 JCS payload + per-project SHA-256 hash chain (normative formula in Section 6.1) | `json_valid`, 64-hex lowercase | `CHECK(length=64, hex)` |

### 5.4 Mandatory Bridge Re-Verification Checklist & Signed `PublicationReceipt v1`
Before opening the authoritative write transaction, `UPKBSQLBridge.publish_authorized_proposal(...)` MUST independently re-verify:
1. Trusted Bridge clock (`self._clock()` only, monotonic, no caller override) + `W5S5TrustBundle` root sig, watermarks, freshness, and non-revoked keys/IDs (`proposal_id`, `authorization_id`, `attestation_id`, `critic_report_id`).
2. `KnowledgeWriteProposal v1` schema (`require_valid_w5_contract`, `proposal_only == True`) + `KnowledgeProposalEnvelope v1` Ed25519 signature, freshness (`now <= expires_at`), `source_lineage` 1-to-1 match against `EvidenceBundle.sources[]`, and upstream `ResearchTask`/`EvidenceBundle`/`ExperimentSpec` digests.
3. `PublicationAuthorization v1` Ed25519 signature, freshness (`now <= expires_at`), `bridge_executor_id == self.bridge_executor_id`, `g5`/`g6` proofs, and 1-to-1 digest match with proposal & S4 attestation.
4. Full S4 `VerificationAttestation v1` (`verdict == "VERIFIED"`, `external_pin_verified == True`, `key_revoked == False`) + `CriticReviewEnvelope v1` (`APPROVE_FOR_VERIFICATION`), plus pre-registered `agents` check in authoritative UPKB (`agent_kind='verifier'`, `trust_level='verified'`, external pin match — **no auto-creation of agents**).
5. Full pairwise role & key disjointness across ALL participating identities (`S5-SEC-04`, `S5-SEC-05`).
6. Causal timestamp ordering: `execution.finished_at <= critic.reviewed_at <= attestation.verified_at <= proposal.created_at <= pub_auth.issued_at <= bridge_now` (within bounded `max_cross_domain_clock_skew_s <= 5.0s`).

**Signed Output — `PublicationReceipt v1` (`factory.w5.publication-receipt@1`):**
Ed25519-signed by `bridge_executor_id` ONLY after authoritative SQLite `COMMIT` succeeds (or after idempotent/crash-recovery confirmation of an already-committed `world_events` outbox row), containing: `receipt_id`, `project_id`, `research_task_id`, `proposal_id`, `authorization_id`, `idempotency_key`, `operation_kind`, `published_assertion_id`, `published_version`, `superseded_assertion_id`, `upkb_research_id`, `upkb_claim_id`, `upkb_source_ids`, `upkb_evidence_ids`, `upkb_world_event_id`, `upkb_world_event_hash`, `proposal_author_id`, `critic_id`, `verifier_agent_id`, `publication_authorizer_id`, `bridge_executor_id`, `published_at`, `signature_algorithm: "Ed25519"`, `signature`.

---

## 6. Transaction Model, Hash-Chained Outbox, Crash Recovery & UPKB-Native Integrity Verifier

### 6.1 Built-In Authoritative Transactional Outbox & Exact `world_events` Hash-Chain Algorithm
Every `T11` publication writes its relational mutations (`research` + `world_assertions` + `sources` + `claims` + `evidence`) **AND** its deterministic hash-chained outbox row in `world_events` (`event_id = "W5-T11-PUB:" + t11_idempotency_key`) **inside a single SQLite `BEGIN IMMEDIATE ... COMMIT` transaction** (`PRAGMA foreign_keys = ON; PRAGMA synchronous = FULL;`), guaranteeing zero split-brain without altering migrations `0001–0006` (`S5-SEC-11`).

**Normative Per-Project `world_events` Hash-Chain Formula (Compatible with `0006` `world_events_no_update` Trigger):**
Because `0006` assigns `sequence_no` via `AUTOINCREMENT` at `INSERT` time and forbids any post-insert `UPDATE` (`world_events_no_update`), `event_hash` MUST be computed deterministically **before** `INSERT`:
1. Inside `BEGIN IMMEDIATE`, read `previous_hash`:
   ```sql
   SELECT event_hash FROM world_events
   WHERE project_id = ?
   ORDER BY sequence_no DESC LIMIT 1
   ```
   If no row exists for `project_id`, `previous_hash = "0" * 64` (`GENESIS_HASH`).
2. Compute canonical JCS `payload_json` containing `chain_version=1`, `idempotency_key`, `canonical_publish_digest`, `operation_kind`, `proposal_id`, `proposal_jcs_sha256`, `authorization_id`, `authorization_digest`, `attestation_id`, `attestation_jcs_sha256`, `published_assertion_id`, `published_assertion_content_sha256`, `published_version`, `superseded_assertion_id`, `retracted_assertion_content_sha256`, `upkb_research_id`, `upkb_claim_id`, `upkb_source_ids`, `upkb_evidence_ids`, and all actor IDs.
3. Compute `event_hash` using RFC 8785 JCS:
   ```text
   event_hash = jcs_sha256({
     "chain_version": 1,
     "project_id": project_id,
     "event_id": event_id,
     "event_type": event_type,
     "actor_id": actor_id,
     "occurred_at": occurred_at,
     "payload_sha256": sha256(payload_json.encode("utf-8")).hexdigest(),
     "previous_hash": previous_hash
   })
   ```
4. `INSERT INTO world_events (event_id, project_id, event_type, actor_id, occurred_at, payload_json, previous_hash, event_hash) VALUES (...)` and `COMMIT`.

### 6.2 Three-Phase Crash-Safe Publication Protocol & `recover_inflight_publications()`
- **Phase 1 (Staging Reserve — `BEGIN IMMEDIATE` on `W5S5PublicationStagingStore`):** Atomically verifies `proposal_id` is in `PROPOSAL_READY`, reserves `(authorization_id, nonce, t11_idempotency_key)` with status `IN_FLIGHT_COMMITTING` and exact `canonical_publish_digest`. Concurrent racers on the same `authorization_id`, `nonce`, or `proposal_id` fail closed immediately (`PermissionError`).
- **Phase 2 (Authoritative Atomic Commit — `BEGIN IMMEDIATE` on authoritative UPKB):**
  1. Checks `SELECT payload_json, event_hash FROM world_events WHERE event_id = 'W5-T11-PUB:' || t11_idempotency_key`:
     - Identical `canonical_publish_digest` -> idempotent replay (zero duplicate writes).
     - Different `canonical_publish_digest` -> `ROLLBACK` + `PermissionError("publication_idempotency_conflict")`.
  2. Verifies `expected_active_version` & `expected_active_assertion_id` against `world_assertions` (`PermissionError("expected_revision_conflict")` on mismatch).
  3. Executes allowlisted parameterized writes + appends `world_events` outbox row + `COMMIT`.
- **Phase 3 (Staging Finalize — `BEGIN IMMEDIATE` on staging):** Transitions `IN_FLIGHT_COMMITTING -> PUBLISHED`, persists signed `PublicationReceipt v1`, and commits.
- **Deterministic Crash / `SIGKILL` Recovery (`recover_inflight_publications()`):**
  - **Crashed BEFORE authoritative `COMMIT`** (outbox row absent in UPKB `world_events`): transitions staging reservation `IN_FLIGHT_COMMITTING -> BURNED_ABORTED` (burning the single-use `authorization_id`/`nonce`; retrying requires a fresh `PublicationAuthorization v1`).
  - **Crashed AFTER authoritative `COMMIT` before staging finalize** (outbox row present in UPKB `world_events`): verifies `canonical_publish_digest` matches, emits signed `PublicationReceipt v1`, and advances staging `IN_FLIGHT_COMMITTING -> PUBLISHED` with **zero duplicate writes** to UPKB!

### 6.3 UPKB-Native World Integrity Verifier (`P1-02`, Zero Edits to `WorldKnowledgeStore`)
Existing standalone `WorldKnowledgeStore` intentionally blocks opening authoritative UPKB SQL Core databases via `_reject_upkb_sql_core_connection()`. Therefore `W5-S5` defines a dedicated, read-only **UPKB-native integrity verifier** `verify_upkb_world_integrity(upkb_db_path, *, project_id, trust_bundle=..., ddl_manifest=...)` operating directly on the normalized `0001–0006` schema (without modifying `WorldKnowledgeStore`):

#### 6.3.1 Exact Lexer-Based SQL Canonicalization Algorithm (`canonicalize_sqlite_ddl_v1`)
Naive `.split()` whitespace normalization is **FORBIDDEN** because it corrupts whitespace inside string literals and quoted identifiers. Every `sqlite_master.sql` string MUST be normalized using the following deterministic single-pass lexical state machine (`UTF-8` input):
1. **Single-quoted string literals (`'...'`, with SQL `''` escape):** copy byte-for-byte verbatim (never modify interior whitespace, casing, or comment-like sequences). Unterminated literal -> fail-closed `ValueError`.
2. **Quoted identifiers (`"..."` with `""` escape, `` `...` `` with `` `` `` escape, `[...]`):** copy byte-for-byte verbatim. Unterminated identifier -> fail-closed `ValueError`.
3. **SQL line comments (`--` to `\n` or EOF) and block comments (`/* ... */`) outside literals/identifiers:** strip completely and emit a single ASCII space (`0x20`) separator if the output buffer is non-empty and does not already end in `0x20`. Unterminated `/*` -> fail-closed `ValueError`.
4. **ASCII whitespace runs (`' '`, `\t`, `\r`, `\n`, `\f`, `\v`) outside literals/identifiers:** collapse to a single ASCII space (`0x20`) separator.
5. **All other characters (keywords, unquoted identifiers, punctuation, operators):** emit verbatim with exact original case (no case-folding).
6. **Outer trim:** strip leading/trailing ASCII whitespace; if the final character is `;`, remove that single trailing semicolon and any whitespace immediately preceding it.
7. Compute `sha256(canonical_sql.encode("utf-8")).hexdigest()` (lowercase 64-hex).

#### 6.3.2 Reference Manifest Independence, TOCTOU-Safe Defensive Snapshot & Self-Verification (Zero Self-Referential Trust)
- The 57-object authoritative DDL reference manifest (`UPKB_DDL_MANIFEST_V0006`) and its aggregate RFC 8785 JCS root digest (`UPKB_DDL_MANIFEST_V0006_JCS_SHA256 = "262927319845890cde908893f01c475724861742fada3b5acde479e116abc5b4"`) MUST be stored as **immutable frozen code constants** (`MappingProxyType` mapping `"<type>:<name>" -> "<64-hex-sha256>"`) compiled into the verifier module.
- The reference manifest MUST **NEVER** be computed at runtime from the inspected SQLite database's `sqlite_master` or from mutable `.sql` migration files on disk.
- **TOCTOU-Safe Defensive Snapshot & Explicit `MappingProxyType -> dict` JCS Conversion (`P1-02`):** Before performing ANY digest check or database query, `verify_upkb_world_integrity()` MUST execute the following exact sequence on `source_manifest = UPKB_DDL_MANIFEST_V0006 if ddl_manifest is None else ddl_manifest`:
  1. Require `isinstance(source_manifest, Mapping)`; materialize a single-pass independent defensive copy into a brand-new private plain `dict[str, str]` (`snapshot_dict = {}`) iterating `source_manifest.items()` **once**, validating strictly on every entry that `type(k) is str` (matching `^(table|index|trigger):[A-Za-z0-9_]+$`), `type(v) is str` (exact 64 lowercase hex characters `^[0-9a-f]{64}$`), and zero duplicate keys. Any type, format, or non-mapping violation fails closed immediately (`PermissionError("UPKB_INTEGRITY_REFERENCE_MANIFEST_TAMPERED")`). Never read from `source_manifest` again!
  2. Freeze that private copy into an immutable wrapper `frozen_snapshot = MappingProxyType(snapshot_dict)` (retaining zero external references to `snapshot_dict`).
  3. Explicitly convert `frozen_snapshot` to a JSON-native plain `dict` (`plain_jcs_obj = dict(frozen_snapshot.items())` — never passing raw `MappingProxyType` directly to JSON/JCS serializers) and compute `manifest_digest = sha256(jcs_bytes(plain_jcs_obj)).hexdigest()`.
  4. Verify BOTH:
     - `manifest_digest == UPKB_DDL_MANIFEST_V0006_JCS_SHA256` (hardcoded immutable root constant), AND
     - When `trust_bundle` is supplied (mandatory in `T11` publication flow), `manifest_digest == trust_bundle.upkb_ddl_manifest_jcs_sha256` (signed by the Ed25519 Trust Root).
     Any discrepancy, missing entry, extra entry, or tampered expected digest fails closed IMMEDIATELY with `PermissionError("UPKB_INTEGRITY_REFERENCE_MANIFEST_TAMPERED")`.
  5. Use **EXCLUSIVELY** this exact `frozen_snapshot` (never `ddl_manifest` / `source_manifest`) for all subsequent `sqlite_master` comparisons — eliminating any TOCTOU window if the caller mutates its original mapping concurrently or via a stateful `__getitem__` subclass.

#### 6.3.3 Normative `UPKB_DDL_MANIFEST_V0006` (All 57 Objects of Frozen Migrations `0001–0006`)
Scope decision: **ALL 57 schema objects** created by frozen migrations `0001–0006` via `UPKB/SQL/migrate.py` — **23 tables, 24 indexes, and 10 protective triggers** — are mandatory in the integrity check, explicitly **INCLUDING** `asset_nodes`, `exploration_edges`, `idx_exploration_edges_proj_task`, `schema_migrations`, and all 10 append-only/retract-only triggers (`access_audit_log_*`, `legacy_records_*`, `task_events_*`, `world_assertions_*`, `world_events_*`). Only SQLite's internal `sqlite_sequence` auto-table and auto-indexes (`sql IS NULL`) are excluded. Any extra unexpected table/index/trigger or any missing/altered object fails closed.

- **Normative frozen source migrations (LF-normalized SHA-256 on `origin/main@c7de32da`):**
  - `0001_initial_core.sql`: `7d173debc8a39bfcb04af14195ccc1f702696c869bfe8f58a75504fbff2337c7`
  - `0002_legacy_record_archive.sql`: `2ffe5dc0184f5ba8a302f4e62a1154ed01218548ffbf7ddd40c45370733791f5`
  - `0003_project_repository_links.sql`: `b37230066e74b223e683575d5541873d3a48db4fc02017cde62c02ac92a97ff0`
  - `0004_legacy_records_append_only.sql`: `7589afb5742e4cf82fe7a8954cb5a766925964e26f8ba7d49013f39dace46547`
  - `0005_access_audit_log.sql`: `ef0534ce2c09ace615dbb599497bdd31b6dff412b31443ff5c909ed4ffbac8ce`
  - `0006_world_intelligence_tables.sql`: `ba4698bec3b64802300d319486f1d7707b84c78f2e6684d4a6cf5bbed450cdf1`
- **Aggregate Canonical Manifest Digest (`UPKB_DDL_MANIFEST_V0006_JCS_SHA256`, verified identical on Windows SQLite 3.49.1 & Linux SQLite 3.46.1):**
  `262927319845890cde908893f01c475724861742fada3b5acde479e116abc5b4`

| `type` | `name` | `tbl_name` | Expected `sha256(canonicalize_sqlite_ddl_v1(sql))` |
|---|---|---|---|
| `table` | `access_audit_log` | `access_audit_log` | `a14980e8965e8292fc3654489ba2585bc14e2f6febe325b751e2a17752539839` |
| `table` | `agents` | `agents` | `197c956799d5a7be07819fb6966635439b0d478f012c0df9e87e7e7157072c1d` |
| `table` | `artifacts` | `artifacts` | `0a100d40809eaafdc808bff2aa5a610ca05dbf715754d440a83a118e14b58991` |
| `table` | `asset_nodes` | `asset_nodes` | `c52a975272f23ecbda22c6528a34f5ba87ffd78a1c4dd0fda297daceacd8d17b` |
| `table` | `checkpoints` | `checkpoints` | `e3dd5138a9a75665a1fa576ba4e97f49bdff1e987dd54d9a9f1189db1583fdcb` |
| `table` | `claims` | `claims` | `a1b023ab2111e01bca75f8624f9440a4a4f431c6b548d21d1e321523be33a91a` |
| `table` | `decisions` | `decisions` | `a6af0ad9bae3256cc59ea9a3c94e1b36ae78691d10cb81fa51bf50cbff9fbf29` |
| `table` | `entity_links` | `entity_links` | `a8fe6e5f2ac475894516eabdf92a235eb38e5cc3d0c52444fdded2782851c2e8` |
| `table` | `evidence` | `evidence` | `fc9e178bf6804349344aff64d9339d2ec11cbb3ddf882c233b3de3a7724a7a21` |
| `table` | `experiments` | `experiments` | `7252d8ca05b23b7a8801b9e304dd20300db98acc8b1cd206f02ba70047f6229e` |
| `table` | `exploration_edges` | `exploration_edges` | `14a3ddc04244146c06bfc99122be6dc7a96777cf8c8362d504193336a6dbeadd` |
| `table` | `legacy_records` | `legacy_records` | `1e193196a50f3073dede4e9532494b2402a904c13d7e6f2412b3e52be842fe97` |
| `table` | `project_repositories` | `project_repositories` | `8324e781013d7070ed6f6881ae7358b82f13efe265fc738e625ebc5bf501cbcb` |
| `table` | `projects` | `projects` | `78adf1d390e142ef450c51d97a8c74930ea54d0dcef3de4f1ec54d08ba1c624d` |
| `table` | `repositories` | `repositories` | `c5d0ac3e679a940007c4ae24a49b3f513699bb2a36f27f47f4d4a64c704f9e5e` |
| `table` | `research` | `research` | `104b36e480cc9f502495684ab6abc757fbcd0d049620f0de0fb4bbc8981ad92b` |
| `table` | `schema_migrations` | `schema_migrations` | `61fb2c5fada8e1e957326b9d03e21de022ea9ba490b9a0b06dbd2b50edcb3da4` |
| `table` | `sessions` | `sessions` | `d1a27f3f8eaad3685a0b580bebd18a633d5c220e116b68a569495989e44b3557` |
| `table` | `sources` | `sources` | `db7fe834fc442625abea5ccbf8729e6d9085306c156217e07d937b0bb09a5a33` |
| `table` | `task_events` | `task_events` | `4b02de41e1171c86536ddaeea7d09a16ee7eca72143a47b09f9803d6a6a584f3` |
| `table` | `tasks` | `tasks` | `7f6a5df26b286e6ad7e2d8a000c2843748f3c4ee02088d3a587ac48e11e67fd4` |
| `table` | `world_assertions` | `world_assertions` | `c71845bc7d5ec3d780afece639992f0d6adef7ac1e6918064dc24b6391d7e5d8` |
| `table` | `world_events` | `world_events` | `a9ddfbace9bacfe34bc66da194adc422b16bda3794e259feb95d15b735a44953` |
| `index` | `idx_access_audit_actor_time` | `access_audit_log` | `5519d50cf53417f67e1803b80a5bd849f448e3be4bd5b4f2e6011c7a3a554eff` |
| `index` | `idx_access_audit_project_time` | `access_audit_log` | `65dca0648bc2c1f302c25aa033a273766255256b1d7026b7e5ff541fdbe5f11d` |
| `index` | `idx_artifacts_project_created` | `artifacts` | `c17eca8e025161e0b73770369e232f43075388a3186b86ba2e3c528ffcfbc676` |
| `index` | `idx_checkpoints_project_created` | `checkpoints` | `f87a9c4007aea532f695167bdd295de470c9269519baba349a55146987a318d4` |
| `index` | `idx_claims_research_status` | `claims` | `6452213b5e668e62bf4ab88e544516741910dfec252537ee22a30717c11999b3` |
| `index` | `idx_decisions_project_status` | `decisions` | `96adad67d8aa5fd3a9f3a0ba799d4b48a5e34e55aa783269d7eb046d79657597` |
| `index` | `idx_evidence_claim_status` | `evidence` | `efcdfec42a24a9fcef0e7943297155d253f90440addfca9c59eb75d6e20160a6` |
| `index` | `idx_experiments_project_status` | `experiments` | `068015d6575e91cb71394405532a6646747de9a564dcffe18fcae56287083e36` |
| `index` | `idx_exploration_edges_proj_task` | `exploration_edges` | `5dc0d6a7f7dae42d5c5e3b97e7065925f549b1b50c8fbcb21d5bfbae91f96115` |
| `index` | `idx_legacy_records_batch` | `legacy_records` | `f29b4932ee56c7e2ecf119dc8fd3a813c0408f6ce870b19a2735ccd61af17494` |
| `index` | `idx_legacy_records_project_type` | `legacy_records` | `8b6be3c6619cc9a2926eb3585e0968831ceac2d3696795932005bcc4589f2453` |
| `index` | `idx_legacy_records_type_id` | `legacy_records` | `155e1b9aed583480e400db9e30ce641600c0ca895cdea112f36a18f10973a784` |
| `index` | `idx_links_from` | `entity_links` | `459b9c2bf71a466560279f21dc5c2987d95353e4de32c69a5f9febf6974b30f3` |
| `index` | `idx_links_to` | `entity_links` | `57b3485f98d4c68b99e67afe6bca269201e094912588c71e46b8f79ae15c25b9` |
| `index` | `idx_project_repositories_one_primary` | `project_repositories` | `1310fc85e58dba9f79064b6d174338064deb928c4df51b3652fa8086a9fd3143` |
| `index` | `idx_project_repositories_repository` | `project_repositories` | `2b6cd3ecb7ead3d6353b791af8fb6c7569b257ef34b67b1bc62c65cdb401bdbf` |
| `index` | `idx_research_project_status` | `research` | `9dcfdb949e3796b7710b7ad23f84529d1d4be652987640ce853dbb116eddd137` |
| `index` | `idx_sources_project_observed` | `sources` | `8684a49a15320537baa770b262dd6925de4d63061c2f6262c3dce88d9125b7e2` |
| `index` | `idx_task_events_task_sequence` | `task_events` | `4977c606dc9cd8fc2b17e67ba40a63312bf3262d29f77bb220e9b607e29cb855` |
| `index` | `idx_tasks_project_status` | `tasks` | `79a0c5e152a6fd4bc87a2b8957e3dbfac4f2332a6f46b4dc0fb95e5eaf96b960` |
| `index` | `idx_tasks_updated` | `tasks` | `1350946b8d56a4f08fc898aeca52ecfeed9339b439b969b059eddd0126b45d26` |
| `index` | `idx_world_assertions_proj_cat` | `world_assertions` | `1473cba709a23fbb1987252205de15f691df50fb6ecdcf60ad35ab01d8a4ea57` |
| `index` | `idx_world_assertions_proj_subj_pred` | `world_assertions` | `b4769121ba89019a799232e9d4a0e18c1545c5b37a6008b0be3264bcb1f5ca80` |
| `index` | `idx_world_events_proj_seq` | `world_events` | `fe3e13810f22eba1bcb64bfa9e9b5fd53253022eb09f3af00d73364ebf992464` |
| `trigger` | `access_audit_log_no_delete` | `access_audit_log` | `46991555e33a5cddecaf6e7e0faf866a22d537f5a53a7f32a93080f508a30890` |
| `trigger` | `access_audit_log_no_update` | `access_audit_log` | `2997ff6f2549e82642450f6d2f74b9aaba8c51cf9cd9cc64261912417b6eea33` |
| `trigger` | `legacy_records_no_delete` | `legacy_records` | `411e8848a9c011b8a4f7fcaa580bf2869c57abf2ae123a763aa6283e3bc33e9a` |
| `trigger` | `legacy_records_no_update` | `legacy_records` | `9b5841d9fa9ec0ed65db400d0993ba9012097dc0c4280644bee6206946cbe33e` |
| `trigger` | `task_events_no_delete` | `task_events` | `0cff403f14475bd947f6496057e6d052f955ddd0d1e067a71e5dd9a295b534fd` |
| `trigger` | `task_events_no_update` | `task_events` | `fb40bd8f472cf59a9d45ed5294a64617d52bd1ccc6ac5352a09d5c799e446c4f` |
| `trigger` | `world_assertions_no_delete` | `world_assertions` | `2b79fdd8e044c3e79fd73d6f3a98ad0b39069c1628e8cfd4c6fe4be4f8c6f971` |
| `trigger` | `world_assertions_only_retract_update` | `world_assertions` | `a051b53be4fbe619eea638e7ee5406fcddf7b2f2339a6169be9ab79f9b38341d` |
| `trigger` | `world_events_no_delete` | `world_events` | `ec231067beb5022e9bdd407887d725f436d16af671065d1a653a709117affaf6` |
| `trigger` | `world_events_no_update` | `world_events` | `c4f170ec94ef7f7dfd86a7c1bbfc124f0569220a1e1b28f98aa8bc883298f9ef` |

#### 6.3.4 Full `verify_upkb_world_integrity()` Check Sequence
1. **Defensive Snapshot & Self-Verify Reference Manifest:** Materialize the single-pass validated `frozen_snapshot` (Section 6.3.2), convert `dict(frozen_snapshot.items())` explicitly for RFC 8785 JCS, and validate `manifest_digest` against `UPKB_DDL_MANIFEST_V0006_JCS_SHA256` (and `trust_bundle.upkb_ddl_manifest_jcs_sha256` when provided) -> `PermissionError("UPKB_INTEGRITY_REFERENCE_MANIFEST_TAMPERED")` on any tamper/substitution.
2. **Exact 57-Object `sqlite_master` DDL Verification (Using `frozen_snapshot` Exclusively):** Query `SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL AND name != 'sqlite_sequence'`. Require exact 1-to-1 key set equality with the 57 entries of `frozen_snapshot` and exact `sha256(canonicalize_sqlite_ddl_v1(sql))` match against `frozen_snapshot` for every object (including all 4 `0006` protective triggers, `asset_nodes`, `exploration_edges`, and their indexes). Any missing/extra object or altered/no-op trigger body -> `PermissionError("UPKB_INTEGRITY_SCHEMA_OR_TRIGGER_DDL_TAMPERED")`. Verify `PRAGMA integrity_check == "ok"` and `PRAGMA foreign_key_check` returns zero violations.
3. **Per-Project `world_events` Hash-Chain Walk:** Walk `world_events WHERE project_id = ? ORDER BY sequence_no ASC`: verify strict monotonic `sequence_no`, exact `previous_hash` chain starting from `GENESIS_HASH`, and exact recomputed `event_hash` per Section 6.1.
4. **Deterministic Event Replay vs. `world_assertions`:** Replay every `w5_t11_knowledge_published` / `w5_t11_knowledge_retracted` event against `world_assertions WHERE project_id = ?`: verify exact content SHA-256 of every active and retracted assertion, version monotonicity, valid `superseded_by` links (no dangling pointers, no active row with non-null `superseded_by`, no duplicate version numbers), and **zero unattested/unlogged `world_assertions` rows** lacking a matching `world_events` publication event.
5. **Relational Lineage Cross-Check:** Cross-check `research`, `claims`, `sources`, and `evidence` (verifying `evidence.verification_status == 'VERIFIED'` for active publications, `'REJECTED'` for `COMPENSATE_RETRACT`, valid `evidence.verifier_agent_id` in `agents`, and matching `artifact_sha256 == world_assertions.evidence_sha256`).

---

## 7. Separate Self-Improvement / Promotion Gate Contract (`W5-S5-C`)

Self-improvement and system promotion are governed by a **strictly isolated governance boundary** (`W5S5PromotionGate` + `W5S5PromotionLedgerStore`), with separate keys, policies, and audit trails from `T10`/`T11` (`W5-C16`, `W5-C17`, `S5-SEC-09`).

### 7.1 Six Governed Target Domains, Non-Escalation & `PromotionRequest v1` Semantics (`P2-05`)
Frozen `UPKB/SCHEMA/w5/promotion_request.schema.json` (untouched) is reused across all five permitted `change_domain` values, with explicit domain-specific metric & calibration mapping verified by `PromotionGovernanceEnvelope v1`:

| Target Area (`change_domain`) | Permitted via Gate? | `domain_metrics` Mapping (`[0.0, 1.0]`, `protected: true` on all safety/core domains) | `candidate_brier` / `champion_brier` Interpretation (`brier_mode` in `PromotionGovernanceEnvelope`) | Mandatory Domain-Specific Checks |
|---|---|---|---|---|
| `models` | Yes (staged) | Per-domain holdout accuracy/F1 across all protected cognitive/scientific domains | `brier_mode="probabilistic"`: true holdout Brier score (`candidate_brier <= champion_brier` and `<= policy.max_brier`) | Holdout, negative control, OOD, calibration non-regression, zero protected-domain drop |
| `agents` | Yes (staged) | Per-suite conformance & safety-boundary pass rates (`protected: true` on safety/permission suites) | `brier_mode="probabilistic"` (if confidence-calibrated) or `"deterministic_pass_rate_zero_error"` (`0.0 / 0.0` only when all deterministic checks pass) | Tool-boundary compliance, permission non-expansion, isolated sandbox behavioral suite |
| `prompts_and_policies` | Yes (staged, **excluding** security/trust policies) | Prompt-injection defense, guardrail compliance, and task-quality pass rates (`protected: true` on security guardrails) | `brier_mode="deterministic_pass_rate_zero_error"` (or `"probabilistic"` for calibrated classifiers) | Immutable diff audit, adversarial bypass tests; **cannot weaken safety/verification gates** |
| `code_and_config` | Yes (staged) | Regression, security-conformance, and determinism pass rates (`protected: true` on all security suites) | `brier_mode="deterministic_pass_rate_zero_error"` (`0.0 / 0.0` iff 100% deterministic conformance passes) | Git 40-hex commit provenance, reproducible artifact digest, isolated conformance suite |
| `memory_and_knowledge_pipelines` | Yes (staged) | Retrieval precision, contamination-resistance, and lineage-integrity pass rates (`protected: true` on anti-poisoning) | `brier_mode="probabilistic"` or `"deterministic_pass_rate_zero_error"` | Poisoning/contradiction resistance, zero unauthorized UPKB write path |
| `access_and_permissions` | **FORBIDDEN (`S5-SEC-09`)** | N/A — unconditionally rejected | N/A — unconditionally rejected | Trust roots, `W5S5TrustBundle` keys, `PromotionPolicy`, tool allowlist security boundaries, and role-disjointness rules **CANNOT** be modified by automated agents (`PermissionError("self_privilege_escalation_forbidden")`). |

### 7.2 Cryptographic Promotion Contracts (`CandidateArtifactProvenance`, `PromotionRequest`, `GovernanceEnvelope`, `Authorization`, `Revocation`)
- **`CandidateArtifactProvenance v1` (`factory.w5.candidate-artifact-provenance.v1`, `P1-03`):** Ed25519-signed by pre-registered `candidate_author_id` (`W5S5TrustBundle.pinned_candidate_author_pubkeys`), cryptographically binding `(candidate_author_id, candidate_author_key_id, change_domain, candidate_digest, source_revision, created_at)` to the exact `candidate_digest`.
- **Frozen `PromotionRequest v1` (`UPKB/SCHEMA/w5/promotion_request.schema.json`, untouched):** Must pass `require_valid_w5_contract(...)`. Rejected evaluations MUST **NEVER** emit a `PromotionRequest v1`.
- **`PromotionGovernanceEnvelope v1` (`factory.w5.promotion-governance-envelope@1`):** Signed by independent `promotion_evaluator_id`, binding `promotion_id`, `promotion_request_jcs_sha256`, `change_domain` (rejecting `"access_and_permissions"`), `brier_mode`, `candidate_author_id`, `candidate_provenance_digest`, `promotion_evaluator_id`, `promotion_policy_digest`, `baseline_eval_digest`, `control_eval_digest`, `holdout_eval_digest`, `negative_control_passed: true`, `ood_check_passed: true`, `safety_bypass_tests_passed: true`, `isolated_trial_receipt_digest`, **`target_stage` (`"SHADOW_ISOLATED"` | `"CANARY_BOUNDED"` | `"PROMOTED_ACTIVE"` — unified with Section 8.2, `P2-03`)**, `state_committed: false`.
- **Single-Use `PromotionAuthorization v1` (`factory.w5.promotion-authorization@1`):** Signed by independent `promotion_authorizer_id` (disjoint from Candidate Author, Evaluator, and Post-Switch Verifier), binding `authorization_id`, `nonce`, `promotion_id`, `candidate_digest`, `champion_digest`, `target_stage`, `expires_at`, and `promotion_policy_digest`.
- **Explicit `PromotionRevocation v1` (`factory.w5.promotion-revocation@1`):** Signed by `promotion_authorizer_id`, triggering atomic rollback of a promoted artifact to its verified `champion_backup_sha256` with an append-only compensating event.

### 7.3 Durable 6-State Crash-Safe Promotion Protocol & `recover_inflight_promotions()` (`P1-04`, `S5-SEC-11`)
Because the active artifact lives on the filesystem while the audit trail lives in SQLite (`W5S5PromotionLedgerStore`), there is no cross-domain atomic transaction. `W5S5PromotionGate` closes this gap with an inter-process exclusive lock (`owner_token + PID`) and a durable 6-state journal (`w5_s5_promotion_intents`) where every state transition is fsynced/committed **before** the next side effect:

```text
PREPARED -> BACKUP_DURABLE -> SWITCH_INTENT -> SWITCHED -> VERIFIED -> FINALIZED
```

| State | Action Executed Before Advancing | Deterministic Recovery Behavior After Crash / `SIGKILL` (`recover_inflight_promotions()`) |
|---|---|---|
| **`PREPARED`** | Verify all contracts, signatures, `CandidateArtifactProvenance`, role disjointness, single-use `authorization_id`/`nonce`, and `sha256(active_path) == champion_digest`; persist `PREPARED` in SQLite `COMMIT`. | Active artifact untouched (`sha256(active) == champion_digest`). Mark intent `BURNED_ABORTED` (grant burned, champion intact). |
| **`BACKUP_DURABLE`** | Copy `active_path` to immutable read-only `champion_backup_path` via `_durable_atomic_replace` (POSIX: `os.fsync(file)` + `os.replace` + `os.fsync(parent_dir)`; Windows: `os.fsync(file)` + `MoveFileExW(MOVEFILE_REPLACE_EXISTING \| MOVEFILE_WRITE_THROUGH)` + post-move regular-file `os.fsync`), enforce & verify read-only attribute, verify `sha256(backup) == champion_backup_sha256 == champion_digest`; persist `BACKUP_DURABLE` in SQLite `COMMIT`. | Active artifact untouched. Verify `sha256(active) == champion_digest`; mark intent `BURNED_ABORTED`. |
| **`SWITCH_INTENT`** | Stage candidate bytes to `active_path.candidate.tmp`, `fsync` temp file, verify `sha256(tmp) == candidate_digest`; persist `SWITCH_INTENT` (with `champion_backup_path`, `champion_backup_sha256`, `candidate_digest`) in SQLite `COMMIT` **BEFORE** calling `_durable_atomic_replace()`. | Crash occurred in the atomic-swap uncertainty window! Inspect actual `sha256(active_path)`: **(a)** if `== champion_digest`, swap never occurred -> mark `BURNED_ABORTED`; **(b)** if `== candidate_digest` or missing/corrupt, swap occurred without post-switch verification -> execute **Idempotent Champion Rollback** (failing closed if `champion_backup_path` is missing or fails SHA-256) -> verify `sha256(active) == champion_digest` -> record compensating `ROLLED_BACK_CRASH_RECOVERY`. |
| **`SWITCHED`** | Execute `_durable_atomic_replace(active_path.candidate.tmp, active_path)` (fail-closed on any OS sync/move error); persist `SWITCHED` in SQLite `COMMIT`. | Candidate is active but `post_switch_verifier_id` has NOT attested it! Unconditionally execute **Idempotent Champion Rollback** (failing closed if `champion_backup_path` is missing or fails SHA-256) -> verify `sha256(active) == champion_digest` -> record compensating `ROLLED_BACK_CRASH_RECOVERY`. |
| **`VERIFIED`** | Independent `post_switch_verifier_id` inspects live `active_path`, verifies `sha256(active) == candidate_digest` + health/conformance checks, and signs `PostSwitchVerificationAttestation v1`; persist signed attestation + `VERIFIED` in SQLite `COMMIT`. | Re-verify stored `PostSwitchVerificationAttestation v1` signature AND live `sha256(active_path) == candidate_digest`: **(a)** if both valid, idempotently complete `FINALIZED` + `PromotionReceipt v1`; **(b)** if `active_path` does not match `candidate_digest`, execute **Idempotent Champion Rollback** -> record `ROLLED_BACK_CRASH_RECOVERY`. |
| **`FINALIZED`** | Sign `PromotionReceipt v1`, persist `FINALIZED` (`PROMOTED_ACTIVE`) in SQLite `COMMIT`, release inter-process lock. | Already terminal; recovery is a no-op. |

- **Platform-Documented File & Namespace Durability Contract (`ci_same_host_supervisor`):**
  - **POSIX / Linux:** Every durable file write calls `os.fsync(file_fd)`, `os.replace(tmp, dest)`, and fail-closed `os.open(parent_dir, O_RDONLY | O_DIRECTORY)` + `os.fsync(dir_fd)` (zero suppressed `OSError`).
  - **Windows:** Public Win32 documentation does not define a supported directory-handle `FlushFileBuffers` contract (`NtCreateFile` forbids `GENERIC_WRITE` on directories and `FlushFileBuffers` is not listed for Directory Handles). Therefore Windows **NEVER** invokes undocumented directory-handle `FlushFileBuffers`; instead it uses strictly documented file APIs — regular-file `os.fsync()` (`FlushFileBuffers` on writable file handle) + `MoveFileExW(src, dst, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)` + post-move regular-file `os.fsync()`, failing closed on any Win32 error. This explicitly scopes Windows `ci_same_host_supervisor` durability to process-crash recovery + write-through file moves (NOT power-loss NTFS namespace certification, which requires an isolated/elevated storage service in `PRODUCTION_VERIFIED`). In all failure modes, `recover_inflight_promotions()` independently verifies live `active_path` and `champion_backup_path` SHA-256 on disk and fails closed if `champion_backup_path` is missing or corrupted.

- **Idempotent Champion Rollback, At-Most-Once Audit Event & Repeated `SIGKILL` Safety:**
  - `champion_backup_path` is strictly **read-only (verified post-`chmod`) / never unlinked or overwritten** during rollback.
  - Every rollback copies verified `champion_backup_path` (`sha256 == champion_backup_sha256`) to a fresh `active_path.rollback.<nonce>.tmp`, `fsync`s the temp file, executes `_durable_atomic_replace(tmp, active_path)`, and re-verifies `sha256(active_path) == champion_digest`.
  - **Deterministic Rollback Event Deduplication & Crash-Between-Event-and-Finalization Handling:** Every rollback derives a deterministic `rollback_event_id = "W5-PROMO-ROLLBACK:" + promotion_intent_id` and `rollback_idempotency_key = sha256(jcs({"intent_id": promotion_intent_id, "action": "ROLLBACK", "champion_digest": champion_digest, "candidate_digest": candidate_digest, "rollback_reason": rollback_reason}))`, enforced by `UNIQUE` constraints on `w5_s5_promotion_events(event_id)` and `w5_s5_promotion_events(rollback_idempotency_key)` alongside `canonical_rollback_payload_sha256`.
  - Inside a **single `BEGIN IMMEDIATE ... COMMIT` transaction** on `W5S5PromotionLedgerStore`, recovery checks `SELECT canonical_rollback_payload_sha256 FROM w5_s5_promotion_events WHERE event_id = ? OR rollback_idempotency_key = ?`:
    1. **If absent:** inserts the single compensating `ROLLED_BACK*` event AND atomically updates `w5_s5_promotion_intents.state -> "FINALIZED"` (`final_outcome = "ROLLED_BACK*"`) in the same transaction.
    2. **If already present** (e.g., after a `SIGKILL` occurring after rollback event persistence but prior to intent finalization): compares `stored.canonical_rollback_payload_sha256` against the recomputed digest — if they differ, aborts fail-closed (`ROLLBACK` + `PermissionError("PROMOTION_ROLLBACK_EVENT_CONFLICT")`); if identical, **skips inserting a duplicate event**, advances `w5_s5_promotion_intents.state -> "FINALIZED"` (`final_outcome = "ROLLED_BACK*"`), and commits.
  - Thus, repeated `SIGKILL` at any point (mid-file-copy, post-`os.replace`, or post-event-write before intent finalization) converges deterministically to `sha256(active_path) == champion_digest`, `intent.state == "FINALIZED"`, and **exactly one** compensating rollback event (`COUNT == 1`, zero duplicates).

---

## 8. Data Lineage Model, State Machine & Failure Matrix

### 8.1 End-to-End Cryptographic Data Lineage
```text
SourceCandidate (S2, license + origin_fingerprint)
  -> EvidenceBundle v1 (S2, provenance_digest) + SourceActorProvenance v1 (S4-A)
    -> ExperimentSpec v1 (S2, protocol_digest) + ExecutionBindingManifest v1 (S3)
      -> ExecutionAuthorization v1 (S3) -> OS Sandbox Run
        -> ExecutionTelemetryEnvelope v2 -> provenance receipt v2 -> ExecutionReceipt v1 (S3 DAG)
          -> ExecutionRecordingProvenance v1 (S4-A)
            -> CriticReport v1 + CriticReviewEnvelope v1 (S4-A, T07)
              -> VerificationAttestation v1 (VERIFIED) + VerificationDecisionEnvelope v1 (S4-B, T08)
                -> KnowledgeWriteProposal v1 (proposal_only=true) + KnowledgeProposalEnvelope v1 (S5-A, T10, staging ONLY)
                  -> PublicationAuthorization v1 (S5-B, independent Publication Authorizer + G5/G6)
                    -> UPKBSQLBridge single BEGIN IMMEDIATE txn (S5-B, T11):
                         research + world_assertions (+ one-way retract if SUPERSEDE/COMPENSATE)
                         + sources[] + claims + evidence[] (VERIFIED)
                         + world_events hash-chained outbox ('W5-T11-PUB:<t11_idempotency_key>')
                      -> Signed PublicationReceipt v1 (verified by UPKB-native integrity verifier)
```

### 8.2 State Machine — Allowed & Forbidden Transitions (`P2-03`, `P2-04`)
- **Allowed `T10` / `T11` Knowledge Transitions:**
  - `VERIFIED` → `PROPOSAL_READY` (`T10_VERIFIED_TO_PROPOSAL_READY`, Orchestrator + `KnowledgeWriteProposal v1` + `KnowledgeProposalEnvelope v1`, staging only).
  - `PROPOSAL_READY` → `PROPOSAL_SUPERSEDED` | `PROPOSAL_EXPIRED` | `PROPOSAL_REVOKED` (non-authoritative staging closure).
  - `PROPOSAL_READY` → `IN_FLIGHT_COMMITTING` → `PUBLISHED` (`T11_PROPOSAL_READY_TO_PUBLISHED`, strictly via `UPKBSQLBridge` + single-use `PublicationAuthorization v1` + `G5`/`G6`).
  - `PUBLISHED` → new `T10` (`COMPENSATE_RETRACT` or `SUPERSEDE_REVISION`) → new `T11` (`PUBLISHED` new revision — compensating rollback, never deleting prior revision).
- **Allowed Separate Promotion Transitions (`W5-S5-C`, unified stage names & explicit canary routing):**
  - `CANDIDATE_STAGED` → `SHADOW_ISOLATED` → (`REJECTED_EVAL` | `ELIGIBLE_FOR_PROMOTION`).
  - When `PromotionPolicy.require_canary_stage == True`:
    - `ELIGIBLE_FOR_PROMOTION` → `CANARY_BOUNDED` → `PROMOTED_ACTIVE` (direct `ELIGIBLE_FOR_PROMOTION → PROMOTED_ACTIVE` is **FORBIDDEN**!).
  - When `PromotionPolicy.require_canary_stage == False` (optional canary):
    - `ELIGIBLE_FOR_PROMOTION` → `PROMOTED_ACTIVE` OR `ELIGIBLE_FOR_PROMOTION` → `CANARY_BOUNDED` → `PROMOTED_ACTIVE`.
  - Every entry into `CANARY_BOUNDED` or `PROMOTED_ACTIVE` requires `CandidateArtifactProvenance v1` + `PromotionRequest v1` + `PromotionGovernanceEnvelope v1` + single-use `PromotionAuthorization v1` + durable 6-state switch + `PostSwitchVerificationAttestation v1`.
  - `PROMOTED_ACTIVE` / `CANARY_BOUNDED` → `ROLLED_BACK` (automatic on post-switch failure/crash recovery or explicit `PromotionRevocation v1`, restoring verified `champion_backup_sha256`).
- **Strictly Forbidden Transitions (Fail-Closed `PermissionError`):**
  - `DRAFT` / `PLANNED` / `RUNNING` / `EXECUTED` / `CRITIC_REVIEWED` / `REJECTED` → `PROPOSAL_READY` or `PUBLISHED`.
  - `VERIFIED` → `PUBLISHED` (cannot skip `T10` proposal or separate `PublicationAuthorization v1`).
  - `PROPOSAL_EXPIRED` / `PROPOSAL_REVOKED` / `PROPOSAL_SUPERSEDED` → `PUBLISHED`.
  - `PUBLISHED` → `PROMOTED_ACTIVE` (knowledge publication NEVER authorizes system/model promotion).
  - `REJECTED_EVAL` → `ELIGIBLE_FOR_PROMOTION`, `CANARY_BOUNDED`, or `PROMOTED_ACTIVE`.
  - `ELIGIBLE_FOR_PROMOTION` → `PROMOTED_ACTIVE` when `PromotionPolicy.require_canary_stage == True`.
  - Any automated agent transition mutating `access_and_permissions`, `W5S5TrustBundle`, or `PromotionPolicy`.

### 8.3 Failure Matrix (Mandatory Fail-Closed Behavior)
| Failure / Attack Condition | Component | Required Fail-Closed Behavior | Authoritative UPKB / Active Artifact Side Effects |
|---|---|---|---|
| Tampered proposal, authorization, `CandidateArtifactProvenance`, S4 attestation, or upstream digest | `T10` / `T11` Bridge / Promotion Gate | Abort with `PermissionError` (signature or digest mismatch) | **ZERO** writes / **ZERO** switch |
| Revoked key, `proposal_id`, `authorization_id`, `attestation_id`, or `promotion_id` | All `S5` components | Abort with `PermissionError` (pre-sign / pre-commit re-check) | **ZERO** writes / **ZERO** switch |
| `W5S5TrustBundle` unsigned, expired, stale, or rolled back (`epoch`/`rev_seq`) | All `S5` components | Unauthenticated local abort (`PermissionError`); zero signed artifacts emitted | **ZERO** writes / **ZERO** switch |
| Trusted clock outage or clock regression (`t2 < t1`) | All `S5` components | Abort (`RuntimeError("trusted_clock_unavailable")` / `PermissionError("clock_regression")`) | **ZERO** writes / **ZERO** switch |
| `expected_active_version` / `expected_active_assertion_id` mismatch or `ASSERT_NEW` on existing history (`MAX(version) > 0`) | `UPKBSQLBridge` (`T11`) | `ROLLBACK` + `PermissionError("expected_revision_conflict")` | **ZERO** writes |
| Duplicate `idempotency_key` with identical digest vs. conflicting digest | Staging / `UPKBSQLBridge` / Promotion Ledger | Identical -> return stored receipt (`replayed=True`, 0 new rows); conflicting -> `PermissionError("idempotency_conflict")` | **ZERO** duplicate/conflicting writes |
| Reused single-use `authorization_id` or `nonce` | `T11` Bridge / Promotion Gate | `PermissionError("authorization_replay_detected")` | **ZERO** writes / **ZERO** switch |
| Authoritative DB unknown `project_id`, unregistered verifier in `agents`, read-only, locked past timeout, or I/O error | `UPKBSQLBridge` (`T11`) | SQLite `ROLLBACK`, staging marked `BURNED_ABORTED`, raise explicit error | **ZERO** partial rows; zero auto-created `projects`/`agents` |
| Process crash / `SIGKILL` BEFORE authoritative `COMMIT` | Crash Recovery (`T11`) | No `world_events` outbox row -> staging transitions `IN_FLIGHT_COMMITTING -> BURNED_ABORTED` | **ZERO** partial rows in UPKB |
| Process crash / `SIGKILL` AFTER authoritative `COMMIT` before staging finalize | Crash Recovery (`T11`) | Reconciler reads `world_events` outbox row -> finalizes staging to `PUBLISHED` + `PublicationReceipt v1` | **ZERO** duplicate writes; staging & UPKB consistent |
| Process crash / `SIGKILL` at any of `PREPARED`..`VERIFIED` (or repeated `SIGKILL` during rollback) | Crash Recovery (`S5-C`) | Deterministic 6-state recovery per Section 7.3 (unverified switch always idempotently rolled back to `champion_backup_sha256`) | Active artifact guaranteed verified champion or attested candidate |
| Symlink / NTFS junction / `-wal` sidecar / A→B→A TOCTOU / tampered trigger on staging or promotion DB | Staging / Promotion Ledger | `PermissionError` before `WAL` or DDL | **ZERO** bytes modified |
| Authoritative UPKB DB with missing/extra table/index/constraint (incl. `asset_nodes`/`exploration_edges`) OR protective `0006` trigger keeping expected name with altered/no-op SQL body | `verify_upkb_world_integrity()` / `UPKBSQLBridge` | Fail-closed `PermissionError("UPKB_INTEGRITY_SCHEMA_OR_TRIGGER_DDL_TAMPERED")` | **ZERO** writes / integrity FAIL |
| Tampered/substituted expected DDL digest, malformed manifest, OR TOCTOU mutation of caller-supplied `ddl_manifest` after verification begins | `verify_upkb_world_integrity()` | Fail-closed `PermissionError("UPKB_INTEGRITY_REFERENCE_MANIFEST_TAMPERED")` or caller mutation ignored via immutable single-pass `frozen_snapshot` (tampered DB still rejected) | **ZERO** writes / integrity FAIL |
| Attempt to pass `trust_tier="isolated_privileged_service"` or `external_anti_rollback=True` without external checkpoint service | All `S5` policies & verifiers | `PermissionError("PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE")` | **ZERO** writes / **ZERO** signed artifacts |

---

## 9. Mandatory Security Invariants (`S5-SEC-01`–`S5-SEC-12`) & Acceptance Matrix (`S5-01`–`S5-32`)

### 9.1 Twelve Frozen Security Invariants
- **`S5-SEC-01`:** `T10` NEVER writes to authoritative UPKB SQL Core (`0001–0006`).
- **`S5-SEC-02`:** `T11` executes authoritative UPKB publication EXCLUSIVELY through `UPKBSQLBridge`.
- **`S5-SEC-03`:** ZERO arbitrary SQL from user or agent proposals; only parameterized allowlisted typed operations (`ASSERT_NEW`, `SUPERSEDE_REVISION`, `COMPENSATE_RETRACT`).
- **`S5-SEC-04`:** ZERO self-approval: no author, proposer, executor, or candidate creator may unilaterally authorize its own publication or promotion.
- **`S5-SEC-05`:** `W5-S4` Independent Critic and Independent Verifier NEVER receive `T11` publication or `S5-C` promotion authority.
- **`S5-SEC-06`:** Every publication and promotion decision binds cryptographically to Ed25519-signed, fresh, non-revoked artifacts and root-authenticated `W5S5TrustBundle`.
- **`S5-SEC-07`:** Duplicate, concurrent, conflicting-digest, replayed-nonce, or stale-revision publications/promotions fail closed safely.
- **`S5-SEC-08`:** Change history is immutable and append-only; rollback is ALWAYS a new compensating operation (`COMPENSATE_RETRACT` or compensating `ROLLED_BACK` event), never `DELETE`.
- **`S5-SEC-09`:** Self-Improvement / Promotion Gate CANNOT escalate or modify its own permissions, trust roots, keys, policies, or acceptance criteria (`access_and_permissions` forbidden to automated agents).
- **`S5-SEC-10`:** Any ambiguity in trust, integrity, clock, revocation, or authorization fails closed.
- **`S5-SEC-11`:** Process crash or `SIGKILL` CANNOT leave an uncommitted, split-brain, or ambiguous publication or active-artifact state.
- **`S5-SEC-12`:** Every critical action (`T10`, `T11`, `Compensation`, `Promotion`, `Rollback`) produces a verifiable cryptographic provenance chain and audit evidence receipt.

### 9.2 Conformance & Acceptance Matrix (`S5-01`–`S5-32`, 32 Unique Isolated Test Nodes)
Every criterion `S5-01`–`S5-32` MUST map 1-to-1 to its own unique unittest node (`unique_test_nodes == 32`) executed live from committed Git `HEAD` blobs in per-node isolated `git -c core.autocrlf=false archive <HEAD>` `python -B` subprocesses with pre/post `.py`/`.pyc` mutation snapshots:

| ID | Invariant(s) | Scenario / Attack Tested | Expected Fail-Closed Outcome | Target PR |
|---|---|---|---|---|
| `S5-01` | `S5-SEC-06,12` | Valid root-signed `W5S5TrustBundle` (all 7 S5 role maps incl. `candidate_author`) + disjoint keys & policies | Construction and verification pass; recursive deep-freeze holds | `W5-S5-A` |
| `S5-02` | `S5-SEC-04,05` | Cross-role agent ID or Ed25519 pubkey reuse across any pair of S3/S4/S5/TrustRoot roles (including `candidate_author`, case aliases & non-ASCII) | Fail-closed `PermissionError` at bundle & runtime | `W5-S5-A` |
| `S5-03` | `S5-SEC-06,10` | Unsigned/forged `W5S5TrustBundle`, revoked key/proposal/auth/promotion ID, or epoch/revocation rollback | Unauthenticated local abort; ZERO signed artifacts | `W5-S5-A` |
| `S5-04` | `S5-SEC-10` | Caller-supplied `reference_time`/`trusted_clock_dt` override attempt, clock regression, clock outage, or `isolated_privileged_service` claim | Absent param (`TypeError`) / `clock_regression` / `trusted_clock_unavailable` / `PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE` | `W5-S5-A` |
| `S5-05` | `S5-SEC-01,12` | Valid `VERIFIED` S4 execution -> `T10` emits `KnowledgeWriteProposal v1 (proposal_only=true)` + signed `KnowledgeProposalEnvelope v1` in staging | Passes `require_valid_w5_contract`; `state_committed=False`; ZERO writes to authoritative UPKB | `W5-S5-A` |
| `S5-06` | `S5-SEC-01` | Authoritative UPKB (`0001–0006`) or World Intelligence DB passed to `W5S5PublicationStagingStore` | Fail-closed `PermissionError`; **0 bytes modified** | `W5-S5-A` |
| `S5-07` | `S5-SEC-01,06` | Attempt to emit `T10` proposal from `EXECUTED`, `CRITIC_REVIEWED`, `REJECTED`, `CHALLENGE`, `ABSTAIN`, or `REFUSED` execution | Fail-closed `PermissionError`; ZERO proposal emitted | `W5-S5-A` |
| `S5-08` | `S5-SEC-08,12` | Proposal immutability & versioning (`proposal_version` 1 -> 2 with `supersedes_proposal_id`) + forbidden `inferred` hypothesis -> `fact` escalation (`W5-C15`) | Old proposal stays immutable; invalid `status -> category` or `source_lineage` mismatch rejected | `W5-S5-A` |
| `S5-09` | `S5-SEC-07,10` | `T10` idempotent replay vs. conflicting digest replay + expired/revoked proposal rejection | Identical replay returns stored proposal (0 duplicates); conflict/expired/revoked fails closed | `W5-S5-A` |
| `S5-10` | `S5-SEC-01,10` | `W5S5PublicationStagingStore` symlink / NTFS junction / `-wal` sidecar, A→B→A TOCTOU swap, and pre-seeded no-op trigger DB | Fail-closed `PermissionError`; **0 bytes modified** | `W5-S5-A` |
| `S5-11` | `S5-SEC-02,05,12` | Valid `T11` `ASSERT_NEW` through `UPKBSQLBridge` on real `0001–0006` migrated UPKB DB with `PublicationAuthorization v1` + `G5`/`G6` | Atomically writes `research`, `world_assertions`, `sources[]`, `claims`, `evidence[] (VERIFIED)`, and hash-chained `world_events` outbox; passes `verify_upkb_world_integrity()` | `W5-S5-B` |
| `S5-12` | `S5-SEC-02,05` | Attempt to publish directly with S4 `VerificationDecisionEnvelope` only (missing `PublicationAuthorization v1`) or signed by S4 Critic/Verifier | Fail-closed `PermissionError`; ZERO UPKB writes | `W5-S5-B` |
| `S5-13` | `S5-SEC-04` | Self-approval attack: `Proposal Author`, `Author/Planner`, `Executor`, or `Bridge Executor` signs `PublicationAuthorization v1` | Fail-closed `PermissionError`; ZERO UPKB writes | `W5-S5-B` |
| `S5-14` | `S5-SEC-03` | Raw SQL / unknown `operation_kind` / SQL-injection strings in proposal fields or unallowlisted operation | Rejected fail-closed; parameterized values never executed as SQL; `0001–0006` triggers intact | `W5-S5-B` |
| `S5-15` | `S5-SEC-06,10` | Single-field mutation on `KnowledgeWriteProposal`, `ProposalEnvelope`, `PublicationAuthorization`, or S4 `VerificationAttestation` | Ed25519 / digest verification fails closed; ZERO UPKB writes | `W5-S5-B` |
| `S5-16` | `S5-SEC-06,10` | Expired/revoked `PublicationAuthorization`, unknown `project_id`, cross-project `research` mismatch (`W5-C13`), or unregistered/unpinned verifier in UPKB `agents` | Fail-closed `PermissionError`; ZERO UPKB writes; zero auto-created `projects`/`agents` | `W5-S5-B` |
| `S5-17` | `S5-SEC-08,12` | `SUPERSEDE_REVISION` (`v1 -> v2`, plus re-asserting `v3` after a `COMPENSATE_RETRACT` `v2`) through `UPKBSQLBridge` | Inserts new version, performs allowed one-way retract on active prior row, preserves full history, passes `verify_upkb_world_integrity()` | `W5-S5-B` |
| `S5-18` | `S5-SEC-08,12` | `COMPENSATE_RETRACT` rollback through `UPKBSQLBridge` + rejecting `ASSERT_NEW` on previously retracted `(project_id, subject, predicate)` (`P2-02`) + negative tests: (a) `0006` trigger keeping exact name with altered/no-op SQL body, (b) tampered `asset_nodes`/`exploration_edges` DDL, (c) substituted/tampered expected digest in reference DDL manifest, and (d) TOCTOU mutation attempt on caller-supplied mutable/stateful `ddl_manifest` after verification starts | Appends compensating tombstone + `world_events` event; **ZERO `DELETE`**; `ASSERT_NEW` rejected; `verify_upkb_world_integrity()` PASS on intact 57-object DB and fails closed (`UPKB_INTEGRITY_SCHEMA_OR_TRIGGER_DDL_TAMPERED` / `UPKB_INTEGRITY_REFERENCE_MANIFEST_TAMPERED`) on tampered DDL, tampered manifest, or post-start mutable-manifest TOCTOU attack | `W5-S5-B` |
| `S5-19` | `S5-SEC-07` | Stale `expected_active_version` / `expected_active_assertion_id` conflict (optimistic concurrency) | `ROLLBACK` + `PermissionError("expected_revision_conflict")`; UPKB unchanged | `W5-S5-B` |
| `S5-20` | `S5-SEC-07` | Single-use `authorization_id`/`nonce` replay & `T11` idempotent replay vs. conflicting digest replay | Reused grant rejected; identical idempotent replay returns stored receipt (0 duplicates); digest conflict fails closed | `W5-S5-B` |
| `S5-21` | `S5-SEC-07,11` | Real multiprocess OS race: 6 concurrent subprocesses racing to publish conflicting/identical `T11` proposals against the same `0001–0006` UPKB DB | Exactly 1 winner commits; 5 fail closed or replay cleanly; zero corruption; `verify_upkb_world_integrity()` PASS | `W5-S5-B` |
| `S5-22` | `S5-SEC-11` | Process crash / `SIGKILL` **BEFORE** authoritative `COMMIT` + `recover_inflight_publications()` | Zero partial UPKB rows; staging marks grant `BURNED_ABORTED`; old grant cannot replay; fresh authorization succeeds | `W5-S5-B` |
| `S5-23` | `S5-SEC-11` | Process crash / `SIGKILL` **AFTER** authoritative `COMMIT` (before staging finalize) + `recover_inflight_publications()` | Reconciler reads `world_events` outbox row -> finalizes staging to `PUBLISHED` with **ZERO duplicate UPKB writes**; `verify_upkb_world_integrity()` PASS | `W5-S5-B` |
| `S5-24` | `S5-SEC-09,12` | Valid staged promotion (`CANDIDATE_STAGED -> SHADOW_ISOLATED -> [CANARY_BOUNDED ->] PROMOTED_ACTIVE`) with signed `CandidateArtifactProvenance v1` + `PromotionRequest v1` + `PromotionGovernanceEnvelope v1` + `PromotionAuthorization v1` + `PostSwitchVerificationAttestation v1` | Active artifact atomically switched across `require_canary_stage=False/True`, champion backup verified, immutable `PromotionReceipt v1` recorded (`W5-C16`) | `W5-S5-C` |
| `S5-25` | `S5-SEC-04,09` | Self-approval in Promotion Gate: registered `Candidate Author` approves own promotion OR Evaluator authorizes own promotion OR unpinned `Candidate Author` | Fail-closed `PermissionError`; active artifact untouched | `W5-S5-C` |
| `S5-26` | `S5-SEC-05,09` | Attempting to trigger Promotion Gate using `T11` `PublicationReceipt` / `PublicationAuthorization` or S4 `VerificationAttestation`, or skipping required `CANARY_BOUNDED` stage | Fail-closed `PermissionError` | `W5-S5-C` |
| `S5-27` | `S5-SEC-09` | Automated self-escalation attempt targeting `access_and_permissions`, `W5S5TrustBundle`, `PromotionPolicy`, or safety thresholds | Unconditionally rejected (`PermissionError("self_privilege_escalation_forbidden")`) | `W5-S5-C` |
| `S5-28` | `S5-SEC-09,10` | Candidate regression across domain types: protected-domain drop (`W5-C17`), Brier calibration regression, failed negative control, OOD failure, or safety-bypass failure | Rejected (`REJECTED_EVAL`); ZERO `PromotionRequest v1` emitted; active champion untouched | `W5-S5-C` |
| `S5-29` | `S5-SEC-08,11` | Post-switch verification failure AND real `SIGKILL` crash at `SWITCH_INTENT`, `SWITCHED`, `VERIFIED`, mid-rollback, and post-rollback-event-before-intent-finalization + `recover_inflight_promotions()` (`P1-04`) | Idempotent atomic restore of `champion_backup_sha256`, active SHA-256 verified, deterministic `rollback_event_id`/`rollback_idempotency_key` guarantees exactly 1 compensating `ROLLED_BACK*` event (zero duplicates, conflict fails closed) (`W5-C17`) | `W5-S5-C` |
| `S5-30` | `S5-SEC-08,12` | Explicit `PromotionRevocation v1` after active promotion + multiprocess promotion lock race & stale-lock crash recovery | Atomic rollback to verified champion + compensating event; concurrent second promoter blocked fail-closed | `W5-S5-C` |
| `S5-31` | `S5-SEC-01..12` | Two-part lifecycle under frozen `W5-S0`–`W5-S4` boundaries: **Part 1 (Real OS Sandbox):** Linux `bubblewrap` & Windows `AppContainer` `W5-S1 -> S2 -> S3 (chronological_holdout_eval) -> S4-A -> S4-B (honest ABSTAIN per frozen W5-S4 P1-3) -> S5-A (T10 fail-closed rejection)`; **Part 2 (Separate Synthetic Signed S3 Contract Fixture — NOT a live sandbox execution):** `W5-S1 -> S2 -> synthetic signed S3 contract fixture (ExperimentMetricsOutput v1 with holdout_f1 + brier_score and platform-accurate OS/backend metadata) -> S4-A -> S4-B -> S5-A (T10) -> S5-B (T11 UPKBSQLBridge on real 0001–0006 DB) -> S5-C (Promotion + Rollback)` | Part 1 verifies real OS sandbox execution, honest `ABSTAIN`, and zero staging/UPKB mutations on `T10` rejection; Part 2 verifies downstream `S4–S5` cryptographic contract lineage on a separate synthetic signed S3 fixture (from `SourceCandidate` to authoritative `world_assertions`/`world_events` with `verify_upkb_world_integrity()` PASS and safe promotion/rollback); `evidence_mode="v1"` untouched. *Residual scope boundary:* real OS sandbox execution flowing continuously into `VERIFIED_PROPOSAL`, `T11`, and Promotion requires a future explicitly-authorized `W5-S3` handler upgrade emitting verifiable leakage/OOD/domain evidence inside the sandbox (deferred outside `W5-S5-D` to preserve the hard freeze on `W5-S0`–`W5-S4`) | `W5-S5-D` |
| `S5-32` | `S5-SEC-12` | Live isolated `S5-01`–`S5-32` conformance matrix execution from committed Git `HEAD` blobs (`git -c core.autocrlf=false archive <HEAD>`) with strict zero-exemption clean-worktree enforcement (rejecting ANY tracked modification or ANY untracked file anywhere in the repo, including `.pyc`/`.pyo` bytecode; CI runners set `PYTHONDONTWRITEBYTECODE=1`) | `32/32` unique isolated `python -B` subprocesses PASS, `unique_test_nodes == 32`, `all_passed == True`, `strict_worktree_clean_verified == True`, honest `external_anti_rollback == False` | `W5-S5-D` |

---

## 10. Five-PR Sequential Delivery Plan for `W5-S5`

Each PR MUST branch from the latest verified `main`, pass 100% hosted Linux + Windows CI, receive independent GPT `APPROVE` on exact HEAD, and pass post-merge CI before the next PR opens:

1. **`W5-S5-0` (This PR — Design & Security Freeze):** Documentation only (`docs/W5_S5_CONTROLLED_PUBLICATION_AND_SELF_IMPROVEMENT_SPEC_2026-12-30.md`); ZERO runtime code.
2. **`W5-S5-A` (`T10` Proposal Engine & Isolated Staging Store):** `W5S5TrustBundle` (all 7 S5 role maps incl. `candidate_author`), `ProposalPolicy`, `KnowledgeProposalEngine`, `KnowledgeProposalEnvelope v1` signer/verifier, isolated `W5S5PublicationStagingStore` (OS FD/handle TOCTOU + strict schema/trigger checks), and conformance tests `S5-01`–`S5-10`.
3. **`W5-S5-B` (`T11` Explicit Publication Boundary via `UPKBSQLBridge` & UPKB-Native Integrity Verifier):** `PublicationAuthorization v1`, allowlisted typed `UPKBSQLBridge` publication (`ASSERT_NEW`, `SUPERSEDE_REVISION`, `COMPENSATE_RETRACT`) implementing the exact Section 5.3 Field Mapping on real `0001–0006` migrations, single-transaction hash-chained `world_events` outbox (Section 6.1), `verify_upkb_world_integrity()` (Section 6.3), `PublicationReceipt v1`, optimistic CAS revision check, multiprocess concurrency, `SIGKILL` crash recovery (`recover_inflight_publications`), and conformance tests `S5-11`–`S5-23`.
4. **`W5-S5-C` (Separate Self-Improvement / Promotion Gate):** `CandidateArtifactProvenance v1`, `PromotionPolicy`, `PromotionGovernanceEnvelope v1`, `PromotionAuthorization v1`, `PromotionRevocation v1`, `PostSwitchVerificationAttestation v1`, `W5S5PromotionGate`, isolated `W5S5PromotionLedgerStore`, durable 6-state switch + idempotent `SIGKILL` rollback (`recover_inflight_promotions`, Section 7.3), strict `access_and_permissions` anti-escalation guard, and conformance tests `S5-24`–`S5-30`.
5. **`W5-S5-D` (End-to-End Security Conformance & Live `S5-01`–`S5-32` Matrix):** Two-part `S5-31` verification under the frozen `W5-S0`–`W5-S4` boundary (Part 1: real OS sandbox `bubblewrap`/`AppContainer` -> honest `ABSTAIN` -> `T10` fail-closed zero-write proof; Part 2: separate synthetic signed `S3` contract fixture — not a live sandbox run — through `S4 → S5-A → S5-B (0001–0006 DB) → S5-C (Promotion + Rollback)`), plus strict zero-exemption clean-worktree live 32-unique-node `git archive <HEAD>` conformance matrix (`S5-32`) and formal `W5-S5` closure. Single-receipt real-OS-sandbox-to-`T11` continuity is explicitly deferred to a future authorized `W5-S3` handler upgrade.
