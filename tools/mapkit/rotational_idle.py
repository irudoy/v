"""Definition projection for the exact-family Rotational Idle configuration.

The runtime stores its map-enable mask, global engineering controller controls,
and five map slots in a validated RICF v2 record (`patches/rotational_idle/rotational_idle.py`).
This module projects the editable fields into the definition model
(`defs/rom-defs/`) backed by
the canonical executable layout. Header magic,
schema version, dual 0xA55A sentinels, and reserved bytes remain hidden. This
module does not write definitions or ROM images.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from patches.rotational_idle import rotational_idle as contract
from patches.rotational_idle import rotational_idle_layout

ENABLE_MASK_OFFSET = 0x05


@dataclass(frozen=True)
class Control:
    key: str
    offset: int
    storagetype: str
    semantics: str
    units: str
    scale_expr: str
    to_byte: str
    note: str
    name: str
    category: str
    order: int
    axis_label: str
    fmt: str
    fine: float
    coarse: float


CONTROLS = (
    Control(
        "q_max",
        0x06,
        "uint8",
        "Engineering parameter: global upper limit on rotating cylinder fuel-cut fraction",
        "%",
        "x*100/256",
        "x*256/100",
        "Applies to all 5 maps. Caps how many cylinders on average the PI "
        "controller may skip per 6-event cycle (default 75.0% = 192/256). "
        "Valid range: 0..217 raw counts (0..84.8%), guaranteeing at least one "
        "fired cylinder per 6-event cycle.",
        "Rotational Idle Maximum Cut Fraction (Engineering)",
        "Rotational Idle / Engineering",
        910900,
        "Max cut fraction (engineering)",
        "0.0",
        0.390625,
        3.90625,
    ),
    Control(
        "kp_q8",
        0x08,
        "uint16",
        "Engineering parameter: PI controller proportional gain on native RPM error",
        "raw",
        "x",
        "x",
        "Controls immediate fuel-cut response to RPM overshoot above target. "
        "Proportional cut term is (error_counts * kp_q8) >> 4 in 1/256 cut "
        "fraction units (default 32). Valid range: 0..1024.",
        "Rotational Idle PI Proportional Gain (Engineering)",
        "Rotational Idle / Engineering",
        910910,
        "PI proportional gain (engineering)",
        "0",
        1,
        8,
    ),
    Control(
        "ki_q8",
        0x0A,
        "uint16",
        "Engineering parameter: PI controller integral gain on native RPM error",
        "raw",
        "x",
        "x",
        "Eliminates steady-state RPM offset by integrating (error_counts * ki_q8) "
        "every 10.24 ms and adding (i_acc >> 8) to cut fraction with anti-windup "
        "clamping (default 8). Valid range: 0..1024.",
        "Rotational Idle PI Integral Gain (Engineering)",
        "Rotational Idle / Engineering",
        910911,
        "PI integral gain (engineering)",
        "0",
        1,
        4,
    ),
)

SLOT_FIELDS = (
    (
        "target_rpm_native",
        0x00,
        "uint16",
        "Target RPM",
        "RPM",
        "x*12.5",
        "x/12.5",
        "0",
        12.5,
        50,
        (
            "Target idle engine speed held by rotating cylinder fuel cuts on this "
            "map slot. Valid range: 400..3000 RPM (32..240 native counts). Lower "
            "targets give a slower chop; higher targets (e.g. 1050..1200 RPM) give "
            "higher coolant/oil flow for stationary cooldown."
        ),
    ),
    (
        "air_add_native",
        0x02,
        "uint16",
        "Air Addition",
        "raw",
        "x",
        "x",
        "0",
        1,
        20,
        (
            "Extra idle throttle airflow added to 0xFFFF122A on this map slot. "
            "Directly controls how hard the PI controller cuts cylinders to hold "
            "Target RPM (higher air_add = deeper chop and stronger fresh-air "
            "scavenging). Valid range: 0..500 raw counts."
        ),
    ),
    (
        "fixed_ign_cmd",
        0x04,
        "uint8",
        "Fixed Ignition Timing",
        "deg BTDC",
        "110-x",
        "110-x",
        "0",
        1,
        5,
        (
            "Absolute fixed ignition timing applied while Rotational Idle is active "
            "on this map slot, disabling stock idle-ignition closed-loop fighting. "
            "Higher timing (+12..+15 deg) yields crisper torque per fired stroke; "
            "lower timing (+6..+10 deg) softens torque and deepens exhaust tone. "
            "Valid range: +35..-10 deg BTDC (raw 75..120, 110 - raw)."
        ),
    ),
)


def _slot_controls() -> tuple[Control, ...]:
    controls = []
    for index in range(contract.SLOT_COUNT):
        slot = index + 1
        base = contract.SLOTS_OFFSET + index * contract.SLOT_SIZE
        for field_index, (
            key,
            relative,
            storage,
            label,
            units,
            expr,
            inverse,
            fmt,
            fine,
            coarse,
            note,
        ) in enumerate(SLOT_FIELDS):
            controls.append(
                Control(
                    f"map_{slot}_{key}",
                    base + relative,
                    storage,
                    f"Map {slot} Rotational Idle {label.lower()}",
                    units,
                    expr,
                    inverse,
                    note,
                    f"Rotational Idle Map {slot} {label}",
                    f"Rotational Idle / Map {slot}",
                    910200 + index * 20 + field_index,
                    f"Map {slot} {label.lower()}",
                    fmt,
                    fine,
                    coarse,
                )
            )
    return tuple(controls)


SLOT_CONTROLS = _slot_controls()
ALL_CONTROLS = CONTROLS + SLOT_CONTROLS


@dataclass(frozen=True)
class DefinitionProjection:
    maps: dict[str, dict[str, Any]]
    overrides: dict[str, Any]
    configuration_address: str
    enable_mask_address: str
    control_addresses: tuple[tuple[str, str], ...]
    table_count: int
    bitwise_switch_count: int
    enable_bit_count: int

    @property
    def editor_view_count(self) -> int:
        return self.table_count + self.bitwise_switch_count

    def address(self, key: str) -> str:
        return dict(self.control_addresses)[key]


def address_key(address: int) -> str:
    return f"{address:08x}"


def load_layout() -> rotational_idle_layout.Layout:
    return rotational_idle_layout.load_layout()


def _override_entries(overrides: dict[str, Any], key: str) -> list[dict[str, Any]]:
    entries = overrides.get(key, [])
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        raise TypeError(f"{key} must be a table or an array of tables")
    return entries


def _enable_switch(address: int, rom: str = "JK08A") -> dict[str, Any]:
    return {
        "name": "Rotational Idle Enable by Map",
        "category": "Rotational Idle / Map Enable",
        "address": f"0x{address:X}",
        "storage": "uint8",
        "endian": "big",
        "description": (
            f"Exact {rom}. Each checkbox independently enables Rotational Idle "
            "for one map slot (Maps 1..5). Clear all checkboxes to disable "
            "Rotational Idle globally. Toggle on a stationary vehicle in P/N "
            "with ASCD MAIN off by holding RESUME/ACCEL for ~0.5 s. Bits 5..7 "
            "must remain clear."
        ),
        "bit": [
            {
                "name": f"Map {slot} - Rotational Idle Enable",
                "position": slot - 1,
            }
            for slot in range(1, contract.SLOT_COUNT + 1)
        ],
    }


def _scalar_model(address: int, control: Control) -> dict[str, Any]:
    return {
        "addr": address_key(address),
        "family": "direct-scalar",
        "dims": 1,
        "width": 1,
        "height": None,
        "storagetype": control.storagetype,
        "confidence": "code",
        "role": "table",
        "semantics": control.semantics,
        "units": control.units,
        "scale_expr": control.scale_expr,
        "to_byte": control.to_byte,
        "scale_conf": "code",
        "note": control.note,
        "wrappers": [],
        "kernels": [],
        "steps": [],
        "accessors": [],
        "resolver_kinds": [],
        "axis_x": [],
        "axis_y": [],
        "diagnostic_bindings": [],
        "rotational_idle_configuration": True,
    }


def _scalar_presentation(control: Control) -> dict[str, Any]:
    return {
        "name": control.name,
        "category": control.category,
        "order": control.order,
        "emit": True,
        "format": control.fmt,
        "fine": control.fine,
        "coarse": control.coarse,
    }


def _configuration_tables(
    configuration_address: int,
) -> tuple[tuple[int, dict[str, Any], dict[str, Any]], ...]:
    return tuple(
        (
            configuration_address + control.offset,
            _scalar_model(configuration_address + control.offset, control),
            _scalar_presentation(control),
        )
        for control in ALL_CONTROLS
    )


def project_definition_model(
    maps: dict[str, dict[str, Any]],
    overrides: dict[str, Any],
    layout: rotational_idle_layout.Layout | None = None,
    target_rom: str | None = None,
) -> DefinitionProjection:
    """Add validated Rotational Idle controls to a definition model."""
    resolved_layout = layout or load_layout()
    resolved_rom = target_rom or resolved_layout.rom
    projected_maps = deepcopy(maps)
    projected_overrides = deepcopy(overrides)
    table_overrides = projected_overrides.get("table")
    if not isinstance(table_overrides, dict):
        raise TypeError("definition overrides must contain a table mapping")

    configuration_address = resolved_layout.configuration.start
    enable_mask_address = configuration_address + ENABLE_MASK_OFFSET
    tables = _configuration_tables(configuration_address)

    key = address_key(enable_mask_address)
    if key in projected_maps or key in table_overrides:
        raise ValueError(f"Rotational Idle control address {key} collides")

    for address, model, presentation in tables:
        key = address_key(address)
        if key in projected_maps or key in table_overrides:
            raise ValueError(f"Rotational Idle calibration address {key} collides")
        projected_maps[key] = model
        table_overrides[key] = presentation

    bitwise_switches = _override_entries(projected_overrides, "bitwise_switch")
    existing_addrs = {int(str(entry.get("address", "-1")), 0) for entry in bitwise_switches}
    if enable_mask_address in existing_addrs:
        raise ValueError(
            f"Rotational Idle bitwise-switch address {address_key(enable_mask_address)} collides"
        )

    projected_overrides["bitwise_switch"] = [
        *deepcopy(bitwise_switches),
        _enable_switch(enable_mask_address, resolved_rom),
    ]

    projection = DefinitionProjection(
        maps=projected_maps,
        overrides=projected_overrides,
        configuration_address=address_key(configuration_address),
        enable_mask_address=address_key(enable_mask_address),
        control_addresses=tuple(
            (control.key, address_key(configuration_address + control.offset))
            for control in ALL_CONTROLS
        ),
        table_count=len(tables),
        bitwise_switch_count=1,
        enable_bit_count=contract.SLOT_COUNT,
    )
    validate_projection(projection, maps, overrides, resolved_layout, target_rom=resolved_rom)
    return projection


def _validate_projection_metadata(
    projection: DefinitionProjection,
    configuration_address: int,
    enable_mask_address: int,
) -> None:
    if projection.configuration_address != address_key(configuration_address):
        raise ValueError("Rotational Idle configuration_address differs")
    if projection.enable_mask_address != address_key(enable_mask_address):
        raise ValueError("Rotational Idle enable_mask_address differs")
    expected_controls = tuple(
        (control.key, address_key(configuration_address + control.offset))
        for control in ALL_CONTROLS
    )
    if projection.control_addresses != expected_controls:
        raise ValueError("Rotational Idle control addresses differ")
    if projection.table_count != len(ALL_CONTROLS):
        raise ValueError("Rotational Idle projection must contain one table per control")
    if projection.bitwise_switch_count != 1:
        raise ValueError("Rotational Idle projection must contain one bitwise switch")
    if projection.enable_bit_count != contract.SLOT_COUNT:
        raise ValueError("Rotational Idle enable switch must contain five bits")


def _validate_source_preservation(
    projection: DefinitionProjection,
    source_maps: dict[str, dict[str, Any]],
    source_overrides: dict[str, Any],
) -> None:
    for address, model in source_maps.items():
        if projection.maps.get(address) != model:
            raise ValueError(f"source map {address} changed during Rotational Idle projection")
    for address, presentation in source_overrides.get("table", {}).items():
        if projection.overrides["table"].get(address) != presentation:
            raise ValueError(
                f"source presentation {address} changed during Rotational Idle projection"
            )


def validate_projection(
    projection: DefinitionProjection,
    source_maps: dict[str, dict[str, Any]],
    source_overrides: dict[str, Any],
    layout: rotational_idle_layout.Layout | None = None,
    target_rom: str | None = None,
) -> DefinitionProjection:
    """Validate controls, bitwise switch, and source preservation."""
    resolved_layout = layout or load_layout()
    resolved_rom = target_rom or resolved_layout.rom
    configuration_address = resolved_layout.configuration.start
    enable_mask_address = configuration_address + ENABLE_MASK_OFFSET
    _validate_projection_metadata(projection, configuration_address, enable_mask_address)
    for address, model, presentation in _configuration_tables(configuration_address):
        key = address_key(address)
        if projection.maps.get(key) != model:
            raise ValueError(f"Rotational Idle calibration model {key} differs")
        if projection.overrides["table"].get(key) != presentation:
            raise ValueError(f"Rotational Idle calibration presentation {key} differs")
    expected = _enable_switch(enable_mask_address, resolved_rom)
    actual = [
        entry
        for entry in _override_entries(projection.overrides, "bitwise_switch")
        if int(str(entry.get("address", "-1")), 0) == enable_mask_address
    ]
    if actual != [expected]:
        raise ValueError(
            f"Rotational Idle bitwise switch at {address_key(enable_mask_address)} differs"
        )
    _validate_source_preservation(projection, source_maps, source_overrides)
    return projection
