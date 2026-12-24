# W5-S3-0 — Controlled Sandbox Execution: Design, Threat Model, and Security Freeze

**Status:** `W5_S3_0_DESIGN_AND_SECURITY_FREEZE / NO_RUNTIME_CODE / NOT_IMPLEMENTED / NOT_VERIFIED`  
**Date:** 2026-12-24  
**Baseline:** `main@d3d3c350fcbe999751257656d3b1de6ce9c3ab14` (after PR #72 `W5-S2-B` merge & green post-merge CI `51565589379` + `51565721770`)  
**Parent Contract Freeze:** `docs/W5_S0_CONTRACT_FREEZE_2026-12-24.md`  
**Predecessor Design:** `docs/W5_S2_DESIGN_AND_ACCEPTANCE_2026-12-24.md`

---

## 1. Strict Scope Boundary of `W5-S3-0`

This document freezes the architecture, trust boundaries, threat model, cryptographic contracts, OS isolation requirements, resource limits, recovery semantics, and 32 security acceptance criteria (`S3-01`–`S3-32`) for **W5-S3 (Controlled Sandbox Execution)**.

**Explicitly excluded from `W5-S3-0`:**
- **ZERO** runtime execution code, sandbox backends, or authorization verifiers.
- **ZERO** modifications to frozen `UPKB/SCHEMA/w5/*.schema.json` (specifically `execution_receipt.schema.json` and `experiment_spec.schema.json` remain untouched with `additionalProperties: false`).
- **ZERO** modifications to `UPKB/tools/validate_w5_contracts.py`, `UPKB/SCHEMA/w5/state_transitions.json`, `W5-S1`, or `W5-S2`.
- **ZERO** new SQL migrations, authoritative UPKB writes, or changes to `PipelineConfig.evidence_mode="v1"`.

---

## 2. Three-Role Architecture & Trust Boundaries

An `ExperimentSpec` emitted by `W5-S2-B` is strictly a declarative proposal and **never** authorizes or triggers execution. `W5-S3` enforces separation of duties across **three distinct roles**:

| Role | Responsibility | Trust Boundary & Identity Rule |
|---|---|---|
| **Authorizer** (`issued_by`) | Evaluates policy and signs a single-use, bounded `ExecutionAuthorization v1` grant for a specific experiment run. | MUST hold an externally pinned, non-revoked Ed25519 key (`pinned_authorizer_pubkeys`). **MUST satisfy `issued_by != executor_id` and `issued_by != attestor_id`.** |
| **Executor** (`executor_id`) | Validates inputs, binding manifest, and grant; invokes ONLY a statically registered, pinned scientific handler for `(tool_id, version, code_revision)` inside the Supervisor-managed sandbox. | **NEVER acts as root of trust for itself.** An Executor signature proves key possession only; it NEVER proves sandbox isolation, resource enforcement, or artifact authenticity. |
| **Supervisor / Attestor** (`attestor_id`) | Enforces OS-level sandbox isolation, resource limits, single-active lock, and process-tree termination; independently hashes input/output artifacts and signs `ExecutionTelemetryEnvelope v2`. | **MUST satisfy `attestor_id != executor_id` and `attestor_id != issued_by`** with a distinct externally pinned key (`pinned_attestor_pubkeys`). |

### Honest Threat-Model Disclosure (Same-Host CI vs. Production-Grade Isolation)
- In **production-grade deployments**, the Supervisor/Attestor MUST execute outside the Executor privilege domain (e.g., separate OS user/service account, cgroup/container daemon, or isolated attestation service) with private signing keys stored in constant-time `cryptography` Ed25519 or an isolated signing service (never pure-Python fallback, inheriting `W5-S0` Section 4.2).
- In **self-contained local/CI conformance environments** where Supervisor and Executor share a runner host user, Supervisor signatures prove telemetry integrity and code-path compliance within that trust tier, **not** hardware-rooted immunity against a compromised host administrator. Every telemetry envelope MUST explicitly declare `trust_tier` (`"ci_same_host_supervisor"` vs. `"isolated_privileged_supervisor"`) inside `sandbox_capability_report` so consumers never confuse CI-level checks with production root-of-trust guarantees.

---

## 3. Cryptographic Canonicalization, Signatures & Revocation

1. **Canonical Signing Input (RFC 8785 JCS + Domain Separation):**
   - Every S3 signed artifact (`ExecutionAuthorization v1`, `ExecutionTelemetryEnvelope v2`) MUST define exact signing bytes:
     ```
     signing_payload = domain_tag_utf8 + b"\x00" + sha256(jcs_canonical_utf8(unsigned_object)).digest()
     ```
   - Domain separation tags:
     - `factory.w5.execution-authorization.v1`
     - `factory.w5.execution-telemetry-envelope.v2`
   - `jcs_canonical_utf8` MUST implement **RFC 8785 (JSON Canonicalization Scheme)** — NOT merely Python `json.dumps(..., sort_keys=True)` — including IEEE 754 shortest round-trip number formatting, UTF-16 code-unit key ordering, and strict rejection of duplicate JSON keys, `NaN`, `Infinity`, `-Infinity`, and non-JSON types.
   - Public keys are encoded as 64-character lowercase hex (32-byte raw Ed25519 public key); signatures are encoded as 128-character lowercase hex (64-byte raw Ed25519 signature); `signature_algorithm` MUST equal `"Ed25519"`; `key_id` is mandatory and bound into the signed object.
   - Production signing keys MUST use constant-time `cryptography` Ed25519 or an isolated signing service; pure-Python fallback is forbidden for production key material.

2. **Trust Anchor Freshness, Key Revocation & Grant Revocation:**
   - Verifiers MUST check an immutable external `TrustBundle` containing:
     - `trust_bundle_version`, `issued_at`, `expires_at`, `max_age_seconds`
     - `pinned_authorizer_pubkeys: Mapping[agent_id, Mapping[key_id, pubkey_hex]]`
     - `pinned_attestor_pubkeys: Mapping[agent_id, Mapping[key_id, pubkey_hex]]`
     - `revoked_key_ids: frozenset[str]` and `revoked_pubkeys: frozenset[str]`
     - `revoked_authorization_ids: frozenset[str]` (revokes a specific grant even while the authorizer key remains valid!)
     - `revocation_snapshot_version` and `revocation_snapshot_observed_at`
   - **Fail-closed rules:**
     - Missing, expired, or stale `TrustBundle` / revocation snapshot → **REJECT** (`TRUST_ANCHOR_STALE_OR_UNAVAILABLE`).
     - Unknown `key_id`, key mismatch vs. external pin, revoked key, or revoked `authorization_id` → **REJECT**.
     - Grant validity window: `issued_at <= now <= expires_at`, `(expires_at - issued_at) <= max_grant_ttl_seconds` (default `3600s`), `(issued_at - now) <= max_future_skew_seconds` (default `60s`).
     - Timestamp & revocation checks MUST run **twice**: once upon receipt of the grant AND again immediately before spawning the sandboxed process.

---

## 4. Versioned S3 Contracts (Zero Edits to Frozen W5-S0 Schemas)

All three S3 contracts enforce `additionalProperties: false` and never alter frozen `UPKB/SCHEMA/w5/*.schema.json`.

### 4.1 `ExecutionBindingManifest v1` (`factory.w5.execution-binding-manifest@1`)
Bridges `W5-S2-B` to `W5-S3` without modifying frozen `ExperimentSpec` (which embeds tool version/revision/registry/parameters inside `protocol_digest` rather than top-level fields):
- `contract`: `"factory.w5.execution-binding-manifest"`, `contract_version`: `1`
- `manifest_id`, `project_id`, `research_task_id`, `hypothesis_id`, `experiment_id`
- `research_task_digest`, `hypothesis_set_digest`, `evidence_bundle_digest`, `evidence_bundle_provenance_digest`
- `experiment_spec_digest`, `protocol_digest`
- `tool_id`, `tool_version`, `tool_code_revision` (lowercase 40-hex), `tool_registry_version`, `tool_registry_digest`
- `tool_parameters` (canonical closed object) and `tool_parameters_digest` (64-hex SHA-256)
- `dataset_fingerprint` (64-hex SHA-256) and `dataset_manifest_digest` (64-hex SHA-256)
- `sandbox_policy_digest`, `resource_policy_digest`
- `execution_request_digest` (64-hex SHA-256 over canonical JCS of all binding fields above)
- **Independent recomputation rule:** Before accepting any grant, the S3 verifier independently recomputes `experiment_spec_digest`, `protocol_digest` (from the full canonical protocol material bound in the manifest + `ExperimentSpec`), `tool_registry_digest` (from the live `ToolAllowlistRegistry.verify_integrity()`), `tool_parameters_digest`, `dataset_manifest_digest`, and `execution_request_digest`. Any single-bit mismatch aborts fail-closed **before** reserving any grant or creating any process.

### 4.2 `ExecutionAuthorization v1` (`factory.w5.execution-authorization@1`)
Single-use Ed25519-signed execution grant:
- `contract`: `"factory.w5.execution-authorization"`, `contract_version`: `1`
- `authorization_id`, `nonce` (minimum 32 hex chars / 128-bit entropy), `issued_by`, `issued_at`, `expires_at`
- `audience` (explicit target runtime/environment identifier), `executor_id`, `execution_request_digest`
- `project_id`, `experiment_id`, `experiment_spec_digest`, `protocol_digest`
- `tool_id`, `tool_version`, `tool_code_revision`, `tool_registry_digest`
- `max_wall_seconds`, `max_memory_mb`, `max_cost_usd`, `sandbox_mode` (`"readonly_fixture"` | `"isolated_tempdir"` | `"container"`)
- `authorization_policy_digest`
- `signature_algorithm` (`"Ed25519"`), `key_id`, `signature` (128-hex)

### 4.3 `ExecutionReceipt v1` (Frozen W5-S0) + `ExecutionTelemetryEnvelope v2` (`factory.w5.execution-telemetry-envelope@2`)
- **`ExecutionReceipt v1`** MUST pass frozen `UPKB/SCHEMA/w5/execution_receipt.schema.json` + `UPKB/tools/validate_w5_contracts.py` verbatim.
- **S3 semantic rule (without editing W5-S0 schema):** `ExecutionReceipt.evidence_provenance_receipt_sha256` is **MANDATORY** in S3 and MUST equal `sha256(jcs_canonical_utf8(telemetry_envelope))`.
- **`ExecutionTelemetryEnvelope v2`** contains:
  - `contract`: `"factory.w5.execution-telemetry-envelope"`, `contract_version`: `2`
  - `execution_id`, `experiment_id`, `project_id`, `executor_id`, `attestor_id`
  - `authorization_id`, `nonce`, `authorization_digest`
  - `experiment_spec_digest`, `protocol_digest`, `tool_registry_digest`, `execution_request_digest`
  - `sandbox_policy_digest`, `resource_policy_digest`
  - `termination_reason` (`"COMPLETED"` | `"TIMEOUT"` | `"RESOURCE_LIMIT_EXCEEDED"` | `"CRASH"` | `"CANCELLED"` | `"SANDBOX_UNAVAILABLE"` | `"SUPERVISOR_ABORTED"`)
  - `exit_status` (integer matching `ExecutionReceipt.exit_status`), `execution_succeeded` (`bool`, strictly `True` ONLY if `exit_status == 0` AND `termination_reason == "COMPLETED"` AND all artifact digests verified)
  - `resource_usage` (`wall_seconds`, `cpu_seconds`, `peak_memory_mb`, `output_bytes`, `artifact_count`)
  - `artifact_manifests[]` (`relative_path`, `size_bytes`, `sha256`) and `output_digest` (matching `ExecutionReceipt.output_digest`)
  - `authorization_verification_result` (`verified`, `key_id`, `trust_bundle_version`, `revocation_snapshot_version`, `checked_at`)
  - `sandbox_capability_report` (`os`, `backend_id`, `sandbox_mode`, `trust_tier`, `enforced_controls[]`, `unenforced_controls[]`)
  - `signature_algorithm` (`"Ed25519"`), `key_id`, `signature` (128-hex signed by `attestor_id`)
- **Mutual binding:** Receipt and Envelope MUST carry identical `execution_id`, `experiment_id`, `project_id`, `executor_id`, `output_digest`, and `exit_status`.

---

## 5. Persistent Anti-Replay Ledger & Crash Recovery Semantics

1. **Persistent Local Execution Ledger (`ExecutionLedgerStore`):**
   - **MUST NOT** be purely in-memory (`:memory:` forbidden for production anti-replay guarantees; persistent SQLite file with `WAL` + `synchronous=FULL` + `BEGIN IMMEDIATE` required).
   - Strictly isolated from authoritative UPKB SQL Core (`0001–0006`) and World Intelligence DBs via read-only `?mode=ro` preflight check (same fail-closed isolation boundary as `EphemeralW5S2Store`).
   - Enforces `UNIQUE(authorization_id)` and `UNIQUE(nonce)` plus a single-active lock table `w5_s3_active_locks(experiment_id PRIMARY KEY, execution_id, owner_pid, owner_token, acquired_at)` (`T05`).
2. **Grant Lifecycle States (Monotonic, Irreversible):**
   - `ISSUED` → `RESERVED` (atomic `BEGIN IMMEDIATE` commit **before** process spawn, together with active `experiment_id` lock) → `STARTED` (Supervisor confirms process spawn) → `CONSUMED` (terminal completed execution) or `BURNED` (cancelled, crashed, timed out, or supervisor crash between `RESERVED` and `STARTED`).
   - **Zero reuse guarantee:** Any grant in `RESERVED`, `STARTED`, `CONSUMED`, or `BURNED` can **NEVER** be reused. Re-running an experiment after crash, timeout, or cancellation ALWAYS requires a newly signed `ExecutionAuthorization v1` with fresh `authorization_id` and `nonce`.
   - **Crash recovery:** On startup after a supervisor crash, any stale `RESERVED` or `STARTED` record whose owner process is dead transitions monotonically to `BURNED` / `SUPERVISOR_ABORTED` (`exit_status != 0`, `execution_succeeded = False`) and releases the dead active lock safely (verifying owner token, never stealing a live process lock).
3. **Snapshot / Backup Rollback Threat Model:**
   - SQLite `BEGIN IMMEDIATE` prevents concurrent double-spend within one database instance, but local SQLite alone CANNOT defend against an adversary who restores an older filesystem snapshot of the ledger DB.
   - Protecting against DB rollback requires an external monotonic anti-rollback checkpoint or external authorization consumption service (`S3-13`). When no external anti-rollback service is configured, the ledger MUST record `external_anti_rollback=False` in `sandbox_capability_report` and never claim snapshot-rollback immunity.

---

## 6. Canonical Dataset Manifest & Cross-Platform Sandbox Isolation

### 6.1 Canonical `dataset_manifest` (`dataset_fingerprint`)
`dataset_fingerprint` is computed as `sha256(jcs_canonical_utf8(dataset_manifest))` over:
- `schema_version`: `1`
- `entries[]`: sorted lexicographically by normalized POSIX `relative_path`, each with `{relative_path, size_bytes, sha256}`
- `total_size_bytes`, `entry_count`
- **Mandatory fail-closed rules before launch:**
  - POSIX `/` separators only; reject absolute paths, `..` traversal, symlinks, hardlinks (`st_nlink > 1` where detectable), Windows reparse points, FIFOs/devices/sockets, file-count or total-byte quota violations, and unverified archive extraction (zip-slip / decompression bomb protection).
  - Re-hash all dataset files immediately before spawning the sandbox process and assert exact match against `ExperimentSpec.dataset_fingerprint`.

### 6.2 Platform-Specific Sandbox Backends (No False Equivalence, No Weak Fallback)
`python -I -S`, stripped environment variables, and a dedicated temporary `cwd` are **defense-in-depth hardening ONLY** — they are **NOT** a security sandbox.

| Security Control | Linux Sandbox Backend (`W5-S3-B`) | Windows Sandbox Backend (`W5-S3-C`) |
|---|---|---|
| Filesystem isolation | Mount namespace (`unshare`/bubblewrap) or read-only bind mounts + dedicated writable `output_dir` | Restricted working dir + ACL/handle-based path validation + reparse-point / junction rejection |
| Memory limit | `cgroups v2` (`memory.max`) + `RLIMIT_AS` defense-in-depth | Windows Job Object (`JOB_OBJECT_LIMIT_JOB_MEMORY` / `PROCESS_MEMORY`) |
| CPU limit | `cgroups v2` (`cpu.max`) + `RLIMIT_CPU` | Windows Job Object CPU rate control + Supervisor watchdog |
| Process-tree termination | New process group (`setsid`) + `cgroup.kill` / `os.killpg(SIGKILL)` | Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, assigned suspended BEFORE resume) + `TerminateJobObject` |
| Network isolation | Network namespace (`CLONE_NEWNET`, loopback/no-egress) / OS policy | AppContainer / Windows Filtering Platform or firewall policy |
| Handler dispatch | Static pinned runtime bundle only; zero user Python/shell; zero imports from writable `output_dir`; zero host secrets/tokens/signing keys in `env` | Same strict static handler dispatch & zero-secret `env` contract |

