"""Semantic search normalization, evidence sorting, and affine conflict detection."""

from __future__ import annotations

import argparse
import ast
import re
from decimal import Decimal, InvalidOperation
from itertools import product
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

SEARCH_STOP_WORDS = {
    "a",
    "an",
    "and",
    "for",
    "of",
    "the",
    "to",
}

SEMANTIC_SEARCH_ALIASES = {
    "accelerator": ("accel",),
    "accelerator pedal": ("accel",),
    "accelerator pedal position": ("accel",),
    "cam timing": ("int/v", "ex vtc", "exh/v", "exh v/t", "ext v/t"),
    "camshaft position sensor": ("cmp sen",),
    "coolant": ("coolan",),
    "coolant temperature": ("coolan",),
    "crankshaft position sensor": ("ckp sen",),
    "engine coolant temperature": ("coolan",),
    "exhaust valve timing": (
        "ex vtc",
        "exh/v",
        "exh v/t",
        "ext v/t",
        "exhaust camshaft",
    ),
    "injection pulse": ("inj pulse",),
    "intake valve timing": ("int/v", "intake camshaft"),
    "mass air flow": ("maf", "mass airflow"),
    "throttle": ("thrtl",),
    "throttle position": ("thrtl", "tp sen"),
    "throttle position sensor": ("thrtl", "tp sen"),
    "valve lift": ("vvel",),
    "variable valve event lift": ("vvel",),
    "vehicle speed": ("veh speed",),
}

DTC_SEARCH_ALIASES = {
    **SEMANTIC_SEARCH_ALIASES,
    "camshaft position sensor": ("cmp sen",),
    "coolant": ("coolan", "ect sen"),
    "coolant temperature": ("coolan", "ect sen"),
    "crankshaft position sensor": ("ckp sen",),
    "engine coolant temperature": ("coolan", "ect sen"),
    "intake air temperature": ("iat sen",),
    "knock sensor": ("knock sen",),
    "mass air flow": ("maf sen",),
    "throttle position": ("thrtl", "tp sen"),
    "throttle position sensor": ("thrtl", "tp sen"),
}

APPLICABILITY_ORDER = {
    "exact_manual": 0,
    "homologous_community": 1,
    "homologous_profile": 2,
    "nissan_family_candidate": 3,
    "generic_legacy": 4,
}

UNIT_ALIASES = {
    "deg": "degc",
    "degc": "degc",
    "degca": "degca",
    "g/s": "g/s",
    "gm/s": "g/s",
    "kph": "km/h",
    "km/h": "km/h",
    "km/час": "km/h",
    "msec": "ms",
    "ms": "ms",
    "rpm": "rpm",
    "v": "v",
    "вольт": "v",
    "\u043e\u0431/\u043c\u0438\u043d": "rpm",
    "°": "degc",
    "°c": "degc",
    "°\u0441": "degc",
    "°ca": "degca",
}


