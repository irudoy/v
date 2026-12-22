"""Assembly dialect, stock consumer bindings, fixtures, delay-slot probe, and stage workers."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

from patches import runtime_targets, target_symbols
from patches.map_switching import apply_map_switching
from patches.map_switching import map_switching_assembly as assembly_model
from patches.map_switching import map_switching_layout as layout_model

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from patches.map_switching import map_switching_compose as composer

ROOT = Path(__file__).resolve().parents[2]
TOOL_DIR = Path(__file__).resolve().parent

TEST_RAM_BASE = 0x01000000
M95320_BASE = 0x01010000
M95320_SIZE = 0x2000
MMIO_BASE = 0xFFFFF000
HIGH_RAM_BASE = 0xFFFE8000
ROM_SIZE = 0x00100000
DRIVER_TEXT_BASE = 0x00110000
RETURN_STUB = bytes.fromhex("000b0009")
WARM_REINIT_ENTRY = 0x00027C42
WARM_REINIT_PREFIX = bytes.fromhex("4f22b0040009b04c0009a06e4f26")
WARM_REINIT_RETURN = 0x00027C4C
WARM_REINIT_RAM_CLEAR = 0x00027C50
WARM_REINIT_TAIL = 0x00027D2C
STARTUP_TRAMPOLINE = 0x00027CE4
STARTUP_TRAMPOLINE_BYTES = bytes.fromhex("d210422b0009")
INCIDENT_ADDRESS = 0x000D2314
INCIDENT_BRANCH_WORD = 0xAFAC
INCIDENT_UNSAFE_SLOT_WORD = 0xD304
INCIDENT_SAFE_SLOT_WORD = 0x0009
THROTTLE_CLUSTER_ORIGIN = 0x0007584C
THROTTLE_CLUSTER_WINDOWS = ((0x0007584E, 0x0007587A), (0x00075C32, 0x00075C48))
THROTTLE_CLUSTER_POOLS = ((0x00075938, 2), (0x0007593A, 2), (0x00075958, 4), (0x00075964, 4))
THROTTLE_CLUSTER_BOUNDARY = 0x0007587A

FUEL_CUT_ORIGIN = 0x0004F280
FUEL_CUT_START = 0x0004F282
FUEL_CUT_END = 0x0004F324
FUEL_CUT_POOLS = tuple(range(0x0004F460, 0x0004F474, 4))

THROTTLE_SCALAR_START = 0x00077AC0
THROTTLE_SCALAR_END = 0x00077ACE
THROTTLE_SCALAR_POOL = 0x00077BAC

AS = "sh-elf-as"
LD = "sh-elf-ld"
OBJCOPY = "sh-elf-objcopy"
GCC = "sh-elf-gcc"
RUN = "sh-elf-run"
NM = "sh-elf-nm"
# ELF metadata only; diagnostic branch display is excluded in gnu-disassembly.md.
OBJDUMP = "sh-elf-objdump"


class _SpanLike(Protocol):
    @property
    def start(self) -> int: ...

    @property
    def size(self) -> int: ...


class _AssemblyUnitLike(Protocol):
    @property
    def key(self) -> str: ...

    @property
    def source(self) -> str: ...

    @property
    def span(self) -> _SpanLike: ...

    @property
    def fill(self) -> int: ...


class _RunCommandFn(Protocol):
    def __call__(  # noqa: PLR0913
        self,
        command: Sequence[str | Path],
        *,
        cwd: Path | str | None = None,
        input_text: str | None = None,
        expected_returncode: int = 0,
        timeout: int = 60,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]: ...


class VerificationError(RuntimeError):
    """Raised when a tool or an executable verification contract fails."""


def run_command(  # noqa: PLR0913
    command: Sequence[str | Path],
    *,
    cwd: Path | str | None = None,
    input_text: str | None = None,
    expected_returncode: int = 0,
    timeout: int = 60,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one command and return its completed process or raise."""
    display = " ".join(str(item) for item in command)
    try:
        result = subprocess.run(  # noqa: S603
            [str(item) for item in command],
            cwd=cwd,
            input=input_text,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
            env=env,
        )
    except FileNotFoundError as error:
        raise VerificationError(f"required tool is missing: {command[0]}") from error
    except subprocess.TimeoutExpired as error:
        raise VerificationError(f"command timed out after {timeout}s: {display}") from error
    if result.returncode != expected_returncode:
        details = "\n".join(
            part.rstrip() for part in (result.stdout, result.stderr) if part.strip()
        )
        raise VerificationError(
            f"command returned {result.returncode}, expected "
            f"{expected_returncode}: {display}" + (f"\n{details}" if details else "")
        )
    return result


