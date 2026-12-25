"""Validate the exact JK08A CAN Telemetry v3 producer binding and generate
wire artifacts (pointer tables, host schema, C identity header, Dynamic Watch
catalog, and specification slot tables)."""

from __future__ import annotations

import argparse
import json
import stat
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import registry  # noqa: E402
from patches.can_telemetry import can_telemetry_watch_catalog  # noqa: E402
from tools.protocols import can_telemetry, can_telemetry_schema  # noqa: E402

DEFAULT_SOURCE = Path(__file__).with_name("can-telemetry-profile.toml")
DEFAULT_TABLES = Path(__file__).with_name("can-telemetry-tables.s")
DEFAULT_SCHEMA = ROOT / "defs" / "telemetry" / "can-telemetry-schema.json"
DEFAULT_IDENTITY = Path(__file__).with_name("can-telemetry-identity.h")
DEFAULT_WATCH_CATALOG = can_telemetry_watch_catalog.DEFAULT_OUTPUT
DEFAULT_SPECIFICATION = Path(__file__).with_name("can-telemetry.md")
SPECIFICATION_SECTION = "telemetry-slots"
GENERATE_COMMAND = "uv run python patches/can_telemetry/can_telemetry_profile.py"
RESERVATIONS = Path(__file__).resolve().parents[1] / "jk08a-runtime-reservations.toml"
RUNTIME_STATE_OWNERS = registry.RUNTIME_STATE_OWNERS
SOURCE_LABELS = {"ecu_ram": "ECU RAM", "rom_configuration": "ROM configuration"}


@dataclass(frozen=True)
class FrameSpec:
    frame: int
    name: str
    rate_div: int
    phase: int

    def wire(self) -> dict[str, int | str]:
        return {
            "frame": self.frame,
            "name": self.name,
            "rate_div": self.rate_div,
            "phase": self.phase,
        }


@dataclass(frozen=True)
class Field:
    name: str
    frame: int
    offset: int
    width: int
    source: int
    kind: str
    signed: bool
    scale: str
    dashboard: dict[str, object] | None = dataclass_field(default=None, compare=False)

    @property
    def byte_sources(self) -> tuple[int, ...]:
        return tuple(self.source + index for index in range(self.width))


@dataclass(frozen=True)
class Manifest:
    schema_version: int
    rom: str
    protocol_version: int
    byte_order: str
    mailbox: int
    candidate_can_id: int
    control_can_id_offset: int
    candidate_tick_divisor: int
    base_tick_numerator: int
    pphi_hz: int
    core_frame_count: int
    watch_frame_offset: int
    watch_max_groups: int
    watch_max_bytes_per_group: int
    table_address: int
    table_end: int
    configuration_address: int
    state_address: int
    frames: tuple[FrameSpec, ...]
    fields: tuple[Field, ...]
    schema_crc16: int

    @property
    def frame_by_index(self) -> dict[int, FrameSpec]:
        return {item.frame: item for item in self.frames}

    @property
    def frame_sources(self) -> tuple[int | None, ...]:
        slots: dict[tuple[int, int], int | None] = {
            (frame, offset): None for frame in range(self.core_frame_count) for offset in range(8)
        }
        for field in self.fields:
            for index, address in enumerate(field.byte_sources):
                slots[(field.frame, field.offset + index)] = address
        return tuple(
            slots[(frame, offset)] for frame in range(self.core_frame_count) for offset in range(8)
        )


def _require_keys(
    table: object,
    required: Iterable[str],
    optional: Iterable[str],
    context: str,
) -> None:
    if not isinstance(table, dict):
        raise ValueError(f"{context}: expected a TOML table")  # noqa: TRY004
    actual = set(table)
    required_set = set(required)
    allowed = required_set | set(optional)
    if not required_set <= actual or not actual <= allowed:
        raise ValueError(
            f"{context}: fields differ; missing={sorted(required_set - actual)}; "
            f"extra={sorted(actual - allowed)}"
        )