**Fail-closed backend policy (`S3-22`):** If a required OS control for the requested `sandbox_mode` / security profile is unavailable on the current host, execution MUST abort with `termination_reason="SANDBOX_UNAVAILABLE"` — **NEVER** silently downgrade to an unisolated subprocess!

---

## 7. Three-Tier Resource Limits & `$0.00` Offline Cost Policy

Effective limits are computed per resource as the exact `min(...)` across all three tiers (using exact numeric comparison, rejecting `NaN`/`Infinity`/`bool`/negative values):
1. **`ExperimentSpec.budget`:** `max_wall_seconds`, `max_memory_mb`, `max_cost_usd`.
2. **`ToolAllowlistEntry.limits`:** `max_wall_seconds`, `max_memory_mb`, `max_cost_usd`, plus S3 tool execution caps (`max_processes`, `max_output_bytes`, `max_input_bytes`, `allowed_sandbox_modes`).
3. **Platform / Policy caps:** `max_cpu_seconds`, `max_processes`, `max_disk_bytes`, `max_single_file_bytes`, `max_artifact_count`, `max_open_files`, `network_egress="DENY"`, `max_concurrent_experiments`.

**`$0.00` Cost Policy:**
- `$0.00` is enforced strictly by running ONLY in the verified offline profile (`network_egress="DENY"`, zero external paid APIs). If a tool or request requires external network/metered APIs without an authoritative cost-enforcement meter, execution fails closed.

