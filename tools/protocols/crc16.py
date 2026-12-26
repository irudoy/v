"""Pure stdlib CRC-16 helpers for CAN Telemetry v3, Live Tuning, and Nissan VIN 0x3B 0x81."""

from __future__ import annotations

NISSAN_VIN_LENGTH = 17
NISSAN_VIN_RECORD_LENGTH = 19


def crc16_ccitt_false_update(crc: int, data: bytes | bytearray | memoryview) -> int:
    """Incrementally update a CRC-16/CCITT-FALSE accumulator."""
    value = crc & 0xFFFF
    for byte in bytes(data):
        value ^= byte << 8
        for _ in range(8):
            value = ((value << 1) ^ 0x1021) & 0xFFFF if value & 0x8000 else (value << 1) & 0xFFFF
    return value


def crc16_ccitt_false(data: bytes | bytearray | memoryview) -> int:
    """Compute CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF) over ``data``."""
    return crc16_ccitt_false_update(0xFFFF, data)


def crc16_x25_update(crc: int, data: bytes | bytearray | memoryview) -> int:
    """Incrementally update a reflected CRC-16/X-25 accumulator (pre-final XOR)."""
    value = crc & 0xFFFF
    for byte in bytes(data):
        value ^= byte
        for _ in range(8):
            value = ((value >> 1) ^ 0x8408) & 0xFFFF if value & 1 else (value >> 1) & 0xFFFF
    return value


def crc16_x25(data: bytes | bytearray | memoryview) -> int:
    """Compute CRC-16/X-25 (poly 0x1021 reflected 0x8408, init 0xFFFF, xorout 0xFFFF).

    Matches Nissan CONSULT-III Plus ``PluginScrManeger.dll`` / ``CommonData.dll``
    ``MakeCRC`` over the 17-byte ASCII VIN (standard check ``b"123456789" -> 0x906E``).
    """
    return (~crc16_x25_update(0xFFFF, data)) & 0xFFFF


def vin_write_payload(vin: str | bytes) -> bytes:
    """Build the 19-byte Nissan SID ``0x3B`` LID ``0x81`` VIN payload (17B ASCII + 2B LE CRC).

    ECU silicon stores and reads back all 19 bytes verbatim without computing a CRC;
    CONSULT-III Plus appends ``crc16_x25(vin_ascii)`` in little-endian wire order.
    """
    raw = (
        vin.strip().upper().encode("ascii") if isinstance(vin, str) else bytes(vin).strip().upper()
    )
    if len(raw) != NISSAN_VIN_LENGTH:
        raise ValueError(
            f"VIN must be exactly {NISSAN_VIN_LENGTH} ASCII characters, got {len(raw)}"
        )
    if not all((0x30 <= b <= 0x39) or (0x41 <= b <= 0x5A) for b in raw):
        raise ValueError("VIN must contain only uppercase ASCII letters A-Z and digits 0-9")
    return raw + crc16_x25(raw).to_bytes(2, "little")


def verify_vin_readback(payload: bytes | bytearray | memoryview) -> tuple[str, bool]:
    """Decode a 19-byte ``0x21 0x81`` VIN readback into ``(vin_ascii, crc_ok)``."""
    raw = bytes(payload)
    if len(raw) < NISSAN_VIN_RECORD_LENGTH:
        raise ValueError(f"VIN readback requires {NISSAN_VIN_RECORD_LENGTH} bytes, got {len(raw)}")
    vin_bytes = raw[:NISSAN_VIN_LENGTH]
    stored_crc = int.from_bytes(raw[NISSAN_VIN_LENGTH:NISSAN_VIN_RECORD_LENGTH], "little")
    vin_text = bytes(b for b in vin_bytes if 0x20 <= b <= 0x7E).decode("ascii", errors="ignore")
    return vin_text, (stored_crc == crc16_x25(vin_bytes))


__all__ = [
    "NISSAN_VIN_LENGTH",
    "NISSAN_VIN_RECORD_LENGTH",
    "crc16_ccitt_false",
    "crc16_ccitt_false_update",
    "crc16_x25",
    "crc16_x25_update",
    "verify_vin_readback",
    "vin_write_payload",
]
