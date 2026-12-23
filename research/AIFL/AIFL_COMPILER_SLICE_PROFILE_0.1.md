# AIFL 0.1 compiler-slice profile and decision register

Date: 2026-12-20  
Status: proposed research decisions; not a frozen language standard and not yet approved by conformance tests.

## 1. Purpose

This document narrows the first useful compiler slice. It resolves conflicts between the current EBNF, core-semantics proposal, AST/diagnostic contract, lexer prototype and FEX 0.1 without pretending that unsupported features can be lowered safely.

The compiler remains an untrusted authoring tool. FEX validation, the host-installed capability profile, the durable ledger, the process supervisor and independent verification remain authoritative.

## 2. Decisions recommended for the first slice

### D1 — Function block shape

Use the AST contract as the source of truth:

```ebnf
block = "{" { local_let_decl } expression ";" "}" ;
```

A function body has zero or more local let declarations and exactly one final expression. Expression statements are rejected. A task declaration is top-level only. Top-level `let` and local `let` may share expression syntax but have distinct AST nodes/scopes if their visibility differs.

### D2 — Signed integer literals

Support an optional leading minus on integer literals, but do not add general unary arithmetic in 0.1:

```ebnf
integer_literal = [ "-" ] unsigned_integer ;
unsigned_integer = "0" | nonzero_digit { digit } ;
```

The lexer must emit `-` as a token and the parser must combine it with the immediately following integer token. Reject leading zeros except `0`; reject `-0` or normalize it only after an explicit language decision. Check exact I32/I64 ranges without host-language overflow. The minimum signed value must be accepted even though its positive magnitude is not representable in the same signed type; implement parsing with checked unsigned magnitude handling.

Task budget fields remain nonnegative and have field-specific host ceilings. Signed expression values do not make resource budgets signed.

### D3 — Cancellation vocabulary

Add `manual_only` to the cancellation enum because FEX 0.1 can represent this conservative mode. Preserve it exactly during lowering. Never map it to `cooperative` or `terminate_after_grace`. If a runtime profile cannot safely execute a task under manual-only cancellation, the host must reject or hold it according to policy; source syntax cannot assert process termination.

### D4 — Closed effectful builtin registry

Do not add arbitrary `extern`, import, dynamic symbol lookup or user-defined host bindings in 0.1.

The compiler receives an immutable, versioned builtin signature registry from its trusted caller. It contains exact names, argument/result types, effect rows and descriptor references. Name resolution of a registry builtin happens before effect checking. A pure function calling a declared effectful builtin must therefore reach the effect checker and fail with the stable effect diagnostic. An unknown name remains a name-resolution error.

The registry is not an authorization grant. The host still checks capability profile and operation descriptor at runtime.

### D5 — FEX 0.1 task-output binding boundary

FEX 0.1 has dependencies but no typed input-binding/output-schema contract. Therefore AIFL task-output references are not lowerable to FEX 0.1.

For the first compiler slice:
- allow plan inputs and literal task arguments only where the FEX input schema can represent them;
- reject any task-output binding with `AIFL_LOWER_UNREPRESENTABLE`;
- do not encode references as strings, paths, magic object keys or implicit dependency order;
- defer task-output bindings until FEX 0.2 has a typed binding schema, semantic validator and independent conformance corpus.

The source type system may reserve `TaskRef<T>` and `ArtifactRef<T>`, but the FEX 0.1 lowerer must reject values it cannot represent.

### D6 — Resource-budget preservation

AIFL budgets include CPU time, wall time, memory, input bytes, output bytes and evaluation fuel. FEX 0.1 directly represents only CPU millis, timeout millis and memory bytes.

Mapping:
- `cpu_ms -> cpu_millis`;
- `wall_ms -> timeout_ms`;
- `memory_bytes -> memory_bytes`.

For `input_bytes` and `output_bytes`, lower only when the exact static payload is known or the trusted capability descriptor explicitly enforces an equal-or-stricter limit. For dynamic payloads without descriptor enforcement, reject lowering.

For `fuel`, the first slice may use a compiler/runtime-internal evaluator limit for pure AIFL evaluation, but it must not be silently represented as an FEX task resource. If the task's correctness depends on runtime fuel enforcement unavailable in FEX 0.1, reject lowering.

Never drop a bound, round a bound upward, or treat a static estimate as runtime enforcement.

### D7 — Bounded collection operators

The core semantics proposal mentions `map`, `fold` and `filter`, but the EBNF does not define them. Do not treat arbitrary function calls as bounded collection primitives.

