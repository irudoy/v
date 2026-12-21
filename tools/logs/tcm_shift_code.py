"""ROM bytecode verification and address extraction for the JK08A TCM interface path."""

from __future__ import annotations

from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
STOCK_ROM = ROOT / "rom-images" / "23710-JK08A" / "1JK08A-20260726-stock.bin"
# The periodic task of the path and the hold decrement run once per 10.24 ms
# scheduler pass (defs/analysis/can/JK08A.can.md).
SCHEDULER_PASS_S = 0.01024
IDLE_CODE_INDEX = 15

# Exact instruction windows of the TCM interface path, as address and opcodes.
CODE_WINDOWS = (
    # FUN_000C47EA: 0x174 payload at frame buffer + 0x70, words A and B into
    # the field block, byte 4 bits 5..7 into field block + 0x6A.
    (
        0xC47F4,
        (
            "d474 da77 6243 7270 6620 6243 7270 dc6f 656c 9671 4508 dd73 4508 2569 "
            "6643 7670 8461 660c 9069 4609 4609 666c 356c 0a55"
        ),
    ),
    (
        0xC4824,
        (
            "e60f 8421 4618 656d c90f 6203 4218 2259 6523 6243 7270 8422 6243 7270 "
            "660c 9055 356c d665 0a55"
        ),
    ),
    (0xC49EC, "6243 7270 8424 6243 7270 600c 4009 4009 4001 c907 6603 e06a 0a64"),
    # FUN_0007724C: status 3 ORs 0x18 into GBR + 7; words A and B become
    # min(5 * word - 4000, 0x7FFF) at limit block + 0xF4 and + 0xF6.
    (0x77254, "d07f 401e d17f e06a 041c c407 644c 6c03 c400 6e03 6043 8803 8b05 60c3 cb18 c007"),
    (
        0x772B4,
        (
            "9069 9269 0d1d 9768 6ddd 66d3 4608 36dc 362c 3677 8b00 6673 d463 e0f4 "
            "600c 925b 0465 905b 051d 655d 6653 4608 365c 362c 3677 8b00 6673 e0f6 "
            "d55c 600c 0465"
        ),
    ),
    # FUN_00020DFE: block copier 0x22558 copies r0 bytes from @r2 to @r1.
    (0x20EEA, "db82"),
    (0x20FB2, "d17a"),
    (0x20FC8, "e041 d277 4b0b 4008"),
    (0x21066, "d173"),
    (0x21094, "d271 4b0b e00c"),
    (0x22558, "2f26 2f36 2f46 8800 8912 6423 340c 6024 2100"),
    # FUN_0002040C: every tenth invocation decrements each nonzero byte of the
    # 195-byte block that holds the hold byte.
    (0x20596, "9855 6082 7001 880a 8d02 2802 a182 0009"),
    (
        0x205F2,
        (
            "d51d e4c3 644c 6253 324c 3522 8d0c 6653 6260 2228 8903 6260 72ff 622c "
            "2620 7601 6253 324c 3622 8bf3"
        ),
    ),
    # Selection of FUN_00077892 and the tail call of FUN_000777FA.
    (0x77364, "d640 6060 c801 8b0c d63f 6060 c880 8b03 b28d 0009"),
    (0x77386, "a238 4f26"),
    # FUN_00077892: neutralizer bit 1, hold byte, request-select bit 3.
    (0x778AE, "d91f"),
    (0x778B2, "dd1a"),
    (
        0x7799E,
        (
            "d676 8097 8467 c810 8919 d574 6650 8451 3600 8914 8497 c840 8b11 d671 "
            "60e3 cb02 d86d 6260 e4ff d66f 644c 8096 e04c 0624 9088 0e8c 6eec 3e43 "
            "8908 a005 7e01 60e3 c9fd 8096 ee00 d863 907c 08e4"
        ),
    ),
    (0x779EA, "8496 c902 2008 8f08 6a03 d663 e04c 026c 2228 8b02 60c3 a002 c9f7 60c3 cb08 80d1"),
    # FUN_00077892: cap of the gear-indexed target at the throttle-limit scalar.
    (0x77AC0, "d23a 6621 666d 3066 8f01 6403 6463"),
    # FUN_00077892: shift-code floor of the neutralized passes.
    (
        0x77A0A,
        (
            "e0ae dc5e 600c e50f 06cc 666c 3657 8b00 e60f d25b 646c 8421 c904 2008 "
            "8f06 80f4 d259 d559 8521 6251 3026 8916 d558 6043 6eec 025c 622c 3e27 "
            "890f 2aa8 890d e010 d654 2b0b e058 4400 0db4 6043 066d e480 9043 4418 "
            "364c a009 0865 60b3 c9ef 6b03 e058 0db4 e280 9038 4218 0825"
        ),
    ),
    # FUN_00077892: candidate 0xFFFF4162 with and without the neutralizer.
    (0x77B24, "2aa8 8f02 0825 a0fb 0009"),
    (
        0x77CE6,
        (
            "905b 068d 3e63 8b00 66e3 d73b 857a 3607 8d01 6203 6263 6523 d239 6020 "
            "c801 8908 e0f6 600c 02cd 3527 8b02 6523 a001 1f24 1f54 e480 4418 3543 "
            "890a a009 6543 903d 058d e0f6 600c 06cd 3657 8900 6563 d72a 6aac e03e "
            "2aa8 8d06 0755"
        ),
    ),
    # FUN_000777FA: request bounds while the request-select bit is set.
    (0x777FE, "d144"),
    (
        0x77818,
        (
            "d23f d440 6020 c901 6603 8441 c808 8913 2668 8903 d53c e03e a002 0d5d "
            "9026 0d1d 9025 d539 071d e03e 065d 3677 8900 6763"
        ),
    ),
    (0x77864, "9011 01d5 9010 0175"),
    # FUN_00079030: lower bound by maximum, upper bound by minimum, and the
    # store of the shared request.
    (0x7912A, "d241 6920"),
    (0x79148, "d137 0355 9060 051d 3d53 8b00 65d3 d334 655f 905a 023d 3527 8b00 6523"),
    (0x7919E, "6093 c801 8904 d31f 9036 03d5 a003 0009 d31d 9031 0375"),
    # FUN_000C4ACE: 0x177 payload at frame buffer + 0x66, byte 4 to limit
    # block + 0xC0, byte 5 to limit block + 0xAE as 15 or bits 3..6.
    (0xC4ADE, "db70"),
    (
        0xC4C5E,
        (
            "d316 c90f 6603 e084 600c 0264 62b3 7266 8424 62b3 7266 6603 e0c0 600c "
            "0364 8425 600c 4009 4001 c810 8927 d30b e0ae e20f 600c 0324"
        ),
    ),
    (0xC4CD8, "7b66 d37d 84b5 600c 4009 4001 c90f 6603 e0ae 600c 0364"),
    # FUN_0006425A: latched byte 4 into 0xFFFF3373 under ROM option bit 4.
    (0x64266, "d613 6060 c810 8926 d612 e0c0 600c a02c 026c"),
    (0x642D0, "d66e 9001 a001 0009 0a7b a0ad 0624"),
)
SCALAR_LOAD = 0x77AC0
LATCH_BYTES = 65 << 2
STATUS_LATCH_BYTES = 12
HOLD_BLOCK_BYTES = 0xC3


