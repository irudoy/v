"""Cross-table overlap, axis-mirror symmetry, and scaling invariants for JSON ROM definitions."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from tools.mapkit import editor_ranges

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


class RomEntryInvariantError(ValueError):
    """Raised when an assembled JSON ROM entry violates overlap, mirror, or scaling safety."""


def span_overlaps(spans: Sequence[tuple[int, int, str]], start: int, end: int) -> str | None:
    """Return the first occupied span overlapping ``[start, end)``, or ``None``."""
    for other_start, other_end, other_name in spans:
        if max(start, other_start) < min(end, other_end):
            return f"{other_name} (0x{other_start:05X}..0x{other_end:05X})"
    return None


def _switch_spans(table: Mapping[str, Any]) -> list[tuple[int, int, str]]:
    name = str(table["name"])
    states = table.get("states") or ()
    spans: list[tuple[int, int, str]] = []
    seen: set[tuple[int, int]] = set()
    if states and any(state.get("segments") for state in states):
        for state in states:
            for seg in state.get("segments") or ():
                addr = int(seg["address"])
                size = len(bytes.fromhex(seg["data_hex"]))
                if (addr, size) not in seen:
                    seen.add((addr, size))
                    spans.append((addr, addr + size, name))
        return spans
    address = table.get("address")
    if address is not None and states:
        size = max(len(bytes.fromhex(state["data_hex"])) for state in states)
        spans.append((int(address), int(address) + size, name))
        spans.extend(
            (int(mirror_addr), int(mirror_addr) + size, f"{name} [mirror]")
            for mirror_addr in (table.get("mirrors") or ())
        )
    return spans


def collect_table_spans(tables: Sequence[Mapping[str, Any]]) -> list[tuple[int, int, str]]:
    """Return all occupied ``(start, end, name)`` spans (tables, mirrors, switches, ROM axes)."""
    spans: list[tuple[int, int, str]] = []
    for table in tables:
        if table.get("type") == "Switch":
            spans.extend(_switch_spans(table))
        else:
            address = table.get("address")
            if address is not None:
                size = (
                    editor_ranges.STORAGE_BYTES[str(table["storage_type"])]
                    * int(table.get("size_x", 1))
                    * int(table.get("size_y", 1))
                )
                name = str(table["name"])
                spans.append((int(address), int(address) + size, name))
                spans.extend(
                    (int(mirror_addr), int(mirror_addr) + size, f"{name} [mirror]")
                    for mirror_addr in (table.get("mirrors") or ())
                )
        for axis_key in ("x_axis", "y_axis"):
            ax = table.get(axis_key)
            if ax and ax.get("kind") == "rom" and ax.get("address") is not None:
                ax_size = editor_ranges.STORAGE_BYTES[str(ax["storage_type"])] * int(ax["length"])
                ax_name = f"{table['name']} {axis_key} ({ax['name']})"
                ax_addr = int(ax["address"])
                spans.append((ax_addr, ax_addr + ax_size, ax_name))
                spans.extend(
                    (int(m_addr), int(m_addr) + ax_size, f"{ax_name} [mirror]")
                    for m_addr in (ax.get("mirrors") or ())
                )
    return spans


def _eval_linear_lsb(expression: str) -> float | None:
    try:
        v0 = editor_ranges._eval_scale_expression(expression, 0.0)  # noqa: SLF001
        v1 = editor_ranges._eval_scale_expression(expression, 1.0)  # noqa: SLF001
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return abs(float(v1) - float(v0))


def _verify_scaling_entry(
    rom_name: str,
    label: str,
    scaling: Mapping[str, Any],
    *,
    storage_type: str,
    bit_mask: int | None = None,
) -> None:
    if bit_mask == 0x80:
        return
    lsb = _eval_linear_lsb(str(scaling.get("expression") or "x"))
    if lsb is None or lsb <= 0.0:
        return
    fmt = str(scaling.get("format") or "0")
    decs = len(fmt.split(".", 1)[1]) if "." in fmt else 0
    if lsb < 0.05 and decs == 0:
        raise RomEntryInvariantError(
            f"{rom_name}: {label} uses integer format {fmt!r} for fractional LSB {lsb:.6g}"
        )
    fine = scaling.get("fine")
    if fine is not None:
        raw_max = 255 if "8" in storage_type else 65535
        eng_span = lsb * raw_max
        fine_f = float(fine)
        if (
            lsb < 0.5
            and fine_f >= 1.0
            and fine_f >= 10.0 * lsb
            and (fine_f > 0.05 * eng_span or (lsb < 0.004 and eng_span <= 200.0))
        ):
            raise RomEntryInvariantError(
                f"{rom_name}: {label} fine step {fine_f:g} saturates fractional LSB "
                f"{lsb:.6g} (span={eng_span:.4g})"
            )


def _record_table_body_invariants(
    rom_name: str,
    table: Mapping[str, Any],
    body_spans: list[tuple[int, int, str]],
) -> None:
    tname = str(table["name"])
    if table.get("type") == "Switch":
        body_spans.extend(_switch_spans(table))
        return
    addr = table.get("address")
    if addr is not None:
        size = (
            editor_ranges.STORAGE_BYTES[str(table["storage_type"])]
            * int(table.get("size_x", 1))
            * int(table.get("size_y", 1))
        )
        body_spans.append((int(addr), int(addr) + size, tname))
        body_spans.extend(
            (int(m_addr), int(m_addr) + size, f"{tname} [mirror]")
            for m_addr in (table.get("mirrors") or ())
        )
    scaling = table.get("scaling")
    if isinstance(scaling, dict):
        _verify_scaling_entry(
            rom_name,
            tname,
            scaling,
            storage_type=str(table["storage_type"]),
            bit_mask=table.get("bit_mask"),
        )


def _record_table_axis_invariants(
    rom_name: str,
    table: Mapping[str, Any],
    axis_spans: list[tuple[int, int, str]],
    axis_equiv: dict[int, tuple[frozenset[int], str]],
) -> None:
    tname = str(table["name"])
    for axis_key in ("x_axis", "y_axis"):
        ax = table.get(axis_key)
        if not (ax and ax.get("kind") == "rom" and ax.get("address") is not None):
            continue
        ax_addr = int(ax["address"])
        ax_size = editor_ranges.STORAGE_BYTES[str(ax["storage_type"])] * int(ax["length"])
        ax_label = f"{tname} {axis_key} ({ax['name']})"
        ax_mirrors = [int(m) for m in (ax.get("mirrors") or ())]
        axis_spans.append((ax_addr, ax_addr + ax_size, ax_label))
        axis_spans.extend(
            (m_addr, m_addr + ax_size, f"{ax_label} [mirror]") for m_addr in ax_mirrors
        )
        equiv = frozenset((ax_addr, *ax_mirrors))
        for member in equiv:
            prev = axis_equiv.get(member)
            if prev is None:
                axis_equiv[member] = (equiv, ax_label)
            elif prev[0] != equiv:
                raise RomEntryInvariantError(
                    f"{rom_name}: asymmetric axis mirror class at 0x{member:05X}: "
                    f"{prev[1]} has {[hex(x) for x in sorted(prev[0])]} vs "
                    f"{ax_label} has {[hex(x) for x in sorted(equiv)]}"
                )
        ax_scaling = ax.get("scaling")
        if isinstance(ax_scaling, dict):
            _verify_scaling_entry(
                rom_name,
                ax_label,
                ax_scaling,
                storage_type=str(ax["storage_type"]),
            )


def verify_rom_entry_invariants(
    rom_name: str,
    tables: Sequence[Mapping[str, Any]],
    *,
    stock_table_ids: frozenset[str] = frozenset(),
) -> None:
    """Enforce stock-calibration overlap, axis-mirror symmetry, and scaling invariants."""
    body_spans: list[tuple[int, int, str]] = []
    stock_body_spans: list[tuple[int, int, str]] = []
    axis_spans: list[tuple[int, int, str]] = []
    stock_axis_spans: list[tuple[int, int, str]] = []
    axis_equiv: dict[int, tuple[frozenset[int], str]] = {}

    for table in tables:
        is_stock = str(table.get("id") or "") in stock_table_ids
        target_body = stock_body_spans if is_stock else body_spans
        target_axis = stock_axis_spans if is_stock else axis_spans
        _record_table_body_invariants(rom_name, table, target_body)
        _record_table_axis_invariants(rom_name, table, target_axis, axis_equiv)

    all_axes = [*axis_spans, *stock_axis_spans]
    for b_start, b_end, b_name in stock_body_spans:
        hit = span_overlaps(all_axes, b_start, b_end)
        if hit is not None:
            raise RomEntryInvariantError(
                f"{rom_name}: stock calibration {b_name} (0x{b_start:05X}..0x{b_end:05X}) "
                f"overlaps ROM axis {hit}"
            )
    all_bodies = [*body_spans, *stock_body_spans]
    for a_start, a_end, a_name in stock_axis_spans:
        hit = span_overlaps(all_bodies, a_start, a_end)
        if hit is not None:
            raise RomEntryInvariantError(
                f"{rom_name}: stock calibration axis {a_name} (0x{a_start:05X}..0x{a_end:05X}) "
                f"overlaps table/switch {hit}"
            )
