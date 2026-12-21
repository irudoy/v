"""Fail-closed configuration model for the JK08A CAN Telemetry v3 producer."""

from __future__ import annotations

from dataclasses import dataclass
import struct

from patches import can_telemetry_profile


CONFIG_MAGIC = 0x4354
CONFIG_VERSION = 3
CONFIG_INTEGRITY = 0x54454C33
CONFIG_SIZE = 16
STOCK_MAILBOX_RECORD = bytes.fromhex("05000000")
MAX_BASE_CAN_ID = 0x6F0
CONTROL_CAN_ID_OFFSET = 0x0F


@dataclass(frozen=True)
class Configuration:
    enabled: bool = False
    can_id: int = 0x6F0
    tick_divisor: int = 1

    def is_valid(self, manifest=None):
        manifest = manifest or can_telemetry_profile.load_manifest()
        return all(
            (
                type(self.enabled) is bool,
                type(self.can_id) is int,
                1 <= self.can_id <= MAX_BASE_CAN_ID,
                type(self.tick_divisor) is int,
                1 <= self.tick_divisor <= 0xFF,
                manifest.protocol_version == CONFIG_VERSION,
            )
        )

    def to_bytes(self, manifest=None):
        manifest = manifest or can_telemetry_profile.load_manifest()
        if not self.is_valid(manifest):
            raise ValueError("CAN telemetry configuration is invalid")
        return struct.pack(
            ">H6BHHI",
            CONFIG_MAGIC,
            CONFIG_VERSION,
            int(self.enabled),
            0,
            0,
            self.tick_divisor,
            0,
            self.can_id,
            manifest.schema_crc16,
            CONFIG_INTEGRITY,
        )

    @classmethod
    def from_bytes(cls, data, manifest=None):
        manifest = manifest or can_telemetry_profile.load_manifest()
        data = bytes(data)
        if len(data) != CONFIG_SIZE:
            raise ValueError(
                f"CAN telemetry configuration is {len(data)} bytes, expected {CONFIG_SIZE}"
            )
        (
            magic,
            version,
            enabled,
            reserved0,
            reserved1,
            tick_divisor,
            reserved2,
            can_id,
            schema_crc,
            integrity,
        ) = struct.unpack(">H6BHHI", data)
        if enabled not in (0, 1):
            raise ValueError("CAN telemetry enable byte is invalid")
        if not all(
            (
                magic == CONFIG_MAGIC,
                version == CONFIG_VERSION,
                reserved0 == 0,
                reserved1 == 0,
                tick_divisor != 0,
                reserved2 == 0,
                1 <= can_id <= MAX_BASE_CAN_ID,
                schema_crc == manifest.schema_crc16,
                integrity == CONFIG_INTEGRITY,
            )
        ):
            raise ValueError("CAN telemetry configuration contract differs")
        result = cls(bool(enabled), can_id, tick_divisor)
        if not result.is_valid(manifest):
            raise ValueError("CAN telemetry decoded configuration is invalid")
        return result

    def mailbox_record(self):
        encoded_id = self.can_id << 5
        return bytes((0x04, 0x08, encoded_id >> 8, encoded_id & 0xFF))

    @property
    def control_can_id(self):
        return self.can_id + CONTROL_CAN_ID_OFFSET


def default_configuration():
    manifest = can_telemetry_profile.load_manifest()
    return Configuration(
        enabled=False,
        can_id=manifest.candidate_can_id,
        tick_divisor=manifest.candidate_tick_divisor,
    )
