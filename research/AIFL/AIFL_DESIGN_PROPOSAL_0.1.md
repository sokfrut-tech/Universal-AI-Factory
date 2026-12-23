# AIFL — Adaptive Intelligence Functional Language (design proposal 0.1)

**Status:** research-only proposal; not adopted; no compiler/runtime exists.
**Parent work:** FEX v0.1/v0.2, compact native-core evaluation, UnhobbleX adaptive-execution research.
**Date:** 2026-12-20.

## 1. Decision to investigate

Investigate a purpose-built language for describing, composing, verifying and scheduling work performed by AI agents and deterministic tools in Universal AI Factory.

AIFL is a working name, not a final product name. Before naming a public project, check name collisions, trademarks and package registries.

The goal is not to create a language that is convenient for one model. Models are replaceable and have no stable personal runtime requirements. The language must be convenient for multiple independent agents, auditable by humans, safe to execute, portable across hosts and cheap to validate.

## 2. Recommended architecture

AIFL should initially be a **typed functional planning language that compiles to FEX**, not a second general-purpose runtime.

Pipeline:

1. Agent or human authors AIFL source.
2. Parser builds a typed immutable AST.
3. Type/effect checker verifies data types, capability use, resource bounds and evidence obligations.
4. Deterministic compiler lowers the accepted program to FEX.
5. Existing trusted FEX validator checks the emitted IR against host-installed capability profiles.
6. Durable Factory ledger owns attempts, reservations, fencing, evidence and terminal state.
7. Native runtime executes only allowlisted capabilities.
8. Independent verifier checks outputs; only verified results can be promoted.

The AIFL compiler must not grant authority. The host capability profile and runtime remain the security boundary. AIFL source, compiled FEX and runtime decisions should all be versioned and hash-linked.

## 3. Functional core

Candidate language properties:

- Immutable values by default; explicit mutable state only inside reviewed capability implementations.
- Pure functions are deterministic and have no I/O.
- Algebraic data types and exhaustive pattern matching.
- Explicit error/result types; no silent exception escape.
- Explicit bounded collections and integer widths.
- Typed task outputs and references; no arbitrary string-based output lookup.
- Deterministic map/set iteration where iteration affects output or scheduling.
- No ambient filesystem, network, process, clock, random or environment access.
- No unbounded recursion, dynamic code loading, eval, reflection or unrestricted loops in the first version.
- Bounded folds/maps over declared finite inputs may be considered after resource accounting is specified.

Pure expressions should be freely optimized only when the compiler can prove the transformation preserves semantics. Effects and ordering barriers must never be reordered by a pure optimizer.

## 4. Effect and capability system

Effects are explicit in function/task signatures. Candidate effect families:

- `Read<Capability>`
- `Write<Capability>`
- `Network<Capability>`
- `Process<Capability>`
- `Model<ProviderProfile>`
- `Clock<ClockPolicy>`
- `Random<SeedPolicy>`
- `Evidence<ArtifactClass>`

These are descriptive types, not permissions by themselves. A compiled program can request an effect, but the host must independently authorize it through a signed/versioned capability profile. No source-level declaration can expand the profile.

Effect classes must distinguish read-only, idempotent, non-idempotent and unknown outcomes. Retries for non-idempotent or unknown operations remain prohibited unless a trusted operation contract proves safe recovery.

## 5. Evidence-aware types

Explore types that make unverified data visibly different from verified data:

- `Raw<T>`: received but not validated.
- `Checked<T, RuleSet>`: passed a named validation rule set.
- `Verified<T, VerifierVersion>`: independently verified under a specified verifier.
- `Artifact<T, Digest>`: immutable artifact reference with content digest.
- `Claim<T, EvidenceSet>`: claim carrying explicit supporting evidence references.

These types must not be forgeable by user-authored source. Only trusted verifier capabilities may construct `Verified` values. A type annotation is not itself proof; the ledger and verifier evidence remain authoritative.

## 6. Resource-aware planning

Every task declares bounded CPU time, memory, wall timeout, output bytes and queue class. The compiler rejects missing or statically excessive bounds; runtime enforces stricter host limits.

The optimizer may propose:
- pure expression fusion;
- common-subexpression reuse for deterministic pure operations;
- bounded parallel execution of independent DAG nodes;
- specialized scheduling policy by workload class;
- sequential fallback when estimated parallel overhead exceeds benefit.

It may not silently change effect order, retry semantics, evidence requirements, resource ceilings or capability scope.

Adaptive scheduling policy is runtime-owned and versioned. It must use measured workload classes, minimum sample counts, drift detection, hysteresis, bounded probes and an authoritative fallback. Do not copy UnhobbleX thresholds as universal constants.

## 7. AI-agent collaboration primitives

Potential high-level constructs:

- `task`: declare a bounded operation.
- `parallel`: declare independent pure or safely isolated branches.
- `sequence`: declare an ordering dependency.
- `choose`: select among strategies using explicit predicates and measured policy data.
- `verify`: require independent verification before a value is promoted.
- `recover`: declare allowed recovery transitions, never arbitrary retry.
- `consensus`: request independent evaluations with a declared quorum and disagreement policy.

The language must not equate multiple model responses with independent evidence automatically. Independence requires distinct evidence paths, model/provider identity records and verifier policy. Consensus cannot override a failed hard safety or integrity gate.

## 8. Illustrative syntax (not a grammar)

