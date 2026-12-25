"""Build, statically audit, byte-bind, and simulate the SH-2E Serial EEPROM RAM-kernel.

Compiles tools/hitachi_flasher/eep_kernel/ with GNU SH-2E tools inside
vq-sh-elf-run:16.3, produces the production 0xFFFF8500 RAM-kernel binary with
big-endian length header + RIPEMD-160 trailer, audits zero internal flash
controller references, verifies byte-level code identity (modulo declared
R_SH_DIR32 link-address literals) between the production 0xFFFF8500 ELF and
the simulator ELF, and executes the full trapa #62 / WDT / CAN / ST M95320
verification matrix in sh-elf-run.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import re
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOL_DIR.parent.parent
KERNEL_DIR = REPO_ROOT / "tools" / "hitachi_flasher" / "eep_kernel"
PAYLOAD_PY = REPO_ROOT / "tools" / "hitachi_flasher" / "eep_kernel_payload.py"
HARNESS_C = TOOL_DIR / "eep_kernel_harness.c"

for _path in (REPO_ROOT / "tools" / "romcore" / "src", REPO_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from tools.hitachi_flasher.crypto import (  # noqa: E402
    RAM_KERNEL_BASE,
    RAM_KERNEL_END,
    RAM_KERNEL_MAX_SIZE,
    build_ram_kernel_image,
    verify_ram_kernel_image,
)

GCC = "sh-elf-gcc"
AS = "sh-elf-as"
OBJCOPY = "sh-elf-objcopy"
OBJDUMP = "sh-elf-objdump"
READELF = "sh-elf-readelf"
NM = "sh-elf-nm"
RUN = "sh-elf-run"

HIGH_RAM_ALIAS_BASE = 0x01000000
M95320_HOST_BASE = 0x01010000

# Forbidden internal flash controller addresses (FCCS/FPCS/FECS/FKEY/FMATS).
FORBIDDEN_FLASH_WORDS = (
    0xFFFFE800,
    0xFFFFE801,
    0xFFFFE802,
    0xFFFFE804,
    0xFFFFE805,
)

CFLAGS = (
    "-m2e",
    "-mb",
    "-Os",
    "-ffreestanding",
    "-fno-builtin",
    "-fno-tree-loop-distribute-patterns",
    "-Wall",
    "-Wextra",
    "-Werror",
    f"-I{KERNEL_DIR}",
)

SIM_BSS_LINKER_FRAGMENT = """\
SECTIONS
{
    .eep_bss (NOLOAD) : ALIGN(4)
    {
        __eep_bss_start = .;
        *(.eep_bss .eep_bss.*)
        . = ALIGN(4);
        __eep_bss_end = .;
    }
}
INSERT AFTER .bss;
"""


class VerificationError(RuntimeError):
    """Raised when build, static audit, byte-binding, or simulation fails."""


def run_cmd(
    cmd: list[str], *, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)  # noqa: S603
    if proc.returncode != 0:
        raise VerificationError(
            f"command failed ({proc.returncode}): {' '.join(cmd)}\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
    return proc


def read_symbols(elf: Path) -> dict[str, tuple[int, int]]:
    out = run_cmd([NM, "-S", "--defined-only", str(elf)]).stdout
    syms: dict[str, tuple[int, int]] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 4:
            syms[parts[3]] = (int(parts[0], 16), int(parts[1], 16))
        elif len(parts) == 3:
            syms[parts[2]] = (int(parts[0], 16), 0)
    return syms


def read_section_info(elf: Path, section: str) -> tuple[int, int]:
    """Return (vma, size) for a named ELF section."""
    out = run_cmd([OBJDUMP, "-h", str(elf)]).stdout
    for line in out.splitlines():
        fields = line.split()
        if len(fields) >= 6 and fields[1] == section:
            return int(fields[3], 16), int(fields[2], 16)
    raise VerificationError(f"{elf}: missing section {section!r}")


def dump_section(elf: Path, section: str, out_path: Path) -> bytes:
    run_cmd([OBJCOPY, "-O", "binary", f"--only-section={section}", str(elf), str(out_path)])
    return out_path.read_bytes()


def read_dir32_reloc_offsets(obj: Path) -> dict[str, set[int]]:
    """Return {section_name: {offset, ...}} for all R_SH_DIR32 relocations in an object."""
    out = run_cmd([READELF, "-r", "-W", str(obj)]).stdout
    result: dict[str, set[int]] = {}
    current_sec: str | None = None
    sec_re = re.compile(r"^Relocation section '\.rela?([^']+)'")
    for line in out.splitlines():
        m = sec_re.match(line.strip())
        if m:
            sec_name = m.group(1)
            if isinstance(sec_name, str):
                current_sec = sec_name
                result.setdefault(current_sec, set())
            continue
        if current_sec is None:
            continue
        parts = line.split()
        if len(parts) >= 3 and parts[2] == "R_SH_DIR32":
            result[current_sec].add(int(parts[0], 16))
    return result


@dataclass(frozen=True)
class ObjectSectionSpec:
    obj: Path
    section: str
    anchor_symbol: str


def bind_object_section(
    spec: ObjectSectionSpec,
    prod_elf: Path,
    sim_elf: Path,
    work: Path,
) -> int:
    """Assert every byte of an object code section matches prod vs sim except R_SH_DIR32."""
    obj = spec.obj
    obj_section = spec.section
    anchor_symbol = spec.anchor_symbol
    prod_syms = read_symbols(prod_elf)
    sim_syms = read_symbols(sim_elf)
    obj_syms = read_symbols(obj)
    relocs = read_dir32_reloc_offsets(obj).get(obj_section, set())

    _, obj_sec_size = read_section_info(obj, obj_section)
    obj_sec_bytes = dump_section(
        obj, obj_section, work / f"{obj.stem}.{obj_section.strip('.')}.obj.bin"
    )
    if len(obj_sec_bytes) != obj_sec_size or obj_sec_size == 0:
        raise VerificationError(f"{obj}: unexpected {obj_section} size {len(obj_sec_bytes)}")

    if (
        anchor_symbol not in prod_syms
        or anchor_symbol not in sim_syms
        or anchor_symbol not in obj_syms
    ):
        raise VerificationError(f"missing anchor symbol {anchor_symbol!r} for {obj}:{obj_section}")

    anchor_obj_off = obj_syms[anchor_symbol][0]
    prod_base = prod_syms[anchor_symbol][0] - anchor_obj_off
    sim_base = sim_syms[anchor_symbol][0] - anchor_obj_off

    prod_text_vma, _ = read_section_info(prod_elf, ".text")
    sim_text_vma, _ = read_section_info(sim_elf, ".text")
    prod_text = dump_section(prod_elf, ".text", work / "prod.text.bin")
    sim_text = dump_section(sim_elf, ".text", work / "sim.text.bin")

    p_bytes = prod_text[prod_base - prod_text_vma : prod_base - prod_text_vma + obj_sec_size]
    s_bytes = sim_text[sim_base - sim_text_vma : sim_base - sim_text_vma + obj_sec_size]
    if len(p_bytes) != obj_sec_size or len(s_bytes) != obj_sec_size:
        raise VerificationError(f"{obj}:{obj_section} out of linked .text bounds")

    allowed_offsets: set[int] = set()
    for roff in relocs:
        allowed_offsets.update((roff, roff + 1, roff + 2, roff + 3))

    for off in range(obj_sec_size):
        if p_bytes[off] != s_bytes[off] and off not in allowed_offsets:
            raise VerificationError(
                f"unbound byte difference in {obj.name}:{obj_section}+0x{off:x}: "
                f"prod=0x{p_bytes[off]:02x} sim=0x{s_bytes[off]:02x}"
            )
    return obj_sec_size


def audit_no_flash_code(image: bytes, prod_elf: Path) -> None:
    """Fail if the production kernel references SH7058/SH7059 internal flash registers."""
    for word in FORBIDDEN_FLASH_WORDS:
        needle = struct.pack(">I", word)
        pos = image.find(needle)
        if pos != -1:
            raise VerificationError(
                f"forbidden flash controller constant 0x{word:08X} found at image offset 0x{pos:X}"
            )
    syms = read_symbols(prod_elf)
    for name in syms:
        low = name.lower()
        if "flash" in low or "fccs" in low:
            raise VerificationError(f"unexpected flash-related symbol in EEPROM kernel: {name!r}")


def render_payload_module(framed_image: bytes, *, entry_vec: int) -> str:
    """Render the generated Python module embedding the verified 0xFFFF8500 RAM-kernel."""
    sha = hashlib.sha256(framed_image).hexdigest()
    b64 = base64.b64encode(framed_image).decode("ascii")
    lines = [b64[i : i + 76] for i in range(0, len(b64), 76)]
    joined = "\n".join(f'    "{chunk}"' for chunk in lines)
    return (
        '"""Generated SH-2E ST M95320 Serial EEPROM 10 FA RAM-kernel payload.\n'
        "\n"
        "Generated by tools/sh-elf-run/generate-targets.sh --eep-kernel; do not edit.\n"
        "Verified byte-for-byte against the SH-2E build and sh-elf-run simulation gate.\n"
        '"""\n'
        "\n"
        "from __future__ import annotations\n"
        "\n"
        "import base64\n"
        "\n"
        f"EEP_KERNEL_10FA_ENTRY = 0x{entry_vec:08X}\n"
        f"EEP_KERNEL_10FA_SIZE = {len(framed_image)}\n"
        f'EEP_KERNEL_10FA_SHA256 = "{sha}"\n'
        "_EEP_KERNEL_10FA_B64 = (\n"
        f"{joined}\n"
        ")\n"
        "EEP_KERNEL_10FA_BYTES: bytes = base64.b64decode(_EEP_KERNEL_10FA_B64)\n"
        "\n"
        "__all__ = [\n"
        '    "EEP_KERNEL_10FA_BYTES",\n'
        '    "EEP_KERNEL_10FA_ENTRY",\n'
        '    "EEP_KERNEL_10FA_SHA256",\n'
        '    "EEP_KERNEL_10FA_SIZE",\n'
        "]\n"
    )