def _active_ram(path: Path | str = RESERVATIONS) -> tuple[tuple[str, int, int], ...]:
    with Path(path).open("rb") as source:
        ledger = tomllib.load(source)
    return tuple(
        (str(row["owner"]), int(row["start"]), int(row["end"])) for row in ledger["active_ram"]
    )


def _runtime_state_spans(path: Path | str = RESERVATIONS) -> tuple[tuple[int, int], ...]:
    allocations = _active_ram(path)
    spans = tuple(
        (start, end) for owner, start, end in allocations if owner in RUNTIME_STATE_OWNERS
    )
    missing = sorted(set(RUNTIME_STATE_OWNERS) - {owner for owner, _s, _e in allocations})
    if missing:
        raise ValueError(f"{Path(path).name}: no active runtime state span of {', '.join(missing)}")
    return spans


def _parse_field(
    raw: Mapping[str, object],
    *,
    context: str,
    core_frame_count: int,
    config_addr: int,
    runtime_spans: Sequence[tuple[int, int]],
) -> Field:
    required = {"name", "frame", "offset", "width", "source", "kind", "signed", "scale"}
    _require_keys(raw, required, ("dashboard",), context)
    name = raw["name"]
    frame = raw["frame"]
    offset = raw["offset"]
    width = raw["width"]
    source = raw["source"]
    kind = raw["kind"]
    signed = raw["signed"]
    scale = raw["scale"]
    dashboard = raw.get("dashboard")
    if (
        not isinstance(name, str)
        or not name
        or type(frame) is not int
        or not 0 <= frame < core_frame_count
        or type(offset) is not int
        or not 0 <= offset <= 7
        or type(width) is not int
        or not 1 <= width <= 4
        or offset + width > 8
        or type(source) is not int
        or type(signed) is not bool
        or not isinstance(scale, str)
        or not scale
        or not isinstance(kind, str)
        or kind not in {"ecu_ram", "telemetry_state", "runtime_state", "rom_configuration"}
        or (dashboard is not None and not isinstance(dashboard, dict))
    ):
        raise ValueError(f"{context}: invalid field contract")
    field = Field(
        name=name,
        frame=frame,
        offset=offset,
        width=width,
        source=source,
        kind=kind,
        signed=signed,
        scale=scale,
        dashboard=dashboard,
    )
    if field.kind == "ecu_ram" and not (
        field.source >= 0xFFFF1000 and field.source + field.width <= 0xFFFF5D00
    ):
        raise ValueError(f"{context}: ECU RAM source is outside the safe application range")
    if field.kind == "telemetry_state" and not any(
        start <= field.source and field.source + field.width <= end
        for start, end in ((0xFFFF5E00, 0xFFFF5E20), (0xFFFF5EB0, 0xFFFF5EC0))
    ):
        raise ValueError(f"{context}: telemetry source is outside state or watch header RAM")
    if field.kind == "runtime_state" and not any(
        start <= field.source and field.source + field.width <= end for start, end in runtime_spans
    ):
        raise ValueError(f"{context}: runtime state source is outside active runtime RAM")
    if field.kind == "rom_configuration" and not (
        config_addr <= field.source and field.source + field.width <= config_addr + 16
    ):
        raise ValueError(f"{context}: ROM source lies outside configuration")
    return field


def load_manifest(path: Path | str = DEFAULT_SOURCE) -> Manifest:
    path = Path(path)
    st = path.stat()
    res_path = Path(RESERVATIONS)
    res_st = res_path.stat()
    return _load_manifest_cached(
        (path.resolve(), st.st_mtime_ns, st.st_size),
        (res_path.resolve(), res_st.st_mtime_ns, res_st.st_size),
    )


