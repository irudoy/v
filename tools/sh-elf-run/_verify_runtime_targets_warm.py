"""Stock warm-reinit binding and PC-trace checks for relocated runtime targets."""

from __future__ import annotations

from typing import TYPE_CHECKING

from _verify_runtime_targets_fixture import POP_PR_RETURN_STUB, VerificationError, WarmBinding

if TYPE_CHECKING:
    from collections.abc import Sequence

    from patches import runtime_targets
    from patches.map_switching import map_switching_layout

TraceRecord = tuple[int, int, int]


def _verify_shared_warm_pointer(
    target: runtime_targets.RuntimeTarget,
    composed_image: bytes | bytearray,
    map_image: bytes | bytearray | None,
    hook: map_switching_layout.Hook,
    wrappers: tuple[int, int],
) -> None:
    stock = target.stock_image.data
    map_wrap, can_wrap = wrappers
    cell = hook.address
    if int.from_bytes(stock[cell : cell + 4], "big") != hook.stock:
        raise VerificationError(f"{target.rom}: stock shared pointer at {cell:#x} differs")
    if int.from_bytes(composed_image[cell : cell + 4], "big") != can_wrap:
        raise VerificationError(
            f"{target.rom}: composed shared pointer at {cell:#x} "
            f"differs from CAN wrapper {can_wrap:#x}"
        )
    if map_image is not None and int.from_bytes(map_image[cell : cell + 4], "big") != map_wrap:
        raise VerificationError(
            f"{target.rom}: map-stage shared pointer at {cell:#x} "
            f"differs from map wrapper {map_wrap:#x}"
        )


def _shared_warm_binding(
    target: runtime_targets.RuntimeTarget,
    composed_image: bytes | bytearray,
    map_image: bytes | bytearray | None,
    hook: map_switching_layout.Hook,
    addrs: tuple[int, int, int],
) -> WarmBinding:
    stock = target.stock_image.data
    warm_return, map_wrap, can_wrap = addrs
    warm_call = warm_return - 4
    if stock[warm_call : warm_call + 4] != composed_image[warm_call : warm_call + 4]:
        raise VerificationError(
            f"{target.rom}: composed image alters stock warm BSR at {warm_call:#x}"
        )
    bsr_word = int.from_bytes(stock[warm_call : warm_call + 2], "big")
    nop_word = int.from_bytes(stock[warm_call + 2 : warm_call + 4], "big")
    if (bsr_word & 0xF000) != 0xB000 or nop_word != 0x0009:
        raise VerificationError(
            f"{target.rom}: unexpected warm call opcode {bsr_word:04x}/{nop_word:04x} "
            f"at {warm_call:#x}"
        )
    disp = bsr_word & 0x0FFF
    if disp & 0x0800:
        disp -= 0x1000
    trampoline = warm_call + 4 + disp * 2
    if stock[trampoline : trampoline + 6] != composed_image[trampoline : trampoline + 6]:
        raise VerificationError(
            f"{target.rom}: composed image alters warm trampoline at {trampoline:#x}"
        )
    mov_word = int.from_bytes(stock[trampoline : trampoline + 2], "big")
    jmp_word = int.from_bytes(stock[trampoline + 2 : trampoline + 4], "big")
    tramp_nop = int.from_bytes(stock[trampoline + 4 : trampoline + 6], "big")
    if (mov_word & 0xFF00) != 0xD200 or jmp_word != 0x422B or tramp_nop != 0x0009:
        raise VerificationError(f"{target.rom}: unexpected warm trampoline at {trampoline:#x}")
    cell = ((trampoline + 4) & ~3) + (mov_word & 0xFF) * 4
    if cell != hook.address:
        raise VerificationError(
            f"{target.rom}: warm trampoline loads {cell:#x}, expected shared hook {hook.address:#x}"
        )
    _verify_shared_warm_pointer(target, composed_image, map_image, hook, (map_wrap, can_wrap))
    return WarmBinding(
        shared=True,
        entry=warm_call,
        call=warm_call,
        return_pc=warm_return,
        trampoline=trampoline,
        cell=cell,
        stock_callee=hook.stock,
        can_wrapper=can_wrap,
        map_wrapper=map_wrap,
    )