def _active_run_command() -> _RunCommandFn:
    facade = sys.modules.get("verify_map_switching")
    if facade is not None and hasattr(facade, "run_command"):
        return cast("_RunCommandFn", facade.run_command)
    return run_command


def preprocess_gnu_source(source: str) -> str:
    """Translate the small Ghidra source dialect to GNU assembler syntax.

    Expands C ``.include "*.h"`` headers while leaving GNU ``.equ`` symbol
    definitions, ``.if``/``.else``/``.endif`` blocks, and symbolic operands
    intact for ``sh-elf-as`` to evaluate natively.
    """
    result = []
    for raw_line in assembly_model.expand_c_includes(source).splitlines():
        line = raw_line.split("//", 1)[0]
        match = re.match(r"^(\s*)\.align\s+(.+?)\s*$", line)
        if match:
            line = f"{match.group(1)}.balign {match.group(2)}"
        immediate = re.match(
            r"^(\s*)(?i:add|and|cmp/eq|or|tst|xor)\s+"
            r"(?P<value>-?(?:(?i:0x[0-9a-f]+)|[0-9]+)"
            r"|-?(?!R(?:1[0-5]|[0-9])\b)[A-Z][A-Z0-9_]*),",
            line,
        )
        if immediate:
            start, end = immediate.span("value")
            line = line[:start] + "#" + line[start:end] + line[end:]
        pc_rel = re.match(
            r"^(\s*)(?P<op>(?i:mov\.[wl]|mova))\s+@\(\s*"
            r"(?P<target>\.?[A-Za-z_][A-Za-z0-9_.$]*)\s*,\s*(?i:pc)\s*\)"
            r"\s*,\s*(?P<reg>(?i:r(?:1[0-5]|[0-9])))(\s*)$",
            line,
        )
        if pc_rel:
            line = (
                f"{pc_rel.group(1)}{pc_rel.group('op')} "
                f"{pc_rel.group('target')},{pc_rel.group('reg')}{pc_rel.group(5)}"
            )
        result.append(line)
    return "\n".join(result) + "\n"


def _source_value(statement: assembly_model.SourceStatement) -> int:
    values = [item.strip() for item in statement.text.split(",")]
    if len(values) != 1:
        raise VerificationError(f"expected one value at {statement.address:#x}: {statement.text}")
    return int(values[0].replace("_", ""), 0)