---

## 8. `EXECUTED` vs. `SUCCESS` & Forbidden Transitions

- `T06_RUNNING_TO_EXECUTED` in frozen `state_transitions.json` records that execution terminated and emitted a schema-valid `ExecutionReceipt v1`. It does **NOT** assert scientific or operational success.
- **Outcome semantics:**
  - `exit_status == 0` AND `termination_reason == "COMPLETED"` AND verified receipt + envelope + artifact digests → `execution_succeeded = True` (eligible for subsequent independent Critic & Verifier review in `W5-S4`).
  - `TIMEOUT`, `CRASH`, `CANCELLED`, `RESOURCE_LIMIT_EXCEEDED`, `SUPERVISOR_ABORTED`, or `exit_status != 0` → `execution_succeeded = False` (never treated as success).
  - Pre-launch authorization/binding failure → no execution occurs, no `ExecutionReceipt` emitted.
- **Absolute Prohibitions (even after S3 completion):**
  - NO arbitrary user Python, shell commands, or arbitrary callbacks.
  - NO unrestricted network access and NO host secrets/credentials/signing keys in worker `env`.
  - NO direct authoritative UPKB writes (`0001–0006`) and NO direct state-machine commits by Executor.
  - NO automatic `VERIFIED`, `PUBLISHED`, or `PROMOTED` transitions.
  - NO automatic retry after crash/timeout and NO reuse of any grant after `RESERVED`.
  - NO silent fallback to a weaker sandbox when required backend isolation is unavailable.

