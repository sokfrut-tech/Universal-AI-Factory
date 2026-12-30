# W5-S3 Handler v2 (`chronological_holdout_eval_v2`) — Evidence Continuity Design & Unfreeze Authorization Specification

**Status:** `PR 1 — DESIGN & SPECIFICATION FREEZE (DOCS ONLY; ZERO RUNTIME CODE; DOES NOT UNFREEZE SOURCE CODE)`  
**Base Verified Commit:** `origin/main@7ff9787c8b0a239a69be24834d5fd7a040e33f87` (post-`W5-S5` formal closure, PRs `#86`–`#90`)  
**Date:** 2026-12-30  
**Scope:** Close the single residual evidence-continuity gap documented at `W5-S5` closure so a **single real OS sandbox execution** (Linux `bubblewrap` and Windows `AppContainer`) flows continuously through a single `ExecutionReceipt v1` into `W5-S4-A` (`IndependentCritic`), `W5-S4-B` (`IndependentVerificationGate` → `VERIFIED_PROPOSAL` + `VerificationAttestation v1`), `W5-S5-A` (`T10` `KnowledgeProposalEngine`), `W5-S5-B` (`T11` `UPKBSQLBridge` on real `0001–0006` UPKB SQLite DB), and `W5-S5-C` (`PromotionEvaluator` + `W5S5PromotionGate` → Promotion + Rollback), with **ZERO synthetic execution evidence** in the E2E path.

> **IMPORTANT GOVERNANCE BOUNDARY:** This document (PR 1, `W5-S3-HANDLER-V2-0`) contains **documentation only** and **does NOT authorize or execute code unfreezing**. Any runtime modification to the two proposed `W5-S3` sandbox dispatch files requires separate explicit authorization and audit in PR 2 (`W5-S3-HANDLER-V2-A`) after this specification receives independent `APPROVE` and merges to `main`.

---

## 1. Read-Only Dependency Audit on `origin/main@7ff9787c8b0a239a69be24834d5fd7a040e33f87`

Before defining the change boundary, all upstream and downstream `W5` modules were inspected read-only at `origin/main@7ff9787c8b0a239a69be24834d5fd7a040e33f87`:

| Component (Frozen on `origin/main@7ff9787`) | Audit Finding (Exact Code Behavior) | Edit Required? |
|---|---|---|
| `scientific_center/w5_experiment_scheduler.py` | `ToolAllowlistRegistry` is a public composable immutable class; `DEFAULT_TOOL_ALLOWLIST_REGISTRY` pins v1 `scientific_center.chronological_holdout_eval` (`1.0.0`) and is referenced by frozen `S2`/`S3`/`S4` tests. An additive `W5_S3_HANDLER_V2_TOOL_REGISTRY` can be instantiated using the existing `ToolAllowlistRegistry` class in a new module without touching `DEFAULT_TOOL_ALLOWLIST_REGISTRY`. | **NO (0 edits)** |
| `scientific_center/w5_execution_auth.py` | `build_execution_binding_manifest()` and `sign_execution_authorization()` accept any `ToolAllowlistRegistry` instance, enforce `tool_entry.parameter_schema` (`additionalProperties: False`), and bind `tool_id`, `tool_version`, `tool_code_revision`, `tool_registry_digest`, `tool_parameters`, and `dataset_fingerprint`. | **NO (0 edits)** |
| `scientific_center/w5_execution_supervisor.py` | `ControlledSandboxSupervisor` resolves `tool_entry` via `self.tool_registry.resolve_active_tool(manifest["tool_id"])`, enforces all authorization/nonce/trust/resource-limit checks identically for any allowlisted tool, invokes `self.sandbox_backend.execute_allowlisted_tool(tool_id=..., tool_parameters=..., seed=..., dataset_source_dir=..., expected_dataset_fingerprint=..., effective_limits=...)`, hashes all returned `output_artifacts` into `output_digest` + `artifact_manifests`, and writes `tool_identity = {tool_id, version, code_revision}` into `ExecutionReceipt v1`. | **NO (0 edits)** |
| `scientific_center/w5_linux_sandbox.py` | Maintains static `_PRODUCTION_ALLOWLISTED_HANDLERS` and pinned `_STATIC_WORKER_ENTRYPOINT` verified against `_STATIC_WORKER_SHA256` before mounting read-only (`0o444`, `--ro-bind`) into `bubblewrap` (`--unshare-user --unshare-pid --unshare-net --unshare-ipc --unshare-uts --die-with-parent`, `--size <max_output_bytes> --tmpfs /sandbox/output`). Rejects unknown `tool_id` with `PermissionError("unallowlisted_sandbox_handler")`. | **PROPOSED ADDITIVE ONLY** (add `chronological_holdout_eval_v2` to `_PRODUCTION_ALLOWLISTED_HANDLERS` + embed shared canonical v2 worker code with pre-launch SHA-256 verification; v1 handler untouched) |
| `scientific_center/w5_windows_sandbox.py` | Maintains static `_PRODUCTION_ALLOWLISTED_HANDLERS` and pinned `_STATIC_WINDOWS_WORKER_ENTRYPOINT` verified against `_STATIC_WINDOWS_WORKER_SHA256` before writing read-only worker script into AppContainer + Win32 Job Object sandbox with active output-quota monitoring and handle-verified artifact staging. | **PROPOSED ADDITIVE ONLY** (identical additive v2 entry + identical canonical v2 worker code with pre-launch SHA-256 verification; v1 handler untouched) |
| `scientific_center/w5_independent_critic.py` | `_extract_verified_metrics_output()` (L1184–1203) **already natively parses** `experiment_metrics_output.json` (`factory.w5.experiment-metrics-output@1`, closed schema `additionalProperties=false`) via `validate_experiment_metrics_output()`. `CRITIC_CHK_04_CONTROLS` verifies primary metric, `>=1` `negative_control`, unit consistency, and directional gain; `CRITIC_CHK_05_CONFOUNDERS` rejects `split_leakage_detected=True` and insufficient holdout samples and allows `causal_claim_type="none"` under any `design_type`; `CRITIC_CHK_06_OOD_SUPPORT` forces `ABSTAIN` on `out_of_distribution=True` or domain outside `ResearchTask.domains`. | **NO (0 edits)** |
| `scientific_center/w5_verification_gate.py` | Consumes `ExecutionReceipt v1`, `TelemetryEnvelope v1`, `RawProvenanceReceipt v1`, `CriticReport v1`, `CriticReviewEnvelope v1`, and `tool_registry` (accepting `W5_S3_HANDLER_V2_TOOL_REGISTRY`) to issue `VERIFIED_PROPOSAL` + Ed25519 `VerificationAttestation v1`. | **NO (0 edits)** |
| `scientific_center/w5_knowledge_proposal.py`, `w5_publication_bridge.py`, `w5_promotion_gate.py` | `KnowledgeProposalEngine` caps `target_status` using `experiment_metrics_output.json`'s `claimed_epistemic_status` (`"observed"` allows `target_status="observed"`, `target_category="fact"`), and `UPKBSQLBridge` + `W5S5PromotionGate` validate the full upstream lineage without changes. | **NO (0 edits)** |
| `UPKB/SCHEMA/w5/*`, `UPKB/SQL/migrations/0001–0006`, `WorldKnowledgeStore`, `PipelineConfig.evidence_mode="v1"` | No schema, migration, or default changes required. | **NO (0 edits)** |

