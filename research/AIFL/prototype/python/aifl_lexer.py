"""Bounded AIFL lexer reference prototype; lexer only, no execution."""
from array import array
from dataclasses import dataclass
import json


DEFAULT_MAX_SOURCE_BYTES = 1_048_576
DEFAULT_MAX_TOKENS = 100_000


@dataclass(frozen=True)
class Span:
    start_byte: int
    end_byte: int
    line: int
    column: int


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    span: Span


class LexError(ValueError):
    def __init__(self, code, message, span):
        super().__init__(f"{code}: {message} at {span.line}:{span.column}")
        self.code, self.message, self.span = code, message, span


def _line_column(prefix):
    line = prefix.count(b"\n") + 1
    last_lf = prefix.rfind(b"\n")
    column_bytes = len(prefix) if last_lf < 0 else len(prefix) - last_lf - 1
    tail = prefix[last_lf + 1:] if last_lf >= 0 else prefix
    # The prefix is valid UTF-8 before the reported decoder error.
    return line, len(tail.decode("utf-8", "strict")) + 1


def tokenize(source, max_source_bytes=DEFAULT_MAX_SOURCE_BYTES,
             max_tokens=DEFAULT_MAX_TOKENS):
    if isinstance(max_source_bytes, bool) or not isinstance(max_source_bytes, int) or not 0 <= max_source_bytes <= DEFAULT_MAX_SOURCE_BYTES:
        raise ValueError("max_source_bytes must be an integer within the protocol limit")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 1 <= max_tokens <= DEFAULT_MAX_TOKENS:
        raise ValueError("max_tokens must be an integer within the protocol limit")

    if isinstance(source, bytes):
        raw = source
        if len(raw) > max_source_bytes:
            raise LexError("AIFL_LEX_SOURCE_LIMIT", "source too large", Span(0, 0, 1, 1))
        try:
            text = raw.decode("utf-8", "strict")
        except UnicodeDecodeError as exc:
            line, column = _line_column(raw[:exc.start])
            raise LexError("AIFL_LEX_UTF8", "invalid UTF-8",
                           Span(exc.start, exc.end, line, column)) from None
    elif isinstance(source, str):
        try:
            raw = source.encode("utf-8", "strict")
        except UnicodeEncodeError as exc:
            prefix = source[:exc.start].encode("utf-8", "strict")
            line, column = _line_column(prefix)
            offset = len(prefix)
            raise LexError("AIFL_LEX_UTF8", "surrogate code point",
                           Span(offset, offset, line, column)) from None
        if len(raw) > max_source_bytes:
            raise LexError("AIFL_LEX_SOURCE_LIMIT", "source too large", Span(0, 0, 1, 1))
        text = source
    else:
        raise TypeError("source must be str or bytes")

    if text.startswith("\ufeff"):
        raise LexError("AIFL_LEX_BOM", "UTF-8 BOM is not permitted", Span(0, 3, 1, 1))

    # Compact O(n) byte-offset table avoids repeatedly encoding every prefix
    # (which made the previous implementation quadratic on many-token inputs).
    byte_offsets = array("I", [0])
    for char in text:
        byte_offsets.append(byte_offsets[-1] + len(char.encode("utf-8")))

    tokens, i, line, col = [], 0, 1, 1
    n = len(text)

    def pos(index):
        return byte_offsets[index]

    def add(kind, value, a, b, ln, cl):
        if len(tokens) >= max_tokens - 1:  # reserve one slot for EOF
            raise LexError("AIFL_LEX_TOKEN_LIMIT", "too many tokens",
                           Span(pos(a), pos(b), ln, cl))
        tokens.append(Token(kind, value, Span(pos(a), pos(b), ln, cl)))

    while i < n:
        ch = text[i]
        if ch in " \t\r":
            i += 1
            col += 1
            continue
        if ch == "\n":
            i += 1
            line += 1
            col = 1
            continue
        if text.startswith("//", i):
            i += 2
            col += 2
            while i < n and text[i] != "\n":
                i += 1
                col += 1
            continue

        a, ln, cl = i, line, col
        if ch == '"':
            i += 1
            col += 1
            escaped = False
            while i < n:
                c = text[i]
                if c in "\r\n":
                    raise LexError("AIFL_LEX_STRING_NEWLINE", "newline in string",
                                   Span(pos(a), pos(i + 1), ln, cl))
                if ord(c) < 32:
                    raise LexError("AIFL_LEX_STRING_CONTROL", "control in string",
                                   Span(pos(a), pos(i + 1), ln, cl))
                if c == '"' and not escaped:
                    i += 1
                    col += 1
                    try:
                        value = json.loads(text[a:i])
                    except ValueError:
                        raise LexError("AIFL_LEX_STRING_ESCAPE", "invalid JSON escape",
                                       Span(pos(a), pos(i), ln, cl)) from None
                    if any(0xD800 <= ord(x) <= 0xDFFF for x in value):
                        raise LexError("AIFL_LEX_UTF8", "lone surrogate",
                                       Span(pos(a), pos(i), ln, cl))
                    add("STRING", value, a, i, ln, cl)
                    break
                if c == "\\" and not escaped:
                    escaped = True
                else:
                    escaped = False
                i += 1
                col += 1
            else:
                raise LexError("AIFL_LEX_STRING_UNTERMINATED", "unterminated string",
                               Span(pos(a), pos(n), ln, cl))
            continue

        if ch.isascii() and (ch.isalpha() or ch == "_"):
            i += 1
            while i < n and text[i].isascii() and (text[i].isalnum() or text[i] == "_"):
                i += 1
            col += i - a
            add("IDENT", text[a:i], a, i, ln, cl)
            continue

        if ch.isascii() and ch.isdigit():
            i += 1
            while i < n and text[i].isascii() and text[i].isdigit():
                i += 1
            col += i - a
            add("INTEGER", text[a:i], a, i, ln, cl)
            continue

        if text.startswith("->", i) or text.startswith("=>", i):
            symbol = text[i:i + 2]
            i += 2
            col += 2
            add("SYMBOL", symbol, a, i, ln, cl)
            continue
        if ch in "{}()[],:;.!<>_=-":
            i += 1
            col += 1
            add("SYMBOL", ch, a, i, ln, cl)
            continue

        raise LexError("AIFL_LEX_CHAR", f"unsupported U+{ord(ch):04X}",
                       Span(pos(a), pos(a + 1), ln, cl))

    end = pos(n)
    tokens.append(Token("EOF", "", Span(end, end, line, col)))
    return tuple(tokens)
