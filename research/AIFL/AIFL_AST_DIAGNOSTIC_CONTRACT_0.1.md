# AIFL AST and Diagnostic Contract 0.1

**Status:** proposed compiler interface; a bounded Python syntax-parser prototype exists, but this contract and the AST wire format are not frozen.
**Purpose:** freeze the seam between parser, semantic analysis, lowering and independent verification.

## 1. Source coordinates

Source is decoded as strict UTF-8. Invalid byte sequences, a UTF-8 BOM (unless a later version explicitly allows it), and unpaired surrogate escapes are rejected before AST construction.

Every span uses zero-based UTF-8 byte offsets with an exclusive end offset: [start, end). Line and column are derived views, not identity fields. Columns count Unicode scalar values from 1; tabs count as one scalar in 0.1. A span must lie within the original source byte range.

AST nodes preserve their original source span. Synthetic nodes carry an origin span and a synthetic flag. No host absolute path is included in source identity.

## 2. AST node families

The initial AST is a closed tagged union:

- Program(version, name, declarations, span)
- InputDecl(name, type, optional_bound, span)
- LetDecl(name, declared_type, expression, span)
- FunctionDecl(name, parameters, return_type, effects, body, span)
- TaskDecl(name, arguments, output_type, capability_name, dependencies, budget, effects, retry, cancellation, evidence_requirement, span)
- TypeName(name, span)
- GenericType(name, arguments, span)
- RecordType(fields, span)
- Literal(kind, value, span)
- NameRef(name, span)
- RecordExpr(fields, span)
- ListExpr(items, span)
- CallExpr(callee_name, arguments, span)
- FieldExpr(target, field_name, span)
- LetExpr(name, declared_type, value, body, span)
- MatchExpr(subject, arms, span)
- MatchArm(pattern, expression, span)
- Pattern(kind, payload, span)

All collections preserve source order. AST nodes are immutable after construction. Parser-specific token objects do not escape the parser module.

## 3. Typed IR annotations

Semantic analysis must not mutate the syntax AST. It creates a separate typed IR carrying:
- resolved symbol identity;
- resolved concrete type;
- inferred/declared effect row;
- finite bound metadata;
- task dependency edges;
- capability descriptor identity/version (resolved from trusted host input, not source);
- evidence obligations;
- source origin span.

No typed IR field may contain an authorization decision that the runtime would trust instead of rechecking the FEX document.

## 4. Function body and expression result

A function body is a non-empty sequence of zero or more local let declarations followed by exactly one final expression. The final expression is the function result. Earlier expression statements are not allowed in 0.1 because they would be pure and semantically redundant.

The grammar's block production should therefore be interpreted as:

    block = "{" { local_let_decl } expression ";" "}" ;
    local_let_decl = "let" identifier ":" type "=" expression ";" ;

A task declaration is not an expression and cannot appear inside a function body.

## 5. Stable diagnostic envelope

Each diagnostic contains:
- code: stable ASCII identifier;
- phase: lexical | parse | name | type | effect | bound | graph | lower;
- severity: error | warning;
- message: short, deterministic and non-sensitive;
- primary_span: [start,end);
- related_spans: ordered list, possibly empty;
- notes: ordered list of deterministic non-sensitive strings.

Diagnostic ordering is:
1. phase order as listed above;
2. primary start byte offset;
3. stable code lexical order;
4. deterministic insertion order for same-span related diagnostics.

A fatal decoding or parser-state error may stop later analysis. The compiler must not emit a partial FEX plan if any error diagnostic exists.

## 6. Stable initial diagnostic codes

- AIFL_LEX_UTF8
- AIFL_LEX_BOM
- AIFL_LEX_SOURCE_LIMIT
- AIFL_LEX_TOKEN_LIMIT
- AIFL_LEX_STRING_NEWLINE
- AIFL_LEX_STRING_CONTROL
- AIFL_LEX_STRING_ESCAPE
- AIFL_LEX_STRING_UNTERMINATED
- AIFL_LEX_CHAR
- AIFL_PARSE_UNEXPECTED_TOKEN
- AIFL_PARSE_INVALID_ESCAPE
- AIFL_PARSE_INTEGER
- AIFL_PARSE_DEPTH_LIMIT
- AIFL_PARSE_NODE_LIMIT
- AIFL_NAME_DUPLICATE
- AIFL_NAME_UNRESOLVED
- AIFL_TYPE_MISMATCH
- AIFL_TYPE_INTEGER_RANGE
- AIFL_TYPE_NONEXHAUSTIVE_MATCH
- AIFL_TYPE_TRUSTED_CONSTRUCTOR
- AIFL_EFFECT_PURE_CALLS_EFFECT
- AIFL_EFFECT_PROFILE_DENIED
- AIFL_EFFECT_RETRY_UNSAFE
- AIFL_BOUND_MISSING
- AIFL_BOUND_RANGE
- AIFL_BOUND_COLLECTION
- AIFL_GRAPH_DUPLICATE_TASK
- AIFL_GRAPH_DEPENDENCY_MISSING
- AIFL_GRAPH_CYCLE
- AIFL_LOWER_UNREPRESENTABLE

