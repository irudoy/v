"""Nissan NCS CAN SID 0x2C / 0x21 / 0x23 wire framing helpers and standard DIDs."""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

from nulz_studio_sdk import DtcEntry, ProtocolError, UdsDidSpec, decode_j2012_dtc

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

NISSAN_NCS_PROTOCOL_ID = "nissan_ncs"

NISSAN_NCS_SESSION_DEFAULT = 0x81
NISSAN_NCS_SESSION_EXTENDED = 0xC0
NISSAN_NCS_SESSION_ENGINEERING = 0xFB

# CAN ISO-TP SID 0x2C (DynamicallyDefineLocalIdentifier) verified across all 34 layouts.
NISSAN_DYNAMIC_LID = 0xE0
NISSAN_DYNAMIC_LID_MIN = 0xE0
NISSAN_DYNAMIC_LID_MAX = 0xEF
NISSAN_DYNAMIC_LID_MAX_BYTES = 62
NISSAN_DYNAMIC_MAX_REQ_PAYLOAD = 99
NISSAN_DYNAMIC_MODE_LOCAL_ID = 0x01
NISSAN_DYNAMIC_MODE_COMMON_ID = 0x02
NISSAN_DYNAMIC_MODE_MEMORY_ADDR = 0x03
NISSAN_DYNAMIC_MODE_CLEAR = 0x04
NISSAN_DYNAMIC_ALLOWED_DID_HIGH: frozenset[int] = frozenset({0x11, 0x12, 0x13, 0x15})
NISSAN_SID23_MAX_CHUNK = 63

# MCU on-chip RAM bounds (SH7058 0xFFFF0000..0xFFFFBFFF; SH7059 0xFFFE8000..0xFFFFBFFF).
NISSAN_SH7058_RAM_WINDOW: tuple[int, int] = (0xFFFF0000, 0xFFFFBFFF)
NISSAN_SH7059_RAM_WINDOW: tuple[int, int] = (0xFFFE8000, 0xFFFFBFFF)

# Legacy K-Line/DDL2 0x21 transmission-mode constants (not accepted on CAN 0x21).
NISSAN_DYNAMIC_TXM_SINGLE = 0x04
NISSAN_DYNAMIC_TXM_CONTINUOUS = 0x06

NISSAN_WORK_SUPPORT_APPLY = 0x00
NISSAN_WORK_SUPPORT_STORE = 0x55
NISSAN_WORK_SUPPORT_FINISH = 0xFF

_MAX_MODE03_SPANS_FIRST = (NISSAN_DYNAMIC_MAX_REQ_PAYLOAD - 1) // 7  # 14 (1 + 14*7 = 99 B)
_MAX_MODE03_SPANS_CHAIN = (NISSAN_DYNAMIC_MAX_REQ_PAYLOAD - 6) // 7  # 13 (1 + 5 + 13*7 = 97 B)
_MAX_MODE02_ENTRIES_FIRST = (NISSAN_DYNAMIC_MAX_REQ_PAYLOAD - 1) // 6  # 16 (1 + 16*6 = 97 B)
_MAX_MODE02_ENTRIES_CHAIN = (NISSAN_DYNAMIC_MAX_REQ_PAYLOAD - 6) // 6  # 15 (1 + 5 + 15*6 = 96 B)


def coalesce_ram_spans(
    addresses: Sequence[int],
    *,
    ram_window: tuple[int, int] = NISSAN_SH7059_RAM_WINDOW,
) -> tuple[tuple[int, int], ...]:
    """Validate RAM byte addresses fail-closed and coalesce contiguous ascending spans.

    Stock CAN ``0x2C`` checks ``slot_idx > 63`` only at entry start and performs zero
    address validation in mode ``0x03``; the client must enforce ``1 <= total <= 62``
    and strict on-chip RAM bounds before transmitting.
    """
    if not addresses:
        raise ProtocolError("nissan_define_dynamic_lid requires at least one byte address")
    if len(addresses) > NISSAN_DYNAMIC_LID_MAX_BYTES:
        raise ProtocolError(
            f"Nissan dynamic LID supports at most {NISSAN_DYNAMIC_LID_MAX_BYTES} bytes"
        )
    lo, hi = ram_window
    spans: list[tuple[int, int]] = []
    for raw_addr in addresses:
        addr = int(raw_addr)
        if not (lo <= addr <= hi):
            raise ProtocolError(
                f"RAM address 0x{addr:08X} outside allowed on-chip RAM window "
                f"0x{lo:08X}..0x{hi:08X}"
            )
        if spans and spans[-1][0] + spans[-1][1] == addr and spans[-1][1] < 0xFF:
            spans[-1] = (spans[-1][0], spans[-1][1] + 1)
        else:
            spans.append((addr, 1))
    return tuple(spans)