@cache
def _load_manifest_cached(
    source_key: tuple[Path, int, int],
    _res_key: tuple[Path, int, int],
) -> Manifest:
    path = source_key[0]
    with path.open("rb") as source:
        raw = tomllib.load(source)
    root_keys = {
        "schema_version",
        "rom",
        "protocol_version",
        "byte_order",
        "mailbox",
        "candidate_can_id",
        "control_can_id_offset",
        "candidate_tick_divisor",
        "base_tick_numerator",
        "pphi_hz",
        "core_frame_count",
        "watch_frame_offset",
        "watch_max_groups",
        "watch_max_bytes_per_group",
        "table_address",
        "table_end",
        "configuration_address",
        "state_address",
        "frame",
        "field",
    }
    _require_keys(raw, root_keys, (), path.name)
    if (
        raw["schema_version"] != 3
        or raw["rom"] != "JK08A"
        or raw["protocol_version"] != 3
        or raw["byte_order"] != "big"
        or raw["mailbox"] != 26
        or not 1 <= raw["candidate_can_id"] <= can_telemetry_schema.MAX_BASE_CAN_ID
        or raw["control_can_id_offset"] != can_telemetry_schema.CONTROL_CAN_ID_OFFSET
        or not 1 <= raw["candidate_tick_divisor"] <= 0xFF
        or raw["base_tick_numerator"] != 204800
        or raw["pphi_hz"] != 20_000_000
        or raw["core_frame_count"] != 9
        or raw["watch_frame_offset"] != 9
        or raw["watch_max_groups"] != 4
        or raw["watch_max_bytes_per_group"] != 7
        or raw["table_address"] != 0x000D4C00
        or raw["table_end"] != 0x000D4E00
        or raw["configuration_address"] != 0x000D4E00
        or raw["state_address"] != 0xFFFF5E00
    ):
        raise ValueError(f"{path.name}: fixed transport contract differs")

    frame_list: list[FrameSpec] = []
    for index, item in enumerate(raw["frame"]):
        _require_keys(item, {"frame", "name", "rate_div", "phase"}, (), f"frame[{index}]")
        spec = FrameSpec(item["frame"], item["name"], item["rate_div"], item["phase"])
        if (
            type(spec.frame) is not int
            or spec.frame != index
            or not isinstance(spec.name, str)
            or not spec.name
            or spec.rate_div not in (1, 2, 4, 8)
            or type(spec.phase) is not int
            or not 0 <= spec.phase < spec.rate_div
        ):
            raise ValueError(f"frame[{index}]: invalid schedule contract")
        frame_list.append(spec)
    frames = tuple(frame_list)
    if len(frames) != raw["core_frame_count"]:
        raise ValueError("frame count does not match core_frame_count")

    runtime_spans = _runtime_state_spans()
    fields = tuple(
        _parse_field(
            item,
            context=f"field[{index}]",
            core_frame_count=raw["core_frame_count"],
            config_addr=raw["configuration_address"],
            runtime_spans=runtime_spans,
        )
        for index, item in enumerate(raw["field"])
    )
    if len({field.name for field in fields}) != len(fields):
        raise ValueError("field names are not unique")

    crc_doc = {
        "protocol_version": raw["protocol_version"],
        "frames": [item.wire() for item in frames],
        "fields": [
            {
                "frame": f.frame,
                "offset": f.offset,
                "width": f.width,
                "signed": f.signed,
            }
            for f in fields
        ],
    }
    crc16 = can_telemetry_schema.schema_crc16(crc_doc)
    manifest = Manifest(
        schema_version=raw["schema_version"],
        rom=raw["rom"],
        protocol_version=raw["protocol_version"],
        byte_order=raw["byte_order"],
        mailbox=raw["mailbox"],
        candidate_can_id=raw["candidate_can_id"],
        control_can_id_offset=raw["control_can_id_offset"],
        candidate_tick_divisor=raw["candidate_tick_divisor"],
        base_tick_numerator=raw["base_tick_numerator"],
        pphi_hz=raw["pphi_hz"],
        core_frame_count=raw["core_frame_count"],
        watch_frame_offset=raw["watch_frame_offset"],
        watch_max_groups=raw["watch_max_groups"],
        watch_max_bytes_per_group=raw["watch_max_bytes_per_group"],
        table_address=raw["table_address"],
        table_end=raw["table_end"],
        configuration_address=raw["configuration_address"],
        state_address=raw["state_address"],
        frames=frames,
        fields=fields,
        schema_crc16=crc16,
    )
    _validate_coverage(manifest)
    return manifest


