"""SH-2E bitmask recovery for 1-byte packed RAM flag accesses.

Decodes instruction windows around L0 1-byte RAM access sites from the stock
ROM image bytes and derives conservative `(read_mask, write_mask)` bitmasks
(`0x00..0xFF`). Whenever an access cannot be proven to touch only a subset of
bits (for example, full-byte clear/copy, register escape across a call, or
dynamic masks), the affected mask falls back to `0xFF` so true dataflow edges
are never dropped.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from kb import derive, repo, sh2

if TYPE_CHECKING:
    from collections.abc import Sequence

FULL_BYTE = 0xFF
READ_MODES = frozenset({"read", "load", "read_write", "update"})
WRITE_MODES = frozenset({"write", "store", "read_write", "update"})


@dataclass(frozen=True)
class SiteMask:
    site: int
    read_mask: int
    write_mask: int
    exact: bool


def _word(data: bytes, address: int) -> int:
    return (data[address] << 8) | data[address + 1]


def _long(data: bytes, address: int) -> int:
    return int.from_bytes(data[address : address + 4], "big")


def _load_dest_reg(word: int) -> int | None:
    """Return destination register of a 1-byte load instruction, or None."""
    top = word >> 12
    n = (word >> 8) & 0xF
    low = word & 0xF
    if top == 0x6 and low in (0x0, 0x4):  # mov.b @Rm, Rn / mov.b @Rm+, Rn
        return n
    if top == 0x0 and low == 0xC:  # mov.b @(R0, Rm), Rn
        return n
    if top == 0x8 and n == 0x4:  # mov.b @(disp, Rm), R0
        return 0
    if top == 0xC and n == 0x4:  # mov.b @(disp, GBR), R0
        return 0
    return None


def _store_src_reg(word: int) -> int | None:
    """Return source register of a 1-byte store instruction, or None."""
    top = word >> 12
    n = (word >> 8) & 0xF
    m = (word >> 4) & 0xF
    low = word & 0xF
    if top == 0x2 and low in (0x0, 0x4):  # mov.b Rm, @Rn / mov.b Rm, @-Rn
        return m
    if top == 0x0 and low == 0x4:  # mov.b Rm, @(R0, Rn)
        return m
    if top == 0x8 and n == 0x0:  # mov.b R0, @(disp, Rm)
        return 0
    if top == 0xC and n == 0x0:  # mov.b R0, @(disp, GBR)
        return 0
    return None


def _direct_bit_op(word: int) -> tuple[int, int] | None:
    """Return `(read_mask, write_mask)` for atomic SH-2E bit-memory opcodes."""
    top = word >> 12
    n = (word >> 8) & 0xF
    m = (word >> 4) & 0xF
    low = word & 0xF
    imm = word & 0xFF
    if top == 0xC:
        if n == 0xC:  # tst.b #imm, @(R0, GBR)
            return (imm, 0)
        if n == 0xD:  # and.b #imm, @(R0, GBR) -> clears bits where imm bit == 0
            return (0, (~imm) & FULL_BYTE)
        if n == 0xE:  # xor.b #imm, @(R0, GBR)
            return (imm, imm)
        if n == 0xF:  # or.b #imm, @(R0, GBR)
            return (0, imm)
    if top == 0x4 and m == 0x1 and low == 0xB:  # tas.b @Rn
        return (FULL_BYTE, 0x80)
    return None


def _const_update(consts: dict[int, int], word: int, pc: int, data: bytes) -> None:
    """Track simple known register constants (`mov #imm`, `mov.w/@PC`, `extu.b`, `copy`)."""
    insn = sh2.decode(word, pc)
    for reg in insn.writes:
        consts.pop(reg, None)
    if insn.dest is None or insn.value is None:
        return
    kind = insn.value[0]
    if kind == "const":
        consts[insn.dest] = insn.value[1] & 0xFFFFFFFF
    elif kind == "pool":
        pool, size = insn.value[1], insn.value[2]
        if pool + size <= len(data):
            val = _long(data, pool) if size == 4 else sh2.sext(_word(data, pool), 16) & 0xFFFFFFFF
            consts[insn.dest] = val
    elif kind == "copy" and insn.value[1] in consts:
        consts[insn.dest] = consts[insn.value[1]]
    elif kind == "extu" and insn.value[2] in consts:
        bits = insn.value[1]
        consts[insn.dest] = consts[insn.value[2]] & ((1 << bits) - 1)


def _reg_reads_group8(n: int, m: int) -> set[int]:
    if n in (0x0, 0x1):  # mov.b/w R0, @(disp, Rm)
        return {0, m}
    if n in (0x4, 0x5):  # mov.b/w @(disp, Rm), R0
        return {m}
    return {0} if n == 0x8 else set()


def _reg_reads_group0(n: int, m: int, low: int) -> set[int]:
    if low in (0x4, 0x5, 0x6):
        return {0, n, m}
    if low in (0xC, 0xD, 0xE):
        return {0, m}
    if low in (0x7, 0xF):
        return {n, m}
    return {n} if low == 0x3 else set()


def _reg_reads(word: int) -> set[int]:
    """Conservative set of general registers read by one SH-2E instruction."""
    top = word >> 12
    n = (word >> 8) & 0xF
    m = (word >> 4) & 0xF
    low = word & 0xF
    if top in {0x9, 0xA, 0xB, 0xD, 0xE}:
        regs: set[int] = set()
    elif top in {0x4, 0x7}:
        regs = {n}
    elif top == 0x6:
        regs = {m}
    elif top in {0x1, 0x2, 0x3, 0x5}:
        regs = {n, m}
    elif top == 0x8:
        regs = _reg_reads_group8(n, m)
    elif top == 0xC:
        regs = {0} if n in {0x0, 0x1, 0x2, 0x8, 0x9, 0xA, 0xB, 0xC, 0xD, 0xE, 0xF} else set[int]()
    elif top == 0x0:
        regs = _reg_reads_group0(n, m, low)
    else:
        regs = {0, n, m} if top == 0xF else {n, m}
    return regs


@dataclass(frozen=True)
class _FuncContext:
    addresses: Sequence[int]
    data: bytes
    consts_before: list[dict[int, int]]
    branch_targets: set[int]


def _build_func_context(addresses: Sequence[int], data: bytes) -> _FuncContext:
    consts_before: list[dict[int, int]] = []
    running_consts: dict[int, int] = {}
    branch_targets: set[int] = set()
    for addr in addresses:
        insn = sh2.decode(_word(data, addr), addr)
        if insn.target is not None:
            branch_targets.add(insn.target)
    for addr in addresses:
        if addr in branch_targets:
            running_consts = {}
        consts_before.append(dict(running_consts))
        w = _word(data, addr)
        insn = sh2.decode(w, addr)
        _const_update(running_consts, w, addr, data)
        if insn.flow in ("call", "return", "jump"):
            running_consts = {}
    return _FuncContext(addresses, data, consts_before, branch_targets)


def _backward_bitop_step(cw: int, reg: int, consts: dict[int, int]) -> tuple[str, int, int]:
    """Classify one write to `reg` during backward RMW scan."""
    top = cw >> 12
    n = (cw >> 8) & 0xF
    m = (cw >> 4) & 0xF
    low = cw & 0xF
    imm = cw & 0xFF
    if top == 0x6 and low in (0x3, 0xC, 0xE) and n == reg:
        return "copy", m, 0
    if top == 0xC and n == 0x9 and reg == 0:
        return "bitop", reg, (~imm) & FULL_BYTE
    if top == 0xC and n in {0xA, 0xB} and reg == 0:
        return "bitop", reg, imm
    if top == 0x2 and low in (0x9, 0xA, 0xB) and n == reg and m in consts:
        cval = consts[m] & FULL_BYTE
        return "bitop", reg, ((~cval) & FULL_BYTE) if low == 0x9 else cval
    return ("const", reg, 0) if (top == 0xE and n == reg) else ("stop", reg, 0)


def _backward_rmw_mask(ctx: _FuncContext, store_idx: int, src_reg: int) -> int | None:
    """Inspect up to 6 instructions before a store for `and`/`or`/`xor` updates on `src_reg`."""
    reg = src_reg
    mask = 0
    saw_bitop = False
    for cur in range(store_idx - 1, max(-1, store_idx - 7), -1):
        cur_addr = ctx.addresses[cur]
        cw = _word(ctx.data, cur_addr)
        cinsn = sh2.decode(cw, cur_addr)
        if cinsn.delayed and cur == store_idx - 1:
            continue
        if reg not in cinsn.writes:
            if cur_addr in ctx.branch_targets:
                break
            continue
        kind, next_reg, bits = _backward_bitop_step(cw, reg, ctx.consts_before[cur])
        if kind == "copy":
            reg = next_reg
        elif kind == "bitop":
            mask |= bits
            saw_bitop = True
        else:
            # Return accumulated RMW mask unless `reg` was loaded from a constant (full-byte write).
            return (mask or None) if (saw_bitop and kind != "const") else None
        if cur_addr in ctx.branch_targets:
            break
    return mask if (saw_bitop and mask) else None


TrackedState = dict[int, tuple[int, int, bool, bool]]


def _apply_imm_bitop(n: int, imm: int, tracked: TrackedState) -> int:
    rmw_w, rmw_r, _, _ = tracked[0]
    if n == 0x8:  # tst #imm, R0 (non-destructive)
        return imm
    if n == 0x9:  # and #imm, R0
        tracked[0] = (rmw_w | ((~imm) & FULL_BYTE), rmw_r | imm, True, False)
    elif n == 0xA:  # xor #imm, R0
        tracked[0] = (rmw_w | imm, rmw_r | imm, True, False)
    else:  # or #imm, R0
        tracked[0] = (rmw_w | imm, rmw_r, True, False)
    return 0


def _apply_reg_bitop(cw: int, c_consts: dict[int, int], tracked: TrackedState) -> tuple[bool, int]:
    n = (cw >> 8) & 0xF
    m = (cw >> 4) & 0xF
    low = cw & 0xF
    if low == 0x8:  # tst Rm, Rn
        if m == n and n in tracked:
            _, rmw_r, mod, _ = tracked[n]
            return True, rmw_r if mod and rmw_r else FULL_BYTE
        if n in tracked and m in c_consts:
            return True, c_consts[m] & FULL_BYTE
        if m in tracked and n in c_consts:
            return True, c_consts[n] & FULL_BYTE
        return False, 0
    if n in tracked and m in c_consts:
        cval = c_consts[m] & FULL_BYTE
        rmw_w, rmw_r, _, _ = tracked[n]
        if low == 0x9:
            tracked[n] = (rmw_w | ((~cval) & FULL_BYTE), rmw_r | cval, True, False)
        elif low == 0xA:
            tracked[n] = (rmw_w | cval, rmw_r | cval, True, False)
        else:
            tracked[n] = (rmw_w | cval, rmw_r, True, False)
        return True, 0
    return False, 0


def _consume_tracked_regs(cw: int, used: set[int], tracked: TrackedState) -> tuple[int, bool]:
    top = cw >> 12
    n = (cw >> 8) & 0xF
    m = (cw >> 4) & 0xF
    low = cw & 0xF
    if top == 0x8 and n == 0x8 and 0 in used and tracked[0][2] and tracked[0][1]:
        return tracked[0][1], False
    if top == 0x4 and low == 0x0 and m == 0x0 and n in used:  # shll Rn -> bit 7 into T
        tracked.pop(n, None)
        return 0x80, False
    if top == 0x4 and low == 0x1 and m == 0x0 and n in used:  # shlr Rn -> bit 0 into T
        tracked.pop(n, None)
        return 0x01, False
    read_bits = 0
    for reg in used:
        _, rmw_r, mod, _ = tracked[reg]
        if mod and rmw_r:
            read_bits |= rmw_r
        else:
            return read_bits, True
    return read_bits, False


@dataclass
class _LoadTraceState:
    ram_addr: int
    store_target: dict[int, int]
    tracked: TrackedState
    load_read_mask: int = 0
    write_mask: int = 0
    escaped: bool = False
    resolved_stores: set[int] = field(default_factory=set)


def _handle_bit_or_copy(ctx: _FuncContext, cur: int, cw: int, state: _LoadTraceState) -> bool:
    """Handle copy/extend and bit-test/bit-mask instructions. Returns True if consumed."""
    top = cw >> 12
    n = (cw >> 8) & 0xF
    m = (cw >> 4) & 0xF
    low = cw & 0xF
    if top == 0x6 and low in (0x3, 0xC, 0xE):
        if m in state.tracked:
            rmw_w, rmw_r, mod, sext_flag = state.tracked[m]
            state.tracked[n] = (rmw_w, rmw_r, mod, sext_flag if low != 0xC else False)
        else:
            state.tracked.pop(n, None)
        return True
    if top == 0xC and n in (0x8, 0x9, 0xA, 0xB) and 0 in state.tracked:
        state.load_read_mask |= _apply_imm_bitop(n, cw & 0xFF, state.tracked)
        return True
    if top == 0x2 and low in (0x8, 0x9, 0xA, 0xB):
        handled, read_bits = _apply_reg_bitop(cw, ctx.consts_before[cur], state.tracked)
        if handled:
            state.load_read_mask |= read_bits
            return True
    if top == 0x4 and m == 0x1 and low == 0x5 and n in state.tracked and state.tracked[n][3]:
        state.load_read_mask |= 0x80
        return True
    return False


def _step_forward_insn(ctx: _FuncContext, cur: int, state: _LoadTraceState) -> bool:
    """Advance forward load trace by one instruction. Returns True to stop."""
    cur_addr = ctx.addresses[cur]
    cw = _word(ctx.data, cur_addr)
    if _handle_bit_or_copy(ctx, cur, cw, state):
        return False

    s_reg = _store_src_reg(cw)
    if s_reg is not None and s_reg in state.tracked:
        if state.store_target.get(cur_addr) == state.ram_addr:
            rmw_w, _, mod, _ = state.tracked[s_reg]
            state.write_mask |= rmw_w if (mod and rmw_w) else FULL_BYTE
            state.resolved_stores.add(cur_addr)
            return False
        state.escaped = True
        return True

    used = _reg_reads(cw) & set(state.tracked)
    if used:
        read_bits, escaped = _consume_tracked_regs(cw, used, state.tracked)
        state.load_read_mask |= read_bits
        if escaped:
            state.escaped = True
            return True

    cinsn = sh2.decode(cw, cur_addr)
    for reg in cinsn.writes:
        state.tracked.pop(reg, None)
    return _finish_control_flow(ctx, cur, cinsn, state)


def _finish_control_flow(
    ctx: _FuncContext, cur: int, cinsn: sh2.Insn, state: _LoadTraceState
) -> bool:
    if cinsn.flow not in ("call", "return", "jump"):
        return False
    if cinsn.flow == "call" and (set(state.tracked) & {4, 5, 6, 7}):
        state.escaped = True
    if cinsn.delayed and cur + 1 < len(ctx.addresses):
        d_addr = ctx.addresses[cur + 1]
        ds_reg = _store_src_reg(_word(ctx.data, d_addr))
        if (
            ds_reg is not None
            and ds_reg in state.tracked
            and state.store_target.get(d_addr) == state.ram_addr
        ):
            rmw_w, _, mod, _ = state.tracked[ds_reg]
            state.write_mask |= rmw_w if (mod and rmw_w) else FULL_BYTE
            state.resolved_stores.add(d_addr)
    return True


def _track_load_site(
    ctx: _FuncContext,
    idx: int,
    dst: int,
    ram_addr: int,
    store_target: dict[int, int],
) -> tuple[int, int, set[int]]:
    state = _LoadTraceState(
        ram_addr=ram_addr,
        store_target=store_target,
        tracked={dst: (0, 0, False, True)},
    )
    limit = min(len(ctx.addresses), idx + 25)
    for cur in range(idx + 1, limit):
        if not state.tracked:
            break
        cur_addr = ctx.addresses[cur]
        if cur_addr in ctx.branch_targets and cur > idx + 1:
            if not state.load_read_mask and not any(st[2] for st in state.tracked.values()):
                state.escaped = True
            break
        if _step_forward_insn(ctx, cur, state):
            break
    read_mask = FULL_BYTE if state.escaped else state.load_read_mask
    return read_mask, state.write_mask, state.resolved_stores


def _resolve_backward_stores(
    ctx: _FuncContext,
    pos_map: dict[int, int],
    ram_sites: dict[int, list[tuple[int, str]]],
    resolved_stores: set[tuple[int, int]],
    result_write: dict[int, int],
) -> None:
    loaded_rams = {
        ram_addr
        for ram_addr, sites in ram_sites.items()
        if any(mode in READ_MODES for _, mode in sites)
    }
    for ram_addr, sites in ram_sites.items():
        for site_addr, mode in sites:
            if mode not in WRITE_MODES or (ram_addr, site_addr) in resolved_stores:
                continue
            idx = pos_map.get(site_addr)
            if idx is not None and ram_addr in loaded_rams and site_addr + 2 <= len(ctx.data):
                s_reg = _store_src_reg(_word(ctx.data, site_addr))
                if s_reg is not None:
                    rmw_mask = _backward_rmw_mask(ctx, idx, s_reg)
                    if rmw_mask is not None:
                        result_write[ram_addr] |= rmw_mask
                        resolved_stores.add((ram_addr, site_addr))
                        continue
            result_write[ram_addr] |= FULL_BYTE


def _analyze_ram_addr_sites(
    ctx: _FuncContext,
    pos_map: dict[int, int],
    ram_addr: int,
    sites: list[tuple[int, str]],
    store_target: dict[int, int],
) -> tuple[int, int, set[int]]:
    read_mask = 0
    write_mask = 0
    resolved: set[int] = set()
    seen_load_sites: set[int] = set()
    seen_atomic_sites: set[int] = set()
    for site_addr, mode in sites:
        idx = pos_map.get(site_addr)
        if idx is None or site_addr + 2 > len(ctx.data):
            if mode in READ_MODES:
                read_mask |= FULL_BYTE
            if mode in WRITE_MODES:
                write_mask |= FULL_BYTE
            continue
        w = _word(ctx.data, site_addr)
        direct = _direct_bit_op(w)
        if direct is not None:
            if site_addr not in seen_atomic_sites:
                seen_atomic_sites.add(site_addr)
                rm, wm = direct
                read_mask |= rm
                write_mask |= wm
                if wm:
                    resolved.add(site_addr)
            continue
        if mode not in READ_MODES or site_addr in seen_load_sites:
            continue
        dst = _load_dest_reg(w)
        if dst is None:
            read_mask |= FULL_BYTE
            continue
        seen_load_sites.add(site_addr)
        rm, wm, load_resolved = _track_load_site(ctx, idx, dst, ram_addr, store_target)
        read_mask |= rm
        write_mask |= wm
        resolved.update(load_resolved)
    return read_mask, write_mask, resolved


def analyze_function_ram_masks(
    addresses: Sequence[int],
    data: bytes,
    ram_sites: dict[int, list[tuple[int, str]]],
) -> dict[int, tuple[int, int]]:
    """Compute `{ram_addr: (read_mask, write_mask)}` for 1-byte RAM accesses in one function.

    `ram_sites` maps `ram_addr -> [(site_addr, mode), ...]`.
    """
    if not addresses or not ram_sites:
        return {}
    pos_map = {addr: idx for idx, addr in enumerate(addresses)}
    ctx = _build_func_context(addresses, data)
    store_target = {
        site_addr: ram_addr
        for ram_addr, sites in ram_sites.items()
        for site_addr, mode in sites
        if mode in WRITE_MODES
    }
    result_read: dict[int, int] = defaultdict(int)
    result_write: dict[int, int] = defaultdict(int)
    resolved_stores: set[tuple[int, int]] = set()

    for ram_addr, sites in ram_sites.items():
        rm, wm, resolved = _analyze_ram_addr_sites(ctx, pos_map, ram_addr, sites, store_target)
        result_read[ram_addr] |= rm
        result_write[ram_addr] |= wm
        for s_addr in resolved:
            resolved_stores.add((ram_addr, s_addr))

    _resolve_backward_stores(ctx, pos_map, ram_sites, resolved_stores, result_write)
    return {ram_addr: (result_read[ram_addr], result_write[ram_addr]) for ram_addr in ram_sites}


def extract_layout_bitmasks(
    layout_id: str,
    access_sites: dict[tuple[int, int], list[tuple[int, str]]],
    root: str | Path = repo.ROOT,
) -> dict[tuple[int, int], tuple[int, int]]:
    """Compute `{(func_addr, ram_addr): (read_mask, write_mask)}` for `layout_id`."""
    root_path = Path(root)
    layout = repo.layout(layout_id, root_path)
    data = derive.image_bytes(layout, root_path)
    func_bodies = derive.bodies(layout_id, root_path)

    by_func: dict[int, dict[int, list[tuple[int, str]]]] = defaultdict(dict)
    for (func_addr, ram_addr), sites in access_sites.items():
        by_func[func_addr][ram_addr] = sites

    out: dict[tuple[int, int], tuple[int, int]] = {}
    for func_addr, ram_sites in by_func.items():
        masks = analyze_function_ram_masks(func_bodies.get(func_addr, ()), data, ram_sites)
        for ram_addr, pair in masks.items():
            out[(func_addr, ram_addr)] = pair
    return out