def build_0x2c_memory_requests(
    spans: Sequence[tuple[int, int]],
    *,
    start_lid: int = NISSAN_DYNAMIC_LID,
) -> tuple[tuple[int, bytes], ...]:
    """Encode ``(addr, size)`` spans into one or more chained CAN ``0x2C`` mode-``0x03`` PDUs.

    Returns ``((lid, payload_without_sid), ...)``. Fresh definitions always begin at
    ``0xE0`` (up to 14 spans); additional spans chain through ``0xE1..0xEF`` (up to 13
    spans each) using the 5-byte ``0x01`` self-reference prefix required by ECU silicon.
    """
    if start_lid != NISSAN_DYNAMIC_LID:
        raise ProtocolError(
            f"fresh CAN 0x2C dynamic LID must start at 0x{NISSAN_DYNAMIC_LID:02X}, "
            f"got 0x{int(start_lid) & 0xFF:02X}"
        )
    if not spans:
        raise ProtocolError("0x2C memory definition requires at least one span")
    total_bytes = sum(int(sz) for _addr, sz in spans)
    if not (1 <= total_bytes <= NISSAN_DYNAMIC_LID_MAX_BYTES):
        raise ProtocolError(
            f"0x2C total byte count {total_bytes} outside 1..{NISSAN_DYNAMIC_LID_MAX_BYTES}"
        )

    requests: list[tuple[int, bytes]] = []
    cursor = 0
    step_lid = NISSAN_DYNAMIC_LID
    prev_total = 0
    pos_in_rec = 1

    while cursor < len(spans):
        if step_lid > NISSAN_DYNAMIC_LID_MAX:
            raise ProtocolError("0x2C span count exceeds chained LID range 0xE0..0xEF")
        is_first = step_lid == NISSAN_DYNAMIC_LID
        limit = _MAX_MODE03_SPANS_FIRST if is_first else _MAX_MODE03_SPANS_CHAIN
        chunk = spans[cursor : cursor + limit]
        req = bytearray([step_lid])
        if not is_first:
            req.extend((NISSAN_DYNAMIC_MODE_LOCAL_ID, 0x01, prev_total, step_lid - 1, 0x01))
        for addr, size in chunk:
            sz = int(size)
            if sz <= 0 or sz > NISSAN_DYNAMIC_LID_MAX_BYTES:
                raise ProtocolError(f"invalid 0x2C span size {sz}")
            req.append(NISSAN_DYNAMIC_MODE_MEMORY_ADDR)
            req.append(pos_in_rec & 0xFF)
            req.append(sz & 0xFF)
            req.extend(struct.pack(">I", int(addr)))
            pos_in_rec += sz
            prev_total += sz
        if len(req) > NISSAN_DYNAMIC_MAX_REQ_PAYLOAD:
            raise ProtocolError(f"0x2C payload exceeds {NISSAN_DYNAMIC_MAX_REQ_PAYLOAD} bytes")
        requests.append((step_lid, bytes(req)))
        cursor += len(chunk)
        step_lid += 1

    return tuple(requests)