def assemble_unit(
    unit: _AssemblyUnitLike,
    parsed: assembly_model.ParsedSource,
    build_dir: Path,
    source_text: str | None = None,
    *,
    rom: str = "JK08A",
) -> bytes:
    """Assemble one source with GNU ``sh-elf-as`` and its ``.equ`` symbol header."""
    run_cmd = _active_run_command()
    source_path = (
        parsed.path if parsed.path.is_file() else runtime_targets.resolve_patch_source(unit.source)
    )
    object_path = build_dir / f"{unit.key}.o"
    elf_path = build_dir / f"{unit.key}.elf"
    binary_path = build_dir / f"{unit.key}.raw"
    if source_text is None:
        raw_source = source_path.read_text(encoding="utf-8")
        # Canonical sources omit an inline .equ header; prepend target symbols.
        if "\n.equ " not in raw_source and not raw_source.startswith(".equ "):
            source_text = target_symbols.render_equ_header(rom) + "\n" + raw_source
        else:
            source_text = raw_source
    source = preprocess_gnu_source(source_text)

    run_cmd(
        [AS, "--big", "--isa=sh2e", "--fatal-warnings", "-o", object_path, "-"],
        input_text=source,
    )
    run_cmd(
        [
            LD,
            "-EB",
            "-Ttext=0",
            "--entry=0",
            "-o",
            elf_path,
            object_path,
        ]
    )
    run_cmd([OBJCOPY, "-O", "binary", "--only-section=.text", elf_path, binary_path])
    raw_size = binary_path.stat().st_size
    with binary_path.open("rb") as stream:
        stream.seek(unit.span.start)
        span_bytes = stream.read(unit.span.size)
    blob = bytearray([unit.fill] * unit.span.size)
    for statement in parsed.statements:
        source_end = statement.address + statement.size
        if source_end > raw_size:
            raise VerificationError(f"{unit.key}: GNU binary ends before {source_end:#x}")
        destination = statement.address - unit.span.start
        blob[destination : destination + statement.size] = span_bytes[
            destination : destination + statement.size
        ]
    return bytes(blob)


def assemble_all_units(
    layout: layout_model.Layout,
    parsed_by_unit: Mapping[str, assembly_model.ParsedSource],
    build_dir: Path,
    *,
    verbose: bool = False,
) -> dict[str, bytes]:
    """Build all units independently and require tracked payload identity."""
    tracked = apply_map_switching.load_payloads(layout)
    assembled: dict[str, bytes] = {}
    for unit in layout.assembly_units:
        blob = assemble_unit(unit, parsed_by_unit[unit.key], build_dir)
        digest = hashlib.sha256(blob).hexdigest()
        if blob != tracked[unit.key]:
            first = next(
                index
                for index, (actual, expected) in enumerate(
                    zip(blob, tracked[unit.key], strict=False)
                )
                if actual != expected
            )
            raise VerificationError(
                f"{unit.key}: GNU output differs from the tracked payload "
                f"at ROM address {unit.span.start + first:#x}"
            )
        if digest != unit.expected_sha256:
            raise VerificationError(
                f"{unit.key}: GNU SHA-256 is {digest}, expected {unit.expected_sha256}"
            )
        if verbose:
            print(f"GNU_ASSEMBLY unit={unit.key} bytes={len(blob)} sha256={digest}")
        assembled[unit.key] = blob
    return assembled


def alias_high_ram(value: int) -> int:
    """Map an exact ECU high-RAM address into simulator test RAM."""
    if value < HIGH_RAM_BASE or value > 0xFFFFFFFF:
        raise VerificationError(f"not a high-RAM address: {value:#x}")
    return TEST_RAM_BASE + (value & 0xFFFF)


def _assemble_consumer_binary(
    stem: str,
    source_name: str,
    text_origin: int,
    entry: int,
    build_dir: Path,
) -> bytes:
    run_cmd = _active_run_command()
    object_path = build_dir / f"{stem}.o"
    elf_path = build_dir / f"{stem}.elf"
    binary_path = build_dir / f"{stem}.bin"
    run_cmd(
        [AS, "--big", "--isa=sh2e", "--fatal-warnings", "-o", object_path, TOOL_DIR / source_name]
    )
    run_cmd(
        [
            LD,
            "-EB",
            f"-Ttext={text_origin:#x}",
            f"--entry={entry:#x}",
            "-o",
            elf_path,
            object_path,
        ]
    )
    run_cmd([OBJCOPY, "-O", "binary", "--only-section=.text", elf_path, binary_path])
    return binary_path.read_bytes()


def assemble_throttle_scalar_consumer(build_dir: Path) -> bytes:
    """Reconstruct the clamp and the original observation-boundary bytes."""
    return _assemble_consumer_binary(
        "map-switching-throttle-scalar",
        "map_switching_throttle_scalar_consumer.s",
        THROTTLE_SCALAR_START,
        THROTTLE_SCALAR_START,
        build_dir,
    )