def _separate_warm_binding(
    target: runtime_targets.RuntimeTarget,
    composed_image: bytes | bytearray,
    map_image: bytes | bytearray | None,
    hook: map_switching_layout.Hook,
    addrs: tuple[int, int, int],
) -> WarmBinding:
    stock = target.stock_image.data
    warm_return, map_wrap, can_wrap = addrs
    warm_call = warm_return - 4
    warm_entry = warm_call - 2
    if stock[warm_entry : warm_entry + 6] != composed_image[warm_entry : warm_entry + 6]:
        raise VerificationError(
            f"{target.rom}: composed image alters stock warm load/JSR at {warm_entry:#x}"
        )
    mov_word = int.from_bytes(stock[warm_entry : warm_entry + 2], "big")
    jsr_word = int.from_bytes(stock[warm_call : warm_call + 2], "big")
    nop_word = int.from_bytes(stock[warm_call + 2 : warm_call + 4], "big")
    if (mov_word & 0xFF00) != 0xD100 or jsr_word != 0x410B or nop_word != 0x0009:
        raise VerificationError(f"{target.rom}: unexpected SH7059 warm sequence at {warm_entry:#x}")
    cell = ((warm_entry + 4) & ~3) + (mov_word & 0xFF) * 4
    if cell == hook.address:
        raise VerificationError(
            f"{target.rom}: separate SH7059 warm pointer aliases cold hook {hook.address:#x}"
        )
    stock_ptr = int.from_bytes(stock[cell : cell + 4], "big")
    comp_ptr = int.from_bytes(composed_image[cell : cell + 4], "big")
    if stock_ptr != hook.stock or comp_ptr != hook.stock:
        raise VerificationError(
            f"{target.rom}: SH7059 warm pointer at {cell:#x} differs: "
            f"stock={stock_ptr:#x} composed={comp_ptr:#x} expected={hook.stock:#x}"
        )
    if map_image is not None and int.from_bytes(map_image[cell : cell + 4], "big") != hook.stock:
        raise VerificationError(
            f"{target.rom}: SH7059 map-stage warm pointer at {cell:#x} differs from stock"
        )
    return WarmBinding(
        shared=False,
        entry=warm_entry,
        call=warm_call,
        return_pc=warm_return,
        trampoline=None,
        cell=cell,
        stock_callee=hook.stock,
        can_wrapper=can_wrap,
        map_wrapper=map_wrap,
    )


def _stock_warm_binding(
    target: runtime_targets.RuntimeTarget,
    composed_image: bytes | bytearray,
    map_image: bytes | bytearray | None = None,
) -> WarmBinding | None:
    """Validate and describe the stock warm-reinit call window for a relocated ROM."""
    ee = target.map_layout.eeprom_persistence
    if ee is None or ee.startup_warm_return_pc is None or ee.startup_warm_return_pc == 0:
        return None
    stock = target.stock_image.data
    hook = next(item for item in target.map_layout.hooks if item.key == "startup_initializer")
    map_wrap = target.map_layout.code_region_by_key["startup_wrapper"].entry
    can_wrap = (
        target.telemetry_layout.code_region_by_key["startup_wrapper"].entry
        if target.telemetry_layout is not None
        else map_wrap
    )
    warm_return = ee.startup_warm_return_pc
    if (
        stock[warm_return : warm_return + len(POP_PR_RETURN_STUB)]
        != composed_image[warm_return : warm_return + len(POP_PR_RETURN_STUB)]
    ):
        raise VerificationError(
            f"{target.rom}: composed image alters warm return boundary at {warm_return:#x}"
        )
    addrs = (warm_return, map_wrap, can_wrap)
    if ee.startup_shared_pointer:
        return _shared_warm_binding(target, composed_image, map_image, hook, addrs)
    return _separate_warm_binding(target, composed_image, map_image, hook, addrs)


def _extract_warm_windows(
    records: Sequence[TraceRecord],
    rom: str,
    entry_pc: int,
    ret_pc: int,
) -> list[Sequence[TraceRecord]]:
    windows: list[Sequence[TraceRecord]] = []
    idx = 0
    while idx < len(records):
        if records[idx][0] == entry_pc and not records[idx][2]:
            end = idx + 1
            while end < len(records) and not (records[end][0] == ret_pc and not records[end][2]):
                end += 1
            if end + 2 >= len(records):
                raise VerificationError(
                    f"{rom}: stock warm window starting at {entry_pc:#010x} "
                    f"never completed return boundary {ret_pc:#010x}"
                )
            windows.append(records[idx : end + 3])
            idx = end + 3
        else:
            idx += 1
    if not windows:
        raise VerificationError(f"uncovered stock warm entry {entry_pc:#010x}")
    return windows


def _classify_shared_warm_window(
    rom: str,
    pcs: list[int],
    warm: WarmBinding,
) -> str:
    after_tramp = pcs[5]
    can_wrap = warm["can_wrapper"]
    map_wrap = warm["map_wrapper"]
    if can_wrap != map_wrap and after_tramp == can_wrap:
        if (
            pcs.count(can_wrap) != 1
            or pcs.count(map_wrap) != 1
            or pcs.index(can_wrap) >= pcs.index(map_wrap)
        ):
            raise VerificationError(
                f"{rom}: CAN-wrapped warm window did not chain once CAN -> Map startup"
            )
        return "can"
    if after_tramp == map_wrap:
        if (can_wrap != map_wrap and can_wrap in pcs) or pcs.count(map_wrap) != 1:
            raise VerificationError(
                f"{rom}: direct warm window unexpectedly entered CAN wrapper "
                "or repeated map wrapper"
            )
        return "direct"
    raise VerificationError(
        f"{rom}: stock warm trampoline jumped to unexpected target {after_tramp:#010x}"
    )