def _validate_coverage(manifest: Manifest) -> None:
    occupied: dict[tuple[int, int], str] = {}
    for field in manifest.fields:
        for index in range(field.width):
            key = (field.frame, field.offset + index)
            if key in occupied:
                raise ValueError(f"frame byte {key} is assigned more than once")
            occupied[key] = field.name
    for frame in range(manifest.core_frame_count):
        missing = [offset for offset in range(8) if (frame, offset) not in occupied]
        if missing:
            raise ValueError(f"frame {frame} lacks source bytes {missing}")
    if len(manifest.frame_sources) != manifest.core_frame_count * 8 or any(
        item is None for item in manifest.frame_sources
    ):
        raise ValueError("core frame pointer table is incomplete")


def render_tables(manifest: Manifest) -> str:
    lines = [
        "// Generated from can-telemetry-profile.toml. Do not edit.",
        "// 9 core Multi-ID frames x 8 byte-source pointers = 72 pointers (288 bytes).",
        "// Frame f starts at telemetry_frame_source_table + (f << 5).",
        "",
        f".org 0x{manifest.table_address:08X}",
        "telemetry_frame_source_table:",
    ]
    for frame in manifest.frames:
        start = frame.frame * 8
        raw_values = manifest.frame_sources[start : start + 8]
        values = [value for value in raw_values if value is not None]
        if len(values) != 8:
            raise ValueError(f"frame {frame.frame} pointer table is incomplete")
        lines.append(
            f"// Frame {frame.frame} (base+0x{frame.frame:X}, {frame.name}, "
            f"div={frame.rate_div}, phase={frame.phase})"
        )
        lines.append(".long " + ", ".join(f"0x{value:08X}" for value in values))
    return "\n".join(lines) + "\n"


_DEAD_TK_DASHBOARD_KEYS = frozenset({"feed", "order", "panel", "panel_label"})


def _field_json(field: Field) -> dict[str, object]:
    try:
        terms = can_telemetry_schema.scale_terms(field.scale)
    except ValueError as error:
        raise ValueError(f"{field.name}: {error}") from error
    result: dict[str, object] = {
        "name": field.name,
        "frame": field.frame,
        "offset": field.offset,
        "width": field.width,
        "signed": field.signed,
        "scale": field.scale,
        **terms,
    }
    if field.dashboard is not None:
        cleaned = {k: v for k, v in field.dashboard.items() if k not in _DEAD_TK_DASHBOARD_KEYS}
        if cleaned:
            result["dashboard"] = cleaned
    return result


