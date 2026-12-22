"""Definition projection for exact-family Launch Control (LCCF v1).

Projects the 110-byte LCCF v1 head controls, independent Stationary and Rolling
per-map enable masks, and five map slots into the definition model
(`defs/rom-defs/`) backed by
patches/launch_control/launch-control-layout.toml.
The efficiency table E[0..40] derived from stock F and reserved bytes stay hidden;
refresh E after editing F with patches/launch_control/refresh_launch_control.py.
"""

from __future__ import annotations

import struct
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from patches.launch_control import launch_control as contract
from patches.launch_control import launch_control_layout

STATIONARY_ENABLE_MASK_OFFSET = 0x05
ROLLING_ENABLE_MASK_OFFSET = 0x06
ROLLING_PEDAL_REQUIREMENT_OFFSET = 0x14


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


SPEED_NOTE = (
    "The runtime reads the vehicle-speed word 0xFFFF113C (0.1 km/h units) populated from CAN 0x284."
)
TRIM_REFRESH_TOOL = "patches/launch_control/refresh_launch_control.py"
TRIM_NOTE = (
    " The trim is latched at activation. The hidden efficiency table E[0..40] "
    "derives from stock F; after editing F, refresh it with "
    + TRIM_REFRESH_TOOL
    + " as documented in patches/launch_control/launch-control.md."
)