def _verify_production_layout(
    framed_image: bytes,
    raw_body: bytes,
    prod_elf: Path,
    entry_vec: int,
) -> None:
    prod_syms = read_symbols(prod_elf)
    expected_entry = prod_syms["_eep_kernel_entry"][0]
    expected_atu2 = prod_syms["_eep_early_atu2_isr"][0]
    expected_hcan1 = prod_syms["_eep_early_hcan1_isr"][0]
    expected_safe_rte = prod_syms["_eep_safe_rte"][0]
    if entry_vec != expected_entry:
        raise VerificationError(
            f"0xFFFF85FC entry vector 0x{entry_vec:08X} != _eep_kernel_entry 0x{expected_entry:08X}"
        )
    # Verify all 255 VBR entries at 0xFFFF8504..0xFFFF88FF.
    expected_vectors = {
        62: expected_entry,
        96: expected_atu2,
        228: expected_hcan1,
        229: expected_hcan1,
        230: expected_hcan1,
        231: expected_hcan1,
    }
    for vec_idx in range(255):
        got = struct.unpack_from(">I", framed_image, 4 + vec_idx * 4)[0]
        want = expected_vectors.get(vec_idx, expected_safe_rte)
        if got != want:
            raise VerificationError(
                f"VBR vector {vec_idx} at +0x{4 + vec_idx * 4:03X}: "
                f"got 0x{got:08X}, expected 0x{want:08X}"
            )

    # Verify linker layout invariants (image_end, 20-byte RIPEMD-160 gap, .bss, stack, .data).
    image_end = prod_syms["__eep_image_end"][0]
    bss_start = prod_syms["__eep_bss_start"][0]
    bss_end = prod_syms["__eep_bss_end"][0]
    _, data_size = read_section_info(prod_elf, ".data")
    if data_size != 0:
        raise VerificationError(f"unexpected non-empty .data section ({data_size} bytes)")
    if len(raw_body) != image_end - RAM_KERNEL_BASE:
        raise VerificationError(
            f"raw body length {len(raw_body)} != __eep_image_end - 0xFFFF8500 "
            f"({image_end - RAM_KERNEL_BASE})"
        )
    if bss_start < image_end + 20:
        raise VerificationError(
            f"__eep_bss_start 0x{bss_start:08X} overlaps 20-byte RIPEMD-160 trailer "
            f"after 0x{image_end:08X}"
        )
    if bss_end + 0x200 > RAM_KERNEL_END:
        raise VerificationError(
            f"__eep_bss_end 0x{bss_end:08X} leaves < 512 B stack headroom "
            f"before 0x{RAM_KERNEL_END:08X}"
        )
    if RAM_KERNEL_BASE + len(framed_image) > RAM_KERNEL_END:
        raise VerificationError(
            f"framed kernel ({len(framed_image)} bytes) exceeds 14 KiB window "
            f"(0x{RAM_KERNEL_MAX_SIZE:X})"
        )


