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
from dataclasses import dataclass

from kb import derive, repo, sh2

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


def _reg_reads(word: int) -> set[int]:
    """Conservative set of general registers read by one SH-2E instruction."""
    top = word >> 12
    n = (word >> 8) & 0xF
    m = (word >> 4) & 0xF
    low = word & 0xF
    if top == 0xE or top in (0x9, 0xD, 0xA, 0xB):
        return set()
    if top == 0x7:
        return {n}
    if top == 0x8:
        if n in (0x0, 0x1):  # mov.b/w R0, @(disp, Rm)
            return {0, m}
        if n in (0x4, 0x5):  # mov.b/w @(disp, Rm), R0
            return {m}
        if n == 0x8:  # cmp/eq #imm, R0
            return {0}
        return set()
    if top == 0xC:
        if n in (0x0, 0x1, 0x2, 0x8, 0x9, 0xA, 0xB):
            return {0}
        if n in (0xC, 0xD, 0xE, 0xF):
            return {0}
        return set()
    if top in (0x1, 0x2, 0x3, 0x5):
        return {n, m}
    if top == 0x6:
        return {m}
    if top == 0x4:
        return {n}
    if top == 0x0:
        if low in (0x4, 0x5, 0x6):
            return {0, n, m}
        if low in (0xC, 0xD, 0xE):
            return {0, m}
        if low in (0x7, 0xF):
            return {n, m}
        if low == 0x3:
            return {n}
        return set()
    if top == 0xF:
        return {0, n, m}
    return {n, m}


def _backward_rmw_mask(
    addresses: list[int],
    store_idx: int,
    src_reg: int,
    data: bytes,
    consts_before: list[dict[int, int]],
    branch_targets: set[int],
) -> int | None:
    """Inspect up to 6 instructions before a store for `and`/`or`/`xor` bitmask updates on `src_reg`."""
    reg = src_reg
    mask = 0
    saw_bitop = False
    for cur in range(store_idx - 1, max(-1, store_idx - 7), -1):
        cur_addr = addresses[cur]
        cw = _word(data, cur_addr)
        cinsn = sh2.decode(cw, cur_addr)
        # Skip a preceding delayed branch instruction itself (store may sit in its delay slot).
        if cinsn.delayed and cur == store_idx - 1:
            continue
        top = cw >> 12
        n = (cw >> 8) & 0xF
        m = (cw >> 4) & 0xF
        low = cw & 0xF
        imm = cw & 0xFF
        if reg not in cinsn.writes:
            if cur_addr in branch_targets:
                break
            continue
        # Copy / zero-extend: trace back through source register.
        if top == 0x6 and low in (0x3, 0xC, 0xE) and n == reg:
            reg = m
        elif top == 0xC and n == 0x9 and reg == 0:  # and #imm, R0
            mask |= (~imm) & FULL_BYTE
            saw_bitop = True
        elif top == 0xC and n == 0xB and reg == 0:  # or #imm, R0
            mask |= imm
            saw_bitop = True
        elif top == 0xC and n == 0xA and reg == 0:  # xor #imm, R0
            mask |= imm
            saw_bitop = True
        elif top == 0x2 and low in (0x9, 0xA, 0xB) and n == reg and m in consts_before[cur]:
            cval = consts_before[cur][m] & FULL_BYTE
            mask |= ((~cval) & FULL_BYTE) if low == 0x9 else cval
            saw_bitop = True
        else:
            # Any other write to `reg` (e.g. `mov #0, r0` or load) ends the chain.
            # If we already saw a bit-op (and it wasn't applied to a constant `mov #imm`),
            # return the accumulated RMW mask; if `reg` was loaded from a constant, it's a full-byte write!
            if saw_bitop and not (top == 0xE and n == reg):
                return mask or None
            return None
        if cur_addr in branch_targets:
            break
    return mask if (saw_bitop and mask) else None


