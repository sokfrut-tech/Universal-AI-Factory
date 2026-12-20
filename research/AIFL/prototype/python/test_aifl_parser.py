import json
from pathlib import Path
import unittest

from aifl_lexer import LexError
from aifl_parser import ParseError, parse


class ParserTests(unittest.TestCase):
    def test_minimal_program_and_pure_function(self):
        result = parse("aifl 0.1 Digest { input source: String bounded 2048; fn identity(x: String) -> String ! {Pure} { x; } }")
        self.assertEqual(result.ast.version, (0, 1))
        self.assertEqual(len(result.source_digest), 64)
        self.assertEqual(result.ast.name, "Digest")
        self.assertEqual([x.kind for x in result.ast.declarations],
                         ["InputDecl", "FunctionDecl"])
        fn = result.ast.declarations[1]
        self.assertEqual(fn.get("body").get("result").kind, "NameRef")

    def test_local_lets_and_final_expression(self):
        result = parse("aifl 0.1 P { fn f(x: I64) -> I64 ! {Pure} { let y: I64 = x; let z: I64 = y; z; } }")
        block = result.ast.declarations[0].get("body")
        self.assertEqual(len(block.get("local_lets")), 2)
        self.assertEqual(block.get("result").get("name"), "z")

    def test_nested_record_and_list(self):
        result = parse('aifl 0.1 P { let value: I64 = wrap({ item: [1, 2, 3] }).item; }')
        expr = result.ast.declarations[0].get("expression")
        self.assertEqual(expr.kind, "FieldExpr")
        self.assertEqual(expr.get("target").kind, "CallExpr")

    def test_task_declaration(self):
        source = 'aifl 0.1 ReadPlan { input ref: String bounded 256; task hash(ref) -> ArtifactRef<Hash> using "artifact.hash.v1" depends [] budget { cpu_ms: 100, wall_ms: 1000, memory_bytes: 1048576 } effects ! {Read<ArtifactStore>} retry { max_attempts: 1, backoff_ms: 0 } cancel { mode: cooperative, grace_ms: 0 }; }'
        task = parse(source).ast.declarations[1]
        self.assertEqual(task.kind, "TaskDecl")
        self.assertEqual(task.get("capability_name"), "artifact.hash.v1")
        self.assertEqual(task.get("budget"),
                         (("cpu_ms", 100), ("wall_ms", 1000),
                          ("memory_bytes", 1048576)))
        self.assertEqual(task.get("cancellation"), ("cooperative", 0))

    def test_match_with_closed_constructor_syntax(self):
        source = "aifl 0.1 P { let x: Option<I64> = none; let y: I64 = match x { Some(v) => v, none => 0 }; }"
        expr = parse(source).ast.declarations[1].get("expression")
        self.assertEqual(expr.kind, "MatchExpr")
        self.assertEqual(len(expr.get("arms")), 2)
        self.assertEqual(expr.get("arms")[0].kind, "MatchArm")
        self.assertEqual(expr.get("arms")[0].get("expression").kind, "NameRef")


    def test_integer_expressions_are_literals_not_patterns(self):
        node = parse("aifl 0.1 P { let x: I64 = 7; }").ast.declarations[0].get("expression")
        self.assertEqual(node.kind, "Literal")
        self.assertEqual(node.get("literal_kind"), "Integer")
        self.assertEqual(node.get("value"), 7)

    def test_field_access_on_record_list_and_string_literals(self):
        source = 'aifl 0.1 P { let a: I64 = { item: 1 }.item; let b: I64 = [1, 2].count; let c: I64 = "abc".length; }'
        nodes = [decl.get("expression") for decl in parse(source).ast.declarations]
        self.assertTrue(all(node.kind == "FieldExpr" for node in nodes))


    def test_boolean_and_none_patterns_preserve_literal_values(self):
        source = "aifl 0.1 P { let x: Bool = true; let y: I64 = match x { true => 1, false => 0 }; let z: Option<I64> = match none { none => 0, Some(v) => v }; }"
        decls = parse(source).ast.declarations
        bool_arms = decls[1].get("expression").get("arms")
        none_arms = decls[2].get("expression").get("arms")
        self.assertEqual(bool_arms[0].get("pattern").get("pattern_kind"), "Bool")
        self.assertIs(bool_arms[0].get("pattern").get("payload"), True)
        self.assertIs(bool_arms[1].get("pattern").get("payload"), False)
        self.assertEqual(none_arms[0].get("pattern").get("pattern_kind"), "None")
        self.assertIsNone(none_arms[0].get("pattern").get("payload"))

    def test_negative_i32_and_i64_min_literals(self):
        result = parse("aifl 0.1 P { let a: I32 = -2147483648; let b: I64 = -9223372036854775808; }")
        self.assertEqual(result.ast.declarations[0].get("expression").get("value"), -2147483648)
        self.assertEqual(result.ast.declarations[1].get("expression").get("value"), -9223372036854775808)

    def test_negative_zero_rejected(self):
        with self.assertRaises(ParseError) as ctx:
            parse("aifl 0.1 P { let x: I64 = -0; }")
        self.assertEqual(ctx.exception.code, "AIFL_PARSE_INTEGER")

    def test_minus_must_be_adjacent(self):
        with self.assertRaises(ParseError) as ctx:
            parse("aifl 0.1 P { let x: I64 = - 1; }")
        self.assertEqual(ctx.exception.code, "AIFL_PARSE_INTEGER")

    def test_leading_zero_rejected(self):
        with self.assertRaises(ParseError) as ctx:
            parse("aifl 0.1 P { let x: I64 = 007; }")
        self.assertEqual(ctx.exception.code, "AIFL_PARSE_INTEGER")

    def test_function_requires_final_expression(self):
        with self.assertRaises(ParseError) as ctx:
            parse("aifl 0.1 P { fn f() -> I64 ! {Pure} { let x: I64 = 1; } }")
        self.assertEqual(ctx.exception.code, "AIFL_PARSE_UNEXPECTED_TOKEN")

    def test_expression_statement_not_allowed(self):
        with self.assertRaises(ParseError):
            parse("aifl 0.1 P { fn f() -> I64 ! {Pure} { 1; 2; } }")

    def test_unknown_effect_rejected(self):
        with self.assertRaises(ParseError):
            parse("aifl 0.1 P { fn f() -> I64 ! {Magic<Host>} { 1; } }")

    def test_unknown_budget_field_rejected(self):
        with self.assertRaises(ParseError):
            parse('aifl 0.1 P { task t() -> I64 using "compute.v1" depends [] budget { cpu_ms: 1, memory: 2 } effects ! {Pure} retry { max_attempts: 1, backoff_ms: 0 } cancel { mode: cooperative, grace_ms: 0 }; }')

    def test_manual_only_cancellation(self):
        source = 'aifl 0.1 P { task t() -> I64 using "compute.v1" depends [] budget { cpu_ms: 1, wall_ms: 1, memory_bytes: 1048576 } effects ! {Pure} retry { max_attempts: 1, backoff_ms: 0 } cancel { mode: manual_only, grace_ms: 0 }; }'
        self.assertEqual(parse(source).ast.declarations[0].get("cancellation"),
                         ("manual_only", 0))

    def test_depth_limit(self):
        nested = "[" * 8 + "1" + "]" * 8
        source = f"aifl 0.1 P {{ let x: I64 = {nested}; }}"
        with self.assertRaises(ParseError) as ctx:
            parse(source, max_depth=4)
        self.assertEqual(ctx.exception.code, "AIFL_PARSE_DEPTH_LIMIT")

    def test_trailing_tokens_rejected(self):
        with self.assertRaises(ParseError):
            parse("aifl 0.1 P {} extra")


    def test_ast_node_limit(self):
        source = "aifl 0.1 P { let a: I64 = 1; let b: I64 = 2; }"
        with self.assertRaises(ParseError) as ctx:
            parse(source, max_nodes=1)
        self.assertEqual(ctx.exception.code, "AIFL_PARSE_NODE_LIMIT")

    def test_program_root_counts_toward_ast_node_limit(self):
        parse("aifl 0.1 P {}", max_nodes=1)
        with self.assertRaises(ParseError) as ctx:
            parse("aifl 0.1 P { let x: I64 = 1; }", max_nodes=1)
        self.assertEqual(ctx.exception.code, "AIFL_PARSE_NODE_LIMIT")

    def test_parser_limits_cannot_be_raised(self):
        with self.assertRaises(ValueError):
            parse("aifl 0.1 P {}", max_depth=65)
        with self.assertRaises(ValueError):
            parse("aifl 0.1 P {}", max_nodes=100001)


    def test_all_concrete_language_corpus_sources_are_syntactically_classified(self):
        corpus_path = Path(__file__).resolve().parents[2] / "aifl-0.1-conformance-corpus.json"
        corpus = json.loads(corpus_path.read_text(encoding="utf-8"))
        expected_lexical = {"non-ascii-identifier"}
        expected_parse = {"integer-leading-zero", "negative-zero"}
        for case in corpus["cases"]:
            if "source" not in case:
                continue
            with self.subTest(case=case["id"]):
                if case["id"] in expected_lexical:
                    with self.assertRaises(LexError):
                        parse(case["source"])
                elif case["id"] in expected_parse:
                    with self.assertRaises(ParseError):
                        parse(case["source"])
                else:
                    parse(case["source"])

    def test_ast_spans_are_utf8_byte_ranges(self):
        result = parse('aifl 0.1 P { let x: String = "é"; }')
        node = result.ast.declarations[0]
        self.assertGreater(node.span.end_byte, node.span.start_byte)
        self.assertEqual(node.span.line, 1)


if __name__ == "__main__":
    unittest.main()
