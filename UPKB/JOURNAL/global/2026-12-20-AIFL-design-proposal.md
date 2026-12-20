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


## Implementation checkpoint — bounded lexer prototype (2026-12-20)

Added research-only implementation files:
- `research/AIFL/prototype/python/aifl_lexer.py`
- `research/AIFL/prototype/python/test_aifl_lexer.py`
- `research/AIFL/AIFL_LEXER_CONTRACT_0.1.md`
- `research/AIFL/AIFL_IMPLEMENTATION_ROADMAP_0.1.md`

Lexer contract: strict UTF-8; reject lone surrogates; 1 MiB default source limit; 100,000 token limit; ASCII identifiers; JSON-compatible string escapes; ASCII whitespace and // line comments; half-open UTF-8 byte spans; 1-based line and scalar column; stable lexical error codes. Keywords remain identifier tokens. The module has no I/O, capability resolution, FEX lowering or execution.

Commits:
- Roadmap: `952e662706e29666c12f25f16cf93f310df70c56`
- Lexer prototype: `a795725fb9c721c9dcb40c8f538df136f3a1bffa`
- Lexer tests: `7d2b6508b3d066dce561b1cbea92507c94dfb178`
- Lexer contract: `f53b6eaa44a80deb35d4c25ae813c543d85b7a2c`

Validation status: source files were written to the research branch. The unit test file has not yet been executed in this checkpoint; CI must be checked against the latest commit before claiming verification. Rust/Zig lexer parity, parser, AST, semantic analysis, FEX lowering, fuzzing and benchmarks remain outstanding. No production code or main branch was changed.


## Lexer edge-case correction and spot-check (2026-12-20)
- Cross-checked the lexer boundary against the existing AIFL AST contract: UTF-8 BOM is forbidden in v0.1. Added an explicit AIFL_LEX_BOM diagnostic and a regression fixture rather than allowing a generic unsupported-character error.
- Added the BOM code to the lexer contract.
- Commits: BOM implementation ebe46d103e7ab77e5947aca0c97866cee66c8927; test 74729c376eeba4a557eaa6b0653c3299eeeac045; contract 324ddb95f4b7d8846a3f4d4cdf9f1a7f3e04ea43.
- A local behavioral spot-check of a mirrored copy of the lexer logic passed 8 groups: comments/arrow/line, UTF-8 byte spans, escaped newline and surrogate-pair decoding, malformed UTF-8, lone surrogate, malformed/unterminated strings, source/token limits and non-ASCII identifier rejection. This was not execution of the checked-in module or its unittest file; treat it as a development sanity check only.
- Remaining verification: execute the exact checked-in unittest file in CI; test BOM and CRLF/tab/multibyte span boundaries; then Rust/Zig differential lexer parity. No parser/compiler or production code.
