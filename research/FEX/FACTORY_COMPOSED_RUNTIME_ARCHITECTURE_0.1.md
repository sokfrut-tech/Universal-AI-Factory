# Universal AI Factory — Composed Runtime Architecture 0.1

Date: 2026-12-20
Status: research architecture proposal; not an implementation or language decision.

## Design objective

Combine the strongest properties of the current research without creating a multi-runtime dependency tangle. Separate task intent, trusted orchestration, optional extension execution and research/ML integration.

## Four layers with distinct authority

### Layer 0 — FEX: declarative intent, no execution authority

FEX describes a bounded DAG, operation identifiers, typed inputs, dependencies, resource requests, effect/retry/cancellation declarations and evidence requirements.

FEX:
- contains no shell commands, source code, imports, dynamic loading or unrestricted paths;
- cannot install or widen trusted capabilities;
- is parsed and semantically validated before scheduling;
- has no authority to release reservations, mark evidence verified or override the ledger;
- remains language-neutral and is suitable for exchange between agents.

The plan's capability profile is only a selector. The host resolves it against an authenticated, versioned profile.

### Layer 1 — trusted native control plane

One small native host owns:
- authoritative SQLite ledger and schema migrations;
- attempt IDs, fencing tokens, reservations and durable recovery;
- admission control, DRR fairness, queue bounds and backpressure;
- worker supervision and cancellation/reconciliation;
- evidence hashing, verification and report publication;
- trusted capability resolution and resource ceilings.

Rust is the default candidate for the first implementation spike because the authority boundary is security- and state-sensitive. Zig remains a measured alternative for small platform adapters or if the same workload demonstrates a material footprint/operational advantage. Do not ship two competing control planes.

The existing Python Factory remains the authoritative fallback during shadow comparison. Python can continue research, ML, notebook and model-adapter work without being embedded into every target deployment.

### Layer 2 — optional Wasm extension sandbox

WAMR may host narrowly scoped, separately versioned compute extensions where there is a concrete need for third-party or independently deployable code.

Default policy:
- no WASI filesystem/network preopens;
- no shell, process, raw SQL, ledger or supervisor imports;
- only narrow versioned host functions and opaque capability handles;
- explicit module hash/signature, ABI/import allowlist and module-version checks;
- bounded linear memory, stack, execution budget and concurrency;
- trap/timeout does not imply rollback of external side effects.

Wasm modules must not own ledger authority, reservation release, fencing creation or verifier decisions. The native host owns these.

WAMR is not required for FEX, the core coordinator or ordinary first-party operations. It is an optional extension runtime, not a mandatory dependency.

### Layer 3 — research and ML ecosystem

Python remains outside the smallest production control-plane package where possible:
- experiments and scientific analysis;
- model providers/adapters;
- evaluation and simulation;
- authoring tools that compile to FEX.

A remote or optional Python adapter can communicate through a versioned protocol. A device/edge deployment need not ship the entire research environment.

## Why this composition is preferable

| Concern | Chosen layer | Why it belongs there |
|---|---|---|
| Portable task intent | FEX | Declarative and non-executable; no runtime lock-in |
| Authorization and state | Native host | One authority for ledger, fencing and evidence |
| Fair scheduling | Native host | Global quotas/fairness cannot be delegated to independent plugins |
| Untrusted optional compute | Wasm/WAMR | Narrow imports and per-module budgets |
| ML and experimentation | Python | Avoid forcing large ML ecosystem into minimal runtime |
| Platform-specific process control | Native adapter | Requires OS-specific handles and authoritative termination evidence |

## Cross-layer invariants

1. **One ledger authority.** No Python helper or Wasm module may independently finalize task state or release a reservation.
2. **One capability authority.** Only the trusted host profile grants operations. FEX declarations and Wasm imports cannot broaden it.
3. **Attempt fencing.** Every worker result is bound to an attempt ID and fencing token. Stale results are rejected.
4. **No early resource release.** Lease expiry or timeout is not proof of process termination. Keep resources reserved until authoritative termination or reconciliation.
5. **Idempotency is capability-owned.** Caller-provided keys do not convert non-idempotent operations into idempotent ones.
6. **Evidence is separate from execution.** Worker output is untrusted until the independent verifier accepts it.
7. **Deterministic intent, explicit nondeterminism.** FEX DAG order and validation are deterministic; time, network, randomness and external state are capabilities and must be represented explicitly.
8. **Versioned boundaries.** FEX version, profile version, operation implementation version, host ABI and Wasm import ABI are independent versioned contracts.
9. **Bounded resource use.** Global coordinator enforces CPU/memory/provider slots; Wasm runtime enforces module-local memory/stack/fuel where supported.
10. **Fallback is explicit.** Unsupported native supervisor features result in reconcile_required, not optimistic retry or reservation release.

## Rollout sequence (gated)

### Stage A — prove semantics
- Complete FEX Python reference tests and structural schema validation.
- Pin JCS canonicalization only after cross-language vectors and numeric constraints are agreed.
- Add Rust validator and require exact corpus parity.
- Add Zig validator only as a second independent implementation after Rust corpus stabilizes.

### Stage B — measure a leaf native component
- Implement one CLI workload: FEX validate, deterministic DAG, SQLite attempt transaction, reserve/release, stale fencing rejection.
- Compare Python baseline and Rust. Add Zig if Rust does not meet a target or to test the alternative hypothesis.
- Measure full install bundle, shared libraries, RSS/PSS, startup, p50/p95, CPU, build cache and reproducibility.

### Stage C — shadow integration
- Keep Python authoritative.
- Native validator computes a shadow decision; compare exact outputs, error codes, ledger state hashes and failure paths.
- Do not let shadow code reserve or release production resources.
- Enable only after negative and crash-recovery parity.

### Stage D — optional Wasm spike
- Only if extension isolation is a concrete requirement.
- Run a pure bounded hash/transform module with no ambient imports.
- Measure full host+module+runtime footprint and adversarial behavior.
- Keep module execution outside ledger and scheduler authority.

### Stage E — limited cutover
- Move one leaf capability behind the native boundary.
- Keep rollback to Python, schema stable and ledger language-neutral.
- Expand only after production-like fault tests and target-device measurements.

## Non-goals

- Rewriting the whole Factory in Rust or Zig.
- Replacing Python ML libraries with Wasm.
- Running a scheduler inside every Wasm module.
- Shipping Python, Rust, Zig and WAMR runtimes in every installation.
- Inventing a general-purpose FEX language or arbitrary plugin scripting.
- Treating small upstream runtime-size claims as application footprint measurements.

## Evidence still required

- Rust/Python same-workload parity and actual deploy/RSS measurements.
- Zig comparison only where it can change a decision.
- JCS cross-language byte vectors and decision on large integer representation.
- Native process supervisor tests on Linux, Windows and Android/Termux.
- WAMR full bundle and adversarial module measurements if the optional sandbox proceeds.
- Full crash/power-loss tests for SQLite reservation recovery; existing reopen tests are not power-loss proof.

## Decision summary

Recommended target architecture: FEX + one trusted native control plane (Rust candidate) + optional WAMR extension sandbox + Python research/ML adapters.

Zig is a competing implementation candidate, not an additional required runtime. WAMR is optional, not part of the critical path. No production migration is authorized by this research note.