For the first parser slice, defer these operators. If introduced later, each must have:
- explicit syntax or a closed builtin signature;
- finite input list maximum;
- deterministic source-order traversal;
- checked fuel accounting;
- specified error propagation;
- no ambient effects unless separately typed and authorized.

Until then, the language feature matrix must mark them unsupported rather than claiming they are implemented.

### D8 — Variants and exhaustive matching

The current grammar has pattern forms but no user-defined variant declarations. Do not claim general exhaustive matching without a closed set of constructors.

The first slice may support only explicitly declared compiler-known variants (for example Option/Result) with fixed constructors and payload arity. Any unknown constructor is rejected. User-defined sum types are deferred until declarations, type identity, constructor namespace and exhaustiveness rules are specified.

### D9 — Brace disambiguation

Use parser context, not speculative backtracking that silently accepts malformed input:
- function body braces are consumed only by the block production;
- record expressions occur only in expression position;
- record types occur only in type position;
- empty braces are accepted only where the contextual production makes their meaning unique;
- ambiguous or malformed constructs fail with a deterministic parse diagnostic.

### D10 — Canonicalization and diagnostics

Do not choose a canonical FEX encoding in AIFL source code. The lowerer targets an explicitly versioned FEX format and emits bytes only after an independent FEX validator accepts the document.

Lexical diagnostics currently use `AIFL_LEX_*`, while the AST contract includes some `AIFL_PARSE_*` names. Before parser freeze, define one versioned diagnostic registry with phase ownership and exact mapping. Do not rename codes ad hoc in individual language ports.

The lexer recognizes `=>` and `->`; the parser fixture set must prove both operators, all punctuation and error spans.

## 3. First compiler vertical slice

The smallest useful end-to-end slice should be:

1. strict UTF-8 source and bounded lexer;
2. parser for program header, inputs, immutable top-level lets, pure functions, literals, names, records, lists, named calls, field access, match over closed builtins and task declarations;
3. immutable AST with byte spans;
4. deterministic name/type/effect/bound/graph checks;
5. explicit FEX 0.1 lowerer for only losslessly representable tasks;
6. independent FEX validation;
7. golden tests comparing source, AST, diagnostics and FEX bytes.

No runtime execution, arbitrary host imports, task-output bindings, loops, recursion, macros, dynamic modules or optimization passes are required for this slice.

## 4. Required conformance fixtures before parser implementation

Positive:
- smallest valid program and one pure function;
- function with multiple local lets and one final expression;
- nested immutable record/list literals;
- named pure builtin call and field access;
- Option/Result match with all constructors;
- task using a trusted registry signature and representable FEX 0.1 fields;
- minimum I32 and I64 literals, maximum positive values and zero.

Negative:
- missing final expression, two final expressions and expression statement;
- task inside a function;
- leading-zero integer, negative zero (unless explicitly adopted), I32/I64 overflow and underflow;
- unknown builtin and wrong builtin signature;
- pure-to-effectful call;
- unknown variant constructor and non-exhaustive match;
- task-output binding for FEX 0.1;
- dynamic input/output byte budget without descriptor enforcement;
- unknown cancellation mode or lossy cancellation mapping;
- ambiguous braces, duplicate fields and duplicate declarations;
- unsupported map/fold/filter syntax;
- depth, node-count and source-size limits;
- malformed UTF-8, BOM, invalid escapes, lone surrogates and exact byte-span boundaries.

Each fixture must have an expected AST or stable diagnostic code/span. The same corpus must be consumed by Python, Rust and Zig implementations.

## 5. Implementation order and stop conditions

1. Accept or revise these decisions.
2. Update EBNF, lexer token contract, AST contract and semantic feature matrix together.
3. Build the parser only after those documents agree.
4. Execute the exact checked-in Python lexer tests and new parser corpus in CI.
5. Port only the frozen grammar to Rust and Zig; compare AST/diagnostic outputs.
6. Implement FEX lowering last, then independently validate every emitted document.

Stop or narrow AIFL if its first vertical slice cannot provide stronger static guarantees than typed FEX construction, if lowering requires lossy mappings, or if maintaining language parity costs more than the defects it prevents.

## 6. Explicit non-claims

This profile does not mean the language is frozen, accepted, production-ready, secure by itself, or faster/smaller than Python. No parser exists in this checkpoint. No language has been selected for the Factory native core. No production code, database schema or executor is changed.