def _run_simulator_harness(
    work: Path,
    entry_o: Path,
    kernel_o: Path,
    prod_elf: Path,
) -> tuple[int, str]:
    harness_o = work / "eep_kernel_harness.o"
    sim_ld = work / "sim_bss.ld"
    sim_ld.write_text(SIM_BSS_LINKER_FRAGMENT, encoding="ascii")
    sim_elf = work / "eep_kernel_sim.elf"
    run_cmd(
        [
            GCC,
            "-m2e",
            "-mb",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            f"-I{KERNEL_DIR}",
            "-c",
            "-o",
            str(harness_o),
            str(HARNESS_C),
        ]
    )
    run_cmd(
        [
            GCC,
            "-m2e",
            "-mb",
            "-Wl,-T",
            str(sim_ld),
            "-o",
            str(sim_elf),
            str(harness_o),
            str(entry_o),
            str(kernel_o),
        ]
    )

    # Complete section-level byte binding between production 0xFFFF8500 ELF and simulator ELF
    # (covers every global and static function in eep_kernel_entry.o and eep_kernel.o).
    bound_entry_bytes = bind_object_section(
        ObjectSectionSpec(entry_o, ".text.entry", "_eep_kernel_entry"), prod_elf, sim_elf, work
    )
    bound_kernel_bytes = bind_object_section(
        ObjectSectionSpec(kernel_o, ".text", "_eep_kernel_init"), prod_elf, sim_elf, work
    )

    sim_env = dict(os.environ)
    for key in (
        "VQ_SH_HIGH_RAM_LAYOUT",
        "VQ_SH_M95320_SCI2_BASE",
        "VQ_SH_M95320_CS_ADDR",
        "VQ_SH_M95320_CS_MASK",
    ):
        sim_env.pop(key, None)
    sim_env["VQ_SH_HIGH_RAM_BASE"] = f"0x{HIGH_RAM_ALIAS_BASE:08x}"
    sim_env["VQ_SH_M95320_BASE"] = f"0x{M95320_HOST_BASE:08x}"

    sim_proc = run_cmd([RUN, str(sim_elf)], env=sim_env)
    if sim_proc.stderr.strip():
        raise VerificationError(f"unexpected simulator stderr:\n{sim_proc.stderr}")
    sim_out = sim_proc.stdout.strip()
    if "VQ_SH_ELF_EEP_KERNEL status=PASS" not in sim_out:
        raise VerificationError(
            f"simulator harness did not report PASS:\n{sim_out}\n{sim_proc.stderr}"
        )
    return bound_entry_bytes + bound_kernel_bytes, sim_out


