# AIFL ↔ FEX Interoperability Gap Audit 0.1

Date: 2026-12-20
Status: independent research review of the parallel AIFL proposal; no edits to AIFL grammar/core semantics.

## 1. Architectural fit

AIFL and FEX should remain separate layers:

- AIFL is the optional typed authoring language: names, types, pure expressions, effect rows, bounded collections, task declarations and source spans.
- FEX is the versioned declarative interchange/IR: a bounded DAG and explicit operation/resource/effect/retry/cancellation/evidence contracts.
- The independent FEX validator and trusted host remain authoritative. AIFL compiler output is untrusted input.
- The compiler must not own capability resolution, attempt IDs, fencing tokens, reservations, evidence verification or terminal task state.

This composition avoids making a new general-purpose runtime. AIFL is useful only if it catches mistakes before lowering that typed FEX builders or schema validation cannot catch conveniently.

## 2. Concrete grammar/semantics gaps

### 2.1 Surface grammar does not yet cover all declared core semantics

The core semantics document proposes bounded `map`, `fold` and `filter`, explicit Result propagation and a richer value domain. The current EBNF has calls, lists, match and let, but no dedicated bounded collection forms or propagation operator. Either:
- add explicit AST/grammar productions with a fixed fuel and ordering contract; or
- narrow the 0.1 semantic promise to constructs the grammar actually expresses.

Do not silently treat arbitrary function calls as bounded collection primitives.

### 2.2 Signed integers

The core value model includes I32/I64, but EBNF integer tokens contain digits only and expressions have no unary-minus production. Negative values, including the signed minimum, are not expressible. Add a signed-literal production with exact overflow rules or explicitly defer negative literals in 0.1.

Budget fields should remain nonnegative and have per-field upper bounds even if ordinary I64 values can be negative.

### 2.3 Cancellation modes

FEX 0.1 includes `manual_only` as a safe mode when the host cannot prove process termination. The AIFL grammar currently lists only `cooperative` and `terminate_after_grace`. Either include `manual_only` or define an explicit lowering failure for such host profiles. Never silently map manual_only to cooperative.

### 2.4 External/effectful function declarations

The corpus case `pure-calls-effectful` calls `network_read(x)`, but the grammar has no external capability-function declaration or builtin registry. Without a declaration, name resolution should fail before the effect checker, so the expected `AIFL_EFFECT_PURE_CALLS_EFFECT` diagnostic is not reachable.

Resolve this with a closed, compiler-installed builtin/capability signature registry or an explicit extern/capability declaration syntax. Do not allow arbitrary user-defined host imports. Update the fixture so the effectful callee is declared and the pure caller is the actual violation.

### 2.5 Output references and FEX target version

AIFL semantics allow tasks to consume outputs of transitive predecessors and define typed `TaskRef<T>` / `ArtifactRef<T>`. FEX v0.1 has only `depends_on` and literal `inputs`; it has no typed `input_bindings` or declared output schema.

Therefore an AIFL program using task-output bindings cannot be lowered losslessly to FEX 0.1. Compiler behavior must be:
- target FEX 0.1: reject such constructs with `AIFL_LOWER_UNREPRESENTABLE`;
- target FEX 0.2: lower only after the v0.2 typed binding contract and independent validator are implemented and frozen.

Do not smuggle output references into string inputs or artifact paths.

### 2.6 Resource budget mismatch

AIFL task budgets include CPU time, wall time, memory, input bytes, output bytes and fuel. FEX v0.1 exposes CPU millis, memory bytes and timeout only. The first three map naturally (`cpu_ms -> cpu_millis`, `wall_ms -> timeout_ms`, `memory_bytes -> memory_bytes`), but input/output byte limits and fuel have no per-task FEX v0.1 fields.

Do not drop these values or pretend static checks are runtime enforcement. For FEX 0.1:
- enforce input byte limits statically where exact input values are known;
- require capability descriptors/host profiles to enforce operation input/output limits where supported;
- reject dynamic output/fuel requirements that cannot be represented and enforced.
For FEX 0.2, consider explicit bounded `input_bytes`, `output_bytes` and `fuel` resource fields with schema, host ceilings, overflow and runtime enforcement semantics.

### 2.7 Idempotency key

AIFL retry syntax declares attempts/backoff but has no idempotency-key clause. FEX v0.1 requires a key for retrying idempotent operations. Choose one explicit policy:
- deterministic host/compiler-derived key bound to plan ID, task ID, operation version and canonical input digest, only if the trusted descriptor permits keyed idempotency; or
- explicit source syntax for a stable key expression whose type and secrecy are checked.

Never synthesize keys for non-idempotent/unknown operations or use a caller key to reclassify an effect.

### 2.8 Unicode and source spans

The EBNF says string escapes include `\uXXXX`, while core semantics require Unicode scalar sequences. The lexer must combine valid surrogate pairs and reject lone surrogates, invalid UTF-8 and overlong encodings. Identifiers remain ASCII in 0.1. Define source spans in UTF-8 byte offsets, with line/column derived from validated UTF-8, and test CRLF, tabs and multibyte characters.

## 3. FEX validator parity implications