def require_throttle_scalar_consumer_bytes(
    stock: bytes | bytearray,
    composed: bytes | bytearray,
    reconstructed: bytes | bytearray,
    layout: layout_model.Layout,
) -> None:
    """Bind the unchanged clamp and the authoritative changed pool word."""
    if len(reconstructed) != THROTTLE_SCALAR_POOL + 4 - THROTTLE_SCALAR_START:
        raise VerificationError("throttle scalar reconstruction extent differs")
    extent = THROTTLE_SCALAR_END + len(RETURN_STUB) - THROTTLE_SCALAR_START
    for name, image in (("stock", stock), ("composed", composed)):
        if image[THROTTLE_SCALAR_START : THROTTLE_SCALAR_START + extent] != reconstructed[:extent]:
            raise VerificationError(f"throttle scalar {name} instructions differ")
    hook = next(row for row in layout.hooks if row.key == "rev_throttle_scalar_base")
    if hook.address != THROTTLE_SCALAR_POOL or hook.width != 4:
        raise VerificationError("throttle scalar pointer hook differs")
    offset = THROTTLE_SCALAR_POOL - THROTTLE_SCALAR_START
    expected = reconstructed[offset : offset + 4]
    if stock[THROTTLE_SCALAR_POOL : THROTTLE_SCALAR_POOL + 4] != expected:
        raise VerificationError("throttle scalar stock pool differs")
    if int.from_bytes(expected, "big") != hook.stock:
        raise VerificationError("throttle scalar stock pointer differs")
    if composed[THROTTLE_SCALAR_POOL : THROTTLE_SCALAR_POOL + 4] != hook.replacement.to_bytes(
        4, "big"
    ):
        raise VerificationError("throttle scalar composed pool differs")


def prepare_throttle_scalar_fixture(fixture: bytearray) -> None:
    """Translate the bound pointer and install only the outside return boundary."""
    value = int.from_bytes(fixture[THROTTLE_SCALAR_POOL : THROTTLE_SCALAR_POOL + 4], "big")
    fixture[THROTTLE_SCALAR_POOL : THROTTLE_SCALAR_POOL + 4] = alias_high_ram(value).to_bytes(
        4, "big"
    )
    fixture[THROTTLE_SCALAR_END : THROTTLE_SCALAR_END + len(RETURN_STUB)] = RETURN_STUB


def verify_throttle_scalar_consumer_binding(
    layout: layout_model.Layout,
    composition: composer.Composition,
    build_dir: Path,
) -> None:
    require_throttle_scalar_consumer_bytes(
        layout_model.validate_image(layout).data,
        composition.data,
        assemble_throttle_scalar_consumer(build_dir),
        layout,
    )


def assemble_fuel_cut_consumer(build_dir: Path) -> bytes:
    """Reconstruct the consumer of the changed fuel-cut pointer independently."""
    return _assemble_consumer_binary(
        "map-switching-fuel-cut",
        "map_switching_fuel_cut_consumer.s",
        FUEL_CUT_ORIGIN,
        FUEL_CUT_START,
        build_dir,
    )


def require_fuel_cut_consumer_bytes(
    stock: bytes | bytearray,
    composed: bytes | bytearray,
    reconstructed: bytes | bytearray,
    layout: layout_model.Layout,
) -> None:
    """Bind every executed consumer instruction and pool to the owned image."""
    if len(reconstructed) != FUEL_CUT_POOLS[-1] + 4 - FUEL_CUT_ORIGIN:
        raise VerificationError("fuel-cut consumer reconstruction extent differs")
    start = FUEL_CUT_START - FUEL_CUT_ORIGIN
    end = FUEL_CUT_END - FUEL_CUT_ORIGIN
    instructions = reconstructed[start:end]
    for name, image in (("stock", stock), ("composed", composed)):
        if image[FUEL_CUT_START:FUEL_CUT_END] != instructions:
            raise VerificationError(f"fuel-cut consumer {name} instructions differ")
    hook = next(row for row in layout.hooks if row.key == "rev_fuel_cut_base")
    if hook.address != 0x0004F468 or hook.width != 4:
        raise VerificationError("fuel-cut consumer pointer hook differs")
    for address in FUEL_CUT_POOLS:
        offset = address - FUEL_CUT_ORIGIN
        expected = reconstructed[offset : offset + 4]
        if stock[address : address + 4] != expected:
            raise VerificationError(f"fuel-cut consumer stock pool differs at {address:#x}")
        if address == hook.address:
            if int.from_bytes(expected, "big") != hook.stock:
                raise VerificationError("fuel-cut consumer stock pointer differs")
            expected = hook.replacement.to_bytes(4, "big")
        if composed[address : address + 4] != expected:
            raise VerificationError(f"fuel-cut consumer composed pool differs at {address:#x}")


