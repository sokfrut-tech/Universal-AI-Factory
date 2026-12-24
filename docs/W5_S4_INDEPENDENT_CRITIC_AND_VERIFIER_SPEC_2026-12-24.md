# W5-S4-0 — Independent Critic & Verification Gate: Design, Threat Model, and Security Freeze

**Status:** `W5_S4_0_DESIGN_AND_SECURITY_FREEZE / NO_RUNTIME_CODE / NOT_IMPLEMENTED / NOT_VERIFIED`  
**Date:** 2026-12-24  
**Baseline:** `main@8bb3ddfe4e3dfe14c9070612b0c6dd8d225f0f91` (after PR #73–#77 closing `W5-S3` with green post-merge CI `51594296184` + `51594784884`)  
**Parent Contract Freeze:** `docs/W5_S0_CONTRACT_FREEZE_2026-12-24.md`  
**Predecessor Execution Spec:** `docs/W5_S3_CONTROLLED_SANDBOX_EXECUTION_SPEC_2026-12-24.md`

---

## 1. Strict Scope Boundary of `W5-S4-0`

This document freezes the architecture, trust boundaries, multi-role identity-separation matrix, cryptographic envelope contracts, semantic review rules, verification gate invariants, ephemeral review ledger semantics, and 28 security/scientific acceptance criteria (`S4-01`–`S4-28`) for **W5-S4 (Independent Critic & Verification Gate)**.

**Explicitly excluded from `W5-S4-0`:**
- **ZERO** runtime Critic, Verification Gate, or review ledger code.
- **ZERO** modifications to frozen `UPKB/SCHEMA/w5/*.schema.json` (specifically `critic_report.schema.json` and `verification_attestation.schema.json` remain untouched with `additionalProperties: false`).
- **ZERO** modifications to `UPKB/tools/validate_w5_contracts.py`, `UPKB/SCHEMA/w5/state_transitions.json`, `W5-S1`, `W5-S2`, or `W5-S3`.
- **ZERO** new SQL migrations (`0001–0006` remain authoritative and unchanged), **ZERO** authoritative UPKB writes, and **ZERO** changes to `PipelineConfig.evidence_mode="v1"` default.

**Absolute prohibitions preserved across the entire `W5-S4` phase (even after `W5-S4-A` and `W5-S4-B` merge):**
- **NO** direct writes to authoritative UPKB SQL Core (`0001–0006`) or World Intelligence authoritative tables.
- **NO** `KnowledgeWriteProposal` publication (`T11`), **NO** `PUBLISHED` transition, and **NO** model promotion (`PROMOTED` — belongs strictly to `W5-S5` / `W5-S6`).
- **NO** direct state-machine commit by Critic or Verifier (`state_committed=False` — both emit typed, signed proposals for the orchestrator to verify and commit).
- **NO** skipping `CriticReport` (`EXECUTED → VERIFIED` is strictly forbidden per `state_transitions.json`).
- **NO** resurrecting a terminal `REJECTED` run (`REJECTED → VERIFIED` and `REJECTED → PUBLISHED` are strictly forbidden).

---

## 2. Multi-Role Trust Boundaries & Strict Identity Independence

`W5-S4` extends the `W5-S3` three-role execution boundary to a **full pairwise-disjoint role separation** across the research lifecycle (`W5-C07`, `W5-C08`, `W5-C09`):

| Role | Contract / Origin | Trust Boundary & Disjointness Requirement |
|---|---|---|
| **Author / Planner** (`author_id`, `created_by`) | `ResearchTask`, `HypothesisSet`, provenance receipt | Originates question/hypotheses; **NEVER** reviews or verifies its own outputs. |
| **Source Actors** (`source_actor_ids`, `source_ids`) | `EvidenceBundle` | Upstream evidence originators; **NEVER** act as Independent Critic or Verifier for claims derived from them. |
| **Authorizer** (`issued_by`) | `ExecutionAuthorization v1` (`W5-S3`) | Authorizes single-use sandbox run; distinct from Executor, Attestor, Critic, Verifier. |
| **Executor** (`executor_id`) | `ExecutionReceipt v1`, provenance receipt (`W5-S3`) | Executes allowlisted tool inside sandbox; **NEVER** self-reviews or self-certifies `VERIFIED` (`W5-C07`). |
| **Supervisor / Attestor** (`attestor_id`) | `ExecutionTelemetryEnvelope v2` (`W5-S3`) | Enforces OS sandbox and attests execution telemetry; distinct from Critic and Verifier. |
| **Provenance Issuer** (`issuer_agent_id`) | `factory.evidence-provenance-receipt v2` | Signs provenance link; distinct from Critic and Verifier. |
| **Independent Critic** (`reviewer_identity`) | `CriticReport v1` + `CriticReviewEnvelope v1` (`T07`) | Performs protocol, control, confounder, OOD, and overclaim review over independently re-verified `W5-S3` artifacts. MUST hold a pre-registered, externally pinned, non-revoked Ed25519 key (`agent_kind="critic"`, `trust_level="verified"`). |
| **Independent Verifier** (`verifier_agent_id`) | `VerificationAttestation v1` + `VerificationDecisionEnvelope v1` (`T08`/`T09`) | Independently re-verifies BOTH the `W5-S3` Receipt DAG AND the signed Critic review, checks identity separation, freshness, and optional Task Evidence v2 gate, and signs `VerificationAttestation v1`. MUST hold a pre-registered, externally pinned, non-revoked Ed25519 key (`agent_kind="verifier"`, `trust_level="verified"`). |

### 2.1 Fail-Closed Identity & Key Disjointness Rules
All agent identifiers are compared after strict canonical normalization (`strip().lower()` — rejecting empty/whitespace-only IDs and preventing trivial case/whitespace alias collisions):

1. **For `T07_EXECUTED_TO_CRITIC_REVIEWED` (Independent Critic):**
   - `norm(reviewer_identity)` MUST NOT appear in:
     `{author_id, created_by, issued_by, executor_id, attestor_id, provenance_issuer_id, recording_actor_id} ∪ source_actor_ids`.
   - `critic_pubkey` MUST NOT equal any pinned public key belonging to Authorizer, Executor, Attestor, Provenance Issuer, or Verifier (**zero cross-role key reuse**).
   - If the `factory.evidence-provenance-receipt v2` emitted during `W5-S3` already recorded a placeholder (`W5-CRITIC-PENDING`) vs. a pinned `critic_id`, any non-placeholder `critic_id` in the provenance receipt MUST match `reviewer_identity` identically (preventing Critic substitution), and `reviewer_identity` itself MUST NEVER be a placeholder value (`W5-CRITIC-PENDING`, `TBD`, `UNKNOWN`, etc.).
2. **For `T08_CRITIC_REVIEWED_TO_VERIFIED` (Independent Verifier):**
   - `norm(verifier_agent_id)` MUST NOT appear in:
     `{reviewer_identity, author_id, created_by, issued_by, executor_id, attestor_id, provenance_issuer_id, recording_actor_id} ∪ source_actor_ids` — verified across **BOTH** the signed provenance receipt **AND** `CriticReport` / `CriticReviewEnvelope` **AND** upstream `W5-S1`–`S3` contracts (and hash-chained `world_events` when present).
   - `verifier_pubkey` MUST NOT equal any pinned public key belonging to Authorizer, Executor, Attestor, Provenance Issuer, or Critic (**zero cross-role key reuse**).
   - **Pre-registration rule (no auto-creation):** Verifier and Critic identities MUST already exist in the trusted external `W5S4TrustBundle` (and, when a read-only `agents` registry snapshot is provided, MUST match `agent_kind='verifier'` / `'critic'` with `trust_level='verified'`). Neither Critic nor Verifier is ever auto-registered on the fly.

### 2.2 Honest Threat-Model Disclosure (Same-Host CI vs. Production-Grade Isolation)
Inheriting `W5-S0` Section 4.2 and `W5-S3-0` Section 2:
- **Production deployments** MUST run Authorizer, Executor, Supervisor/Attestor, Independent Critic, and Independent Verifier in separate OS/service privilege domains with private keys held in constant-time `cryptography` Ed25519 or an isolated signing service (never pure-Python Ed25519 fallback for production secrets).
- **Local / CI conformance environments** (`trust_tier="ci_same_host_supervisor"`) prove cryptographic contract compliance, identity-separation logic, semantic review checks, and fail-closed enforcement within that trust tier — **NOT** hardware-rooted isolation against a compromised host administrator. Every `CriticReviewEnvelope v1` and `VerificationDecisionEnvelope v1` MUST explicitly declare `trust_tier` and `external_anti_rollback=False` (when backed only by local SQLite).

---

## 3. Cryptographic Canonicalization, Trusted Clock & Trust Anchor Rules

1. **RFC 8785 JCS + Domain Separation (Zero Hash Ambiguity):**
   All `W5-S4` signed objects reuse the frozen RFC 8785 JCS canonicalizer from `W5-S3-A` (`jcs_canonical_utf8`, rejecting duplicate keys, `NaN`, `Infinity`, non-JSON types) with explicit domain separation:
   ```text
   signing_payload = domain_tag_utf8 + b"\x00" + sha256(jcs_canonical_utf8(unsigned_object)).digest()
   ```
   where `unsigned_object` omits **only** the `"signature"` field:
   - `factory.w5.critic-review-envelope.v1`
   - `factory.w5.verification-attestation.v1`
   - `factory.w5.verification-decision-envelope.v1`
   - Public keys: `^[0-9a-f]{64}$`; signatures: `^[0-9a-f]{128}$`; `signature_algorithm == "Ed25519"`.

2. **Immutable External `W5S4TrustBundle` (Fail-Closed Freshness & Revocation):**
   Extends `W5-S3` trust anchoring without mutating `W5-S3-A`'s `TrustBundle` (composition, zero edits to `w5_execution_auth.py`):
   - Wraps or references the `W5-S3` `TrustBundle` (authorizer / attestor / provenance issuer pins & revocations) PLUS deeply immutable (`MappingProxyType` / `frozenset` / `__slots__`) external pins for:
     - `pinned_critic_pubkeys: Mapping[critic_id, Mapping[key_id, pubkey_hex]]`
     - `pinned_verifier_pubkeys: Mapping[verifier_agent_id, Mapping[key_id, pubkey_hex]]`
       *(note: for frozen `VerificationAttestation v1`, `verifier_key_id` matches `^[0-9a-f]{64}$` — defined strictly as the 64-hex SHA-256 fingerprint `sha256(pubkey_hex.encode("ascii"))` or exact 64-hex `pubkey_hex`, pinned unambiguously in `W5S4TrustBundle` so a single `verifier_key_id` maps to at most one exact `verifier_pubkey`!)*
     - `revoked_critic_key_ids`, `revoked_critic_pubkeys`
     - `revoked_verifier_key_ids`, `revoked_verifier_pubkeys`
     - `revoked_critic_report_ids`, `revoked_attestation_ids`
     - `trust_bundle_version`, `issued_at`, `expires_at`, `max_age_seconds`, `revocation_snapshot_version`, `revocation_snapshot_observed_at`
   - **Cross-role key-disjointness check at construction:** If any active public key appears in more than one role map (e.g., same Ed25519 public key pinned for both `executor`/`attestor` and `critic` or `verifier`), `W5S4TrustBundle` fails closed at construction (`PermissionError`).
   - Missing, expired, future-skewed, or stale `W5S4TrustBundle` / revocation snapshot → **FAIL CLOSED** (`TRUST_ANCHOR_STALE_OR_UNAVAILABLE`).

3. **Exclusive Trusted Component Clock (Zero Caller Timestamp Spoofing):**
   Inheriting the `W5-S3-D` hardening invariant:
   - Public evaluation methods (`IndependentCritic.review_execution(...)`, `VerificationGate.verify_reviewed_execution(...)`) MUST **NOT** accept caller-supplied `reference_time` or `reviewed_at` / `verified_at` override arguments.
   - All timestamps and freshness checks MUST read strictly from the component's own trusted `self._clock()` (defaulting to real UTC `_utc_now_iso()`; injectable in the constructor for deterministic unit tests only).
   - **Mandatory monotonic timestamp chain (`W5-S0` Section 4.3):**
     ```text
     execution.started_at <= execution.finished_at <= critic_report.reviewed_at <= attestation.verified_at
     ```
     plus `(now - attestation.verified_at) <= min(attestation.max_age_seconds, policy.max_attestation_age_s)` (default `86400s`), `(attestation.verified_at - now) <= max_future_skew_s` (default `300s`), and `revocation_check.checked_at` within freshness bounds (`<= verified_at + skew` and not stale). Any violation fails closed.

---

## 4. Frozen Contracts & Companion Envelopes (Zero Edits to `UPKB/SCHEMA/w5/`)

All `W5-S4` contracts enforce recursive `additionalProperties: false`, timezone-aware RFC 3339 UTC timestamps, 64-hex lowercase digests, and strict non-`bool` numeric checks.

### 4.1 Frozen `CriticReport v1` + Companion `CriticReviewEnvelope v1`
- **Frozen `CriticReport v1` (`UPKB/SCHEMA/w5/critic_report.schema.json`, untouched):**
  Must pass `UPKB/tools/validate_w5_contracts.py::require_valid_w5_contract(...)`. Contains `critic_report_id`, `execution_id`, `project_id`, `reviewer_identity`, `protocol_findings`, `confounders`, `overclaim_findings`, `recommendation` (`APPROVE_FOR_VERIFICATION` | `CHALLENGE` | `REJECT` | `ABSTAIN`), `reviewed_at`.
  - Frozen invariant: `recommendation == "APPROVE_FOR_VERIFICATION"` is schema-invalid unless ALL three finding lists are empty (`[]`).
- **Companion `CriticReviewEnvelope v1` (`factory.w5.critic-review-envelope@1`, required because frozen `CriticReport v1` has `additionalProperties: false` and no signature field):**
  All fields required (`additionalProperties: false`):
  - `contract` (`"factory.w5.critic-review-envelope"`), `contract_version` (`1`), `envelope_id`
  - `project_id`, `research_task_id`, `hypothesis_id`, `experiment_id`, `execution_id`, `critic_report_id`
  - `critic_report_jcs_sha256` (`sha256(jcs_canonical_utf8(critic_report))`), `critic_report_canonical_sha256` (`canonical_contract_digest(critic_report)`)
  - Upstream immutable bindings: `experiment_spec_digest`, `protocol_digest`, `evidence_bundle_digest`, `execution_receipt_digest`, `provenance_receipt_sha256`, `telemetry_envelope_digest`, `input_digest`, `output_digest`
  - `reviewer_identity`, `recommendation` (MUST match `critic_report.recommendation`), `reviewed_at` (MUST match `critic_report.reviewed_at`)
  - `checks_executed` (non-empty sorted list of canonical check IDs), `failed_check_ids` (empty iff `APPROVE_FOR_VERIFICATION`), `negative_control_evaluated` (bool), `out_of_distribution_detected` (bool)
  - `trust_tier` (`"ci_same_host_supervisor"` | `"isolated_privileged_service"`), `external_anti_rollback` (`bool`)
  - `signature_algorithm` (`"Ed25519"`), `key_id`, `signature` (128-hex lowercase Ed25519 signature over `factory.w5.critic-review-envelope.v1\x00 + sha256(jcs(unsigned))`).

### 4.2 Frozen `VerificationAttestation v1` + Companion `VerificationDecisionEnvelope v1`
- **Frozen `VerificationAttestation v1` (`UPKB/SCHEMA/w5/verification_attestation.schema.json`, untouched):**
  Must pass `require_valid_w5_contract(...)`.
  - **Deterministic `subject_digest` formula** (independently recomputed by every consumer, zero ambiguity):
    ```text
    subject_digest = jcs_sha256({
      "project_id": project_id,
      "research_task_id": research_task_id,
      "hypothesis_id": hypothesis_id,
      "experiment_id": experiment_id,
      "execution_id": execution_id,
      "experiment_spec_digest": experiment_spec_digest,
      "protocol_digest": protocol_digest,
      "execution_receipt_digest": execution_receipt_digest,
      "critic_report_id": critic_report_id,
      "critic_report_jcs_sha256": critic_report_jcs_sha256
    })
    ```
  - **Deterministic `evidence_digest` formula** (independently recomputed by every consumer):
    ```text
    evidence_digest = jcs_sha256({
      "evidence_bundle_digest": evidence_bundle_digest,
      "evidence_bundle_provenance_digest": evidence_bundle_provenance_digest,
      "input_digest": input_digest,
      "output_digest": output_digest,
      "provenance_receipt_sha256": provenance_receipt_sha256,
      "telemetry_envelope_digest": telemetry_envelope_digest,
      "critic_review_envelope_digest": critic_review_envelope_digest,
      "evidence_mode": evidence_mode,
      "task_evidence_v2_context_digest": task_evidence_v2_context_digest_or_none
    })
    ```
  - **`verifier_key_id` binding:** Strictly 64-char lowercase hex matching `sha256(verifier_pubkey_hex.encode("ascii")).hexdigest()` (pinned in `W5S4TrustBundle`, satisfying frozen `^[0-9a-f]{64}$` pattern unambiguously).
  - **Signature:** 128-char lowercase hex Ed25519 signature over `factory.w5.verification-attestation.v1\x00 + sha256(jcs_canonical_utf8(unsigned_attestation))`.
  - **Frozen `VERIFIED` rule:** `verdict == "VERIFIED"` REQUIRES `provenance_receipt_sha256` present, `revocation_check.external_pin_verified == true`, and `revocation_check.key_revoked == false`.
- **Companion `VerificationDecisionEnvelope v1` (`factory.w5.verification-decision-envelope@1`):**
  Records the auditable decision metadata without modifying frozen `verification_attestation.schema.json`:
  - `attestation_id`, `attestation_jcs_sha256`, `verdict` (`"VERIFIED"` | `"REJECTED"`), `proposed_transition` (`"T08_CRITIC_REVIEWED_TO_VERIFIED"` | `"T09_CRITIC_REVIEWED_TO_REJECTED"`), `state_committed` (`const false`)
  - `identity_disjointness_proof` (exact participant map verified disjoint across all roles + key-disjointness boolean)
  - `evidence_mode` (`"v1"` default | `"v2"` opt-in), `task_evidence_v2_checked` (`bool`), `rejection_reasons` (non-empty list iff `REJECTED`, empty iff `VERIFIED`)
  - `trust_tier`, `external_anti_rollback` (`bool`), `decided_at`, `verifier_agent_id`, `verifier_key_id`, `signature_algorithm`, `signature`.

---

## 5. Mandatory Independent Critic Semantic Checks (`W5-C19`, `W5-C20`)

A valid SHA-256 digest proves byte identity only — **never** scientific validity (`W5-C19`). Before emitting `CriticReport v1`, the Independent Critic MUST execute and record ALL seven deterministic check classes:

1. **Upstream S3 Receipt DAG Re-Verification (`CRITIC_CHK_01_S3_DAG`):**
   Independently runs `verify_execution_receipt_dag(...)` against expected `W5-S1`/`W5-S2`/`W5-S3` anchors AND staged input + collected output artifact bytes (`VerifiedArtifactBundle`). Any failure → fail-closed (`REJECT` or `PermissionError` before review).
2. **Execution Outcome Gate (`CRITIC_CHK_02_EXECUTION_OUTCOME`):**
   If `telemetry.execution_succeeded is not True` OR `execution_receipt.exit_status != 0` OR `telemetry.termination_reason != "COMPLETED"` → MUST add `protocol_findings` entry and emit `REJECT` (never `APPROVE_FOR_VERIFICATION`).
3. **Protocol & Pre-Declared Metric Compliance (`CRITIC_CHK_03_PROTOCOL_METRICS`):**
   Verifies output artifacts parse cleanly as structured result JSON (e.g., `metrics.json` from allowlisted `chronological_holdout_eval`), every metric declared in `ExperimentSpec.metrics` (specifically every `primary=true` metric) is present and finite (rejecting `NaN`, `Infinity`, `bool`, missing fields), and executed `seed`, `tool_id`, `version`, `code_revision`, and `dataset_fingerprint` match `ExperimentSpec` & `ExecutionBindingManifest`.
4. **Control & Negative-Control Sanity (`CRITIC_CHK_04_CONTROLS`, `W5-C19`):**
   Every control declared in `ExperimentSpec.controls` MUST have explicit observed results in the output artifact. For any `negative_control` (such as `shuffled_labels`), if the negative control is missing, non-finite, or shows a metric equal to or better than the primary model within the configured margin (`primary_metric <= negative_control_metric + min_control_margin`), Critic MUST record a `confounders` finding and emit `CHALLENGE` or `REJECT` (never `APPROVE_FOR_VERIFICATION`).
5. **Confounder, Leakage & Independence-Group Checks (`CRITIC_CHK_05_CONFOUNDERS`):**
   Checks for split leakage flags, insufficient holdout sample support (`holdout_n < min_holdout_samples`), single-independence-group corroboration warnings when multiple sources are required, and causal design consistency (observational design cannot support interventional causal claims).
6. **Out-of-Distribution & Domain Support Gate (`CRITIC_CHK_06_OOD_SUPPORT`, `W5-C20`):**
   Verifies target domains / entities / evaluation slice fall within `ResearchTask.scope.domains` and declared training/evaluation support (e.g., non-degenerate class support in holdout, declared `out_of_distribution == False`). If OOD or unsupported → Critic MUST emit `ABSTAIN` (with explicit finding explaining out-of-distribution / insufficient support) — **NEVER** `APPROVE_FOR_VERIFICATION`!
7. **Overclaim & Threshold Audit (`CRITIC_CHK_07_OVERCLAIM`, `W5-C15`, `W5-C19`):**
   Compares observed primary metric against every `ResearchTask.success_criteria` (`gte`/`lte` threshold) and inspects any candidate claim text/epistemic status:
   - Observed primary metric failing a pre-declared success criterion → `overclaim_findings` / `REJECT` (preserving negative result!).
   - Candidate claim attempting to label an unverified/inferred hypothesis as `fact` or asserting stronger significance than supported → `overclaim_findings` → `CHALLENGE` or `REJECT`.

**Deterministic recommendation mapping:**
- Any protocol failure, failed execution, missing metric, or failed success criterion → `REJECT` (or `CHALLENGE` where explicitly non-fatal per policy).
- OOD / unsupported domain with no protocol violation → `ABSTAIN`.
- Any unresolved `confounders` or `overclaim_findings` → `CHALLENGE` or `REJECT`.
- **ONLY** when ALL 7 checks pass with `protocol_findings == []`, `confounders == []`, `overclaim_findings == []`, `out_of_distribution_detected == False`, and `execution_succeeded == True` → `APPROVE_FOR_VERIFICATION`.

---

## 6. Verification Gate, Optional Task Evidence v2 (`W5-C18`) & Ephemeral Review Ledger (`W5-C12`)

### 6.1 Independent Verification Gate (`T08` / `T09`)
Before signing `VerificationAttestation v1` with `verdict="VERIFIED"`, the Verification Gate MUST independently verify **ALL** of the following (any failure → fail-closed `REJECTED` or `PermissionError`):
1. `W5S4TrustBundle` freshness, revocation snapshot freshness, and cross-role key disjointness (using strictly trusted Gate clock `self._clock()`).
2. Complete `W5-S3` acyclic Receipt DAG (`verify_execution_receipt_dag`) against independent upstream `W5-S1`/`W5-S2`/`W5-S3` anchors AND actual artifact bytes (`VerifiedArtifactBundle`).
3. `CriticReport v1` passes frozen `require_valid_w5_contract(...)`; `CriticReviewEnvelope v1` Ed25519 signature verifies against externally pinned non-revoked Critic key; every digest (`critic_report_jcs_sha256`, `execution_id`, `project_id`, `execution_receipt_digest`, `provenance_receipt_sha256`, `telemetry_envelope_digest`, `input_digest`, `output_digest`) matches identically.
4. `CriticReport.recommendation == "APPROVE_FOR_VERIFICATION"` AND `protocol_findings == []` AND `confounders == []` AND `overclaim_findings == []` AND `failed_check_ids == []` AND `out_of_distribution_detected == False`. If Critic returned `CHALLENGE`, `REJECT`, or `ABSTAIN`, the Gate MUST **NEVER** emit `VERIFIED`; it emits a signed `REJECTED` attestation / `T09_CRITIC_REVIEWED_TO_REJECTED` proposal preserving the negative result in the review ledger.
5. Full pairwise identity separation and key disjointness (`verifier_agent_id` distinct from Critic, Provenance Issuer, Executor, Attestor, Authorizer, Author, Source Actors, and Recording Actor).
6. Monotonic timestamp ordering (`started_at <= finished_at <= reviewed_at <= verified_at`) and attestation/revocation freshness bounds.
7. **Optional Task Evidence v2 Gate (`W5-C18`):**
   - Default `evidence_mode == "v1"`: offline mode; requires zero external GitHub/CI context and preserves existing `v1` default completely.
   - Explicit opt-in `evidence_mode == "v2"`: requires a verified `TaskEvidenceV2Context` matching the expected repository, commit SHA, trusted source workflow/job ID, and positive-finite `max_context_age_seconds` (checked strictly against `self._clock()`). Missing, stale, forged, or wrong-job Task Evidence v2 context → **FAIL CLOSED** (`REJECTED`, **ZERO** silent fallback to `v1`!).

### 6.2 Persistent Ephemeral Review Ledger (`W5S4ReviewLedgerStore`)
- Persistent SQLite database (`WAL` + `synchronous=FULL` + `BEGIN IMMEDIATE`), strictly isolated from authoritative UPKB SQL Core (`0001–0006`) and World Intelligence DBs via read-only `?mode=ro` preflight check (same fail-closed boundary as `EphemeralW5S2Store` and `ExecutionLedgerStore`; zero writes to authoritative UPKB).
- Stores append-only `w5_s4_critic_reviews`, `w5_s4_verification_decisions`, and `w5_s4_idempotency_keys` (keyed by exact `state_transitions.json` idempotency keys for `T07`, `T08`, `T09`).
- **Idempotent replay (`W5-C12`):** Replaying an identical transition with the exact same `idempotency_key` and canonical payload digest returns the existing stored decision without duplicating rows; replaying the same `idempotency_key` with a **different** digest fails closed (`PermissionError`).
- **Terminal `REJECTED` immutability:** Once an `execution_id` / `experiment_id` enters `REJECTED` (`T09`), any subsequent attempt to transition it to `VERIFIED` (`T08`) or emit a `VERIFIED` attestation for that `execution_id` **FAILS CLOSED** (`PermissionError`), while preserving the negative result in the append-only ledger for scientific audit.

---

## 7. Security & Scientific Acceptance Matrix (`S4-01` – `S4-28`)

Every conformance test for `S4-01`–`S4-28` MUST be executed live from committed Git `HEAD` blobs in per-node isolated `python -B` subprocesses (reusing the verified `W5-S3-D` clean-worktree `git archive <HEAD>` conformance harness) and emit structured Section-9-compatible evidence records.

### 7.1 Identity Independence & Trust Anchors (`S4-01` – `S4-09`)
| ID | Check | Required Fail-Closed Behavior | Target PR |
|---|---|---|---|
| `S4-01` | Valid `W5S4TrustBundle` + distinct Critic & Verifier keys | Review & verification accepted | `W5-S4-A` / `B` |
| `S4-02` | Critic identity collides with Executor, Author, Authorizer, Attestor, Provenance Issuer, or Source Actor (including case/whitespace alias) | Reject independent review (`W5-C08`) | `W5-S4-A` |
| `S4-03` | Verifier identity collides with Critic, Executor, Author, Authorizer, Attestor, Provenance Issuer, Recording Actor, or Source Actor | Reject attestation (`W5-C07`, `W5-C09`) | `W5-S4-B` |
| `S4-04` | Public key reused across any two roles (e.g., Executor/Critic or Critic/Verifier) | Reject at `W5S4TrustBundle` & gate | `W5-S4-A` / `B` |
| `S4-05` | Unknown, unregistered, or unpinned Critic or Verifier key | Fail-closed reject (`W5-C09`) | `W5-S4-A` / `B` |
| `S4-06` | Revoked Critic/Verifier `key_id`, `pubkey`, `critic_report_id`, or `attestation_id` | Fail-closed reject (`W5-C09`) | `W5-S4-A` / `B` |
| `S4-07` | Expired, future-skewed, or stale `W5S4TrustBundle` / revocation snapshot | Fail-closed `TRUST_ANCHOR_STALE_OR_UNAVAILABLE` | `W5-S4-A` / `B` |
| `S4-08` | Attempt to pass caller-supplied `reference_time` / `reviewed_at` / `verified_at` override to Critic or Gate | Rejected (`TypeError` — trusted component clock only) | `W5-S4-A` / `B` |
| `S4-09` | Placeholder Critic ID (`W5-CRITIC-PENDING`) or mismatched pre-bound `critic_id` | Fail-closed reject | `W5-S4-A` |

### 7.2 Cryptographic Integrity & Binding (`S4-10` – `S4-15`)
| ID | Check | Required Fail-Closed Behavior | Target PR |
|---|---|---|---|
| `S4-10` | Single-field mutation of `CriticReport v1` or `CriticReviewEnvelope v1` | Digest / Ed25519 verification fails (`W5-C10`) | `W5-S4-A` |
| `S4-11` | Single-field mutation of `VerificationAttestation v1` (`subject_digest`, `evidence_digest`, `verdict`, `verified_at`, `signature`) | Ed25519 / digest verification fails (`W5-C10`) | `W5-S4-B` |
| `S4-12` | `CriticReport` bound to mismatched `execution_id`, `project_id`, or `provenance_receipt_sha256` | Fail-closed reject | `W5-S4-A` / `B` |
| `S4-13` | Tampered `W5-S3` Receipt DAG or output artifact bytes passed to Critic or Verifier | Both Critic and Verifier fail closed independently (`W5-C10`) | `W5-S4-A` / `B` |
| `S4-14` | Non-monotonic timestamps (`reviewed_at < finished_at` or `verified_at < reviewed_at`) or expired `max_age_seconds` | Fail-closed reject | `W5-S4-A` / `B` |
| `S4-15` | `VERIFIED` attestation missing `provenance_receipt_sha256` or with `external_pin_verified=false` / `key_revoked=true` | Schema & runtime fail-closed reject | `W5-S4-B` |

### 7.3 Independent Critic Scientific & Semantic Checks (`S4-16` – `S4-21`)
| ID | Check | Required Fail-Closed Behavior | Target PR |
|---|---|---|---|
| `S4-16` | Failed execution (`execution_succeeded=False`, `TIMEOUT`, `exit_status != 0`) | Critic emits `REJECT`, never `APPROVE_FOR_VERIFICATION` | `W5-S4-A` |
| `S4-17` | Valid SHA-256 digest over output missing primary metric or containing `NaN`/`Infinity` | Critic records `protocol_findings` & rejects (`W5-C19`) | `W5-S4-A` |
| `S4-18` | Valid SHA-256 digest where `negative_control` (`shuffled_labels`) matches or beats primary model | Critic records `confounders` & emits `CHALLENGE`/`REJECT` (`W5-C19`) | `W5-S4-A` |
| `S4-19` | Primary metric below `ResearchTask.success_criteria` threshold or hypothesis claimed as `fact` | Critic records `overclaim_findings` & rejects (`W5-C15`, `W5-C19`) | `W5-S4-A` |
| `S4-20` | Out-of-distribution entity/domain or degenerate holdout support | Critic emits `ABSTAIN` (never `APPROVE_FOR_VERIFICATION`, `W5-C20`) | `W5-S4-A` |
| `S4-21` | `CriticReport` claims `APPROVE_FOR_VERIFICATION` while any finding list is non-empty | Schema & runtime fail-closed reject | `W5-S4-A` |

### 7.4 Verification Gate, Transitions, Task Evidence v2 & Isolation (`S4-22` – `S4-28`)
| ID | Check | Required Fail-Closed Behavior | Target PR |
|---|---|---|---|
| `S4-22` | Attempt to verify directly from `EXECUTED` without `CriticReport` (`EXECUTED → VERIFIED`) | Strictly forbidden (`PermissionError`) | `W5-S4-B` |
| `S4-23` | Critic recommends `CHALLENGE`, `REJECT`, or `ABSTAIN` | Verification Gate refuses `VERIFIED`; emits `REJECTED` / `T09` and preserves negative result | `W5-S4-B` |
| `S4-24` | Terminal `REJECTED` run re-submitted for `VERIFIED` (`REJECTED → VERIFIED`) | Strictly forbidden (`PermissionError`) | `W5-S4-B` |
| `S4-25` | Idempotent replay of identical `T07`/`T08`/`T09` vs. conflicting digest replay (`W5-C12`) | Identical replay returns stored decision (no duplicates); conflicting digest fails closed | `W5-S4-B` |
| `S4-26` | Opt-in `evidence_mode="v2"` with missing, stale, or wrong-job Task Evidence v2 context (`W5-C18`) | Fail closed (`REJECTED`), zero silent fallback to `v1`; default `v1` unaffected | `W5-S4-B` |
| `S4-27` | Authoritative UPKB (`0001–0006`) DB passed as review ledger or any attempt to auto-commit `PUBLISHED`/`PROMOTED` | Zero bytes modified; fail-closed `PermissionError`; `state_committed=False` | `W5-S4-B` |
| `S4-28` | End-to-end `W5-S1 → S2 → S3 → S4` verified run on real OS sandbox (Linux `bubblewrap` & Windows `AppContainer`) + live Git-blob `S4-01`–`S4-28` conformance report | Full verified `CriticReport v1` + `VerificationAttestation v1` (`state_committed=False`), `28/28` live isolated PASS | `W5-S4-B` |

---

## 8. Three-PR Sequential Delivery Plan for `W5-S4`

1. **`W5-S4-0` (This PR — Design & Security Freeze):** Documentation only (`docs/W5_S4_INDEPENDENT_CRITIC_AND_VERIFIER_SPEC_2026-12-24.md`); zero runtime code; independently audited and merged first.
2. **`W5-S4-A` (Independent Critic Engine & Signed `CriticReviewEnvelope`):** `W5S4TrustBundle`, deterministic semantic Critic (`CRITIC_CHK_01`–`CRITIC_CHK_07`), Ed25519 `CriticReviewEnvelope v1` signer/verifier, `T07` guard, and conformance tests for `S4-01`–`S4-21` (Critic side).
3. **`W5-S4-B` (Independent Verification Gate, Ephemeral Review Ledger & End-to-End `S4-01`–`S4-28` Conformance):** Ed25519 `VerificationAttestation v1` + `VerificationDecisionEnvelope v1`, `W5S4ReviewLedgerStore` (idempotency, terminal `REJECTED` immutability, authoritative UPKB isolation), optional `evidence_mode="v2"` gate (`W5-C18`), full `W5-S1 → S2 → S3 → S4` end-to-end tests on Linux + Windows, and live isolated `S4-01`–`S4-28` conformance matrix.
