# AIFL Implementation Roadmap 0.1

**Status:** research-only roadmap; no production implementation is authorized by this document.

## Vertical-slice sequence

1. Lexer: strict UTF-8, bounded source/tokens, JSON-compatible strings, deterministic byte spans and stable lexical errors.
2. Parser: grammar subset, explicit AST, bounded nesting, no error recovery into executable output.
3. Name and type analysis: closed declarations, explicit types, exhaustive variants, checked integer semantics.
4. Effect analysis: effect rows checked against host-installed capability descriptors; source declarations never grant authority.
5. Graph analysis: unique task IDs, valid dependencies, cycle rejection, deterministic lexicographic topological order.
6. FEX lowering: preserve dependencies, effects, retries, cancellation, evidence and resource bounds; reject unrepresentable constructs.
7. Independent FEX validation: compiler output is untrusted until a separate validator accepts it.

## Required evidence at every stage

- One language-neutral positive/negative corpus with stable case IDs.
- Differential parity across Python reference, Rust and Zig: acceptance, first error code, byte span, AST/typed-IR shape and deterministic output.
- Fuzz malformed UTF-8, escapes, nesting, integer boundaries, duplicate declarations, graph cycles and oversized inputs.
- No compiler output if any error exists.
- No capability resolution or execution in compiler tests.

## Parallel work partition

- Track A: lexical and parser contract.
- Track B: AST/type/effect semantics.
- Track C: FEX compatibility and canonical encoding research.
- Track D: Rust/Zig portability and binary/RSS benchmark harness.
- Track E: adversarial corpus, fuzz strategy and independent review.

A single integration owner changes shared contracts and merges results. Parallel work must not edit the same file or schema concurrently.

## Gate before choosing a language

Do not select a production implementation language based on hello-world binary size. Compare equivalent parser + semantic validator + FEX lowerer + SQLite boundary workloads, including deploy bundle, idle/peak RSS/PSS, startup, p50/p95, CPU, build cache, dependency footprint and behavior parity on Linux x86_64, ARM64/Android where feasible, and Windows.

## Current limitations

AIFL grammar, semantics and corpus are proposals. No complete parser/compiler, Rust/Zig parity, fuzzing, production runtime, or language benchmark is claimed. Existing FEX remains the task IR candidate; AIFL must demonstrate a measurable benefit over authoring FEX directly before it expands.

## Prototype progress — 2026-12-20

- **Lexer:** Python reference prototype and unit tests exist. Exact CI execution remains unverified because current GitHub Actions jobs fail before exposing steps/logs.
- **Parser:** first bounded Python recursive-descent prototype and tests now exist under `prototype/python/`. It parses the current surface subset and concrete corpus sources; it is syntax-only.
- **Name/type/effect/graph analysis:** not implemented.
- **FEX lowering and independent validation:** not implemented.
- **Rust/Zig parity:** not started; wait until grammar/AST and parser corpus are stable.
- **Fuzzing and benchmark harness:** not started.
- **Production language selection:** explicitly undecided.

The parser prototype uses an immutable tagged `Node(kind, fields, span)` representation plus immutable `Program`, exact-source SHA-256 and parser version. This is a compact Python reference shape, not yet a frozen cross-language serialization contract. It rejects malformed syntax, excessive nesting/node counts, unsupported effect names, malformed task budget fields, leading zeros and negative zero. Semantic obligations remain outside this parser.

Stop condition: do not port to Rust/Zig until the exact Python tests execute successfully and a separate AST/diagnostic golden corpus is approved.