---

## 9. Security Acceptance Matrix (`S3-01` – `S3-32`)

Every conformance test for `S3-01`–`S3-32` MUST emit a structured test record containing: `criterion_id`, `attack_scenario`, `test_input`, `expected_invariant`, `observed_outcome`, `evidence_artifact`, `platform`, and `environment_limitations`.

### 9.1 Authorization & Anti-Replay (`S3-01` – `S3-13`)
| ID | Check | Required Fail-Closed Behavior | Target PR |
|---|---|---|---|
| `S3-01` | Valid Ed25519 signature + valid trust bundle | Grant accepted | `W5-S3-A` |
| `S3-02` | Single-field mutation of signed grant | Signature verification fails | `W5-S3-A` |
| `S3-03` | Unknown authorizer key / unpinned key | Fail-closed reject | `W5-S3-A` |
| `S3-04` | Revoked authorizer key (`revoked_key_ids` / `revoked_pubkeys`) | Fail-closed reject | `W5-S3-A` |
| `S3-05` | Revoked `authorization_id` (valid key) | Fail-closed reject | `W5-S3-A` |
| `S3-06` | Expired grant (`now > expires_at`) | Fail-closed reject | `W5-S3-A` |
| `S3-07` | `issued_at` in future beyond allowed skew | Fail-closed reject | `W5-S3-A` |
| `S3-08` | `issued_by == executor_id` (or `== attestor_id`) | Fail-closed reject | `W5-S3-A` |
| `S3-09` | Mismatched `audience` or `executor_id` | Fail-closed reject | `W5-S3-A` |
| `S3-10` | Duplicate `authorization_id` or `nonce` replay | Fail-closed reject | `W5-S3-A` |
| `S3-11` | Concurrent multi-process race on same grant | Exactly one `RESERVED` succeeds | `W5-S3-D` |
| `S3-12` | Process restart after `RESERVED` | Grant stays burned/unusable | `W5-S3-D` |
| `S3-13` | Restored old ledger snapshot | Blocked by external anti-rollback or explicitly disclosed in capability report | `W5-S3-D` |