def relocate_fuel_cut_consumer_literals(fixture: bytearray) -> int:
    """Translate three bound RAM data words; preserve all consumer instructions."""
    instructions = bytes(fixture[FUEL_CUT_START:FUEL_CUT_END])
    for address in (0x0004F460, 0x0004F468, 0x0004F46C):
        value = int.from_bytes(fixture[address : address + 4], "big")
        fixture[address : address + 4] = alias_high_ram(value).to_bytes(4, "big")
    if fixture[FUEL_CUT_START:FUEL_CUT_END] != instructions:
        raise VerificationError("fuel-cut RAM translation changes instructions")
    return 3


def verify_fuel_cut_consumer_binding(
    layout: layout_model.Layout,
    composition: composer.Composition,
    build_dir: Path,
) -> None:
    require_fuel_cut_consumer_bytes(
        layout_model.validate_image(layout).data,
        composition.data,
        assemble_fuel_cut_consumer(build_dir),
        layout,
    )


def verify_throttle_cluster_binding(
    layout: layout_model.Layout,
    composition: composer.Composition,
    build_dir: Path,
) -> bytes:
    """Independently assemble the bounded prefix, epilogue and boundary branch."""
    reconstructed = _assemble_consumer_binary(
        "throttle-cluster",
        "map_switching_throttle_cluster.s",
        THROTTLE_CLUSTER_ORIGIN,
        0x7584E,
        build_dir,
    )
    require_throttle_cluster_bytes(
        layout_model.validate_image(layout).data, composition.data, reconstructed, layout
    )
    return reconstructed


def _require_throttle_cluster_pools(
    stock: bytes | bytearray,
    composed: bytes | bytearray,
    reconstructed: bytes | bytearray,
    hook: layout_model.Hook,
) -> None:
    for address, width in THROTTLE_CLUSTER_POOLS:
        offset = address - THROTTLE_CLUSTER_ORIGIN
        expected = reconstructed[offset : offset + width]
        if stock[address : address + width] != expected:
            raise VerificationError(f"throttle-cluster stock pool differs at {address:#x}")
        if address == hook.address:
            expected = hook.replacement.to_bytes(width, "big")
        if composed[address : address + width] != expected:
            raise VerificationError(f"throttle-cluster composed pool differs at {address:#x}")


def _require_throttle_cluster_boundary(
    stock: bytes | bytearray,
    composed: bytes | bytearray,
    reconstructed: bytes | bytearray,
) -> None:
    address = THROTTLE_CLUSTER_BOUNDARY
    for image in (stock, composed):
        if image[address : address + 4] != bytes.fromhex("dc3be015"):
            raise VerificationError("throttle-cluster original boundary differs")
    boundary = reconstructed[
        address - THROTTLE_CLUSTER_ORIGIN : address + 4 - THROTTLE_CLUSTER_ORIGIN
    ]
    word = int.from_bytes(boundary[:2], "big")
    displacement = word & 0xFFF
    if displacement & 0x800:
        displacement -= 0x1000
    if (
        word >> 12 != 0xA
        or address + 4 + displacement * 2 != 0x75C32
        or boundary[2:] != bytes.fromhex("0009")
    ):
        raise VerificationError("throttle-cluster assembled boundary differs")


