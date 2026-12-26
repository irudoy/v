"""Silicon-verified Nissan NCS CAN ISO-TP SID 0x22 standard DID catalog (72 DIDs)."""

from __future__ import annotations

from nulz_studio_sdk import UdsDidSpec

# Excluded DIDs: 0x1231..0x1233 return a 6-byte VVEL controller ID string ('V'+5B) on SH7059 CAN
# (EV 516 DDL2 trap); 0x1159/0x115A carry unverified ADC-mux scaling.
NISSAN_NCS_EXCLUDED_DIDS: frozenset[int] = frozenset({0x1159, 0x115A, 0x1231, 0x1232, 0x1233})

# Populated on-ECU DIDs clear in 0x1100/0x1200 bitmaps on specific layouts:
# 0x1166 (clear on 34/34, valid on 14 HR); 0x1209/0x1117/0x1203 (clear on JDM 7mfk/jk00c/jk00d).
NISSAN_NCS_UNADVERTISED_PROBE_OVERRIDES: tuple[int, ...] = (0x1166, 0x1209, 0x1117, 0x1203)


def _decode_ign_timing(raw: bytes) -> float:
    return 110.0 - float(raw[0])


# Pipe-delimited rows:
# key|label|group|unit|digits|did|length|signed|scale|offset|logparam
_DID_TABLE = """
rpm|Engine Speed|Engine|RPM|0|0x1201|2|0|12.5|0|P8
coolant|Coolant Temperature|Temperatures|degC|1|0x1101|1|0|1|-50|P2
vss|Vehicle Speed|Vehicle|km/h|1|0x1102|1|0|2|0|P9
battery_voltage|Battery Voltage|Electrical|V|2|0x1103|1|0|0.08|0|P17
iat|Intake Air Temperature|Temperatures|degC|1|0x1106|1|0|1|-50|P11
ignition_timing|Ignition Timing|Ignition|degBTDC|1|0x110A|1|0|-1|110|P10
stft_b1|STFT Bank 1|Fuel|%|1|0x1123|1|0|1|-100|P3
stft_b2|STFT Bank 2|Fuel|%|1|0x1124|1|0|1|-100|P5
ltft_b1|LTFT Bank 1|Fuel|%|1|0x1125|1|0|1|-100|P4
ltft_b2|LTFT Bank 2|Fuel|%|1|0x1126|1|0|1|-100|P6
exhaust_cvtc_b1|Exhaust CVTC B1|Valve Timing|degCA|1|0x1164|1|0|0.5|-64|
exhaust_cvtc_b2|Exhaust CVTC B2|Valve Timing|degCA|1|0x1165|1|0|0.5|-64|
exhaust_cvtc_target|Exhaust CVTC Target|Valve Timing|degCA|1|0x1166|1|0|0.5|-64|
maf_total|Mass Air Flow|Airflow|g/s|2|0x1209|2|0|0.01|0|P12
exhaust_vtc_duty_b1|Exhaust VTC Duty B1|Valve Timing|%|1|0x122F|2|0|100/1024|0|
exhaust_vtc_duty_b2|Exhaust VTC Duty B2|Valve Timing|%|1|0x1230|2|0|100/1024|0|
maf_voltage_b1|MAF Sensor Voltage Bank 1|Airflow|V|3|0x1204|2|0|0.005|0|
maf_voltage_b2|MAF Sensor Voltage Bank 2|Airflow|V|3|0x1205|2|0|0.005|0|
inj_pulse_b1|Injection Pulse Width Bank 1|Fuel|ms|2|0x1206|2|0|0.01|0|
inj_pulse_b2|Injection Pulse Width Bank 2|Fuel|ms|2|0x1207|2|0|0.01|0|
bfs|Base Fuel Schedule|Fuel|ms|3|0x1208|2|0|1/2048|0|
app_voltage_1|Accelerator Pedal Sensor 1 Voltage|Throttle|V|3|0x120D|2|0|0.005|0|
app_voltage_2|Accelerator Pedal Sensor 2 Voltage|Throttle|V|3|0x120E|2|0|0.005|0|
tps_1_voltage_b1|Throttle Position Sensor 1 Voltage Bank 1|Throttle|V|3|0x120F|2|0|0.005|0|
tps_2_voltage_b1|Throttle Position Sensor 2 Voltage Bank 1|Throttle|V|3|0x1210|2|0|0.005|0|
tps_1_voltage_b2|Throttle Position Sensor 1 Voltage Bank 2|Throttle|V|3|0x124B|2|0|0.005|0|
tps_2_voltage_b2|Throttle Position Sensor 2 Voltage Bank 2|Throttle|V|3|0x124C|2|0|0.005|0|
afr_sensor_voltage_b1|A/F Sensor 1 Voltage Bank 1|Fuel|V|3|0x1225|2|0|0.005|0|
afr_sensor_voltage_b2|A/F Sensor 1 Voltage Bank 2|Fuel|V|3|0x1226|2|0|0.005|0|
ho2s2_voltage_b1|Rear O2 Sensor (HO2S2) Voltage Bank 1|Fuel|V|2|0x111A|1|0|0.01|0|
ho2s2_voltage_b2|Rear O2 Sensor (HO2S2) Voltage Bank 2|Fuel|V|2|0x111B|1|0|0.01|0|
oil_temp|Engine Oil Temperature|Temperatures|degC|1|0x111F|1|0|1|-50|
fuel_temp|Fuel Tank Temperature|Temperatures|degC|1|0x1111|1|0|1|-50|
calculated_load|Calculated Engine Load|Engine|%|1|0x1117|1|0|100/256|0|
intake_vtc_duty_b1|Intake VTC Solenoid Duty Bank 1|Valve Timing|%|1|0x1138|1|0|100/256|0|
intake_vtc_duty_b2|Intake VTC Solenoid Duty Bank 2|Valve Timing|%|1|0x1139|1|0|100/256|0|
afr_heater_duty_b1|A/F Sensor 1 Heater Duty Bank 1|Fuel|%|1|0x114E|1|0|0.4|0|
afr_heater_duty_b2|A/F Sensor 1 Heater Duty Bank 2|Fuel|%|1|0x114F|1|0|0.4|0|
fan_duty|Radiator Cooling Fan Duty|Cooling|%|0|0x1178|1|0|1|0|
alt_duty|Alternator Control Duty|Electrical|%|1|0x117B|1|0|0.5|0|
ac_evap_temp|A/C Evaporator Temperature|HVAC|degC|1|0x1179|1|0|1/3|-30|
ac_evap_target_temp|A/C Evaporator Target Temperature|HVAC|degC|1|0x117A|1|0|1/3|-30|
ac_pressure_voltage|A/C Refrigerant Pressure Sensor Voltage|HVAC|V|3|0x1223|2|0|0.005|0|
vss_hires|Vehicle Speed (High Resolution)|Vehicle|km/h|1|0x121A|2|0|0.1|0|
mil_distance|Distance Traveled With MIL On|Diagnostics|km|0|0x1203|2|0|1|0|
evap_purge_duty|EVAP Purge Control Valve Duty|Emissions|%|1|0x1110|1|0|0.5|0|
battery_current_voltage|Battery Current Sensor Voltage|Electrical|V|3|0x1246|2|0|0.005|0|
intake_cvtc_b1_hr|Intake CVTC Angle Bank 1 (HR)|Valve Timing|degCA|1|0x1135|1|0|0.5|-64|
intake_cvtc_b2_hr|Intake CVTC Angle Bank 2 (HR)|Valve Timing|degCA|1|0x1163|1|0|0.5|-64|
intake_cvtc_b1_vhr|Intake CVTC Angle Bank 1 (VHR)|Valve Timing|degCA|1|0x124D|2|0|0.5|-16384|
intake_cvtc_b2_vhr|Intake CVTC Angle Bank 2 (VHR)|Valve Timing|degCA|1|0x124E|2|0|0.5|-16384|
vvel_pos_voltage_b1|VVEL Position Sensor Voltage Bank 1|VVEL|V|3|0x125A|2|0|0.0048|0|
vvel_pos_voltage_b2|VVEL Position Sensor Voltage Bank 2|VVEL|V|3|0x125B|2|0|0.0048|0|
vvel_timing_b1|VVEL Control Shaft Angle Bank 1|VVEL|deg|2|0x125D|2|0|0.0055|0|
vvel_timing_b2|VVEL Control Shaft Angle Bank 2|VVEL|deg|2|0x125E|2|0|0.0055|0|
vvel_learn_voltage_b1|VVEL Sensor Learned Value Bank 1|VVEL|V|3|0x117D|1|0|0.026|0|
vvel_learn_voltage_b2|VVEL Sensor Learned Value Bank 2|VVEL|V|3|0x117E|1|0|0.026|0|
map_sensor_voltage|Intake Manifold Absolute Pressure Voltage|Airflow|V|2|0x112A|1|0|0.02|0|
baro_sensor_voltage|Atmospheric / Barometric Pressure Voltage|Airflow|V|2|0x1129|1|0|0.02|0|
brake_booster_pressure_voltage|Brake Booster Pressure Sensor Voltage|Vehicle|V|3|0x1214|2|0|0.005|0|
ascd_vss|ASCD Vehicle Speed|Vehicle|km/h|2|0x122A|2|0|0.05625|0|
ascd_set_speed|ASCD Set Target Speed|Vehicle|km/h|2|0x122B|2|0|0.05625|0|
asl_target_speed|ASL Target Speed Limit|Vehicle|km/h|2|0x125F|2|0|0.01|0|
fuel_level_voltage|Fuel Level Sensor Voltage|Vehicle|V|2|0x1114|1|0|0.04|0|
evap_pressure_voltage|EVAP System Pressure Sensor Voltage|Emissions|V|2|0x1115|1|0|0.02|0|
battery_temp_voltage|Battery Ambient Temperature Sensor Voltage|Electrical|V|2|0x1182|1|0|0.02|0|
etc_stuck_count_b1|ETC Closed Stuck Counter Bank 1|Throttle|cnt|0|0x118A|1|0|1|0|
etc_stuck_count_b2|ETC Closed Stuck Counter Bank 2|Throttle|cnt|0|0x118B|1|0|1|0|
ws_ign_timing_offset|Work Support Ignition Timing Offset|Work Support|deg|0|0x112D|1|1|1|0|
ws_idle_rpm_offset|Work Support Target Idle RPM Offset|Work Support|RPM|1|0x112E|1|1|12.5|0|
af_adj_b1|A/F Sensor Adjustment Bank 1|Fuel|AFR|3|0x1249|2|1|0.002|0|
af_adj_b2|A/F Sensor Adjustment Bank 2|Fuel|AFR|3|0x124A|2|1|0.002|0|
""".strip()