class Hex(int):
    """An address printed as a hexadecimal TOML integer."""

    def __str__(self) -> str:
        return f"0x{int(self):X}"


def _u16(data: bytes | bytearray, address: int) -> int:
    return int.from_bytes(data[address : address + 2], "big")


def _pc_literal(data: bytes | bytearray, address: int) -> int:
    """The 32-bit literal that mov.l @(disp,pc) at `address` loads."""
    opcode = _u16(data, address)
    if opcode >> 12 != 0xD:
        raise ValueError(f"0x{address:05X}: 0x{opcode:04X} is not mov.l @(disp,pc)")
    literal = ((address + 4) & ~3) + (opcode & 0xFF) * 4
    return int.from_bytes(data[literal : literal + 4], "big")


def _pc_word(data: bytes | bytearray, address: int) -> int:
    """The sign-extended word that mov.w @(disp,pc) at `address` loads."""
    opcode = _u16(data, address)
    if opcode >> 12 != 0x9:
        raise ValueError(f"0x{address:05X}: 0x{opcode:04X} is not mov.w @(disp,pc)")
    value = _u16(data, address + 4 + (opcode & 0xFF) * 2)
    return value - 0x10000 if value & 0x8000 else value


def _same(label: str, *values: int) -> int:
    if len(set(values)) != 1:
        raise ValueError(f"{label}: inconsistent values {[hex(value) for value in values]}")
    return values[0]