### 1.1 Hard Change Boundary & No-Alternative-Authorization Guarantee
- **Proposed Unfreeze Surface for PR 2 (Strictly 2 Existing Frozen Files):**
  1. `scientific_center/w5_linux_sandbox.py` (additive v2 dispatch + embedded canonical v2 source + pre-launch SHA-256 verification)
  2. `scientific_center/w5_windows_sandbox.py` (identical additive v2 dispatch + embedded canonical v2 source + pre-launch SHA-256 verification)
- **Strictly Untouched Frozen Components:** `W5-S0`, `W5-S1`, `W5-S2` (`w5_experiment_scheduler.py` & `DEFAULT_TOOL_ALLOWLIST_REGISTRY`), `w5_execution_auth.py`, `w5_execution_supervisor.py`, `W5-S4`, `W5-S5-A/B/C`, `UPKB/SCHEMA/w5/*`, `UPKB/SQL/migrations/0001–0006`, `WorldKnowledgeStore`, `PipelineConfig.evidence_mode="v1"`, and legacy v1 handler `scientific_center.chronological_holdout_eval` (`1.0.0`).
- **Scope Escalation Rule:** If implementation reveals any unanticipated edit to a third frozen file, work MUST stop immediately for a separate architectural review and explicit authorization.
- **Zero Authorization Bypass:** `W5_S3_HANDLER_V2_TOOL_REGISTRY` (in new module `scientific_center/w5_handler_v2.py`) uses the exact frozen `ToolAllowlistRegistry` and MUST enter execution exclusively through frozen `ExperimentScheduler` → `build_execution_binding_manifest` → `sign_execution_authorization` → `ControlledSandboxSupervisor.execute_authorized_experiment()`. No alternate execution entry point or bypass wrapper is permitted.

---

## 2. Epistemic & Causal Semantics Invariant

> **Normative Invariant (`HV2-INV-EPISTEMIC`):** Handler v2 produces directly observed statistical measurements and verifiable diagnostic facts from staged input data. Handler v2 **MUST NEVER** self-assign `verified`, **MUST NEVER** assert or upgrade causal claims (`observational` / `interventional`), **MUST NEVER** auto-assign `inferred`, and **MUST NEVER** accept epistemic status or causal claim type from caller-supplied `tool_parameters`.

| Field in `experiment_metrics_output.json` | Normative Value Emitted by Handler v2 | Caller Override Permitted? | Rationale |
|---|---|---|---|
| `claimed_epistemic_status` | Hardcoded `"observed"` | **FORBIDDEN** (absent from `tool_parameters` schema; `additionalProperties: False`) | Directly measured holdout/control statistics on staged CSV rows; never `"verified"` and never caller-forged. |
| `causal_claim_type` | Hardcoded `"none"` | **FORBIDDEN** (absent from `tool_parameters` schema; `additionalProperties: False`) | A holdout evaluation worker measures predictive performance vs negative controls; it cannot prove interventional or observational causality. Any causal interpretation belongs strictly to `ResearchTask` / `ExperimentSpec.protocol.design_type` audited by `IndependentCritic` and `CausalVerifier`. |

---

## 3. Tool Registry Entry & Closed Parameter Contract

### 3.1 Tool Identity & Pre-Launch Worker Source Integrity
- **Tool ID:** `scientific_center.chronological_holdout_eval_v2`
- **Version:** `2.0.0`
- **Status:** `ACTIVE`, `deterministic=True`
- **Capabilities:** `("chronological_holdout", "negative_control_eval", "leakage_diagnostics", "ood_diagnostics", "experiment_metrics_output_v1")`
- **Limits:** `ToolLimits(max_wall_seconds=300.0, max_memory_mb=512, max_cost_usd=0.0)`
- **Worker Source Pinning & Receipt Binding:**
  - The pure-stdlib Handler v2 worker code lives as a single canonical string `CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE` in `scientific_center/w5_handler_v2.py` with pinned lowercase 64-hex `HANDLER_V2_SOURCE_SHA256 = hashlib.sha256(CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE.encode("utf-8")).hexdigest()`.
  - `ToolAllowlistEntry.code_revision` is pinned to `HANDLER_V2_CODE_REVISION = HANDLER_V2_SOURCE_SHA256[:40]` (40-char lowercase hex). Frozen `ControlledSandboxSupervisor` writes this exact `code_revision` into `ExecutionBindingManifest.tool_code_revision`, `TelemetryEnvelope v1`, and `ExecutionReceipt v1.tool_identity.code_revision`.
  - **Pre-Launch Byte Verification (Both Linux & Windows):** Before spawning `bubblewrap` or `AppContainer`, BOTH backends MUST verify:
    1. `hashlib.sha256(actual_worker_bytes).hexdigest() == expected_static_worker_sha256` (covering the exact UTF-8 bytes written to the read-only `worker_entrypoint.py` executed inside the sandbox);
    2. `CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE` embedded inside `actual_worker_bytes` hashes exactly to `HANDLER_V2_SOURCE_SHA256`.
    3. Any mismatch raises `RuntimeError("pinned_worker_entrypoint_integrity_failure")` **before** launching the sandbox subprocess.
  - Inside the sandbox, the worker also embeds `worker_source_sha256` (full 64-hex `HANDLER_V2_SOURCE_SHA256`) inside `evidence_diagnostics.json`, which is hashed into `ExecutionReceipt v1.output_digest` and `TelemetryEnvelope v1.artifact_manifests`.

