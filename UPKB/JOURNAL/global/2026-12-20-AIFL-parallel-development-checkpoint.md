# AIFL research checkpoint — 2026-12-20

## Scope

AIFL is being evaluated as a small typed functional authoring DSL that compiles to FEX. It is not a general-purpose language, VM, runtime replacement or permission system. Python, Rust and Zig remain comparative implementation candidates; no production language has been selected.

## New artifacts

- research/AIFL/AIFL_CORE_SEMANTICS_0.1.md
- research/AIFL/AIFL_GRAMMAR_0.1.ebnf
- research/AIFL/aifl-0.1-conformance-corpus.json
- research/AIFL/AIFL_COMPILER_RUNTIME_ARCHITECTURE_0.1.md

## Decisions proposed

1. AIFL is a typed functional planning language lowered to FEX.
2. Pure expressions are deterministic and have no ambient I/O, clock, random, process, network or filesystem access.
3. Effects are explicit and cannot grant authority; host-installed capability profiles and runtime enforcement remain authoritative.
4. Evidence-aware types are references to trusted verification records, not user-forgeable proof tokens.
5. The graph is finite and acyclic. Deterministic semantic topological order uses lexicographically smallest ready task ID by UTF-8 bytes.
6. Initial core excludes recursion, general loops, macros, imports, dynamic loading, reflection, eval and floating-point values.
7. Runtime/ledger owns attempts, reservations, fencing, cancellation reconciliation and terminal states.
8. Compiler and independent FEX validator are separate trust boundaries.
9. Rust is the leading compiler/runtime candidate, but selection remains conditional on same-workload measurement; Zig remains a challenger and Python a useful reference/research implementation.

## Parallel workstreams

A. Language design: grammar, semantics, AST and diagnostic contract.
B. FEX: v0.1/v0.2 capability profile, output binding and resume semantics.
C. Native implementation: Python/Rust/Zig parser and validator parity, shared fixtures.
D. Runtime architecture: scheduling, resource admission, ledger/fencing, verification.
E. Evidence and performance: differential tests, fuzzing, footprint/RSS/PSS/startup/p95 benchmarks.

These are dependency-linked streams, not independent permission to make overlapping edits. One integrator owns shared interfaces and final CI.

## Known gaps

- Grammar is provisional and needs lexical productions and AST schema review.
- Corpus has not been run through a parser; acceptance fixtures and diagnostics remain design assertions.
- No AIFL parser, type checker, compiler or runtime exists yet.
- No AIFL fuzzing or benchmark exists.
- Need a normative diagnostic precedence and source-span convention.
- Need exact representation for bounded list types, task output bindings and evidence provenance.
- Need decide whether source authoring syntax is worth maintaining versus typed FEX builder APIs.
- The previous CI history includes independent Python/Rust/Zig parser conformance for the FEX raw JSON corpus, but that does not validate AIFL syntax or semantics.

## Next acceptance gates

1. Complete grammar token definitions and AST schema.
2. Run corpus integrity checks and add actual parser tests.
3. Implement a minimal parser that accepts only the documented subset.
4. Add type/effect/graph checks for a tiny read-only example.
5. Lower one example to FEX and independently validate the output.
6. Require differential parity before implementing a second compiler.
7. Run current-head CI and report exact job outcomes.

## Evidence discipline

All new AIFL artifacts are research proposals. No test pass, compiler execution, runtime integration, performance improvement, security certification or production adoption is claimed by this checkpoint.