def analyze_function_ram_masks(
    addresses: list[int],
    data: bytes,
    ram_sites: dict[int, list[tuple[int, str]]],
) -> dict[int, tuple[int, int]]:
    """Compute `{ram_addr: (read_mask, write_mask)}` for 1-byte RAM accesses in one function.

    `ram_sites` maps `ram_addr -> [(site_addr, mode), ...]`.
    """
    if not addresses or not ram_sites:
        return {}
    pos_map = {addr: idx for idx, addr in enumerate(addresses)}

    # Collect known immediate/pool constants along straight-line runs so `tst Rm, Rn`,
    # `and Rm, Rn`, `or Rm, Rn` resolve their mask when the operand is a loaded constant.
    consts_before: list[dict[int, int]] = []
    running_consts: dict[int, int] = {}
    branch_targets: set[int] = set()
    for addr in addresses:
        w = _word(data, addr)
        insn = sh2.decode(w, addr)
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

    # Pre-index store sites by instruction address -> ram_addr.
    store_target: dict[int, int] = {}
    for ram_addr, sites in ram_sites.items():
        for site_addr, mode in sites:
            if mode in WRITE_MODES:
                store_target[site_addr] = ram_addr

    result_read: dict[int, int] = defaultdict(int)
    result_write: dict[int, int] = defaultdict(int)
    resolved_stores: set[tuple[int, int]] = set()

    # Step 1: Resolve atomic bit-memory ops and forward-track every byte load.
    for ram_addr, sites in ram_sites.items():
        seen_load_sites: set[int] = set()
        seen_atomic_sites: set[int] = set()
        for site_addr, mode in sites:
            idx = pos_map.get(site_addr)
            if idx is None or site_addr + 2 > len(data):
                if mode in READ_MODES:
                    result_read[ram_addr] |= FULL_BYTE
                if mode in WRITE_MODES:
                    result_write[ram_addr] |= FULL_BYTE
                continue
            w = _word(data, site_addr)
            direct = _direct_bit_op(w)
            if direct is not None:
                if site_addr not in seen_atomic_sites:
                    seen_atomic_sites.add(site_addr)
                    rm, wm = direct
                    result_read[ram_addr] |= rm
                    result_write[ram_addr] |= wm
                    if wm:
                        resolved_stores.add((ram_addr, site_addr))
                continue

            if mode not in READ_MODES:
                continue
            dst = _load_dest_reg(w)
            if dst is None:
                # Non-byte load or unrecognized instruction -> conservative full byte.
                result_read[ram_addr] |= FULL_BYTE
                continue
            if site_addr in seen_load_sites:
                continue
            seen_load_sites.add(site_addr)

            # Track registers holding either the raw loaded byte (`rmw_write=0`, `modified=False`)
            # or a bit-modified copy (`rmw_write=mask`, `modified=True`).
            # Entry: reg -> (rmw_write_mask, rmw_read_mask, modified_bool, sign_extended_bool)
            tracked: dict[int, tuple[int, int, bool, bool]] = {dst: (0, 0, False, True)}
            load_read_mask = 0
            escaped = False

            # Walk forward up to 24 instructions along the block (handles split load->mask->store).
            limit = min(len(addresses), idx + 25)
            for cur in range(idx + 1, limit):
                if not tracked:
                    break
                cur_addr = addresses[cur]
                if cur_addr in branch_targets and cur > idx + 1:
                    # A join point may observe the register on another path; stop conservatively
                    # only if a modified/raw byte is still live AND no mask was observed yet.
                    if not load_read_mask and not any(st[2] for st in tracked.values()):
                        escaped = True
                    break
                cw = _word(data, cur_addr)
                cinsn = sh2.decode(cw, cur_addr)
                top = cw >> 12
                n = (cw >> 8) & 0xF
                m = (cw >> 4) & 0xF
                low = cw & 0xF
                imm = cw & 0xFF
                c_consts = consts_before[cur]

                # Copy / zero-extend / sign-extend propagation.
                if top == 0x6 and low in (0x3, 0xC, 0xE):
                    if m in tracked:
                        rmw_w, rmw_r, mod, sext_flag = tracked[m]
                        new_sext = sext_flag if low != 0xC else False
                        tracked[n] = (rmw_w, rmw_r, mod, new_sext)
                    else:
                        tracked.pop(n, None)
                    continue

                # Immediate bit ops on R0 (`tst`, `and`, `xor`, `or`).
                if top == 0xC and n in (0x8, 0x9, 0xA, 0xB) and 0 in tracked:
                    rmw_w, rmw_r, mod, sext_flag = tracked[0]
                    if n == 0x8:  # tst #imm, R0 (non-destructive)
                        load_read_mask |= imm
                    elif n == 0x9:  # and #imm, R0
                        # Could be either masked read OR RMW clear `~imm & 0xFF`.
                        # Keep both interpretations until we see store-back vs test/branch!
                        tracked[0] = (rmw_w | ((~imm) & FULL_BYTE), rmw_r | imm, True, False)
                    elif n == 0xA:  # xor #imm, R0
                        tracked[0] = (rmw_w | imm, rmw_r | imm, True, False)
                    elif n == 0xB:  # or #imm, R0
                        tracked[0] = (rmw_w | imm, rmw_r, True, False)
                    continue

                # Register bit ops (`tst`, `and`, `xor`, `or` in group 2).
                if top == 0x2 and low in (0x8, 0x9, 0xA, 0xB):
                    if low == 0x8:  # tst Rm, Rn
                        if m == n and n in tracked:
                            rmw_w, rmw_r, mod, _ = tracked[n]
                            load_read_mask |= rmw_r if mod and rmw_r else FULL_BYTE
                            continue
                        if n in tracked and m in c_consts:
                            load_read_mask |= c_consts[m] & FULL_BYTE
                            continue
                        if m in tracked and n in c_consts:
                            load_read_mask |= c_consts[n] & FULL_BYTE
                            continue
                    elif n in tracked and m in c_consts:
                        cval = c_consts[m] & FULL_BYTE
                        rmw_w, rmw_r, mod, _ = tracked[n]
                        if low == 0x9:
                            tracked[n] = (rmw_w | ((~cval) & FULL_BYTE), rmw_r | cval, True, False)
                        elif low == 0xA:
                            tracked[n] = (rmw_w | cval, rmw_r | cval, True, False)
                        elif low == 0xB:
                            tracked[n] = (rmw_w | cval, rmw_r, True, False)
                        continue

                # Sign-bit test `cmp/pz Rn` on sign-extended loaded byte -> bit 7 (0x80).
                if top == 0x4 and m == 0x1 and low == 0x5 and n in tracked and tracked[n][3]:
                    load_read_mask |= 0x80
                    continue

                # Store back to the SAME ram address!
                s_reg = _store_src_reg(cw)
                if s_reg is not None and s_reg in tracked:
                    if store_target.get(cur_addr) == ram_addr:
                        rmw_w, rmw_r, mod, _ = tracked[s_reg]
                        if mod and rmw_w:
                            result_write[ram_addr] |= rmw_w
                            resolved_stores.add((ram_addr, cur_addr))
                        else:
                            result_write[ram_addr] |= FULL_BYTE
                            resolved_stores.add((ram_addr, cur_addr))
                        # If this register was only used for RMW, don't mark as escape.
                        continue
                    else:
                        # Stored to another RAM address -> byte escaped as full value.
                        escaped = True
                        break

                # If an instruction reads a tracked register for anything else:
                used = _reg_reads(cw) & set(tracked)
                if used:
                    # `cmp/eq #0, R0` after `and #imm, R0` tests the masked bits!
                    if top == 0x8 and n == 0x8 and 0 in used and tracked[0][2] and tracked[0][1]:
                        load_read_mask |= tracked[0][1]
                    elif (
                        top == 0x4 and low == 0x0 and m == 0x0 and n in used
                    ):  # shll Rn -> bit 7 into T
                        load_read_mask |= 0x80
                        tracked.pop(n, None)
                    elif (
                        top == 0x4 and low == 0x1 and m == 0x0 and n in used
                    ):  # shlr Rn -> bit 0 into T
                        load_read_mask |= 0x01
                        tracked.pop(n, None)
                    else:
                        # Unhandled consumer of tracked register -> conservative fallback
                        # uses `rmw_r` if the register was already bit-masked via `and #imm`,
                        # otherwise full byte `0xFF`.
                        for reg in used:
                            rmw_w, rmw_r, mod, _ = tracked[reg]
                            if mod and rmw_r:
                                load_read_mask |= rmw_r
                            else:
                                escaped = True
                                break
                        if escaped:
                            break

                # Remove any overwritten tracked registers.
                for reg in cinsn.writes:
                    tracked.pop(reg, None)

                # Stop at control transfers (after inspecting delay slot when delayed).
                if cinsn.flow in ("call", "return", "jump"):
                    if cinsn.flow == "call" and (set(tracked) & {4, 5, 6, 7}):
                        escaped = True
                    if cinsn.delayed and cur + 1 < limit:
                        d_addr = addresses[cur + 1]
                        dw = _word(data, d_addr)
                        ds_reg = _store_src_reg(dw)
                        if (
                            ds_reg is not None
                            and ds_reg in tracked
                            and store_target.get(d_addr) == ram_addr
                        ):
                            rmw_w, _, mod, _ = tracked[ds_reg]
                            result_write[ram_addr] |= rmw_w if (mod and rmw_w) else FULL_BYTE
                            resolved_stores.add((ram_addr, d_addr))
                    break

            if escaped:
                result_read[ram_addr] |= FULL_BYTE
            elif load_read_mask:
                result_read[ram_addr] |= load_read_mask

    # Step 2: Backward RMW store window for unresolved stores in functions that also
    # load the same RAM address (handles Hitachi SHC `if (c) f |= M; else f &= ~M;`
    # where the load sits before the branch and the mask+store sits in each arm).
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
            if idx is not None and ram_addr in loaded_rams and site_addr + 2 <= len(data):
                sw = _word(data, site_addr)
                s_reg = _store_src_reg(sw)
                if s_reg is not None:
                    rmw_mask = _backward_rmw_mask(
                        addresses, idx, s_reg, data, consts_before, branch_targets
                    )
                    if rmw_mask is not None:
                        result_write[ram_addr] |= rmw_mask
                        resolved_stores.add((ram_addr, site_addr))
                        continue
            result_write[ram_addr] |= FULL_BYTE

    return {ram_addr: (result_read[ram_addr], result_write[ram_addr]) for ram_addr in ram_sites}


def extract_layout_bitmasks(
    layout_id: str,
    access_sites: dict[tuple[int, int], list[tuple[int, str]]],
    root=repo.ROOT,
) -> dict[tuple[int, int], tuple[int, int]]:
    """Compute `{(func_addr, ram_addr): (read_mask, write_mask)}` for `layout_id`."""
    layout = repo.layout(layout_id, root)
    data = derive.image_bytes(layout, root)
    func_bodies = derive.bodies(layout_id, root)

    by_func: dict[int, dict[int, list[tuple[int, str]]]] = defaultdict(dict)
    for (func_addr, ram_addr), sites in access_sites.items():
        by_func[func_addr][ram_addr] = sites

    out: dict[tuple[int, int], tuple[int, int]] = {}
    for func_addr, ram_sites in by_func.items():
        masks = analyze_function_ram_masks(func_bodies.get(func_addr, ()), data, ram_sites)
        for ram_addr, pair in masks.items():
            out[(func_addr, ram_addr)] = pair
    return out