CONTROLS = (
    Control(
        "coolant_min",
        0x07,
        "uint8",
        "Minimum normalized engine-coolant temperature required for Launch Control activation",
        "deg C",
        "x*0.625-40",
        "(x+40)/0.625",
        "Compared against normalized coolant index 0xFFFF1077 (0..240 -> -40..110 deg C).",
        "Launch Control Minimum Coolant Temperature",
        "Launch Control / Activation",
        900010,
        "Minimum coolant temperature",
        "0.0",
        0.625,
        10,
    ),
    Control(
        "coolant_max",
        0x08,
        "uint8",
        "Maximum normalized engine-coolant temperature allowed for Launch Control activation",
        "deg C",
        "x*0.625-40",
        "(x+40)/0.625",
        (
            "Compared against normalized coolant index 0xFFFF1077 "
            "(must be >= Minimum Coolant Temperature; 255 disables upper bound)."
        ),
        "Launch Control Maximum Coolant Temperature",
        "Launch Control / Activation",
        900011,
        "Maximum coolant temperature",
        "0.0",
        0.625,
        10,
    ),
    Control(
        "min_rpm_native",
        0x10,
        "uint16",
        "Minimum engine speed required for Launch Control activation",
        "RPM",
        "x*12.5",
        "x/12.5",
        "Compared against native RPM/12.5 word 0xFFFF11BC. Must remain strictly below "
        "Live RPM Minimum so Stationary Launch stays disjoint from RPM==0 Map Switching.",
        "Launch Control Minimum Engine Speed",
        "Launch Control / Activation",
        900020,
        "Minimum engine speed",
        "0",
        12.5,
        100,
    ),
    Control(
        "speed_frame_age_limit",
        0x09,
        "uint8",
        "Maximum receive age of CAN 0x284 vehicle-speed frame",
        "ms",
        "x*10.24",
        "x/10.24",
        "Receive age 0xFFFF3B38 advances per 10.24 ms tick without a frame; must lie in 1..254.",
        "Launch Control Speed Frame Age Limit",
        "Launch Control / Activation",
        900030,
        "Speed frame age limit",
        "0.00",
        10.24,
        102.4,
    ),
    Control(
        "rearm_ticks",
        0x2C,
        "uint16",
        "Required released cooldown duration before Launch Control rearms to IDLE",
        "ms",
        "x*10.24",
        "x/10.24",
        (
            "Counts consecutive released ticks "
            "(brake released for Stationary, button released for Rolling)."
        ),
        "Launch Control Rearm Cooldown Time",
        "Launch Control / Activation",
        900040,
        "Rearm cooldown time",
        "0.00",
        10.24,
        102.4,
    ),
    Control(
        "stationary_max_speed",
        0x0A,
        "uint16",
        "Upper vehicle-speed limit for Stationary Launch activation and hold",
        "km/h",
        "x/10",
        "x*10",
        SPEED_NOTE + " Stationary Launch activates and stays active strictly below this speed.",
        "Stationary Launch Maximum Speed",
        "Launch Control / Stationary",
        900100,
        "Stationary max speed",
        "0.0",
        0.1,
        1,
    ),
    Control(
        "stationary_min_pedal",
        0x12,
        "uint16",
        "Minimum accelerator-pedal word required for Stationary Launch brake+gas activation",
        "raw",
        "x",
        "x",
        "Compared against 0xFFFF2672 (approx 45 idle .. 170 WOT). Must be >= 1.",
        "Stationary Launch Minimum Pedal",
        "Launch Control / Stationary",
        900110,
        "Stationary min pedal",
        "0",
        1,
        10,
    ),
    Control(
        "stationary_trim_band_native",
        0x16,
        "uint16",
        "RPM approach band below target where Stationary ignition retard engages",
        "RPM",
        "x*12.5",
        "x/12.5",
        "While RPM < target - band, Stationary Launch keeps stock timing for rapid spool-up; "
        "0 applies stationary_trim immediately upon activation.",
        "Stationary Launch Retard Approach Band",
        "Launch Control / Stationary",
        900120,
        "Retard approach band",
        "0",
        12.5,
        100,
    ),
    Control(
        "stationary_timeout_ticks",
        0x28,
        "uint16",
        "Maximum Stationary Launch ACTIVE hold duration (AT converter thermal guard)",
        "ms",
        "x*10.24",
        "x/10.24",
        "Exceeding this duration aborts with TIMEOUT and requires brake release before rearm.",
        "Stationary Launch Hold Timeout",
        "Launch Control / Stationary",
        900130,
        "Stationary hold timeout",
        "0.00",
        10.24,
        102.4,
    ),
    Control(
        "rpm_step_native",
        0x18,
        "uint16",
        "Live Stationary target RPM step per RES/+ or SET/- edge (0 disables live adjust)",
        "RPM",
        "x*12.5",
        "x/12.5",
        (
            "Applied to the volatile RAM offset while stationary with brake held "
            "and accelerator released."
        ),
        "Stationary Launch Live RPM Step",
        "Launch Control / Stationary",
        900140,
        "Live RPM step",
        "0",
        12.5,
        50,
    ),
    Control(
        "live_rpm_min_native",
        0x1A,
        "uint16",
        "Lower clamp for Stationary Launch target RPM and live adjustment",
        "RPM",
        "x*12.5",
        "x/12.5",
        "Must be strictly greater than Minimum Engine Speed and <= Live RPM Maximum.",
        "Stationary Launch Live RPM Minimum",
        "Launch Control / Stationary",
        900150,
        "Live RPM minimum",
        "0",
        12.5,
        100,
    ),
    Control(
        "live_rpm_max_native",
        0x1C,
        "uint16",
        "Upper clamp for Stationary Launch target RPM and live adjustment",
        "RPM",
        "x*12.5",
        "x/12.5",
        (
            "Capped at 655 counts (8187.5 RPM) so CAN 0x180/0x1F9 "
            "tachometer wire = native * 100 fits u16."
        ),
        "Stationary Launch Live RPM Maximum",
        "Launch Control / Stationary",
        900160,
        "Live RPM maximum",
        "0",
        12.5,
        100,
    ),
    Control(
        "rolling_min_speed",
        0x0C,
        "uint16",
        "Minimum vehicle speed required for Rolling Launch CANCEL activation",
        "km/h",
        "x/10",
        "x*10",
        SPEED_NOTE + " Must be >= Stationary Launch Maximum Speed.",
        "Rolling Launch Minimum Speed",
        "Launch Control / Rolling",
        900200,
        "Rolling min speed",
        "0.0",
        0.1,
        1,
    ),
    Control(
        "rolling_max_speed",
        0x0E,
        "uint16",
        "Maximum vehicle speed allowed for Rolling Launch activation (0 disables upper bound)",
        "km/h",
        "x/10",
        "x*10",
        SPEED_NOTE + " When nonzero, must be >= Rolling Launch Minimum Speed.",
        "Rolling Launch Maximum Speed",
        "Launch Control / Rolling",
        900210,
        "Rolling max speed",
        "0.0",
        0.1,
        1,
    ),
    Control(
        "rolling_min_pedal",
        0x14,
        "uint16",
        (
            "Minimum accelerator-pedal word required for Rolling Launch activation "
            "(0 disables pedal gate)"
        ),
        "raw",
        "x",
        "x",
        (
            "Compared against 0xFFFF2672 (approx 45 idle .. 170 WOT). "
            "0 disables the pedal gate for Rolling Launch."
        ),
        "Rolling Launch Minimum Pedal",
        "Launch Control / Rolling",
        900215,
        "Rolling min pedal",
        "0",
        1,
        10,
    ),
    Control(
        "target_speed_offset",
        0x1E,
        "int16",
        "Signed offset added to the captured CANCEL vehicle speed for Rolling Launch target speed",
        "km/h",
        "x/10",
        "x*10",
        (
            "Signed 0.1 km/h offset added to the CANCEL capture word. "
            "Must lie strictly inside (-abort_above, +abort_below)."
        ),
        "Rolling Launch Target Speed Offset",
        "Launch Control / Rolling",
        900216,
        "Target speed offset",
        "0.0",
        0.1,
        1,
    ),
    Control(
        "window_width",
        0x20,
        "uint8",
        (
            "Speed-error width over which the Rolling proportional torque fraction "
            "falls from 100% to 0%"
        ),
        "km/h",
        "x/10",
        "x*10",
        (
            "With e = speed - target, "
            "u_p = clamp((window_top - e) * 1000 / width, 0, 1000). Must be >= 1."
        ),
        "Rolling Launch Speed Window Width",
        "Launch Control / Rolling",
        900220,
        "Speed window width",
        "0.0",
        0.1,
        1,
    ),
    Control(
        "window_top",
        0x21,
        "uint8",
        "Speed error at which the Rolling proportional torque fraction reaches zero",
        "km/h",
        "x/10",
        "x*10",
        "u_p is 100% at e <= window_top - width and 0% at e >= window_top.",
        "Rolling Launch Speed Window Top",
        "Launch Control / Rolling",
        900221,
        "Speed window top",
        "0.0",
        0.1,
        1,
    ),
    Control(
        "u_rate_limit",
        0x22,
        "uint16",
        "Maximum change of the Rolling torque fraction u per 10.24 ms pass",
        "%",
        "x/10",
        "x*10",
        "Rate-limits torque fraction changes toward the PI command; must lie in 1..1000.",
        "Rolling Launch Torque Fraction Rate Limit",
        "Launch Control / Rolling",
        900230,
        "Rate limit per pass",
        "0.0",
        0.1,
        1,
    ),
    Control(
        "integrator_limit",
        0x24,
        "uint16",
        "Lower magnitude limit of the non-positive Rolling speed integrator (I <= 0)",
        "%",
        "x/10",
        "x*10",
        "Integrator stays in [-(limit << 4), 0] to prevent pre-throttle positive windup; 0..1000.",
        "Rolling Launch Integrator Limit",
        "Launch Control / Rolling",
        900240,
        "Integrator limit",
        "0.0",
        0.1,
        1,
    ),
    Control(
        "abort_above",
        0x26,
        "uint8",
        "Speed error above target that aborts a Rolling Launch hold",
        "km/h",
        "x/10",
        "x*10",
        "An ACTIVE Rolling pass with e > abort_above aborts with SPEED_ABOVE_WINDOW.",
        "Rolling Launch Abort Above Target",
        "Launch Control / Rolling",
        900250,
        "Abort above target",
        "0.0",
        0.1,
        1,
    ),
    Control(
        "abort_below",
        0x27,
        "uint8",
        "Speed error below target that aborts a Rolling Launch hold",
        "km/h",
        "x/10",
        "x*10",
        "An ACTIVE Rolling pass with e < -abort_below aborts with SPEED_BELOW_WINDOW.",
        "Rolling Launch Abort Below Target",
        "Launch Control / Rolling",
        900251,
        "Abort below target",
        "0.0",
        0.1,
        1,
    ),
    Control(
        "rolling_timeout_ticks",
        0x2A,
        "uint16",
        "Maximum Rolling Launch ACTIVE hold duration",
        "ms",
        "x*10.24",
        "x/10.24",
        "Exceeding this duration aborts with TIMEOUT and requires CANCEL release before rearm.",
        "Rolling Launch Hold Timeout",
        "Launch Control / Rolling",
        900260,
        "Rolling hold timeout",
        "0.00",
        10.24,
        102.4,
    ),
)

