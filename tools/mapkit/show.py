# Print a map or axis in physical units using graph metadata (address, shape,
# element, axes, and scaling) plus image values. This is an analysis tool rather
# than a generator and writes nothing to Git.
#
# One address can be both a map and an axis. JK08A has 18 such addresses, with
# seven pairs read in both directions (defs/analysis/calibration/JK08A.notes.md, "Reverse lookup").
# The use site defines the role, not the array, so every graph role is printed.
#
# Scaled values appear beside rather than instead of raw values. Half of the map
# multipliers have candidate confidence, and replacing bytes with them would
# present an inference as a measurement.
#
# Usage: uv run python tools/mapkit/show.py [<rom>] <addr>...
from __future__ import annotations

import ast
import operator
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import reader

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mapkit import rom as romkit

_BIN_OPS: dict[type[ast.operator], Callable[[int | float, int | float], int | float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS: dict[type[ast.unaryop], Callable[[int | float], int | float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _eval_scale_node(node: ast.AST, x: float) -> float:
    if isinstance(node, ast.Expression):
        return _eval_scale_node(node.body, x)
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    ):
        return node.value
    if isinstance(node, ast.Name) and node.id == "x":
        return x
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_scale_node(node.operand, x))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        return _BIN_OPS[type(node.op)](
            _eval_scale_node(node.left, x),
            _eval_scale_node(node.right, x),
        )
    raise ValueError(f"unsupported scaling expression node: {type(node).__name__}")


def hexa(a: str) -> str:
    return "0x" + a.upper().lstrip("0").rjust(5, "0")


def phys(v: float, expr: str | None) -> float | None:
    """Apply graph scaling; the loader validates the expression vocabulary."""
    if expr is None or not expr or expr.strip() == "x":
        return None
    tree = ast.parse(expr, mode="eval")
    return _eval_scale_node(tree, v)


def num(v: float) -> str:
    return f"{v:.4g}" if isinstance(v, float) else str(v)


def cell(raw: float, expr: str | None) -> str:
    v = phys(raw, expr)
    return num(raw) if v is None else num(v)


def labels(ax: tuple[Sequence[float], str | None] | None, n: int) -> list[str]:
    """Return axis-point labels, or ordinal numbers when no axis exists."""
    if ax is None:
        return [str(i) for i in range(n)]
    vals, expr = ax
    return [cell(v, expr) for v in vals]


def scale_note(units: str | None, expr: str | None, conf: str | None) -> str:
    if expr is None or not expr or expr.strip() == "x":
        return "no scaling; raw values"
    suffix = f" [{conf}]" if conf is not None and conf else ""
    return f"scaling {expr} -> {units}" + suffix


def show_axis(x: Mapping[str, Any], img: romkit.Image, head: str = "axis") -> list[int]:
    vals = img.values(x["addr"], x["len"], x["storagetype"])
    print(
        f"  {head} {hexa(x['addr'])}: {x['len']} points {x['storagetype']}"
        f", {x['kind'] or 'semantics unresolved'} [{x['confidence']}]"
        f", {scale_note(x['units'], x['scale_expr'], x['scale_conf'])}"
    )
    print("    raw:", " ".join(num(v) for v in vals))
    scaled = [phys(v, x["scale_expr"]) for v in vals]
    if scaled and scaled[0] is not None:
        print(f"    {x['units']}:", " ".join(num(v) for v in scaled if v is not None))
    if x["note"]:
        print(f"    {x['note']}")
    return vals


def grid(
    cells: Sequence[Sequence[float]],
    expr: str | None,
    head: Sequence[str],
    lbl: Sequence[str],
) -> None:
    """Print a labeled grid. In 2D, rows use r5 and columns use r6."""
    body = [[cell(v, expr) for v in r] for r in cells]
    w = max(len(s) for s in [*head, *(c for r in body for c in r)])
    pad = max((len(s) for s in lbl), default=0)
    print("  " + " " * pad + " | " + " ".join(s.rjust(w) for s in head))
    print("  " + "-" * (pad + 1) + "+" + "-" * (len(head) * (w + 1) + 1))
    for i, r in enumerate(body):
        print(f"  {(lbl[i] if lbl else '').rjust(pad)} | " + " ".join(c.rjust(w) for c in r))


def show_map(
    m: Mapping[str, Any],
    axes: Mapping[str, Mapping[str, Any]],
    img: romkit.Image,
) -> None:
    shape = f"{m['width']}x{m['height']}" if m["dims"] == 2 else f"1D-{m['width']}"
    # A one-dimensional map has no height property; Memgraph omits nulls.
    cells = img.table(m["addr"], m["width"], m.get("height"), m["storagetype"])
    flat = [v for row in cells for v in row]
    print(f"{hexa(m['addr'])}  {m['semantics'] or '(semantics unresolved)'}  [{m['confidence']}]")
    print(
        f"  {shape} {m['storagetype']}, {m['family']}, values {min(flat)}..{max(flat)}"
        f"; {scale_note(m['units'], m['scale_expr'], m['scale_conf'])}"
    )
    if m["note"]:
        print(f"  {m['note']}")
    rows_ax: tuple[Sequence[float], str | None] | None = None
    cols_ax: tuple[Sequence[float], str | None] | None = None
    for edge, key in (("AXIS_X", "axis_x"), ("AXIS_Y", "axis_y")):
        for a in m[key]:
            x = axes[a]
            head = (
                (
                    "r5 axis (rows, definition Y Axis)"
                    if edge == "AXIS_X"
                    else "r6 axis (columns, definition X Axis)"
                )
                if m["dims"] == 2
                else "axis"
            )
            vals = show_axis(x, img, head)
            raw_expr = x["scale_expr"]
            scale_expr = str(raw_expr) if raw_expr is not None else None
            if edge == "AXIS_X" and rows_ax is None:
                rows_ax = (vals, scale_expr)
            elif edge == "AXIS_Y" and cols_ax is None:
                cols_ax = (vals, scale_expr)
    if len(m["axis_x"]) > 1 or len(m["axis_y"]) > 1:
        print(
            "  WARNING: an edge has multiple axes selected by branching (Stage 6);"
            " the grid uses the first"
        )
    if m["dims"] == 1 and not m["axis_x"] and m["steps"]:
        step = float(m["steps"][0])
        print(f"  implicit axis: points 0..{m['width'] - 1} with step {m['steps'][0]}")
        cols_ax = ([i * step for i in range(int(m["width"]))], "x")
    # A one-dimensional map has one row and its axis labels columns. In 2D, r5
    # labels rows and r6 labels columns, as defined by finisher geometry in rom.py.
    if m["dims"] == 1:
        grid(cells, m["scale_expr"], labels(cols_ax or rows_ax, m["width"]), [])
    else:
        grid(cells, m["scale_expr"], labels(cols_ax, m["height"]), labels(rows_ax, m["width"]))


def _query_map(s: reader.ReadTransaction, rom: str, addr: str) -> dict[str, Any] | None:
    row = s.run(
        """
        MATCH (m:Map {rom:$rom, addr:$a})
        OPTIONAL MATCH (m)-[:AXIS_X]->(x:Axis) OPTIONAL MATCH (m)-[:AXIS_Y]->(y:Axis)
        OPTIONAL MATCH (m)-[:VIA]->(w:Interp)
        RETURN m AS m, collect(DISTINCT x.addr) AS axis_x,
               collect(DISTINCT y.addr) AS axis_y,
               [s IN collect(DISTINCT w.step) WHERE s IS NOT NULL] AS steps
        """,
        rom=rom,
        a=addr,
    ).single()
    return dict(row) if row is not None else None


def _query_axis(s: reader.ReadTransaction, rom: str, addr: str) -> dict[str, Any] | None:
    row = s.run("MATCH (x:Axis {rom:$rom, addr:$a}) RETURN x", rom=rom, a=addr).single()
    return dict(row) if row is not None else None


def fetch(
    s: reader.ReadTransaction,
    rom: str,
    addr: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
    row = s.run(
        "OPTIONAL MATCH (:Rom {id:$rom})-[:CODE_FROM]->(c:Rom) "
        "RETURN coalesce(c.id, $rom) AS code_rom",
        rom=rom,
    ).single()
    code_rom = str(row["code_rom"]) if row is not None else rom
    map_rom = rom
    m = _query_map(s, rom, addr)
    if m is None and code_rom != rom:
        m = _query_map(s, code_rom, addr)
        if m is not None:
            map_rom = code_rom
    x = _query_axis(s, rom, addr)
    if x is None and code_rom != rom:
        x = _query_axis(s, code_rom, addr)
    return m, x, map_rom


def _show_address(s: reader.ReadTransaction, rom: str, raw_addr: str, img: romkit.Image) -> None:
    addr = f"{int(raw_addr, 16):08x}"
    m, x, map_rom = fetch(s, rom, addr)
    if m is None and x is None:
        print(f"{hexa(addr)}: address not found in the {rom} graph")
        return
    if m is not None:
        d = dict(m["m"], axis_x=m["axis_x"], axis_y=m["axis_y"], steps=m["steps"])
        axes: dict[str, dict[str, Any]] = {}
        for a2 in d["axis_x"] + d["axis_y"]:
            ax_row = _query_axis(s, map_rom, a2)
            if ax_row is not None:
                axes[a2] = dict(ax_row["x"])
        show_map(d, axes, img)
    if x is not None:
        # The same address can be another map's axis; use sites define roles.
        if m is not None:
            print("  also an axis for other maps:")
        show_axis(dict(x["x"]), img)
    print()


def main() -> None:
    args = sys.argv[1:]
    try:
        known = {r["rom"] for r in romkit.registry() if r["rom"]}
    except ValueError as e:
        sys.exit(str(e))
    # The registry, not syntax, distinguishes a ROM label from an address:
    # 0xB33A and JK08A both look hexadecimal, so shape-based parsing is ambiguous.
    rom = args.pop(0) if args and args[0] in known else "JK08A"
    if not args:
        sys.exit(
            f"address required: show.py [<rom>] <addr>...; ROM labels: {', '.join(sorted(known))}"
        )
    try:
        img = romkit.load(rom)
    except ValueError as e:
        sys.exit(str(e))
    with reader.session() as s:
        for a in args:
            _show_address(s, rom, a, img)


if __name__ == "__main__":
    main()