def interface_code(data: bytes) -> dict[str, Any]:
    """Check the TCM interface path in a JK08A ROM and derive its addresses.

    Every value comes from a literal, displacement, or table that one of the
    checked instruction windows reads; a byte that differs from CODE_WINDOWS
    raises ValueError.
    """
    for address, expected in CODE_WINDOWS:
        count = len(expected.split())
        found = " ".join(f"{_u16(data, address + 2 * k):04x}" for k in range(count))
        if found != expected:
            raise ValueError(f"0x{address:05X}: expected {expected}, found {found}")
    if _pc_literal(data, 0x20EEA) != 0x22558:
        raise ValueError("FUN_00020DFE does not copy through block copier 0x22558")
    fields = _same("field block", _pc_literal(data, 0xC47F6), _pc_literal(data, 0x77258))
    word_offsets = (
        _same("word A offset", _pc_word(data, 0xC4818), _pc_word(data, 0x772B4)),
        _same("word B offset", _pc_word(data, 0xC4842), _pc_word(data, 0x772D6)),
    )
    _same("frame buffer", _pc_literal(data, 0xC47F4), _pc_literal(data, 0xC4ADE))
    flags = _same("status flags", _pc_literal(data, 0x77254), _pc_literal(data, 0x21094))
    flag_latches = _same("status latches", _pc_literal(data, 0x21066), _pc_literal(data, 0x7799E))
    limits = _same(
        "limit block",
        _pc_literal(data, 0x772CC),
        _pc_literal(data, 0x20FCA),
        _pc_literal(data, 0xC4C5E),
        _pc_literal(data, 0xC4C88),
        _pc_literal(data, 0xC4CDA),
    )
    latches = _same(
        "latch block",
        _pc_literal(data, 0x20FB2),
        _pc_literal(data, 0x77A0C),
        _pc_literal(data, 0x6426E),
    )
    transmission = _same(
        "transmission block",
        _pc_literal(data, 0x779BE),
        _pc_literal(data, 0x779E4),
        _pc_literal(data, 0x777FE),
        _pc_literal(data, 0x79148),
        _pc_literal(data, 0x79156),
        _pc_literal(data, 0x642D0),
    )
    selectors = _same("selector bytes", _pc_literal(data, 0x778B2), _pc_literal(data, 0x7781A))
    bounds = _same(
        "bound block",
        _pc_literal(data, 0x77CF0),
        _pc_literal(data, 0x77D34),
        _pc_literal(data, 0x7782C),
        _pc_literal(data, 0x7783A),
    )
    hold_block = _same("hold block", _pc_literal(data, 0x779C4), _pc_literal(data, 0x205F2))
    implementation = _same("implementation", _pc_literal(data, 0x7912A), _pc_literal(data, 0x77364))

    def latch_of(address: int) -> int:
        if not limits <= address < limits + LATCH_BYTES:
            raise ValueError(f"0x{address:08X} lies outside the latched block")
        return latches + address - limits

    # The immediates below are part of the checked windows.
    word_b_limit = limits + 0xF6
    shift_code_field = limits + 0xAE
    reduction_field = limits + 0xC0
    hold_byte = hold_block + 76
    if not hold_block <= hold_byte < hold_block + HOLD_BLOCK_BYTES:
        raise ValueError("the hold byte lies outside the decremented block")
    floor_word = _same(
        "floor word",
        *(transmission + _pc_word(data, address) for address in (0x77A5A, 0x77A70, 0x77CE6)),
    )
    options = {
        "hold": _pc_literal(data, 0x779B8),
        "word_b_term": _pc_literal(data, 0x77CFE),
        "bounds": _pc_literal(data, 0x77818),
        "reduction_copy": _pc_literal(data, 0x64266),
        "implementation": implementation,
        "alternate": _pc_literal(data, 0x7736C),
    }
    floor_gate_limit = _pc_literal(data, 0x77A2C)
    floor_table = _pc_literal(data, 0x77A4A)
    floor_passes_table = _pc_literal(data, 0x77A36)
    states = _pc_literal(data, 0x778AE)
    return {
        "code_status_field": Hex(fields + 0x6A),
        "code_word_fields": [Hex(fields + offset) for offset in word_offsets],
        "code_word_offset": _same("word offset", _pc_word(data, 0x772B6), _pc_word(data, 0x772D2)),
        "code_word_cap": _pc_word(data, 0x772BA),
        "code_word_limits": [Hex(limits + 0xF4), Hex(word_b_limit)],
        "code_status_flags": Hex(flags + 7),
        "code_status_set_mask": Hex(0x18),
        "code_status_latch": Hex(flag_latches + 7),
        "code_status_latch_copy": [Hex(flags), Hex(flag_latches), STATUS_LATCH_BYTES],
        "code_latch_copy": [Hex(limits), Hex(latches), LATCH_BYTES],
        "code_word_b_latch": Hex(latch_of(word_b_limit)),
        "code_gears": [Hex(_pc_literal(data, 0x779A8)), Hex(_pc_literal(data, 0x779A8) + 1)],
        "code_neutralizer": Hex(states + 6),
        "code_inhibit": Hex(states + 7),
        "code_hold_byte": Hex(hold_byte),
        "code_hold_block": [Hex(hold_block), HOLD_BLOCK_BYTES],
        "code_hold_passes": data[options["hold"]],
        "code_hold_s": round(data[options["hold"]] * SCHEDULER_PASS_S, 4),
        "code_floor_counter": Hex(transmission + _pc_word(data, 0x779CE)),
        "code_request_select": Hex(selectors + 1),
        "code_shift_code_field": Hex(shift_code_field),
        "code_shift_code_latch": Hex(latch_of(shift_code_field)),
        "code_floor_gate": [
            Hex(_pc_literal(data, 0x77A1C) + 1),
            Hex(_pc_literal(data, 0x77A2A) + 2),
        ],
        "code_floor_gate_limit": [Hex(floor_gate_limit), _u16(data, floor_gate_limit)],
        "code_floor_table": Hex(floor_table),
        "code_floor_values": [_u16(data, floor_table + 2 * k) - 0x8000 for k in range(16)],
        "code_floor_passes_table": Hex(floor_passes_table),
        "code_floor_passes": list(data[floor_passes_table : floor_passes_table + 16]),
        "code_floor_word": Hex(floor_word),
        "code_candidate": Hex(bounds + 62),
        "code_candidate_limit": Hex(bounds + 20),
        "code_candidate_other": Hex(transmission + _pc_word(data, 0x77D24)),
        "code_request_bounds": [
            Hex(
                _same(
                    "upper bound", *(transmission + _pc_word(data, a) for a in (0x77864, 0x7915A))
                )
            ),
            Hex(
                _same(
                    "lower bound", *(transmission + _pc_word(data, a) for a in (0x77868, 0x7914C))
                )
            ),
        ],
        "code_lower_bound_other": Hex(transmission + _pc_word(data, 0x77838)),
        "code_shared_request": Hex(_pc_literal(data, 0x791AE) + _pc_word(data, 0x791B0)),
        "code_reduction_field": Hex(reduction_field),
        "code_reduction_latch": Hex(latch_of(reduction_field)),
        "code_reduction_copy": Hex(transmission + _pc_word(data, 0x642D2)),
        "code_options": [Hex(address) for address in options.values()],
        "code_option_values": [Hex(data[address]) for address in options.values()],
        "code_path_selected": not data[implementation] & 0x01
        and not data[options["alternate"]] & 0x80,
        "code_word_b_term_enabled": bool(data[options["word_b_term"]] & 0x01),
        "code_bounds_enabled": bool(data[options["bounds"]] & 0x01),
        "code_reduction_copy_enabled": bool(data[options["reduction_copy"]] & 0x10),
    }


def shift_code_index(byte5: int) -> int:
    """The 0x177 byte 5 code index of FUN_000C4ACE: 15 for bit 7, else bits 3..6."""
    return IDLE_CODE_INDEX if byte5 & 0x80 else (byte5 >> 3) & 0x0F
