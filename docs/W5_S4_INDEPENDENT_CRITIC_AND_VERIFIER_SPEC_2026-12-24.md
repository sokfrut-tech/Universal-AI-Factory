# W5-S4-0 — Independent Critic & Verification Gate: Design, Threat Model, and Security Freeze

**Status:** `W5_S4_0_DESIGN_AND_SECURITY_FREEZE / NO_RUNTIME_CODE / NOT_IMPLEMENTED / NOT_VERIFIED`  
**Date:** 2026-12-24  
**Baseline:** `main@8bb3ddfe4e3dfe14c9070612b0c6dd8d225f0f91` (after PR #73–#77 closing `W5-S3` with green post-merge CI `51594296184` + `51594784884`)  
**Parent Contract Freeze:** `docs/W5_S0_CONTRACT_FREEZE_2026-12-24.md`  
**Predecessor Execution Spec:** `docs/W5_S3_CONTROLLED_SANDBOX_EXECUTION_SPEC_2026-12-24.md`

---

## 1. Strict Scope Boundary of `W5-S4-0`

This document freezes the architecture, trust boundaries, multi-role identity & evaluator independence requirements, root-authenticated trust bundle model, cryptographic envelope contracts, direction-aware semantic review rules, verification gate vs. orchestrator `T07`/`T08`/`T09` boundaries, isolated persistent review ledger semantics, and 28 security/scientific acceptance criteria (`S4-01`–`S4-28`) for **W5-S4 (Independent Critic & Verification Gate)**.

**Explicitly excluded from `W5-S4-0`:**
- **ZERO** runtime Critic, Verification Gate, or review ledger code.
- **ZERO** modifications to frozen `UPKB/SCHEMA/w5/*.schema.json` (specifically `critic_report.schema.json` and `verification_attestation.schema.json` remain untouched with `additionalProperties: false`).
- **ZERO** modifications to `UPKB/tools/validate_w5_contracts.py`, `UPKB/SCHEMA/w5/state_transitions.json`, `W5-S1`, `W5-S2`, or `W5-S3`.
- **ZERO** new SQL migrations (`0001–0006` remain authoritative and unchanged), **ZERO** authoritative UPKB writes, and **ZERO** changes to `PipelineConfig.evidence_mode="v1"` default.

**Absolute prohibitions preserved across the entire `W5-S4` phase (even after `W5-S4-A` and `W5-S4-B` merge):**
- **NO** direct writes to authoritative UPKB SQL Core (`0001–0006`) or World Intelligence authoritative tables.
- **NO** `KnowledgeWriteProposal` publication (`T11`), **NO** `PUBLISHED` transition, and **NO** model promotion (`PROMOTED` — belongs strictly to `W5-S5` / `W5-S6`).
- **NO** direct state-machine commit by Critic or Verifier (`state_committed=False` — only the **Orchestrator** commits `T07`, `T08`, `T09` per frozen `UPKB/SCHEMA/w5/state_transitions.json`).
- **NO** skipping `CriticReport` (`EXECUTED → VERIFIED` is strictly forbidden per `state_transitions.json`).
- **NO** resurrecting a terminal `REJECTED` run (`REJECTED → VERIFIED` and `REJECTED → PUBLISHED` are strictly forbidden).

---

## 2. Multi-Role Trust Boundaries, Identity Format & Operational Independence

`W5-S4` extends the `W5-S3` three-role execution boundary to **full pairwise-disjoint role separation AND operational evaluator independence** across the research lifecycle (`W5-C07`, `W5-C08`, `W5-C09`):

| Role | Contract / Origin | Trust Boundary & Disjointness Requirement |
|---|---|---|
| **Author / Planner** (`author_id`, `created_by`) | `ResearchTask`, `HypothesisSet`, provenance receipt | Originates question/hypotheses; **NEVER** reviews or verifies its own outputs. |
| **Source Actors** (`source_actor_ids`, `source_ids`) | `EvidenceBundle` | Upstream evidence originators; **NEVER** act as Independent Critic or Verifier for claims derived from them. |
| **Authorizer** (`issued_by`) | `ExecutionAuthorization v1` (`W5-S3`) | Authorizes single-use sandbox run; distinct from Executor, Attestor, Critic, Verifier. |
| **Executor** (`executor_id`) | `ExecutionReceipt v1`, provenance receipt (`W5-S3`) | Executes allowlisted tool inside sandbox; **NEVER** self-reviews or self-certifies `VERIFIED` (`W5-C07`). |
| **Supervisor / Attestor** (`attestor_id`) | `ExecutionTelemetryEnvelope v2` (`W5-S3`) | Enforces OS sandbox and attests execution telemetry; distinct from Critic and Verifier. |
| **Provenance Issuer** (`issuer_agent_id`) | `factory.evidence-provenance-receipt v2` | Signs provenance link; distinct from Critic and Verifier. |
| **Independent Critic** (`reviewer_identity`) | `CriticReport v1` + `CriticReviewEnvelope v1` (`T07`) | Performs deterministic protocol, control, confounder, OOD, and overclaim review over independently re-verified `W5-S3` artifacts. MUST hold a pre-registered, externally pinned, non-revoked Ed25519 key (`agent_kind="critic"`, `trust_level="verified"`). |
| **Independent Verifier** (`verifier_agent_id`) | `VerificationAttestation v1` + `VerificationDecisionEnvelope v1` (`T08` / audit refusal) | Independently re-verifies BOTH the `W5-S3` Receipt DAG AND the signed Critic review, checks identity/key/policy independence, freshness, and optional Task Evidence v2 gate, and signs `VerificationAttestation v1`. MUST hold a pre-registered, externally pinned, non-revoked Ed25519 key (`agent_kind="verifier"`, `trust_level="verified"`). |

### 2.1 Strict Canonical Identity Format & Fail-Closed Disjointness Rules
Simple `strip().lower()` does NOT defend against Unicode confusables, zero-width characters, or normalization aliases. Therefore:
- **Canonical Agent ID Format (Fail-Closed):** Every agent identifier participating in `W5-S4` MUST strictly match ASCII regex `^[A-Za-z0-9][A-Za-z0-9._:-]{1,127}$` (zero non-ASCII characters, zero Unicode confusables, zero zero-width/control characters, zero leading/trailing or internal whitespace). Any identifier failing this regex is rejected immediately (`ValueError`/`PermissionError`).
- **Case-insensitive collision check:** Validated ASCII IDs are compared via `.lower()` so `Critic-1` and `critic-1` cannot bypass disjointness checks.
- **Placeholder prohibition:** Reserved placeholder strings (`W5-CRITIC-PENDING`, `TBD`, `UNKNOWN`, `PENDING`, `NONE`, `NULL`, case-insensitive) are strictly forbidden as `reviewer_identity` or `verifier_agent_id`.

1. **For `T07_EXECUTED_TO_CRITIC_REVIEWED` (Independent Critic):**
   - `reviewer_identity.lower()` MUST NOT appear in:
     `{author_id, created_by, issued_by, executor_id, attestor_id, provenance_issuer_id, recording_actor_id} ∪ source_actor_ids`.
   - `critic_pubkey` MUST NOT equal any pinned public key belonging to Authorizer, Executor, Attestor, Provenance Issuer, or Verifier (**zero cross-role key reuse**).
   - If `factory.evidence-provenance-receipt v2` recorded a non-placeholder `critic_id`, it MUST match `reviewer_identity` identically (preventing Critic substitution).
   - **Mandatory signed `T07` rule:** Although frozen `UPKB/SCHEMA/w5/state_transitions.json` lists `required_contract = factory.w5.critic-report` for `T07`, the Orchestrator MUST additionally require the matching Ed25519-signed `CriticReviewEnvelope v1` as mandatory cryptographic authentication for `T07`. An unsigned standalone `CriticReport v1` fails closed.
2. **For `T08_CRITIC_REVIEWED_TO_VERIFIED` (Independent Verifier):**
   - `verifier_agent_id.lower()` MUST NOT appear in:
     `{reviewer_identity, author_id, created_by, issued_by, executor_id, attestor_id, provenance_issuer_id, recording_actor_id} ∪ source_actor_ids` — verified across **BOTH** the signed provenance receipt **AND** `CriticReport` / `CriticReviewEnvelope` **AND** upstream `W5-S1`–`S3` contracts (and hash-chained `world_events` when present).
   - `verifier_pubkey` MUST NOT equal any pinned public key belonging to Authorizer, Executor, Attestor, Provenance Issuer, or Critic (**zero cross-role key reuse**).
   - **Pre-registration rule (no auto-creation):** Critic and Verifier MUST already be registered in the root-authenticated external `W5S4TrustBundle` (and, when a read-only `agents` registry snapshot is provided, MUST match `agent_kind='critic'` / `'verifier'` with `trust_level='verified'`). Neither is ever auto-registered on the fly.

### 2.2 Operational & Evaluator Independence Beyond IDs and Keys
Distinct IDs and distinct Ed25519 keys are **necessary but NOT sufficient** for genuine independence: if Critic shares the same mutable prompt, mutable code, or privileged control process as Planner/Executor, cryptographic separation alone can still repeat the creator's systematic errors. Therefore `W5-S4` mandates:

1. **Pinned, Immutable Critic Policy & Evaluator Identity:**
   - Every `CriticReviewEnvelope v1` MUST cryptographically bind:
     - `critic_policy_digest` (64-hex JCS SHA-256 of the frozen `CriticPolicy` — thresholds, `min_control_margin`, `min_holdout_samples`, allowed domains, check definitions);
     - `critic_code_revision` (40-hex Git SHA of the pinned Critic evaluator implementation);
     - `evaluator_kind` (`"deterministic_code_v1"` | `"independent_model_v1"`);
     - `evaluator_config_digest` (64-hex JCS SHA-256 of the immutable evaluator configuration/model/instruction bundle; for `W5-S4-A/B`, deterministic rule/code evaluator only — zero mutable prompts shared with Planner/Executor).
   - Verification Gate verifies that `critic_policy_digest`, `critic_code_revision`, and `evaluator_config_digest` match externally pinned expected digests authorized for Critic (failing closed on drift or tampering).
2. **Input & Rule Immutability / Read-Only Artifact Boundary:**
   - Author, Planner, and Executor have **ZERO** permission to mutate inputs, execution artifacts, or Critic policy once review begins (all inputs are content-addressed and bound by immutable `W5-S3` digests verified before and after review).
   - Critic and Verifier operate strictly **read-only** over all `W5-S1`–`S3` artifacts and staged/collected artifact bytes — neither has write permission to modify source datasets, execution outputs, or `W5-S3` receipts.
3. **Production Deployment vs. CI Trust-Tier Boundary (Explicit Disclosure):**

| Security Property | `trust_tier="ci_same_host_supervisor"` (Local / CI Conformance) | `trust_tier="isolated_privileged_service"` (Production Grade) |
|---|---|---|
| Cryptographic contract, JCS, signature & digest integrity | **Proven** | **Proven** |
| Role ID, key-disjointness, policy/evaluator digest pinning | **Proven** | **Proven** |
| Deterministic 7-check Critic semantics & fail-closed Gate logic | **Proven** | **Proven** |
| Separate OS/service privilege domains & HSM / constant-time signing isolation | **NOT proven** (shared runner OS user/process host) | **Required** (separate OS users/services + constant-time `cryptography` Ed25519 or isolated signing service; pure-Python Ed25519 forbidden) |
| Immunity against compromised shared host administrator | **NOT proven** (explicit residual risk) | **Required** (hardware/service isolation + external monotonic anti-rollback) |
| External monotonic anti-rollback for trust bundle & review ledger | **NOT proven** (`external_anti_rollback=False`) | **Required** (`external_anti_rollback=True` via external monotonic checkpoint/revocation service) |

---

## 3. Root-Authenticated `W5S4TrustBundle`, Cryptographic Canonicalization & Clock Model

### 3.1 RFC 8785 JCS + Domain Separation
All `W5-S4` signed objects reuse the frozen RFC 8785 JCS canonicalizer from `W5-S3-A` (`jcs_canonical_utf8`, rejecting duplicate keys, `NaN`, `Infinity`, non-JSON types) with explicit domain separation:
```text
signing_payload = domain_tag_utf8 + b"\x00" + sha256(jcs_canonical_utf8(unsigned_object)).digest()
```
where `unsigned_object` omits **only** `"signature"`:
- `factory.w5.s4-trust-bundle.v1`
- `factory.w5.critic-review-envelope.v1`
- `factory.w5.verification-attestation.v1`
- `factory.w5.verification-decision-envelope.v1`
- Public keys: `^[0-9a-f]{64}$`; signatures: `^[0-9a-f]{128}$`; `signature_algorithm == "Ed25519"`.
- **Canonical Key ID Derivation (Unified for BOTH Critic and Verifier):**
  - `critic_key_id = sha256(critic_pubkey_hex.encode("ascii")).hexdigest()` (`^[0-9a-f]{64}$`)
  - `verifier_key_id = sha256(verifier_pubkey_hex.encode("ascii")).hexdigest()` (`^[0-9a-f]{64}$`, matching frozen `verification_attestation.schema.json` pattern unambiguously)
  - Each 64-hex `key_id` maps to at most one exact Ed25519 public key in `W5S4TrustBundle`.

### 3.2 Root-Authenticated, Recursively Frozen `W5S4TrustBundle` & Anti-Rollback
`W5S4TrustBundle` composes with `W5-S3-A`'s `TrustBundle` (zero edits to `w5_execution_auth.py`) and enforces:
1. **Recursive Deep Immutability:** All nested dictionaries, lists, and sets MUST be defensively copied and recursively frozen at construction (`dict → MappingProxyType`, `list → tuple`, `set → frozenset`, plus `__slots__` and read-only `__setattr__`/`__delattr__`) so mutating caller-owned source dictionaries after construction cannot alter the trust bundle.
2. **Root Authentication of the Bundle Itself:**
   - Every `W5S4TrustBundle` carries a detached or embedded root Ed25519 signature (`trust_root_id`, `trust_root_key_id`, `signature`) verified against an externally configured `pinned_trust_root_pubkeys` root of trust (`factory.w5.s4-trust-bundle.v1`).
   - An unsigned or root-signature-invalid `W5S4TrustBundle` fails closed (`TRUST_ANCHOR_UNAUTHENTICATED`).
   - `trust_root_pubkey` MUST be distinct from every operational role key (Authorizer, Executor, Attestor, Provenance Issuer, Critic, Verifier).
3. **Cross-Role Key-Disjointness at Construction:** If any active public key appears in more than one role map, construction fails closed (`PermissionError`).
4. **Monotonic Versioning & Rollback Protection:**
   - Mandatory monotonic positive integers: `trust_bundle_epoch` (`int >= 1`) and `revocation_snapshot_seq` (`int >= 1`), alongside `trust_bundle_version`, `issued_at`, `expires_at`, `max_age_seconds`, and `revocation_snapshot_observed_at`.
   - `W5S4ReviewLedgerStore` tracks `(highest_seen_bundle_epoch, highest_seen_revocation_seq)`: loading any bundle with a lower epoch or lower revocation sequence fails closed (`TRUST_BUNDLE_ROLLBACK_DETECTED`).
   - **Atomic pre-sign freshness & revocation check:** Both Critic and Verification Gate MUST re-verify root signature, bundle freshness, revocation snapshot freshness, and key/report/attestation non-revocation **immediately before signing** `CriticReviewEnvelope v1` / `VerificationAttestation v1`.
   - **Unavailable revocation source / stale bundle:** Fail closed (`TRUST_ANCHOR_STALE_OR_UNAVAILABLE`); NEVER sign with stale or unavailable revocation data.
   - **Production vs. CI anti-rollback boundary:** Local SQLite monotonicity with `external_anti_rollback=False` is explicitly disclosed as CI/local-only and is **NOT** sufficient for production, which requires an external monotonic anti-rollback checkpoint / revocation service (`external_anti_rollback=True`).

### 3.3 Authoritative Clock Sources, Skew Bounds & `W5-S0` Alignment
- **Exact `W5-S0` Section 4.3 inheritance:** `W5-S0` Section 4.3 establishes timezone-aware ISO-8601 UTC/offset timestamps, `observed_time <= verified_at`, maximum attestation age (`max_attestation_age_s`, default `86400s`), and maximum future skew (`max_future_skew_s`, default `300s`).
- **New `W5-S4` causal ordering & distributed clock-skew rule:** `W5-S4` introduces an explicit causal ordering across components with a bounded cross-domain skew tolerance `max_cross_domain_clock_skew_s` (configurable policy parameter; default `0.0s` in single-host CI and bounded `<= 5.0s` in distributed production):
  - `execution.started_at <= execution.finished_at` (same Supervisor domain, `0s` tolerance);
  - `critic_report.reviewed_at + max_cross_domain_clock_skew_s >= execution.finished_at`;
  - `attestation.verified_at + max_cross_domain_clock_skew_s >= critic_report.reviewed_at`;
  - **Optional `attestation.max_age_seconds` handling (strictly honoring frozen `verification_attestation.schema.json` where `max_age_seconds` is optional):**
    - When `attestation.max_age_seconds` is present (must be positive finite non-`bool` number): `effective_max_age_s = min(attestation.max_age_seconds, policy.max_attestation_age_s)`;
    - When `attestation.max_age_seconds` is absent: `effective_max_age_s = policy.max_attestation_age_s` (mandatory policy ceiling, default `86400s`);
    - Freshness bounds: `(gate_now - attestation.verified_at) <= effective_max_age_s` and `(attestation.verified_at - gate_now) <= policy.max_future_skew_s`;
    - Newly signed `W5-S4` attestations populate `max_age_seconds = policy.max_attestation_age_s`, while verifiers accept schema-valid attestations without `max_age_seconds` under `policy.max_attestation_age_s`;
  - `revocation_check.checked_at` within freshness bounds (`<= gate_now + max_future_skew_s` and `(gate_now - checked_at) <= trust_bundle.max_age_seconds`).
- **Authoritative clock source per component (zero caller spoofing):**
  - `started_at`, `finished_at` → Supervisor/Attestor's trusted clock (attested inside signed `ExecutionTelemetryEnvelope v2`).
  - `reviewed_at` → Independent Critic's own trusted `self._clock()`.
  - `verified_at`, `revocation_check.checked_at`, `decided_at` → Independent Verifier's own trusted `self._clock()`.
  - Public methods (`IndependentCritic.review_execution(...)`, `VerificationGate.verify_reviewed_execution(...)`) MUST **NOT** accept caller-supplied `reference_time`, `reviewed_at`, or `verified_at` override arguments (only constructor-injected `clock` for deterministic tests, where production always binds trusted system UTC clock `_utc_now_iso`).
  - A timestamp inside an untrusted or unverified payload is **NEVER** treated as proof of real wall-clock time; every freshness check compares against the verifying component's own trusted `self._clock()`.
  - **Clock regression & clock failure (fail-closed):** If `self._clock()` raises, returns an unparseable/naive string, or regresses earlier than a previously observed reading within the same component (`t2 < t1`), the component MUST abort fail-closed (`PermissionError("clock_regression")` / `RuntimeError("trusted_clock_unavailable")`) and refuse to sign!

---

## 4. Frozen Contracts & Companion Envelopes (Zero Edits to `UPKB/SCHEMA/w5/`)

All `W5-S4` contracts enforce recursive `additionalProperties: false`, timezone-aware RFC 3339 UTC timestamps, 64-hex lowercase digests, and strict non-`bool` numeric checks.

### 4.1 Frozen `CriticReport v1` + Mandatory Companion `CriticReviewEnvelope v1`
- **Frozen `CriticReport v1` (`UPKB/SCHEMA/w5/critic_report.schema.json`, untouched):**
  Must pass `UPKB/tools/validate_w5_contracts.py::require_valid_w5_contract(...)`. Contains `critic_report_id`, `execution_id`, `project_id`, `reviewer_identity`, `protocol_findings`, `confounders`, `overclaim_findings`, `recommendation` (`APPROVE_FOR_VERIFICATION` | `CHALLENGE` | `REJECT` | `ABSTAIN`), `reviewed_at`.
  - Frozen schema invariant: `recommendation == "APPROVE_FOR_VERIFICATION"` is invalid unless ALL three finding lists are empty (`[]`).
- **Companion `CriticReviewEnvelope v1` (`factory.w5.critic-review-envelope@1`, mandatory for `T07` authentication):**
  All fields required (`additionalProperties: false`):
  - `contract` (`"factory.w5.critic-review-envelope"`), `contract_version` (`1`), `envelope_id`
  - `project_id`, `research_task_id`, `hypothesis_id`, `experiment_id`, `execution_id`, `critic_report_id`
  - `critic_report_jcs_sha256` (`sha256(jcs_canonical_utf8(critic_report))`), `critic_report_canonical_sha256` (`canonical_contract_digest(critic_report)`)
  - Upstream immutable bindings: `experiment_spec_digest`, `protocol_digest`, `evidence_bundle_digest`, `execution_receipt_digest`, `provenance_receipt_sha256`, `telemetry_envelope_digest`, `input_digest`, `output_digest`
  - Evaluator & policy provenance bindings: `critic_policy_digest` (64-hex), `critic_code_revision` (40-hex), `evaluator_kind`, `evaluator_config_digest` (64-hex)
  - `reviewer_identity`, `recommendation` (MUST match `critic_report.recommendation`), `reviewed_at` (MUST match `critic_report.reviewed_at`)
  - **Strict complete 7-check attestation (zero partial checks):**
    - `checks_executed`: MUST equal the **exact** sorted 7-element list of all canonical IDs `["CRITIC_CHK_01_S3_DAG", "CRITIC_CHK_02_EXECUTION_OUTCOME", "CRITIC_CHK_03_PROTOCOL_METRICS", "CRITIC_CHK_04_CONTROLS", "CRITIC_CHK_05_CONFOUNDERS", "CRITIC_CHK_06_OOD_SUPPORT", "CRITIC_CHK_07_OVERCLAIM"]` (no duplicates, no omissions, no unknown check IDs).
    - `check_results`: closed mapping containing **every** one of the 7 canonical check IDs mapped strictly to `"PASS"` | `"FAIL"` | `"ABSTAIN"`.
    - `failed_check_ids`: exact sorted list of check IDs whose result in `check_results` is `"FAIL"`.
    - `abstained_check_ids`: exact sorted list of check IDs whose result in `check_results` is `"ABSTAIN"`.
    - Consistency invariant: `recommendation == "APPROVE_FOR_VERIFICATION"` is permitted **ONLY** when all 7 checks have result `"PASS"` (`failed_check_ids == []`, `abstained_check_ids == []`, and all 3 finding lists in `CriticReport` are empty).
  - `negative_control_evaluated` (`bool`), `out_of_distribution_detected` (`bool`)
  - `trust_tier` (`"ci_same_host_supervisor"` | `"isolated_privileged_service"`), `external_anti_rollback` (`bool`)
  - `trust_bundle_version`, `trust_bundle_epoch`, `revocation_snapshot_seq`
  - `signature_algorithm` (`"Ed25519"`), `critic_key_id` (64-hex), `signature` (128-hex lowercase Ed25519 signature over `factory.w5.critic-review-envelope.v1\x00 + sha256(jcs(unsigned))`).

### 4.2 Frozen `VerificationAttestation v1` + Companion `VerificationDecisionEnvelope v1`
- **Frozen `VerificationAttestation v1` (`UPKB/SCHEMA/w5/verification_attestation.schema.json`, untouched):**
  Must pass `require_valid_w5_contract(...)`.
  - **Deterministic `subject_digest`** (independently recomputed by every consumer):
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
  - **Deterministic `evidence_digest`** (independently recomputed by every consumer):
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
  - **`verifier_key_id`:** Strictly 64-char lowercase hex `sha256(verifier_pubkey_hex.encode("ascii")).hexdigest()`.
  - **Signature:** 128-char lowercase hex Ed25519 signature over `factory.w5.verification-attestation.v1\x00 + sha256(jcs_canonical_utf8(unsigned_attestation))`.
  - **Frozen `VERIFIED` rule:** `verdict == "VERIFIED"` REQUIRES `provenance_receipt_sha256` present, `revocation_check.external_pin_verified == true`, and `revocation_check.key_revoked == false`.
- **Companion `VerificationDecisionEnvelope v1` (`factory.w5.verification-decision-envelope@1`):**
  Records auditable decision metadata without modifying frozen `verification_attestation.schema.json` (emitted **ONLY** when the Verifier's own `W5S4TrustBundle`, root signature, monotonic watermarks, trusted clock, and Verifier key are valid and non-revoked; NEVER emitted on unauthenticated local refusals — see Section 6.1 Case 3B):
  - `verdict`: `"VERIFIED"` (iff `VERIFIED_PROPOSAL`) | `"REJECTED"` (iff `NON_VERIFICATION_AUDIT`) | `"REFUSED"` (iff authenticated `OPERATIONAL_VERIFICATION_REFUSAL` — never overloading `"REJECTED"` for operational/integrity refusals!)
  - `attestation_id`, `attestation_jcs_sha256`: required non-empty strings referencing `VerificationAttestation v1` when `decision_kind` is `"VERIFIED_PROPOSAL"` or `"NON_VERIFICATION_AUDIT"`; strictly `null` when `decision_kind == "OPERATIONAL_VERIFICATION_REFUSAL"` (no `VerificationAttestation v1` is emitted on operational refusal)
  - `decision_kind`: `"VERIFIED_PROPOSAL"` | `"NON_VERIFICATION_AUDIT"` | `"OPERATIONAL_VERIFICATION_REFUSAL"`
  - `epistemic_outcome`: `"VERIFIED"` | `"SCIENTIFIC_REJECT"` | `"SCIENTIFIC_CHALLENGE"` | `"SCIENTIFIC_ABSTAIN"` | `"UNINTERPRETABLE_OPERATIONAL_REFUSAL"`
  - `critic_recommendation`: copied verbatim from `CriticReport.recommendation`, or `null` on pre-critic operational refusal
  - `proposed_transition`: `"T08_CRITIC_REVIEWED_TO_VERIFIED"` | `"NONE_ORCHESTRATOR_T09_VIA_CRITIC_REPORT"` | `"NONE_VERIFICATION_REFUSED"`
  - `state_committed` (`const false`)
  - `identity_disjointness_proof` (exact canonical role map verified pairwise disjoint + key-disjointness boolean + Critic policy/evaluator digests verified; `null` if refused before identity check)
  - `evidence_mode` (`"v1"` default | `"v2"` opt-in), `task_evidence_v2_checked` (`bool`), `rejection_reasons` (non-empty list iff `verdict != "VERIFIED"`, empty iff `verdict == "VERIFIED"`)
  - `trust_bundle_version`, `trust_bundle_epoch`, `revocation_snapshot_seq`
  - `trust_tier`, `external_anti_rollback` (`bool`), `decided_at`, `verifier_agent_id`, `verifier_key_id`, `signature_algorithm`, `signature`.

---

## 5. Mandatory Independent Critic Checks (`CRITIC_CHK_01`–`07`) & Technical vs. Scientific Boundary

A valid SHA-256 digest proves byte identity only — **never** scientific validity (`W5-C19`). `W5-S4` enforces a strict boundary between **pre-review technical/integrity refusals** (non-interpretable execution — NO scientific rejection emitted!) and **scientific review outcomes** (`CriticReport v1` emitted ONLY for intact, completed executions):

### 5.1 Pre-Review Integrity & Executability Gate (`CRITIC_CHK_01`–`02` → `CRITIC_REVIEW_REFUSED`)
Before evaluating scientific claims, the Independent Critic MUST verify both pre-review gates:
1. **`CRITIC_CHK_01_S3_DAG` (Upstream S3 Receipt DAG Re-Verification):**
   Independently runs `verify_execution_receipt_dag(...)` against expected `W5-S1`/`W5-S2`/`W5-S3` anchors AND staged input + collected output artifact bytes (`VerifiedArtifactBundle`).
   - **On failure (corrupted/tampered DAG, invalid signature, digest mismatch, stale/invalid `W5S4TrustBundle`, identity/key collision, or clock regression):** Critic aborts fail-closed with **`CRITIC_REVIEW_REFUSED` (`PermissionError`)** and emits **NO `CriticReport v1`** and **NO `T07`/`T09` transition**, so integrity/operational failures NEVER masquerade as scientific falsification!
2. **`CRITIC_CHK_02_EXECUTION_OUTCOME` (Completed Execution Precondition):**
   Verifies `telemetry.execution_succeeded is True` AND `execution_receipt.exit_status == 0` AND `telemetry.termination_reason == "COMPLETED"`.
   - **On failure (`TIMEOUT`, `CRASH`, `CANCELLED`, `RESOURCE_LIMIT_EXCEEDED`, `SUPERVISOR_ABORTED`, `SANDBOX_UNAVAILABLE`, or `exit_status != 0`):** The sandbox did not produce an interpretable scientific result. Critic aborts fail-closed with **`CRITIC_REVIEW_REFUSED` (`PermissionError("non_interpretable_execution")`)** — NEVER emitting `APPROVE_FOR_VERIFICATION` and NEVER falsely recording a crashed/timed-out run as scientific rejection of the hypothesis! (The failed run remains `BURNED` in `W5-S3`'s `ExecutionLedgerStore`; re-running requires a fresh authorized `W5-S3` execution.)

Only when **BOTH** `CRITIC_CHK_01_S3_DAG == "PASS"` AND `CRITIC_CHK_02_EXECUTION_OUTCOME == "PASS"` does Critic proceed to scientific checks `CRITIC_CHK_03`–`07` and emit a signed `CriticReport v1` + `CriticReviewEnvelope v1`.

### 5.2 Scientific & Semantic Review Checks (`CRITIC_CHK_03`–`07`)
3. **`CRITIC_CHK_03_PROTOCOL_METRICS` (Protocol, Structured Output Contract & Pre-Declared Metric Compliance):**
   Verifies execution output conforms to the closed structured output contract **`ExperimentMetricsOutput v1` (`factory.w5.experiment-metrics-output@1`, `additionalProperties: false`, zero edits to frozen `experiment_spec.schema.json`)**:
   - `metrics`: sorted list of `{metric_id, name, unit, value}` matching `ExperimentSpec.metrics[]` 1-to-1 (exact `metric_id`, `name`, and `unit`; **unique `name` across all metrics**; **at least one metric MUST have `primary=true`** (`len(primary_metrics) >= 1`); zero duplicates; every metric present and finite — rejecting `NaN`, `Infinity`, `bool`, missing fields);
   - `control_observations`: sorted list of `{control_id, metric_id, unit, observed_value}` (finite non-`bool` numbers, zero duplicate `(control_id, metric_id)` pairs, zero dangling `control_id` or `metric_id`);
   - Executed `seed`, `tool_id`, `version`, `code_revision`, and `dataset_fingerprint` match `ExperimentSpec` & `ExecutionBindingManifest`. Failure (including `len(primary_metrics) == 0`) → `"FAIL"`, adds `protocol_findings`.
4. **`CRITIC_CHK_04_CONTROLS` (Mandatory Non-Empty Negative Control, Deterministic Bindings & Direction-Aware Sanity, `W5-C19`):**
   - **Non-empty `negative_control` and non-empty `primary=true` metric requirements (zero vacuous pass):** Although frozen `experiment_spec.schema.json` requires only `controls` and `metrics` non-empty, `W5-S4` mandates BOTH `len(primary_metrics) >= 1` AND `len(negative_controls) >= 1` (`control_kind == "negative_control"`) under default `CriticPolicy` (`allow_missing_negative_control_for_design_types = frozenset()` — zero exceptions by default; any exception may ONLY be pre-declared in immutable `CriticPolicy` before execution, NEVER granted post-hoc by Critic). Missing `primary=true` metrics OR missing `negative_control` under default policy → `CRITIC_CHK_04_CONTROLS = "FAIL"` (`protocol_findings`, recommendation `"REJECT"`), preventing any vacuous pass over an empty `(negative_control, primary_metric)` set! Additionally, EVERY control declared in `ExperimentSpec.controls[]` (including `baseline_control` / other kinds) MUST have finite observed values in `control_observations`.
   - **Deterministic `control_id → metric_id → observed_value` binding (zero ambiguity with multiple controls/metrics):**
     Every `control` declared in `ExperimentSpec.controls[]` with `control_kind == "negative_control"` MUST have an explicit, unique `{control_id, metric_id, unit, observed_value}` entry in `ExperimentMetricsOutput.control_observations` for every `primary=true` metric in `ExperimentSpec.metrics[]`, with `unit == ExperimentSpec.metrics[metric_id].unit`. Missing, duplicate, ambiguous, dangling, or unit-mismatched bindings → `"FAIL"` (`protocol_findings`).
   - **Deterministic bidirectional `ResearchTask.success_criteria[].metric ↔ ExperimentSpec.metrics[primary=true].name → metric_id` binding (zero post-hoc direction choice & zero unverified criteria):**
     - Each `ResearchTask.success_criteria[]` entry binds to `ExperimentSpec.metrics[].metric_id` strictly via **exact string equality** `criterion.metric == metric.name` (requiring unique `metric.name` across `ExperimentSpec.metrics[]`).
     - **Bidirectional primary-metric invariant (fail-closed):**
       1. *Forward:* EVERY `primary=true` metric in `ExperimentSpec.metrics[]` MUST match at least one `ResearchTask.success_criteria[]` entry;
       2. *Reverse:* EVERY `ResearchTask.success_criteria[]` entry MUST match a metric in `ExperimentSpec.metrics[]` whose `primary` flag is strictly **`true`** (`primary == true`)!
       Any unmapped `primary=true` metric, any dangling `criterion.metric`, or any `criterion.metric` pointing to a secondary (`primary == false`) metric → `"FAIL"` (`protocol_findings`).
     - **Multiple criteria targeting the same primary metric:** Permitted ONLY if all criteria for that `metric.name` share the **exact same `direction`** (`gte` vs `lte` vs `eq`) AND (for `direction == "eq"`) the **exact same `threshold`** target. Conflicting directions (e.g., `gte` and `lte` on one metric) or multiple `eq` criteria with differing targets → `"FAIL"` (`protocol_findings`). When valid, `CRITIC_CHK_07_OVERCLAIM` evaluates ALL matching criteria conjunctively (`AND`: every criterion's threshold must pass). Critic is strictly forbidden from inferring or choosing direction after observing outputs.
   - **Signed directional gain over `negative_control` (in exact `ExperimentSpec.metrics[].unit`):**
     - `direction == "gte"` (`maximize`, e.g. accuracy/F1): `directional_gain = primary_metric - negative_control_metric`
     - `direction == "lte"` (`minimize`, e.g. loss/Brier/error rate): `directional_gain = negative_control_metric - primary_metric`
     - `direction == "eq"` (target-equality metric with unique pre-declared `target = success_criterion.threshold`): `directional_gain = abs(negative_control_metric - target) - abs(primary_metric - target)` (positive iff primary is strictly closer to `target` than the negative control, in the metric's exact `unit`)
   - Check passes **ONLY** when `len(negative_controls) >= 1` (unless explicitly exempted by pre-declared `CriticPolicy`) AND EVERY `(negative_control, primary_metric)` pair satisfies `directional_gain > min_control_margin` (where `min_control_margin >= 0` is pre-declared in `CriticPolicy` in the metric's exact declared `unit`). Otherwise → `"FAIL"`, adds `confounders` finding (`CHALLENGE` or `REJECT`).
5. **`CRITIC_CHK_05_CONFOUNDERS` (Confounder, Leakage & Independence-Group Checks):**
   Checks for split leakage indicators, insufficient holdout sample support (`holdout_n < policy.min_holdout_samples`), single-independence-group corroboration violations when policy requires `>= 2` independent groups (`EvidenceBundle.independence_groups`), and causal design consistency (observational design cannot support interventional causal claims). Violation → `"FAIL"`, adds `confounders` finding.
6. **`CRITIC_CHK_06_OOD_SUPPORT` (Out-of-Distribution & Domain Support Gate, `W5-C20`):**
   Verifies target domains/entities/evaluation slice lie inside `ResearchTask.scope.domains` and declared evaluation support (non-degenerate class support in holdout, `out_of_distribution == False`). If OOD or unsupported → result `"ABSTAIN"` (sets `out_of_distribution_detected=True` and records explicit abstention explanation).
7. **`CRITIC_CHK_07_OVERCLAIM` (Overclaim & Pre-Declared Threshold Audit across `gte`/`lte`/`eq`, `W5-C15`, `W5-C19`):**
   Compares observed primary metric against every pre-declared `ResearchTask.success_criteria`:
   - `direction == "gte"`: pass iff `observed >= threshold`;
   - `direction == "lte"`: pass iff `observed <= threshold`;
   - `direction == "eq"`: pass iff `abs(observed - threshold) <= policy.eq_tolerance` (where `policy.eq_tolerance >= 0.0` is a pre-declared finite non-`bool` tolerance in `CriticPolicy` in the metric's exact `unit`, defaulting to `0.0` exact equality unless explicitly configured);
   - Failing any pre-declared threshold → `"FAIL"`, adds `overclaim_findings` (`REJECT`, preserving negative result).
   - Attempting to claim an unverified/inferred hypothesis as `fact` or exceeding supported scope → `"FAIL"`, adds `overclaim_findings` (`CHALLENGE`/`REJECT`).

### 5.3 Deterministic Recommendation & Distinct Epistemic Semantics (`REJECT` vs. `CHALLENGE` vs. `ABSTAIN`)
- **Any check in `CRITIC_CHK_03`–`07` == `"FAIL"`:** `recommendation` MUST be `"REJECT"` (protocol/metric/threshold failure) or `"CHALLENGE"` (confounder/control/overclaim challenge requiring further analysis per policy); NEVER `"APPROVE_FOR_VERIFICATION"`.
- **Zero `"FAIL"` AND at least one `"ABSTAIN"` (e.g., OOD):** `recommendation` MUST be `"ABSTAIN"`.
- **ALL 7 checks == `"PASS"` AND all 3 finding lists empty:** `recommendation == "APPROVE_FOR_VERIFICATION"`.
- **Crucial Distinction — Workflow Terminal State (`REJECTED`) vs. Epistemic Meaning:**
  Frozen `UPKB/SCHEMA/w5/state_transitions.json` is NOT modified and provides only two transitions out of `CRITIC_REVIEWED`: `T08` (`VERIFIED`) and `T09` (`REJECTED`). Therefore:
  1. `REJECTED` in the workflow state machine strictly means **"this specific execution instance is closed without achieving `VERIFIED`"**, and does **NOT** assert that the underlying hypothesis is scientifically false!
  2. The three non-approving Critic recommendations retain **distinct epistemic meanings** that are explicitly stored and preserved separately in `W5S4ReviewLedgerStore` and `VerificationDecisionEnvelope v1` (never collapsed or lost during `T09`):
     - `REJECT` (`epistemic_outcome="SCIENTIFIC_REJECT"`): negative evaluation result against protocol/pre-declared thresholds;
     - `CHALLENGE` (`epistemic_outcome="SCIENTIFIC_CHALLENGE"`): disputed result with confounders/controls requiring additional investigation;
     - `ABSTAIN` (`epistemic_outcome="SCIENTIFIC_ABSTAIN"`): OOD or insufficient support to draw any conclusion (neither true nor false).
  3. Re-evaluating after `CHALLENGE` or `ABSTAIN` (e.g., with expanded domain support or stronger controls) ALWAYS requires a brand-new `ExperimentSpec`, fresh `ExecutionAuthorization v1`, and new `execution_id` (the prior execution instance stays closed in terminal workflow state `REJECTED` and can never be retroactively marked `VERIFIED`).

---

## 6. Verification Gate, `T07`/`T08`/`T09` Orchestrator Boundary, Task Evidence v2 & Review Ledger

### 6.1 Clean Separation: Critic (`T07`) vs. Verification Gate (`T08` / Audit Refusal) vs. Orchestrator (`T09`)
Strictly honoring frozen `UPKB/SCHEMA/w5/state_transitions.json` (`T09_CRITIC_REVIEWED_TO_REJECTED` has `required_contract = factory.w5.critic-report`):

1. **Critic (`T07` proposal):** Emits `CriticReport v1` + mandatory signed `CriticReviewEnvelope v1` (ONLY when `CRITIC_CHK_01` and `CRITIC_CHK_02` pass; otherwise fails closed with `CRITIC_REVIEW_REFUSED`). Orchestrator verifies both before committing `T07_EXECUTED_TO_CRITIC_REVIEWED`.
2. **Verification Gate — Four Mutually Exclusive Outcomes (NEVER conflating trust-anchor failure, operational refusal, non-verification audit, and scientific falsity!):**
   - **Outcome 1 — `VERIFIED` (`T08` proposal):** Emitted ONLY when the Verifier's trust anchor/clock/key are valid AND ALL Gate checks pass AND `CriticReport.recommendation == "APPROVE_FOR_VERIFICATION"` (7/7 checks `"PASS"`, 0 findings). Gate signs `VerificationAttestation v1 (verdict="VERIFIED")` + `VerificationDecisionEnvelope v1 (verdict="VERIFIED", decision_kind="VERIFIED_PROPOSAL", epistemic_outcome="VERIFIED", proposed_transition="T08_CRITIC_REVIEWED_TO_VERIFIED", state_committed=False)`. Orchestrator independently validates both before committing `T08`.
   - **Outcome 2 — Non-Verification Audit (`CriticReport.recommendation` in `{"CHALLENGE", "REJECT", "ABSTAIN"}`):** Applies when Verifier trust anchor/clock/key and upstream S3/Critic cryptography are all valid, but Critic did not approve. Gate refuses `VERIFIED` and emits a signed `VerificationAttestation v1 (verdict="REJECTED")` + `VerificationDecisionEnvelope v1 (verdict="REJECTED", decision_kind="NON_VERIFICATION_AUDIT", epistemic_outcome="SCIENTIFIC_REJECT"|"SCIENTIFIC_CHALLENGE"|"SCIENTIFIC_ABSTAIN", critic_recommendation=<verbatim>, proposed_transition="NONE_ORCHESTRATOR_T09_VIA_CRITIC_REPORT", state_committed=False)` strictly as an **audit attestation proving this execution cannot be certified `VERIFIED`** (NOT asserting scientific falsity for `CHALLENGE`/`ABSTAIN`). Gate does **NOT** substitute `VerificationAttestation` for `CriticReport` in `T09`: **ONLY the Orchestrator** executes `T09_CRITIC_REVIEWED_TO_REJECTED` using the frozen required contract `CriticReport v1` (`factory.w5.critic-report`) + signed `CriticReviewEnvelope v1`, preserving the exact `critic_recommendation` separately in the append-only ledger.
   - **Outcome 3A — Authenticated Operational Refusal (`OPERATIONAL_VERIFICATION_REFUSAL`):** Applies **ONLY** when the Verifier's own `W5S4TrustBundle`, root signature, monotonic watermarks, trusted clock, and Verifier key are valid and non-revoked, **but** an upstream/input verification fails (tampered S3 DAG, failed/incomplete execution, invalid Critic signature, identity/key collision, incomplete 7-check set, or unavailable/stale opt-in Task Evidence v2 context). Gate emits **NO `VerificationAttestation v1`** (never overloading `verdict="REJECTED"`) and emits ONLY a signed `VerificationDecisionEnvelope v1 (attestation_id=null, attestation_jcs_sha256=null, verdict="REFUSED", decision_kind="OPERATIONAL_VERIFICATION_REFUSAL", epistemic_outcome="UNINTERPRETABLE_OPERATIONAL_REFUSAL", proposed_transition="NONE_VERIFICATION_REFUSED", state_committed=False)`.
   - **Outcome 3B — Unauthenticated Local Refusal (`UNAUTHENTICATED_LOCAL_REFUSAL`):** Applies whenever trust in the Verifier itself, its key, its `W5S4TrustBundle`, its revocation snapshot, or its trusted clock cannot be established (missing/unsigned/expired/stale/rolled-back `W5S4TrustBundle`, unpinned/revoked Verifier key, unavailable revocation source, or clock regression/failure). Gate **MUST abort locally (`PermissionError` / `RuntimeError`) and emit ZERO signed artifacts — NO `VerificationAttestation v1` and NO signed `VerificationDecisionEnvelope v1`** (refusing to fabricate a cryptographic attestation with an untrusted/unverified signing context!).

### 6.2 Mandatory Verification Gate Checks
Before emitting `VERIFIED`, the Verification Gate independently checks ALL of the following:
1. Root-authenticated `W5S4TrustBundle` signature, monotonic epoch/revocation sequence, freshness, and cross-role key disjointness (strictly via trusted Gate clock `self._clock()` — re-verified immediately before signing).
2. Complete `W5-S3` acyclic Receipt DAG (`verify_execution_receipt_dag`) against independent `W5-S1`/`W5-S2`/`W5-S3` anchors AND actual artifact bytes (`VerifiedArtifactBundle`).
3. `CriticReport v1` passes frozen `require_valid_w5_contract(...)`; `CriticReviewEnvelope v1` Ed25519 signature verifies against externally pinned non-revoked Critic key (`critic_key_id`); all upstream digests, `execution_id`, `project_id`, `critic_policy_digest`, `critic_code_revision`, and `evaluator_config_digest` match expected values.
4. Complete 7-of-7 `checks_executed` and `check_results` verification: ALL 7 canonical checks present with result `"PASS"`, `failed_check_ids == []`, `abstained_check_ids == []`, `out_of_distribution_detected == False`, `CriticReport.recommendation == "APPROVE_FOR_VERIFICATION"`, and all 3 finding lists empty.
5. Full pairwise identity separation and public-key disjointness across ALL roles.
6. Causal timestamp ordering (within `max_cross_domain_clock_skew_s`) and freshness bounds against trusted `self._clock()`.
7. **Optional Task Evidence v2 Gate (`W5-C18`):**
   - Default `evidence_mode == "v1"`: offline mode; requires zero external CI context and leaves `v1` default completely untouched.
   - Opt-in `evidence_mode == "v2"`: requires a verified `TaskEvidenceV2Context` matching expected repo, commit SHA, trusted source workflow/job ID, and positive-finite `max_context_age_seconds` (checked strictly against `self._clock()`). Missing, stale, forged, or wrong-job context → fail-closed operational refusal (`VERIFICATION_REFUSED`, **ZERO** silent fallback to `v1`).

### 6.3 Persistent Isolated Review Ledger (`W5S4ReviewLedgerStore`, Non-Authoritative)
*(Named `W5S4ReviewLedgerStore` — explicitly persistent and non-authoritative, strictly separate from authoritative UPKB SQL Core `0001–0006`.)*
- Persistent SQLite database (`WAL` + `synchronous=FULL` + `BEGIN IMMEDIATE`).
- **Atomic Same-File-Identity TOCTOU & Authoritative DB Protection:** Path-only pre-checks cannot eliminate check-then-open races. Therefore `W5S4ReviewLedgerStore` MUST:
  1. Reject symlinks / NTFS junctions / reparse points along the target path and parent directory (`O_NOFOLLOW` + `fstat` `(st_dev, st_ino)` on POSIX; `CreateFileW(FILE_FLAG_OPEN_REPARSE_POINT)` + `GetFileInformationByHandle` `(dwVolumeSerialNumber, nFileIndexHigh, nFileIndexLow)` on Windows), creating missing files atomically with `O_CREAT | O_EXCL | O_NOFOLLOW` (POSIX) or `CREATE_NEW` + reparse check (Windows);
  2. Inspect `sqlite_master` **on the exact open SQLite connection itself** inside `BEGIN IMMEDIATE` (before running ANY `CREATE TABLE` DDL!) and abort fail-closed (`PermissionError`, zero writes, zero DDL) if ANY authoritative UPKB (`0001–0006`) or World Intelligence table (`projects`, `research`, `sources`, `claims`, `evidence`, `world_assertions`, `world_events`, etc.) exists in that open DB;
  3. Verify post-open file identity (`PRAGMA database_list` + `stat`/`GetFileInformationByHandle` matching the exact verified `(dev, ino)` / `(volume_serial, file_index)`).
- Stores append-only `w5_s4_critic_reviews`, `w5_s4_verification_decisions`, `w5_s4_idempotency_keys` (matching `state_transitions.json` keys for `T07`, `T08`, `T09`), and monotonic `w5_s4_trust_watermarks(highest_bundle_epoch, highest_revocation_seq)`.
- **Idempotent replay (`W5-C12`):** Identical `(idempotency_key, canonical_digest)` replay returns the existing stored decision with zero duplicate rows; replaying the same `idempotency_key` with a **different** digest fails closed (`PermissionError`).
- **Terminal `REJECTED` immutability:** Once an `execution_id` is recorded as terminal `REJECTED` (`T09`), any attempt to emit `VERIFIED` (`T08`) for that `execution_id` fails closed (`PermissionError`), while preserving the negative/abstained result in the append-only ledger.

---

## 7. Security & Scientific Acceptance Matrix (`S4-01` – `S4-28`)

Every conformance test for `S4-01`–`S4-28` MUST execute live from committed Git `HEAD` blobs in per-node isolated `python -B` subprocesses (reusing the verified `W5-S3-D` clean-worktree `git archive <HEAD>` conformance harness) and emit structured evidence records.

### 7.1 Identity, Operational Independence & Trust Anchors (`S4-01` – `S4-09`)
| ID | Check | Required Fail-Closed Behavior | Target PR |
|---|---|---|---|
| `S4-01` | Valid root-signed `W5S4TrustBundle` + distinct Critic & Verifier keys + pinned Critic policy/evaluator digests | Review & verification accepted | `W5-S4-A` / `B` |
| `S4-02` | Critic identity collides with Executor/Author/Authorizer/Attestor/Issuer/Source OR non-ASCII/Unicode confusable/case-alias ID | Fail-closed reject (`W5-C08`) | `W5-S4-A` |
| `S4-03` | Verifier identity collides with Critic/Executor/Author/Authorizer/Attestor/Issuer/Recording Actor/Source | Fail-closed reject (`W5-C07`, `W5-C09`) | `W5-S4-B` |
| `S4-04` | Public key reused across any two roles (including trust root vs. operational role) OR mutated `W5S4TrustBundle` input dict post-construction | Fail-closed reject (recursive deep-freeze verified) | `W5-S4-A` / `B` |
| `S4-05` | Unsigned/forged `W5S4TrustBundle` OR unknown/unregistered/unpinned Critic or Verifier key | Fail-closed reject (`W5-C09`) | `W5-S4-A` / `B` |
| `S4-06` | Revoked Critic/Verifier `key_id`, `pubkey`, `critic_report_id`, `attestation_id`, OR rolled-back `trust_bundle_epoch`/`revocation_snapshot_seq` | Fail-closed reject (`W5-C09`) | `W5-S4-A` / `B` |
| `S4-07` | Expired, future-skewed, or stale `W5S4TrustBundle` / revocation snapshot (checked pre-sign too) | Unauthenticated local refusal (`TRUST_ANCHOR_STALE_OR_UNAVAILABLE`, **ZERO** signed attestation or decision envelope emitted) | `W5-S4-A` / `B` |
| `S4-08` | Attempt to pass caller-supplied `reference_time` / `reviewed_at` / `verified_at` override OR clock regression/failure | `TypeError` (override absent) / `PermissionError(clock_regression)` | `W5-S4-A` / `B` |
| `S4-09` | Placeholder Critic ID (`W5-CRITIC-PENDING`), mismatched pre-bound `critic_id`, OR mismatched `critic_policy_digest`/`evaluator_config_digest` | Fail-closed reject | `W5-S4-A` / `B` |

### 7.2 Cryptographic Integrity & Binding (`S4-10` – `S4-15`)
| ID | Check | Required Fail-Closed Behavior | Target PR |
|---|---|---|---|
| `S4-10` | Single-field mutation of `CriticReport v1` or `CriticReviewEnvelope v1` OR unsigned standalone `CriticReport v1` for `T07` | Digest / Ed25519 verification fails (`W5-C10`) | `W5-S4-A` |
| `S4-11` | Single-field mutation of `VerificationAttestation v1` (`subject_digest`, `evidence_digest`, `verdict`, `verified_at`, `signature`) | Ed25519 / digest verification fails (`W5-C10`) | `W5-S4-B` |
| `S4-12` | `CriticReport` / `CriticReviewEnvelope` bound to mismatched `execution_id`, `project_id`, or `provenance_receipt_sha256` | Fail-closed operational refusal | `W5-S4-A` / `B` |
| `S4-13` | Tampered `W5-S3` Receipt DAG or output artifact bytes passed to Critic or Verifier | Critic aborts with `CRITIC_REVIEW_REFUSED` (no `CriticReport`); Gate aborts with `VERIFICATION_REFUSED` (NEVER falsely `REJECTED` science, `W5-C10`) | `W5-S4-A` / `B` |
| `S4-14` | Causal timestamp violation beyond `max_cross_domain_clock_skew_s`, expired `max_age_seconds`, OR attestation omitting optional `max_age_seconds` exceeding `policy.max_attestation_age_s` | Fail-closed reject (accepts schema-valid omitted `max_age_seconds` only within `policy.max_attestation_age_s`) | `W5-S4-A` / `B` |
| `S4-15` | `VERIFIED` attestation missing `provenance_receipt_sha256` or with `external_pin_verified=false` / `key_revoked=true` | Schema & runtime fail-closed reject | `W5-S4-B` |

### 7.3 Independent Critic Semantic & Completeness Checks (`S4-16` – `S4-21`)
| ID | Check | Required Fail-Closed Behavior | Target PR |
|---|---|---|---|
| `S4-16` | Failed/incomplete execution (`execution_succeeded=False`, `TIMEOUT`, `CRASH`, `exit_status != 0`) | `CRITIC_CHK_02` aborts fail-closed with `CRITIC_REVIEW_REFUSED` (NO `CriticReport`, NEVER falsely marks hypothesis scientifically `REJECTED`) | `W5-S4-A` |
| `S4-17` | Valid SHA-256 digest over output missing primary metric, containing `NaN`/`Infinity`, or missing pre-declared metric direction | `CRITIC_CHK_03/04 = FAIL`; Critic rejects (`W5-C19`) | `W5-S4-A` |
| `S4-18` | Missing `primary=true` metric, `success_criteria[].metric` pointing to a secondary (`primary=false`) metric, missing `negative_control` (vacuous pass attempt), ambiguous/unmapped `criterion.metric ↔ metric.name` or conflicting directions, unit-mismatched `control_id → metric_id`, OR `directional_gain <= min_control_margin` across `gte`, `lte`, and `eq` | `CRITIC_CHK_03`/`04 = FAIL`; Critic emits `CHALLENGE`/`REJECT` (`W5-C19`) | `W5-S4-A` |
| `S4-19` | Primary metric fails `ResearchTask.success_criteria` (`gte`, `lte`, OR `eq` beyond `policy.eq_tolerance`) OR hypothesis claimed as `fact` | `CRITIC_CHK_07 = FAIL`; Critic rejects (`W5-C15`, `W5-C19`) | `W5-S4-A` |
| `S4-20` | Out-of-distribution domain/entity or degenerate holdout support | `CRITIC_CHK_06 = ABSTAIN`; Critic emits `ABSTAIN` (never `APPROVE_FOR_VERIFICATION`, `W5-C20`) | `W5-S4-A` |
| `S4-21` | Partial `checks_executed` (e.g., 6/7 checks), duplicate check ID, inconsistent `check_results`, OR `APPROVE_FOR_VERIFICATION` with non-empty findings | Schema & Gate fail-closed reject | `W5-S4-A` / `B` |

### 7.4 Verification Gate, Transitions, Task Evidence v2 & Isolation (`S4-22` – `S4-28`)
| ID | Check | Required Fail-Closed Behavior | Target PR |
|---|---|---|---|
| `S4-22` | Attempt to verify directly from `EXECUTED` without `CriticReport` (`EXECUTED → VERIFIED`) | Strictly forbidden (`PermissionError`) | `W5-S4-B` |
| `S4-23` | Critic recommends `CHALLENGE`, `REJECT`, or `ABSTAIN` | Gate emits `NON_VERIFICATION_AUDIT` (`proposed_transition=NONE_ORCHESTRATOR_T09_VIA_CRITIC_REPORT`); Orchestrator executes `T09` using frozen `CriticReport v1` while preserving exact distinct `critic_recommendation` / `epistemic_outcome` separately | `W5-S4-B` |
| `S4-24` | Terminal `REJECTED` run re-submitted for `VERIFIED` (`REJECTED → VERIFIED`) | Strictly forbidden (`PermissionError`) | `W5-S4-B` |
| `S4-25` | Idempotent replay of identical `T07`/`T08`/`T09` vs. conflicting digest replay (`W5-C12`) | Identical replay returns stored decision (zero duplicates); conflicting digest fails closed | `W5-S4-B` |
| `S4-26` | Opt-in `evidence_mode="v2"` with missing, stale, or wrong-job Task Evidence v2 context (`W5-C18`) | Fail-closed `VERIFICATION_REFUSED` (zero silent fallback to `v1`); default `v1` unaffected | `W5-S4-B` |
| `S4-27` | Authoritative UPKB (`0001–0006`) DB or symlink/junction pointing to it passed as `W5S4ReviewLedgerStore`, or attempt to auto-commit `PUBLISHED`/`PROMOTED` | Zero bytes modified; fail-closed `PermissionError`; `state_committed=False` | `W5-S4-B` |
| `S4-28` | End-to-end `W5-S1 → S2 → S3 → S4` verified run on real OS sandbox (Linux `bubblewrap` & Windows `AppContainer`) + live per-node `git archive <HEAD>` `S4-01`–`S4-28` conformance report | Full verified `CriticReport v1` + `CriticReviewEnvelope v1` + `VerificationAttestation v1` (`state_committed=False`), `28/28` live isolated PASS | `W5-S4-B` |

---

## 8. Three-PR Sequential Delivery Plan for `W5-S4`

1. **`W5-S4-0` (This PR — Design & Security Freeze):** Documentation only (`docs/W5_S4_INDEPENDENT_CRITIC_AND_VERIFIER_SPEC_2026-12-24.md`); zero runtime code; independently audited and merged first.
2. **`W5-S4-A` (Independent Critic Engine, Root-Authenticated `W5S4TrustBundle` & Signed `CriticReviewEnvelope`):** Recursively frozen root-signed `W5S4TrustBundle`, deterministic 7-check semantic Critic (`CRITIC_CHK_01`–`07`, direction-aware controls, OOD `ABSTAIN`, overclaim checks), Ed25519 `CriticReviewEnvelope v1` signer/verifier, `T07` guard, and conformance tests for Critic criteria.
3. **`W5-S4-B` (Independent Verification Gate, Isolated `W5S4ReviewLedgerStore` & End-to-End `S4-01`–`S4-28` Conformance):** Ed25519 `VerificationAttestation v1` + `VerificationDecisionEnvelope v1`, clean `T08` / `T09` / `VERIFICATION_REFUSED` separation, symlink-safe `W5S4ReviewLedgerStore` (idempotency, monotonic trust watermarks, terminal `REJECTED` immutability, authoritative UPKB isolation), optional `evidence_mode="v2"` gate (`W5-C18`), full `W5-S1 → S2 → S3 → S4` end-to-end tests on Linux + Windows, and live isolated `S4-01`–`S4-28` conformance matrix.