def build_0x2c_did_requests(
    did_entries: Sequence[tuple[int, int]],
    *,
    start_lid: int = NISSAN_DYNAMIC_LID,
) -> tuple[tuple[int, bytes], ...]:
    """Encode ``(did, size)`` pairs into CAN ``0x2C`` mode-``0x02`` (common DID) payloads."""
    if start_lid != NISSAN_DYNAMIC_LID:
        raise ProtocolError(
            f"fresh CAN 0x2C dynamic LID must start at 0x{NISSAN_DYNAMIC_LID:02X}, "
            f"got 0x{int(start_lid) & 0xFF:02X}"
        )
    if not did_entries:
        raise ProtocolError("0x2C DID definition requires at least one DID")
    total_bytes = sum(int(sz) for _did, sz in did_entries)
    if not (1 <= total_bytes <= NISSAN_DYNAMIC_LID_MAX_BYTES):
        raise ProtocolError(
            f"0x2C total byte count {total_bytes} outside 1..{NISSAN_DYNAMIC_LID_MAX_BYTES}"
        )

    requests: list[tuple[int, bytes]] = []
    cursor = 0
    step_lid = NISSAN_DYNAMIC_LID
    prev_total = 0
    pos_in_rec = 1

    while cursor < len(did_entries):
        if step_lid > NISSAN_DYNAMIC_LID_MAX:
            raise ProtocolError("0x2C DID count exceeds chained LID range 0xE0..0xEF")
        is_first = step_lid == NISSAN_DYNAMIC_LID
        limit = _MAX_MODE02_ENTRIES_FIRST if is_first else _MAX_MODE02_ENTRIES_CHAIN
        chunk = did_entries[cursor : cursor + limit]
        req = bytearray([step_lid])
        if not is_first:
            req.extend((NISSAN_DYNAMIC_MODE_LOCAL_ID, 0x01, prev_total, step_lid - 1, 0x01))
        for did, size in chunk:
            did_i = int(did) & 0xFFFF
            did_hi = (did_i >> 8) & 0xFF
            did_lo = did_i & 0xFF
            if did_hi not in NISSAN_DYNAMIC_ALLOWED_DID_HIGH:
                raise ProtocolError(
                    f"CAN 0x2C mode 0x02 does not support DID family 0x{did_hi:02X} "
                    f"(allowed: 0x11, 0x12, 0x13, 0x15)"
                )
            sz = int(size)
            if sz <= 0 or sz > NISSAN_DYNAMIC_LID_MAX_BYTES:
                raise ProtocolError(f"invalid 0x2C DID size {sz}")
            req.extend((NISSAN_DYNAMIC_MODE_COMMON_ID, pos_in_rec & 0xFF, sz, did_hi, did_lo, 0x01))
            pos_in_rec += sz
            prev_total += sz
        requests.append((step_lid, bytes(req)))
        cursor += len(chunk)
        step_lid += 1

    return tuple(requests)


def build_0x2c_clear_request(lid: int = NISSAN_DYNAMIC_LID) -> bytes:
    """Build exact 2-byte CAN ``0x2C`` mode-``0x04`` clear payload ``<lid> 0x04``."""
    lid_i = int(lid) & 0xFF
    if not (NISSAN_DYNAMIC_LID_MIN <= lid_i <= NISSAN_DYNAMIC_LID_MAX):
        raise ProtocolError(f"CAN 0x2C clear LID 0x{lid_i:02X} outside 0xE0..0xEF")
    return bytes((lid_i, NISSAN_DYNAMIC_MODE_CLEAR))


NISSAN_NCS_STANDARD_DIDS: tuple[UdsDidSpec, ...] = (
    UdsDidSpec(
        "rpm",
        "Engine Speed",
        "Nissan NCS / Engine",
        "RPM",
        0,
        did=0x1201,
        length=2,
        scale=12.5,
        logparam="P8",
    ),
    UdsDidSpec(
        "coolant",
        "Coolant Temperature",
        "Nissan NCS / Temperatures",
        "degC",
        1,
        did=0x1101,
        length=1,
        scale=1.0,
        offset=-50.0,
        logparam="P2",
    ),
    UdsDidSpec(
        "vss",
        "Vehicle Speed",
        "Nissan NCS / Vehicle",
        "km/h",
        1,
        did=0x1102,
        length=1,
        scale=2.0,
        logparam="P9",
    ),
    UdsDidSpec(
        "battery_voltage",
        "Battery Voltage",
        "Nissan NCS / Electrical",
        "V",
        2,
        did=0x1103,
        length=1,
        scale=0.08,
        logparam="P17",
    ),
    UdsDidSpec(
        "iat",
        "Intake Air Temperature",
        "Nissan NCS / Temperatures",
        "degC",
        1,
        did=0x1106,
        length=1,
        scale=1.0,
        offset=-50.0,
        logparam="P11",
    ),
    UdsDidSpec(
        "ignition_timing",
        "Ignition Timing",
        "Nissan NCS / Ignition",
        "degBTDC",
        1,
        did=0x110A,
        length=1,
        decoder=lambda b: 110.0 - float(b[0]),
        logparam="P10",
    ),
    UdsDidSpec(
        "stft_b1",
        "STFT Bank 1",
        "Nissan NCS / Fuel",
        "%",
        1,
        did=0x1123,
        length=1,
        scale=1.0,
        offset=-100.0,
        logparam="P3",
    ),
    UdsDidSpec(
        "stft_b2",
        "STFT Bank 2",
        "Nissan NCS / Fuel",
        "%",
        1,
        did=0x1124,
        length=1,
        scale=1.0,
        offset=-100.0,
        logparam="P5",
    ),
    UdsDidSpec(
        "ltft_b1",
        "LTFT Bank 1",
        "Nissan NCS / Fuel",
        "%",
        1,
        did=0x1125,
        length=1,
        scale=1.0,
        offset=-100.0,
        logparam="P4",
    ),
    UdsDidSpec(
        "ltft_b2",
        "LTFT Bank 2",
        "Nissan NCS / Fuel",
        "%",
        1,
        did=0x1126,
        length=1,
        scale=1.0,
        offset=-100.0,
        logparam="P6",
    ),
    UdsDidSpec(
        "exhaust_cvtc_b1",
        "Exhaust CVTC B1",
        "Nissan NCS / Valve Timing",
        "degCA",
        1,
        did=0x1164,
        length=1,
        scale=0.5,
        offset=-64.0,
    ),
    UdsDidSpec(
        "exhaust_cvtc_b2",
        "Exhaust CVTC B2",
        "Nissan NCS / Valve Timing",
        "degCA",
        1,
        did=0x1165,
        length=1,
        scale=0.5,
        offset=-64.0,
    ),
    UdsDidSpec(
        "exhaust_cvtc_target",
        "Exhaust CVTC Target",
        "Nissan NCS / Valve Timing",
        "degCA",
        1,
        did=0x1166,
        length=1,
        scale=0.5,
        offset=-64.0,
    ),
    UdsDidSpec(
        "maf_total",
        "Mass Air Flow",
        "Nissan NCS / Airflow",
        "g/s",
        2,
        did=0x1209,
        length=2,
        scale=0.01,
        logparam="P12",
    ),
    UdsDidSpec(
        "exhaust_vtc_duty_b1",
        "Exhaust VTC Duty B1",
        "Nissan NCS / Valve Timing",
        "%",
        1,
        did=0x122F,
        length=2,
        scale=100.0 / 1024.0,
    ),
    UdsDidSpec(
        "exhaust_vtc_duty_b2",
        "Exhaust VTC Duty B2",
        "Nissan NCS / Valve Timing",
        "%",
        1,
        did=0x1230,
        length=2,
        scale=100.0 / 1024.0,
    ),
)


