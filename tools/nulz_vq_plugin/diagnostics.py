"""Nissan VQ HR / Hitachi manufacturer DTC descriptions for ``nulz.vq``."""

from __future__ import annotations

from typing import Mapping

from nulz.sdk import DiagnosticsExtensionProvider

NISSAN_VQ_DTC_DESCRIPTIONS: Mapping[str, str] = {
    # Nissan VQ HR / VHR manufacturer-specific powertrain & chassis/network DTCs
    "P1078": "Exhaust Valve Timing Control Position Sensor Bank 1",
    "P1084": "Exhaust Valve Timing Control Position Sensor Bank 2",
    "P1089": "VVEL Control Module Power Supply Circuit",
    "P1090": "VVEL Actuator Motor Power Supply Circuit",
    "P1092": "VVEL Position Sensor Circuit Bank 1",
    "P1093": "VVEL Position Sensor Circuit Bank 2",
    "P1111": "Intake Valve Timing Control Solenoid Valve Circuit Bank 1",
    "P1136": "Intake Valve Timing Control Solenoid Valve Circuit Bank 2",
    "P1140": "Intake Valve Timing Control Position Sensor Bank 1",
    "P1145": "Intake Valve Timing Control Position Sensor Bank 2",
    "P1148": "Closed Loop Control Function Bank 1",
    "P1168": "Closed Loop Control Function Bank 2",
    "P1212": "TCS/CAN Communication Line",
    "P1217": "Engine Over Temperature (Overheat)",
    "P1225": "Closed Throttle Position Learning Performance",
    "P1226": "Closed Throttle Position Learning Performance",
    "P1229": "Sensor Power Supply Circuit Short",
    "P1421": "Cold Start Control Function",
    "P1564": "ASCD Steering Switch Circuit",
    "P1572": "ASCD Brake Switch Circuit",
    "P1574": "ASCD Vehicle Speed Sensor",
    "P1610": "NATS Lock Mode",
    "P1611": "NATS ID Discord (IMMU-ECM)",
    "P1612": "NATS Chain of ECM-IMMU",
    "P1614": "NATS Chain of IMMU-Key",
    "P1615": "NATS Difference of Key",
    "P1705": "Throttle Position Sensor Circuit (TCM)",
    "P1715": "Input Speed Sensor (Turbine Revolution) Circuit",
    "P1757": "Front Brake Solenoid Valve Function (RE5R05A)",
    "P1800": "VIAS Control Solenoid Valve Circuit",
    "P2100": "Throttle Control Motor Relay Circuit Open",
    "P2101": "Electric Throttle Control Function",
    "P2103": "Throttle Control Motor Circuit Short",
    "P2118": "Throttle Control Motor Circuit Open",
    "P2119": "Electric Throttle Control Actuator",
    "P2122": "Accelerator Pedal Position Sensor 1 Circuit Low Input",
    "P2123": "Accelerator Pedal Position Sensor 1 Circuit High Input",
    "P2127": "Accelerator Pedal Position Sensor 2 Circuit Low Input",
    "P2128": "Accelerator Pedal Position Sensor 2 Circuit High Input",
    "P2135": "Throttle Position Sensor Circuit Range/Performance",
    "P2138": "Accelerator Pedal Position Sensor Circuit Range/Performance",
    "U1000": "CAN Communication Circuit",
    "U1001": "CAN Communication Circuit",
    "U1002": "CAN Communication Circuit (System Bus)",
}


class VqDiagnosticsProvider(DiagnosticsExtensionProvider):
    """Contributes Nissan VQ HR / Hitachi manufacturer-specific DTC descriptions."""

    provider_id = "nulz.vq.diagnostics"
    display_name = "Nissan VQ HR / Hitachi Diagnostics"

    def dtc_descriptions(self) -> Mapping[str, str]:
        return NISSAN_VQ_DTC_DESCRIPTIONS


__all__ = [
    "NISSAN_VQ_DTC_DESCRIPTIONS",
    "VqDiagnosticsProvider",
]
