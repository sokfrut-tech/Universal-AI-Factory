# AIFL design proposal checkpoint — 2026-12-20

## Status
Research-only proposal committed to PR #62. No production language decision, compiler, runtime, benchmark or certification.

## User direction
Investigate whether a purpose-built functional language could make Universal AI Factory more coherent for AI-agent collaboration, deterministic execution, evidence handling, adaptive algorithms and compact deployment.

## Key design correction
Do not optimize for one assistant's presumed personal preferences. Models are replaceable and do not have stable private runtime requirements. Optimize for multi-agent interoperability, human auditability, safety, deterministic behavior, portability and measured deployment cost.

## Proposed AIFL
Working name: Adaptive Intelligence Functional Language (AIFL), provisional; check name collisions/trademarks before public branding.

Recommendation: a small typed functional/declarative authoring DSL that compiles to FEX, not a second general-purpose language/runtime.

Architecture:
1. Agent/human authors AIFL.
2. Immutable typed AST.
3. Static type/effect/resource/evidence checks.
4. Deterministic lowering to FEX.
5. Existing trusted FEX validator and host-installed capability profile.
6. Durable Factory ledger owns attempts, reservations, fencing and evidence status.
7. Native runtime executes allowlisted capabilities.
8. Independent verifier gates promotion.

Core concepts proposed:
- immutable data, pure functions, algebraic data types and exhaustive pattern matching;
- explicit effects for file/network/process/model/clock/random/evidence operations;
- capability types are requests, never permissions; host profile remains authoritative;
- evidence-aware types Raw/Checked/Verified/Artifact/Claim, with Verified constructible only by trusted verifier capabilities;
- bounded resource budgets and finite DAGs;
- typed predecessor outputs, no arbitrary path lookup;
- explicit verify/recover/consensus/parallel/sequence constructs;
- algorithm registry with contracts, provenance, resource bounds, test corpus and benchmark evidence;
- isolated meta-optimization only, with differential tests, fuzzing, independent review, staged rollout and rollback; no self-modifying production trust policy.

Relationship to current stack:
- FEX remains stable execution/interchange IR.
- AIFL is a higher-level authoring layer, only if proven useful.
- Rust is leading candidate for trusted parser/compiler/validator/runtime components; Zig remains a measured alternative.
- Python remains optional for research and model ecosystem.
- No WebAssembly/VM unless footprint/isolation measurements justify it.
- SQLite ledger/schema remain language-neutral.

## Critical risks
Language/runtime bloat; type/effect annotations mistaken for security; forged verification claims; unsound compiler optimization; resource-estimate error; hostile AI-generated source; version skew; provisional name collision.

## Gates
A. Freeze tiny semantics and grammar before compiler.
B. Build Rust reference compiler and independent conformance checker; shared positive/negative corpus and stable diagnostics.
C. Compile a read-only UPKB workflow and evidence-validation workflow to FEX; require parity with hand-authored FEX and Python-generated FEX.
D. Measure complete deploy bundle, binary, shared libraries, RSS/PSS, startup, p50/p95, CPU, build/cache, parity and failure behavior on Linux x86_64, ARM64/Android/Termux where feasible and Windows.
E. Only then test adaptive scheduling/optimization in shadow mode.

## Evidence and artifacts
- research/AIFL/AIFL_DESIGN_PROPOSAL_0.1.md — detailed proposal and illustrative syntax.
- PR #62: https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62
- Proposal commit: 7fe9f5aaba1d037c63833090b62460346cc51cfb.

## Validation status
The commit was created on the existing research branch and a PR comment records scope. fetch_commit_workflow_runs returned no workflow runs for this commit for either pull_request or push; therefore no CI result is claimed for this new AIFL document. Existing prior PR #62 UPKB success does not validate this new commit. No grammar/parser/compiler tests exist yet.