def require_throttle_cluster_bytes(
    stock: bytes | bytearray,
    composed: bytes | bytearray,
    reconstructed: bytes | bytearray,
    layout: layout_model.Layout,
) -> None:
    """Bind original instructions and operands, keeping the boundary separate."""
    if len(reconstructed) != 0x75C48 - THROTTLE_CLUSTER_ORIGIN:
        raise VerificationError("throttle-cluster reconstruction extent differs")
    for start, end in THROTTLE_CLUSTER_WINDOWS:
        expected = reconstructed[start - THROTTLE_CLUSTER_ORIGIN : end - THROTTLE_CLUSTER_ORIGIN]
        for name, image in (("stock", stock), ("composed", composed)):
            if image[start:end] != expected:
                raise VerificationError(
                    f"throttle-cluster {name} instructions differ at {start:#x}"
                )
    hook = next(row for row in layout.hooks if row.key == "rev_throttle_cluster_base")
    if (hook.address, hook.width, hook.stock, hook.replacement) != (0x75964, 4, 0x9424, 0xFFFF5D20):
        raise VerificationError("throttle-cluster pointer hook differs")
    _require_throttle_cluster_pools(stock, composed, reconstructed, hook)
    _require_throttle_cluster_boundary(stock, composed, reconstructed)


def install_throttle_cluster_fixture(
    fixture: bytearray,
    reconstructed: bytes | bytearray,
) -> None:
    """Translate bound data operands and install the sole enabled-body boundary."""
    for address in (0x75958, 0x75964):
        original = int.from_bytes(fixture[address : address + 4], "big")
        fixture[address : address + 4] = alias_high_ram(original).to_bytes(4, "big")
    address = THROTTLE_CLUSTER_BOUNDARY
    offset = address - THROTTLE_CLUSTER_ORIGIN
    fixture[address : address + 4] = reconstructed[offset : offset + 4]


def relocate_assembly_ram_literals(
    fixture: bytearray,
    parsed_by_unit: Mapping[str, assembly_model.ParsedSource],
    *,
    keep_mmio: bool = False,
) -> int:
    """Relocate only validated assembly data literals, never instructions."""
    relocated = 0
    for parsed in parsed_by_unit.values():
        for statement in parsed.statements:
            if statement.kind != "long":
                continue
            value = _source_value(statement)
            if value < HIGH_RAM_BASE or (keep_mmio and value >= MMIO_BASE):
                continue
            encoded = value.to_bytes(4, "big")
            address = statement.address
            if fixture[address : address + 4] != encoded:
                raise VerificationError(f"RAM literal at {address:#x} differs before relocation")
            fixture[address : address + 4] = alias_high_ram(value).to_bytes(4, "big")
            relocated += 1
    return relocated


def differentiate_map_copies(fixture: bytearray, layout: layout_model.Layout) -> int:
    """Give dynamic-only map copies distinct bytes to expose wrong slots."""
    changed = 0
    for family_index, family in enumerate(layout.families, 1):
        for slot_index, address in enumerate(family.copies, 1):
            for offset in range(family.byte_length):
                fixture[address + offset] = (
                    fixture[address + offset] + family_index * 17 + slot_index * 29 + offset
                ) & 0xFF
                changed += 1
    return changed


