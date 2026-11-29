"""Definition projection for the exact-family Rotational Idle configuration.

The runtime stores its head controls and five map slots in a validated RICF v1
record (`patches/rotational_idle.py`). This module projects the editable head
and per-map slot fields into paired RomRaider XML / TunerPro XDF editor models
backed by the canonical executable layout. Header magic, schema version, dual
0xA55A sentinels, and reserved bytes remain hidden. This module does not write
definitions or ROM images.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass

from patches import rotational_idle as contract
from patches import rotational_idle_layout


ENABLE_MASK_OFFSET = 0x06
FLAGS_OFFSET = 0x07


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
        "mode", 0x05, "uint8",
        "Rotational Idle operating mode: 0 = Off, 1 = Observe (dry run), 2 = Active",
        "enum", "x", "x",
        "0 disables Rotational Idle. 1 (Observe) evaluates all safety gates, "
        "button toggle, PI cut fraction, and virtual air command into telemetry "
        "RAM without actuating fuel cut, idle air, fixed ignition, trim freeze, "
        "or misfire suppression. 2 (Active) enables full actuation.",
        "Rotational Idle Mode",
        "Rotational Idle / Activation", 910000, "Mode (0=Off, 1=Observe, 2=Active)",
        "0", 1, 1,
    ),
    Control(
        "hold_ticks", 0x08, "uint16",
        "RESUME/ACCEL button hold duration required to toggle Rotational Idle",
        "ms", "x*10.24", "x/10.24",
        "Held with ASCD MAIN off and Map Switching menu closed. Valid range: "
        "10..500 scheduler ticks (~102 ms to ~5.12 s).",
        "Rotational Idle Toggle Hold Time",
        "Rotational Idle / Activation", 910010, "Toggle hold time",
        "0.00", 10.24, 102.4,
    ),
    Control(
        "rearm_ticks", 0x0A, "uint16",
        "Minimum delay after exiting Rotational Idle before re-activation is allowed",
        "ms", "x*10.24", "x/10.24",
        "Valid range: 10..1000 scheduler ticks (~102 ms to ~10.24 s).",
        "Rotational Idle Rearm Delay",
        "Rotational Idle / Activation", 910011, "Rearm delay",
        "0.00", 10.24, 102.4,
    ),
    Control(
        "min_rpm_native", 0x0C, "uint16",
        "Minimum engine speed required to enter and maintain Rotational Idle",
        "RPM", "x*12.5", "x/12.5",
        "Compared against native RPM/12.5 word at 0xFFFF11BC. Valid range: "
        "24..160 counts (300..2000 RPM).",
        "Rotational Idle Minimum Engine Speed",
        "Rotational Idle / Activation", 910020, "Minimum engine speed",
        "0", 12.5, 100,
    ),
    Control(
        "max_rpm_native", 0x0E, "uint16",
        "Maximum engine speed allowed to enter and maintain Rotational Idle",
        "RPM", "x*12.5", "x/12.5",
        "Compared against native RPM/12.5 word at 0xFFFF11BC. Must exceed "
        "min_rpm_native and stay at or below 400 counts (5000 RPM).",
        "Rotational Idle Maximum Engine Speed",
        "Rotational Idle / Activation", 910021, "Maximum engine speed",
        "0", 12.5, 100,
    ),
    Control(
        "mil_flash_ticks", 0x1C, "uint16",
        "MIL confirmation flash duration on Rotational Idle activation and exit",
        "ms", "x*10.24", "x/10.24",
        "Valid range: 0..200 scheduler ticks (0 disables flash even when the "
        "MIL flag is enabled).",
        "Rotational Idle MIL Flash Duration",
        "Rotational Idle / Activation", 910030, "MIL flash duration",
        "0.00", 10.24, 102.4,
    ),
    Control(
        "air_ramp_in_step", 0x10, "uint16",
        "Maximum upward increment of added idle airflow per 10.24 ms pass",
        "raw", "x", "x",
        "Added to 0xFFFF122A after stock idle air calculation. Valid range: "
        "1..100 raw counts per tick.",
        "Rotational Idle Air Ramp-In Rate",
        "Rotational Idle / Controller", 910100, "Air ramp-in rate",
        "0", 1, 5,
    ),
    Control(
        "air_ramp_out_step", 0x12, "uint16",
        "Maximum downward decrement of added idle airflow per 10.24 ms pass",
        "raw", "x", "x",
        "Used during RAMP_OUT and downward live slot transitions. Valid range: "
        "1..100 raw counts per tick.",
        "Rotational Idle Air Ramp-Out Rate",
        "Rotational Idle / Controller", 910101, "Air ramp-out rate",
        "0", 1, 5,
    ),
    Control(
        "air_cap_native", 0x1E, "uint16",
        "Global upper cap on added idle airflow in native 0xFFFF122A counts",
        "raw", "x", "x",
        "Valid range: 1..567 counts, aligned with the stock trustful ETC "
        "idle-airflow safety ceiling (567 counts at 0x1465A/0x18C96).",
        "Rotational Idle Air Addition Cap",
        "Rotational Idle / Controller", 910102, "Air addition cap",
        "0", 1, 20,
    ),
    Control(
        "kp_q8", 0x14, "uint16",
        "PI controller proportional gain on native RPM error",
        "raw", "x", "x",
        "Proportional cut term is (error_counts * kp_q8) >> 4 in 1/256 cut "
        "fraction units. Valid range: 0..1024.",
        "Rotational Idle PI Proportional Gain",
        "Rotational Idle / Controller", 910110, "PI proportional gain",
        "0", 1, 8,
    ),
    Control(
        "ki_q8", 0x16, "uint16",
        "PI controller integral gain on native RPM error",
        "raw", "x", "x",
        "Accumulator adds (error_counts * ki_q8) each 10.24 ms pass and contributes "
        "(i_acc >> 8) to cut fraction with anti-windup clamping. Valid range: 0..1024.",
        "Rotational Idle PI Integral Gain",
        "Rotational Idle / Controller", 910111, "PI integral gain",
        "0", 1, 4,
    ),
    Control(
        "q_rate_limit", 0x18, "uint16",
        "Largest change of cylinder fuel-cut fraction per 10.24 ms pass",
        "%", "x*100/256", "x*256/100",
        "Stored as 1/256 fraction counts (1..255).",
        "Rotational Idle Cut Fraction Rate Limit",
        "Rotational Idle / Controller", 910112, "Cut fraction rate limit",
        "0.0", 0.390625, 3.90625,
    ),
    Control(
        "cooldown_ticks", 0x1A, "uint16",
        "Trim-freeze hold duration after RAMP_OUT before returning to IDLE",
        "ms", "x*10.24", "x/10.24",
        "Allows exhaust O2 sensors to flush unburned air before closed-loop "
        "STFT/LTFT/IAVL resume. Valid range: 20..1000 ticks.",
        "Rotational Idle Cooldown Time",
        "Rotational Idle / Controller", 910120, "Cooldown time",
        "0.00", 10.24, 102.4,
    ),
)

SLOT_FIELDS = (
    (
        "target_rpm_native", 0x00, "uint16", "Target RPM", "RPM",
        "x*12.5", "x/12.5", "0", 12.5, 50,
        "Target idle engine speed for this map slot. Must lie between "
        "min_rpm_native and max_rpm_native.",
    ),
    (
        "air_add_native", 0x02, "uint16", "Air Addition", "raw",
        "x", "x", "0", 1, 20,
        "Target idle airflow added to 0xFFFF122A for this map slot. Must stay "
        "at or below air_cap_native.",
    ),
    (
        "fixed_ign_cmd", 0x04, "uint8", "Fixed Ignition Timing", "deg BTDC",
        "110-x", "110-x", "0", 1, 5,
        "Absolute fixed ignition timing used while Rotational Idle is active "
        "on this map slot. Native byte 75..120 corresponds to +35..-10 deg BTDC "
        "(110 - raw).",
    ),
    (
        "q_max", 0x05, "uint8", "Maximum Cut Fraction", "%",
        "x*100/256", "x*256/100", "0.0", 0.390625, 3.90625,
        "Upper clamp of cylinder fuel-cut fraction for this map slot. Valid "
        "range: 1..217 counts (~0.4%..84.8%), guaranteeing at least one fired "
        "cylinder per 6-event cycle.",
    ),
)


def _slot_controls():
    controls = []
    for index in range(contract.SLOT_COUNT):
        slot = index + 1
        base = contract.SLOTS_OFFSET + index * contract.SLOT_SIZE
        for field_index, (
            key, relative, storage, label, units, expr, inverse,
            fmt, fine, coarse, note,
        ) in enumerate(SLOT_FIELDS):
            controls.append(Control(
                f"map_{slot}_{key}", base + relative, storage,
                f"Map {slot} Rotational Idle {label.lower()}",
                units, expr, inverse, note,
                f"Rotational Idle Map {slot} {label}",
                f"Rotational Idle / Map {slot}",
                910200 + index * 20 + field_index,
                f"Map {slot} {label.lower()}",
                fmt, fine, coarse,
            ))
    return tuple(controls)


SLOT_CONTROLS = _slot_controls()
ALL_CONTROLS = CONTROLS + SLOT_CONTROLS


@dataclass(frozen=True)
class DefinitionProjection:
    maps: dict
    overrides: dict
    configuration_address: str
    enable_mask_address: str
    flags_address: str
    control_addresses: tuple[tuple[str, str], ...]
    table_count: int
    bitwise_switch_count: int
    enable_bit_count: int

    @property
    def editor_view_count(self):
        return self.table_count + self.bitwise_switch_count

    def address(self, key):
        return dict(self.control_addresses)[key]


def address_key(address):
    return f"{address:08x}"


def load_layout():
    return rotational_idle_layout.load_layout()


def _override_entries(overrides, key):
    entries = overrides.get(key, [])
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        raise ValueError(f"{key} must be a table or an array of tables")
    return entries


def _enable_switch(address, rom="JK08A"):
    return {
        "name": "Rotational Idle Enable by Map",
        "category": "Rotational Idle / Map Enable",
        "storageaddress": f"0x{address:X}",
        "storagetype": "uint8",
        "endian": "big",
        "userlevel": "5",
        "description": (
            f"Exact {rom}. Each checkbox independently enables Rotational Idle "
            "for one map slot and preserves the other bits. Bits 5 through 7 "
            "must remain clear; the runtime rejects the configuration otherwise."
        ),
        "bit": [
            {
                "name": f"Map {slot} - Rotational Idle Enable",
                "position": slot - 1,
            }
            for slot in range(1, contract.SLOT_COUNT + 1)
        ],
    }


def _flags_switch(address, rom="JK08A"):
    return {
        "name": "Rotational Idle Options",
        "category": "Rotational Idle / Activation",
        "storageaddress": f"0x{address:X}",
        "storagetype": "uint8",
        "endian": "big",
        "userlevel": "5",
        "description": (
            f"Exact {rom}. Bit 0 enables the MIL confirmation flash on toggle "
            "ON/OFF. Bit 1 requires the P/N position switch (0xFFFF4217.bit1 == 0) "
            "to be active. Bits 2 through 7 must remain clear."
        ),
        "bit": [
            {"name": "Rotational Idle - MIL Flash on Toggle", "position": 0},
            {"name": "Rotational Idle - Require P/N Switch", "position": 1},
        ],
    }


def _scalar_model(address, control):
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


def _scalar_presentation(control):
    return {
        "name": control.name,
        "category": control.category,
        "order": control.order,
        "emit": True,
        "format": control.fmt,
        "fine": control.fine,
        "coarse": control.coarse,
        "static_axis_name": "Configuration",
        "static_axis": [control.axis_label],
    }


def _configuration_tables(configuration_address):
    return tuple(
        (
            configuration_address + control.offset,
            _scalar_model(configuration_address + control.offset, control),
            _scalar_presentation(control),
        )
        for control in ALL_CONTROLS
    )


def project_definition_model(maps, overrides, layout=None, target_rom=None):
    """Add validated Rotational Idle controls to a definition model."""
    layout = layout or load_layout()
    target_rom = target_rom or layout.rom
    projected_maps = deepcopy(maps)
    projected_overrides = deepcopy(overrides)
    table_overrides = projected_overrides.get("table")
    if not isinstance(table_overrides, dict):
        raise ValueError("definition overrides must contain a table mapping")

    configuration_address = layout.configuration.start
    enable_mask_address = configuration_address + ENABLE_MASK_OFFSET
    flags_address = configuration_address + FLAGS_OFFSET
    tables = _configuration_tables(configuration_address)

    for address in (enable_mask_address, flags_address):
        key = address_key(address)
        if key in projected_maps or key in table_overrides:
            raise ValueError(f"Rotational Idle control address {key} collides")

    for address, model, presentation in tables:
        key = address_key(address)
        if key in projected_maps or key in table_overrides:
            raise ValueError(
                f"Rotational Idle calibration address {key} collides"
            )
        projected_maps[key] = model
        table_overrides[key] = presentation

    bitwise_switches = _override_entries(projected_overrides, "bitwise_switch")
    existing_addrs = {
        int(str(entry.get("storageaddress", "-1")), 0)
        for entry in bitwise_switches
    }
    for addr in (enable_mask_address, flags_address):
        if addr in existing_addrs:
            raise ValueError(
                f"Rotational Idle bitwise-switch address {address_key(addr)} collides"
            )

    projected_overrides["bitwise_switch"] = (
        deepcopy(bitwise_switches)
        + [
            _enable_switch(enable_mask_address, target_rom),
            _flags_switch(flags_address, target_rom),
        ]
    )

    projection = DefinitionProjection(
        maps=projected_maps,
        overrides=projected_overrides,
        configuration_address=address_key(configuration_address),
        enable_mask_address=address_key(enable_mask_address),
        flags_address=address_key(flags_address),
        control_addresses=tuple(
            (control.key, address_key(configuration_address + control.offset))
            for control in ALL_CONTROLS
        ),
        table_count=len(tables),
        bitwise_switch_count=2,
        enable_bit_count=contract.SLOT_COUNT,
    )
    validate_projection(
        projection, maps, overrides, layout, target_rom=target_rom
    )
    return projection


def validate_projection(
    projection, source_maps, source_overrides, layout=None, target_rom=None
):
    """Validate controls, bitwise switches, and source preservation."""
    layout = layout or load_layout()
    target_rom = target_rom or layout.rom
    configuration_address = layout.configuration.start
    enable_mask_address = configuration_address + ENABLE_MASK_OFFSET
    flags_address = configuration_address + FLAGS_OFFSET
    if projection.configuration_address != address_key(configuration_address):
        raise ValueError("Rotational Idle configuration_address differs")
    if projection.enable_mask_address != address_key(enable_mask_address):
        raise ValueError("Rotational Idle enable_mask_address differs")
    if projection.flags_address != address_key(flags_address):
        raise ValueError("Rotational Idle flags_address differs")
    if projection.control_addresses != tuple(
        (control.key, address_key(configuration_address + control.offset))
        for control in ALL_CONTROLS
    ):
        raise ValueError("Rotational Idle control addresses differ")
    if projection.table_count != len(ALL_CONTROLS):
        raise ValueError(
            "Rotational Idle projection must contain one table per control"
        )
    if projection.bitwise_switch_count != 2:
        raise ValueError(
            "Rotational Idle projection must contain two bitwise switches"
        )
    if projection.enable_bit_count != contract.SLOT_COUNT:
        raise ValueError(
            "Rotational Idle enable switch must contain five bits"
        )
    for address, model, presentation in _configuration_tables(
        configuration_address
    ):
        key = address_key(address)
        if projection.maps.get(key) != model:
            raise ValueError(f"Rotational Idle calibration model {key} differs")
        if projection.overrides["table"].get(key) != presentation:
            raise ValueError(
                f"Rotational Idle calibration presentation {key} differs"
            )
    for address, expected in (
        (enable_mask_address, _enable_switch(enable_mask_address, target_rom)),
        (flags_address, _flags_switch(flags_address, target_rom)),
    ):
        actual = [
            entry
            for entry in _override_entries(
                projection.overrides, "bitwise_switch"
            )
            if int(str(entry.get("storageaddress", "-1")), 0) == address
        ]
        if actual != [expected]:
            raise ValueError(
                f"Rotational Idle bitwise switch at {address_key(address)} differs"
            )
    for address, model in source_maps.items():
        if projection.maps.get(address) != model:
            raise ValueError(
                f"source map {address} changed during Rotational Idle projection"
            )
    for address, presentation in source_overrides.get("table", {}).items():
        if projection.overrides["table"].get(address) != presentation:
            raise ValueError(
                f"source presentation {address} changed during Rotational Idle projection"
            )
    return projection
