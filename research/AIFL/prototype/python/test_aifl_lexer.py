import unittest

from aifl_lexer import LexError, tokenize


class LexerTests(unittest.TestCase):
    def test_keywords_symbols_and_comments(self):
        got = tokenize("// comment\nfn f(x: I64) -> I64 ! {Pure} { x; }")
        self.assertEqual(got[0].value, "fn")
        self.assertEqual(got[0].span.line, 2)
        self.assertIn("->", [token.value for token in got])
        self.assertIn("-", [token.value for token in tokenize("-1")])
        match_tokens = tokenize("match x { _ => true; }")
        self.assertIn("=>", [token.value for token in match_tokens])

    def test_utf8_byte_spans(self):
        got = tokenize('"é" name')
        self.assertEqual((got[0].span.start_byte, got[0].span.end_byte), (0, 4))
        self.assertEqual(got[1].span.start_byte, 5)

    def test_json_escape_and_surrogate_pair(self):
        self.assertEqual(tokenize('"a\\n\\uD83D\\uDE00"')[0].value, "a\n😀")

    def test_invalid_utf8(self):
        with self.assertRaises(LexError) as ctx:
            tokenize(b"x\xff")
        self.assertEqual(ctx.exception.code, "AIFL_LEX_UTF8")

    def test_lone_surrogate(self):
        with self.assertRaises(LexError) as ctx:
            tokenize('"\\uD800"')
        self.assertEqual(ctx.exception.code, "AIFL_LEX_UTF8")

    def test_bad_escape_and_unterminated_string(self):
        with self.assertRaises(LexError) as ctx:
            tokenize('"\\q"')
        self.assertEqual(ctx.exception.code, "AIFL_LEX_STRING_ESCAPE")
        with self.assertRaises(LexError) as ctx:
            tokenize('"open')
        self.assertEqual(ctx.exception.code, "AIFL_LEX_STRING_UNTERMINATED")

    def test_limits(self):
        with self.assertRaises(LexError) as ctx:
            tokenize("abcd", max_source_bytes=3)
        self.assertEqual(ctx.exception.code, "AIFL_LEX_SOURCE_LIMIT")
        with self.assertRaises(LexError) as ctx:
            tokenize("a b", max_tokens=1)
        self.assertEqual(ctx.exception.code, "AIFL_LEX_TOKEN_LIMIT")

    def test_bom_literal_is_rejected(self):
        with self.assertRaises(LexError) as ctx:
            tokenize("\ufeffaifl 0.1 Plan {}")
        self.assertEqual(ctx.exception.code, "AIFL_LEX_BOM")

    def test_crlf_tabs_and_unicode_scalar_columns(self):
        got = tokenize('a\tb\r\n"é" x')
        self.assertEqual(got[0].span.column, 1)
        self.assertEqual(got[1].span.column, 3)
        self.assertEqual(got[2].span.line, 2)
        self.assertEqual(got[2].span.column, 1)
        self.assertEqual(got[3].span.column, 5)
        self.assertEqual(got[3].span.start_byte, 10)

    def test_invalid_utf8_reports_line_and_column(self):
        with self.assertRaises(LexError) as ctx:
            tokenize(b"ok\nx\xff")
        self.assertEqual(ctx.exception.code, "AIFL_LEX_UTF8")
        self.assertEqual((ctx.exception.span.line, ctx.exception.span.column), (2, 2))
        self.assertEqual((ctx.exception.span.start_byte, ctx.exception.span.end_byte), (4, 5))

    def test_eof_counts_toward_token_limit(self):
        with self.assertRaises(ValueError):
            tokenize("", max_tokens=0)
        with self.assertRaises(LexError) as ctx:
            tokenize("a", max_tokens=1)
        self.assertEqual(ctx.exception.code, "AIFL_LEX_TOKEN_LIMIT")

    def test_surrogate_source_reports_precise_position(self):
        with self.assertRaises(LexError) as ctx:
            tokenize("a\né\ud800")
        self.assertEqual(ctx.exception.code, "AIFL_LEX_UTF8")
        self.assertEqual((ctx.exception.span.start_byte, ctx.exception.span.end_byte), (4, 4))
        self.assertEqual((ctx.exception.span.line, ctx.exception.span.column), (2, 2))

    def test_limits_reject_boolean_and_non_integer_values(self):
        for value in (True, 1.5, "10"):
            with self.assertRaises(ValueError):
                tokenize("x", max_source_bytes=value)
            with self.assertRaises(ValueError):
                tokenize("x", max_tokens=value)

    def test_non_ascii_identifier_rejected(self):
        with self.assertRaises(LexError) as ctx:
            tokenize("café")
        self.assertEqual(ctx.exception.code, "AIFL_LEX_CHAR")


if __name__ == "__main__":
    unittest.main()