def render_schema(manifest: Manifest) -> str:
    commands = {
        name: payload.hex().upper()
        for name, payload in sorted(can_telemetry_schema.STATIC_CONTROL_PAYLOADS.items())
    }
    document = {
        "schema_version": manifest.schema_version,
        "protocol_version": manifest.protocol_version,
        "schema_crc16": f"0x{manifest.schema_crc16:04X}",
        "byte_order": manifest.byte_order,
        "frame": {
            "format": "standard_11_bit_classical_can",
            "dlc": 8,
            "default_base_can_id": f"0x{manifest.candidate_can_id:03X}",
            "base_tick_hz": manifest.pphi_hz / manifest.base_tick_numerator,
        },
        "control": {
            "format": "standard_11_bit_classical_can",
            "dlc": 8,
            "can_id": can_telemetry_schema.CONTROL_CAN_ID_EXPRESSION,
            "maximum_base_can_id": f"0x{can_telemetry_schema.MAX_BASE_CAN_ID:03X}",
            "commands": commands,
            "opcodes": {
                "start": f"0x{can_telemetry_schema.OPCODE_START:02X}",
                "stop": f"0x{can_telemetry_schema.OPCODE_STOP:02X}",
                "autostart": f"0x{can_telemetry_schema.OPCODE_AUTOSTART:02X}",
                "watch_clear": f"0x{can_telemetry_schema.OPCODE_WATCH_CLEAR:02X}",
                "watch_slot": f"0x{can_telemetry_schema.OPCODE_WATCH_SLOT:02X}",
                "watch_commit": f"0x{can_telemetry_schema.OPCODE_WATCH_COMMIT:02X}",
            },
        },
        "watch": {
            "frame_offset": manifest.watch_frame_offset,
            "max_groups": manifest.watch_max_groups,
            "max_bytes_per_group": manifest.watch_max_bytes_per_group,
            "allowed_dividers": list(can_telemetry_schema.WATCH_ALLOWED_DIVIDERS),
            "header": "(sub_group << 6) | (generation & 0x3F)",
        },
        "frames": [frame.wire() for frame in manifest.frames],
        "fields": [
            _field_json(field)
            for field in sorted(manifest.fields, key=lambda item: (item.frame, item.offset))
        ],
    }
    try:
        can_telemetry.parse_schema(document)
    except can_telemetry.DecodeError as error:
        raise ValueError(f"the host rejects the rendered v3 schema: {error}") from error
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def render_identity(manifest: Manifest) -> str:
    from patches.can_telemetry import can_telemetry as cfg_mod  # noqa: PLC0415  # circular with patches.can_telemetry

    record = cfg_mod.Configuration(
        enabled=True,
        can_id=manifest.candidate_can_id,
        tick_divisor=manifest.candidate_tick_divisor,
    ).to_bytes(manifest)
    lines = [
        "// Generated from can-telemetry-profile.toml. Do not edit.",
        "// Wire identity of CAN Telemetry v3. Capture and control guards compare",
        "// the ROM configuration record against these symbols, and the SH-2E",
        "// harness installs TELEMETRY_CONFIGURATION.",
        "",
        f"#define TELEMETRY_PROTOCOL_VERSION 0x{manifest.protocol_version:02X}",
        f"#define TELEMETRY_CORE_FRAME_COUNT 0x{manifest.core_frame_count:02X}",
        f"#define TELEMETRY_WATCH_FRAME_OFFSET 0x{manifest.watch_frame_offset:02X}",
        f"#define TELEMETRY_SCHEMA_CRC 0x{manifest.schema_crc16:04X}",
        f"#define TELEMETRY_MAX_BASE_CAN_ID 0x{can_telemetry_schema.MAX_BASE_CAN_ID:04X}",
        f"#define TELEMETRY_CONTROL_CAN_ID_OFFSET 0x{manifest.control_can_id_offset:02X}",
        "#define TELEMETRY_CONFIGURATION { "
        + ", ".join(f"0x{value:02X}" for value in record)
        + " }",
    ]
    return "\n".join(lines) + "\n"


def _source_label(field: Field, allocations: Sequence[tuple[str, int, int]]) -> str:
    if field.kind in SOURCE_LABELS:
        where = SOURCE_LABELS[field.kind]
    else:
        owners = [
            owner
            for owner, start, end in allocations
            if start <= field.source and field.source + field.width <= end
        ]
        if len(owners) != 1:
            raise ValueError(f"{field.name}: source lies in no single active RAM allocation")
        where = f"`{owners[0]}` RAM"
    return f"{where} `0x{field.source:08X}`"


