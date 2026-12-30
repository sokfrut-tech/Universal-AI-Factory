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
1. Threat Model, trust boundaries, and honest CI vs. production trust tiers.
2. Multi-role Trust & Identity Model (`W5S5TrustBundle`, canonical ASCII IDs, pairwise disjointness, trusted clock).
3. **`T10` Contract** — Controlled Knowledge Write Proposals (non-authoritative staging only).
4. **`T11` Contract** — Explicit Publication Boundary exclusively via `UPKBSQLBridge` (typed allowlisted operations only).
5. **Transaction Model** — Single-transaction authoritative commit + built-in transactional outbox on frozen `0001–0006` tables, optimistic concurrency (`expected_active_version`), idempotency, and crash/`SIGKILL` recovery.
6. **Separate Self-Improvement / Promotion Gate Contract** — Independent governance over models, agents, prompts/policies, code/config, memory pipelines, and strict prohibition on self-escalation of permissions.
7. **Data Lineage Model**, **State Machine** (allowed & forbidden transitions), **Failure Matrix**, **12 Security Invariants (`S5-SEC-01`–`S5-SEC-12`)**, **32-criterion Acceptance Matrix (`S5-01`–`S5-32`)**, and the **5-PR Sequential Delivery Plan (`W5-S5-0` → `A` → `B` → `C` → `D`)**.

**Explicitly excluded from `W5-S5-0`:**
- **ZERO** runtime code (`scientific_center/`, `factory_runner/`, `tests/`, `.github/workflows/` untouched).

**Frozen Components Preserved Across the Entire `W5-S5` Phase (ZERO Modifications Without Separate Approved RFC):**
- Frozen `UPKB/SCHEMA/w5/*.schema.json` (specifically `knowledge_write_proposal.schema.json` and `promotion_request.schema.json` remain untouched with `additionalProperties: false`).
- Frozen `UPKB/SCHEMA/w5/state_transitions.json` and `UPKB/tools/validate_w5_contracts.py`.
- Frozen `W5-S1`, `W5-S2`, `W5-S3` Receipt DAG, and `W5-S4` Critic/Verification Gate contracts and runtime modules.
- Authoritative **UPKB SQL Core migrations `0001–0006`** (`projects`, `research`, `sources`, `claims`, `evidence`, `decisions`, `world_assertions`, `world_events`, `agents`, `experiments`, `artifacts`, `entity_links`, `checkpoints`, and all protective triggers) remain **unchanged** — `W5-S5` requires **ZERO** new authoritative UPKB SQL migrations.
- `PipelineConfig.evidence_mode = "v1"` remains the untouched offline default.

---

## 2. Threat Model & Trust-Tier Disclosure

### 2.1 Adversary Classes & Compromised Components
| Threat ID | Adversary / Failure Scenario | Targeted Asset / Boundary | Required Mitigation |
|---|---|---|---|
| **TH-S5-01** | Direct authoritative UPKB write bypassing `UPKBSQLBridge` (from Planner, Executor, Critic, Verifier, Proposal Engine, or Self-Improvement module) | Authoritative UPKB SQL Core (`0001–0006`) | Single writer architecture (`S5-SEC-01`, `S5-SEC-02`): `T10` writes only to isolated `W5S5PublicationStagingStore` (which rejects any UPKB/World Intelligence DB with 0 bytes modified); only `UPKBSQLBridge` holds authoritative publish logic. |
| **TH-S5-02** | Self-approval / role collusion (Author, Executor, Critic, Verifier, Proposal Author, or Bridge Executor authorizes its own publication; or Candidate Author approves its own promotion) | Publication & Promotion authorization gates | Strict pairwise ASCII ID + Ed25519 key disjointness across all roles (`S5-SEC-04`, `S5-SEC-05`); `W5-S4` Critic & Verifier keys have zero `PublicationAuthorizer` or `PromotionAuthorizer` authority. |
| **TH-S5-03** | Arbitrary SQL injection, schema bypass, or trigger circumvention inside proposal payload | UPKB SQL Core integrity & triggers | Closed allowlist of 3 typed operations (`ASSERT_NEW`, `SUPERSEDE_REVISION`, `COMPENSATE_RETRACT`), strictly parameterized SQL, zero SQL strings accepted from proposals (`S5-SEC-03`), strict trigger enforcement. |
| **TH-S5-04** | Replay, expired/revoked key or grant, or trust-bundle rollback (`epoch`/`revocation_seq` downgrade) | Publication & Promotion replay / revocation safety | Single-use `authorization_id` + `nonce`, monotonic `W5S5TrustBundle` watermarks, atomic pre-commit freshness & revocation re-check, deterministic `idempotency_key` (`S5-SEC-06`, `S5-SEC-07`). |
| **TH-S5-05** | Concurrent publication race / lost update / stale `expected_active_version` | Active knowledge revision in `world_assertions` | `BEGIN IMMEDIATE` serialization + transactional `expected_active_version` / `expected_active_assertion_id` CAS check + `idempotency_key` uniqueness (`S5-SEC-07`). |
| **TH-S5-06** | Process crash or `SIGKILL` mid-publication or mid-promotion leaving split-brain state (data written without audit event, or event without data, or partial weight switch) | Authoritative UPKB + staging/promotion ledgers + active model artifact | Single SQLite transaction writing data + `world_events` outbox event atomically (`S5-SEC-11`); deterministic crash-recovery reconciler; atomic file swap + verified champion backup + inter-process lock for promotion. |
| **TH-S5-07** | Epistemic corruption (hypothesis promoted to `fact`, unverified evidence labeled `VERIFIED`, or history erased via `DELETE` instead of compensating revision) | Epistemic soundness & audit lineage | Frozen `target_status -> target_category` enforcement (`knowledge_write_proposal.schema.json`), mandatory verified S4 `VerificationAttestation v1 (verdict="VERIFIED")`, append-only history & compensating retraction only (`S5-SEC-08`). |
| **TH-S5-08** | Self-improvement privilege escalation (agent modifies its own `PromotionPolicy`, `W5S5TrustBundle`, trust roots, tool allowlist, safety checks, or promotes a regressing/unsafe candidate) | Factory governance, safety, and model quality | Separate `W5-S5-C` Promotion Gate with immutable externally pinned policy & trust root; `access_and_permissions` strictly off-limits to automated agents (`S5-SEC-09`); mandatory holdout, negative control, OOD, safety, and Brier non-regression checks. |
| **TH-S5-09** | Symlink / NTFS junction / `-wal` / `-shm` sidecar redirection, A→B→A TOCTOU DB swap, or pre-seeded DB with no-op triggers | Isolated staging & promotion SQLite ledgers | Inherit full `W5-S4-B` OS-level protection: parent/DB/sidecar reparse-point rejection, Linux `/proc/self/fd` opened-FD inode proof, Windows non-`FILE_SHARE_DELETE` handle lock, and strict versioned DDL + trigger verification before WAL/DDL. |

