"""Syntax of chain arithmetic, configured by ``[chains.arithmetic]``.

This parser checks notation, not the truth of an equation or its stock-code
binding. Conditions belong to typed meaning links, outside the expression.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

_ALLOWED_UNARY = frozenset({"+", "-", "~"})
_ALLOWED_BINARY = frozenset({"+", "-", "*", "/", "%", "&", "|", "^", "<<", ">>"})


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    at: int


def _validate_groups(groups: tuple[object, ...]) -> None:
    if any(
        not isinstance(group, list)
        or not group
        or any(not isinstance(item, str) or not item for item in group)
        for group in groups
    ):
        raise ValueError("invalid token, operator, or function declaration")


def _validate_functions(functions: object) -> dict[str, int]:
    if (
        not isinstance(functions, dict)
        or not functions
        or any(
            not isinstance(name, str)
            or not isinstance(arity, int)
            or isinstance(arity, bool)
            or arity < 1
            for name, arity in functions.items()
        )
    ):
        raise ValueError("invalid token, operator, or function declaration")
    return dict(functions)


@dataclass(frozen=True)
class _ParsedGrammar:
    patterns: dict[str, re.Pattern[str]]
    variables: frozenset[str]
    readers: frozenset[str]
    unary: frozenset[str]
    binary: dict[str, int]
    functions: dict[str, int]
    symbols: list[str]


def _parse_grammar_config(config: Mapping[str, object]) -> _ParsedGrammar:
    chains = config["chains"]
    if not isinstance(chains, dict):
        raise TypeError("chains must be a table")
    row = chains["arithmetic"]
    if not isinstance(row, dict):
        raise TypeError("arithmetic must be a table")
    patterns: dict[str, re.Pattern[str]] = {
        key: re.compile(row[key]) for key in ("address", "number", "name")
    }
    binary_rows = row["binary"]
    if not isinstance(binary_rows, list) or not binary_rows:
        raise ValueError("invalid token, operator, or function declaration")
    _validate_groups((row["variables"], row["readers"], row["unary"], *binary_rows))
    functions = _validate_functions(row["functions"])
    if any(pattern.fullmatch("") is not None for pattern in patterns.values()):
        raise ValueError("invalid token, operator, or function declaration")
    variables: frozenset[str] = frozenset(row["variables"])
    readers: frozenset[str] = frozenset(row["readers"])
    unary: frozenset[str] = frozenset(row["unary"])
    operators = [item for group in binary_rows for item in group]
    if len(operators) != len(set(operators)):
        raise ValueError("a binary operator has two precedences")
    binary: dict[str, int] = {
        operator: rank for rank, group in enumerate(binary_rows, 1) for operator in group
    }
    if not unary <= _ALLOWED_UNARY or not binary.keys() <= _ALLOWED_BINARY:
        raise ValueError("an operator is not arithmetic punctuation")
    if any(not patterns["name"].fullmatch(item) for item in variables | readers | functions.keys()):
        raise ValueError("an operand or function is not a name")
    symbols = sorted(set(binary) | unary | set("=;(),[]"), key=lambda item: (-len(item), item))
    return _ParsedGrammar(patterns, variables, readers, unary, binary, functions, symbols)


class Grammar:
    def __init__(self, config: Mapping[str, object]) -> None:
        label = "[chains.arithmetic] of tools/kb/config.toml"
        try:
            parsed = _parse_grammar_config(config)
        except (KeyError, TypeError, ValueError, re.error) as error:
            raise KbError(f"{label}: {error}", code=2) from None
        self.patterns = parsed.patterns
        self.variables = parsed.variables
        self.readers = parsed.readers
        self.unary = parsed.unary
        self.binary = parsed.binary
        self.functions = parsed.functions
        self.symbols = parsed.symbols

    def tokens(self, text: str) -> Iterator[Token]:
        at = 0
        while at < len(text):
            if text[at].isspace():
                at += 1
                continue
            for kind, pattern in self.patterns.items():
                match = pattern.match(text, at)
                if match and (
                    match.end() == len(text) or not re.match(r"[A-Za-z0-9_.]", text[match.end()])
                ):
                    yield Token(kind, match.group(), at)
                    at = match.end()
                    break
            else:
                symbol = next((item for item in self.symbols if text.startswith(item, at)), None)
                if symbol is None:
                    raise ValueError(f"character {text[at]!r} at {at + 1}")
                yield Token("symbol", symbol, at)
                at += len(symbol)
        yield Token("end", "", len(text))

    def validate(self, text: object) -> str | None:
        """None for assignments of arithmetic expressions, else their error."""
        if not isinstance(text, str) or not text.strip():
            return "a note requires at least one arithmetic equation"
        try:
            Parser(self, list(self.tokens(text))).parse()
        except (ValueError, RecursionError) as error:
            return str(error) or "expression nesting exceeds the parser limit"
        return None


class Parser:
    def __init__(self, grammar: Grammar, tokens: list[Token]) -> None:
        self.grammar = grammar
        self.tokens = tokens
        self.at = 0
        self.variables = set(grammar.variables)

    @property
    def token(self) -> Token:
        return self.tokens[self.at]

    def take(self, expected: str | None = None) -> Token:
        token = self.token
        if expected is not None and token.text != expected:
            self.fail(f"expected {expected!r}")
        self.at += 1
        return token

    def fail(self, message: str) -> None:
        found = self.token.text or "end of note"
        raise ValueError(f"{message} at {self.token.at + 1}, found {found!r}")

    def parse(self) -> None:
        while True:
            target = self.take()
            if target.kind not in ("address", "name"):
                self.fail("an equation needs an address or variable on the left")
            if target.text in self.grammar.functions or target.text in self.grammar.readers:
                self.fail("an equation cannot assign a function or memory reader")
            self.take("=")
            self.expression()
            while self.token.text == "=":
                self.take("=")
                self.expression()
            if target.kind == "name":
                self.variables.add(target.text)
            if self.token.kind == "end":
                return
            self.take(";")
            if self.token.kind == "end":
                self.fail("an equation must follow the separator")

    def expression(self, minimum: int = 1) -> None:
        if self.token.text in self.grammar.unary:
            self.take()
            self.expression(max(self.grammar.binary.values()) + 1)
        else:
            self.atom()
        while self.grammar.binary.get(self.token.text, 0) >= minimum:
            precedence = self.grammar.binary[self.take().text]
            self.expression(precedence + 1)

    def _call_args(self, name: str) -> None:
        if name not in self.grammar.functions:
            self.fail(f"unknown arithmetic function {name!r}")
        self.take("(")
        count = 0
        if self.token.text != ")":
            self.expression()
            count = 1
            while self.token.text == ",":
                self.take(",")
                self.expression()
                count += 1
        self.take(")")
        expected = self.grammar.functions[name]
        if count != expected:
            self.fail(f"{name} requires {expected} operands, received {count}")

    def _name_atom(self, name: str) -> bool:
        self.take()
        if self.token.text == "(":
            self._call_args(name)
            return False
        if name in self.grammar.readers:
            self.take("[")
            self.expression()
            self.take("]")
            return False
        if name not in self.variables:
            self.fail(f"unbound arithmetic variable {name!r}")
        return True

    def atom(self) -> None:
        token = self.token
        indexable = token.kind == "address"
        if token.text == "(":
            self.take("(")
            self.expression()
            self.take(")")
        elif token.kind in ("address", "number"):
            self.take()
        elif token.kind == "name":
            indexable = self._name_atom(token.text)
        else:
            self.fail("expected an arithmetic operand")
        while self.token.text == "[":
            if not indexable:
                self.fail("only an address or variable admits indexing")
            self.take("[")
            self.expression()
            self.take("]")
