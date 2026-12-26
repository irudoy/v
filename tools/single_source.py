"""Check machine registry bindings and execution image pins against their owners."""

from __future__ import annotations

import argparse
import csv
import io
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb.repo import KbError

from kb import spec as kb_spec
from patches import runtime_targets
from tools import rom_supersessions
from tools.mapkit import dtc_projection

ROOT = Path(__file__).resolve().parents[1]

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

IMAGE_REGISTRY = "rom-images/roms.csv"
IDENTITY_REGISTRY = "defs/rom-identities.toml"
HOMOLOGY_REGISTRY = "rom-images/homology.toml"
CHECKSUM_REGISTRY = "patches/checksum-layouts.toml"
SUPERSESSION_REGISTRY = "defs/rom-supersessions.toml"
DTC_POLICY_REGISTRY = "defs/diagnostics/dtc-group-enable-policy.toml"
DTC_CATALOG_REGISTRY = "defs/diagnostics/vq-dtc-catalog.json"
FACTORY_SWITCHES_REGISTRY = "defs/registries/factory-config-switches.toml"
STOCK_CALIBRATIONS_REGISTRY = "defs/registries/stock-calibrations-34.toml"
ATLAS_MANIFESTS = "tools/romviz/roms/"
KB_BENCH = "tools/kb/bench.toml"
EXPORT_OWNER = "tools/rom_sources.py"
EXPORT_ROOT_COPIES = (
    "tools/kb/src/kb/l0.py",
    "tools/ghidra/program_name.py",
    "tools/ghidra/decompile.py",
)
TELEMETRY_PROFILE = "patches/can_telemetry/can-telemetry-profile.toml"
TELEMETRY_CAN_ID_COPIES = (
    ("tools/protocols/can_telemetry_schema.py", r"^MAX_BASE_CAN_ID = (0x[0-9A-Fa-f]+)$"),
    ("tools/nulz_vq_plugin/protocols.py", r"^VQ_DEFAULT_CAN_ID = (0x[0-9A-Fa-f]+)$"),
)
MAP_SWITCHING_LAYOUT = "patches/map_switching/map-switching-layout.toml"
DISPLAY_GAP_LIMIT_COPY = (
    "tools/logs/telemetry_acceptance_checks.py",
    r"^DISPLAY_GAP_LIMIT_FRAMES = (\d+)$",
)
SIMULATOR_OWNER = "tools/sh_elf_run/verify_map_switching.py"
IMAGE_SCRIPTS = (
    "tools/sh_elf_run/run.sh",
    "tools/sh_elf_run/generate-targets.sh",
)


class SourceError(Exception):
    """A registry binding or execution image pin differs from its machine owner."""


def _text(path: str | Path) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _toml(path: str | Path) -> dict[str, Any]:
    return tomllib.loads(_text(path))


def _single(path: str | Path, pattern: str) -> str:
    """Read the one capture an owning file is required to carry."""
    found = [str(match.group(1)) for match in re.finditer(pattern, _text(path), re.MULTILINE)]
    if len(found) != 1:
        raise SourceError(
            f"{path} carries {len(found)} values matching {pattern!r}, exactly one is required"
        )
    return found[0]