### 2.2 Explicit Trust-Tier Disclosure (`ci_same_host_supervisor` vs. `isolated_privileged_service`)
| Security Property | `trust_tier="ci_same_host_supervisor"` (Local / CI Conformance) | `trust_tier="isolated_privileged_service"` (Production Grade) |
|---|---|---|
| Cryptographic JCS, Ed25519 signatures, digest lineage & role/key disjointness | **Proven** | **Proven** |
| Single-transaction UPKB atomicity, outbox, CAS revision check, crash recovery | **Proven** | **Proven** |
| Staging/Promotion ledger OS FD/handle TOCTOU & strict schema/trigger guards | **Proven** | **Proven** |
| Separate OS/service privilege boundary (so compromised caller cannot open UPKB file directly via host FS) | **NOT proven** (shared runner OS user — residual risk disclosed) | **Required** (UPKB file owned exclusively by isolated Bridge service user; callers hold zero FS write permissions to authoritative UPKB) |
| External monotonic anti-rollback checkpoint / HSM constant-time signing | **NOT proven** (`external_anti_rollback=False`) | **Required** (`external_anti_rollback=True`; `isolated_privileged_service` / `external_anti_rollback=True` **FAIL CLOSED** with `PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE` until integrated) |

---

## 3. Trust, Identity & Root-Authenticated `W5S5TrustBundle` Model

### 3.1 Canonical Agent Identity & Disjoint Role Matrix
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
| **Promotion Candidate Author** (`candidate_author_id`) | `S5-C` | Produces candidate model/agent/policy/code artifact | Cannot act as `Promotion Evaluator`, `Promotion Authorizer`, or `Post-Switch Verifier` (`S5-SEC-04`, `S5-SEC-09`). |
| **Independent Promotion Evaluator** (`promotion_evaluator_id`) | `S5-C` | Runs isolated holdout/negative-control/OOD/safety/calibration benchmarks & signs evaluation attestation | Disjoint from Candidate Author & Promotion Authorizer; cannot edit `PromotionPolicy` or trust roots. |
| **Promotion Authorizer** (`promotion_authorizer_id`) | `S5-C` | Issues single-use `PromotionAuthorization v1` (and `PromotionRevocation v1`) | Disjoint from Candidate Author, Promotion Evaluator, Post-Switch Verifier, and all `T10`/`T11` publication roles. |
| **Post-Switch Verifier** (`post_switch_verifier_id`) | `S5-C` | Independently verifies newly switched active artifact before promotion finalization; triggers automatic rollback on failure | Disjoint from Candidate Author & Promotion Authorizer. |

### 3.2 Root-Authenticated `W5S5TrustBundle` & Exclusive Trusted Clock
- **Composition:** `W5S5TrustBundle` composes frozen `W5S4TrustBundle` (zero edits to `w5_independent_critic.py`) and adds pinned non-empty key maps for `proposal_author`, `publication_authorizer`, `bridge_executor`, `promotion_evaluator`, `promotion_authorizer`, and `post_switch_verifier`, plus revocation sets (`revoked_s5_key_ids`, `revoked_s5_pubkeys`, `revoked_proposal_ids`, `revoked_publication_auth_ids`, `revoked_promotion_ids`).
- **Recursive Deep Freeze & Root Signature:** Recursively deep-frozen (`MappingProxyType`/`tuple`/`frozenset`, `__slots__`); enforces cross-role agent-ID & pubkey disjointness across ALL roles (including Trust Root and all `S3`/`S4`/`S5` roles) plus intra-role pubkey uniqueness; authenticated by root Ed25519 signature under domain tag `factory.w5.s5-trust-bundle.v1`.
- **RFC 8785 JCS + Domain Separation Tags:**
  - `factory.w5.s5-trust-bundle.v1`
  - `factory.w5.knowledge-proposal-envelope.v1`
  - `factory.w5.publication-authorization.v1`
  - `factory.w5.publication-receipt.v1`
  - `factory.w5.promotion-governance-envelope.v1`
  - `factory.w5.promotion-authorization.v1`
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
    - `expected_active_version`: `int >= 0` (`0` for `ASSERT_NEW`; `>= 1` for `SUPERSEDE_REVISION` and `COMPENSATE_RETRACT`, where `assertion_candidate.version == expected_active_version + 1`);
    - `expected_active_assertion_id`: `null` iff `operation_kind == "ASSERT_NEW"`, required non-empty existing `assertion_id` iff `SUPERSEDE_REVISION` or `COMPENSATE_RETRACT` (matching `assertion_candidate.supersedes_assertion_id`);
    - `reason` (non-empty rationale), `risk_tier` (`"low"` | `"medium"` | `"high"`), `impact_scope` (closed typed object: `project_id`, `layer`, `subject`, `predicate`, `affects_downstream_rules: bool`), `required_approval_policy_digest` (64-hex).
  - Full Verified Upstream Lineage Bindings (`S1`–`S4`):
    - `project_id`, `research_task_id`, `research_task_digest`, `hypothesis_id`, `hypothesis_set_digest`, `evidence_bundle_digest`, `evidence_bundle_provenance_digest`, `execution_id`, `execution_receipt_digest`, `provenance_receipt_sha256`, `critic_report_id`, `critic_report_jcs_sha256`, `critic_review_envelope_digest`, `attestation_id`, `attestation_jcs_sha256`, `verification_decision_envelope_digest`, `evidence_digest` (matching `VerificationAttestation.evidence_digest` identically!).
  - Lifecycle, Validity & Idempotency:
    - `created_at` (matching `proposal.created_at`), `expires_at` (`> created_at`), `max_age_seconds` (`> 0`, finite), `idempotency_key = sha256(f"{research_task_id}|PROPOSAL_READY|{proposal_canonical_sha256}")` (exact match to frozen `state_transitions.json` `T10`);
    - `proposal_author_id`, `proposal_author_key_id`, `trust_bundle_version`, `trust_bundle_epoch`, `revocation_snapshot_seq`, `trust_tier`, `external_anti_rollback`;
    - `proposed_transition: "T10_VERIFIED_TO_PROPOSAL_READY"`, `state_committed: false`, `authoritative_upkb_written: false`, `signature_algorithm: "Ed25519"`, `signature`.

