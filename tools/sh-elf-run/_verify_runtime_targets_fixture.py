"""Fixture building, stage assembly, and harness rendering for runtime targets."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypedDict

import verify_can_telemetry as can_verifier
import verify_map_switching as base_verifier

from patches import runtime_targets
from patches.can_telemetry import can_telemetry_compose
from patches.map_switching import map_switching_compose
from tools.mapkit import vq37_native_fuel_cut

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from patches.map_switching import map_switching_assembly, map_switching_layout

TOOL_DIR = Path(__file__).resolve().parent


class WarmBinding(TypedDict):
    shared: bool
    entry: int
    call: int
    return_pc: int
    trampoline: int | None
    cell: int
    stock_callee: int
    can_wrapper: int
    map_wrapper: int


class _StockHookLike(Protocol):
    @property
    def stock(self) -> int: ...


class _SpanLike(Protocol):
    @property
    def start(self) -> int: ...

    @property
    def size(self) -> int: ...


class _StageUnitLike(Protocol):
    @property
    def key(self) -> str: ...

    @property
    def source(self) -> str: ...

    @property
    def span(self) -> _SpanLike: ...

    @property
    def fill(self) -> int: ...

    @property
    def expected_sha256(self) -> str: ...


class _StageLayoutLike(Protocol):
    @property
    def rom(self) -> str: ...

    @property
    def assembly_units(self) -> Sequence[_StageUnitLike]: ...

    @property
    def source_text_by_unit(self) -> Mapping[str, str]: ...


@dataclass(frozen=True)
class StageAssembleRequest:
    label: str
    layout: _StageLayoutLike
    parsed_by_unit: Mapping[str, map_switching_assembly.ParsedSource]
    tracked: Mapping[str, bytes]
    build_dir: Path
    verbose: bool = False
    lines: list[str] | None = None


# The map harness names the four SH7059 state-code ignition bases by
# placeholders that no canonical address uses.
IGNITION_STATE_HARNESS_BASES = {
    "ignition_surface_state_3": 0x0000F610,
    "ignition_surface_state_4": 0x0000F710,
    "ignition_surface_state_5": 0x0000F690,
    "ignition_surface_state_6_7": 0x0000F6D0,
}
DUAL_BANK_MMIO_BASE = 0x01020000
DUAL_BANK_MMIO_SIZE = 36864
SH7059_DUAL_BANK_MMIO_SIZE = 40960
SH7059_VARIANTS = frozenset({"sh7059-1nd", "sh7059-1me3b", "sh7059-1ek7a"})
SIMULATOR_MEMORY_ENV_KEYS = (
    "VQ_SH_HIGH_RAM_BASE",
    "VQ_SH_HIGH_RAM_LAYOUT",
    "VQ_SH_M95320_BASE",
    "VQ_SH_M95320_SCI2_BASE",
    "VQ_SH_M95320_CS_ADDR",
    "VQ_SH_M95320_CS_MASK",
)
RETURN_STUB = bytes.fromhex("000b0009")
POP_PR_RETURN_STUB = bytes.fromhex("4f26000b0009")
RETURN_ONE_STUB = bytes.fromhex("e001000b0009")
RTE_STUB = bytes.fromhex("002b0009")
FEEDBACK_SERIALIZER_PREFIX = bytes.fromhex("d103e0b52100000b000900090009")


class VerificationError(RuntimeError):
    """Raised when a relocated target violates its executable contract."""


def _simulator_env(  # noqa: PLR0913
    base_env: Mapping[str, str],
    *,
    trace_file: Path | str | None = None,
    trace_ranges: str | None = None,
    dual_bank_mmio: bool = False,
    sim_layout: str | None = None,
    eeprom_layout: map_switching_layout.EepromPersistenceLayout | None = None,
) -> dict[str, str]:
    """Build a clean simulator environment with all host memory/EEPROM vars scrubbed or pinned."""
    env = dict(base_env)
    for key in SIMULATOR_MEMORY_ENV_KEYS:
        env.pop(key, None)
    if trace_file is not None:
        env["VQ_SH_PC_TRACE_FILE"] = str(trace_file)
        env["VQ_SH_PC_TRACE_FORMAT"] = "v1"
        env["VQ_SH_PC_TRACE_RANGES"] = "" if trace_ranges is None else trace_ranges
    if dual_bank_mmio:
        if eeprom_layout is None:
            raise VerificationError("dual-bank MMIO run requires typed eeprom_persistence layout")
        env["VQ_SH_HIGH_RAM_BASE"] = f"{base_verifier.TEST_RAM_BASE:#x}"
        env["VQ_SH_HIGH_RAM_LAYOUT"] = "" if sim_layout is None else sim_layout
        env["VQ_SH_M95320_BASE"] = f"{base_verifier.M95320_BASE:#x}"
        env["VQ_SH_M95320_SCI2_BASE"] = f"{eeprom_layout.sci2_base_address:#x}"
        env["VQ_SH_M95320_CS_ADDR"] = f"{eeprom_layout.pcdr_address:#x}"
        env["VQ_SH_M95320_CS_MASK"] = f"{eeprom_layout.pcdr_cs_mask:#x}"
    return env


def _first_difference(actual: bytes | bytearray, expected: bytes | bytearray) -> int:
    for index, pair in enumerate(zip(actual, expected, strict=False)):
        if pair[0] != pair[1]:
            return index
    return min(len(actual), len(expected))


def _feedback_serializer_stub(address: int, status_alias: int) -> bytes:
    """Build an aligned simulator-only status-byte serializer stub."""
    literal_address = ((address + 4) & ~3) + 12
    padding_size = literal_address - (address + len(FEEDBACK_SERIALIZER_PREFIX))
    if padding_size not in {0, 2}:
        raise VerificationError(f"serializer stub cannot align its literal at {address:#x}")
    return (
        FEEDBACK_SERIALIZER_PREFIX
        + bytes.fromhex("0009") * (padding_size // 2)
        + status_alias.to_bytes(4, "big")
    )


def _assemble_stage(request: StageAssembleRequest) -> dict[str, bytes]:
    """Assemble rendered target sources and require tracked byte identity."""
    layout = request.layout
    expected_keys = {unit.key for unit in layout.assembly_units}
    if set(request.tracked) != expected_keys:
        raise VerificationError(
            f"{request.label}: tracked unit set differs; "
            f"actual={sorted(request.tracked)} expected={sorted(expected_keys)}"
        )
    source_texts = layout.source_text_by_unit
    assembled: dict[str, bytes] = {}
    for unit in layout.assembly_units:
        blob = base_verifier.assemble_unit(
            unit,
            request.parsed_by_unit[unit.key],
            request.build_dir,
            source_text=source_texts[unit.key],
        )
        expected = request.tracked[unit.key]
        if blob != expected:
            difference = _first_difference(blob, expected)
            raise VerificationError(
                f"{request.label}.{unit.key}: GNU output differs from the tracked "
                f"payload at ROM address {unit.span.start + difference:#x}"
            )
        digest = hashlib.sha256(blob).hexdigest()
        if digest != unit.expected_sha256:
            raise VerificationError(
                f"{request.label}.{unit.key}: GNU SHA-256 is {digest}, "
                f"expected {unit.expected_sha256}"
            )
        if request.verbose:
            line = (
                f"GNU_ASSEMBLY runtime_target={layout.rom} stage={request.label} "
                f"unit={unit.key} bytes={len(blob)} sha256={digest}"
            )
            if request.lines is None:
                print(line)
            else:
                request.lines.append(line)
        assembled[unit.key] = blob
    return assembled


def _compose_and_lock(
    target: runtime_targets.RuntimeTarget,
    locks: runtime_targets.PayloadLocks,
    map_blobs: Mapping[str, bytes],
    can_blobs: Mapping[str, bytes],
) -> tuple[
    map_switching_compose.Composition,
    map_switching_compose.Composition | can_telemetry_compose.Composition,
]:
    """Compose the exact target stages from independently assembled bytes.

    A relocated target carries no Rolling Launch stage, so its lock repeats
    the map stage digest and telemetry composes on the map stage.
    """
    map_result = map_switching_compose.compose(
        layout=target.map_layout,
        image=target.stock_image,
        blobs=map_blobs,
    )
    can_result: map_switching_compose.Composition | can_telemetry_compose.Composition
    if target.telemetry_layout is not None:
        can_result = can_telemetry_compose.compose(
            layout=target.telemetry_layout,
            base=map_result.data,
            blobs=can_blobs,
        )
        can_sha = can_result.sha256
    else:
        can_result = map_result
        can_sha = map_result.sha256
    actual = (map_result.sha256, map_result.sha256, can_sha)
    expected = (
        locks.map_stage_sha256,
        locks.rolling_stage_sha256,
        locks.telemetry_stage_sha256,
    )
    if actual != expected:
        raise VerificationError(
            f"{target.rom}: independently assembled composition differs; "
            f"actual={actual} expected={expected}"
        )
    return map_result, can_result


def _map_stock_stub_keys(target: runtime_targets.RuntimeTarget) -> set[str]:
    profiles = runtime_targets.rom_address_profiles
    if target.map_layout.variant in runtime_targets.VQ37_MAP_VARIANTS:
        map_keys = {
            "selector_host_call",
            "startup_initializer",
            "overrun_cut_lookup",
            "overrun_restore_lookup",
            "fuel_compensation_lookup_startup",
            "fuel_compensation_lookup_runtime",
            "idle_ignition_lookup_pool_1",
            "idle_ignition_lookup_pool_2",
        }
        map_keys.update(
            key
            for key in profiles.MAP_HOOK_KEYS_BY_VARIANT[target.map_layout.variant]
            if key.startswith("ignition_lookup_")
        )
        if target.map_layout.variant in profiles.IGNITION_STATE_MAP_VARIANTS:
            map_keys.add("ignition_state_lookup")
    else:
        map_keys = {
            "selector_host_call",
            "startup_initializer",
            "overrun_cut_lookup",
            "overrun_restore_lookup",
            "ignition_lookup_knock",
            "ignition_lookup_primary_a",
            "ignition_lookup_primary_b",
            "fuel_compensation_lookup_startup",
            "fuel_compensation_lookup_runtime",
            "intake_cvtc_target_lookup",
            "exhaust_cvtc_target_lookup",
            "idle_ignition_lookup",
        }
    if target.map_layout.cruise_free is not None:
        map_keys.update({"stationary_rx_dispatch", "tach_180_serializer", "tach_1f9_serializer"})
    if target.map_layout.eeprom_persistence is not None:
        map_keys.add("eeprom_periodic_task")
    return map_keys


def _add_can_stock_stubs(
    stubs: dict[int, bytes],
    can_hooks: Mapping[str, _StockHookLike],
) -> None:
    stubs[can_hooks["coherent_snapshot_call"].stock] = RETURN_STUB
    stubs[can_hooks["knock_interval_latch"].stock] = RETURN_STUB
    for key in ("hcan1_primary_init", "hcan1_recovery_init"):
        stubs[can_hooks[key].stock] = RETURN_ONE_STUB
    evaluator = can_hooks["knock_margin_latch"].stock
    stubs[evaluator] = bytes(can_verifier.knock_evaluator_stub(evaluator))
    stubs[can_hooks["hcan1_sle1_vector"].stock] = RTE_STUB


def _install_stock_stubs(
    fixture: bytearray,
    target: runtime_targets.RuntimeTarget,
    *,
    dual_bank_mmio: bool = False,
) -> int:
    """Install only target-specific unchanged stock-call simulator stubs."""
    map_hooks = {hook.key: hook for hook in target.map_layout.hooks}
    can_hooks = target.telemetry_layout.hook_by_key if target.telemetry_layout is not None else None
    map_keys = _map_stock_stub_keys(target)
    missing = map_keys - map_hooks.keys()
    if missing:
        raise VerificationError(f"{target.rom}: map layout lacks stock hooks {sorted(missing)}")
    stubs = {map_hooks[key].stock: RETURN_STUB for key in map_keys}
    ee = target.map_layout.eeprom_persistence
    if ee is not None:
        stubs[ee.stock_sci2_acquire] = RETURN_STUB
        stubs[ee.stock_sci2_release] = RETURN_STUB
        if dual_bank_mmio and ee.startup_cold_return_pc is not None and ee.startup_cold_return_pc:
            stubs[ee.startup_cold_return_pc] = POP_PR_RETURN_STUB
        if dual_bank_mmio and ee.startup_warm_return_pc is not None and ee.startup_warm_return_pc:
            stubs[ee.startup_warm_return_pc] = POP_PR_RETURN_STUB
    if can_hooks is not None:
        _add_can_stock_stubs(stubs, can_hooks)

    serializer = map_hooks["cruise_feedback_serializer"].stock
    status_target = (
        target.map_layout.feedback.status_byte_address
        if dual_bank_mmio
        else base_verifier.alias_high_ram(target.map_layout.feedback.status_byte_address)
    )
    stubs[serializer] = _feedback_serializer_stub(serializer, status_target)

    for address, stub in stubs.items():
        end = address + len(stub)
        if address < 0 or end > len(fixture):
            raise VerificationError(f"{target.rom}: stock stub is outside ROM at {address:#x}")
        fixture[address:end] = stub
    return len(stubs)


def _build_p3_map_fixture(
    target: runtime_targets.RuntimeTarget,
    composition: map_switching_compose.Composition | can_telemetry_compose.Composition,
) -> tuple[bytes, int, int]:
    """Build a dual-bank MMIO map-switching fixture with zero RAM literal rewrites."""
    fixture = bytearray(composition.data)
    differentiated = base_verifier.differentiate_map_copies(fixture, target.map_layout)
    stubs = _install_stock_stubs(fixture, target, dual_bank_mmio=True)
    return bytes(fixture), differentiated, stubs


def _marker_cases(output: str) -> int:
    """Read the reported dynamic case count(s) from one harness stdout."""
    counts = [int(item) for item in re.findall(r"\bcases=(\d+)\b", output)]
    if "VQ_SH_ELF_MAP_SWITCHING_CRUISE_FREE " in output:
        expected_lines = 4 if "VQ_SH_ELF_MAP_SWITCHING_WARM " in output else 3
        if len(counts) != expected_lines:
            raise VerificationError(
                f"Package 3 map harness must report {expected_lines} case counts "
                f"(cruise-free, eeprom, warm, core), got {len(counts)}"
            )
        return sum(counts)
    return int(can_verifier.marker_cases(output))


def _build_dynamic_fixture(
    target: runtime_targets.RuntimeTarget,
    composition: map_switching_compose.Composition | can_telemetry_compose.Composition,
    map_parsed: Mapping[str, map_switching_assembly.ParsedSource],
    can_parsed: Mapping[str, map_switching_assembly.ParsedSource] | None,
) -> tuple[bytes, int, int, int, int]:
    """Apply simulator-only transforms after exact target identity passes."""
    fixture = bytearray(composition.data)
    map_relocated = base_verifier.relocate_assembly_ram_literals(
        fixture, map_parsed, keep_mmio=True
    )
    if target.map_layout.variant in runtime_targets.VQ37_MAP_VARIANTS:
        native = vq37_native_fuel_cut.load_registry()[target.rom]
        for binding in native.pointer_bindings + native.ram_pointer_bindings:
            actual = int.from_bytes(fixture[binding.site : binding.site + 4], "big")
            if actual < base_verifier.HIGH_RAM_BASE:
                raise VerificationError(
                    f"{target.rom}: native fuel-cut pointer at "
                    f"{binding.site:#x} is not bound to high RAM: "
                    f"{actual:#x}"
                )
            fixture[binding.site : binding.site + 4] = base_verifier.alias_high_ram(
                actual
            ).to_bytes(4, "big")
            map_relocated += 1
    can_relocated = (
        int(can_verifier.relocate_telemetry_ram_literals(fixture, can_parsed))
        if can_parsed is not None
        else 0
    )
    differentiated = base_verifier.differentiate_map_copies(fixture, target.map_layout)
    stubs = _install_stock_stubs(fixture, target)
    if target.telemetry_layout is not None:
        fixture[can_verifier.TRAPA_VECTOR_ADDRESS : can_verifier.TRAPA_VECTOR_ADDRESS + 4] = (
            target.telemetry_layout.code_region_by_key["sle1_isr"].entry.to_bytes(4, "big")
        )
    return (
        bytes(fixture),
        map_relocated,
        can_relocated,
        differentiated,
        stubs,
    )


def _build_rom_object(rom: str, fixture: bytes, build_dir: Path) -> Path:
    fixture_path = build_dir / f"{rom.lower()}.sim-fixture"
    object_path = build_dir / f"{rom.lower()}-rom.o"
    fixture_path.write_bytes(fixture)
    base_verifier.run_command(
        [
            base_verifier.OBJCOPY,
            "-I",
            "binary",
            "-O",
            "elf32-sh",
            "-B",
            "sh",
            "--rename-section",
            ".data=.rom,alloc,load,code,data,contents",
            fixture_path,
            object_path,
        ]
    )
    return object_path


def _render_harness(target: runtime_targets.RuntimeTarget, name: str, build_dir: Path) -> Path:
    source = (TOOL_DIR / name).read_text(encoding="utf-8")
    overrides: dict[int, int] | None = None
    if name == "map_switching_harness.c" and target.map_layout.variant == "dual-cvtc":
        odd = target.map_layout.family_by_key["exhaust_cvtc_target"].canonical_address
        overrides = {0x0000B43A: odd, 0x0000B43B: odd + 1}
    elif (
        name == "map_switching_harness.c"
        and target.map_layout.variant in runtime_targets.VQ37_MAP_VARIANTS
    ):
        families = target.map_layout.family_by_key
        native = vq37_native_fuel_cut.load_registry()[target.rom]
        source = (
            f"#define NATIVE_ACTIVE_MASK {native.state_active_mask:#04x}U\n"
            f"#define NATIVE_ARMED_MASK {native.state_armed_mask:#04x}U\n" + source
        )
        symbols = runtime_targets.rom_address_profiles.profile_for_rom(target.rom).map_symbol_by_key
        overrides = {
            0x00009040: families["rev_limit_fuel_cut_caps"].canonical_address,
            0x00016BF4: families["rev_limit_fuel_cut_curves"].canonical_address,
            0x0006AEB8: native.function_address,
            0xFFFF10E5: native.selector_address,
            0xFFFF11AC: native.rpm_address,
            0xFFFF23F5: native.state_address,
            0xFFFF2449: native.delay_address,
        }
        profiles = runtime_targets.rom_address_profiles
        if target.map_layout.variant in profiles.GATED_IGNITION_MAP_VARIANTS:
            overrides.update(
                {
                    0x0000991A: symbols["ignition_gated_surface_1"],
                    0x0000E91A: symbols["ignition_gated_surface_2"],
                    0x0000EA1A: symbols["ignition_gated_surface_3"],
                }
            )
        if target.map_layout.variant in profiles.IGNITION_STATE_MAP_VARIANTS:
            for key, placeholder in IGNITION_STATE_HARNESS_BASES.items():
                overrides[placeholder] = families[key].canonical_address
            unknown = IGNITION_STATE_HARNESS_BASES["ignition_surface_state_3"]
            overrides[unknown + 1] = families["ignition_surface_state_3"].canonical_address + 1
    elif name == "can_telemetry_harness.c":
        overrides = runtime_targets.can_dynamic_window_overrides(
            runtime_targets.rom_address_profiles.profile_for_rom(target.rom)
        )
    rendered = runtime_targets.render_target_text(target.rom, source, overrides)
    path = build_dir / f"{target.rom.lower()}-{name}"
    path.write_text(rendered, encoding="utf-8")
    return path


def _build_invoke_objects(build_dir: Path) -> tuple[Path, Path]:
    invoke = build_dir / "invoke.o"
    exception = build_dir / "invoke-exception.o"
    base_verifier.run_command(
        [
            base_verifier.AS,
            "--big",
            "--isa=sh2e",
            "--fatal-warnings",
            "-o",
            invoke,
            TOOL_DIR / "invoke.s",
        ]
    )
    base_verifier.run_command(
        [
            base_verifier.AS,
            "--big",
            "--isa=sh2e",
            "--fatal-warnings",
            "-o",
            exception,
            TOOL_DIR / "invoke_exception.s",
        ]
    )
    return invoke, exception


def _write_p3_bindings_header(
    target: runtime_targets.RuntimeTarget,
    build_dir: Path,
    warm_binding: WarmBinding | None = None,
) -> str:
    """Emit typed Package 3 C defines straight from the projected layout."""
    layout = target.map_layout
    cf = layout.cruise_free
    ee = layout.eeprom_persistence
    if cf is None or ee is None:
        raise VerificationError(f"{target.rom}: Package 3 header requires cruise_free and eeprom")
    code = layout.code_region_by_key
    hook = next(item for item in layout.hooks if item.key == "startup_initializer")
    can_wrap = (
        target.telemetry_layout.code_region_by_key["startup_wrapper"].entry
        if target.telemetry_layout is not None
        else code["startup_wrapper"].entry
    )
    if (
        ee.startup_cold_return_pc is None
        or ee.startup_warm_return_pc is None
        or ee.startup_can_return_pc is None
    ):
        raise VerificationError(f"{target.rom}: Package 3 header requires startup return PCs")
    cold_return = ee.startup_cold_return_pc
    warm_return = ee.startup_warm_return_pc
    can_return = ee.startup_can_return_pc
    warm_entry = (
        warm_binding["entry"]
        if warm_binding is not None
        else (warm_return - 4 if ee.startup_shared_pointer else warm_return - 6)
    )
    lines = [
        f"#define STARTUP_WRAPPER 0x{code['startup_wrapper'].entry:08x}U",
        f"#define FEEDBACK_ENGINE 0x{code['cruise_feedback_engine'].entry:08x}U",
        "#define FEEDBACK_MIL_PRESERVES_STOCK 1",
        "#define CF_RPM_COARSE_U16 1",
        f"#define CF_CONFIG_ADDR 0x{cf.config.start:08x}U",
        f"#define CF_STARTUP_INIT 0x{code['cruise_free_startup_init'].entry:08x}U",
        f"#define CF_STATIONARY_WRAPPER 0x{code['stationary_rx_wrapper'].entry:08x}U",
        f"#define CF_STEP_ENTRY 0x{code['cruise_free_step'].entry:08x}U",
        f"#define CF_ASCD_ENABLED_ENTRY 0x{code['cruise_free_ascd_enabled'].entry:08x}U",
        f"#define CF_FEEDBACK_EXT_ENTRY 0x{code['cruise_free_feedback_ext'].entry:08x}U",
        f"#define CF_TACH_180_WRAPPER 0x{code['tach_180_wrapper'].entry:08x}U",
        f"#define CF_TACH_1F9_WRAPPER 0x{code['tach_1f9_wrapper'].entry:08x}U",
        f"#define CF_TACH_APPLY_ENTRY 0x{code['tach_override_apply'].entry:08x}U",
        f"#define CF_MENU_ENTRY 0x{code['cruise_free_menu'].entry:08x}U",
        f"#define CF_RAM_BASE 0x{cf.ram.start:08x}U",
        f"#define CF_RAM_SIZE {cf.ram.size}U",
        f"#define CF_RPM_FINE 0x{cf.rpm_fine_address:08x}U",
        f"#define CF_RPM_COARSE 0x{cf.rpm_coarse_address:08x}U",
        f"#define CF_BRAKE_BYTE 0x{cf.brake_address:08x}U",
        f"#define CF_APP1_ADDR 0x{cf.app1_address:08x}U",
        f"#define CF_APP2_ADDR 0x{cf.app2_address:08x}U",
        f"#define CF_PORT_STATE 0x{cf.port_state_address:08x}U",
        f"#define CF_HCAN1_STATE 0x{cf.hcan1_state_address:08x}U",
        f"#define CF_RX_STATE 0x{cf.rx_state_address:08x}U",
        f"#define CF_RX_RAW_HI 0x{cf.rx_raw_speed_address:08x}U",
        f"#define CF_MIL_BYTE 0x{cf.mil_byte_address:08x}U",
        f"#define CF_TACH_180_PAYLOAD 0x{cf.tach_180_payload_address:08x}U",
        f"#define CF_TACH_1F9_PAYLOAD 0x{cf.tach_1f9_payload_address:08x}U",
        f"#define CF_PORT_READY_MASK 0x{cf.port_ready_mask:02x}U",
        f"#define CF_HCAN1_INIT_MASK 0x{cf.hcan1_init_mask:02x}U",
        f"#define CF_BRAKE_MASK 0x{cf.brake_mask:02x}U",
        f"#define EE_CONFIG_ADDR 0x{ee.config.start:08x}U",
        f"#define EE_BOOT_RESTORE 0x{code['eeprom_boot_restore'].entry:08x}U",
        f"#define EE_WARM_SYNC 0x{code['eeprom_warm_sync'].entry:08x}U",
        f"#define EE_TASK_WRAPPER 0x{code['eeprom_task_wrapper'].entry:08x}U",
        f"#define EE_RAM_BASE 0x{ee.ram.start:08x}U",
        f"#define EE_RAM_SIZE {ee.ram.size}U",
        f"#define EE_TELEM_STATUS 0x{ee.telemetry_status_address:08x}U",
        f"#define EE_STOCK_BUSY 0x{ee.stock_busy_address:08x}U",
        f"#define EE_PORT_STATE 0x{ee.port_state_address:08x}U",
        f"#define EE_SHUTDOWN_REQ 0x{ee.shutdown_req_address:08x}U",
        f"#define EE_SHUTDOWN_STATE 0x{ee.shutdown_state_address:08x}U",
        f"#define EE_REINIT_MODE 0x{ee.reinit_mode_address:08x}U",
        f"#define EE_VBAT 0x{ee.vbat_address:08x}U",
        f"#define EE_PCDR_ADDR 0x{ee.pcdr_address:08x}U",
        f"#define EE_PLDR_ADDR 0x{ee.pldr_address:08x}U",
        f"#define EE_IG_ON_MASK 0x{ee.ig_on_mask:02x}U",
        f"#define EE_START_MASK 0x{ee.start_mask:02x}U",
        f"#define EE_SHUTDOWN_REQ_MASK 0x{ee.shutdown_req_mask:02x}U",
        f"#define EE_STARTUP_COLD_CALL_PC 0x{cold_return - 4:08x}U",
        f"#define EE_STARTUP_COLD_RETURN_PC 0x{cold_return:08x}U",
        f"#define EE_STARTUP_WARM_ENTRY_PC 0x{warm_entry:08x}U",
        f"#define EE_STARTUP_WARM_CALL_PC 0x{warm_return - 4:08x}U",
        f"#define EE_STARTUP_WARM_RETURN_PC 0x{warm_return:08x}U",
        f"#define EE_STARTUP_SHARED_POINTER {1 if ee.startup_shared_pointer else 0}",
        f"#define EE_STARTUP_CAN_RETURN_PC 0x{can_return:08x}U",
        f"#define EE_CAN_STARTUP_WRAPPER 0x{can_wrap:08x}U",
        f"#define EE_STARTUP_HOOK_SLOT 0x{hook.address:08x}U",
    ]
    header_name = f"{target.rom.lower()}-p3-bindings.h"
    (build_dir / header_name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return header_name
