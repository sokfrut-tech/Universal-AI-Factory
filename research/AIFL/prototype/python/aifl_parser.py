"""Bounded AIFL 0.1 recursive-descent parser prototype.

This module parses syntax only. It does not resolve names, authorize effects,
validate trusted profiles, lower FEX, or execute tasks.
"""
from dataclasses import dataclass
import hashlib
from typing import Any

from aifl_lexer import LexError, Span, Token, tokenize


DEFAULT_MAX_DEPTH = 64
DEFAULT_MAX_NODES = 100_000


@dataclass(frozen=True)
class Node:
    kind: str
    fields: tuple
    span: Span

    def get(self, name, default=None):
        for key, value in self.fields:
            if key == name:
                return value
        return default


@dataclass(frozen=True)
class Program:
    version: tuple
    name: str
    declarations: tuple
    span: Span


@dataclass(frozen=True)
class ParseSuccess:
    ast: Program
    source_digest: str
    parser_version: str = "aifl-parser-python-0.1.0"


class ParseError(ValueError):
    def __init__(self, code: str, message: str, span: Span):
        super().__init__(f"{code}: {message} at {span.line}:{span.column}")
        self.code = code
        self.message = message
        self.span = span


class Parser:
    def __init__(self, tokens, max_depth=DEFAULT_MAX_DEPTH,
                 max_nodes=DEFAULT_MAX_NODES):
        if isinstance(max_depth, bool) or not isinstance(max_depth, int) or not 1 <= max_depth <= DEFAULT_MAX_DEPTH:
            raise ValueError("max_depth must be within the protocol limit")
        if isinstance(max_nodes, bool) or not isinstance(max_nodes, int) or not 1 <= max_nodes <= DEFAULT_MAX_NODES:
            raise ValueError("max_nodes must be within the protocol limit")
        self.tokens = tokens
        self.i = 0
        self.max_depth = max_depth
        self.max_nodes = max_nodes
        self.node_count = 0
        self.depth = 0

    @property
    def current(self):
        return self.tokens[self.i]

    def at(self, value):
        return self.current.value == value

    def take(self):
        token = self.current
        if token.kind != "EOF":
            self.i += 1
        return token

    def accept(self, value):
        if self.at(value):
            return self.take()
        return None

    def expect(self, value):
        if not self.at(value):
            self.fail(f"expected {value!r}")
        return self.take()

    def expect_kind(self, kind, description=None):
        if self.current.kind != kind:
            self.fail(f"expected {description or kind.lower()}")
        return self.take()

    def fail(self, message, token=None, code="AIFL_PARSE_UNEXPECTED_TOKEN"):
        token = token or self.current
        raise ParseError(code, message, token.span)

    def identifier(self):
        token = self.expect_kind("IDENT", "identifier")
        if token.value in {"true", "false", "none"}:
            self.fail("reserved literal cannot be used as an identifier", token)
        return token

    def make(self, kind, start, end=None, **fields):
        self.node_count += 1
        if self.node_count > self.max_nodes:
            self.fail("AST node limit exceeded", start, "AIFL_PARSE_NODE_LIMIT")
        end = end or start
        return Node(kind, tuple(fields.items()),
                    Span(start.span.start_byte, end.span.end_byte,
                         start.span.line, start.span.column))

    def nested(self):
        self.depth += 1
        if self.depth > self.max_depth:
            self.depth -= 1
            self.fail("parser nesting limit exceeded",
                      code="AIFL_PARSE_DEPTH_LIMIT")

    def leave(self):
        self.depth -= 1

    def parse(self):
        start = self.expect("aifl")
        major = self.unsigned_integer()
        self.expect(".")
        minor = self.unsigned_integer()
        name = self.identifier()
        self.expect("{")
        declarations = []
        while not self.at("}") and self.current.kind != "EOF":
            before = self.i
            declarations.append(self.declaration())
            if self.i == before:
                self.fail("parser made no progress")
        end = self.expect("}")
        self.expect_kind("EOF", "end of source")
        # The Program root is part of the AST node budget, just like every Node.
        if self.node_count + 1 > self.max_nodes:
            self.fail("AST node limit exceeded", start, "AIFL_PARSE_NODE_LIMIT")
        return Program((major, minor), name.value, tuple(declarations),
                       Span(start.span.start_byte, end.span.end_byte,
                            start.span.line, start.span.column))

    def declaration(self):
        if self.at("input"):
            return self.input_decl()
        if self.at("let"):
            return self.let_decl()
        if self.at("fn"):
            return self.function_decl()
        if self.at("task"):
            return self.task_decl()
        self.fail("expected input, let, fn, or task declaration")

    def input_decl(self):
        start = self.expect("input")
        name = self.identifier()
        self.expect(":")
        typ = self.type_expr()
        bound = None
        if self.accept("bounded"):
            bound = self.unsigned_integer()
        end = self.expect(";")
        return self.make("InputDecl", start, end, name=name.value,
                         declared_type=typ, bound=bound)

    def let_decl(self):
        start = self.expect("let")
        name = self.identifier()
        self.expect(":")
        typ = self.type_expr()
        self.expect("=")
        value = self.expression()
        end = self.expect(";")
        return self.make("LetDecl", start, end, name=name.value,
                         declared_type=typ, expression=value)

    def function_decl(self):
        start = self.expect("fn")
        name = self.identifier()
        self.expect("(")
        params = self.parameters(")")
        self.expect(")")
        self.expect("->")
        result = self.type_expr()
        effects = self.effect_row()
        body = self.block()
        return self.make("FunctionDecl", start,
                         _TokenEnd(body.span), name=name.value,
                         parameters=params, return_type=result,
                         effects=effects, body=body)

    def parameters(self, closing):
        values = []
        if self.at(closing):
            return tuple(values)
        while True:
            name = self.identifier()
            self.expect(":")
            typ = self.type_expr()
            values.append((name.value, typ))
            if not self.accept(","):
                break
        return tuple(values)

    def type_expr(self):
        self.nested()
        try:
            if self.at("{"):
                start = self.take()
                fields = []
                if not self.at("}"):
                    while True:
                        name = self.identifier()
                        self.expect(":")
                        fields.append((name.value, self.type_expr()))
                        if not self.accept(","):
                            break
                end = self.expect("}")
                return self.make("RecordType", start, end, fields=tuple(fields))
            name = self.identifier()
            if self.accept("<"):
                args = [self.type_expr()]
                while self.accept(","):
                    args.append(self.type_expr())
                end = self.expect(">")
                return self.make("GenericType", name, end,
                                 name=name.value, arguments=tuple(args))
            return self.make("TypeName", name, name, name=name.value)
        finally:
            self.leave()

    def effect_row(self):
        self.expect("!")
        start = self.expect("{")
        effects = []
        if not self.at("}"):
            while True:
                name = self.identifier()
                allowed = {"Pure", "Read", "Write", "Network", "Process",
                           "Model", "Clock", "Random", "Evidence"}
                if name.value not in allowed:
                    self.fail("unknown effect name", name)
                if self.accept("<"):
                    if name.value == "Pure":
                        self.fail("Pure effect cannot have a type argument", name)
                    arg = self.identifier()
                    self.expect(">")
                    effects.append((name.value, arg.value))
                else:
                    if name.value != "Pure":
                        self.fail("effect requires a type argument", name)
                    effects.append((name.value, None))
                if not self.accept(","):
                    break
        self.expect("}")
        return tuple(effects)

    def block(self):
        start = self.expect("{")
        self.nested()
        try:
            local_lets = []
            while self.at("let"):
                let_start = self.take()
                name = self.identifier()
                self.expect(":")
                typ = self.type_expr()
                self.expect("=")
                value = self.expression()
                let_end = self.expect(";")
                local_lets.append(self.make("LocalLet", let_start, let_end,
                                            name=name.value,
                                            declared_type=typ, value=value))
            result = self.expression()
            self.expect(";")
            end = self.expect("}")
            return self.make("Block", start, end,
                             local_lets=tuple(local_lets), result=result)
        finally:
            self.leave()

    def task_decl(self):
        start = self.expect("task")
        name = self.identifier()
        self.expect("(")
        args = self.arguments(")")
        self.expect(")")
        self.expect("->")
        output_type = self.type_expr()
        self.expect("using")
        capability = self.expect_kind("STRING", "capability string")
        self.expect("depends")
        self.expect("[")
        dependencies = []
        if not self.at("]"):
            dependencies.append(self.identifier().value)
            while self.accept(","):
                dependencies.append(self.identifier().value)
        self.expect("]")
        budget = self.budget_block()
        effects = self.effect_row_after_keyword("effects")
        retry = self.named_integer_block("retry",
                                         ("max_attempts", "backoff_ms"))
        cancel = self.cancel_block()
        evidence = None
        if self.accept("requires"):
            self.expect("evidence")
            self.expect("(")
            evidence = self.expect_kind("STRING", "evidence media type").value
            self.expect(")")
        end = self.expect(";")
        return self.make("TaskDecl", start, end, name=name.value,
                         arguments=args, output_type=output_type,
                         capability_name=capability.value,
                         dependencies=tuple(dependencies), budget=budget,
                         effects=effects, retry=retry, cancellation=cancel,
                         evidence_requirement=evidence)

    def arguments(self, closing):
        values = []
        if self.at(closing):
            return tuple(values)
        while True:
            values.append(self.expression())
            if not self.accept(","):
                break
        return tuple(values)

    def budget_block(self):
        self.expect("budget")
        self.expect("{")
        items = []
        if self.at("}"):
            self.fail("budget requires at least one field")
        while True:
            key = self.identifier()
            if key.value not in {"cpu_ms", "wall_ms", "memory_bytes",
                                 "input_bytes", "output_bytes", "fuel"}:
                self.fail("unknown budget field", key)
            self.expect(":")
            value = self.unsigned_integer()
            items.append((key.value, value))
            if not self.accept(","):
                break
        self.expect("}")
        return tuple(items)

    def effect_row_after_keyword(self, keyword):
        self.expect(keyword)
        return self.effect_row()

    def named_integer_block(self, keyword, keys):
        self.expect(keyword)
        self.expect("{")
        result = []
        for index, key in enumerate(keys):
            if index:
                self.expect(",")
            actual = self.identifier()
            if actual.value != key:
                self.fail(f"expected field {key!r}", actual)
            self.expect(":")
            result.append(self.unsigned_integer())
        self.expect("}")
        return tuple(result)

    def cancel_block(self):
        self.expect("cancel")
        self.expect("{")
        mode_key = self.identifier()
        if mode_key.value != "mode":
            self.fail("expected field 'mode'", mode_key)
        self.expect(":")
        mode = self.identifier()
        if mode.value not in {"cooperative", "terminate_after_grace", "manual_only"}:
            self.fail("unknown cancellation mode", mode)
        self.expect(",")
        grace_key = self.identifier()
        if grace_key.value != "grace_ms":
            self.fail("expected field 'grace_ms'", grace_key)
        self.expect(":")
        grace = self.unsigned_integer()
        self.expect("}")
        return (mode.value, grace)

    def unsigned_integer(self):
        token = self.expect_kind("INTEGER", "unsigned integer")
        if len(token.value) > 1 and token.value.startswith("0"):
            self.fail("leading zero is not permitted", token, "AIFL_PARSE_INTEGER")
        if len(token.value) > 19:
            self.fail("integer magnitude exceeds the 0.1 parser ceiling", token,
                      "AIFL_PARSE_INTEGER")
        return int(token.value)

    def expression(self):
        self.nested()
        try:
            return self._expression()
        finally:
            self.leave()

    def _expression(self):
        if self.at("let"):
            start = self.take()
            name = self.identifier()
            self.expect(":")
            typ = self.type_expr()
            self.expect("=")
            value = self.expression()
            self.expect("in")
            body = self.expression()
            value = self.make("LetExpr", start, _TokenEnd(body.span),
                              name=name.value, declared_type=typ,
                              value=value, body=body)
            return self.field_suffix(value)
        if self.at("match"):
            return self.field_suffix(self.match_expr())
        if self.at("{"):
            return self.field_suffix(self.record_expr())
        if self.at("["):
            return self.field_suffix(self.list_expr())
        if self.at("-") or self.current.kind == "INTEGER":
            return self.field_suffix(self.integer_literal())
        if self.current.kind == "STRING":
            token = self.take()
            value = self.make("Literal", token, token, literal_kind="String",
                              value=token.value)
            return self.field_suffix(value)
        if self.at("true") or self.at("false"):
            token = self.take()
            value = self.make("Literal", token, token, literal_kind="Bool",
                              value=(token.value == "true"))
            return self.field_suffix(value)
        if self.at("none"):
            token = self.take()
            value = self.make("Literal", token, token, literal_kind="None",
                              value=None)
            return self.field_suffix(value)
        if self.at("("):
            self.take()
            value = self.expression()
            self.expect(")")
        else:
            name = self.identifier()
            if self.accept("("):
                args = self.arguments(")")
                end = self.expect(")")
                value = self.make("CallExpr", name, end,
                                  callee_name=name.value, arguments=args)
            else:
                value = self.make("NameRef", name, name, name=name.value)
        return self.field_suffix(value)

    def field_suffix(self, value):
        while self.accept("."):
            field = self.identifier()
            value = self.make("FieldExpr", _TokenStart(value.span),
                              field, target=value, field_name=field.value)
        return value

    def integer_literal(self):
        minus = self.accept("-")
        negative = minus is not None
        token = self.expect_kind("INTEGER", "integer literal")
        if negative and minus.span.end_byte != token.span.start_byte:
            self.fail("minus must be adjacent to integer literal", token,
                      "AIFL_PARSE_INTEGER")
        if len(token.value) > 1 and token.value.startswith("0"):
            self.fail("leading zero is not permitted", token, "AIFL_PARSE_INTEGER")
        if len(token.value) > 19:
            self.fail("integer magnitude exceeds the 0.1 parser ceiling", token,
                      "AIFL_PARSE_INTEGER")
        if negative and token.value == "0":
            self.fail("negative zero is not permitted", token, "AIFL_PARSE_INTEGER")
        value = int(token.value)
        if negative:
            value = -value
        start = minus if negative else token
        return self.make("Literal", start, token, literal_kind="Integer",
                         value=value, negative=negative)

    def record_expr(self):
        start = self.expect("{")
        self.nested()
        try:
            fields = []
            if not self.at("}"):
                while True:
                    name = self.identifier()
                    self.expect(":")
                    value = self.expression()
                    fields.append((name.value, value))
                    if not self.accept(","):
                        break
            end = self.expect("}")
            return self.make("RecordExpr", start, end, fields=tuple(fields))
        finally:
            self.leave()

    def list_expr(self):
        start = self.expect("[")
        self.nested()
        try:
            items = self.arguments("]")
            end = self.expect("]")
            return self.make("ListExpr", start, end, items=items)
        finally:
            self.leave()

    def match_expr(self):
        start = self.expect("match")
        subject = self.expression()
        self.expect("{")
        self.nested()
        try:
            arms = []
            while not self.at("}") and self.current.kind != "EOF":
                pattern = self.pattern()
                self.expect("=>")
                expr = self.expression()
                arms.append(self.make("MatchArm", _TokenStart(pattern.span),
                                      _TokenEnd(expr.span), pattern=pattern,
                                      expression=expr))
                if not self.accept(","):
                    break
            end = self.expect("}")
            if not arms:
                self.fail("match requires at least one arm", end)
            return self.make("MatchExpr", start, end, subject=subject,
                             arms=tuple(arms))
        finally:
            self.leave()

    def pattern(self):
        if self.at("_"):
            token = self.take()
            return self.make("Pattern", token, token, pattern_kind="Wildcard",
                             payload=None)
        if self.at("-") or self.current.kind == "INTEGER":
            literal = self.integer_literal()
            return self.make("Pattern", _TokenStart(literal.span),
                             _TokenEnd(literal.span), pattern_kind="Integer",
                             payload=literal.get("value"))
        if self.current.kind == "STRING":
            token = self.take()
            return self.make("Pattern", token, token, pattern_kind="String",
                             payload=token.value)
        if self.at("true") or self.at("false") or self.at("none"):
            token = self.take()
            payload = (token.value == "true") if token.value in {"true", "false"} else None
            return self.make("Pattern", token, token,
                             pattern_kind=("Bool" if token.value in {"true", "false"} else "None"),
                             payload=payload)
        name = self.identifier()
        if self.accept("("):
            bindings = []
            if not self.at(")"):
                bindings.append(self.identifier().value)
                while self.accept(","):
                    bindings.append(self.identifier().value)
            end = self.expect(")")
            return self.make("Pattern", name, end,
                             pattern_kind="Constructor",
                             payload=(name.value, tuple(bindings)))
        return self.make("Pattern", name, name,
                         pattern_kind="Binding", payload=name.value)


@dataclass(frozen=True)
class _TokenView:
    kind: str
    value: str
    span: Span


def _TokenStart(span):
    return _TokenView("SYNTHETIC", "", span)


def _TokenEnd(span):
    return _TokenView("SYNTHETIC", "", span)


def parse(source: Any, max_source_bytes=1_048_576,
          max_tokens=100_000, max_depth=DEFAULT_MAX_DEPTH,
          max_nodes=DEFAULT_MAX_NODES):
    tokens = tokenize(source, max_source_bytes=max_source_bytes,
                      max_tokens=max_tokens)
    raw = source if isinstance(source, bytes) else source.encode("utf-8", "strict")
    ast = Parser(tokens, max_depth=max_depth,
                 max_nodes=max_nodes).parse()
    return ParseSuccess(ast, hashlib.sha256(raw).hexdigest())
