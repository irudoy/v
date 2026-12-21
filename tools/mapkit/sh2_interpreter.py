"""Minimal SH-2 integer interpreter for executable gates over exact stock images.

The interpreter executes the stock instructions of an image in place. It
implements only the instructions of the paths that the gates execute and
rejects any other opcode, any store into the image, and any branch or
PC-relative load in a delay slot. A read of a cell outside the image that no
seed or store has set fails, unless the machine is created with a value for
such cells.
"""

from __future__ import annotations

import operator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

MASK = 0xFFFFFFFF
RETURN = 0x0FFFFFF0
STACK_TOP = 0x0F000000

_BITWISE_OPS: dict[int, Callable[[int, int], int]] = {
    0x9: operator.and_,
    0xA: operator.xor,
    0xB: operator.or_,
}
_SYS_POP_ATTRS: dict[int, str] = {
    0x06: "mach",
    0x16: "macl",
    0x26: "pr",
    0x17: "gbr",
}


def u16(data: bytes, address: int) -> int:
    return int.from_bytes(data[address : address + 2], "big")


def sext(value: int, bits: int) -> int:
    value &= (1 << bits) - 1
    return value - (1 << bits) if value >> (bits - 1) else value


def control_or_pc_relative(opcode: int) -> bool:
    top, group, low = opcode >> 12, (opcode >> 8) & 0xF, opcode & 0xFF
    if top in (0x9, 0xA, 0xB, 0xD):
        return True
    if top == 0x8 and group in (0x9, 0xB, 0xD, 0xF):
        return True
    if top == 0xC and group == 0x7:
        return True
    if top == 0x4 and low in (0x0B, 0x2B):
        return True
    return top == 0x0 and low in (0x03, 0x0B, 0x23, 0x2B)