The current FEX research work has:
- Python semantic reference validator and 27-case semantic corpus;
- Rust strict JSON parser and a newly added Rust semantic-validator module under test;
- Zig 0.15.1 strict parser passing the shared 23-case raw JSON parser corpus.

These are separate maturity levels. Rust semantic corpus parity must pass before AIFL lowering is trusted. Zig has parser-only parity and is not yet a semantic validator. The AIFL corpus is still proposed and has not been executed by a parser.

## 4. Recommended minimal AIFL 0.1 profile

Keep the first executable subset smaller than the full research semantics:
1. UTF-8 source, bounded bytes and 64-container nesting.
2. ASCII identifiers, explicit types, signed I32/I64 with checked literals.
3. immutable records, finite bounded lists, Option/Result, exhaustive match.
4. pure functions only for computation; no recursion or arbitrary loops.
5. task declarations with explicit capability, dependencies, budgets, effects, retry, cancellation and evidence.
6. no user-defined external imports; operation signatures come from a trusted compile-time registry.
7. no task-output bindings in the FEX 0.1 target; reject or wait for FEX 0.2.
8. deterministic AST, diagnostics and topological order.
9. compiler emits FEX only after all static checks; independent FEX validator runs again.

Do not implement every planned effect kind, collection operator, optimization or output binding in the first compiler slice.

## 5. Acceptance tests to add

- grammar and semantics feature matrix: every promised construct has a grammar production and positive/negative fixture;
- negative integer and I64-minimum boundary;
- valid surrogate pair vs lone high/low surrogate;
- escaped quote/backslash followed by braces/brackets inside strings;
- manual_only cancellation retained or explicitly rejected;
- declared effectful builtin called from Pure function;
- unbounded map/fold/filter rejected; bounded variant preserves list order and consumes fuel;
- AIFL task output binding rejected for FEX 0.1 and accepted only for FEX 0.2 after typed binding implementation;
- all six resource budgets preserved or rejected on lowering;
- idempotent retry with deterministic/explicit key; non-idempotent retry rejected;
- source-span byte offsets for CRLF, tabs and multibyte UTF-8;
- lowering golden tests followed by independent FEX validation;
- differential test: compile equivalent AIFL source in each compiler implementation and compare AST/diagnostic codes/FEX bytes.

## 6. Stop conditions

Keep AIFL as a small authoring DSL or discontinue it if:
- it duplicates typed FEX builder APIs without adding useful static guarantees;
- syntax/semantics drift from FEX faster than the independent validator can keep up;
- lowering requires lossy resource/effect/output mapping;
- the compiler becomes a second permission or execution authority;
- source-to-FEX determinism cannot be demonstrated.

No compiler, parser, type checker or runtime is implemented by this audit.


### 2.9 Lexer/AST contract mismatches found in prototype review

The Python lexer prototype adds useful O(n) UTF-8 byte-offset tracking and a bounded token count, but several interface details need reconciliation before the AST/diagnostic contract is frozen:

- **Resolved:** the lexer now emits `=>` as one symbol as required by the EBNF, alongside `->`.
- Lexer errors use `AIFL_LEX_*` codes while the AST diagnostic registry lists `AIFL_PARSE_*` codes for UTF-8, BOM, invalid escapes and size limits. Define one stable code registry or a lossless lexical-to-diagnostic mapping; do not let Python/Rust/Zig expose different public codes.
- **Resolved:** when the caller passes a Python `str` containing a lone surrogate, the lexer now derives the byte offset and line/scalar column from the valid UTF-8 prefix and reports an empty span at the offending scalar position.
- A lone surrogate produced by a textual `\\uXXXX` escape is reported against the whole string-token span. The lexer contract should decide whether the precise escape span is required and make all implementations match.
- The lexer emits `STRING_NEWLINE`, `STRING_CONTROL`, `STRING_UNTERMINATED`, `TOKEN_LIMIT` and generic `CHAR` errors that are not in the AST diagnostic code list. Add them or map them explicitly.
- AST contract says a function block is zero or more lets followed by exactly one final expression, while the EBNF block currently permits a sequence of lets or expressions. The grammar and AST contract must be made identical before parser implementation.
- **Resolved:** lexer limit arguments now reject bool/non-integer values explicitly; Python bool is an int subclass and must not pass the numeric range checks.

The prototype also has strengths worth preserving: linear-time byte-offset indexing, explicit EOF token accounting, ASCII identifiers, Unicode-scalar string decoding, CRLF handling, and no ambient I/O. These are source-review findings; no local lexer test run was performed here.


## Recheck after targeted lexer fixes

The Python prototype now includes the three targeted fixes above. The CRLF/Unicode test was corrected to quote `é` as a string literal, consistent with the separate ASCII-identifier rule. An independent local execution of the fetched lexer/test source in this session passed all 14 tests.

AIFL GitHub Actions runs 50621057322, 50621121191, 50621186564 and 50621223693 still failed with no recorded steps and no retrievable logs. These are not treated as source-level test failures or CI passes. The local 14/14 result is the available evidence for the Python lexer only.

Remaining interface gaps:
- lexical error codes and AST diagnostic code registry need one stable mapping;
- AST block contract (lets followed by exactly one result expression) still differs from the EBNF block production;
- grammar/core semantics gaps from sections 2.1–2.8 remain open.
