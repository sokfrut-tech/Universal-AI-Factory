# AIFL Grammar Gap Audit 0.1

**Status:** research audit; no grammar freeze or parser implementation implied.

## Confirmed inconsistencies

1. **Function block cardinality:** EBNF currently permits zero or more let declarations or expression statements. The AST contract requires zero or more local lets followed by exactly one final expression. Adopt the AST contract; revise grammar to `block = "{" { local_let_decl } expression ";" "}"`.
2. **Top-level vs local let:** current `let_decl` is reused inside blocks and includes a trailing semicolon. Split `top_let_decl` and `local_let_decl` only if their semantics differ; otherwise define one common production and avoid ambiguity about declaration scope.
3. **Negative integer literals:** core types are signed I32/I64, but grammar and lexer currently have no unary minus token or negative literal. Choose explicitly. Candidate: allow only a signed literal production `negative_integer = "-" integer`, not general unary arithmetic; add '-' to lexer and test minimum signed boundaries in semantic analysis.
4. **Illustrative syntax drift:** the design proposal example uses `plan`, lambdas, pipeline `|>`, `map`, and `parallel`, none of which exist in the 0.1 EBNF. The example is marked conceptual, but it should not be used as a parser fixture. Keep it explicitly non-normative or replace with a valid grammar example.
5. **Record/block/type ambiguity:** `{` begins blocks, records, and record types. This is manageable with parser context, but the grammar needs a context-specific parse rule and tests for empty/non-empty records, blocks, and record types.
6. **Field access and call target:** `field_access` is recursive over expression while `call` only accepts identifier. State whether chained access is legal and whether calls on fields are forbidden in 0.1.
7. **Task argument bindings:** `arguments` are expressions, but the task output/binding model and predecessor-output reference syntax are not defined. Do not invent implicit string lookup. This is a blocker for useful typed DAG lowering until FEX binding semantics are pinned.
8. **Effect syntax vs capability descriptor:** effect names are syntactic labels; source cannot authorize them. Semantic resolution must bind each effect to a host-installed descriptor and reject unknown generic parameters.
9. **Bounds:** `input_decl` has one optional scalar bound, while semantics require bounded lists and resource budgets. Define whether `bounded N` applies only to List<T> length or to byte/string size; other resource limits belong to task budget/host profile.
10. **Integer spelling/range:** grammar accepts leading zeros, but prose rejects them. Lexing may preserve digits; parser must reject leading zeros except `0`, and semantic analysis must range-check against the declared signed type. No implicit plus sign.
11. **Match syntax:** patterns allow arbitrary identifier and constructor forms but variant declaration syntax is absent. Either use a closed built-in variant registry for 0.1 or add explicit sum-type declarations before claiming exhaustive match support.
12. **Purity and expression statements:** expression statements in function bodies are redundant under pure semantics. AST contract correctly excludes them; grammar should match.
13. **Comment/CRLF semantics:** comments stop before LF; CR before LF is whitespace. Token columns count Unicode scalar values, not display cells. Tabs count as one. Keep this explicit in fixtures.
14. **Unicode escapes:** JSON escape decoding may combine a valid surrogate pair into one scalar but must reject lone surrogates. No implicit Unicode normalization.

## Recommended freeze decisions

- Use the AST contract's single-result function body.
- Permit signed integer literals with a dedicated minus token, but no general unary/binary arithmetic in v0.1.
- Keep calls restricted to named functions; reject field-call syntax.
- Keep records immutable, with duplicate field names rejected semantically.
- Keep variant constructors closed to declared or host-known variants; do not claim exhaustiveness until variant definitions are expressible.
- Restrict `bounded N` to maximum collection length for List<T>; require explicit byte bounds for Bytes/String at input/task boundaries.
- Define task output references and typed bindings before implementing task parser/lowering.
- Mark all lambda/pipeline/parallel constructs in the design example as future syntax, not v0.1.

## Parser implementation gate

Do not start a full parser until the grammar and AST contract agree on block shape, signed literals, record disambiguation, task binding syntax and variant constructors. The parser must be fail-closed, bounded by nesting and node counts, and must not perform semantic capability resolution.