Implementations may add codes only through a versioned registry update. Renaming or changing the meaning of an existing code requires a language/compiler compatibility note.

## 7. Parser/compiler interface

The parser returns either:
- ParseSuccess { ast, source_digest, parser_version }, or
- ParseFailure { diagnostics }.

The semantic analyzer accepts ParseSuccess plus an explicit immutable trusted-profile snapshot. It must not fetch profiles from network or filesystem itself.

The lowerer accepts only a fully validated typed IR and an explicit FEX target version. It returns FEX bytes plus source-map metadata or a deterministic diagnostic. It never writes to the Factory ledger or invokes capabilities.

## 8. Required invariants

- No AST node can be created with an out-of-range span.
- No invalid UTF-8 source can reach semantic analysis.
- Duplicate declarations are not silently shadowed.
- No unknown identifier becomes an implicit external lookup.
- No parser recovery can transform malformed source into executable FEX.
- Diagnostics do not leak secrets or host-specific absolute paths.
- Compiler output is absent when any error exists.
- Independent FEX validation is mandatory after lowering.


## 8A. Phase ownership and lexer-to-diagnostic mapping

Lexical failures retain the exact `AIFL_LEX_*` codes defined by the lexer contract; they must not be renamed to parse errors by a parser wrapper. The parser owns `AIFL_PARSE_*` codes only after a valid token stream exists.

Canonical initial lexical codes are:
- invalid UTF-8 bytes or unpaired source surrogate: `AIFL_LEX_UTF8`;
- leading BOM: `AIFL_LEX_BOM`;
- source byte ceiling: `AIFL_LEX_SOURCE_LIMIT`;
- token ceiling (including EOF): `AIFL_LEX_TOKEN_LIMIT`;
- raw newline/control/malformed escape/unterminated string: the matching `AIFL_LEX_STRING_*` code;
- invalid character or unsupported punctuation: `AIFL_LEX_CHAR`.

The parser owns `AIFL_PARSE_UNEXPECTED_TOKEN`, `AIFL_PARSE_INTEGER`, `AIFL_PARSE_DEPTH_LIMIT`, and `AIFL_PARSE_NODE_LIMIT`. `AIFL_PARSE_INVALID_ESCAPE` is reserved only if escape validation is intentionally deferred (the current lexer does not defer it). Do not duplicate one malformed string into both lexical and parse diagnostics.

Stable diagnostic codes are compared byte-for-byte across implementations. A phase adapter may add display text but cannot rewrite the code or primary byte span.


## 9. Python parser prototype representation

The first Python reference prototype exposes an immutable `Program` and a closed `Node(kind, fields, span)` tagged record. This keeps the initial implementation compact while preserving the node-family tags and immutable ordered child tuples. It is not yet the final cross-language AST wire format.

`ParseSuccess` includes the AST, SHA-256 digest of the exact source bytes and parser version. Lexical errors propagate with their original `AIFL_LEX_*` code. Syntax errors raise `ParseError` with `AIFL_PARSE_*` code and the primary UTF-8 byte span. A future stable compiler API may wrap these in explicit success/failure result records, but must preserve diagnostic codes/spans.

The parser enforces both nesting and AST-node ceilings. `AIFL_PARSE_DEPTH_LIMIT` is used only for nesting; `AIFL_PARSE_NODE_LIMIT` is used for node-count exhaustion.


## 10. Python syntax prototype scope (research-only)

The current reference parser is `research/AIFL/prototype/python/aifl_parser.py`. It implements recursive descent over the exact lexer token stream and returns immutable `Program` and `Node(kind, ordered_fields, span)` records. It covers the candidate program header, input/top-level let/function/task declarations, generic and record types, effect rows, local lets plus one final function expression, literals, names, named calls, field access, records, lists, let-expressions, match arms/patterns, budgets, retry/cancellation and evidence clauses.

The parser enforces a maximum nesting depth of 64 and AST node count of 100,000 by default; callers may tighten but not raise these limits. Decimal integer magnitude is bounded to 19 digits before conversion. Signed I32/I64 range checks, symbol resolution, duplicate declarations/fields, closed-variant exhaustiveness, effect consistency, capability-profile authorization, resource ceilings and DAG validation belong to semantic analysis, not syntax parsing.

Parser tests live in `research/AIFL/prototype/python/test_aifl_parser.py`. The current suite includes corpus-source syntax classification and parser boundary tests. A successful parse is not a successful compile: no FEX lowering or execution is implied. The generic Node representation is provisional and must be mapped to an agreed language-neutral AST representation before Rust/Zig ports are treated as parity implementations.