### 4.2 `T10` Proposal Engine Preconditions & Non-Authoritative Staging (`W5S5PublicationStagingStore`)
Before signing a `T10` proposal, `KnowledgeProposalEngine` MUST independently verify:
1. `W5S5TrustBundle` root sig, monotonic watermarks, freshness, and non-revoked `proposal_author` key.
2. Verified `W5-S4` `VerificationDecisionEnvelope v1` (`decision_kind == "VERIFIED_PROPOSAL"`, `verdict == "VERIFIED"`) + `VerificationAttestation v1 (verdict="VERIFIED")` + `CriticReviewEnvelope v1 (recommendation="APPROVE_FOR_VERIFICATION")` + `W5-S3` provenance linkage (via `VerificationDecisionVerifier` — rejecting any `REJECTED`/`CHALLENGE`/`ABSTAIN`/`REFUSED` execution!).
3. Strict epistemic guard (`W5-C15`): an experimental confirmation of a hypothesis CANNOT elevate an `inferred` hypothesis to `fact` unless the verified `ExperimentMetricsOutput` and `CriticReport` explicitly establish observed/derived empirical grounds permitted by `ProposalPolicy`; `target_status -> target_category` MUST match `knowledge_write_proposal.schema.json`.
4. Project scope isolation (`W5-C13`): `project_id` MUST match `ResearchTask`, `HypothesisSet`, `EvidenceBundle`, `ExecutionReceipt`, `CriticReport`, and `VerificationAttestation`.
5. **Isolated Staging Storage (`W5S5PublicationStagingStore`):** Persists immutable `w5_s5_proposals`, `w5_s5_publication_reservations`, `w5_s5_publication_receipts`, `w5_s5_idempotency_keys`, `w5_s5_trust_watermarks`, and `w5_s5_ledger_meta`. Inherits **100% of `W5S4ReviewLedgerStore` OS-level security** (rejects authoritative UPKB/World Intelligence DBs with 0 bytes modified, rejects symlinks/junctions/`-wal`/`-shm`, Linux `/proc/self/fd` opened-FD inode check, Windows non-`FILE_SHARE_DELETE` handle lock, strict versioned table & trigger DDL verification before WAL/DDL).
6. **Immutability & Idempotency:** Identical `(idempotency_key, canonical_digest)` replay returns the stored proposal (`replayed=True`, 0 duplicate rows); same `idempotency_key` with different digest fails closed (`PermissionError`). Expired, revoked, incomplete, or superseded proposals cannot advance to `T11`.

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

### 5.2 Typed Allowlisted Operations Only (`S5-SEC-03`, `S5-SEC-08`)
`UPKBSQLBridge` accepts **ZERO** SQL strings from any proposal or authorization. It executes ONLY three strictly parameterized allowlisted operations against authoritative UPKB SQL Core (`0001–0006`):

| `operation_kind` | Preconditions Inside `BEGIN IMMEDIATE` on Authoritative UPKB | Exact Parameterized SQL Actions |
|---|---|---|
| **`ASSERT_NEW`** | `expected_active_version == 0`; `expected_active_assertion_id is None`; zero non-retracted rows in `world_assertions` for `(project_id, subject, predicate)` (or unique new assertion subject/predicate per policy); `target_status != "retracted"`. | Insert new `world_assertions` (`version=1`), versioned `sources` (`SRC:<sha256>`), `claims`, `evidence` (`verification_status='VERIFIED'`, bound to pre-registered pinned S4 `verifier_agent_id`), and hash-chained outbox row in `world_events`. |
| **`SUPERSEDE_REVISION`** | `expected_active_version >= 1`; `expected_active_assertion_id` exists in `world_assertions` with same `(project_id, subject, predicate)`, `status != 'retracted'`, `superseded_by IS NULL`, and `version == expected_active_version`; `candidate.version == expected_active_version + 1`; `target_status != "retracted"`. | Insert new `world_assertions` (`version = expected_active_version + 1`), execute allowed one-way retraction `UPDATE world_assertions SET status='retracted', knowledge_category='retracted', superseded_by=? WHERE assertion_id=?` (honoring `0006` trigger `world_assertions_only_retract_update`!), insert `sources`, `claims`, `evidence`, and hash-chained outbox row in `world_events`. |
| **`COMPENSATE_RETRACT`** | `expected_active_version >= 1`; `expected_active_assertion_id` exists, active, `version == expected_active_version`; `target_status == "retracted"` & `target_category == "retracted"`. | Insert compensating tombstone revision in `world_assertions` (`status='retracted'`, `knowledge_category='retracted'`, `version = expected_active_version + 1`), one-way retract previous revision pointing `superseded_by` to the compensating revision (**ZERO `DELETE`**!), and append hash-chained compensating outbox event in `world_events`. |