def render_specification(manifest: Manifest, reservations: Path | str = RESERVATIONS) -> str:
    allocations = _active_ram(reservations)
    base_hz = manifest.pphi_hz / manifest.base_tick_numerator
    lines = [
        "",
        "Core Multi-ID frames (`base_can_id + 0..8`, 72 data bytes, 0 padding):",
        "",
        "| Frame | CAN ID (default) | Rate | Phase | Bytes | Field | Type | Source | Scale |",
        "| ---: | --- | ---: | ---: | ---: | --- | --- | --- | --- |",
    ]
    by_frame = manifest.frame_by_index
    for field in sorted(manifest.fields, key=lambda item: (item.frame, item.offset)):
        fspec = by_frame[field.frame]
        last = field.offset + field.width - 1
        span = str(field.offset) if last == field.offset else f"{field.offset}..{last}"
        hz = base_hz / fspec.rate_div
        cells = (
            str(field.frame),
            f"`0x{manifest.candidate_can_id + field.frame:03X}`",
            f"{hz:.2f} Hz",
            str(fspec.phase),
            span,
            f"`{field.name}`",
            f"{'s' if field.signed else 'u'}{8 * field.width}",
            _source_label(field, allocations),
            field.scale.replace("|", "\\|"),
        )
        lines.append("| " + " | ".join(cells) + " |")
    lines.append("")
    return "\n".join(lines) + "\n"


def update_section(path: Path | str, section: str, body: str) -> str:
    begin = f"<!-- {section}:begin -->"
    end = f"<!-- {section}:end -->"
    text = Path(path).read_text(encoding="utf-8")
    start = text.index(begin) + len(begin)
    finish = text.index(end, start)
    return text[:start] + "\n" + body + text[finish:]


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    if path.is_file() and path.read_bytes() == data:
        return
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(data)
        tmp_path.chmod(mode)
        tmp_path.replace(path)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def generate(  # noqa: PLR0913
    *,
    source: Path | str = DEFAULT_SOURCE,
    tables: Path | str = DEFAULT_TABLES,
    schema: Path | str = DEFAULT_SCHEMA,
    identity: Path | str = DEFAULT_IDENTITY,
    watch_catalog: Path | str = DEFAULT_WATCH_CATALOG,
    specification: Path | str = DEFAULT_SPECIFICATION,
    check: bool = False,
) -> Manifest:
    manifest = load_manifest(source)
    outputs = (
        (Path(tables), render_tables(manifest)),
        (Path(schema), render_schema(manifest)),
        (Path(identity), render_identity(manifest)),
        (Path(watch_catalog), can_telemetry_watch_catalog.render_catalog()),
        (
            Path(specification),
            update_section(specification, SPECIFICATION_SECTION, render_specification(manifest)),
        ),
    )
    if check:
        stale = [
            path.as_posix()
            for path, expected in outputs
            if not path.is_file() or path.read_bytes() != expected.encode("utf-8")
        ]
        if stale:
            raise ValueError(
                "stale telemetry projections: "
                + ", ".join(stale)
                + f"; regenerate them with {GENERATE_COMMAND}"
            )
        return manifest
    for path, expected in outputs:
        _write_bytes_atomic(path, expected.encode("utf-8"))
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--tables", type=Path, default=DEFAULT_TABLES)
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    parser.add_argument("--identity", type=Path, default=DEFAULT_IDENTITY)
    parser.add_argument("--watch-catalog", type=Path, default=DEFAULT_WATCH_CATALOG)
    parser.add_argument("--specification", type=Path, default=DEFAULT_SPECIFICATION)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)

    try:
        manifest = generate(
            source=args.source,
            tables=args.tables,
            schema=args.schema,
            identity=args.identity,
            watch_catalog=args.watch_catalog,
            specification=args.specification,
            check=args.check,
        )
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    status = "status=PASS" if args.check else "generated"
    print(
        f"{status} rom={manifest.rom} protocol={manifest.protocol_version} "
        f"schema_crc16=0x{manifest.schema_crc16:04X} frames={manifest.core_frame_count} "
        f"fields={len(manifest.fields)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
