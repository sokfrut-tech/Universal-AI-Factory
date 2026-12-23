# AIFL Lexer Contract 0.1

**Status:** research prototype contract; lexer only, not a parser/compiler.

## Rules
- Input is UTF-8 bytes or a Unicode string encodable as strict UTF-8. Invalid byte sequences and lone surrogate code points are rejected.
- Default source limit is 1 MiB and default token limit is 100,000. The host may impose stricter limits.
- Identifiers are ASCII letters/underscore followed by ASCII letters/digits/underscore. Keywords remain IDENT tokens; the parser assigns keyword meaning.
- Integer tokens are unsigned decimal digit sequences. A leading minus is a separate SYMBOL. Leading-zero, signedness and target-range rules belong to parsing/semantic analysis; resource/bound fields accept unsigned integers only.
- Strings use JSON escaping and decode to Unicode scalar strings. Newlines, raw control characters, malformed escapes and lone surrogates are rejected.
- Whitespace is ASCII space, tab, CR and LF. Line comments begin with // and end before LF.
- Punctuation is emitted as SYMBOL; ->, => and - are each a single SYMBOL. The parser may combine a minus token only with an immediately following integer token to form a negative integer literal; the lexer does not produce signed-number tokens.
- Tokens carry half-open UTF-8 byte spans and 1-based line/Unicode-scalar column. EOF has an empty span.
- Lexing is deterministic and has no filesystem, network, clock, random, process or capability effects.

## Error codes
- AIFL_LEX_UTF8
- AIFL_LEX_BOM
- AIFL_LEX_SOURCE_LIMIT
- AIFL_LEX_TOKEN_LIMIT
- AIFL_LEX_STRING_NEWLINE
- AIFL_LEX_STRING_CONTROL
- AIFL_LEX_STRING_ESCAPE
- AIFL_LEX_STRING_UNTERMINATED
- AIFL_LEX_CHAR

## Non-goals
This module does not parse grammar, validate names/types/effects/graphs/capabilities, generate FEX, authorize operations or execute tasks. Its output remains untrusted syntax data.

## Cross-language conformance
Rust and Zig ports must match token kind/value, byte spans, line/column, first error code and error span on one shared corpus. Unicode is not normalized implicitly. The source and token limits are protocol guardrails, not substitutes for runtime memory limits.

## Implementation clarifications
- `max_source_bytes` and `max_tokens` are caller-tightenable only; callers cannot raise the protocol defaults.
- The token limit includes the mandatory EOF token.
- Byte-offset lookup must be linear-time or better for the whole source; repeated full-prefix UTF-8 encoding is non-conforming for the bounded-input performance objective.
- Invalid UTF-8 diagnostics should report the byte range and the 1-based line/scalar column at the first invalid sequence when that position can be established from the valid prefix.
- A leading UTF-8 BOM is rejected with `AIFL_LEX_BOM`.
- CR is whitespace and advances the scalar column; LF advances the line and resets the column. CRLF therefore counts as CR whitespace followed by one line break.