class Sh2:
    """Minimal SH-2 integer interpreter over an exact image.

    `unset` is the byte that a cell outside the image reads before any seed or
    store sets it; None makes such a read fail.
    """

    def __init__(self, data: bytes, unset: int | None = None) -> None:
        self.data = data
        self.unset = unset
        self.ram: dict[int, int] = {}
        self.r = [0] * 16
        self.r[15] = STACK_TOP
        self.t = self.q = self.m = 0
        self.mach = self.macl = 0
        self.gbr = 0
        self.pr = RETURN
        self.loads: list[tuple[int, int, int]] = []
        self.stores: list[tuple[int, int, int, int]] = []

    def seed(self, address: int, values: bytes) -> None:
        for offset, value in enumerate(values):
            self.ram[address + offset] = value

    def seed_word(self, address: int, value: int) -> None:
        self.seed(address, value.to_bytes(2, "big"))

    def peek(self, address: int, size: int = 1) -> int:
        return int.from_bytes(bytes(self.ram[address + i] for i in range(size)), "big")

    def stored(self, address: int) -> list[tuple[int, int, int]]:
        """The (instruction, size, value) of every store that starts at `address`."""
        return [(pc, size, value) for pc, at, size, value in self.stores if at == address]

    def written(self) -> set[int]:
        return {at + offset for _, at, size, _ in self.stores for offset in range(size)}

    def loaded(self, addresses: Iterable[int]) -> list[tuple[int, int]]:
        """The (instruction, address) of every load of one of `addresses`."""
        wanted = set(addresses)
        return [(pc, at) for pc, at, _ in self.loads if at in wanted]

    def run(self, pc: int, stops: tuple[int, ...], limit: int = 20000) -> int:
        for _ in range(limit):
            if pc in stops:
                return pc
            if pc == RETURN:
                raise AssertionError(f"returned before {[hex(stop) for stop in stops]}")
            pc = self._step(pc)
        raise AssertionError("step limit reached")

    def call(self, entry: int, limit: int = 20000) -> None:
        self.pr = RETURN
        self.run(entry, (RETURN,), limit)

    def _put(self, index: int, value: int) -> None:
        self.r[index] = value & MASK

    def _read(self, address: int, size: int, pc: int) -> int:
        address &= MASK
        value = 0
        for offset in range(size):
            at = address + offset
            if at < len(self.data):
                byte = self.data[at]
            elif at in self.ram:
                byte = self.ram[at]
            elif self.unset is not None:
                byte = self.unset
            else:
                raise AssertionError(f"{pc:#010x}: read of unset cell {at:#010x}")
            value = (value << 8) | byte
        self.loads.append((pc, address, size))
        return value

    def _write(self, address: int, size: int, value: int, pc: int) -> None:
        address &= MASK
        if address < len(self.data):
            raise AssertionError(f"{pc:#010x}: store into the image {address:#010x}")
        value &= (1 << (8 * size)) - 1
        for offset in range(size):
            self.ram[address + offset] = (value >> (8 * (size - 1 - offset))) & 0xFF
        self.stores.append((pc, address, size, value))

    def _step(self, pc: int) -> int:
        if pc % 2 != 0 or pc >= len(self.data):
            raise AssertionError(hex(pc))
        transfer = self._execute(pc, u16(self.data, pc))
        if transfer is None:
            return pc + 2
        delayed, target = transfer
        if delayed:
            slot = u16(self.data, pc + 2)
            if control_or_pc_relative(slot):
                raise AssertionError(f"delay slot {pc + 2:#010x}: {slot:04x}")
            if self._execute(pc + 2, slot) is not None:
                raise AssertionError(f"delay slot transfer {pc + 2:#010x}: {slot:04x}")
        return target

    def _div1(self, n: int, m: int) -> None:
        r = self.r
        old_q = self.q
        self.q = r[n] >> 31
        value = ((r[n] << 1) | self.t) & MASK
        before = value
        if old_q == self.m:
            value = (value - r[m]) & MASK
            carry = int(value > before)
        else:
            value = (value + r[m]) & MASK
            carry = int(value < before)
        self.q = self.q ^ carry if self.m == 0 else 1 - (self.q ^ carry)
        self.t = int(self.q == self.m)
        r[n] = value

    def _exec_0(self, pc: int, w: int, n: int, m: int) -> tuple[bool, int] | None:
        if w == 0x0009:
            return None
        if w == 0x000B:
            return True, self.pr
        if w == 0x0019:
            self.m = self.q = self.t = 0
            return None
        low, imm = w & 0xF, w & 0xFF
        sys_reads = {0x12: self.gbr, 0x29: self.t, 0x0A: self.mach, 0x1A: self.macl}
        if imm in sys_reads:
            self._put(n, sys_reads[imm])
        elif low in (0x4, 0x5, 0x6):
            self._write(self.r[0] + self.r[n], 1 << (low - 0x4), self.r[m], pc)
        elif low == 0x7:
            self.macl = (self.r[n] * self.r[m]) & MASK
        elif low in (0xC, 0xD, 0xE):
            size = 1 << (low - 0xC)
            self._put(n, sext(self._read(self.r[0] + self.r[m], size, pc), 8 * size))
        else:
            raise AssertionError(f"{pc:#010x}: opcode {w:04x}")
        return None

    def _exec_2(self, pc: int, w: int, n: int, m: int) -> None:
        r = self.r
        low = w & 0xF
        if low in (0x0, 0x1, 0x2):
            self._write(r[n], 1 << low, r[m], pc)
        elif low == 0x6:
            self._put(n, r[n] - 4)
            self._write(r[n], 4, r[m], pc)
        elif low == 0x7:
            self.q, self.m = r[n] >> 31, r[m] >> 31
            self.t = int(self.q != self.m)
        elif low == 0x8:
            self.t = int((r[n] & r[m]) == 0)
        elif low in _BITWISE_OPS:
            self._put(n, _BITWISE_OPS[low](r[n], r[m]))
        elif low == 0xD:
            self._put(n, (r[n] >> 16) | (r[m] << 16))
        elif low == 0xE:
            self.macl = ((r[n] & 0xFFFF) * (r[m] & 0xFFFF)) & MASK
        else:
            raise AssertionError(f"{pc:#010x}: opcode {w:04x}")

    def _exec_3(self, pc: int, w: int, n: int, m: int) -> None:
        x, y, low = self.r[n], self.r[m], w & 0xF
        cmp_results = {
            0x0: x == y,
            0x3: sext(x, 32) >= sext(y, 32),
            0x6: x > y,
            0x7: sext(x, 32) > sext(y, 32),
        }
        if low in cmp_results:
            self.t = int(cmp_results[low])
        elif low == 0x4:
            self._div1(n, m)
        elif low == 0xA:
            difference = (x - y) & MASK
            result = (difference - self.t) & MASK
            self.t = int(x < difference or difference < result)
            self._put(n, result)
        elif low == 0xC:
            self._put(n, x + y)
        elif low == 0xD:
            product = (sext(x, 32) * sext(y, 32)) & ((1 << 64) - 1)
            self.mach, self.macl = product >> 32, product & MASK
        elif low == 0xE:
            total = (x + y) & MASK
            result = (total + self.t) & MASK
            self.t = int(x > total or total > result)
            self._put(n, result)
        else:
            raise AssertionError(f"{pc:#010x}: opcode {w:04x}")

    def _exec_4_shift(self, pc: int, w: int, n: int, x: int) -> None:
        imm = w & 0xFF
        simple_shifts = {
            0x08: x << 2,
            0x09: x >> 2,
            0x18: x << 8,
            0x19: x >> 8,
            0x28: x << 16,
            0x29: x >> 16,
        }
        if imm in simple_shifts:
            self._put(n, simple_shifts[imm])
        elif imm == 0x00:
            self.t = x >> 31
            self._put(n, x << 1)
        elif imm == 0x04:
            self.t = x >> 31
            self._put(n, (x << 1) | self.t)
        elif imm == 0x21:
            self.t = x & 1
            self._put(n, sext(x, 32) >> 1)
        elif imm == 0x24:
            carry = self.t
            self.t = x >> 31
            self._put(n, (x << 1) | carry)
        elif imm == 0x25:
            carry = self.t
            self.t = x & 1
            self._put(n, (x >> 1) | (carry << 31))
        else:
            raise AssertionError(f"{pc:#010x}: opcode {w:04x}")

    def _exec_4(self, pc: int, w: int, n: int) -> tuple[bool, int] | None:
        x, imm = self.r[n], w & 0xFF
        if imm == 0x0B:
            self.pr = pc + 4
            return True, x
        if imm == 0x2B:
            return True, x
        sys_push = {0x02: self.mach, 0x12: self.macl, 0x22: self.pr, 0x13: self.gbr}
        if imm in sys_push:
            self._put(n, x - 4)
            self._write(self.r[n], 4, sys_push[imm], pc)
        elif imm in _SYS_POP_ATTRS:
            value = self._read(x, 4, pc)
            self._put(n, x + 4)
            setattr(self, _SYS_POP_ATTRS[imm], value)
        elif imm == 0x1E:
            self.gbr = x
        elif imm == 0x15:
            self.t = int(sext(x, 32) > 0)
        else:
            self._exec_4_shift(pc, w, n, x)
        return None

    def _exec_6(self, pc: int, w: int, n: int, m: int) -> None:
        x, low = self.r[m], w & 0xF
        unary = {
            0x3: x,
            0x7: ~x,
            0x9: (x << 16) | (x >> 16),
            0xC: x & 0xFF,
            0xD: x & 0xFFFF,
            0xE: sext(x, 8),
        }
        if low in (0x0, 0x1, 0x2):
            size = 1 << low
            self._put(n, sext(self._read(x, size, pc), 8 * size))
        elif low in (0x4, 0x6):
            size = 1 << (low - 0x4)
            value = sext(self._read(x, size, pc), 8 * size)
            if n != m:
                self._put(m, x + size)
            self._put(n, value)
        elif low in unary:
            self._put(n, unary[low])
        else:
            raise AssertionError(f"{pc:#010x}: opcode {w:04x}")

    def _exec_8(self, pc: int, w: int, n: int, m: int) -> tuple[bool, int] | None:
        low, imm = w & 0xF, w & 0xFF
        if n in (0x0, 0x1):
            size = 1 << n
            self._write(self.r[m] + low * size, size, self.r[0], pc)
        elif n in (0x4, 0x5):
            size = 1 << (n - 0x4)
            self._put(0, sext(self._read(self.r[m] + low * size, size, pc), 8 * size))
        elif n == 0x8:
            self.t = int(self.r[0] == (sext(imm, 8) & MASK))
        elif n in (0x9, 0xB, 0xD, 0xF):
            taken = self.t == (1 if n in (0x9, 0xD) else 0)
            target = (pc + 4 + sext(imm, 8) * 2) & MASK
            if n in (0x9, 0xB):
                return (False, target) if taken else None
            return True, target if taken else pc + 4
        else:
            raise AssertionError(f"{pc:#010x}: opcode {w:04x}")
        return None

    def _exec_c(self, pc: int, w: int, n: int) -> None:
        imm = w & 0xFF
        if n in (0x0, 0x1, 0x2):
            size = 1 << n
            self._write(self.gbr + imm * size, size, self.r[0], pc)
        elif n in (0x4, 0x6):
            size = 1 << (n - 0x4)
            self._put(0, sext(self._read(self.gbr + imm * size, size, pc), 8 * size))
        elif n == 0x8:
            self.t = int((self.r[0] & imm) == 0)
        elif n in _BITWISE_OPS:
            self._put(0, _BITWISE_OPS[n](self.r[0], imm))
        elif n == 0xC:
            self.t = int((self._read(self.gbr + self.r[0], 1, pc) & imm) == 0)
        elif n == 0xD:
            address = self.gbr + self.r[0]
            self._write(address, 1, self._read(address, 1, pc) & imm, pc)
        else:
            raise AssertionError(f"{pc:#010x}: opcode {w:04x}")

    def _exec_simple(self, top: int, pc: int, w: int, n: int, m: int) -> tuple[bool, int] | None:
        low, imm = w & 0xF, w & 0xFF
        if top == 0x1:
            self._write(self.r[n] + low * 4, 4, self.r[m], pc)
        elif top == 0x5:
            self._put(n, self._read(self.r[m] + low * 4, 4, pc))
        elif top == 0x7:
            self._put(n, self.r[n] + sext(imm, 8))
        elif top == 0x9:
            self._put(n, sext(self._read(pc + 4 + imm * 2, 2, pc), 16))
        elif top == 0xA:
            return True, (pc + 4 + sext(w & 0xFFF, 12) * 2) & MASK
        elif top == 0xB:
            self.pr = pc + 4
            return True, (pc + 4 + sext(w & 0xFFF, 12) * 2) & MASK
        elif top == 0xD:
            self._put(n, self._read((pc & ~3) + 4 + imm * 4, 4, pc))
        elif top == 0xE:
            self._put(n, sext(imm, 8))
        else:
            raise AssertionError(f"{pc:#010x}: opcode {w:04x}")
        return None

    def _execute(self, pc: int, w: int) -> tuple[bool, int] | None:
        top, n, m = w >> 12, (w >> 8) & 0xF, (w >> 4) & 0xF
        result: tuple[bool, int] | None = None
        if top == 0x0:
            result = self._exec_0(pc, w, n, m)
        elif top == 0x2:
            self._exec_2(pc, w, n, m)
        elif top == 0x3:
            self._exec_3(pc, w, n, m)
        elif top == 0x4:
            result = self._exec_4(pc, w, n)
        elif top == 0x6:
            self._exec_6(pc, w, n, m)
        elif top == 0x8:
            result = self._exec_8(pc, w, n, m)
        elif top == 0xC:
            self._exec_c(pc, w, n)
        else:
            result = self._exec_simple(top, pc, w, n, m)
        return result