def _validate_shared_warm_window(
    window: Sequence[TraceRecord],
    target: runtime_targets.RuntimeTarget,
    warm: WarmBinding,
    expected_ret_edge: list[TraceRecord],
    tramp: int,
) -> str:
    code = target.map_layout.code_region_by_key
    limiter_entry = code["limiter_commit"].entry
    forbidden_entries = {
        code["cruise_free_startup_init"].entry,
        code["eeprom_boot_restore"].entry,
        code["eeprom_task_wrapper"].entry,
    }
    call_pc = warm["call"]
    stock_callee = warm["stock_callee"]
    if list(window[-3:]) != expected_ret_edge:
        raise VerificationError(f"{target.rom}: stock warm return boundary edge differs")
    pcs = [pc for pc, _word, _delay in window]
    if pcs[:5] != [call_pc, call_pc + 2, tramp, tramp + 2, tramp + 4]:
        raise VerificationError(
            f"{target.rom}: stock warm prefix differs: {[hex(p) for p in pcs[:5]]}"
        )
    if set(pcs) & forbidden_entries:
        bad = sorted(hex(p) for p in set(pcs) & forbidden_entries)
        raise VerificationError(
            f"{target.rom}: stock warm window entered cold/periodic code: {bad}"
        )
    if pcs.count(stock_callee) != 1 or pcs.count(limiter_entry) != 1:
        raise VerificationError(
            f"{target.rom}: stock warm window call counts differ "
            f"(stock={pcs.count(stock_callee)}, limiter={pcs.count(limiter_entry)})"
        )
    if pcs.index(stock_callee) >= pcs.index(limiter_entry):
        raise VerificationError(
            f"{target.rom}: stock warm window called limiter_commit before stock initializer"
        )
    return _classify_shared_warm_window(target.rom, pcs, warm)


def _require_shared_warm_windows(
    windows: Sequence[Sequence[TraceRecord]],
    target: runtime_targets.RuntimeTarget,
    warm: WarmBinding,
    expected_ret_edge: list[TraceRecord],
) -> None:
    if len(windows) != 2:
        raise VerificationError(
            f"{target.rom}: expected 2 SH7058 stock warm windows (CAN + direct), got {len(windows)}"
        )
    tramp = warm["trampoline"]
    if tramp is None:
        raise VerificationError(f"{target.rom}: shared warm binding lacks trampoline address")
    routes = {
        _validate_shared_warm_window(window, target, warm, expected_ret_edge, tramp)
        for window in windows
    }
    if warm["can_wrapper"] != warm["map_wrapper"]:
        if routes != {"can", "direct"}:
            raise VerificationError(
                f"{target.rom}: stock warm trace missing route "
                f"(can={'can' in routes}, direct={'direct' in routes})"
            )
    elif "direct" not in routes:
        raise VerificationError(f"{target.rom}: stock warm trace missing direct route")


def _require_stock_warm_trace(
    records: Sequence[TraceRecord],
    target: runtime_targets.RuntimeTarget,
    warm: WarmBinding | None,
) -> None:
    """Require ordered PC trace execution of the stock warm-reinit call window."""
    if warm is None:
        return
    entry_pc = warm["entry"]
    call_pc = warm["call"]
    ret_pc = warm["return_pc"]
    stock_callee = warm["stock_callee"]
    windows = _extract_warm_windows(records, target.rom, entry_pc, ret_pc)
    expected_ret_edge: list[TraceRecord] = [
        (ret_pc, 0x4F26, 0),
        (ret_pc + 2, 0x000B, 0),
        (ret_pc + 4, 0x0009, 1),
    ]
    if warm["shared"]:
        _require_shared_warm_windows(windows, target, warm, expected_ret_edge)
        return
    if len(windows) != 1:
        raise VerificationError(
            f"{target.rom}: expected 1 SH7059 stock warm bypass window, got {len(windows)}"
        )
    window = windows[0]
    expected_bypass = [
        (entry_pc, 0),
        (call_pc, 0),
        (call_pc + 2, 1),
        (stock_callee, 0),
        (stock_callee + 2, 1),
        (ret_pc, 0),
        (ret_pc + 2, 0),
        (ret_pc + 4, 1),
    ]
    actual_bypass = [(pc, delay) for pc, _word, delay in window]
    if actual_bypass != expected_bypass or list(window[-3:]) != expected_ret_edge:
        raise VerificationError(
            f"{target.rom}: SH7059 stock warm bypass trace differs: {actual_bypass}"
        )