### 9.2 Immutable Binding (`S3-14` – `S3-21`)
| ID | Check | Required Fail-Closed Behavior | Target PR |
|---|---|---|---|
| `S3-14` | `experiment_spec_digest` mismatch | Execution refused | `W5-S3-A` |
| `S3-15` | `protocol_digest` mismatch (recomputed vs. manifest/spec) | Execution refused | `W5-S3-A` |
| `S3-16` | `tool_registry_digest` mismatch | Execution refused | `W5-S3-A` |
| `S3-17` | `tool_version` or `tool_code_revision` mismatch | Execution refused | `W5-S3-A` |
| `S3-18` | Altered `tool_parameters` vs. `execution_request_digest` | Execution refused | `W5-S3-A` |
| `S3-19` | Altered dataset file vs. `dataset_fingerprint` / manifest | Execution refused | `W5-S3-A` |
| `S3-20` | Budget exceeds any tier limit (`Spec`, `Tool`, `Auth`, `Platform`) | Execution refused | `W5-S3-A` |
| `S3-21` | Modified `sandbox_policy_digest` or `resource_policy_digest` post-auth | Execution refused | `W5-S3-A` |

### 9.3 OS Sandbox Isolation & Resource Limits (`S3-22` – `S3-28`)
| ID | Check | Required Fail-Closed Behavior | Target PR |
|---|---|---|---|
| `S3-22` | Required sandbox backend unavailable | `SANDBOX_UNAVAILABLE`, zero downgrade | `W5-S3-B` / `C` |
| `S3-23` | Outbound network attempt from worker | Blocked at OS level (not Python mock) | `W5-S3-B` / `C` |
| `S3-24` | Path traversal / symlink / hardlink / Windows reparse point | Rejected fail-closed | `W5-S3-B` / `C` |
| `S3-25` | Write attempt outside dedicated `output_dir` | Blocked at OS level | `W5-S3-B` / `C` |
| `S3-26` | Wall-clock timeout exceeded | Entire process tree killed; `TIMEOUT` | `W5-S3-B` / `C` |
| `S3-27` | Memory / CPU / PIDs / disk limit exceeded | Force-terminated at OS level; non-zero exit | `W5-S3-B` / `C` |
| `S3-28` | Concurrent run for same `experiment_id` | Single-active lock rejects second run | `W5-S3-D` |