def _tracked_under(directory: str, *suffixes: str) -> Iterator[str]:
    """List tracked and new non-ignored files under one directory before staging."""
    git_bin = shutil.which("git") or "git"
    listed = subprocess.run(  # noqa: S603
        [git_bin, "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", directory],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8")
    for path in sorted(set(filter(None, listed.split("\0")))):
        if not (ROOT / path).is_file():
            continue
        if not suffixes or path.endswith(suffixes):
            yield path


def simulator_version() -> str:
    """Read the GDB SH simulator version required by the execution gate."""
    return _single(SIMULATOR_OWNER, r'^EXPECTED_SIMULATOR_VERSION = "(\S+)"$')


def check_execution_image() -> str:
    """Require the execution wrapper scripts to default to the pinned simulator tag."""
    expected = simulator_version()
    for path in IMAGE_SCRIPTS:
        tag = _single(path, r"^image_name=\$\{VQ_SH_ELF_IMAGE:-vq-sh-elf-run:(\S+)\}$")
        if tag != expected:
            raise SourceError(
                f"{path} runs vq-sh-elf-run:{tag}, {SIMULATOR_OWNER} requires "
                f"GDB SH simulator {expected}"
            )
    return expected


def check_shared_constants() -> None:
    """Check cross-boundary literal copies directly against their machine owners."""
    expected_root = _single(EXPORT_OWNER, r'^EXPORT_ROOT = Path\("([^"]+)"\)\.expanduser\(\)$')
    for path in EXPORT_ROOT_COPIES:
        found_root = _single(path, r'Path\("([^"]+)"\)\.expanduser\(\)')
        if found_root != expected_root:
            raise SourceError(
                f"{path} defaults Ghidra projects to {found_root}, "
                f"{EXPORT_OWNER} owns {expected_root}"
            )
    expected_can_id = int(_single(TELEMETRY_PROFILE, r"^candidate_can_id = (0x[0-9A-Fa-f]+)$"), 16)
    for path, pattern in TELEMETRY_CAN_ID_COPIES:
        found = _single(path, pattern)
        if int(found, 16) != expected_can_id:
            raise SourceError(
                f"{path} sets telemetry CAN ID to {found}, "
                f"{TELEMETRY_PROFILE} owns {expected_can_id:#X}"
            )
    feedback = _toml(MAP_SWITCHING_LAYOUT)["feedback"]
    expected_gap_frames = min(
        int(feedback["default_on_frames"]),
        int(feedback["default_off_frames"]),
    )
    gap_path, gap_pattern = DISPLAY_GAP_LIMIT_COPY
    found_gap_frames = int(_single(gap_path, gap_pattern))
    if found_gap_frames != expected_gap_frames:
        raise SourceError(
            f"{gap_path} sets DISPLAY_GAP_LIMIT_FRAMES to {found_gap_frames}, "
            f"{MAP_SWITCHING_LAYOUT} owns {expected_gap_frames}"
        )


def check_kb_questions() -> int:
    """Validate benchmark contracts directly in their machine owner."""
    questions = _toml(KB_BENCH)["question"]
    identifiers: set[int] = set()
    for question in questions:
        try:
            kb_spec.expectations(question)
            kb_spec.needs(question)
        except KbError as error:
            raise SourceError(f"{KB_BENCH}: {error}") from error
        number = question.get("id")
        if not isinstance(number, int) or number in identifiers:
            raise SourceError(f"{KB_BENCH}: duplicate or invalid question id {number!r}")
        identifiers.add(number)
        if not isinstance(question.get("budget"), int) or question["budget"] <= 0:
            raise SourceError(f"{KB_BENCH}: question {number} requires a positive budget")
        if not isinstance(question.get("command"), str) or not question["command"].startswith(
            "kb "
        ):
            raise SourceError(f"{KB_BENCH}: question {number} requires a KB command")
    return len(questions)


def _image_rows() -> list[dict[str, str]]:
    return [
        {str(key): str(val) for key, val in row.items() if key is not None}
        for row in csv.DictReader(io.StringIO(_text(IMAGE_REGISTRY)))
    ]


def _row_stage(row: Mapping[str, str | None]) -> str:
    rom = row.get("rom")
    if rom is None or not rom:
        return ""
    return (row.get("stage") or "").strip() or "active"


def registered_labels(*, include_parked: bool = False) -> tuple[str, ...]:
    all_labels = [row["rom"] for row in _image_rows() if row["rom"]]
    if len(all_labels) != len(set(all_labels)):
        raise SourceError(f"{IMAGE_REGISTRY} repeats a ROM label")
    if include_parked:
        return tuple(all_labels)
    return tuple(row["rom"] for row in _image_rows() if row["rom"] and _row_stage(row) != "parked")


def _layout_labels() -> frozenset[str]:
    labels = [
        rom for layout in _toml(CHECKSUM_REGISTRY)["layout"].values() for rom in layout["roms"]
    ]
    if len(labels) != len(set(labels)):
        raise SourceError(f"{CHECKSUM_REGISTRY} assigns a ROM to two layouts")
    return frozenset(labels)


def _homology_members() -> dict[str, frozenset[str]]:
    return {
        name: frozenset(family["members"])
        for name, family in _toml(HOMOLOGY_REGISTRY)["family"].items()
    }


RUNTIME_FAMILIES = (
    (runtime_targets.EXACT_FAMILY, runtime_targets.EXACT_ROMS),
    (runtime_targets.RELOCATED_8MFK_FAMILY, runtime_targets.RELOCATED_8MFK_ROMS),
    (runtime_targets.SH7059_1ND_FAMILY, runtime_targets.SH7059_1ND_ROMS),
    (runtime_targets.SH7059_1ME3B_FAMILY, runtime_targets.SH7059_1ME3B_ROMS),
    (runtime_targets.SH7059_1EK7A_FAMILY, runtime_targets.SH7059_1EK7A_ROMS),
    (runtime_targets.SH7058_JK78C_FAMILY, runtime_targets.SH7058_JK78C_ROMS),
)


def _check_runtime_families(members: Mapping[str, frozenset[str]]) -> None:
    for family, roms in RUNTIME_FAMILIES:
        if not set(roms) <= members.get(family, frozenset()):
            raise SourceError(
                f"patches/runtime_targets.py places {sorted(roms)} in {family}, "
                f"{HOMOLOGY_REGISTRY} declares {sorted(members.get(family, ()))}"
            )


def _check_supersessions(
    labels: frozenset[str],
    identities: frozenset[str],
    layouts: frozenset[str],
    exact_code_roms: frozenset[str],
) -> None:
    try:
        supersessions = rom_supersessions.parse_registry(
            _toml(SUPERSESSION_REGISTRY),
            source_name=SUPERSESSION_REGISTRY,
        )
    except rom_supersessions.SupersessionError as error:
        raise SourceError(str(error)) from error
    overlap = frozenset(supersessions) & exact_code_roms
    if overlap:
        raise SourceError(
            f"{SUPERSESSION_REGISTRY} sources {sorted(overlap)} collide with {HOMOLOGY_REGISTRY}"
        )
    for source, entry in supersessions.items():
        if entry.target not in labels:
            raise SourceError(
                f"{SUPERSESSION_REGISTRY} target {entry.target} for {source} "
                f"is not an active image in {IMAGE_REGISTRY}"
            )
        if entry.target not in identities:
            raise SourceError(
                f"{SUPERSESSION_REGISTRY} target {entry.target} for {source} "
                f"is missing from {IDENTITY_REGISTRY}"
            )
        if entry.target not in layouts:
            raise SourceError(
                f"{SUPERSESSION_REGISTRY} target {entry.target} for {source} "
                f"has no layout in {CHECKSUM_REGISTRY}"
            )


_FACTORY_SWITCH_KB_OWNERS: tuple[tuple[str, str], ...] = (
    ("developer_immobilizer", "kb/const/developer_immobilizer_flag.toml"),
    ("cruise_control_switch", "kb/const/ascd_and_torque_control_option_flags.toml"),
    ("obd_monitor_config", "kb/const/obd_monitor_config_flags.toml"),
    ("ltft_in_ol_flags", "kb/tbl/bank_base_ltft_config.toml"),
    ("knock_sensor_config", "kb/tbl/knock_selector_config.toml"),
    (
        "vehicle_global_feature_option_flags",
        "kb/const/vehicle_global_feature_option_flags.toml",
    ),
    (
        "drivetrain_vdc_and_etc_option_flags",
        "kb/const/drivetrain_vdc_and_etc_option_flags.toml",
    ),
    (
        "can_body_and_electrical_option_flags",
        "kb/const/can_body_and_electrical_option_flags.toml",
    ),
)


def _check_layout_registries(homology_layouts: frozenset[str]) -> None:
    factory_raw = _toml(FACTORY_SWITCHES_REGISTRY).get("layout") or {}
    factory_layouts = frozenset(factory_raw)
    if factory_layouts != homology_layouts:
        raise SourceError(
            f"{FACTORY_SWITCHES_REGISTRY} declares layouts {sorted(factory_layouts)}, "
            f"{HOMOLOGY_REGISTRY} requires {sorted(homology_layouts)}"
        )
    for field_name, kb_path in _FACTORY_SWITCH_KB_OWNERS:
        kb_syms = {
            str(sym["layout"]): int(str(sym["address"]), 16)
            for sym in (_toml(kb_path).get("symbol") or ())
        }
        for lid in sorted(homology_layouts):
            reg_addr = int(factory_raw[lid][field_name])
            kb_addr = kb_syms.get(lid)
            if kb_addr != reg_addr:
                raise SourceError(
                    f"{FACTORY_SWITCHES_REGISTRY} {lid}.{field_name}=0x{reg_addr:05X} "
                    f"differs from {kb_path} ({kb_addr!r})"
                )
    stock_cal_layouts = frozenset(
        lid
        for table in (_toml(STOCK_CALIBRATIONS_REGISTRY).get("table") or ())
        for lid in (table.get("addr") or ())
    )
    if stock_cal_layouts != homology_layouts:
        raise SourceError(
            f"{STOCK_CALIBRATIONS_REGISTRY} covers layouts {sorted(stock_cal_layouts)}, "
            f"{HOMOLOGY_REGISTRY} requires {sorted(homology_layouts)}"
        )


def _check_dtc_projections(
    labels: frozenset[str],
    canonical_inheritors: frozenset[str],
) -> None:
    del labels, canonical_inheritors
    registries = frozenset(
        Path(path).name.removesuffix(".dtc.csv") for path in _tracked_under("defs", ".dtc.csv")
    )
    expected_ledgers = frozenset({dtc_projection.SOURCE_ROM})
    if registries != expected_ledgers:
        raise SourceError(
            f"defs holds DTC CSV registries for {sorted(registries)}, "
            f"expected only canonical KB ledger {sorted(expected_ledgers)} "
            f"(per-ROM DTC switches are generated from {DTC_POLICY_REGISTRY})"
        )
    policy_layouts_raw = _toml(DTC_POLICY_REGISTRY).get("layout") or {}
    policy_layouts = frozenset(policy_layouts_raw)
    homology_layouts = frozenset(
        layout_id
        for family in _toml(HOMOLOGY_REGISTRY)["family"].values()
        for layout_id in (family.get("layouts") or {})
    )
    if policy_layouts != homology_layouts:
        raise SourceError(
            f"{DTC_POLICY_REGISTRY} declares layouts {sorted(policy_layouts)}, "
            f"{HOMOLOGY_REGISTRY} requires {sorted(homology_layouts)}"
        )
    rom_dtc_layouts = _toml(Path("refs/diagnostics/rom-dtc/layouts.toml")).get("layout") or ()
    if not isinstance(rom_dtc_layouts, list) or not rom_dtc_layouts:
        raise SourceError("refs/diagnostics/rom-dtc/layouts.toml is missing [[layout]] entries")
    seen_ref_layouts: set[str] = set()
    for ref_entry in rom_dtc_layouts:
        rom_id = str(ref_entry.get("rom") or "").strip()
        layout_id = str(ref_entry.get("layout") or "").strip()
        if layout_id not in policy_layouts_raw:
            raise SourceError(
                f"refs/diagnostics/rom-dtc/layouts.toml ({rom_id}) references unknown "
                f"layout {layout_id!r} absent from {DTC_POLICY_REGISTRY}"
            )
        seen_ref_layouts.add(layout_id)
        pol_entry = policy_layouts_raw[layout_id]
        expected_geom = (
            int(pol_entry["descriptor_start"]),
            int(pol_entry["descriptor_count"]),
            int(pol_entry["pointer_start"]),
            int(pol_entry["group_enable_start"]),
            int(pol_entry["group_enable_length"]),
        )
        actual_geom = (
            int(ref_entry["descriptor_start"]),
            int(ref_entry["count"]),
            int(ref_entry["pointer_start"]),
            int(ref_entry["group_enable_start"]),
            int(ref_entry["group_enable_length"]),
        )
        if actual_geom != expected_geom:
            raise SourceError(
                f"DTC geometry mismatch for {rom_id} ({layout_id}): "
                f"refs/diagnostics/rom-dtc/layouts.toml={actual_geom} != "
                f"{DTC_POLICY_REGISTRY}={expected_geom}"
            )
    if seen_ref_layouts != policy_layouts:
        raise SourceError(
            f"refs/diagnostics/rom-dtc/layouts.toml covers layouts {sorted(seen_ref_layouts)}, "
            f"{DTC_POLICY_REGISTRY} requires {sorted(policy_layouts)}"
        )
    if not (ROOT / DTC_CATALOG_REGISTRY).is_file():
        raise SourceError(f"missing {DTC_CATALOG_REGISTRY}")
    _check_layout_registries(homology_layouts)


def check_rom_registries() -> int:
    """Hold every ROM label set to the image registry and to its family."""
    labels = frozenset(registered_labels())
    manifests = frozenset(Path(path).stem for path in _tracked_under(ATLAS_MANIFESTS, ".toml"))
    if manifests != labels:
        raise SourceError(
            f"atlas manifests {sorted(manifests)} differ from the images "
            f"{sorted(labels)} of {IMAGE_REGISTRY}"
        )
    identities = frozenset(_toml(IDENTITY_REGISTRY)["rom"])
    layouts = _layout_labels()
    for registry, found in (
        (IDENTITY_REGISTRY, identities),
        (CHECKSUM_REGISTRY, layouts),
    ):
        if not found <= labels:
            raise SourceError(f"{registry} names unregistered images {sorted(found - labels)}")
    if not identities <= layouts:
        raise SourceError(
            f"definition targets {sorted(identities - layouts)} have no "
            f"layout in {CHECKSUM_REGISTRY}"
        )
    _check_runtime_families(_homology_members())
    homology_families = _toml(HOMOLOGY_REGISTRY)["family"]
    canonical_inheritors = frozenset(
        member
        for family in homology_families.values()
        if family.get("kind") == "exact-code"
        and family.get("same_address_inheritance")
        and family.get("canonical") == dtc_projection.SOURCE_ROM
        for member in family.get("members", ())
        if member != dtc_projection.SOURCE_ROM
    )
    exact_code_roms = frozenset(
        member
        for family in homology_families.values()
        if family.get("kind") == "exact-code" and family.get("same_address_inheritance")
        for member in family.get("members", ())
    )
    if canonical_inheritors != set(dtc_projection.INHERITED_ROMS):
        raise SourceError(
            f"tools/mapkit/dtc_projection.py shares the canonical registry with "
            f"{sorted(dtc_projection.INHERITED_ROMS)}, {HOMOLOGY_REGISTRY} "
            f"declares {sorted(canonical_inheritors)}"
        )
    _check_supersessions(labels, identities, layouts, exact_code_roms)
    _check_dtc_projections(labels, canonical_inheritors)
    return len(labels)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate machine registry bindings and execution image pins",
    )
    parser.parse_args(argv)
    try:
        check_execution_image()
        check_shared_constants()
        check_kb_questions()
        check_rom_registries()
    except (
        SourceError,
        dtc_projection.DtcProjectionError,
        OSError,
        ValueError,
        KeyError,
    ) as error:
        print(f"single source: {error}", file=sys.stderr)
        return 1
    print("single source: machine registries and execution image pins match")
    return 0


if __name__ == "__main__":
    sys.exit(main())