def _parse_ratio(token: str) -> float:
    if "/" in token:
        num, den = token.split("/", 1)
        return float(num) / float(den)
    return float(token)


def _build_standard_dids() -> tuple[UdsDidSpec, ...]:
    specs: list[UdsDidSpec] = []
    for line in _DID_TABLE.splitlines():
        key, label, grp, unit, digits_s, did_s, len_s, sgn_s, scale_s, off_s, logp = line.split("|")
        did = int(did_s, 16)
        if did == 0x110A:
            specs.append(
                UdsDidSpec(
                    key,
                    label,
                    f"Nissan NCS / {grp}",
                    unit,
                    int(digits_s),
                    did=did,
                    length=int(len_s),
                    decoder=_decode_ign_timing,
                    logparam=logp,
                )
            )
        else:
            specs.append(
                UdsDidSpec(
                    key,
                    label,
                    f"Nissan NCS / {grp}",
                    unit,
                    int(digits_s),
                    did=did,
                    length=int(len_s),
                    signed=sgn_s == "1",
                    scale=_parse_ratio(scale_s),
                    offset=float(off_s),
                    logparam=logp,
                )
            )
    return tuple(specs)


NISSAN_NCS_STANDARD_DIDS: tuple[UdsDidSpec, ...] = _build_standard_dids()

NISSAN_NCS_DIDS_BY_ID: dict[int, UdsDidSpec] = {
    int(spec.did): spec for spec in NISSAN_NCS_STANDARD_DIDS if spec.did is not None
}

__all__ = [
    "NISSAN_NCS_DIDS_BY_ID",
    "NISSAN_NCS_EXCLUDED_DIDS",
    "NISSAN_NCS_STANDARD_DIDS",
    "NISSAN_NCS_UNADVERTISED_PROBE_OVERRIDES",
]