### 3.2 Closed `tool_parameters` Schema (`additionalProperties: False`)
All verdict and measurement keys (`split_leakage_detected`, `out_of_distribution`, `observed_domains`, `holdout_f1`, `brier_score`, `negative_control_f1`, `negative_control_brier`, `claimed_epistemic_status`, `causal_claim_type`, `domain_ood_detected`, `feature_ood_detected`) are **strictly forbidden** in `tool_parameters`.

| Parameter | Type & Bounds | Required? | Semantics |
|---|---|---|---|
| `holdout_fraction` | finite `number`, `[0.05, 0.50]` | Yes | Fraction of chronologically sorted rows reserved at the tail for holdout (`split_idx = floor(n * (1.0 - holdout_fraction))`). |
| `negative_control_mode` | `string`, enum `["shuffled_labels", "time_shifted", "null_baseline"]` | Yes | Pre-declared single negative-control algorithm (Section 5.3). Cannot be chosen post-hoc. |
| `primary_metric_id` | `string`, pattern `^[A-Za-z0-9._:-]{1,64}$` | Yes | Contract `metric_id` binding for `holdout_f1` matching `ExperimentSpec.metrics`. |
| `brier_metric_id` | `string`, pattern `^[A-Za-z0-9._:-]{1,64}$` | Yes | Contract `metric_id` binding for `brier_score` matching `ExperimentSpec.metrics` (must differ from `primary_metric_id`). |
| `negative_control_id` | `string`, pattern `^[A-Za-z0-9._:-]{1,64}$` | Yes | Contract `control_id` binding matching `ExperimentSpec.controls` (`control_kind="negative_control"`). |
| `min_train_rows` | `integer`, `[4, 100000]` (no `bool`) | No (default `4`) | Minimum training rows required; fail-closed if violated. |
| `min_holdout_rows` | `integer`, `[4, 100000]` (no `bool`) | No (default `4`) | Minimum holdout rows required; fail-closed if violated. |
| `ood_max_z_score` | finite `number`, `[1.0, 10.0]` | No (default `3.5`) | Standardized distance threshold `|x - train_mean| / train_std` (dimensionless). |
| `ood_range_margin` | finite `number`, `[0.0, 5.0]` | No (default `0.25`) | **Absolute margin in raw units of feature `x`** beyond `[train_min, train_max]`. |

Every numeric parameter MUST pass explicit `not isinstance(v, bool) and math.isfinite(v)` checks inside the worker as well as in `ToolAllowlistRegistry` schema validation.

---

## 4. Multi-File CSV Ingestion, Leakage & OOD Mathematical Specification

### 4.1 Multi-File CSV Ingestion & Resource-Exhaustion Guards (Fail-Closed)
1. **Discovery & Ordering:** Enumerate files under read-only `input_dir` using explicit bounded traversal:
   - Normalize every relative path to POSIX `/` separators; sort strictly in lexicographical order by normalized `rel_path`.
   - **Forbidden (Fail-Closed Exit `90`):** symlinks/reparse points anywhere in `input_dir` or subdirectories, `..` path components, paths resolving outside `input_dir`, non-regular files, zero `.csv` files found, or recursive depth `> 4`.
   - **Hard Input Resource Caps (Fail-Closed Exit `90`):**
     - `MAX_CSV_FILES = 64`
     - `MAX_SINGLE_CSV_BYTES = 4 * 1024 * 1024` (4 MiB)
     - `MAX_TOTAL_CSV_BYTES = 16 * 1024 * 1024` (16 MiB)
     - `MAX_TOTAL_ROWS = 100_000`
2. **Exact Header & Row Validation (Fail-Closed Exit `90`):**
   - Strict UTF-8 decoding (`errors="strict"`; BOM rejected or cleanly stripped only if explicitly absent — specifically, reject UTF-8 BOM `\ufeff` in column names so headers match exact canonical names).
   - Every `.csv` file MUST be non-empty, have **no duplicate header names**, and have exact header set `{"ts", "x", "y", "entity_id", "domain"}` (exact identical column names across all CSV files; extra or missing columns -> fail-closed).
   - Every data row MUST have exact column count matching the header (`None` key or `None` value in `csv.DictReader` -> fail-closed).
   - Field parsing per row:
     - `ts`: stripped non-empty string parsed as `float`, `math.isfinite(ts)` MUST hold (rejects `NaN`, `Inf`, `-Inf`).
     - `x`: stripped non-empty string parsed as `float`, `math.isfinite(x)` MUST hold.
     - `y`: stripped string MUST be exact `"0"` or `"1"` (parsed to `int` `0` or `1`; rejects `"0.0"`, `"true"`, `"2"`, etc.).
     - `entity_id`: `.strip()` MUST be non-empty (`1..128` chars, zero control characters). **Exact string identity after `.strip()` — ZERO silent case-folding or Unicode normalization.**
     - `domain`: `.strip()` MUST be non-empty (`1..64` chars, zero control characters, exact string identity after `.strip()`).
   - For every ingested CSV file, compute `file_sha256` over the exact raw file bytes read from the staged read-only file descriptor/handle and record `{rel_path, size_bytes, row_count, sha256}` in exact lexicographical `rel_path` order inside `evidence_diagnostics.json`.