def _sync_payload_module(
    framed_image: bytes,
    entry_vec: int,
    *,
    write_payload: bool,
    check_payload: bool,
) -> str:
    expected_payload_text = render_payload_module(framed_image, entry_vec=entry_vec)
    if write_payload:
        PAYLOAD_PY.parent.mkdir(parents=True, exist_ok=True)
        PAYLOAD_PY.write_text(expected_payload_text, encoding="ascii")
    elif check_payload:
        if not PAYLOAD_PY.is_file():
            raise VerificationError(
                f"missing generated payload module {PAYLOAD_PY}; "
                "regenerate with tools/sh-elf-run/generate-targets.sh --eep-kernel"
            )
        actual_payload_text = PAYLOAD_PY.read_text(encoding="ascii")
        if actual_payload_text != expected_payload_text:
            raise VerificationError(
                f"tracked {PAYLOAD_PY.name} differs from freshly compiled SH-2E image; "
                "regenerate with tools/sh-elf-run/generate-targets.sh --eep-kernel"
            )
    return expected_payload_text


def build_and_verify(
    output_bin: Path | None = None,
    *,
    write_payload: bool = False,
    check_payload: bool = True,
    verbose: bool = False,
) -> dict[str, object]:
    with tempfile.TemporaryDirectory(prefix="vq-eep-kernel-") as tmp:
        work = Path(tmp)
        entry_o = work / "eep_kernel_entry.o"
        kernel_o = work / "eep_kernel.o"
        loop_o = work / "eep_kernel_loop.o"

        # 1. Compile kernel units once (shared identically between production and simulator).
        run_cmd(
            [
                AS,
                "--big",
                "--isa=sh2e",
                "--fatal-warnings",
                "-o",
                str(entry_o),
                str(KERNEL_DIR / "eep_kernel_entry.s"),
            ]
        )
        run_cmd([GCC, *CFLAGS, "-c", "-o", str(kernel_o), str(KERNEL_DIR / "eep_kernel.c")])
        run_cmd([GCC, *CFLAGS, "-c", "-o", str(loop_o), str(KERNEL_DIR / "eep_kernel_loop.c")])

        # 2. Link production 0xFFFF8500 ELF and build RIPEMD-160 framed image.
        prod_elf = work / "eep_kernel_prod.elf"
        prod_raw = work / "eep_kernel_prod.raw"
        run_cmd(
            [
                GCC,
                "-m2e",
                "-mb",
                "-nostdlib",
                "-nostartfiles",
                "-T",
                str(KERNEL_DIR / "eep_kernel.ld"),
                "-o",
                str(prod_elf),
                str(entry_o),
                str(kernel_o),
                str(loop_o),
            ]
        )
        run_cmd([OBJCOPY, "-O", "binary", str(prod_elf), str(prod_raw)])

        raw_body = prod_raw.read_bytes()
        framed_image = build_ram_kernel_image(raw_body)
        ok, entry_vec = verify_ram_kernel_image(framed_image)
        if not ok:
            raise VerificationError("framed production RAM-kernel failed RIPEMD-160 verification")

        _verify_production_layout(framed_image, raw_body, prod_elf, entry_vec)

        # 3. Static audit: zero internal flash controller code/constants.
        audit_no_flash_code(framed_image, prod_elf)

        # 4-6. Link simulator harness, byte-bind, and execute under sh-elf-run.
        bound_bytes, sim_out = _run_simulator_harness(work, entry_o, kernel_o, prod_elf)

        if output_bin is not None:
            output_bin.parent.mkdir(parents=True, exist_ok=True)
            output_bin.write_bytes(framed_image)

        expected_payload_text = _sync_payload_module(
            framed_image,
            entry_vec,
            write_payload=write_payload,
            check_payload=check_payload,
        )

        sha = hashlib.sha256(framed_image).hexdigest()
        if verbose:
            print(sim_out)
        print(
            f"VQ_SH_ELF_EEP_KERNEL_VERIFY status=PASS "
            f"body_bytes={len(raw_body)} framed_bytes={len(framed_image)} "
            f"entry=0x{entry_vec:08x} bound_bytes={bound_bytes} "
            f"sha256={sha[:16]}"
        )
        return {
            "body_bytes": len(raw_body),
            "framed_bytes": len(framed_image),
            "entry": entry_vec,
            "bound_bytes": bound_bytes,
            "sha256": sha,
            "payload_text": expected_payload_text,
        }


def build_payload_module() -> str:
    """Build, audit, simulate, and render eep_kernel_payload.py text."""
    result = build_and_verify(
        output_bin=None, write_payload=False, check_payload=False, verbose=False
    )
    return str(result["payload_text"])


def verify(*, verbose: bool = False) -> dict[str, object]:
    """Entry point invoked by verify_map_switching.py."""
    return build_and_verify(output_bin=None, verbose=verbose)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=None, help="Optional path to write framed 0xFFFF8500 binary"
    )
    parser.add_argument(
        "--write-payload",
        action="store_true",
        help="Regenerate tools/hitachi_flasher/eep_kernel_payload.py from the verified SH-2E image",
    )
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    try:
        build_and_verify(
            output_bin=args.output, write_payload=args.write_payload, verbose=args.verbose
        )
    except VerificationError as exc:
        print(f"VQ_SH_ELF_EEP_KERNEL_VERIFY status=FAIL error={exc}", file=sys.stderr)
        return 1
    else:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
