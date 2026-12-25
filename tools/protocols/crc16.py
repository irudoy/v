"""Pure stdlib CRC-16/CCITT-FALSE helpers for CAN Telemetry v3 and Live Tuning."""

from __future__ import annotations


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


__all__ = ["crc16_ccitt_false", "crc16_ccitt_false_update"]