### 4.2 Mandatory Split Protocol & Split-Leakage Formulas
- **Mandatory Single Split Mode (`split_algorithm = "chronological_holdout_v2"`):**
  - Random or arbitrary splits are **strictly forbidden** in Handler v2. Training rows MUST chronologically precede holdout rows.
  - Sort all ingested rows stably by key `(ts, rel_path, row_index_in_file)` where `row_index_in_file` is the 1-based data row index within each CSV.
  - `split_idx = int(math.floor(len(rows) * (1.0 - holdout_fraction)))`.
  - If `split_idx < min_train_rows` or `(len(rows) - split_idx) < min_holdout_rows`: **fail-closed (Exit `91`, zero `experiment_metrics_output.json`)**.
  - `train_rows = rows[:split_idx]`, `holdout_rows = rows[split_idx:]`.
- **Three Distinct Leakage Diagnostics (Cross-File & Within-File Unified):**
  1. **Temporal Boundary Isolation (`temporal_overlap`):**
     $$\text{temporal\_overlap} = (\max_{r \in \text{train}} r.\text{ts} \ge \min_{r \in \text{holdout}} r.\text{ts})$$
     True if any holdout row shares or precedes the maximum training timestamp.
  2. **Entity Leakage (`entity_overlap_count`):**
     $$\text{entity\_overlap\_count} = \left|\{r.\text{entity\_id} : r \in \text{train}\} \cap \{r.\text{entity\_id} : r \in \text{holdout}\}\right|$$
     Uses exact stripped string identity (no case-folding).
  3. **Exact Duplicate Rows vs Repeated Observation Keys (Explicitly Separated):**
     - `exact_duplicate_row_count`: number of distinct canonical 5-tuples `(ts, x, y, entity_id, domain)` appearing in **both** `train_rows` and `holdout_rows`.
     - `repeated_observation_key_count`: number of distinct 3-tuples `(x, y, entity_id)` appearing in both `train_rows` and `holdout_rows` with **differing `ts`** (recorded separately in `evidence_diagnostics.json` for auditability; NOT conflated with exact duplicates; note that cross-split entity reuse is independently caught by `entity_overlap_count > 0`).
  4. **Combined Verdict:**
     $$\text{split\_leakage\_detected} = \text{temporal\_overlap} \;\lor\; (\text{entity\_overlap\_count} > 0) \;\lor\; (\text{exact\_duplicate\_row\_count} > 0)$$

### 4.3 Out-of-Distribution (OOD) & Observed Domains Formulas
1. **Training Feature Statistics (Deterministic Order over `train_rows`):**
   - `train_min = min(r.x for r in train_rows)`
   - `train_max = max(r.x for r in train_rows)`
   - `train_mean = math.fsum(r.x for r in train_rows) / len(train_rows)`
   - **Population standard deviation (`ddof = 0`):**
     $$\text{train\_var} = \frac{\text{fsum}\big((r.x - \text{train\_mean})^2 \text{ for } r \in \text{train\_rows}\big)}{|\text{train\_rows}|}, \qquad \text{train\_std} = \sqrt{\text{train\_var}}$$
   - All summary floats serialized deterministically rounded to 12 decimal places (`round(val, 12)`) in `evidence_diagnostics.json`, while exact IEEE-754 double arithmetic is used consistently in both worker and verifier.
2. **Separated OOD Causes:**
   - **Domain OOD (`domain_ood_detected`):**
     - `train_domains = sorted(set(r.domain for r in train_rows))`
     - `holdout_domains = sorted(set(r.domain for r in holdout_rows))`
     - `unseen_holdout_domains = sorted(set(holdout_domains) - set(train_domains))`
     - `domain_ood_detected = len(unseen_holdout_domains) > 0`
   - **Feature OOD (`feature_ood_detected`):**
     - A holdout row $r$ is feature-OOD iff ANY of the following holds:
       - Zero-variance train shift: `train_std == 0.0 and r.x != train_mean`
       - Z-score shift: `train_std > 0.0 and abs(r.x - train_mean) / train_std > ood_max_z_score`
       - Raw-unit range shift: `r.x < (train_min - ood_range_margin) or r.x > (train_max + ood_range_margin)` (where `ood_range_margin` is in raw units of `x`)
     - `feature_ood_count` = number of holdout rows violating any feature-OOD rule.
     - `feature_ood_detected = feature_ood_count > 0`
   - **Combined OOD Verdict:**
     $$\text{out\_of\_distribution} = \text{domain\_ood\_detected} \;\lor\; \text{feature\_ood\_detected}$$
3. **Observed Domains (`observed_domains`):**
   - `observed_domains = sorted(set(r.domain for r in rows))` across all ingested rows.
   - Frozen `W5-S4` `IndependentCritic` (`CRITIC_CHK_06_OOD_SUPPORT`) independently verifies `set(observed_domains) <= set(ResearchTask.domains)` and forces `ABSTAIN` on any out-of-scope domain.

---

## 5. Deterministic Pure-Stdlib Baseline Model, Metrics & Negative Controls (`numeric_protocol_version = "hv2_metrics_v2"`)

Zero external ML libraries and zero arbitrary code are permitted inside the sandbox worker.

### 5.1 Deterministic Training Baseline (`chronological_threshold_prob_v2`)
Trained strictly on `train_rows` ONLY (zero access to `holdout_rows` labels or features during fitting):
1. Partition `train_rows` by label: `pos_xs = [r.x for r in train_rows if r.y == 1]`, `neg_xs = [r.x for r in train_rows if r.y == 0]`.
2. **Fail-Closed Single-Class Guard:** If `len(pos_xs) == 0` or `len(neg_xs) == 0`, fail closed (Exit `92`, zero `experiment_metrics_output.json`) — never fabricate fallback thresholds.
3. Compute class means and decision boundary:
   - `pos_mean = math.fsum(pos_xs) / len(pos_xs)`
   - `neg_mean = math.fsum(neg_xs) / len(neg_xs)`
   - `threshold = 0.5 * (pos_mean + neg_mean)`
   - `direction = 1 if pos_mean >= neg_mean else -1`
4. Compute **Laplace-smoothed empirical bin probabilities** on `train_rows` ONLY:
   - High-side bin: `high_train = [r for r in train_rows if direction * (r.x - threshold) >= 0.0]`
   - Low-side bin: `low_train = [r for r in train_rows if direction * (r.x - threshold) < 0.0]`
   - `p_high = (sum(r.y for r in high_train) + 1.0) / (len(high_train) + 2.0)` (strictly in `(0, 1)`)
   - `p_low = (sum(r.y for r in low_train) + 1.0) / (len(low_train) + 2.0)` (strictly in `(0, 1)`)
