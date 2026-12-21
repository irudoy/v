"""Nissan VQ HR / Hitachi diagnostic targets and manufacturer DTC descriptions for ``nulz.vq``."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from nulz.sdk import DiagnosticsExtensionProvider

try:
    from nulz.sdk import DiagnosticTargetSpec
except ImportError:  # pragma: no cover - backward compatibility with older nulz.sdk
    DiagnosticTargetSpec = None  # type: ignore[assignment,misc]

from .protocols import NISSAN_NCS_PROTOCOL_ID, NISSAN_TCM_KLINE_PROTOCOL_ID

# Nissan VQ HR / RE5R05A / chassis / body / CAN manufacturer DTC descriptions
# cross-checked against CONSULT-III Plus definitions (avoids duplicating generic
# SAE P0xxx / U0xxx entries already supplied by nulz core).
NISSAN_VQ_DTC_DESCRIPTIONS: Mapping[str, str] = {
    # Nissan VQ HR ECM / dual-MAF / dual-ETC / cam & sensor codes not in core generic table
    "P0016": "Crankshaft-Camshaft Position Correlation Bank 1 Sensor A",
    "P0017": "Crankshaft-Camshaft Position Correlation Bank 1 Sensor B",
    "P0018": "Crankshaft-Camshaft Position Correlation Bank 2 Sensor A",
    "P0019": "Crankshaft-Camshaft Position Correlation Bank 2 Sensor B",
    "P0032": "A/F Sensor 1 Heater Control Circuit High Bank 1",
    "P0038": "HO2S2 Heater Control Circuit High Bank 1",
    "P0052": "A/F Sensor 1 Heater Control Circuit High Bank 2",
    "P0058": "HO2S2 Heater Control Circuit High Bank 2",
    "P0075": "Intake Valve Timing Control Solenoid Valve Circuit Bank 1",
    "P0078": "Exhaust Valve Timing Control Actuator Circuit Bank 1",
    "P0081": "Intake Valve Timing Control Solenoid Valve Circuit Bank 2",
    "P0084": "Exhaust Valve Timing Control Actuator Circuit Bank 2",
    "P010B": "Mass Air Flow Sensor Circuit Range/Performance Bank 2",
    "P010C": "Mass Air Flow Sensor Circuit Low Input Bank 2",
    "P010D": "Mass Air Flow Sensor Circuit High Input Bank 2",
    "P0122": "Throttle Position Sensor 2 Circuit Low Input Bank 1",
    "P0123": "Throttle Position Sensor 2 Circuit High Input Bank 1",
    "P0131": "A/F Sensor 1 Circuit Low Voltage Bank 1",
    "P0132": "A/F Sensor 1 Circuit High Voltage Bank 1",
    "P0133": "A/F Sensor 1 Circuit Slow Response Bank 1",
    "P0151": "A/F Sensor 1 Circuit Low Voltage Bank 2",
    "P0152": "A/F Sensor 1 Circuit High Voltage Bank 2",
    "P0153": "A/F Sensor 1 Circuit Slow Response Bank 2",
    "P0222": "Throttle Position Sensor 1 Circuit Low Input Bank 1",
    "P0223": "Throttle Position Sensor 1 Circuit High Input Bank 1",
    "P0333": "Knock Sensor 2 Circuit High Input Bank 2",
    "P0444": "EVAP Canister Purge Volume Control Solenoid Valve Circuit Open",
    "P0445": "EVAP Canister Purge Volume Control Solenoid Valve Circuit Short",
    "P0447": "EVAP Canister Vent Control Valve Circuit Open",
    "P0448": "EVAP Canister Vent Control Valve Circuit Short",
    "P0462": "Fuel Level Sensor Circuit Low Input",
    "P0463": "Fuel Level Sensor Circuit High Input",
    "P0506": "Idle Speed Control System RPM Lower Than Expected",
    "P0524": "Engine Oil Pressure Too Low",
    "P0550": "Power Steering Pressure Sensor Circuit",
    "P0607": "ECM Performance",
    # Transmission (RE5R05A / RE7R01A) P0xxx codes not in core generic table
    "P0705": "Transmission Range Sensor A / PNP Switch Circuit",
    "P0710": "ATF Temperature Sensor A Circuit",
    "P0715": "Input Speed Sensor A (Turbine Revolution) Circuit",
    "P0720": "Output Speed Sensor (Vehicle Speed Sensor A/T) Circuit",
    "P0725": "Engine Speed Signal Circuit (TCM)",
    "P0731": "A/T 1st Gear Incorrect Ratio",
    "P0732": "A/T 2nd Gear Incorrect Ratio",
    "P0733": "A/T 3rd Gear Incorrect Ratio",
    "P0734": "A/T 4th Gear Incorrect Ratio",
    "P0735": "A/T 5th Gear Incorrect Ratio",
    "P0740": "Torque Converter Clutch Solenoid Valve Circuit",
    "P0744": "Torque Converter Clutch Solenoid Valve Function",
    "P0745": "Line Pressure Control Solenoid A Circuit",
    "P0826": "Up/Down Shift (Manual Mode) Switch Circuit",
    "P0850": "Park/Neutral Position Switch Circuit",
    # Nissan VQ HR / VVEL / VTC / ETC / NATS / TCM manufacturer-specific P1xxx & P2xxx
    "P1078": "Exhaust Valve Timing Control Position Sensor Circuit Bank 1",
    "P1084": "Exhaust Valve Timing Control Position Sensor Circuit Bank 2",
    "P1089": "VVEL Position Sensor Circuit Bank 1",
    "P1090": "VVEL Actuator Motor Bank 1",
    "P1091": "VVEL Actuator Motor Power Supply",
    "P1092": "VVEL Position Sensor Circuit Bank 2",
    "P1093": "VVEL Actuator Motor Bank 2",
    "P1111": "Intake Valve Timing Control Solenoid Valve Circuit Bank 1",
    "P1136": "Intake Valve Timing Control Solenoid Valve Circuit Bank 2",
    "P1140": "Intake Valve Timing Control Position Sensor Circuit Bank 1",
    "P1145": "Intake Valve Timing Control Position Sensor Circuit Bank 2",
    "P1148": "Closed Loop Control Function Bank 1",
    "P1168": "Closed Loop Control Function Bank 2",
    "P1211": "TCS/VDC Control Unit Function",
    "P1212": "TCS/VDC CAN Communication Line",
    "P1217": "Engine Over Temperature (Overheat)",
    "P1225": "Closed Throttle Position Learning Bank 1",
    "P1226": "Closed Throttle Position Learning Bank 1",
    "P1229": "Sensor Power Supply Circuit",
    "P1233": "Electric Throttle Control Function/Circuit Bank 2",
    "P1234": "Closed Throttle Position Learning Bank 2",
    "P1238": "Electric Throttle Control Actuator Bank 2",
    "P1239": "Throttle Position Sensor Bank 2",
    "P1421": "Cold Start Control Function",
    "P1564": "ASCD Steering Switch Circuit",
    "P1572": "ASCD Brake Switch Circuit",
    "P1574": "ASCD Vehicle Speed Sensor",
    "P1610": "NATS Lock Mode",
    "P1611": "NATS ID Discord (IMMU-ECM)",
    "P1612": "NATS Chain of ECM-IMMU",
    "P1614": "NATS Chain of IMMU-Key",
    "P1615": "NATS Difference of Key",
    "P1700": "TCM/CVT Control Unit Function",
    "P1705": "Throttle Position Sensor Circuit (TCM)",
    "P1706": "Park/Neutral Position Switch Circuit",
    "P1715": "Input Speed Sensor (Turbine Revolution) Circuit",
    "P1716": "Turbine Revolution Sensor Circuit",
    "P1721": "Vehicle Speed Signal (MTR)",
    "P1730": "A/T Interlock (RE5R05A)",
    "P1731": "A/T 1st Engine Braking (RE5R05A)",
    "P1752": "Input Clutch Solenoid Valve Circuit (RE5R05A)",
    "P1754": "Input Clutch Solenoid Valve Function (RE5R05A)",
    "P1757": "Front Brake Solenoid Valve Circuit (RE5R05A)",
    "P1759": "Front Brake Solenoid Valve Function (RE5R05A)",
    "P1762": "Direct Clutch Solenoid Valve Circuit (RE5R05A)",
    "P1764": "Direct Clutch Solenoid Valve Function (RE5R05A)",
    "P1767": "High & Low Reverse Clutch Solenoid Valve Circuit (RE5R05A)",
    "P1769": "High & Low Reverse Clutch Solenoid Valve Function (RE5R05A)",
    "P1772": "Low Coast Brake Solenoid Valve Circuit (RE5R05A)",
    "P1774": "Low Coast Brake Solenoid Valve Function (RE5R05A)",
    "P1800": "VIAS Control Solenoid Valve Circuit Bank 1",
    "P1815": "Manual Mode Switch Circuit (RE5R05A)",
    "P2100": "Electric Throttle Control Motor Power Supply Bank 1",
    "P2101": "Electric Throttle Control Function/Circuit Bank 1",
    "P2103": "Electric Throttle Control Motor Power Supply Bank 1",
    "P2118": "Electric Throttle Control Motor Bank 1",
    "P2119": "Electric Throttle Control Actuator Bank 1",
    "P2122": "Accelerator Pedal Position Sensor 1 Circuit Low Input",
    "P2123": "Accelerator Pedal Position Sensor 1 Circuit High Input",
    "P2127": "Accelerator Pedal Position Sensor 2 Circuit Low Input",
    "P2128": "Accelerator Pedal Position Sensor 2 Circuit High Input",
    "P2135": "Throttle Position Sensor Circuit Range/Performance",
    "P2138": "Accelerator Pedal Position Sensor Circuit Range/Performance",
    "P2A00": "A/F Sensor 1 Circuit Range/Performance Bank 1",
    "P2A03": "A/F Sensor 1 Circuit Range/Performance Bank 2",
    # ABS / VDC / TCS chassis codes (0x740/0x760)
    "C1101": "Right Rear Wheel Speed Sensor 1",
    "C1102": "Left Rear Wheel Speed Sensor 1",
    "C1103": "Right Front Wheel Speed Sensor 1",
    "C1104": "Left Front Wheel Speed Sensor 1",
    "C1105": "Right Rear Wheel Speed Sensor 2",
    "C1106": "Left Rear Wheel Speed Sensor 2",
    "C1107": "Right Front Wheel Speed Sensor 2",
    "C1108": "Left Front Wheel Speed Sensor 2",
    "C1109": "ABS Battery Voltage Abnormal",
    "C1110": "ABS/VDC Controller Failure",
    "C1111": "ABS Pump Motor",
    "C1113": "G-Sensor Fault",
    "C1115": "ABS Sensor Abnormal Signal",
    "C1116": "Stop Lamp Switch",
    "C1120": "Front Left Inlet ABS Solenoid Valve",
    "C1122": "Front Right Inlet ABS Solenoid Valve",
    "C1130": "Engine Signal 1 (ECM DTC Triggered VDC/TCS Disable)",
    "C1131": "Engine Signal 2 (ECM Torque Control Signal)",
    "C1132": "Engine Signal 3 (ECM Communication Signal)",
    "C1140": "ABS Actuator Relay",
    "C1142": "Brake Pressure Sensor Circuit",
    "C1143": "Steering Angle Sensor Circuit",
    "C1144": "Steering Angle Sensor Signal",
    "C1145": "Yaw Rate Sensor",
    "C1155": "Brake Fluid Level Low",
    # BCM / IPDM body codes (0x745/0x765, 0x74D/0x76D)
    "B2013": "ID Discord BCM - Steering Lock",
    "B2190": "NATS Antenna Amplifier",
    "B2191": "NATS Difference of Key",
    "B2192": "NATS ID Discord (BCM-ECM)",
    "B2193": "NATS Chain of BCM-ECM",
    "B2553": "Ignition Relay / Power Circuit (BCM / IPDM E/R)",
    "B2562": "Low Battery Voltage Detected (BCM / IPDM E/R)",
    "B2601": "Shift Position Signal (BCM)",
    "B2604": "Park/Neutral Position / Clutch Switch (BCM)",
    "B2605": "Park/Neutral Position / Clutch Switch (BCM)",
    "B2608": "Starter Relay (BCM)",
    "B2609": "Steering Lock Status (BCM)",
    "B260F": "Engine State Signal Lost (BCM-ECM)",
    # CAN / Network communication codes
    "U0121": "Lost Communication With ABS/VDC Control Module",
    "U0140": "Lost Communication With BCM",
    "U0155": "Lost Communication With Combination Meter",
    "U1000": "CAN Communication Circuit",
    "U1001": "CAN Communication Circuit",
    "U1002": "System Communication (CAN)",
    "U1010": "Control Unit (CAN Initial Diagnosis)",
}


def _build_vq_diagnostic_targets() -> tuple[Any, ...]:
    if DiagnosticTargetSpec is None:
        return ()
    return (
        DiagnosticTargetSpec(
            target_id="nissan.vq.ecm",
            name="Nissan ECM (Engine · 0x7E0/0x7E8)",
            protocol_id=NISSAN_NCS_PROTOCOL_ID,
            transport_hint="can",
            protocol_options={"tx_id": 0x7E0, "rx_id": 0x7E8},
            supports_clear=True,
            supports_freeze_frame=False,
            description="Hitachi SH7058/SH7059 ECM via Nissan NCS/KWP2000 (0x10 0xC0 / 0x17 / 0x14)",
            order=20,
        ),
        DiagnosticTargetSpec(
            target_id="nissan.vq.tcm_can",
            name="Nissan TCM (7AT / CAN · 0x7E1/0x7E9)",
            protocol_id=NISSAN_NCS_PROTOCOL_ID,
            transport_hint="can",
            protocol_options={"tx_id": 0x7E1, "rx_id": 0x7E9},
            supports_clear=True,
            supports_freeze_frame=False,
            description="Jatco RE7R01A / CAN TCM via Nissan NCS/UDS (0x7E1/0x7E9)",
            order=25,
        ),
        DiagnosticTargetSpec(
            target_id="nissan.vq.abs",
            name="Nissan ABS / VDC / TCS (0x740/0x760)",
            protocol_id=NISSAN_NCS_PROTOCOL_ID,
            transport_hint="can",
            protocol_options={"tx_id": 0x740, "rx_id": 0x760},
            supports_clear=True,
            supports_freeze_frame=False,
            description="ABS / VDC / TCS hydraulic control module (0x740/0x760)",
            order=30,
        ),
        DiagnosticTargetSpec(
            target_id="nissan.vq.meter",
            name="Nissan Combination Meter (0x743/0x763)",
            protocol_id=NISSAN_NCS_PROTOCOL_ID,
            transport_hint="can",
            protocol_options={"tx_id": 0x743, "rx_id": 0x763},
            supports_clear=True,
            supports_freeze_frame=False,
            description="Unified Meter & A/C Amp / Instrument Cluster (0x743/0x763)",
            order=35,
        ),
        DiagnosticTargetSpec(
            target_id="nissan.vq.bcm",
            name="Nissan BCM (Body Control · 0x745/0x765)",
            protocol_id=NISSAN_NCS_PROTOCOL_ID,
            transport_hint="can",
            protocol_options={"tx_id": 0x745, "rx_id": 0x765},
            supports_clear=True,
            supports_freeze_frame=False,
            description="Body Control Module / NATS / Keyless (0x745/0x765)",
            order=40,
        ),
        DiagnosticTargetSpec(
            target_id="nissan.vq.ipdm",
            name="Nissan IPDM E/R (0x74D/0x76D)",
            protocol_id=NISSAN_NCS_PROTOCOL_ID,
            transport_hint="can",
            protocol_options={"tx_id": 0x74D, "rx_id": 0x76D},
            supports_clear=True,
            supports_freeze_frame=False,
            description="Intelligent Power Distribution Module Engine Room (0x74D/0x76D)",
            order=45,
        ),
        DiagnosticTargetSpec(
            target_id="nissan.vq.tcm_kline",
            name="Nissan TCM RE5R05A (5AT K-Line · 0x18)",
            protocol_id=NISSAN_TCM_KLINE_PROTOCOL_ID,
            transport_hint="kline",
            protocol_options={"target_addr": 0x18, "source_addr": 0xF1},
            supports_clear=True,
            supports_freeze_frame=False,
            description="Bosch MPC555 RE5R05A 5AT TCM over K-Line KWP2000 (ISO 14230, target 0x18)",
            order=55,
        ),
    )


NISSAN_VQ_DIAGNOSTIC_TARGETS: tuple[Any, ...] = _build_vq_diagnostic_targets()


class VqDiagnosticsProvider(DiagnosticsExtensionProvider):
    """Contributes Nissan VQ HR / VHR diagnostic module targets and DTC descriptions."""

    provider_id = "nulz.vq.diagnostics"
    display_name = "Nissan VQ HR / Hitachi Diagnostics"

    def dtc_descriptions(self) -> Mapping[str, str]:
        return NISSAN_VQ_DTC_DESCRIPTIONS

    def diagnostic_targets(self) -> Sequence[Any]:
        return NISSAN_VQ_DIAGNOSTIC_TARGETS


__all__ = [
    "NISSAN_VQ_DIAGNOSTIC_TARGETS",
    "NISSAN_VQ_DTC_DESCRIPTIONS",
    "VqDiagnosticsProvider",
]
