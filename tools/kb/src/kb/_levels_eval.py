"""Arithmetic expression evaluation and hardware-record verification for `kb.levels`."""

from __future__ import annotations

import re
import tomllib
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import match

if TYPE_CHECKING:
    from collections.abc import Mapping

HARDWARE = Path("patches/hardware-results.toml")
NUMBER = re.compile(r"\d+(?:\.\d*)?|\.\d+")
OPERATORS = frozenset("+-*/^()")


def _tokenize_expr(text: str) -> list[str | None]:
    tokens: list[str | None] = []
    position = 0
    while position < len(text):
        number = NUMBER.match(text, position)
        if number:
            tokens.append(number.group())
            position = number.end()
            continue
        char = text[position]
        if not char.isspace():
            if char not in OPERATORS:
                raise ValueError(f"character {char!r}")
            tokens.append(char)
        position += 1
    tokens.append(None)
    return tokens


class _ExprParser:
    def __init__(self, tokens: list[str | None]) -> None:
        self.tokens = tokens
        self.at = 0

    def peek(self) -> str | None:
        return self.tokens[self.at]

    def take(self) -> str | None:
        tok = self.tokens[self.at]
        self.at += 1
        return tok

    def parse_sum(self) -> Fraction:
        value = self.parse_product()
        while self.peek() in ("+", "-"):
            value = (
                value + self.parse_product() if self.take() == "+" else value - self.parse_product()
            )
        return value

    def parse_product(self) -> Fraction:
        value = self.parse_sign()
        while self.peek() in ("*", "/"):
            if self.take() == "*":
                value *= self.parse_sign()
            else:
                divisor = self.parse_sign()
                if divisor == 0:
                    raise ValueError("division by zero")
                value /= divisor
        return value

    def parse_sign(self) -> Fraction:
        if self.peek() in ("+", "-"):
            return -self.parse_sign() if self.take() == "-" else self.parse_sign()
        return self.parse_power()

    def parse_power(self) -> Fraction:
        base = self.parse_atom()
        if self.peek() != "^":
            return base
        self.take()
        exponent = self.parse_sign()
        if exponent.denominator != 1:
            raise ValueError("an exponent that is no integer")
        return base ** int(exponent)

    def parse_atom(self) -> Fraction:
        tok = self.take()
        if tok == "(":
            value = self.parse_sum()
            if self.take() != ")":
                raise ValueError("an unclosed parenthesis")
            return value
        if tok is not None and tok not in OPERATORS:
            return Fraction(tok)
        raise ValueError("a missing operand" if tok is None else f"unexpected {tok!r}")


def evaluate(text: object) -> Fraction:
    """The exact value of an expression of numbers, `+`, `-`, `*`, `/`, `^`
    with an integer exponent, and parentheses."""
    parser = _ExprParser(_tokenize_expr(str(text)))
    value = parser.parse_sum()
    if parser.peek() is not None:
        raise ValueError(f"unexpected {parser.peek()!r}")
    return value


def equation(value: object) -> str | None:
    """None when the left side of `<expression>=<number>` rounds to the
    number at the decimal places that the number states, else why not."""
    left, sep, right = str(value).rpartition("=")
    right = right.strip()
    if not sep or not re.fullmatch(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)", right):
        return "is no equation <expression>=<number>"
    try:
        found = evaluate(left)
    except ValueError as error:
        return f"does not evaluate: {error}"
    places = len(right.partition(".")[2])
    if abs(found - Fraction(right)) * 2 * 10**places > 1:
        return f"does not hold: the left side is {float(found):.12g}"
    return None


def hardware(root: Path) -> dict[str, Any]:
    with (root / HARDWARE).open("rb") as source:
        return tomllib.load(source)


def record(records: Mapping[str, Any], key: object) -> dict[str, Any] | None:
    """The record of `patches/hardware-results.toml` at a dotted key, or None."""
    node: object = records
    for part in str(key or "").split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, dict) else None


def item_failure(item: Mapping[str, Any], records: Mapping[str, Any]) -> str | None:
    """None when a `hardware` item names a passing record of `records` and an
    `arithmetic` item holds, else why not; other kinds hold here."""
    try:
        if match.archived(item):
            return None
    except ValueError as error:
        return str(error)
    kind = item.get("kind")
    if kind == "hardware":
        found = record(records, item.get("key"))
        if found is None:
            return f"hardware evidence names {item.get('key')}, which is no record of {HARDWARE}"
        if found.get("hardware_status") != "pass":
            return (
                f"hardware evidence names {item.get('key')}, whose hardware_status is "
                f"{found.get('hardware_status')!r}, not 'pass'"
            )
    elif kind == "arithmetic":
        failure = equation(item.get("value"))
        if failure is not None:
            return f"arithmetic evidence {item.get('value')} {failure}"
    return None