SLOT_FIELDS = (
    (
        "stationary_rpm_native",
        0x00,
        "uint16",
        "Stationary Launch RPM",
        "RPM",
        "x*12.5",
        "x/12.5",
        "0",
        12.5,
        100,
        (
            "Base Stationary Launch target RPM for this map "
            "(adjustable live in RAM via brake + RES/SET). "
            "Must lie within [Live RPM Minimum, Live RPM Maximum]."
        ),
    ),
    (
        "stationary_soft_width_native",
        0x02,
        "uint16",
        "Stationary Soft Width",
        "RPM",
        "x*12.5",
        "x/12.5",
        "0",
        12.5,
        100,
        "Width of the Stationary spark-cut ramp below target RPM; 0 gives a hard two-step cut.",
    ),
    (
        "rolling_ki",
        0x04,
        "uint16",
        "Rolling Integral Gain Ki",
        "raw",
        "x",
        "x",
        "0",
        1,
        5,
        "Rolling Launch PI integral gain Ki (0..32767) for the non-positive integrator I <= 0.",
    ),
    (
        "stationary_trim",
        0x06,
        "uint8",
        "Stationary Ignition Retard",
        "deg",
        "x",
        "x",
        "0",
        1,
        5,
        "Maximum Stationary ignition retard trim (0..40 deg) engaged inside the approach band."
        + TRIM_NOTE,
    ),
    (
        "rolling_trim",
        0x07,
        "uint8",
        "Rolling Ignition Retard",
        "deg",
        "x",
        "x",
        "0",
        1,
        5,
        "Maximum Rolling ignition retard trim (0..40 deg)." + TRIM_NOTE,
    ),
    (
        "floor_command",
        0x08,
        "uint8",
        "Timing Floor",
        "deg BTDC",
        "110-x",
        "110-x",
        "0",
        1,
        5,
        "Latest allowed APC ignition timing (0..120 raw -> 110..-10 deg BTDC).",
    ),
)