5. **Holdout Scoring:** For each holdout row $r_i \in \text{holdout\_rows}$:
   - `prob_i = p_high` if `direction * (r_i.x - threshold) >= 0.0` else `p_low`
   - `pred_i = 1 if prob_i >= 0.5 else 0`

### 5.2 Metric Formulas & Zero-Division Behavior
Given predicted probabilities `(prob_i)`, predicted classes `(pred_i)`, and target binary labels `(label_i)` of length $m = |\text{holdout\_rows}| \ge \text{min\_holdout\_rows} \ge 4$:
- `tp = sum(1 for p, y in zip(preds, labels) if p == 1 and y == 1)`
- `fp = sum(1 for p, y in zip(preds, labels) if p == 1 and y == 0)`
- `fn = sum(1 for p, y in zip(preds, labels) if p == 0 and y == 1)`
- `denom = 2 * tp + fp + fn`
- **F1 Score:** `f1 = round((2.0 * tp) / denom, 6)` if `denom > 0` else `0.0` (with boolean `f1_zero_denom = (denom == 0)` recorded in `evidence_diagnostics.json`).
- **Brier Score:** `brier = round(math.fsum((prob - y) ** 2 for prob, y in zip(probs, labels)) / m, 6)`.

### 5.3 Exact Deterministic Semantics of All 3 `negative_control_mode` Values
Only the single mode pre-declared in `tool_parameters["negative_control_mode"]` is evaluated for `control_observations`. Negative controls have separate `control_id` bindings and can NEVER overwrite primary metrics or be selected post-hoc.

1. **`shuffled_labels` (Cross-Version Deterministic SHA-256 Fisher-Yates):**
   - Start with `neg_labels = list(true_labels)` (length $m$).
   - For $i$ from $m - 1$ down to $1$:
     - Compute `digest = hashlib.sha256(f"w5.hv2.shuffle.v2:{seed}:{m}:{i}".encode("utf-8")).digest()`
     - `j = int.from_bytes(digest[:8], "big") % (i + 1)`
     - Swap `neg_labels[i], neg_labels[j] = neg_labels[j], neg_labels[i]`.
   - Score `(probs, preds)` against `neg_labels` -> `(negative_control_f1, negative_control_brier)`.
   - *Guarantee:* 100% independent of Python's `random` module implementation across Python versions and OSes.
2. **`time_shifted` (Deterministic Circular Label Shift):**
   - Compute `shift = max(1, m // 2)`.
   - Construct `neg_labels = [true_labels[(i + shift) % m] for i in range(m)]` (preserves exact class balance and marginal distribution while breaking chronological feature-to-label alignment).
   - Score `(probs, preds)` against `neg_labels` -> `(negative_control_f1, negative_control_brier)`.
3. **`null_baseline` (Constant Train-Prevalence Predictor):**
   - Compute `p_null = len(pos_xs) / len(train_rows)` strictly from `train_rows`.
   - Constant predictions `null_probs = [p_null] * m`, `null_preds = [1 if p_null >= 0.5 else 0] * m`.
   - Score `(null_probs, null_preds)` against `true_labels` -> `(negative_control_f1, negative_control_brier)`.

---

## 6. Output Artifacts & Independent Post-Sandbox Verification Contract

Both artifacts are written atomically (write temp file in clean unique output dir + `os.replace` / verified final file) inside the isolated sandbox output directory and covered by `output_digest`, `artifact_manifests`, `TelemetryEnvelope v1`, `RawProvenanceReceipt v1`, and `ExecutionReceipt v1`. Partial or missing artifacts MUST fail closed (non-zero exit code -> `execution_succeeded = False`).

### 6.1 `experiment_metrics_output.json`
- Exact closed contract `factory.w5.experiment-metrics-output@1` (`additionalProperties: False`) natively validated by frozen `w5_independent_critic.validate_experiment_metrics_output()`:
  - `contract`: `"factory.w5.experiment-metrics-output"`
  - `contract_version`: `1`
  - `metrics`: sorted by `metric_id`, containing `holdout_f1` (`metric_id=primary_metric_id`, `unit="ratio"`) and `brier_score` (`metric_id=brier_metric_id`, `unit="ratio"`)
  - `control_observations`: sorted by `(control_id, metric_id)`, containing both `(negative_control_id, primary_metric_id)` and `(negative_control_id, brier_metric_id)`
  - `holdout_count`: `int` (`len(holdout_rows)`)
  - `split_leakage_detected`: computed `bool`
  - `out_of_distribution`: computed `bool`
  - `observed_domains`: sorted unique `list[str]` from staged CSV rows
  - `causal_claim_type`: hardcoded `"none"`
  - `claimed_epistemic_status`: hardcoded `"observed"`
- Serialized deterministically via canonical UTF-8 JSON (`sort_keys=True, separators=(",", ":"), allow_nan=False`).

### 6.2 `evidence_diagnostics.json`
Closed schema (`contract = "factory.w5.handler-v2-evidence-diagnostics"`, `contract_version = 1`, `additionalProperties = False`) containing:
- `handler`: `"scientific_center.chronological_holdout_eval_v2"`, `handler_version`: `"2.0.0"`
- `split_algorithm`: `"chronological_holdout_v2"`, `numeric_protocol_version`: `"hv2_metrics_v2"`
- `worker_source_sha256`: 64-hex `HANDLER_V2_SOURCE_SHA256`
- `seed`: `int`
- `input_files`: ordered list of `{rel_path, size_bytes, row_count, sha256}` sorted by `rel_path`
- `input_files_manifest_sha256`: SHA-256 of canonical JSON of `input_files`
- `total_rows`, `train_count`, `holdout_count`, `train_pos_count`, `train_neg_count`
- `leakage_diagnostics`: `{train_ts_max, holdout_ts_min, temporal_overlap, entity_overlap_count, exact_duplicate_row_count, repeated_observation_key_count, split_leakage_detected}`
- `ood_diagnostics`: `{train_min, train_max, train_mean, train_std_ddof0, ood_max_z_score, ood_range_margin, train_domains, holdout_domains, unseen_holdout_domains, domain_ood_detected, feature_ood_count, feature_ood_detected, out_of_distribution}`
- `observed_domains`: sorted list of all observed CSV domains
- `model_diagnostics`: `{pos_mean, neg_mean, threshold, direction, p_high, p_low, holdout_f1, brier_score, f1_zero_denom, negative_control_mode, negative_control_f1, negative_control_brier, neg_f1_zero_denom}`
- `experiment_metrics_output_sha256`: SHA-256 of exact bytes of `experiment_metrics_output.json` written by the worker (binding both output artifacts together).

