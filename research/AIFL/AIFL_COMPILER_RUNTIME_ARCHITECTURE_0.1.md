# AIFL Compiler and Runtime Architecture 0.1

**Status:** research design; no compiler or runtime implementation is claimed.
**Target:** deterministic compiler from a restricted functional DSL to FEX.
**Preferred first implementation:** Rust, subject to measured comparison and CI evidence.

## 1. Components and trust boundaries

1. Source reader: bounded UTF-8 input, BOM policy, nesting preflight, duplicate declaration checks.
2. Lexer/parser: deterministic AST; no filesystem imports or macros.
3. Name resolver: unique symbols and explicit task/output references.
4. Type checker: explicit types, exhaustive variants, checked integer domains.
5. Effect checker: effect rows and pure/effect boundary.
6. Resource checker: finite bounds, overflow-safe arithmetic and host ceilings.
7. Graph checker: dependency resolution, acyclicity and deterministic topological order.
8. Lowerer: AST/typed IR to FEX with no authority expansion.
9. FEX validator: independent validation against trusted host capability profiles.
10. Ledger/runtime/verifier: existing Factory authorities; not part of compiler trust.

The compiler is not a security reference monitor. A malicious or compromised compiler cannot grant permissions because the runtime revalidates FEX and enforces the installed profile. The independent FEX validator must not trust compiler-produced metadata.

## 2. Intermediate representations

Use three explicit representations:
- Syntax AST: preserves source spans and source order.
- Typed AIFL IR: resolved names, explicit types, effects, bounds and task graph.
- FEX IR: only constructs expressible in the selected FEX version.

Do not serialize internal compiler IR as a public compatibility format. Version public AIFL syntax and FEX separately.

## 3. Deterministic compilation

Determinism requirements:
- stable lexer/parser behavior and diagnostic ordering;
- no dependence on hash-map iteration;
- stable symbol IDs derived from declaration order or deterministic source identity;
- deterministic topological order using UTF-8 bytewise task IDs;
- explicit integer widths and checked arithmetic;
- canonical FEX encoding selected by the FEX specification, not ad hoc JSON serialization;
- compiler build/version and source digest recorded in provenance metadata.

Canonical JSON (RFC 8785) remains a candidate for canonical FEX hashing; deterministic CBOR is a possible compact transport. Do not mix the canonical hash representation with a transport encoding until the FEX contract explicitly defines their relationship.

## 4. Security and resource limits

Initial conservative compiler limits to validate experimentally:
- source bytes <= 1 MiB;
- lexical/parser nesting <= 64 containers;
- declarations <= 4096;
- identifier UTF-8 bytes <= 128 (identifiers currently ASCII);
- AST nodes <= 100,000;
- pure evaluation fuel <= host policy;
- list bounds <= host policy;
- compiler memory and wall-time are bounded by the invoking service.

These are proposed compiler defaults, not inherited automatically from FEX. Host policy may tighten them. Limits must be checked before large allocations where feasible.

The compiler must not open paths, resolve URLs, execute subprocesses, load plugins, access environment variables or contact model providers. Imports and external module resolution are out of scope for 0.1.

## 5. Error and source map contract

Every diagnostic contains:
- stable code;
- severity;
- byte start/end offsets;
- line/column derived from UTF-8 source;
- optional related span;
- non-sensitive message.

No absolute host paths, environment values, tokens or secrets in diagnostics. Error code precedence is defined by compiler phase order: lexical/parser, names, types, effects, bounds, graph, lowering. A fatal earlier-phase error may stop later analysis.

A source map links each lowered FEX task ID to its AIFL source span and compiler version. It is advisory provenance and cannot change runtime authority.

## 6. Parallelism strategy

Parallel work is permitted only after interface freeze:
- Workstream A: lexer/parser and AST contract.
- Workstream B: semantic/type/effect checker using the AST contract.
- Workstream C: FEX lowering and golden-output fixtures.
- Workstream D: independent conformance review and adversarial corpus.

Each workstream owns separate files. One integrator owns grammar/AST interface changes and final CI. Do not run multiple writers against the same source, schema, lockfile or workflow.

The compiler itself should initially be single-threaded and deterministic. Parallel compilation is a later performance optimization, not a v0.1 requirement.

## 7. Implementation sequence

### Slice 0 — freeze interfaces
- approve grammar subset and semantic phase order;
- define AST node schema and source span convention;
- define diagnostic envelope and code registry;
- freeze FEX target profile.

### Slice 1 — lexer/parser
- parse valid examples into stable AST;
- reject malformed UTF-8, BOM per policy, duplicate declarations, invalid escapes, oversized source and nesting;
- run shared corpus and property-based tests.

### Slice 2 — semantic checks
- symbol resolution;
- explicit type checking;
- exhaustive match;
- pure/effect call rules;
- bounded collections and integer ranges;
- dependency and cycle validation.

### Slice 3 — FEX lowering
- one small read-only UPKB workflow;
- one evidence-validation workflow;
- golden FEX outputs;
- independent FEX validation after lowering.

### Slice 4 — differential and adversarial testing
- compare parser AST and diagnostics across implementations;
- mutate corpus, fuzz lexer/parser and semantic validator;
- assert no capability broadening, no retry weakening and no budget widening;
- verify source-map stability.

### Slice 5 — performance/deployment
- benchmark against direct FEX authoring and Python-generated FEX;
- measure binary/deployment bundle, RSS/PSS, cold start, compile p50/p95, allocations, build/cache size and correctness parity;
- test Linux x86_64, Linux ARM64, Android/Termux ARM64 where supported and Windows.

## 8. Runtime integration

AIFL compiler output is not directly executable. The safe chain is:

AIFL source -> compiler -> FEX document -> independent FEX validator -> trusted ledger admission -> resource reservation -> executor -> evidence capture -> independent verification -> result promotion.

Every boundary has a version, digest and audit record. Task attempt IDs and fencing tokens are allocated by the ledger, never by source code or compiler output. Runtime cancellation and worker termination are governed by the existing supervisor contract.

## 9. Stop conditions

Stop or redesign if:
- AIFL adds no meaningful static guarantee or authoring benefit over typed FEX builders;
- grammar/type system becomes larger than the Factory workflows need;
- compiler and independent validator disagree;
- a lowered plan broadens capabilities, weakens effects, retries or evidence;
- deterministic output cannot be maintained;
- deploy footprint or p95 worsens materially without compensating value.

The correct outcome may be to keep AIFL as a small typed authoring DSL or discontinue it in favor of typed FEX APIs.