def _slot_controls() -> tuple[Control, ...]:
    stride = struct.calcsize(contract.SLOT_FORMAT)
    controls = []
    for index in range(contract.SLOT_COUNT):
        offset = contract.SLOT_OFFSET + index * stride
        category = f"Launch Control / Map {index + 1}"
        for order, (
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
                    f"map_{index + 1}_{key}",
                    offset + relative,
                    storage,
                    f"Map {index + 1} Launch Control {label.lower()}",
                    units,
                    expr,
                    inverse,
                    note,
                    f"Launch Control Map {index + 1} {label}",
                    category,
                    900300 + index * 10 + order,
                    label,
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
    stationary_enable_mask_address: str
    rolling_enable_mask_address: str
    pedal_requirement_address: str
    control_addresses: tuple[tuple[str, str], ...]
    table_count: int
    masked_view_count: int
    switch_count: int
    bitwise_switch_count: int
    enable_bit_count: int

    @property
    def editor_view_count(self) -> int:
        return self.table_count + self.switch_count + self.bitwise_switch_count

    def address(self, key: str) -> str:
        return dict(self.control_addresses)[key]


def address_key(address: int) -> str:
    return f"{address:08x}"


def load_layout() -> launch_control_layout.Layout:
    return launch_control_layout.load_layout()


def _override_entries(overrides: dict[str, Any], key: str) -> list[dict[str, Any]]:
    entries = overrides.get(key, [])
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        raise TypeError(f"{key} must be a table or an array of tables")
    return entries


def _enable_switch(address: int, branch_label: str, rom: str = "JK08A") -> dict[str, Any]:
    return {
        "name": f"Launch Control {branch_label} Enable by Map",
        "category": "Launch Control / Map Enable",
        "address": f"0x{address:X}",
        "storage": "uint8",
        "endian": "big",
        "description": (
            f"Exact {rom}. Each checkbox independently enables {branch_label} Launch "
            "for one map. Bits 5 through 7 must remain clear."
        ),
        "bit": [
            {"name": f"Map {slot} - {branch_label} Launch Enable", "position": slot - 1}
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
        "launch_control_configuration": True,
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
    layout: launch_control_layout.Layout | None = None,
    target_rom: str | None = None,
) -> DefinitionProjection:
    """Add validated Launch Control LCCF v1 controls to a definition model."""
    resolved_layout = layout or load_layout()
    resolved_rom = target_rom or resolved_layout.rom
    projected_maps = deepcopy(maps)
    projected_overrides = deepcopy(overrides)
    table_overrides = projected_overrides.get("table")
    if not isinstance(table_overrides, dict):
        raise TypeError("definition overrides must contain a table mapping")

    cfg_addr = resolved_layout.configuration.start
    stat_mask_addr = cfg_addr + STATIONARY_ENABLE_MASK_OFFSET
    roll_mask_addr = cfg_addr + ROLLING_ENABLE_MASK_OFFSET
    pedal_addr = cfg_addr + ROLLING_PEDAL_REQUIREMENT_OFFSET
    tables = _configuration_tables(cfg_addr)

    for address in (stat_mask_addr, roll_mask_addr):
        key = address_key(address)
        if key in projected_maps or key in table_overrides:
            raise ValueError(f"Launch Control control address {key} collides")

    for address, model, presentation in tables:
        key = address_key(address)
        if key in projected_maps or key in table_overrides:
            raise ValueError(f"Launch Control calibration address {key} collides")
        projected_maps[key] = model
        table_overrides[key] = presentation

    bitwise_switches = _override_entries(projected_overrides, "bitwise_switch")
    for addr in (stat_mask_addr, roll_mask_addr):
        if any(int(str(e.get("address", "-1")), 0) == addr for e in bitwise_switches):
            raise ValueError(f"Launch Control enable-switch address {address_key(addr)} collides")
    projected_overrides["bitwise_switch"] = [
        *deepcopy(bitwise_switches),
        _enable_switch(stat_mask_addr, "Stationary", resolved_rom),
        _enable_switch(roll_mask_addr, "Rolling", resolved_rom),
    ]

    return DefinitionProjection(
        maps=projected_maps,
        overrides=projected_overrides,
        configuration_address=address_key(cfg_addr),
        stationary_enable_mask_address=address_key(stat_mask_addr),
        rolling_enable_mask_address=address_key(roll_mask_addr),
        pedal_requirement_address=address_key(pedal_addr),
        control_addresses=tuple(
            (control.key, address_key(cfg_addr + control.offset)) for control in ALL_CONTROLS
        ),
        table_count=len(tables),
        masked_view_count=0,
        switch_count=0,
        bitwise_switch_count=2,
        enable_bit_count=2 * contract.SLOT_COUNT,
    )
