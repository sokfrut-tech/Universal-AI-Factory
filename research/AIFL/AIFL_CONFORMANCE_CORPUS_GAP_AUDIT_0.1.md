# AIFL 0.1 Conformance Corpus Gap Audit

Date: 2026-12-20  
Status: static review of proposed fixtures; no parser or semantic compiler was executed.

## 1. Summary

The current `aifl-0.1-conformance-corpus.json` is a useful starter corpus, but it is not yet a parser-ready acceptance oracle. Several fixtures assert semantic outcomes that are unreachable under the current grammar/name model, and at least one accepted task fixture assumes resource behavior that FEX 0.1 cannot guarantee without a trusted descriptor. The corpus must be reconciled with the compiler-slice profile before implementation.

## 2. Concrete fixture conflicts

### C1 — `pure-calls-effectful` currently tests an unresolved name

The fixture calls `network_read(x)`, but the language has no external declaration syntax and the fixture does not install a closed builtin signature. A correct compiler will report unresolved name before effect checking.

**Correction:** provide a test-only immutable builtin registry entry for `network_read` with its exact signature and non-Pure effect, then assert the Pure caller fails in the effect phase. Do not add arbitrary source imports.

### C2 — `non-ascii-identifier` expects the wrong phase/code

The lexer intentionally rejects non-ASCII identifiers. The current fixture expects `AIFL_PARSE_IDENTIFIER`, while the prototype emits `AIFL_LEX_CHAR`. This is a diagnostic registry mismatch, not a parser semantic failure.

**Correction:** define the stable lexical diagnostic code and phase mapping before freezing the corpus. Test non-ASCII inside string literals separately as valid Unicode data.

### C3 — accepted task fixture has ambiguous FEX 0.1 resource semantics

The `typed-task-with-budget` fixture includes `input_bytes`, `output_bytes` and `fuel`. FEX 0.1 has no general per-task fields for all three. Acceptance is valid only if a trusted operation descriptor proves that the relevant byte ceilings are enforced and the fuel is compiler-internal pure-evaluation fuel rather than a runtime task guarantee.

**Correction:** attach an explicit immutable test descriptor/profile to the fixture. Otherwise change the expected result to `AIFL_LOWER_UNREPRESENTABLE` for FEX 0.1. Never silently drop these fields.

### C4 — `pure-calls-effectful` and `implicit-effect-widening` need separate oracles

The first is a call-graph effect violation. The second is a task declaration whose requested effect exceeds the trusted operation/profile descriptor. They must be tested at different phases with distinct diagnostic expectations.

### C5 — `incomplete-match` assumes a closed Option constructor set

The fixture is useful only if Option is a compiler-known closed variant with constructors `Some(T)` and `none`. The grammar currently has `none` as a literal and generic identifier patterns. The compiler must not infer that arbitrary identifier patterns form a declared variant.

**Correction:** add explicit built-in Option/Result constructor rules to the semantic contract and positive exhaustive fixtures for both types.

### C6 — task output/dataflow is absent from the corpus

There is no negative fixture proving that a task output reference is rejected for FEX 0.1. AIFL core semantics describe typed predecessor outputs, but FEX 0.1 has no typed input-binding schema.

**Correction:** add a source fixture that references a predecessor output and expects `AIFL_LOWER_UNREPRESENTABLE` when targeting FEX 0.1. Add positive binding fixtures only after FEX 0.2 is specified and independently validated.

### C7 — function block shape is not tested

The accepted minimal function uses one final expression, but there are no negative cases for empty body, multiple expression statements or expression-before-final-result. EBNF and AST contract currently disagree.

**Correction:** add all three negative cases after the grammar is aligned to the AST contract.

### C8 — signed integer coverage is absent

The corpus checks leading zero and one positive overflow in a resource field, but has no negative literal, I32/I64 min/max, underflow, or negative-zero case. The lexer currently has no `-` punctuation token.

**Correction:** add boundary fixtures only after signed-literal syntax is adopted. Include I32 min/max and I64 min/max, one-beyond-range, and the explicit negative-zero policy.

### C9 — cancellation vocabulary is under-tested

The grammar currently lists `cooperative` and `terminate_after_grace`, while FEX also supports `manual_only`. The corpus has no manual-only preservation or unsupported-mode test.

**Correction:** add a manual-only fixture after grammar update; assert exact preservation during lowering and rejection if the target FEX version/profile cannot represent or execute it safely.

### C10 — no parser diagnostics for brace ambiguity and duplicate record fields

The corpus covers duplicate declarations but not duplicate record fields, record-vs-block ambiguity, malformed nested braces, or invalid task placement inside a function. These are high-value parser regression cases.

## 3. Additional coverage gaps

Add fixtures for:
- missing final expression and multiple final expressions;
- task declaration inside a function;
- duplicate record fields;
- duplicate dependency IDs and unknown dependency names;
- direct self-cycle and multi-node cycle;
- empty and deeply nested records/lists;
- integer boundary values in both signed widths;
- escaped duplicate names/keys after decoding where applicable;
- invalid Unicode escape, valid surrogate pair, lone high/low surrogate and BOM;
- max source, token, AST-node and nesting limits;
- unknown builtin vs builtin signature mismatch;
- pure-to-effectful call through a wrapper function;
- effect row narrower/wider than trusted descriptor;
- idempotent retry with permitted key vs non-idempotent/unknown retry;
- manual-only cancellation;
- every budget field at zero, host ceiling, and one above ceiling;
- FEX 0.1 representable task vs unrepresentable typed binding/resource case;
- deterministic topological ordering for independent tasks.

## 4. Corpus execution contract

Each case must declare:
- language version and compiler phase target;
- optional immutable trusted builtin registry/profile fixture by content digest;
- target FEX version;
- expected acceptance or exact diagnostic code and primary byte span;
- expected AST or canonical FEX bytes for accepted cases;
- whether the case is parser-only, semantic-only, lowering or independent-FEX-validation.

Generated fixtures must be materialized by the harness before the compiler sees the source. Harness metadata must never be passed as AIFL source or FEX input.

The same fixture bytes and trusted profile snapshots must be used by Python, Rust and Zig. Compare acceptance, AST shape, diagnostic code/phase/span and FEX output; parser-only acceptance parity is not full semantic parity.

## 5. Verification status and next action

This audit is static source review. It does not claim that the JSON corpus was run through a parser, schema, semantic checker or fuzzer. The next action is to revise fixtures and grammar together, then run the exact corpus in CI. Until then, the corpus status remains proposed and unexecuted.

No production compiler, runtime, executor or language selection is authorized by this audit.