def opt_int(options: Mapping[str, object], key: str, default: int) -> int:
    val = options.get(key, default)
    if isinstance(val, (int, float, str)) and not isinstance(val, bool):
        return int(val)
    return int(default)


def opt_float(options: Mapping[str, object], key: str, default: float) -> float:
    val = options.get(key, default)
    if isinstance(val, (int, float, str)) and not isinstance(val, bool):
        return float(val)
    return float(default)


def clean_ascii(raw: bytes) -> str:
    return bytes(b for b in raw if 0x20 <= b <= 0x7E).decode("ascii", errors="ignore").strip()


_KWP_STORAGE_LABELS: dict[int, str] = {
    0x03: "active",
    0x02: "confirmed",
    0x01: "pending",
}


def decode_kwp_dtc_status_label(status_byte: int) -> str:
    """Decode ISO 14230-3 KWP2000 statusOfDTC (with UDS low-bit fallback)."""
    st = int(status_byte) & 0xFF
    storage = (st >> 5) & 0x03
    if storage == 0x03:
        return "active"
    if storage == 0x02 or (st & 0x80):
        return "confirmed"
    if storage in _KWP_STORAGE_LABELS:
        return _KWP_STORAGE_LABELS[storage]
    for mask, label in ((0x08, "confirmed"), (0x04, "pending"), (0x01, "active")):
        if st & mask:
            return label
    return "stored"


def validate_mem_span(
    address: int,
    size: int,
    *,
    addr_bytes: int,
    size_bytes: int,
) -> tuple[int, int]:
    """Validate address/size bounds for a CAN SID ``0x23`` read request."""
    if not (1 <= addr_bytes <= 4) or not (1 <= size_bytes <= 4):
        raise ProtocolError("addr_bytes and size_bytes must be in 1..4")
    addr_i = int(address)
    size_i = int(size)
    if size_i <= 0:
        raise ProtocolError(f"size must be positive, got {size_i}")
    max_addr = 1 << (8 * addr_bytes)
    if addr_i < 0 or addr_i + size_i > max_addr:
        raise ProtocolError(
            f"memory span [0x{addr_i:X}, 0x{addr_i + size_i:X}) out of range "
            f"for addr_bytes={addr_bytes}"
        )
    return addr_i, size_i


def decode_kwp_dtc_records(body: bytes) -> list[DtcEntry]:
    if not body:
        return []
    count = min(body[0], len(body[1:]) // 3)
    records = body[1:]
    out: list[DtcEntry] = []
    for idx in range(count):
        off = idx * 3
        raw16 = (records[off] << 8) | records[off + 1]
        code = decode_j2012_dtc(raw16)
        if code is None:
            continue
        st = records[off + 2]
        out.append(
            DtcEntry(
                code=code,
                raw_code=raw16,
                status=decode_kwp_dtc_status_label(st),
                status_byte=st,
            )
        )
    return out