def record_dicts(result: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [dict(record) for record in result]


def clean_optional_evidence(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for row in rows:
        for field in (
            "descriptors",
            "definitions",
            "details",
            "requests",
            "bindings",
        ):
            values = row.get(field)
            if isinstance(values, list):
                row[field] = [
                    value
                    for value in values
                    if isinstance(value, dict) and any(item is not None for item in value.values())
                ]
    return rows


def prepare_dtc_rows(
    rows: list[dict[str, Any]], *, include_detail_text: bool
) -> list[dict[str, Any]]:
    clean_optional_evidence(rows)
    if include_detail_text:
        return rows
    for row in rows:
        details = row.get("details", [])
        if isinstance(details, list):
            details.sort(
                key=lambda detail: (
                    (
                        not bool(detail.get("primary")),
                        str(detail.get("document_id") or ""),
                        int(detail.get("pdf_page") or 0),
                    )
                    if isinstance(detail, dict)
                    else (True, "", 0)
                )
            )
        for detail in row.get("details", []):
            if isinstance(detail, dict):
                detail.pop("text", None)
    return rows


def canonical_dtc_code(value: str) -> str | None:
    code = value.strip().upper()
    return code if re.fullmatch(r"[PBCU][0-9A-F]{4}", code) else None


def normalized_search_phrase(value: str) -> str:
    return " ".join(
        str(token)
        for token in re.findall(r"[a-z0-9]+", value.casefold())
        if len(str(token)) >= 2 and str(token) not in SEARCH_STOP_WORDS
    )


def semantic_search_tokens(value: str) -> list[str]:
    return list(dict.fromkeys(normalized_search_phrase(value).split()))


def semantic_search_phrases(value: str) -> list[str]:
    tokens = semantic_search_tokens(value)
    if len(tokens) <= 1:
        return tokens
    if len(tokens) > 5:
        return [" ".join(tokens)]
    return [
        "".join(
            token + (separators[index] if index < len(separators) else "")
            for index, token in enumerate(tokens)
        )
        for separators in product((" ", "-", "/"), repeat=len(tokens) - 1)
    ]


def semantic_search_aliases(value: str) -> list[str]:
    return list(SEMANTIC_SEARCH_ALIASES.get(normalized_search_phrase(value), ()))


def dtc_search_aliases(value: str) -> list[str]:
    return list(DTC_SEARCH_ALIASES.get(normalized_search_phrase(value), ()))


def evidence_sort_key(value: object) -> tuple[int, str, str, int]:
    if not isinstance(value, dict):
        return 99, "", "", 0
    return (
        APPLICABILITY_ORDER.get(str(value.get("applicability") or ""), 9),
        str(value.get("dataset_id") or ""),
        str(value.get("document_id") or ""),
        int(value.get("pdf_page") or 0),
    )


def sort_can_evidence(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    clean_optional_evidence(rows)
    for row in rows:
        for field in ("definitions", "bindings"):
            values = row.get(field)
            if isinstance(values, list):
                values.sort(key=evidence_sort_key)
    return rows


def canonical_can_identifier(value: str) -> str | None:
    compact = re.sub(r"[\s_]+", "", value.strip())
    match = re.fullmatch(r"(?:0[xX])?([0-9a-fA-F]{1,8})", compact)
    if not match:
        return None
    return f"0x{int(match.group(1), 16):X}"


def canonical_can_term(value: str) -> str:
    return canonical_can_identifier(value) or value


def filter_can_evidence(
    rows: list[dict[str, Any]],
    can_id: str | None,
) -> list[dict[str, Any]]:
    sort_can_evidence(rows)
    if can_id is None:
        return rows
    normalized = can_id.lower()
    result = []
    for row in rows:
        item = dict(row)
        for field in ("definitions", "bindings"):
            item[field] = [
                evidence
                for evidence in item.get(field, [])
                if isinstance(evidence, dict)
                and str(evidence.get("can_id") or "").lower() == normalized
            ]
        if item["definitions"] or item["bindings"]:
            result.append(item)
    return result


def canonical_monitor_identifier(value: str) -> str | None:
    compact = re.sub(r"(?i)0x", "", value.strip())
    compact = re.sub(r"[\s,_:-]+", "", compact)
    if not re.fullmatch(r"[0-9a-fA-F]+", compact):
        return None
    if not any(character.isdigit() for character in compact):
        return None
    return compact.lower()


def canonical_operation_kind(value: str) -> str:
    return re.sub(r"[\s-]+", "_", value.strip().lower())


def canonical_binding_identifier(value: str) -> str | None:
    code = canonical_dtc_code(value)
    if code is not None:
        return code.lower()
    address = value.strip().lower()
    address = address.removeprefix("0x")
    return address if re.fullmatch(r"[0-9a-f]{8}", address) else None


def nonnegative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be greater than or equal to zero")
    return parsed


def canonical_unit(value: object) -> str:
    text = re.sub(r"\s+", "", str(value or "").strip().lower())
    return UNIT_ALIASES.get(text, text)


def decimal_value(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _affine_binop(
    op: ast.operator,
    left: tuple[Decimal, Decimal],
    right: tuple[Decimal, Decimal],
) -> tuple[Decimal, Decimal]:
    left_factor, left_addend = left
    right_factor, right_addend = right
    if isinstance(op, ast.Add):
        return left_factor + right_factor, left_addend + right_addend
    if isinstance(op, ast.Sub):
        return left_factor - right_factor, left_addend - right_addend
    if isinstance(op, ast.Mult):
        if left_factor == 0:
            return right_factor * left_addend, right_addend * left_addend
        if right_factor == 0:
            return left_factor * right_addend, left_addend * right_addend
        raise ValueError("formula multiplies two variable expressions")
    if isinstance(op, ast.Div) and right_factor == 0 and right_addend != 0:
        return left_factor / right_addend, left_addend / right_addend
    raise ValueError("formula is not affine")


def affine_expression(node: ast.AST) -> tuple[Decimal, Decimal]:
    if isinstance(node, ast.Expression):
        return affine_expression(node.body)
    if isinstance(node, ast.Name) and node.id.lower() in {"a", "raw"}:
        return Decimal(1), Decimal(0)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return Decimal(0), Decimal(str(node.value))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        factor, addend = affine_expression(node.operand)
        return (-factor, -addend) if isinstance(node.op, ast.USub) else (factor, addend)
    if isinstance(node, ast.BinOp):
        return _affine_binop(node.op, affine_expression(node.left), affine_expression(node.right))
    raise TypeError("formula is not affine")


def formula_interpretation(formula: str) -> tuple[Decimal, Decimal, str] | None:
    primary = re.split(r",|\bor\b", formula, maxsplit=1, flags=re.IGNORECASE)[0]
    left, separator, right = primary.partition("=")
    expression = right.strip() if separator else left.strip()
    unit = canonical_unit(left) if separator else ""
    expression = re.sub(
        r"\(\s*A\s*\*\s*256\s*\+\s*B\s*\)",
        "raw",
        expression,
        flags=re.IGNORECASE,
    )
    expression = re.sub(
        r"\(\s*\(\s*A\s*<<\s*8\s*\)\s*\+\s*B\s*\)",
        "raw",
        expression,
        flags=re.IGNORECASE,
    )
    try:
        factor, addend = affine_expression(ast.parse(expression, mode="eval"))
    except (SyntaxError, TypeError, ValueError, ZeroDivisionError):
        return None
    return factor, addend, unit


def decimal_key(value: Decimal) -> str:
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def interpretation_key(
    definition: dict[str, Any],
) -> tuple[str, str, str] | None:
    factor = decimal_value(definition.get("factor"))
    addend = decimal_value(definition.get("addend"))
    formula = str(definition.get("formula") or "").strip()
    formula_result = formula_interpretation(formula) if formula else None
    unit = canonical_unit(definition.get("unit"))
    if factor is None and formula_result:
        factor, parsed_addend, formula_unit = formula_result
        addend = parsed_addend
        unit = unit or formula_unit
    if factor is not None:
        return decimal_key(factor), decimal_key(addend or Decimal(0)), unit
    return None


def conflicting_interpretations(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    if limit == 0:
        return []
    result = []
    for row in rows:
        definitions = [
            definition for definition in row.get("definitions", []) if isinstance(definition, dict)
        ]
        keyed = []
        for definition in definitions:
            key = interpretation_key(definition)
            if key is not None:
                keyed.append((str(definition.get("dataset_id") or ""), key))
        cross_source_conflict = any(
            left_source and right_source and left_source != right_source and left_key != right_key
            for left_index, (left_source, left_key) in enumerate(keyed)
            for right_source, right_key in keyed[left_index + 1 :]
        )
        if not cross_source_conflict:
            continue
        item = dict(row)
        item["interpretations"] = [
            {"factor": factor, "addend": addend, "unit": unit}
            for factor, addend, unit in sorted({key for _source, key in keyed})
        ]
        result.append(item)
        if len(result) >= limit:
            break
    return result