### 9.4 Receipt Verification, Recovery & Lifecycle (`S3-29` – `S3-32`)
| ID | Check | Required Fail-Closed Behavior | Target PR |
|---|---|---|---|
| `S3-29` | Valid execution emits `ExecutionReceipt v1` + signed `TelemetryEnvelope v2` | All digests, signatures, and mutual bindings verify | `W5-S3-A` / `D` |
| `S3-30` | Output artifact tampered after execution | `output_digest` / manifest verification fails | `W5-S3-A` / `D` |
| `S3-31` | Worker crash / cancellation / supervisor restart | Zero false success; grant permanently `BURNED` | `W5-S3-D` |
| `S3-32` | Attempted authoritative UPKB write or `VERIFIED`/`PROMOTED` commit | Zero writes; strictly forbidden | `W5-S3-A` / `D` |

---

## 10. Five-PR Sequential Delivery Plan

1. **`W5-S3-0` (This PR — Design & Security Freeze):** Documentation only; zero runtime code; audited & merged first.
2. **`W5-S3-A` (Authorization, Binding & Receipt Verification):** RFC 8785 JCS canonicalizer, `TrustBundle`, `ExecutionAuthorization v1` verifier, `ExecutionBindingManifest v1` verifier, `ExecutionLedgerStore` (anti-replay + active locks), `ExecutionReceipt v1` + `ExecutionTelemetryEnvelope v2` verifier. **Zero subprocess execution.**
3. **`W5-S3-B` (Linux Sandbox Backend):** Linux OS-enforced isolation, process-tree cleanup, real OS tests for `S3-22`–`S3-27`.
4. **`W5-S3-C` (Windows Sandbox Backend):** Independent Windows Job Object (`KILL_ON_JOB_CLOSE`), ACL/reparse checks, real Windows CI tests for `S3-22`–`S3-27`.
5. **`W5-S3-D` (Lifecycle, Recovery & Cross-Platform Conformance):** End-to-end crash recovery, timeout, cancellation, multi-process race (`S3-11`), restart anti-replay (`S3-12`), single-active lock (`S3-28`), and full `S3-01`–`S3-32` conformance evidence report.