def install_stock_return_stubs(fixture: bytearray, layout: layout_model.Layout) -> int:
    """Replace only documented external stock callees with RTS/NOP."""
    keys = {
        "selector_host_call",
        "startup_initializer",
        "overrun_cut_lookup",
        "overrun_restore_lookup",
        "ignition_lookup_493e8",
        "ignition_lookup_4e1c0_a",
        "ignition_lookup_4e1c0_b",
        "fuel_compensation_lookup_2c648",
        "fuel_compensation_lookup_3be3c",
        "exhaust_cvtc_target_lookup",
        "idle_ignition_lookup",
        "cruise_feedback_serializer",
    }
    if layout.cruise_free is not None:
        keys.update(
            {
                "stationary_rx_dispatch",
                "tach_180_serializer",
                "tach_1f9_serializer",
            }
        )
    if layout.eeprom_persistence is not None:
        keys.add("eeprom_periodic_task")
    hooks = {hook.key: hook for hook in layout.hooks}
    if not keys <= hooks.keys():
        raise VerificationError(f"layout lacks stock-call hooks: {sorted(keys - hooks.keys())}")
    targets = {hooks[key].stock for key in keys}
    if layout.eeprom_persistence is not None:
        targets.add(layout.eeprom_persistence.stock_sci2_acquire)
        targets.add(layout.eeprom_persistence.stock_sci2_release)
    for address in targets:
        fixture[address : address + len(RETURN_STUB)] = RETURN_STUB
    return len(targets)


def install_warm_reinit_fixture(fixture: bytearray) -> int:
    """Bind the real stock warm-reinit call chain (0x27C42 -> 0x27CE4 -> hook)
    and install only external return boundaries at 0x27C50 and 0x27D2C."""
    if (
        fixture[WARM_REINIT_ENTRY : WARM_REINIT_ENTRY + len(WARM_REINIT_PREFIX)]
        != WARM_REINIT_PREFIX
    ):
        raise VerificationError("warm-reinit stock prefix bytes differ")
    if (
        fixture[STARTUP_TRAMPOLINE : STARTUP_TRAMPOLINE + len(STARTUP_TRAMPOLINE_BYTES)]
        != STARTUP_TRAMPOLINE_BYTES
    ):
        raise VerificationError("startup trampoline stock bytes differ")
    fixture[WARM_REINIT_RAM_CLEAR : WARM_REINIT_RAM_CLEAR + len(RETURN_STUB)] = RETURN_STUB
    fixture[WARM_REINIT_TAIL : WARM_REINIT_TAIL + len(RETURN_STUB)] = RETURN_STUB
    return 2


def _verify_dynamic_fixture_invariants(
    fixture: bytearray,
    composed: bytes,
    throttle_reconstruction: bytes | bytearray | None,
) -> None:
    if (
        fixture[THROTTLE_SCALAR_START:THROTTLE_SCALAR_END]
        != composed[THROTTLE_SCALAR_START:THROTTLE_SCALAR_END]
    ):
        raise VerificationError("throttle scalar simulator fixture changes instructions")
    if fixture[FUEL_CUT_START:FUEL_CUT_END] != composed[FUEL_CUT_START:FUEL_CUT_END]:
        raise VerificationError("fuel-cut consumer simulator fixture changes instructions")
    if throttle_reconstruction is None:
        return
    for start, end in THROTTLE_CLUSTER_WINDOWS:
        if fixture[start:end] != composed[start:end]:
            raise VerificationError("throttle-cluster simulator fixture changes instructions")
    address = THROTTLE_CLUSTER_BOUNDARY
    offset = address - THROTTLE_CLUSTER_ORIGIN
    if fixture[address : address + 4] != throttle_reconstruction[offset : offset + 4]:
        raise VerificationError("throttle-cluster simulator boundary differs after stubs")


def build_dynamic_fixture(
    composition: composer.Composition,
    layout: layout_model.Layout,
    parsed_by_unit: Mapping[str, assembly_model.ParsedSource],
    *,
    throttle_reconstruction: bytes | bytearray | None = None,
    install_stubs_fn: Callable[[bytearray, layout_model.Layout], int] | None = None,
) -> tuple[bytes, int, int, int]:
    """Create a simulator-only fixture after the exact composition passes."""
    stubs_fn = install_stock_return_stubs if install_stubs_fn is None else install_stubs_fn
    fixture = bytearray(composition.data)
    if len(fixture) != ROM_SIZE:
        raise VerificationError(f"composition size is {len(fixture)}, expected {ROM_SIZE}")
    relocated = relocate_assembly_ram_literals(
        fixture, parsed_by_unit, keep_mmio=(layout.eeprom_persistence is not None)
    )
    relocated += relocate_fuel_cut_consumer_literals(fixture)
    differentiated = differentiate_map_copies(fixture, layout)
    if throttle_reconstruction is not None:
        install_throttle_cluster_fixture(fixture, throttle_reconstruction)
        relocated += 2
    stubs = stubs_fn(fixture, layout)
    if layout.eeprom_persistence is not None:
        stubs += install_warm_reinit_fixture(fixture)
    prepare_throttle_scalar_fixture(fixture)
    relocated += 1
    stubs += 1
    _verify_dynamic_fixture_invariants(fixture, composition.data, throttle_reconstruction)
    return bytes(fixture), relocated, differentiated, stubs