### 5.3 Mandatory Bridge Re-Verification Checklist Before Authoritative Write
Inside `UPKBSQLBridge.publish_authorized_proposal(...)`, before touching the authoritative UPKB DB, Bridge MUST re-verify ALL of:
1. Trusted Bridge clock (`self._clock()` only, monotonic, no caller override) + `W5S5TrustBundle` root sig, watermarks, freshness, and non-revoked keys/IDs (`proposal_id`, `authorization_id`, `attestation_id`, `critic_report_id`).
2. `KnowledgeWriteProposal v1` schema (`require_valid_w5_contract`, `proposal_only == True`) + `KnowledgeProposalEnvelope v1` Ed25519 signature, freshness (`now <= expires_at`), and lineage bindings.
3. `PublicationAuthorization v1` Ed25519 signature, freshness (`now <= expires_at`), `bridge_executor_id == self.bridge_executor_id`, `g5`/`g6` proofs, and 1-to-1 digest match with proposal & S4 attestation.
4. Full S4 `VerificationAttestation v1` (`verdict == "VERIFIED"`, `external_pin_verified == True`, `key_revoked == False`) + `CriticReviewEnvelope v1` (`APPROVE_FOR_VERIFICATION`) re-verification, plus pre-registered `agents` check in authoritative UPKB (`agent_kind='verifier'`, `trust_level='verified'`, external pin match — **no auto-creation of agents**!).
5. Full pairwise role & key disjointness across ALL participating identities (`S5-SEC-04`, `S5-SEC-05`).
6. Causal timestamp ordering: `execution.finished_at <= critic.reviewed_at <= attestation.verified_at <= proposal.created_at <= pub_auth.issued_at <= bridge_now` (within bounded `max_cross_domain_clock_skew_s <= 5.0s`).

### 5.4 Signed Output: `PublicationReceipt v1` (`factory.w5.publication-receipt@1`)
Emitted and Ed25519-signed by `bridge_executor_id` ONLY after authoritative SQLite `COMMIT` succeeds (or after idempotent/crash-recovery confirmation of an already-committed `world_events` outbox row):
- `receipt_id`, `project_id`, `research_task_id`, `proposal_id`, `authorization_id`, `idempotency_key` (`sha256(task_id|PUBLISHED|proposal_id)` per `state_transitions.json`), `operation_kind`, `published_assertion_id`, `published_version`, `superseded_assertion_id`, `upkb_claim_id`, `upkb_evidence_id`, `upkb_world_event_id`, `upkb_world_event_hash`, `proposal_author_id`, `critic_id`, `verifier_agent_id`, `publication_authorizer_id`, `bridge_executor_id`, `published_at`, `signature_algorithm: "Ed25519"`, `signature`.

---

## 6. Transaction Model, Transactional Outbox, Concurrency & Crash/`SIGKILL` Recovery

`W5-S5` guarantees **zero split-brain between authoritative knowledge data and publication audit events** without altering UPKB SQL Core migrations `0001–0006`:

1. **Built-In Authoritative Transactional Outbox (`world_events` in `0006`):**
   - Every `T11` publication writes its knowledge mutation (`world_assertions` + `sources` + `claims` + `evidence`) **AND** its deterministic, hash-chained publication outbox event (`world_events.event_id = "W5-T11-PUB:" + idempotency_key`, `event_type = "w5_t11_knowledge_published"`, `payload_json` containing `proposal_id`, `proposal_jcs_sha256`, `authorization_id`, `authorization_digest`, `published_assertion_id`, `published_version`, `superseded_assertion_id`, `canonical_publish_digest`, `bridge_executor_id`, `publication_authorizer_id`) **inside the exact same SQLite `BEGIN IMMEDIATE ... COMMIT` transaction** with `PRAGMA foreign_keys = ON; PRAGMA synchronous = FULL;`.
   - Because SQLite commits or rolls back the entire transaction atomically, it is **impossible** for authoritative data to be published without its outbox event, or for an outbox event to exist without the authoritative data (`S5-SEC-11`).
2. **Three-Phase Crash-Safe Protocol Between `W5S5PublicationStagingStore` and Authoritative UPKB:**
   - **Phase 1 (Staging Reserve — `BEGIN IMMEDIATE` on staging):** Atomically verifies `proposal_id` is in `PROPOSAL_READY`, reserves `(authorization_id, nonce, idempotency_key)` with status `IN_FLIGHT_COMMITTING` and records the exact `canonical_publish_digest`. Any concurrent worker racing on the same `authorization_id`, `nonce`, or `proposal_id` fails closed immediately (`PermissionError`).
   - **Phase 2 (Authoritative Atomic Commit — `BEGIN IMMEDIATE` on authoritative UPKB):**
     - First queries `SELECT payload_json, event_hash FROM world_events WHERE event_id = 'W5-T11-PUB:' || idempotency_key`.
       - If found with **identical** `canonical_publish_digest`: skips write (idempotent replay, zero duplicate rows).
       - If found with **different** `canonical_publish_digest`: `ROLLBACK` + fail-closed `PermissionError("publication_idempotency_conflict")`.
     - Verifies `expected_active_version` & `expected_active_assertion_id` in `world_assertions` (optimistic CAS guard against concurrent conflicting publications — mismatch -> `ROLLBACK` + `PermissionError("expected_revision_conflict")`).
     - Executes the allowlisted typed SQL writes + appends the hash-chained `world_events` outbox row + `COMMIT`.
   - **Phase 3 (Staging Finalize — `BEGIN IMMEDIATE` on staging):** Transitions reservation `IN_FLIGHT_COMMITTING -> PUBLISHED`, stores signed `PublicationReceipt v1`, and commits.
3. **Deterministic Crash / `SIGKILL` Recovery (`recover_inflight_publications()`):**
   - Inspects every staging row stuck in `IN_FLIGHT_COMMITTING`:
     - Queries authoritative UPKB `world_events` for `event_id = "W5-T11-PUB:" + idempotency_key`:
       - **Case A (Committed before crash — row EXISTS in `world_events`):** Verifies `canonical_publish_digest` matches, reconstructs/emits verified `PublicationReceipt v1`, and advances staging `IN_FLIGHT_COMMITTING -> PUBLISHED` with **zero duplicate writes** to UPKB!
       - **Case B (Crashed before commit — row ABSENT in `world_events`):** Transitions staging reservation `IN_FLIGHT_COMMITTING -> BURNED_ABORTED` (burning the single-use `authorization_id` and `nonce` so a crashed grant can never be silently replayed; retrying requires a fresh `PublicationAuthorization v1`).
   - Protects both DBs against symlink/junction/TOCTOU/schema tampering and verifies `WorldKnowledgeStore.verify_integrity()` remains `True` after every commit and recovery.

---

## 7. Separate Self-Improvement / Promotion Gate Contract (`W5-S5-C`)