### 6.3 Independent Read-Only Host Post-Verifier (`verify_handler_v2_evidence_diagnostics`)
- Implemented in `scientific_center/w5_handler_v2.py` with **separate independent computation code** (MUST NOT invoke or share worker computation helper functions so a single bug cannot silently pass both).
- **Strictly Read-Only & Fail-Closed:**
  - Independently validates `input_artifacts` (paths, CSV schemas, finite values, SHA-256 per file) and independently recomputes split, leakage, OOD, domains, model parameters, probabilities, F1/Brier, and negative controls.
  - Independently validates both `experiment_metrics_output.json` and `evidence_diagnostics.json`, verifies `experiment_metrics_output_sha256`, verifies `worker_source_sha256 == HANDLER_V2_SOURCE_SHA256`, and verifies `execution_receipt["tool_identity"]["code_revision"] == HANDLER_V2_CODE_REVISION`.
  - Raises `PermissionError` on ANY discrepancy (never warnings, never mutating or repairing artifacts).
- **Honest Trust Boundary:** Explicitly classified as an **independent host post-check**, NOT a replacement for sandbox `ExecutionReceipt v1` or OS isolation.

---

## 7. Threat Model & Mandatory Fail-Closed Behavior

| # | Threat Surface | Attack / Failure Vector | Mandatory Fail-Closed Defense |
|---|---|---|---|
| T1 | Input Files | Path traversal (`../`), symlinks, NTFS junctions, non-regular files | Blocked during staging (`openat2` / `FILE_FLAG_OPEN_REPARSE_POINT`) AND re-checked inside worker; Exit `90` / `PermissionError` |
| T2 | Input Files (TOCTOU) | Swapping CSV between digest computation and worker read | Frozen staging captures verified read-only snapshot; worker hashes exact bytes it reads and records `input_files` SHA-256s in `evidence_diagnostics.json` |
| T3 | CSV Parsing | Duplicate headers, mismatched headers across files, malformed rows, invalid UTF-8, BOM spoofing, empty files | Worker fails closed (Exit `90`); zero `experiment_metrics_output.json` emitted |
| T4 | Resource Exhaustion | Huge CSVs, >64 files, >16 MiB total, >100k rows, output flood | Enforced by OS sandbox (`RLIMIT_AS`/`RLIMIT_CPU`/`--size tmpfs` on Linux; Win32 Job Object + active quota monitor on Windows) AND worker hard caps |
| T5 | Numeric Edge Cases | `NaN`, `Inf`, `-Inf`, `bool` as `int`, single-class train, zero-variance train `std == 0`, F1 `denom == 0` | Explicit `math.isfinite`, `not isinstance(v, bool)`, Exit `92` on single-class train, exact zero-variance OOD rule, explicit `f1_zero_denom` |
| T6 | Protocol Spoofing | Caller passing `split_leakage_detected=False`, `out_of_distribution=False`, `observed_domains`, `claimed_epistemic_status="verified"`, or `causal_claim_type="interventional"` in `tool_parameters` | Rejected by `ToolAllowlistEntry.parameter_schema` (`additionalProperties: False`) AND worker parameter allowlist |
| T7 | Worker Source Tamper | Mutating worker source between SHA-256 check and execution | Pre-launch byte check (`sha256(worker_bytes) == expected`), read-only mount (`0o444` / read-only ACL), `code_revision = HANDLER_V2_SOURCE_SHA256[:40]` bound into `ExecutionReceipt v1` |
| T8 | Sandbox Escape | Outbound network, write to input dir, write outside output dir, host secrets in env, repo access | Enforced by Linux `bubblewrap` (`--unshare-net`, `--ro-bind`, empty env, no repo mount) and Windows `AppContainer` + Job Object (no internet capability, explicit scoped ACLs, no repo mount); tested separately per OS |
| T9 | Output Partial/Stale Artifacts | Partial write on crash or stale output reuse | Fresh unique output directory per run; atomic write+replace; non-zero exit clears `execution_succeeded=False`; `experiment_metrics_output_sha256` binds both outputs |
| T10 | Receipt Substitution / Discontinuity | Replacing or detaching `ExecutionReceipt v1` between S3, S4, T10, T11, or S5-C | Frozen `S4`/`S5` cryptographic DAG checks verify exact `execution_id`, `input_digest`, `output_digest`, `telemetry_envelope`, `raw_provenance_receipt`, and `tool_identity`; any mismatch aborts chain with zero UPKB/Promotion writes |
| T11 | Cross-OS Drift | Linux `bubblewrap` and Windows `AppContainer` producing different metrics or diagnostics | Byte-identical `CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE` + SHA-256 counter shuffle + deterministic `math.fsum` verified on shared corpus in both Linux & Windows CI |
| T12 | Shared-Bug Verifier Blindness | Worker and verifier calling same helper function | Separate independent implementation in `verify_handler_v2_evidence_diagnostics()`; tested against deliberately tampered diagnostics & metrics |
| T13 | Synthetic E2E Substitution | Passing зачётный E2E using synthetic fixtures instead of real OS sandbox | Strict separation: synthetic fixtures allowed ONLY in unit/negative tests; `HV2-15` E2E MUST invoke real `ControlledSandboxSupervisor` on real `bubblewrap` (Linux) and `AppContainer` (Windows) with zero synthetic execution evidence |
| T14 | Unauthorized UPKB / Promotion Side Effects | Failed/ABSTAIN S3 run leaking rows into staging, UPKB, or Promotion | Verified pre/post row counts and file bytes across staging, `0001–0006` UPKB DB, and Promotion ledger on every negative path |