def build_rom_object(fixture: bytes, build_dir: Path) -> Path:
    run_cmd = _active_run_command()
    fixture_path = build_dir / "map-switching.sim-fixture"
    object_path = build_dir / "map-switching-rom.o"
    fixture_path.write_bytes(fixture)
    run_cmd(
        [
            OBJCOPY,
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


def build_delay_slot_probe(slot_word: int, name: str, build_dir: Path) -> Path:
    run_cmd = _active_run_command()
    object_path = build_dir / f"delay-slot-{name}.o"
    elf_path = build_dir / f"delay-slot-{name}.elf"
    section_path = build_dir / f"delay-slot-{name}.incident"
    run_cmd(
        [
            AS,
            "--big",
            "--isa=sh2e",
            "--fatal-warnings",
            "--defsym",
            f"SLOT_WORD={slot_word:#x}",
            "-o",
            object_path,
            TOOL_DIR / "delay_slot_probe.s",
        ]
    )
    run_cmd(
        [
            GCC,
            "-m2e",
            "-mb",
            "-Wl,--section-start=.incident_target=0x000d2270",
            "-Wl,--section-start=.hardware_literal=0x000d2280",
            "-Wl,--section-start=.incident=0x000d2314",
            "-Wl,--section-start=.static_literal=0x000d2328",
            "-o",
            elf_path,
            TOOL_DIR / "delay_slot_main.c",
            object_path,
        ]
    )
    run_cmd(
        [
            OBJCOPY,
            "--dump-section",
            f".incident={section_path}",
            elf_path,
        ]
    )
    expected = INCIDENT_BRANCH_WORD.to_bytes(2, "big") + slot_word.to_bytes(2, "big")
    actual = section_path.read_bytes()
    if actual != expected:
        raise VerificationError(
            f"{name} incident bytes are {actual.hex()}, expected {expected.hex()}"
        )
    return elf_path


def _clean_simulator_env(base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a copy of the environment with all host RAM/EEPROM vars stripped."""
    env = dict(os.environ if base_env is None else base_env)
    for stale in (
        "VQ_SH_HIGH_RAM_BASE",
        "VQ_SH_HIGH_RAM_LAYOUT",
        "VQ_SH_M95320_BASE",
        "VQ_SH_M95320_SCI2_BASE",
        "VQ_SH_M95320_CS_ADDR",
        "VQ_SH_M95320_CS_MASK",
    ):
        env.pop(stale, None)
    return env


def verify_delay_slot_incident(build_dir: Path) -> int:
    """Require safe control success and exact incident SIGILL behavior."""
    run_cmd = _active_run_command()
    safe_elf = build_delay_slot_probe(INCIDENT_SAFE_SLOT_WORD, "safe", build_dir)
    unsafe_elf = build_delay_slot_probe(INCIDENT_UNSAFE_SLOT_WORD, "unsafe", build_dir)
    clean_env = _clean_simulator_env()
    run_cmd([RUN, safe_elf], env=clean_env)
    result = run_cmd([RUN, unsafe_elf], expected_returncode=4, timeout=30, env=clean_env)
    output = result.stdout + result.stderr
    if "signal 4 (Illegal instruction)" not in output:
        raise VerificationError("unsafe delay-slot probe returned 4 without the SIGILL marker")
    return 4