Self-improvement and system promotion are governed by a **strictly isolated governance boundary** (`W5S5PromotionGate` + `W5S5PromotionLedgerStore`), with separate keys, policies, and audit trails from `T10`/`T11` (`W5-C16`, `W5-C17`, `S5-SEC-09`).

### 7.1 Six Governed Target Domains & Non-Escalation Rule
| Target Area (`change_domain`) | Allowed via Promotion Gate? | Mandatory Verification Requirements |
|---|---|---|
| `models` | Yes (staged) | Frozen `PromotionRequest v1` + holdout/negative-control/OOD/safety/Brier non-regression + zero protected-domain drop + champion backup + post-switch verification |
| `agents` | Yes (staged) | Behavioral conformance, tool-boundary compliance, permission non-expansion audit, isolated sandbox evaluation |
| `prompts_and_policies` | Yes (staged, **excluding** security/governance policies) | Versioned immutable diff, prompt-injection & guardrail bypass suite, regression benchmark; **cannot weaken safety/verification gates** |
| `code_and_config` | Yes (staged) | Git provenance (`40-hex` commit SHA), reproducible build/test digest, isolated conformance suite |
| `memory_and_knowledge_pipelines` | Yes (staged) | Contamination/poisoning resistance tests, lineage integrity, zero unauthorized UPKB write path |
| `access_and_permissions` | **STRICTLY FORBIDDEN FOR AUTOMATED AGENTS (`S5-SEC-09`)** | Trust roots, `W5S5TrustBundle` keys, `PromotionPolicy` ceilings, tool allowlist security boundaries, and role-disjointness rules **CANNOT** be modified by any Self-Improvement / Promotion Gate operation (external out-of-band human/root governance only; any attempt fails closed with `PermissionError("self_privilege_escalation_forbidden")`). |

### 7.2 Frozen `PromotionRequest v1` + `PromotionGovernanceEnvelope v1` + `PromotionAuthorization v1`
- **Frozen `PromotionRequest v1` (`UPKB/SCHEMA/w5/promotion_request.schema.json`, untouched):**
  Must pass `require_valid_w5_contract(...)`. Enforces `candidate_digest`, `champion_digest`, `evaluation_manifest` (`manifest_sha256`, `dataset_fingerprint`, `seed`, `candidate_brier`, `champion_brier`), `domain_metrics` (with `protected: bool`), `independent_approval` (`approved: true`, `approver_agent_id`, `attestation_id`, `approved_at`), and `rollback_plan` (`champion_backup_sha256`, `post_switch_verifier_id`, `auto_rollback_on_failure: true`). Rejected evaluations MUST **NEVER** emit a `PromotionRequest v1`.
- **Mandatory Companion `PromotionGovernanceEnvelope v1` (`factory.w5.promotion-governance-envelope@1`):**
  Binds `promotion_id`, `promotion_request_jcs_sha256`, `change_domain` (rejecting `"access_and_permissions"` fail-closed!), `candidate_author_id`, `promotion_evaluator_id`, `promotion_policy_digest`, `baseline_eval_digest`, `control_eval_digest`, `holdout_eval_digest`, `negative_control_passed: true`, `ood_check_passed: true`, `safety_bypass_tests_passed: true`, `isolated_trial_receipt_digest`, `target_stage` (`"SHADOW_ISOLATED"` | `"CANARY_BOUNDED"` | `"PRODUCTION_ACTIVE"`), `state_committed: false`, signed by `promotion_evaluator_id`.
- **Mandatory Single-Use `PromotionAuthorization v1` (`factory.w5.promotion-authorization@1`):**
  Signed by independent `promotion_authorizer_id` (disjoint from Candidate Author, Evaluator, and Post-Switch Verifier), binding `authorization_id`, `nonce`, `promotion_id`, `candidate_digest`, `champion_digest`, `target_stage`, `expires_at`, and `promotion_policy_digest`.
- **Mandatory Staged Lifecycle & Automatic Verified Rollback:**
  1. `CANDIDATE_STAGED` → `SHADOW_ISOLATED_EVAL` (candidate executes with zero production data/write credentials).
  2. `SHADOW_ISOLATED_EVAL` → `CANARY_BOUNDED` (optional bounded stage) → `PROMOTED_ACTIVE` (requires valid `PromotionAuthorization v1`, verified `champion_backup_sha256` written & fsynced BEFORE switch, inter-process atomic lock with owner-token/PID crash recovery, atomic swap, AND independent `post_switch_verifier_id` PASS).
  3. **Automatic Rollback & Revocation (`ROLLED_BACK` / `REVOKED`):** If `post_switch_verifier_id` fails, throws, or crashes — or if a signed `PromotionRevocation v1` is issued — the manager atomically restores the verified `champion_backup_sha256` artifact, verifies active SHA-256 equals `champion_digest`, and appends an immutable compensating rollback event to `W5S5PromotionLedgerStore` (never deleting prior promotion history, `S5-SEC-08`).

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
                         world_assertions (+ one-way retract if SUPERSEDE/COMPENSATE)
                         + sources + claims + evidence (VERIFIED)
                         + world_events outbox ('W5-T11-PUB:<idempotency_key>')
                      -> Signed PublicationReceipt v1 (immutable audit trail)