---

## 8. Mandatory Single-Receipt Continuity Contract (Core Acceptance Requirement)

The defining acceptance requirement of `W5-S3-HANDLER-V2` is **unbroken single-receipt lineage** from a real OS sandbox execution through Promotion & Rollback:

1. **One Execution, One Receipt:** `ControlledSandboxSupervisor.execute_authorized_experiment()` executes `scientific_center.chronological_holdout_eval_v2` inside the real OS sandbox (`bubblewrap` on Linux / `AppContainer` on Windows) and emits **exactly one** `ExecutionReceipt v1` (`R1`), bound to `TelemetryEnvelope v1` (`T1`), `RawProvenanceReceipt v1` (`P1`), staged `input_digest`, `output_digest` (covering `experiment_metrics_output.json` + `evidence_diagnostics.json`), and `tool_identity.code_revision == HANDLER_V2_CODE_REVISION`.
2. **Independent Diagnostics Cross-Check:** `verify_handler_v2_evidence_diagnostics()` independently confirms all calculations in `R1`'s `output_artifacts` against `R1`'s `input_artifacts` (read-only).
3. **S4-A Independent Critic:** Consumes exact `R1`/`T1`/`P1` + real `output_artifacts` -> verifies all 6 checks (`CRITIC_CHK_01`..`06`) PASS -> emits `CriticReport v1` (`recommendation="APPROVE_FOR_VERIFICATION"`) + `CriticReviewEnvelope v1`.
4. **S4-B Verification Gate:** Consumes exact `R1`/`T1`/`P1` + `CriticReport v1` -> emits `VERIFIED_PROPOSAL` + Ed25519 `VerificationAttestation v1` bound to `R1`.
5. **S5-A (`T10` Proposal Engine):** Consumes exact `R1` lineage + `VerificationAttestation v1` -> writes `KnowledgeWriteProposal v1` (`target_status="observed"`) to isolated `W5S5PublicationStagingStore` ONLY (authoritative UPKB byte-unchanged).
6. **S5-B (`T11` `UPKBSQLBridge`):** Consumes exact `R1` lineage + `PublicationAuthorization v1` -> publishes onto a real disposable `0001–0006` migrated UPKB SQLite DB (`ASSERT_NEW` + `SUPERSEDE_REVISION` + `COMPENSATE_RETRACT`), verified by `PublicationReceiptVerifier` and `verify_upkb_world_integrity()` PASS.
7. **S5-C (Promotion Gate + Rollback):** `PromotionEvaluator` binds `isolated_trial_receipt_digest = jcs_sha256(R1)` and `holdout_eval_digest = jcs_sha256(experiment_metrics_output)` -> `W5S5PromotionGate` executes `SHADOW_ISOLATED -> CANARY_BOUNDED -> PROMOTED_ACTIVE` + `verify_promotion_receipt()` + explicit signed `PromotionRevocation v1` rollback restoring byte-exact `champion_digest`, with both Promotion and Rollback referencing the same lineage.
8. **Negative Continuity Break Test (`HV2-12`):** Replacing `R1` with a second distinct receipt `R2`, altering `output_digest`, or swapping `experiment_metrics_output.json` at ANY hop (`S4-A`, `S4-B`, `T10`, `T11`, or `S5-C`) MUST fail closed with zero UPKB writes and zero Promotion mutations.

---

## 9. Acceptance & Conformance Matrix (`HV2-01`–`HV2-16`, 16 Unique Isolated Nodes)

Every criterion maps 1-to-1 to a unique unittest node (`unique_test_nodes == 16`) executed live from committed Git `HEAD` via `git -c core.autocrlf=false archive <HEAD>` in isolated `python -B` subprocesses with zero-exemption strict clean-worktree enforcement (`git status --porcelain=v1 --untracked-files=all --ignored`) and `PYTHONDONTWRITEBYTECODE=1`:

| ID | Group | Test Scenario | Required Pass Condition |
|---|---|---|---|
| `HV2-01` | Contract | Closed `tool_parameters` schema, rejection of verdict/epistemic/causal overrides, non-finite/bool params, and authorization path parity (no bypass) | All forbidden params rejected fail-closed; valid run passes full `ExecutionAuthorization` + `ExecutionBindingManifest` checks |
| `HV2-02` | Determinism | Repeated runs on same staged corpus + cross-OS expected golden digest/metrics check | Bit-identical `experiment_metrics_output.json`, `evidence_diagnostics.json`, and `worker_source_sha256` |
| `HV2-03` | Split & Leakage | Clean chronological split (`False`) + 4 adversarial datasets: temporal overlap, entity overlap (exact string identity, no case-folding), exact duplicate row, and repeated observation key (tracked separately) | Exact leakage flags & counts; leakage datasets fail `S4` `CRITIC_CHK_05` and block `T10` with zero UPKB/staging writes |
| `HV2-04` | OOD & Domains | Clean in-distribution (`False`) + unseen holdout domain (`domain_ood_detected=True`), z-score feature shift (`feature_ood_detected=True`), zero-variance train (`std==0`) shift, raw-unit `ood_range_margin` violation, and out-of-scope `ResearchTask.domains` | Exact separated OOD flags; OOD & domain mismatch force `S4` `ABSTAIN` and block `T10` |
| `HV2-05` | Multi-File CSV | Multi-file lexicographical ingestion + cross-file duplicates + negative cases: duplicate headers, mismatched schemas, malformed rows, bad UTF-8/BOM, symlinks, path traversal, empty file, row/size/file cap exceedance | Valid multi-file dataset succeeds deterministically; every malformed/abusive input fails closed (Exit `90`, zero output metrics) |
| `HV2-06` | Metrics & Controls | Exact verification of `chronological_threshold_prob_v2` (Laplace probabilities, F1, Brier, `f1_zero_denom`, single-class Exit `92`) + all 3 `negative_control_mode` (`shuffled_labels`, `time_shifted`, `null_baseline`) + zero holdout leakage into training | Exact match to hand-verified reference formulas; single-class train fails closed |
| `HV2-07` | Linux Isolation | Real `bubblewrap` OS isolation verification on Linux runner: network disabled (`--unshare-net`), read-only dataset mount, no repo access, empty env, `tmpfs` output quota, non-root namespace | Verified live on `ubuntu-latest` (`bubblewrap`); skips cleanly only on non-Linux hosts with explicit platform tag |
| `HV2-08` | Windows Isolation | Real `AppContainer` + Win32 Job Object isolation verification on Windows runner: zero internet capability, scoped ACLs, no repo access, output quota monitor, handle-verified staging | Verified live on `windows-latest` (`AppContainer`); skips cleanly only on non-Windows hosts with explicit platform tag |
| `HV2-09` | Source Integrity | Pre-launch `worker_bytes` SHA-256 verification (Linux & Windows) + tampered source rejection BEFORE launch + `ExecutionReceipt v1.tool_identity.code_revision == HANDLER_V2_SOURCE_SHA256[:40]` | Tampered source raises `pinned_worker_entrypoint_integrity_failure` before spawn; intact run binds exact `code_revision` into receipt |
| `HV2-10` | Artifact Integrity | Clean unique output directory, atomic output publication, `experiment_metrics_output_sha256` cross-binding, partial/missing output fails closed, output quota enforcement | All output digests verified; partial/oversized outputs yield `execution_succeeded=False` |
| `HV2-11` | Independent Verifier | Separate-implementation read-only `verify_handler_v2_evidence_diagnostics()` passes on real sandbox outputs and fails closed on single-field tamper of metrics, diagnostics, file hashes, or `worker_source_sha256` | Zero side effects; 100% tamper detection |
| `HV2-12` | Receipt Continuity | Positive single-receipt binding + negative continuity breaks: substituted receipt `R2`, mutated `output_digest`, swapped `experiment_metrics_output.json`, mismatched `isolated_trial_receipt_digest` | Every broken continuity link aborts fail-closed with zero UPKB writes and zero Promotion mutations |
| `HV2-13` | Fail-Closed Propagation | S3 non-zero exit / leakage / OOD / negative-control failure propagated through `S4-A` -> `S4-B` -> `S5-A` -> `S5-B` -> `S5-C` | Zero staging rows, zero UPKB bytes modified, zero Promotion requests or active artifact changes |
| `HV2-14` | Regression & Freeze | Legacy v1 `scientific_center.chronological_holdout_eval` (`1.0.0`) still forces honest `ABSTAIN` (`S4-28` / `S5-31` Part 1 semantics preserved); `DEFAULT_TOOL_ALLOWLIST_REGISTRY` unchanged; `PipelineConfig.evidence_mode="v1"` untouched; `UPKB/tools/validate_upkb.py` PASS | 100% backward compatibility preserved |
| `HV2-15` | **Single-Receipt Real E2E** | **Zero synthetic evidence:** Live real OS sandbox (`bubblewrap` on Linux / `AppContainer` on Windows) running `chronological_holdout_eval_v2` -> **ONE `ExecutionReceipt v1`** -> `verify_handler_v2_evidence_diagnostics()` -> `S4-A (APPROVE_FOR_VERIFICATION)` -> `S4-B (VERIFIED_PROPOSAL + VerificationAttestation v1)` -> `S5-A (T10)` -> `S5-B (T11 on real 0001–0006 UPKB DB: ASSERT_NEW/SUPERSEDE/RETRACT + verify_upkb_world_integrity() PASS)` -> `S5-C (SHADOW -> CANARY -> ACTIVE + PromotionRevocation rollback)` | Passes live on BOTH Linux `bubblewrap` and Windows `AppContainer` hosted CI runners with zero synthetic fixtures |
| `HV2-16` | Live Matrix | Live isolated 16-unique-node `git -c core.autocrlf=false archive <HEAD>` conformance matrix with zero-exemption `--ignored` clean-worktree check and honest `trust_tier="ci_same_host_supervisor"`, `external_anti_rollback=False` | `unique_test_nodes == 16`, `all_passed == True`, `strict_worktree_clean_verified == True` |

*(Note on `HV2-07` / `HV2-08` inside `HV2-16` live matrix: On Linux, `HV2-07` executes live `bubblewrap` isolation checks while `HV2-08` verifies Windows-backend capability probe / static guard without skipping the node (`passed=True`, `platform_scoped_check=True`); symmetrically on Windows, `HV2-08` executes live `AppContainer` isolation checks while `HV2-07` verifies Linux-backend capability probe / static guard without unittest skip — ensuring `16/16` non-skipped PASS on both OSes while explicitly recording which OS sandbox ran live!)*

---

## 10. Two-PR Sequential Delivery Plan

1. **PR 1 (`W5-S3-HANDLER-V2-0` — This PR, Docs Only):**
   - Adds ONLY `docs/W5_S3_HANDLER_V2_EVIDENCE_CONTINUITY_SPEC_2026-12-30.md`.
   - **Zero code edits, zero code unfreezing.**
   - Requires independent GPT `APPROVE` on exact HEAD + green CI + squash merge into `main`.
2. **PR 2 (`W5-S3-HANDLER-V2-A` — Implementation & Live Single-Receipt E2E — Requires Separate Explicit Authorization):**
   - Branches strictly from verified post-PR-1 `origin/main`.
   - Adds `scientific_center/w5_handler_v2.py` + exports in `scientific_center/__init__.py` + additive v2 dispatch in ONLY `scientific_center/w5_linux_sandbox.py` and `scientific_center/w5_windows_sandbox.py` + `tests/test_w5_s3_handler_v2_e2e.py` + CI registration in `.github/workflows/factory-core-tests.yml`.
   - Requires 4/4 hosted Linux + Windows CI PASS (including live single-receipt `HV2-15` E2E on both `bubblewrap` and `AppContainer` and 16/16 `HV2-16` live matrix), independent GPT `APPROVE` on exact HEAD, squash merge, and green post-merge CI + `Trusted GitHub Actions Evidence Collector`.