```aifl
plan ResearchDigest {
  input sources: List<Raw<SourceRef>> bounded 64

  let checked = sources
    |> map(source => verify_source(source, rules = "source-policy-v1"))
    |> collect_checked()

  let summaries = parallel checked {
    task summarize(source)
      using Model("local-summary-v1")
      budget { cpu_ms: 800, memory: 32 MiB, wall_ms: 5000 }
      effects { model: "local-summary-v1" }
      output: Checked<Summary, "summary-schema-v1">
  }

  task publish(summaries)
    using Capability("report.publish.v1")
    requires evidence(summaries)
    budget { cpu_ms: 200, memory: 8 MiB, wall_ms: 2000 }
}
```

This example is conceptual. It does not define executable syntax, a parser, a permission grant or an actual capability.

## 9. Algorithm research and controlled evolution

Algorithms should live in a versioned registry, not be hidden inside syntax. Each algorithm entry should declare:

- input/output types and semantic contract;
- required capabilities and effects;
- resource model and hard bounds;
- deterministic/non-deterministic classification;
- reference implementation and independent oracle where possible;
- test corpus, adversarial cases and known limitations;
- benchmark workload, environment and confidence intervals;
- version, digest, provenance and rollback target.

A meta-optimizer may generate candidate algorithms or plans in an isolated research environment. Promotion requires:
1. static type/effect/resource validation;
2. shared conformance corpus;
3. differential tests against a reference implementation;
4. property-based and fuzz tests;
5. adversarial and failure-injection tests;
6. paired benchmarks against the current baseline;
7. independent review/verifier approval;
8. staged rollout with automatic rollback on parity or safety failure.

No self-modifying production runtime. No candidate can edit its own trust roots, capability profiles, verifier rules or promotion gate.

## 10. Relationship to FEX and existing languages

- FEX remains the first stable interchange/ execution IR and durable boundary.
- AIFL is a higher-level authoring and composition layer that lowers to FEX.
- Rust is the leading first candidate for trusted parser/compiler/validator/runtime components.
- Zig remains a measured alternative for small native utilities and platform adapters.
- Python remains useful for research, model ecosystems and rapid experiments; it is not required on target devices if a native runtime can execute the compiled plan.
- Do not require WebAssembly or another VM until benchmarks and isolation requirements justify its footprint. Optional sandboxing can be evaluated separately.
- SQLite/on-disk ledger schemas remain language-neutral.

## 11. Critical risks and open questions

1. **Language bloat:** adding a general-purpose language creates a second ecosystem to maintain. Keep v0.1 declarative and finite.
2. **False security:** static types/effects do not replace runtime authorization, process isolation or OS permissions.
3. **False proof:** `Verified<T>` must be minted only by a trusted verifier and tied to evidence/version.
4. **Compiler complexity:** deterministic compilation, canonicalization and source maps need explicit specification.
5. **Optimization unsoundness:** only pure expressions may be freely reordered/fused; effects require barriers.
6. **Resource estimation:** static estimates are imperfect; runtime quotas and cancellation/reconciliation remain mandatory.
7. **AI-generated plans:** treat source and inputs as untrusted; parser limits, type checking and capability allowlists are mandatory.
8. **Version skew:** define language, IR, capability-profile and implementation compatibility independently.
9. **Name collision:** AIFL is provisional and must be checked before public branding.

Open design decisions: syntax vs S-expression/JSON authoring; canonical source representation; type inference scope; effect-row syntax; bounded iteration model; proof/evidence references; compiler implementation language; whether a compact binary format is needed beyond FEX.

## 12. Proposed staged research gates

**Gate A — semantics only**
- Freeze a tiny core: immutable scalars/records/sums, pure functions, finite lists, typed DAG, explicit effects and resource budgets.
- Write grammar and formal operational semantics before compiler implementation.
- Create positive/negative corpus and stable diagnostic codes.

**Gate B — reference compiler**
- Implement parser/type/effect checker and deterministic FEX lowering in Rust.
- Independently implement a small conformance checker in Zig or a second implementation language.
- Require byte-identical canonical FEX output and matching diagnostics for shared fixtures.

**Gate C — useful Factory slice**
- Express a read-only UPKB research workflow and an evidence-validation workflow.
- Compare hand-authored FEX, Python-generated FEX and AIFL-compiled FEX.
- Require exact result/evidence parity and no broader capabilities.

**Gate D — performance and deployment**
- Benchmark same workloads against Python, Rust and Zig baselines on Linux x86_64, ARM64/Android/Termux where feasible and Windows.
- Measure full deploy bundle, stripped executable, shared libraries, idle/peak RSS/PSS, cold start, p50/p95, CPU, build time/cache, parity and failure behavior.
- Do not claim footprint or speed advantages before these measurements.

**Gate E — controlled adaptive optimization**
- Only after correctness and baseline are stable, evaluate workload-specific scheduling and algorithm selection in shadow mode.
- Require reproducible improvements and bounded regression risk before any staged execution.

## 13. Current decision

**Recommendation: investigate AIFL as a small functional DSL that compiles to FEX. Do not yet create a new general-purpose language, VM, package manager or production runtime.**

This preserves the option to discover that FEX plus typed capability contracts is sufficient. If the authoring ergonomics or static guarantees remain inadequate, AIFL can add only the minimum expressive power proven necessary.

No language has been selected for production. No compiler, runtime, performance benchmark or security certification is claimed by this document.