```

### 8.2 State Machine — Allowed & Forbidden Transitions
- **Allowed `T10` / `T11` Knowledge Transitions:**
  - `VERIFIED` → `PROPOSAL_READY` (`T10_VERIFIED_TO_PROPOSAL_READY`, Orchestrator + `KnowledgeWriteProposal v1` + `KnowledgeProposalEnvelope v1`, staging only).
  - `PROPOSAL_READY` → `PROPOSAL_SUPERSEDED` | `PROPOSAL_EXPIRED` | `PROPOSAL_REVOKED` (non-authoritative staging closure).
  - `PROPOSAL_READY` → `IN_FLIGHT_COMMITTING` → `PUBLISHED` (`T11_PROPOSAL_READY_TO_PUBLISHED`, strictly via `UPKBSQLBridge` + single-use `PublicationAuthorization v1` + `G5`/`G6`).
  - `PUBLISHED` → new `T10` (`COMPENSATE_RETRACT` or `SUPERSEDE_REVISION`) → new `T11` (`PUBLISHED` new revision — compensating rollback, never deleting prior revision).
- **Allowed Separate Promotion Transitions (`W5-S5-C`):**
  - `CANDIDATE_STAGED` → `SHADOW_ISOLATED_EVAL` → (`REJECTED_EVAL` | `ELIGIBLE_FOR_PROMOTION`).
  - `ELIGIBLE_FOR_PROMOTION` → `CANARY_BOUNDED` → `PROMOTED_ACTIVE` (only with `PromotionRequest v1` + `PromotionGovernanceEnvelope v1` + `PromotionAuthorization v1` + `post_switch_verifier_id` PASS).
  - `PROMOTED_ACTIVE` → `ROLLED_BACK` (automatic on post-switch failure or explicit `PromotionRevocation v1`, restoring verified `champion_backup_sha256`).
- **Strictly Forbidden Transitions (Fail-Closed `PermissionError`):**
  - `DRAFT` / `PLANNED` / `RUNNING` / `EXECUTED` / `CRITIC_REVIEWED` / `REJECTED` → `PROPOSAL_READY` or `PUBLISHED`.
  - `VERIFIED` → `PUBLISHED` (cannot skip `T10` proposal or separate `PublicationAuthorization v1`).
  - `PROPOSAL_EXPIRED` / `PROPOSAL_REVOKED` / `PROPOSAL_SUPERSEDED` → `PUBLISHED`.
  - `PUBLISHED` → `PROMOTED_ACTIVE` (knowledge publication NEVER authorizes system/model promotion).
  - `REJECTED_EVAL` → `ELIGIBLE_FOR_PROMOTION` or `PROMOTED_ACTIVE`.
  - Any automated agent transition mutating `access_and_permissions`, `W5S5TrustBundle`, or `PromotionPolicy`.

### 8.3 Failure Matrix (Mandatory Fail-Closed Behavior)
| Failure / Attack Condition | Component | Required Fail-Closed Behavior | Authoritative UPKB / Active Model Side Effects |
|---|---|---|---|
| Tampered proposal, authorization, S4 attestation, or upstream digest | `T10` / `T11` Bridge / Promotion Gate | Abort with `PermissionError` (signature or digest mismatch) | **ZERO** writes / **ZERO** switch |
| Revoked key, `proposal_id`, `authorization_id`, `attestation_id`, or `promotion_id` | All `S5` components | Abort with `PermissionError` (pre-sign / pre-commit re-check) | **ZERO** writes / **ZERO** switch |
| `W5S5TrustBundle` unsigned, expired, stale, or rolled back (`epoch`/`rev_seq`) | All `S5` components | Unauthenticated local abort (`PermissionError`); zero signed artifacts emitted | **ZERO** writes / **ZERO** switch |
| Trusted clock outage or clock regression (`t2 < t1`) | All `S5` components | Abort (`RuntimeError("trusted_clock_unavailable")` / `PermissionError("clock_regression")`) | **ZERO** writes / **ZERO** switch |
| `expected_active_version` / `expected_active_assertion_id` mismatch (stale or concurrent edit) | `UPKBSQLBridge` (`T11`) | `ROLLBACK` + `PermissionError("expected_revision_conflict")` | **ZERO** writes |
| Duplicate `idempotency_key` with identical digest vs. conflicting digest | Staging / `UPKBSQLBridge` / Promotion Ledger | Identical -> return stored receipt (`replayed=True`, 0 new rows); conflicting -> `PermissionError("idempotency_conflict")` | **ZERO** duplicate/conflicting writes |
| Reused single-use `authorization_id` or `nonce` | `T11` Bridge / Promotion Gate | `PermissionError("authorization_replay_detected")` | **ZERO** writes / **ZERO** switch |
| Authoritative DB read-only, locked past timeout, or disk/I/O error | `UPKBSQLBridge` (`T11`) | SQLite `ROLLBACK`, staging marked `BURNED_ABORTED`, raise explicit error | **ZERO** partial rows |
| Process crash / `SIGKILL` BEFORE authoritative `COMMIT` | Crash Recovery (`T11`) | No `world_events` outbox row -> staging transitions `IN_FLIGHT_COMMITTING -> BURNED_ABORTED` | **ZERO** partial rows in UPKB |
| Process crash / `SIGKILL` AFTER authoritative `COMMIT` before staging finalize | Crash Recovery (`T11`) | Reconciler reads `world_events` outbox row -> finalizes staging to `PUBLISHED` + `PublicationReceipt v1` | **ZERO** duplicate writes; staging & UPKB consistent |
| Post-switch verifier fails or crashes during model promotion | `W5S5PromotionGate` | Automatic atomic restore of `champion_backup_sha256`, verify SHA-256, log `ROLLED_BACK` | Active model guaranteed restored to verified champion |
| Symlink / NTFS junction / `-wal` sidecar / A→B→A TOCTOU / tampered trigger on staging or promotion DB | Staging / Promotion Ledger | `PermissionError` before `WAL` or DDL | **ZERO** bytes modified |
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
- **`S5-SEC-11`:** Process crash or `SIGKILL` CANNOT leave an uncommitted, split-brain, or ambiguous publication or active-model state.
- **`S5-SEC-12`:** Every critical action (`T10`, `T11`, `Compensation`, `Promotion`, `Rollback`) produces a verifiable cryptographic provenance chain and audit evidence receipt.

### 9.2 Conformance & Acceptance Matrix (`S5-01`–`S5-32`, 32 Unique Isolated Test Nodes)
Every criterion `S5-01`–`S5-32` MUST map 1-to-1 to its own unique unittest node (`unique_test_nodes == 32`) executed live from committed Git `HEAD` blobs in per-node isolated `git -c core.autocrlf=false archive <HEAD>` `python -B` subprocesses with pre/post `.py`/`.pyc` mutation snapshots:

| ID | Invariant(s) | Scenario / Attack Tested | Expected Fail-Closed Outcome | Target PR |
|---|---|---|---|---|
| `S5-01` | `S5-SEC-06,12` | Valid root-signed `W5S5TrustBundle` + disjoint `T10`/`T11`/`S5-C` keys & policies | Construction and verification pass; recursive deep-freeze holds | `W5-S5-A` |
| `S5-02` | `S5-SEC-04,05` | Cross-role agent ID or Ed25519 pubkey reuse across any pair of S3/S4/S5/TrustRoot roles (including case aliases & non-ASCII) | Fail-closed `PermissionError` at bundle & runtime | `W5-S5-A` |
| `S5-03` | `S5-SEC-06,10` | Unsigned/forged `W5S5TrustBundle`, revoked key/proposal/auth/promotion ID, or epoch/revocation rollback | Unauthenticated local abort; ZERO signed artifacts | `W5-S5-A` |
| `S5-04` | `S5-SEC-10` | Caller-supplied `reference_time`/`trusted_clock_dt` override attempt, clock regression, clock outage, or `isolated_privileged_service` claim | Absent param (`TypeError`) / `clock_regression` / `trusted_clock_unavailable` / `PRODUCTION_ANTI_ROLLBACK_UNAVAILABLE` | `W5-S5-A` |
| `S5-05` | `S5-SEC-01,12` | Valid `VERIFIED` S4 execution -> `T10` emits `KnowledgeWriteProposal v1 (proposal_only=true)` + signed `KnowledgeProposalEnvelope v1` in staging | Passes `require_valid_w5_contract`; `state_committed=False`; ZERO writes to authoritative UPKB | `W5-S5-A` |
| `S5-06` | `S5-SEC-01` | Authoritative UPKB (`0001–0006`) or World Intelligence DB passed to `W5S5PublicationStagingStore` | Fail-closed `PermissionError`; **0 bytes modified** | `W5-S5-A` |
| `S5-07` | `S5-SEC-01,06` | Attempt to emit `T10` proposal from `EXECUTED`, `CRITIC_REVIEWED`, `REJECTED`, `CHALLENGE`, `ABSTAIN`, or `REFUSED` execution | Fail-closed `PermissionError`; ZERO proposal emitted | `W5-S5-A` |
| `S5-08` | `S5-SEC-08,12` | Proposal immutability & versioning (`proposal_version` 1 -> 2 with `supersedes_proposal_id`) + forbidden `inferred` hypothesis -> `fact` escalation (`W5-C15`) | Old proposal stays immutable; invalid `status -> category` rejected by schema & engine | `W5-S5-A` |
| `S5-09` | `S5-SEC-07,10` | `T10` idempotent replay vs. conflicting digest replay + expired/revoked proposal rejection | Identical replay returns stored proposal (0 duplicates); conflict/expired/revoked fails closed | `W5-S5-A` |
| `S5-10` | `S5-SEC-01,10` | `W5S5PublicationStagingStore` symlink / NTFS junction / `-wal` sidecar, A→B→A TOCTOU swap, and pre-seeded no-op trigger DB | Fail-closed `PermissionError`; **0 bytes modified** | `W5-S5-A` |
| `S5-11` | `S5-SEC-02,05,12` | Valid `T11` `ASSERT_NEW` through `UPKBSQLBridge` with separate `PublicationAuthorization v1` + `G5`/`G6` | Atomically writes `world_assertions` + `sources` + `claims` + `evidence (VERIFIED)` + `world_events` outbox; emits signed `PublicationReceipt v1` | `W5-S5-B` |
| `S5-12` | `S5-SEC-02,05` | Attempt to publish directly with S4 `VerificationDecisionEnvelope` only (missing `PublicationAuthorization v1`) or signed by S4 Critic/Verifier | Fail-closed `PermissionError`; ZERO UPKB writes | `W5-S5-B` |
| `S5-13` | `S5-SEC-04` | Self-approval attack: `Proposal Author`, `Author/Planner`, `Executor`, or `Bridge Executor` signs `PublicationAuthorization v1` | Fail-closed `PermissionError`; ZERO UPKB writes | `W5-S5-B` |
| `S5-14` | `S5-SEC-03` | Raw SQL / unknown `operation_kind` / SQL-injection strings in proposal fields or unallowlisted operation | Rejected fail-closed; parameterized values never executed as SQL; UPKB triggers intact | `W5-S5-B` |
| `S5-15` | `S5-SEC-06,10` | Single-field mutation on `KnowledgeWriteProposal`, `ProposalEnvelope`, `PublicationAuthorization`, or S4 `VerificationAttestation` | Ed25519 / digest verification fails closed; ZERO UPKB writes | `W5-S5-B` |
| `S5-16` | `S5-SEC-06,10` | Expired/revoked `PublicationAuthorization`, cross-project `project_id` mismatch (`W5-C13`), or unregistered/unpinned verifier in UPKB `agents` | Fail-closed `PermissionError`; ZERO UPKB writes; zero auto-created agents | `W5-S5-B` |
| `S5-17` | `S5-SEC-08,12` | `SUPERSEDE_REVISION` (`v1 -> v2`) through `UPKBSQLBridge` | Inserts `v2`, performs allowed one-way retract on `v1` (`superseded_by=v2`), preserves full history, passes `verify_integrity()` | `W5-S5-B` |
| `S5-18` | `S5-SEC-08,12` | `COMPENSATE_RETRACT` rollback through `UPKBSQLBridge` | Appends compensating tombstone revision + `world_events` event; **ZERO `DELETE`**; `verify_integrity()` PASS | `W5-S5-B` |
| `S5-19` | `S5-SEC-07` | Stale `expected_active_version` / `expected_active_assertion_id` conflict (optimistic concurrency) | `ROLLBACK` + `PermissionError("expected_revision_conflict")`; UPKB unchanged | `W5-S5-B` |
| `S5-20` | `S5-SEC-07` | Single-use `authorization_id`/`nonce` replay & `T11` idempotent replay vs. conflicting digest replay | Reused grant rejected; identical idempotent replay returns stored receipt (0 duplicates); digest conflict fails closed | `W5-S5-B` |
| `S5-21` | `S5-SEC-07,11` | Real multiprocess OS race: 6 concurrent subprocesses racing to publish conflicting/identical `T11` proposals against the same UPKB DB | Exactly 1 winner commits; 5 fail closed or replay cleanly; zero corruption; `verify_integrity()` PASS | `W5-S5-B` |
| `S5-22` | `S5-SEC-11` | Process crash / `SIGKILL` **BEFORE** authoritative `COMMIT` + `recover_inflight_publications()` | Zero partial UPKB rows; staging marks grant `BURNED_ABORTED`; old grant cannot replay; fresh authorization succeeds | `W5-S5-B` |
| `S5-23` | `S5-SEC-11` | Process crash / `SIGKILL` **AFTER** authoritative `COMMIT` (before staging finalize) + `recover_inflight_publications()` | Reconciler reads `world_events` outbox row -> finalizes staging to `PUBLISHED` with **ZERO duplicate UPKB writes** | `W5-S5-B` |
| `S5-24` | `S5-SEC-09,12` | Valid staged model/agent promotion (`CANDIDATE_STAGED -> SHADOW_ISOLATED_EVAL -> PROMOTED_ACTIVE`) with `PromotionRequest v1` + `PromotionGovernanceEnvelope v1` + `PromotionAuthorization v1` + post-switch verifier PASS | Active artifact atomically switched, champion backup verified, immutable `PromotionReceipt v1` recorded (`W5-C16`) | `W5-S5-C` |
| `S5-25` | `S5-SEC-04,09` | Self-approval in Promotion Gate: Candidate Author approves own promotion OR Evaluator authorizes own promotion | Fail-closed `PermissionError`; active artifact untouched | `W5-S5-C` |
| `S5-26` | `S5-SEC-05,09` | Attempting to trigger Promotion Gate using `T11` `PublicationReceipt` / `PublicationAuthorization` or S4 `VerificationAttestation` | Fail-closed `PermissionError` (strict boundary between knowledge publication and system promotion) | `W5-S5-C` |
| `S5-27` | `S5-SEC-09` | Automated self-escalation attempt targeting `access_and_permissions`, `W5S5TrustBundle`, `PromotionPolicy`, or safety thresholds | Unconditionally rejected (`PermissionError("self_privilege_escalation_forbidden")`) | `W5-S5-C` |
| `S5-28` | `S5-SEC-09,10` | Candidate regression: protected-domain drop (`W5-C17`), Brier calibration regression, failed negative control, OOD failure, or safety-bypass test failure | Rejected (`REJECTED_EVAL`); ZERO `PromotionRequest v1` emitted; active champion untouched | `W5-S5-C` |
| `S5-29` | `S5-SEC-08,11` | Post-switch verification failure or exception during active model switch | Automatic atomic restore of `champion_backup_sha256`, SHA-256 verified, compensating `ROLLED_BACK` event appended (`W5-C17`) | `W5-S5-C` |
| `S5-30` | `S5-SEC-08,12` | Explicit `PromotionRevocation v1` issued after active promotion + multiprocess promotion lock race & stale-lock crash recovery | Atomic rollback to verified champion + compensating event; concurrent second promoter blocked fail-closed | `W5-S5-C` |
| `S5-31` | `S5-SEC-01..12` | End-to-end full Factory brain lifecycle on real OS sandbox (Linux `bubblewrap` & Windows `AppContainer`): `W5-S1 -> S2 -> S3 -> S4-A -> S4-B -> S5-A (T10) -> S5-B (T11 UPKBSQLBridge on real 0001–0006 DB) -> S5-C (Promotion + Rollback)` | Full cryptographic lineage verified from `SourceCandidate` to authoritative `world_assertions`/`world_events` and safe promotion/rollback; `evidence_mode="v1"` default untouched | `W5-S5-D` |
| `S5-32` | `S5-SEC-12` | Live isolated `S5-01`–`S5-32` conformance matrix execution from committed Git `HEAD` blobs (`git -c core.autocrlf=false archive <HEAD>`) | `32/32` unique isolated `python -B` subprocesses PASS, `unique_test_nodes == 32`, `all_passed == True`, honest `external_anti_rollback == False` | `W5-S5-D` |

---

## 10. Five-PR Sequential Delivery Plan for `W5-S5`

Each PR MUST branch from the latest verified `main`, pass 100% hosted Linux + Windows CI, receive independent GPT `APPROVE` on exact HEAD, and pass post-merge CI before the next PR opens:

1. **`W5-S5-0` (This PR — Design & Security Freeze):** Documentation only (`docs/W5_S5_CONTROLLED_PUBLICATION_AND_SELF_IMPROVEMENT_SPEC_2026-12-30.md`); ZERO runtime code.
2. **`W5-S5-A` (`T10` Proposal Engine & Isolated Staging Store):** `W5S5TrustBundle`, `ProposalPolicy`, `KnowledgeProposalEngine`, `KnowledgeProposalEnvelope v1` signer/verifier, isolated `W5S5PublicationStagingStore` (OS FD/handle TOCTOU + strict schema/trigger checks), and conformance tests `S5-01`–`S5-10`.
3. **`W5-S5-B` (`T11` Explicit Publication Boundary via `UPKBSQLBridge`):** `PublicationAuthorization v1`, allowlisted typed `UPKBSQLBridge` publication (`ASSERT_NEW`, `SUPERSEDE_REVISION`, `COMPENSATE_RETRACT`) with single-transaction `world_events` outbox on frozen `0001–0006` migrations, `PublicationReceipt v1`, optimistic CAS revision check, multiprocess concurrency, `SIGKILL` crash recovery (`recover_inflight_publications`), and conformance tests `S5-11`–`S5-23`.
4. **`W5-S5-C` (Separate Self-Improvement / Promotion Gate):** `PromotionPolicy`, `PromotionGovernanceEnvelope v1`, `PromotionAuthorization v1`, `PromotionRevocation v1`, `W5S5PromotionGate`, isolated `W5S5PromotionLedgerStore`, atomic champion backup/switch/post-switch verification/rollback with multiprocess lock & crash recovery, strict `access_and_permissions` anti-escalation guard, and conformance tests `S5-24`–`S5-30`.
5. **`W5-S5-D` (End-to-End Security Conformance & Live `S5-01`–`S5-32` Matrix):** Full `W5-S1 → S2 → S3 → S4 → S5` live OS sandbox E2E on Linux `bubblewrap` and Windows `AppContainer`, plus live 32-unique-node `git archive <HEAD>` conformance matrix (`S5-31`, `S5-32`) and formal `W5-S5` closure.
