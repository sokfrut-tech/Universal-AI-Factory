# AIFL Lexer Contract 0.1

**Status:** research prototype contract; lexer only, not a parser/compiler.

## Rules
- Input is UTF-8 bytes or a Unicode string encodable as strict UTF-8. Invalid byte sequences and lone surrogate code points are rejected.
- Default source limit is 1 MiB and default token limit is 100,000. The host may impose stricter limits.
- Identifiers are ASCII letters/underscore followed by ASCII letters/digits/underscore. Keywords remain IDENT tokens; the parser assigns keyword meaning.
- Integer tokens are unsigned decimal digit sequences. Leading-zero, signedness and target-range rules belong to parsing/semantic analysis.
- Strings use JSON escaping and decode to Unicode scalar strings. Newlines, raw control characters, malformed escapes and lone surrogates are rejected.
- Whitespace is ASCII space, tab, CR and LF. Line comments begin with // and end before LF.
- Punctuation is emitted as SYMBOL; -> is a single SYMBOL.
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
