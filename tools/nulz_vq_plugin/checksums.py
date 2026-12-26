"""Hitachi SH705x and Nissan XML ROM checksum providers built on ``nulz_studio_sdk``."""

from __future__ import annotations

import sys
from array import array
from functools import reduce
from hashlib import sha256
from operator import xor
from typing import TYPE_CHECKING, Protocol

from nulz_studio_sdk import (
    ChecksumDomainStatus,
    ChecksumError,
    ChecksumReport,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    class _RomIdLike(Protocol):
        xmlid: str
        checksum_module: str | None

    class _Sum16DomainLike(Protocol):
        key: str
        start: int
        end: int
        field: int
        exclusions: frozenset[int]

    class _Runtime32DomainLike(Protocol):
        key: str
        start: int
        end: int
        sum_field: int
        xor_field: int
        exclusions: frozenset[int]

    class _StockPrefixLike(Protocol):
        end: int
        sha256: str
        retained_sum16: str | None

    class _ChecksumLayoutLike(Protocol):
        key: str
        rom_size: int
        sum16_domains: Sequence[_Sum16DomainLike]
        runtime32_domains: Sequence[_Runtime32DomainLike]
        recalculation_order: Sequence[str]
        build_stock_prefix: _StockPrefixLike | None

    class _XmlChecksumEntryLike(Protocol):
        type: str | None
        start: int | None
        end: int | None
        sum_loc: int | None
        xor_loc: int | None
        skip_loc: int | None

    class _RomDefinitionLike(Protocol):
        rom_id: _RomIdLike
        checksum_layout: _ChecksumLayoutLike | None
        xml_checksums: Sequence[_XmlChecksumEntryLike]


def _read_u(data: bytes | bytearray, offset: int, width: int) -> int:
    if offset < 0 or offset + width > len(data):
        raise ChecksumError(
            f"checksum read [0x{offset:X}, 0x{offset + width:X}) out of bounds "
            f"for image of {len(data)} bytes"
        )
    return int.from_bytes(data[offset : offset + width], "big")


def _write_u(data: bytearray, offset: int, width: int, value: int) -> None:
    if offset < 0 or offset + width > len(data):
        raise ChecksumError(
            f"checksum write [0x{offset:X}, 0x{offset + width:X}) out of bounds "
            f"for image of {len(data)} bytes"
        )
    data[offset : offset + width] = value.to_bytes(width, "big")


def _words(
    data: bytes | bytearray,
    start: int,
    end: int,
    width: int,
    exclusions: frozenset[int],
) -> array[int] | None:
    if not (0 <= start <= end <= len(data)) or (end - start) % width:
        return None
    buf = array("H" if width == 2 else "I")
    if buf.itemsize != width:
        return None
    buf.frombytes(memoryview(data)[start:end])
    if sys.byteorder != "big":
        buf.byteswap()
    for offset in exclusions:
        if start <= offset < end and (offset - start) % width == 0:
            buf[(offset - start) // width] = 0
    return buf


def _calc_sum16(
    data: bytes | bytearray,
    start: int,
    end: int,
    exclusions: frozenset[int] = frozenset(),
) -> int:
    buf = _words(data, start, end, 2, exclusions)
    if buf is not None:
        return int(sum(buf)) & 0xFFFF
    total = 0
    for offset in range(start, end, 2):
        if offset not in exclusions:
            total = (total + _read_u(data, offset, 2)) & 0xFFFF
    return total


def _calc_runtime32(
    data: bytes | bytearray,
    start: int,
    end: int,
    exclusions: frozenset[int] = frozenset(),
) -> tuple[int, int]:
    buf = _words(data, start, end, 4, exclusions)
    if buf is not None:
        return int(reduce(xor, buf, 0)), int(sum(buf)) & 0xFFFFFFFF
    xor_val = 0
    sum_val = 0
    for offset in range(start, end, 4):
        if offset not in exclusions:
            val = _read_u(data, offset, 4)
            xor_val ^= val
            sum_val = (sum_val + val) & 0xFFFFFFFF
    return xor_val, sum_val


def _normalize_xml_end(start: int, end: int, width: int, img_len: int) -> int:
    """Resolve RomRaider XML inclusive/half-open ``end`` into an exclusive aligned end."""
    if start < 0 or end < start or start % width != 0:
        raise ChecksumError(f"invalid checksum range [{start:#x}, {end:#x}] for width {width}")
    if (end - start) > 0 and (end - start) % width == 0 and end <= img_len:
        return end
    if (end - start + 1) % width == 0 and (end + 1) <= img_len:
        return end + 1
    if width == 4 and (end - start + 2) % 4 == 0 and (end + 2) <= img_len:
        # Hitachi SH705x alt XML ranges record the last 16-bit halfword address (end_excl - 2).
        return end + 2
    raise ChecksumError(
        f"checksum range [{start:#x}, {end:#x}] is misaligned or out of bounds "
        f"for width {width} and image size {img_len}"
    )


_TopoDomainSpec = tuple[str, tuple[tuple[int, int], ...], int, int, frozenset[int], int]


def _check_domain_field_overlaps(layout_label: str, domains: list[_TopoDomainSpec]) -> None:
    occupied: list[tuple[int, int, str]] = []
    for key, fields, _start, _end_excl, _excl, _ww in domains:
        for f_addr, f_width in fields:
            f_end = f_addr + f_width
            for prev_start, prev_end, prev_key in occupied:
                if f_addr < prev_end and prev_start < f_end:
                    raise ChecksumError(
                        f"{layout_label}: overlapping checksum fields between "
                        f"{prev_key} ({prev_start:#x}..{prev_end:#x}) and "
                        f"{key} ({f_addr:#x}..{f_end:#x})"
                    )
            occupied.append((f_addr, f_end, key))


def _field_hits_coverage(
    field_span: tuple[int, int],
    coverage_span: tuple[int, int],
    excluded: frozenset[int],
    word_width: int,
) -> bool:
    f_addr, f_width = field_span
    start, end_excl = coverage_span
    f_end = f_addr + f_width
    if f_end <= start or f_addr >= end_excl:
        return False
    first_word = start + ((max(f_addr, start) - start) // word_width) * word_width
    last_byte = min(f_end, end_excl)
    pos = first_word
    while pos < last_byte:
        if pos not in excluded:
            return True
        pos += word_width
    return False


def _topo_sort_domains(
    layout_label: str,
    domains: list[_TopoDomainSpec],
    deps: list[set[int]],
    rev: list[set[int]],
) -> list[int]:
    n = len(domains)
    in_deg = [len(deps[i]) for i in range(n)]

    def _tie_key(idx: int) -> tuple[int, int, int]:
        return (domains[idx][3] - domains[idx][2], domains[idx][2], idx)

    ready = sorted([i for i in range(n) if in_deg[i] == 0], key=_tie_key)
    order: list[int] = []
    while ready:
        cur = ready.pop(0)
        order.append(cur)
        for nxt in rev[cur]:
            in_deg[nxt] -= 1
            if in_deg[nxt] == 0:
                ready.append(nxt)
        ready.sort(key=_tie_key)
    if len(order) != n:
        stuck = ", ".join(domains[i][0] for i in range(n) if in_deg[i] > 0)
        raise ChecksumError(f"{layout_label}: cyclic checksum domain dependency involving {stuck}")
    return order


def _order_and_validate_domains(
    layout_label: str,
    domains: list[_TopoDomainSpec],
) -> list[int]:
    """Validate non-overlapping storage fields and topologically order checksum domains."""
    _check_domain_field_overlaps(layout_label, domains)
    n = len(domains)
    if n <= 1:
        return list(range(n))

    deps: list[set[int]] = [set() for _ in range(n)]
    rev: list[set[int]] = [set() for _ in range(n)]
    for i in range(n):
        fields_i = domains[i][1]
        for j in range(n):
            if i == j:
                continue
            _kj, _fj, start_j, end_j, excl_j, ww_j = domains[j]
            if any(
                _field_hits_coverage(field_spec, (start_j, end_j), excl_j, ww_j)
                for field_spec in fields_i
            ):
                deps[j].add(i)
                rev[i].add(j)
    return _topo_sort_domains(layout_label, domains, deps, rev)


def _register_layout_field(
    layout_key: str,
    field_ranges: list[tuple[int, int, str]],
    start: int,
    width: int,
    label: str,
) -> None:
    end = start + width
    for other_start, other_end, other_label in field_ranges:
        if start < other_end and other_start < end:
            raise ChecksumError(
                f"{layout_key}: checksum fields {label!r} [{start:#x}, {end:#x}) and "
                f"{other_label!r} [{other_start:#x}, {other_end:#x}) overlap"
            )
    field_ranges.append((start, end, label))


def _validate_sum16_domains(
    layout: _ChecksumLayoutLike,
    seen_keys: set[str],
    field_ranges: list[tuple[int, int, str]],
) -> dict[str, _Sum16DomainLike]:
    sum16_by_key: dict[str, _Sum16DomainLike] = {}
    for domain in layout.sum16_domains:
        if domain.key in seen_keys:
            raise ChecksumError(f"{layout.key}: duplicate checksum domain key {domain.key!r}")
        seen_keys.add(domain.key)
        sum16_by_key[domain.key] = domain
        if (
            not (0 <= domain.start < domain.end <= layout.rom_size)
            or domain.start % 2 != 0
            or domain.end % 2 != 0
        ):
            raise ChecksumError(
                f"{layout.key}: sum16 domain {domain.key!r} has invalid range "
                f"[{domain.start:#x}, {domain.end:#x})"
            )
        if not (0 <= domain.field <= layout.rom_size - 2) or domain.field % 2 != 0:
            raise ChecksumError(
                f"{layout.key}: sum16 domain {domain.key!r} field {domain.field:#x} invalid"
            )
        for ex in domain.exclusions:
            if not (0 <= ex <= layout.rom_size - 2) or ex % 2 != 0:
                raise ChecksumError(
                    f"{layout.key}: sum16 domain {domain.key!r} has invalid exclusion {ex:#x}"
                )
        _register_layout_field(layout.key, field_ranges, domain.field, 2, domain.key)
    return sum16_by_key


def _validate_runtime32_domains(
    layout: _ChecksumLayoutLike,
    seen_keys: set[str],
    field_ranges: list[tuple[int, int, str]],
) -> None:
    for domain in layout.runtime32_domains:
        if domain.key in seen_keys:
            raise ChecksumError(f"{layout.key}: duplicate checksum domain key {domain.key!r}")
        seen_keys.add(domain.key)
        if (
            not (0 <= domain.start < domain.end <= layout.rom_size)
            or domain.start % 4 != 0
            or domain.end % 4 != 0
        ):
            raise ChecksumError(
                f"{layout.key}: runtime32 domain {domain.key!r} has invalid range "
                f"[{domain.start:#x}, {domain.end:#x})"
            )
        if (
            not (0 <= domain.sum_field <= layout.rom_size - 4)
            or domain.sum_field % 4 != 0
            or not (0 <= domain.xor_field <= layout.rom_size - 4)
            or domain.xor_field % 4 != 0
        ):
            raise ChecksumError(f"{layout.key}: runtime32 domain {domain.key!r} field invalid")
        for ex in domain.exclusions:
            if not (0 <= ex <= layout.rom_size - 4) or ex % 4 != 0:
                raise ChecksumError(
                    f"{layout.key}: runtime32 domain {domain.key!r} has invalid exclusion {ex:#x}"
                )
        _register_layout_field(layout.key, field_ranges, domain.sum_field, 4, f"{domain.key}_sum")
        _register_layout_field(layout.key, field_ranges, domain.xor_field, 4, f"{domain.key}_xor")


def _validate_stock_prefix(
    data: bytes | bytearray,
    layout: _ChecksumLayoutLike,
    sum16_by_key: dict[str, _Sum16DomainLike],
    field_ranges: list[tuple[int, int, str]],
) -> None:
    prefix = layout.build_stock_prefix
    if prefix is None:
        return
    if not (0 <= prefix.end <= layout.rom_size):
        raise ChecksumError(f"{layout.key}: stock prefix end {prefix.end:#x} out of bounds")
    for fstart, fend, label in field_ranges:
        if fstart < prefix.end < fend:
            raise ChecksumError(
                f"{layout.key}: stock prefix end {prefix.end:#x} splits "
                f"checksum field {label!r} [{fstart:#x}, {fend:#x})"
            )
    if prefix.retained_sum16 is not None and prefix.retained_sum16:
        retained = sum16_by_key.get(prefix.retained_sum16)
        if retained is None:
            raise ChecksumError(
                f"{layout.key}: retained_sum16 {prefix.retained_sum16!r} is not a sum16 domain"
            )
        if retained.field + 2 > prefix.end:
            raise ChecksumError(
                f"{layout.key}: retained_sum16 {prefix.retained_sum16!r} field "
                f"{retained.field:#x} lies outside stock prefix [0, {prefix.end:#x})"
            )
    digest = sha256(bytes(data[: prefix.end])).hexdigest()
    if digest != prefix.sha256:
        raise ChecksumError(f"{layout.key}: stock prefix below {prefix.end:#x} differs")


def _validate_layout_image(data: bytes | bytearray, layout: _ChecksumLayoutLike) -> None:
    if layout.rom_size <= 0:
        raise ChecksumError(f"layout {layout.key} has non-positive rom_size {layout.rom_size}")
    if len(data) != layout.rom_size:
        raise ChecksumError(
            f"image size {len(data)} does not match layout {layout.key} ({layout.rom_size})"
        )
    seen_keys: set[str] = set()
    field_ranges: list[tuple[int, int, str]] = []
    sum16_by_key = _validate_sum16_domains(layout, seen_keys, field_ranges)
    _validate_runtime32_domains(layout, seen_keys, field_ranges)
    order = layout.recalculation_order
    if len(order) != len(set(order)) or set(order) != seen_keys:
        raise ChecksumError(
            f"{layout.key}: recalculation_order {list(order)!r} must list every "
            f"checksum domain key exactly once ({sorted(seen_keys)!r})"
        )
    _validate_stock_prefix(data, layout, sum16_by_key, field_ranges)


_HITACHI_LOW_ROM_IMMUTABLE_END = 0x007000
_HITACHI_LOW_ROM_PROTECTED_END = 0x008200


def _is_unrewritable_vector_sum16(domain: _Sum16DomainLike) -> bool:
    """Return True for SH7059 ``vector_sum16`` (immutable field <0x7000, mutable tail >=0x7000)."""
    return (
        domain.key == "vector_sum16"
        and domain.field < _HITACHI_LOW_ROM_IMMUTABLE_END
        and domain.end > _HITACHI_LOW_ROM_IMMUTABLE_END
    )


class HitachiSh705xChecksumProvider:
    """Authoritative Hitachi SH7058/SH7059 sum16 + runtime32 checksum provider."""

    provider_id: str = "hitachi-sh705x"
    display_name: str = "Hitachi SH705x (sum16 + runtime32)"
    aliases: tuple[str, ...] = (
        "hitachi-sh705x",
        "hitachi-sh7058",
        "hitachi-sh7059",
        "sh705x",
    )

    def can_handle(self, definition: _RomDefinitionLike) -> bool:
        return getattr(definition, "checksum_layout", None) is not None

    def verify(self, image: bytes | bytearray, definition: _RomDefinitionLike) -> ChecksumReport:
        layout = getattr(definition, "checksum_layout", None)
        if layout is None:
            raise ChecksumError(f"{definition.rom_id.xmlid} has no Hitachi checksum layout")
        _validate_layout_image(image, layout)
        retained_key = (
            layout.build_stock_prefix.retained_sum16
            if layout.build_stock_prefix is not None
            else None
        )
        statuses: list[ChecksumDomainStatus] = []
        for domain in layout.sum16_domains:
            stored = _read_u(image, domain.field, 2)
            calculated = _calc_sum16(image, domain.start, domain.end, domain.exclusions)
            is_retained = (
                domain.key == retained_key
                if layout.build_stock_prefix is not None
                else _is_unrewritable_vector_sum16(domain)
            )
            statuses.append(
                ChecksumDomainStatus(
                    key=domain.key,
                    kind="sum16",
                    field=domain.field,
                    stored=stored,
                    calculated=calculated,
                    retained=is_retained,
                )
            )
        for domain in layout.runtime32_domains:
            stored_sum = _read_u(image, domain.sum_field, 4)
            stored_xor = _read_u(image, domain.xor_field, 4)
            calc_xor, calc_sum = _calc_runtime32(image, domain.start, domain.end, domain.exclusions)
            statuses.append(
                ChecksumDomainStatus(
                    key=f"{domain.key}_sum",
                    kind="runtime32_sum",
                    field=domain.sum_field,
                    stored=stored_sum,
                    calculated=calc_sum,
                )
            )
            statuses.append(
                ChecksumDomainStatus(
                    key=f"{domain.key}_xor",
                    kind="runtime32_xor",
                    field=domain.xor_field,
                    stored=stored_xor,
                    calculated=calc_xor,
                )
            )
        return ChecksumReport(
            layout_key=layout.key,
            domains=tuple(statuses),
            provider_id=self.provider_id,
        )

    def recalculate(self, image: bytes | bytearray, definition: _RomDefinitionLike) -> bytes:
        layout = getattr(definition, "checksum_layout", None)
        if layout is None:
            raise ChecksumError(f"{definition.rom_id.xmlid} has no Hitachi checksum layout")
        data = bytearray(image)
        _validate_layout_image(data, layout)
        # CAN 34 81/82 never erases or writes [0x0000..0x81FF]; keep low-ROM
        # fields read-only during recalculation while still verifying boot_sum16.
        prefix_end = (
            layout.build_stock_prefix.end
            if layout.build_stock_prefix is not None
            else _HITACHI_LOW_ROM_PROTECTED_END
        )
        sum16_by_key = {domain.key: domain for domain in layout.sum16_domains}
        runtime32_by_key = {domain.key: domain for domain in layout.runtime32_domains}

        for key in layout.recalculation_order:
            if key in sum16_by_key:
                domain = sum16_by_key[key]
                if domain.field < prefix_end:
                    continue
                value = _calc_sum16(data, domain.start, domain.end, domain.exclusions)
                _write_u(data, domain.field, 2, value)
            elif key in runtime32_by_key:
                domain = runtime32_by_key[key]
                xor_val, sum_val = _calc_runtime32(
                    data, domain.start, domain.end, domain.exclusions
                )
                if domain.sum_field >= prefix_end:
                    _write_u(data, domain.sum_field, 4, sum_val)
                if domain.xor_field >= prefix_end:
                    _write_u(data, domain.xor_field, 4, xor_val)
            else:
                raise ChecksumError(f"unknown domain {key!r} in recalculation_order")

        result = bytes(data)
        report = self.verify(result, definition)
        if not report.valid:
            bad = ", ".join(f"{d.key}={d.stored:#x}/{d.calculated:#x}" for d in report.mismatches)
            raise ChecksumError(f"recalculated {layout.key} failed verification: {bad}")
        return result


class NissanXmlChecksumProvider:
    """RomRaider XML Nissan ``std``, ``alt``, and ``alt2`` 32-bit sum/XOR checksum provider."""

    provider_id: str = "nissan-std"
    display_name: str = "Nissan SH705x XML (std / alt / alt2)"
    aliases: tuple[str, ...] = (
        "nissan-std",
        "nissan-alt",
        "nissan-alt2",
        "std",
        "alt",
        "alt2",
    )
    _TYPES: frozenset[str] = frozenset(aliases)

    def _matching_entries(
        self, definition: _RomDefinitionLike
    ) -> list[tuple[str, _XmlChecksumEntryLike]]:
        mod = (getattr(definition.rom_id, "checksum_module", "") or "").strip().lower()
        out: list[tuple[str, _XmlChecksumEntryLike]] = []
        for cs in getattr(definition, "xml_checksums", ()):
            raw_type = (getattr(cs, "type", "") or "").strip().lower()
            eff_type = raw_type or (mod if mod in self._TYPES else "")
            if (
                eff_type in self._TYPES
                and cs.start is not None
                and cs.end is not None
                and cs.sum_loc is not None
                and cs.xor_loc is not None
            ):
                out.append((eff_type, cs))
        return out

    def can_handle(self, definition: _RomDefinitionLike) -> bool:
        if getattr(definition, "checksum_layout", None) is not None:
            return False
        return bool(self._matching_entries(definition))

    @staticmethod
    def _parse_xml_entry(
        xmlid: str,
        entry_key: str,
        entry: tuple[str, _XmlChecksumEntryLike],
        img_len: int,
    ) -> tuple[tuple[str, str, int, int, int, int | None, frozenset[int]], bool]:
        ctype, cs = entry
        if cs.start is None or cs.end is None or cs.sum_loc is None or cs.xor_loc is None:
            raise ChecksumError(f"{xmlid}: incomplete Nissan XML checksum entry")
        start = int(cs.start)
        end_excl = _normalize_xml_end(start, int(cs.end), 4, img_len)
        sum_loc = int(cs.sum_loc)
        xor_loc = int(cs.xor_loc)
        if (
            not (0 <= sum_loc <= img_len - 4)
            or sum_loc % 4 != 0
            or not (0 <= xor_loc <= img_len - 4)
            or xor_loc % 4 != 0
            or sum_loc == xor_loc
        ):
            raise ChecksumError(
                f"{xmlid}: invalid Nissan checksum fields sumloc={sum_loc:#x} xorloc={xor_loc:#x}"
            )
        excl: set[int] = {sum_loc, xor_loc}
        if cs.skip_loc is not None:
            skip_loc = int(cs.skip_loc)
            if not (0 <= skip_loc <= img_len - 4) or skip_loc % 4 != 0:
                raise ChecksumError(f"{xmlid}: invalid skiploc={skip_loc:#x}")
            excl.add(skip_loc)
        sum16_b_addr = 0x10000 if img_len == 0x80000 else 0x20000
        add_sh_sum16 = False
        if ctype in ("alt2", "nissan-alt2") and start in (0x8200, 0x8204):
            if start <= 0x8200 < end_excl:
                excl.add(0x8200)
            if start <= sum16_b_addr < end_excl:
                excl.add(sum16_b_addr)
            if img_len in (0x80000, 0x100000, 0x180000, 0x200000) and end_excl == img_len:
                add_sh_sum16 = True
        domain = (entry_key, "runtime32", start, end_excl, sum_loc, xor_loc, frozenset(excl))
        return domain, add_sh_sum16

    def _ordered_domains(
        self, image: bytes | bytearray, definition: _RomDefinitionLike
    ) -> list[tuple[str, str, int, int, int, int | None, frozenset[int]]]:
        entries = self._matching_entries(definition)
        if not entries:
            raise ChecksumError(
                f"{definition.rom_id.xmlid}: no valid Nissan XML <checksum> entries"
            )
        img_len = len(image)
        raw_domains: list[tuple[str, str, int, int, int, int | None, frozenset[int]]] = []
        add_sh_sum16 = False
        sum16_b_addr = 0x10000 if img_len == 0x80000 else 0x20000

        for idx, (ctype, cs) in enumerate(entries):
            key = f"{ctype}_{idx}" if len(entries) > 1 else ctype
            domain, want_sum16 = self._parse_xml_entry(
                definition.rom_id.xmlid, key, (ctype, cs), img_len
            )
            add_sh_sum16 = add_sh_sum16 or want_sum16
            raw_domains.append(domain)

        if add_sh_sum16 and sum16_b_addr + 2 <= img_len:
            raw_domains.append(
                ("sum16_a", "sum16", 0x8202, sum16_b_addr, 0x8200, None, frozenset())
            )
            raw_domains.append(
                ("sum16_b", "sum16", sum16_b_addr + 2, img_len, sum16_b_addr, None, frozenset())
            )

        topo_specs: list[_TopoDomainSpec] = []
        for key, kind, start, end_excl, loc1, loc2, domain_excl in raw_domains:
            if kind == "runtime32":
                if loc2 is None:
                    raise ChecksumError(f"{definition.rom_id.xmlid}: missing xorloc for {key}")
                topo_specs.append((key, ((loc1, 4), (loc2, 4)), start, end_excl, domain_excl, 4))
            else:
                topo_specs.append((key, ((loc1, 2),), start, end_excl, domain_excl, 2))
        order = _order_and_validate_domains(
            f"{definition.rom_id.xmlid}:{self.provider_id}", topo_specs
        )
        return [raw_domains[i] for i in order]

    def verify(self, image: bytes | bytearray, definition: _RomDefinitionLike) -> ChecksumReport:
        domains = self._ordered_domains(image, definition)
        statuses: list[ChecksumDomainStatus] = []
        for key, kind, start, end_excl, loc1, loc2, excl in domains:
            if kind == "sum16":
                stored = _read_u(image, loc1, 2)
                calc = _calc_sum16(image, start, end_excl, excl)
                statuses.append(
                    ChecksumDomainStatus(
                        key=key,
                        kind="sum16",
                        field=loc1,
                        stored=stored,
                        calculated=calc,
                    )
                )
            else:
                if loc2 is None:
                    raise ChecksumError(f"{definition.rom_id.xmlid}: missing xorloc for {key}")
                stored_sum = _read_u(image, loc1, 4)
                stored_xor = _read_u(image, loc2, 4)
                calc_xor, calc_sum = _calc_runtime32(image, start, end_excl, excl)
                statuses.append(
                    ChecksumDomainStatus(
                        key=f"{key}_sum",
                        kind="runtime32_sum",
                        field=loc1,
                        stored=stored_sum,
                        calculated=calc_sum,
                    )
                )
                statuses.append(
                    ChecksumDomainStatus(
                        key=f"{key}_xor",
                        kind="runtime32_xor",
                        field=loc2,
                        stored=stored_xor,
                        calculated=calc_xor,
                    )
                )
        return ChecksumReport(
            layout_key=f"{definition.rom_id.xmlid}:{self.provider_id}",
            domains=tuple(statuses),
            provider_id=self.provider_id,
        )

    def recalculate(self, image: bytes | bytearray, definition: _RomDefinitionLike) -> bytes:
        data = bytearray(image)
        domains = self._ordered_domains(data, definition)
        for key, kind, start, end_excl, loc1, loc2, excl in domains:
            if kind == "sum16":
                calc = _calc_sum16(data, start, end_excl, excl)
                _write_u(data, loc1, 2, calc)
            else:
                if loc2 is None:
                    raise ChecksumError(f"{definition.rom_id.xmlid}: missing xorloc for {key}")
                calc_xor, calc_sum = _calc_runtime32(data, start, end_excl, excl)
                _write_u(data, loc1, 4, calc_sum)
                _write_u(data, loc2, 4, calc_xor)
        result = bytes(data)
        report = self.verify(result, definition)
        if not report.valid:
            bad = ", ".join(f"{d.key}={d.stored:#x}/{d.calculated:#x}" for d in report.mismatches)
            raise ChecksumError(f"recalculated {report.layout_key} failed verification: {bad}")
        return result


__all__ = [
    "HitachiSh705xChecksumProvider",
    "NissanXmlChecksumProvider",
]
