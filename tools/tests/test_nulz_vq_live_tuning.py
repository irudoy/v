"""Tests for 1ME3B Live Tuning ROM definitions and nulz.vq plugin multi-ROM support."""

from __future__ import annotations

import importlib
import struct
import sys
import types
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import pytest

from patches import live_tuning as lt_patch
from tools.logs import live_tuning_protocol as ltp
from tools.mapkit import rom_defs_pack

ROOT = Path(__file__).resolve().parents[2]
ROM_DEFS_PATH = ROOT / "defs" / "rom-defs"


# ---------------------------------------------------------------------------
# Lightweight nulz.sdk + RomSession test harness (no external studio dep)
# ---------------------------------------------------------------------------


class _StubModule(types.ModuleType):
    def __getattr__(self, name: str) -> Any:
        raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)


def _ensure_nulz_sdk(monkeypatch: pytest.MonkeyPatch):
    """Import nulz.sdk if installed, else register a faithful in-memory stub."""
    try:
        return importlib.import_module("nulz.sdk")
    except ModuleNotFoundError:
        pass

    class LiveSyncState(Enum):
        IDLE = "idle"
        PENDING = "pending"
        SYNCED = "synced"
        FAILED = "failed"

    class LiveTuningError(RuntimeError):
        def __init__(self, message: str, *, status=None) -> None:
            super().__init__(message)
            self.status = status

    @dataclass(frozen=True)
    class LiveResourceUsage:
        label: str
        used: int
        total: int
        unit: str = ""

    @dataclass(frozen=True)
    class LiveAllocationItem:
        item_id: str
        table_name: str
        rom_addr: int
        length: int
        state: str = "active"
        detail: str = ""
        protocol_meta: dict[str, Any] = field(default_factory=dict)

    @dataclass(frozen=True)
    class LiveTuningRomMeta:
        protocol: str = ""
        allowed_windows: tuple[tuple[int, int], ...] = ()
        capabilities: tuple[str, ...] = ()
        bus_coexistence: str = "shared"
        safety_semantics: str = "volatile_ram_overlay"
        protocol_meta: dict[str, Any] = field(default_factory=dict)

        def contains_rom_range(self, addr: int, length: int) -> bool:
            return length > 0 and any(
                start <= addr and addr + length <= end for start, end in self.allowed_windows
            )

    @dataclass(frozen=True)
    class LiveTuningTableMeta:
        live_tunable: bool = False
        mode: str = "flash_only"
        axis_mono: str | None = None
        context_selector: dict[str, Any] = field(default_factory=dict)
        protocol_meta: dict[str, Any] = field(default_factory=dict)

        @property
        def is_live_tunable(self) -> bool:
            return bool(self.live_tunable) and self.mode != "flash_only"

    @dataclass(frozen=True)
    class LiveTuningStatus:
        armed: bool = False
        locked_keep_ram: bool = False
        connected: bool = False
        ram_diverged: bool = False
        allocations: tuple[LiveAllocationItem, ...] = ()
        resources: tuple[LiveResourceUsage, ...] = ()
        last_error: str = ""
        fingerprint_hex: str = ""

        @property
        def active_allocation_count(self) -> int:
            return len(self.allocations)

    nulz_pkg = _StubModule("nulz")
    sdk_mod = _StubModule("nulz.sdk")
    sdk_mod.LiveAllocationItem = LiveAllocationItem
    sdk_mod.LiveResourceUsage = LiveResourceUsage
    sdk_mod.LiveSyncState = LiveSyncState
    sdk_mod.LiveTuningError = LiveTuningError
    sdk_mod.LiveTuningRomMeta = LiveTuningRomMeta
    sdk_mod.LiveTuningStateListener = object
    sdk_mod.LiveTuningStatus = LiveTuningStatus
    sdk_mod.LiveTuningTableMeta = LiveTuningTableMeta
    nulz_pkg.sdk = sdk_mod
    monkeypatch.setitem(sys.modules, "nulz", nulz_pkg)
    monkeypatch.setitem(sys.modules, "nulz.sdk", sdk_mod)
    protocols_stub = _StubModule("tools.nulz_vq_plugin.protocols")
    protocols_stub.VQ_DEFAULT_CAN_ID = 0x6F0
    monkeypatch.setitem(sys.modules, "tools.nulz_vq_plugin.protocols", protocols_stub)
    return sdk_mod


@dataclass(frozen=True)
class _FakeByteChange:
    offset: int
    before: bytes
    after: bytes


@dataclass(frozen=True)
class _FakeTransaction:
    changes: tuple[_FakeByteChange, ...]


@dataclass(frozen=True)
class _FakeTableDef:
    id: str
    name: str
    address: int
    byte_length: int
    element_width: int
    live_tuning: object
    mirrors: tuple[int, ...] = ()
    bit_mask: int | None = None
    x_axis: object = None
    y_axis: object = None
    switch_regions: tuple[tuple[int, int], ...] = ()

    @property
    def is_multi_segment_switch(self) -> bool:
        return bool(self.switch_regions)

    @property
    def all_addresses(self) -> tuple[int, ...]:
        return (self.address, *self.mirrors)


@dataclass(frozen=True)
class _FakeAxisDef:
    kind: str
    name: str
    address: int
    byte_length: int
    element_width: int
    live_tuning: object
    mirrors: tuple[int, ...] = ()

    @property
    def all_addresses(self) -> tuple[int, ...]:
        return (self.address, *self.mirrors)


@dataclass
class _FakeRomDef:
    rom_id: object
    live_tuning: object
    tables: list[_FakeTableDef]

    def table_by_id(self, table_id: str) -> _FakeTableDef | None:
        for tbl in self.tables:
            if tbl.id == table_id:
                return tbl
        return None


class _FakeRomSession:
    def __init__(self, definition: _FakeRomDef, image: bytes) -> None:
        self.definition = definition
        self.stock_bytes = bytes(image)
        self.working = bytearray(image)
        self._listeners: list[Any] = []

    def add_transaction_listener(self, listener) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def remove_transaction_listener(self, listener) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def checksum_offsets(self) -> frozenset[int]:
        return frozenset()

    def table(self, table_id: str) -> _FakeTableDef:
        found = self.definition.table_by_id(table_id)
        assert found is not None
        return found

    def write(self, offset: int, data: bytes) -> None:
        self.write_multi([(offset, data)])

    def write_multi(self, writes: list[tuple[int, bytes]]) -> None:
        changes = []
        for offset, data in writes:
            before = bytes(self.working[offset : offset + len(data)])
            self.working[offset : offset + len(data)] = data
            changes.append(_FakeByteChange(offset, before, bytes(data)))
        tx = _FakeTransaction(tuple(changes))
        for listener in tuple(self._listeners):
            listener(tx, "edit")


class _ModelTransport:
    """In-memory LiveTuningTransportProvider backed by patches.live_tuning.LiveTuningModel."""

    def __init__(self, model: lt_patch.LiveTuningModel) -> None:
        self.model = model
        self.frames_sent = 0

    def _send(self, frame: bytes):
        self.frames_sent += 1
        resp = self.model.handle_frame(frame)
        op, status, data4, crc_ok = ltp.decode_response(resp)
        assert crc_ok
        return op, ltp.Status(status), data4

    def hello(self, page: int):
        _, status, data4 = self._send(ltp.build_hello(page))
        assert status == ltp.Status.OK
        if page == 0:
            return ltp.parse_hello_page0(data4)
        if page == 1:
            return ltp.parse_hello_page1(data4)
        return ltp.parse_hello_page2(data4)

    def unlock(self, key: int, mode: int = ltp.UNLOCK_MODE_UNLOCK) -> int:
        _, status, _ = self._send(ltp.build_unlock(key, mode))
        return int(status)

    def revert_all(self) -> int:
        _, status, _ = self._send(ltp.build_revert_all())
        return int(status)

    def map_slot(
        self,
        slot: int,
        rom_addr: int,
        pool_off: int,
        length: int,
        flags: int,
        initial_bytes: bytes | None = None,
    ) -> int:
        assert initial_bytes is None
        _, st, _ = self._send(ltp.build_map_prep(slot, rom_addr, flags | ltp.MAP_FLAG_COPY_FLASH))
        if st != ltp.Status.OK:
            return int(st)
        _, st, _ = self._send(ltp.build_map_commit(slot, pool_off, length))
        return int(st)

    def unmap_slot(self, slot: int) -> int:
        _, st, _ = self._send(ltp.build_unmap(slot))
        return int(st)

    def write_small(self, pool_off: int, data: bytes, seq: int) -> int:
        val = data[0] if len(data) == 1 else int.from_bytes(data, "big")
        _, st, _ = self._send(ltp.build_write_small(pool_off, val, width=len(data), seq=seq))
        return int(st)

    def write_staging(self, slot: int, pool_off: int, data: bytes) -> int:
        _, st, _ = self._send(
            ltp.build_stream_set(pool_off, len(data), mode=ltp.STREAM_MODE_STAGING)
        )
        if st != ltp.Status.OK:
            return int(st)
        crc = 0xFFFF
        for idx, pos in enumerate(range(0, len(data), 4)):
            chunk = data[pos : pos + 4]
            crc = ltp.crc16_ccitt_false_update(crc, chunk)
            _, st, _ = self._send(ltp.build_stream_data(idx & 0xFF, chunk))
            if st != ltp.Status.OK:
                return int(st)
        _, st, _ = self._send(
            ltp.build_stream_commit(crc, slot=slot, commit_mode=ltp.COMMIT_MODE_STAGING)
        )
        return int(st)

    def write_ping_pong(self, slot: int, new_pool_off: int, data: bytes) -> int:
        _, st, _ = self._send(
            ltp.build_stream_set(new_pool_off, len(data), mode=ltp.STREAM_MODE_INACTIVE_POOL)
        )
        if st != ltp.Status.OK:
            return int(st)
        crc = 0xFFFF
        for idx, pos in enumerate(range(0, len(data), 4)):
            chunk = data[pos : pos + 4]
            crc = ltp.crc16_ccitt_false_update(crc, chunk)
            _, st, _ = self._send(ltp.build_stream_data(idx & 0xFF, chunk))
            if st != ltp.Status.OK:
                return int(st)
        _, st, _ = self._send(
            ltp.build_stream_commit(crc, slot=slot, commit_mode=ltp.COMMIT_MODE_PING_PONG)
        )
        return int(st)

    def scalar_set(self, scalar_id: int, sub_off: int, data: bytes, seq: int) -> int:
        val = data[0] if len(data) == 1 else int.from_bytes(data, "big")
        _, st, _ = self._send(
            ltp.build_scalar_set(scalar_id, sub_off, val, width=len(data), seq=seq)
        )
        return int(st)

    def scalar_revert(self, scalar_id: int) -> int:
        _, st, _ = self._send(ltp.build_scalar_revert(scalar_id))
        return int(st)

    def read_bytes(self, region: int, offset: int, length: int) -> bytes:
        out = bytearray()
        pos = 0
        while pos < length:
            n = min(4, length - pos)
            _, st, data4 = self._send(ltp.build_read(region, offset + pos, n, seq=pos & 0xFF))
            assert st == ltp.Status.OK
            out.extend(ltp.parse_read_response(data4, n))
            pos += n
        return bytes(out)

    def discover_slots(self) -> list[tuple[int, int, int, int, int, int]]:
        raw = self.read_bytes(ltp.READ_REGION_REDIRECT_TABLE, 0, ltp.MAX_SLOTS * 12)
        active = []
        for slot in range(ltp.MAX_SLOTS):
            rom_addr, ram_addr = ltp.parse_redirect_entry(raw[slot * 8 : slot * 8 + 8])
            if rom_addr == 0:
                continue
            length, flags, gen = ltp.parse_redirect_meta(
                raw[ltp.MAX_SLOTS * 8 + slot * 4 : ltp.MAX_SLOTS * 8 + slot * 4 + 4]
            )
            active.append((slot, rom_addr, ram_addr, length, flags, gen))
        return active

    @staticmethod
    def default_session_key_for_fingerprint(fingerprint: int) -> int:
        return lt_patch.derive_session_key(fingerprint)


# ---------------------------------------------------------------------------
# ROM definitions metadata tests (JK08A, 1ME3B, JK00D)
# ---------------------------------------------------------------------------


def test_build_rom_defs_emits_1me3b_and_jk08a_live_tuning_metadata():
    by_rom = rom_defs_pack.load_resolved_pack(ROM_DEFS_PATH)

    jk_entry = rom_defs_pack.unfreeze(by_rom["JK08A"])
    assert jk_entry["live_tuning"]["protocol_meta"]["config_addr"] == lt_patch.JK08A_CONFIG_ADDR
    assert jk_entry["live_tuning"]["protocol_meta"]["pool_size"] == lt_patch.JK08A_POOL_SIZE

    me3b_entry = rom_defs_pack.unfreeze(by_rom["1ME3B"])
    meta = me3b_entry["live_tuning"]
    pm = meta["protocol_meta"]
    assert meta["protocol"] == "vq_ramtune_v1"
    assert [tuple(w) for w in meta["allowed_windows"]] == list(lt_patch.ME3B_ALLOWED_WINDOWS)
    assert "ram_overlay" in meta["capabilities"]
    assert pm["config_addr"] == lt_patch.ME3B_CONFIG_ADDR
    assert pm["pool_size"] == lt_patch.ME3B_POOL_SIZE == 16384
    assert pm["pool_base"] == lt_patch.ME3B_POOL_BASE == 0xFFFF1180
    assert pm["max_slots"] == 16
    assert pm["max_slot_length"] == 1024
    assert pm["staging_size"] == 64
    assert len(pm["direct_scalars"]) == 10
    assert [s["scalar_id"] for s in pm["direct_scalars"]] == list(range(10))
    assert pm["direct_scalars"][7]["name"] == "rev_limit_fuel_cut_caps"
    assert pm["direct_scalars"][8]["name"] == "rev_limit_throttle_cut"
    assert pm["direct_scalars"][9]["name"] == "rev_limit_fuel_cut_curves"

    by_addr = {tbl["address"]: tbl for tbl in me3b_entry["tables"]}

    # Dual MAF linked pair on 1ME3B.
    assert by_addr[0x00015996]["live_tuning"] == {
        "live_tunable": True,
        "mode": "ram_overlay",
        "protocol_meta": {
            "capability": "hooked_implicit_1d",
            "linked_addresses": [0x00015916],
        },
    }
    assert by_addr[0x00015916]["live_tuning"] == {
        "live_tunable": True,
        "mode": "ram_overlay",
        "protocol_meta": {
            "capability": "hooked_implicit_1d",
            "linked_addresses": [0x00015996],
        },
    }

    # All 3 VQ37 MSCF limiter families across 5 map slots -> 15 ms_limiter_shadow tables.
    limiters = [
        tbl
        for tbl in me3b_entry["tables"]
        if (tbl["live_tuning"].get("protocol_meta") or {}).get("capability") == "ms_limiter_shadow"
    ]
    assert len(limiters) == 15
    for sid in (7, 8, 9):
        slots = sorted(
            tbl["live_tuning"]["context_selector"]["active_map_slot"]
            for tbl in limiters
            if tbl["live_tuning"]["protocol_meta"]["scalar_id"] == sid
        )
        assert slots == [0, 1, 2, 3, 4]

    # Direct scalars 0..2 present in 1ME3B ROM defs.
    assert by_addr[0x00009170]["live_tuning"] == {
        "live_tunable": True,
        "mode": "direct_scalar",
        "protocol_meta": {"capability": "direct_scalar", "scalar_id": 0, "sub_off": 0},
    }
    assert by_addr[0x00008965]["live_tuning"] == {
        "live_tunable": True,
        "mode": "direct_scalar",
        "protocol_meta": {"capability": "direct_scalar", "scalar_id": 1, "sub_off": 0},
    }
    assert by_addr[0x000094D4]["live_tuning"] == {
        "live_tunable": True,
        "mode": "direct_scalar",
        "protocol_meta": {"capability": "direct_scalar", "scalar_id": 2, "sub_off": 0},
    }

    # Verified non-hooked / direct-indexed tables remain flash_only.
    for flash_addr in (
        0x00011DFC,
        0x00014190,
        0x00015D54,
        0x00016AF6,
        0x00008538,
        0x0000FA7C,  # Requested Torque Conversion by QH0 (direct inverse search reads)
        0x00014832,  # Throttle Angle-to-Area Conversion (direct Flash reads)
    ):
        assert by_addr[flash_addr]["live_tuning"] == {"live_tunable": False, "mode": "flash_only"}

    # Direct-read ETCS/DBW tables also downgrade their ROM axes to flash_only.
    for dbw_addr in (0x0000FA7C, 0x00014832):
        tbl = by_addr[dbw_addr]
        for ax_key in ("x_axis", "y_axis"):
            ax = tbl.get(ax_key)
            if ax is not None and ax.get("kind") == "rom":
                assert ax["live_tuning"] == {"live_tunable": False, "mode": "flash_only"}

    # Ignition Engine Load X-axis (0x00013716) has a direct top-breakpoint clamp
    # at 0x0743B8 -> downgraded to flash_only even on live 2d_finisher ignition maps.
    ign_tables_1me3b = [
        tbl
        for tbl in me3b_entry["tables"]
        if (tbl.get("x_axis") or {}).get("address") == 0x00013716
    ]
    assert ign_tables_1me3b
    for tbl in ign_tables_1me3b:
        assert tbl["x_axis"]["live_tuning"] == {"live_tunable": False, "mode": "flash_only"}
        if (tbl["live_tuning"].get("protocol_meta") or {}).get("capability") == "2d_finisher":
            assert tbl["y_axis"]["live_tuning"]["mode"] == "ram_overlay"
            assert tbl["y_axis"]["live_tuning"]["protocol_meta"]["capability"] == "explicit_axis"

    # No flash_only table on 1ME3B may expose a live ROM axis.
    for tbl in me3b_entry["tables"]:
        if tbl["live_tuning"]["mode"] == "flash_only":
            for ax_key in ("x_axis", "y_axis"):
                ax = tbl.get(ax_key)
                if ax is not None and ax.get("kind") == "rom":
                    assert ax["live_tuning"] == {"live_tunable": False, "mode": "flash_only"}

    # Symmetric JK08A counterparts: direct-read ETCS/DBW tables & Ignition Load axis.
    jk_by_addr = {tbl["address"]: tbl for tbl in jk_entry["tables"]}
    for jk_flash_addr in (0x0000E98E, 0x00013202):
        tbl = jk_by_addr[jk_flash_addr]
        assert tbl["live_tuning"] == {"live_tunable": False, "mode": "flash_only"}
        for ax_key in ("x_axis", "y_axis"):
            ax = tbl.get(ax_key)
            if ax is not None and ax.get("kind") == "rom":
                assert ax["live_tuning"] == {"live_tunable": False, "mode": "flash_only"}

    ign_tables_jk08a = [
        tbl for tbl in jk_entry["tables"] if (tbl.get("x_axis") or {}).get("address") == 0x00011EBE
    ]
    assert ign_tables_jk08a
    for tbl in ign_tables_jk08a:
        assert tbl["x_axis"]["live_tuning"] == {"live_tunable": False, "mode": "flash_only"}
        if (tbl["live_tuning"].get("protocol_meta") or {}).get("capability") == "2d_finisher":
            assert tbl["y_axis"]["live_tuning"]["mode"] == "ram_overlay"
            assert tbl["y_axis"]["live_tuning"]["protocol_meta"]["capability"] == "explicit_axis"

    for tbl in jk_entry["tables"]:
        if tbl["live_tuning"]["mode"] == "flash_only":
            for ax_key in ("x_axis", "y_axis"):
                ax = tbl.get(ax_key)
                if ax is not None and ax.get("kind") == "rom":
                    assert ax["live_tuning"] == {"live_tunable": False, "mode": "flash_only"}

    # Non-live-tuning ROM emits no live_tuning block.
    jk00d_entry = by_rom["JK00D"]
    assert "live_tuning" not in jk00d_entry


def test_vq_rom_defs_unifies_paired_dtc_switches_with_short_descriptions():
    by_rom = rom_defs_pack.load_resolved_pack(ROM_DEFS_PATH)

    jk_dtcs = {
        tbl["name"]: tbl
        for tbl in by_rom["JK08A"]["tables"]
        if tbl["type"] == "Switch" and tbl["category"] == "Diagnostics / DTC"
    }
    assert len(jk_dtcs) >= 1
    assert not any(
        token in name
        for name in jk_dtcs
        for token in ("1/2 Descriptor", "2/2 Attribute", "1/2", "2/2")
    )
    for tbl in jk_dtcs.values():
        assert len(tbl["states"]) == 2
        seg_lists = [state.get("segments") for state in tbl["states"]]
        if any(seg_lists):
            assert all(isinstance(segs, (list, tuple)) and len(segs) >= 2 for segs in seg_lists)
            assert [s["address"] for s in seg_lists[0]] == [s["address"] for s in seg_lists[1]]
            for segs in seg_lists:
                assert all(seg["data_hex"].strip() for seg in segs)

    p0306 = jk_dtcs["DTC P0306 - Cylinder 6 Misfire Detected"]
    assert len(p0306["states"]) == 2
    assert len(p0306["states"][0]["segments"]) == 2
    assert len(p0306["states"][1]["segments"]) == 2

    p0420 = jk_dtcs["DTC P0420 - Catalyst System Efficiency Below Threshold Bank 1"]
    assert [seg["address"] for seg in p0420["states"][0]["segments"]] == [0x1942C, 0x1603A]
    assert p0420["states"][0]["segments"][1]["data_hex"] == "00 A0"
    assert p0420["states"][1]["segments"][1]["data_hex"] == "00 00"
    assert "Atomically toggles both" in p0420["description"]

    p1610 = jk_dtcs["DTC P1610 - NATS Lock Mode Immobilizer Fault"]
    assert p1610["address"] == 0x19540
    assert "segments" not in p1610["states"][0]
    assert p1610["states"][0]["data_hex"].startswith("0D 05")


# ---------------------------------------------------------------------------
# nulz_vq_plugin LiveTuningManager 1ME3B multi-ROM tests
# ---------------------------------------------------------------------------


def test_nulz_vq_plugin_1me3b_config_addr_dual_maf_and_vq37_limiters(monkeypatch):
    sdk = _ensure_nulz_sdk(monkeypatch)
    sys.modules.pop("tools.nulz_vq_plugin.live_tuning", None)
    plugin_lt = importlib.import_module("tools.nulz_vq_plugin.live_tuning")

    assert "1ME3B" in plugin_lt.VQ_LIVE_TUNING_SUPPORTED_ECUS
    assert "ME3B_LTCF_CONFIG_ADDR" in plugin_lt.__all__
    assert plugin_lt.ME3B_LTCF_CONFIG_ADDR == lt_patch.ME3B_CONFIG_ADDR
    assert plugin_lt.ME3B_POOL_BASE == lt_patch.ME3B_POOL_BASE

    cfg = lt_patch.default_1me3b_config()
    image = bytearray(0x180000)
    image[lt_patch.ME3B_CONFIG_ADDR : lt_patch.ME3B_CONFIG_ADDR + lt_patch.CONFIG_SIZE] = (
        lt_patch.encode_config(cfg)
    )
    # Seed stock bytes for Dual MAF banks, direct scalar 0, and VQ37 limiters.
    image[0x00015996 : 0x00015996 + 128] = bytes(range(128))
    image[0x00015916 : 0x00015916 + 128] = bytes(range(128))
    struct.pack_into(">H", image, 0x00009170, 0x1A2B)
    struct.pack_into(">HH", image, 0x00009266, 0x1D00, 0x1D40)
    struct.pack_into(">H", image, 0x0000935E, 0x1C00)
    for i in range(16):
        struct.pack_into(">H", image, 0x000172B6 + i * 2, 0x1800 + i * 0x10)

    assert (
        plugin_lt._extract_rom_ltcf_fingerprint(image, config_addr=lt_patch.ME3B_CONFIG_ADDR)
        == cfg.build_fingerprint
    )

    rom_meta = sdk.LiveTuningRomMeta(
        protocol="vq_ramtune_v1",
        allowed_windows=cfg.allowed_windows,
        capabilities=("table_overlay", "axis_overlay", "direct_scalar", "context_scalar"),
        protocol_meta={
            "config_addr": lt_patch.ME3B_CONFIG_ADDR,
            "pool_size": cfg.pool_size,
            "pool_base": lt_patch.ME3B_POOL_BASE,
            "max_slots": cfg.max_slots,
            "max_slot_length": ltp.MAX_SLOT_LENGTH,
            "staging_size": ltp.STAGING_SIZE,
            "direct_scalars": [
                {
                    "scalar_id": s.scalar_id,
                    "name": s.name,
                    "rom_addr": s.rom_addr,
                    "shadow_off": s.shadow_off,
                    "width": s.width,
                    "total_bytes": s.total_bytes,
                    "allowed_sub_offs": list(s.allowed_sub_offs),
                    "reject_zero": s.reject_zero,
                    "requires_mscf": s.requires_mscf,
                }
                for s in lt_patch.ME3B_DIRECT_SCALARS
            ],
        },
    )

    tables = [
        _FakeTableDef(
            id="maf_b1",
            name="MAF Sensor Transfer - Bank 1",
            address=0x00015996,
            byte_length=128,
            element_width=2,
            live_tuning=sdk.LiveTuningTableMeta(
                live_tunable=True,
                mode="table_overlay",
                protocol_meta={
                    "capability": "hooked_implicit_1d",
                    "linked_addresses": [0x00015916],
                },
            ),
        ),
        _FakeTableDef(
            id="maf_b2",
            name="MAF Sensor Transfer - Bank 2",
            address=0x00015916,
            byte_length=128,
            element_width=2,
            live_tuning=sdk.LiveTuningTableMeta(
                live_tunable=True,
                mode="table_overlay",
                protocol_meta={
                    "capability": "hooked_implicit_1d",
                    "linked_addresses": [0x00015996],
                },
            ),
        ),
        _FakeTableDef(
            id="lim_caps_m1",
            name="Map 1 - Engine Speed Limit - Fuel Cut Caps",
            address=0x00009266,
            byte_length=4,
            element_width=2,
            live_tuning=sdk.LiveTuningTableMeta(
                live_tunable=True,
                mode="context_scalar",
                context_selector={"active_map_slot": 0},
                protocol_meta={
                    "capability": "ms_limiter_shadow",
                    "scalar_id": 7,
                    "sub_off": 0,
                },
            ),
        ),
        _FakeTableDef(
            id="lim_thr_m1",
            name="Map 1 - Engine Speed Limit - Throttle Request",
            address=0x0000935E,
            byte_length=2,
            element_width=2,
            live_tuning=sdk.LiveTuningTableMeta(
                live_tunable=True,
                mode="context_scalar",
                context_selector={"active_map_slot": 0},
                protocol_meta={
                    "capability": "ms_limiter_shadow",
                    "scalar_id": 8,
                    "sub_off": 0,
                },
            ),
        ),
        _FakeTableDef(
            id="lim_curves_m1",
            name="Map 1 - Engine Speed Limit - Fuel Cut Curves",
            address=0x000172B6,
            byte_length=32,
            element_width=2,
            live_tuning=sdk.LiveTuningTableMeta(
                live_tunable=True,
                mode="context_scalar",
                context_selector={"active_map_slot": 0},
                protocol_meta={
                    "capability": "ms_limiter_shadow",
                    "scalar_id": 9,
                    "sub_off": 0,
                },
            ),
        ),
        _FakeTableDef(
            id="gear_direct",
            name="Gear Transition Request - Recovery Decrement",
            address=0x00015D54,
            byte_length=16,
            element_width=2,
            live_tuning=sdk.LiveTuningTableMeta(live_tunable=False, mode="flash_only"),
        ),
    ]
    rom_def = _FakeRomDef(
        rom_id=types.SimpleNamespace(xmlid="1ME3B"),
        live_tuning=rom_meta,
        tables=tables,
    )
    provider = plugin_lt.VqLiveTuningProvider()
    assert provider.supports_rom(rom_def) is True

    model = lt_patch.LiveTuningModel(
        rom="1ME3B",
        config=cfg,
        rom_bytes=bytes(image),
        ms_fuel_cut_caps=tuple(bytes(image[0x00009266 : 0x00009266 + 4]) for _ in range(5)),
        ms_fuel_cut_curves=tuple(bytes(image[0x000172B6 : 0x000172B6 + 32]) for _ in range(5)),
        ms_throttle_values=(0x1C00,) * 5,
    )
    transport = _ModelTransport(model)
    session = _FakeRomSession(rom_def, bytes(image))
    mgr = plugin_lt.VqLiveTuningManager(session, transport, initial_active_map_slot=0)

    # Arm extracts 1ME3B fingerprint from 0x00142300 and binds 16 KiB pool.
    status = mgr.arm()
    assert status.armed is True
    assert mgr.pool_size == 16384
    assert [r.label for r in status.resources] == ["Slots", "RAM Pool"]
    assert status.resources[1].total == 16384
    assert status.fingerprint_hex == f"0x{cfg.build_fingerprint:08X}"
    assert mgr.required_telemetry_semantics() == frozenset({"active_map_slot"})

    # Dual MAF Bank 1 edit maps BOTH Bank 1 and Bank 2 into the 16 KiB pool.
    session.write(0x00015996 + 4, struct.pack(">H", 0x2233))
    assert mgr.is_table_mapped("maf_b1")
    assert mgr.is_table_mapped("maf_b2")
    assert mgr.cell_state(0x00015996 + 4) == sdk.LiveSyncState.SYNCED

    # Edit all three VQ37 MSCF limiters (scalar_id 7, 8, and 9).
    session.write(0x00009266 + 2, struct.pack(">H", 0x1E20))
    session.write(0x0000935E, struct.pack(">H", 0x1C80))
    session.write(0x000172B6 + 30, struct.pack(">H", 0x1F10))
    assert model.ms_limiter_shadow[2:4] == struct.pack(">H", 0x1E20)
    assert model.ms_limiter_shadow[40:42] == struct.pack(">H", 0x1C80)
    assert model.ms_limiter_shadow[4 + 30 : 4 + 32] == struct.pack(">H", 0x1F10)
    assert mgr.cell_state(0x00009266 + 2) == sdk.LiveSyncState.SYNCED
    assert mgr.cell_state(0x0000935E) == sdk.LiveSyncState.SYNCED
    assert mgr.cell_state(0x000172B6 + 30) == sdk.LiveSyncState.SYNCED
    assert mgr.readback_verify_all() is True

    # Reconnect sync recovers Region 2 scalar_id 7, 8, and 9 alongside Dual MAF slots.
    recovered_status = mgr.reconnect_sync()
    assert recovered_status.active_allocation_count == 2
    assert mgr.ram_diverged is False
    assert mgr.cell_state(0x000172B6 + 30) == sdk.LiveSyncState.SYNCED

    # Vendor-neutral unmap_item unmaps Dual MAF pair atomically.
    first_item_id = recovered_status.allocations[0].item_id
    after_unmap = mgr.unmap_item(first_item_id)
    assert after_unmap.active_allocation_count == 0

    # Changing active Map Switching slot via vendor-neutral telemetry context clears SYNCED.
    mgr.on_telemetry_context({"active_map_slot": 1})
    assert mgr.active_map_slot == 1
    assert mgr.cell_state(0x00009266 + 2) == sdk.LiveSyncState.IDLE
    assert mgr.cell_state(0x0000935E) == sdk.LiveSyncState.IDLE
    assert mgr.cell_state(0x000172B6 + 30) == sdk.LiveSyncState.IDLE

    # Flash-only table edit stays calm/LOCAL ONLY: zero CAN frames, IDLE cells, no alarm.
    frames_before = transport.frames_sent
    session.write(0x00015D54, b"\x12\x34")
    assert transport.frames_sent == frames_before
    assert mgr.cell_state(0x00015D54) == sdk.LiveSyncState.IDLE
    assert mgr.ram_diverged is False
    assert mgr.last_error == ""

    # Unowned/unknown ROM address still fails closed -> FAILED + ram_diverged + last_error.
    frames_before = transport.frames_sent
    session.write(0x00015E00, b"\x99")
    assert transport.frames_sent == frames_before
    assert mgr.cell_state(0x00015E00) == sdk.LiveSyncState.FAILED
    assert mgr.ram_diverged is True
    assert "unknown ROM range" in mgr.last_error

    # Mismatched 1ME3B fingerprint in LTCF at 0x00142300 fails arm closed.
    bad_image = bytearray(image)
    struct.pack_into(">I", bad_image, lt_patch.ME3B_CONFIG_ADDR + 0x0C, 0xDEADBEEF)
    bad_session = _FakeRomSession(rom_def, bytes(bad_image))
    bad_mgr = plugin_lt.VqLiveTuningManager(bad_session, transport)
    with pytest.raises(sdk.LiveTuningError, match="build_fingerprint mismatch"):
        bad_mgr.arm()

    # Synthetic 1ME3B definition omitting pool_base and direct_scalars falls back
    # to 1ME3B pool_base (0xFFFF1180) and 10 1ME3B scalar specs.
    synth_meta = sdk.LiveTuningRomMeta(
        protocol="vq_ramtune_v1",
        allowed_windows=cfg.allowed_windows,
        protocol_meta={
            "config_addr": 0,
            "pool_size": cfg.pool_size,
            "pool_base": 0,
            "max_slots": cfg.max_slots,
            "max_slot_length": ltp.MAX_SLOT_LENGTH,
            "staging_size": ltp.STAGING_SIZE,
            "direct_scalars": [],
        },
    )
    synth_def = _FakeRomDef(
        rom_id=types.SimpleNamespace(xmlid="1ME3B"),
        live_tuning=synth_meta,
        tables=[],
    )
    synth_mgr = plugin_lt.VqLiveTuningManager(_FakeRomSession(synth_def, bytes(image)), transport)
    assert synth_mgr._pool_base == lt_patch.ME3B_POOL_BASE == 0xFFFF1180
    assert synth_mgr._config_addr() == lt_patch.ME3B_CONFIG_ADDR == 0x00142300
    assert len(synth_mgr._all_scalar_specs()) == 10
    assert synth_mgr._scalar_spec(0).rom_addr == 0x00009170
    assert synth_mgr._scalar_spec(9).name == "rev_limit_fuel_cut_curves"
    assert synth_mgr._scalar_spec(9).shadow_off == 0x04


def test_live_tuning_calm_flash_only_vs_strict_fail_closed_rejections(monkeypatch):
    sdk = _ensure_nulz_sdk(monkeypatch)
    sys.modules.pop("tools.nulz_vq_plugin.live_tuning", None)
    plugin_lt = importlib.import_module("tools.nulz_vq_plugin.live_tuning")

    cfg = lt_patch.default_1me3b_config()
    image = bytearray(0x180000)
    image[lt_patch.ME3B_CONFIG_ADDR : lt_patch.ME3B_CONFIG_ADDR + lt_patch.CONFIG_SIZE] = (
        lt_patch.encode_config(cfg)
    )
    # Seed valid direct scalar 0 (non-zero), monotonic u16 axis, and MSCF limiters.
    struct.pack_into(">H", image, 0x00009170, 0x1A2B)
    for i in range(4):
        struct.pack_into(">H", image, 0x00013000 + i * 2, (i + 1) * 100)
    struct.pack_into(">HH", image, 0x00009266, 0x1D00, 0x1D40)
    struct.pack_into(">HH", image, 0x0013B4F4, 0x1D00, 0x1D40)

    rom_meta = sdk.LiveTuningRomMeta(
        protocol="vq_ramtune_v1",
        allowed_windows=cfg.allowed_windows,
        capabilities=("table_overlay", "axis_overlay", "direct_scalar", "context_scalar"),
        protocol_meta={
            "config_addr": lt_patch.ME3B_CONFIG_ADDR,
            "pool_size": cfg.pool_size,
            "pool_base": lt_patch.ME3B_POOL_BASE,
            "max_slots": cfg.max_slots,
            "max_slot_length": ltp.MAX_SLOT_LENGTH,
            "staging_size": ltp.STAGING_SIZE,
            "direct_scalars": [
                {
                    "scalar_id": s.scalar_id,
                    "name": s.name,
                    "rom_addr": s.rom_addr,
                    "shadow_off": s.shadow_off,
                    "width": s.width,
                    "total_bytes": s.total_bytes,
                    "allowed_sub_offs": list(s.allowed_sub_offs),
                    "reject_zero": s.reject_zero,
                    "requires_mscf": s.requires_mscf,
                }
                for s in lt_patch.ME3B_DIRECT_SCALARS
            ],
        },
    )

    mono_axis = _FakeAxisDef(
        kind="rom",
        name="Engine Speed [RPM]",
        address=0x00013000,
        byte_length=8,
        element_width=2,
        live_tuning=sdk.LiveTuningTableMeta(
            live_tunable=True,
            mode="axis_overlay",
            axis_mono="u16",
            protocol_meta={"capability": "explicit_axis"},
        ),
    )
    tables = [
        _FakeTableDef(
            id="flash_only_tbl",
            name="Throttle Angle-to-Area Conversion",
            address=0x00014832,
            byte_length=16,
            element_width=2,
            live_tuning=sdk.LiveTuningTableMeta(live_tunable=False, mode="flash_only"),
        ),
        _FakeTableDef(
            id="dtc_p0420",
            name="DTC P0420 - Catalyst System Efficiency Below Threshold Bank 1",
            address=0x0001942C,
            byte_length=14,
            element_width=1,
            live_tuning=sdk.LiveTuningTableMeta(live_tunable=False, mode="flash_only"),
            switch_regions=((0x0001942C, 12), (0x0001603A, 2)),
        ),
        _FakeTableDef(
            id="live_2d",
            name="Fuel Compensation - Main",
            address=0x0000A0F4,
            byte_length=16,
            element_width=1,
            live_tuning=sdk.LiveTuningTableMeta(
                live_tunable=True,
                mode="table_overlay",
                protocol_meta={"capability": "2d_finisher"},
            ),
            x_axis=mono_axis,
        ),
        _FakeTableDef(
            id="out_of_window_live",
            name="Out-of-Window Live Table",
            address=0x00005000,
            byte_length=8,
            element_width=1,
            live_tuning=sdk.LiveTuningTableMeta(
                live_tunable=True,
                mode="table_overlay",
                protocol_meta={"capability": "2d_finisher"},
            ),
        ),
        _FakeTableDef(
            id="k_value",
            name="Base Fuel Schedule K-Value",
            address=0x00009170,
            byte_length=2,
            element_width=2,
            live_tuning=sdk.LiveTuningTableMeta(
                live_tunable=True,
                mode="direct_scalar",
                protocol_meta={
                    "capability": "direct_scalar",
                    "scalar_id": 0,
                    "sub_off": 0,
                },
            ),
        ),
        _FakeTableDef(
            id="lim_m2",
            name="Map 2 - Engine Speed Limit - Fuel Cut Caps",
            address=0x0013B4F4,
            byte_length=4,
            element_width=2,
            live_tuning=sdk.LiveTuningTableMeta(
                live_tunable=True,
                mode="context_scalar",
                context_selector={"active_map_slot": 1},
                protocol_meta={
                    "capability": "ms_limiter_shadow",
                    "scalar_id": 7,
                    "sub_off": 0,
                },
            ),
        ),
    ]
    rom_def = _FakeRomDef(
        rom_id=types.SimpleNamespace(xmlid="1ME3B"),
        live_tuning=rom_meta,
        tables=tables,
    )

    def _new_armed_mgr():
        model = lt_patch.LiveTuningModel(
            rom="1ME3B",
            config=cfg,
            rom_bytes=bytes(image),
            ms_fuel_cut_caps=tuple(bytes(image[0x00009266 : 0x00009266 + 4]) for _ in range(5)),
            ms_fuel_cut_curves=tuple(bytes(32) for _ in range(5)),
            ms_throttle_values=(0x1C00,) * 5,
        )
        tp = _ModelTransport(model)
        sess = _FakeRomSession(rom_def, bytes(image))
        mgr = plugin_lt.VqLiveTuningManager(sess, tp, initial_active_map_slot=0)
        mgr.arm()
        return sess, tp, mgr

    # 1. Calm LOCAL ONLY: single-region flash_only table AND multi-segment DTC switch.
    sess, tp, mgr = _new_armed_mgr()
    before = tp.frames_sent
    sess.write(0x00014832, b"\x01\x02")
    sess.write_multi([(0x0001942C, bytes(12)), (0x0001603A, b"\x00\x00")])
    assert tp.frames_sent == before
    assert mgr.cell_state(0x00014832) == sdk.LiveSyncState.IDLE
    assert mgr.cell_state(0x0001942C) == sdk.LiveSyncState.IDLE
    assert mgr.cell_state(0x0001603A) == sdk.LiveSyncState.IDLE
    assert mgr.ram_diverged is False
    assert mgr.last_error == ""

    # 2. Strict fail-closed: unowned/unknown address -> FAILED + ram_diverged + last_error.
    sess, tp, mgr = _new_armed_mgr()
    before = tp.frames_sent
    sess.write(0x00015000, b"\x77")
    assert tp.frames_sent == before
    assert mgr.cell_state(0x00015000) == sdk.LiveSyncState.FAILED
    assert mgr.ram_diverged is True
    assert mgr.last_error != ""

    # 3. Strict fail-closed: out-of-window address on a live-marked table.
    sess, tp, mgr = _new_armed_mgr()
    before = tp.frames_sent
    sess.write(0x00005000, b"\x55")
    assert tp.frames_sent == before
    assert mgr.cell_state(0x00005000) == sdk.LiveSyncState.FAILED
    assert mgr.ram_diverged is True
    assert "outside allowed ECU calibration windows" in mgr.last_error

    # 4. Strict fail-closed: non-monotonic axis edit.
    sess, tp, mgr = _new_armed_mgr()
    before = tp.frames_sent
    sess.write(0x00013002, struct.pack(">H", 50))  # 100, 50, 300, 400 -> non-monotonic!
    assert tp.frames_sent == before
    assert mgr.cell_state(0x00013002) == sdk.LiveSyncState.FAILED
    assert mgr.ram_diverged is True
    assert "non-monotonic" in mgr.last_error

    # 5. Strict fail-closed: zero-divisor direct scalar (scalar_id 0 written to 0).
    sess, tp, mgr = _new_armed_mgr()
    before = tp.frames_sent
    sess.write(0x00009170, struct.pack(">H", 0))
    assert tp.frames_sent == before
    assert mgr.cell_state(0x00009170) == sdk.LiveSyncState.FAILED
    assert mgr.ram_diverged is True
    assert "zero value" in mgr.last_error

    # 6. Strict fail-closed: non-active map_slot MSCF limiter (active=0, edited=1).
    sess, tp, mgr = _new_armed_mgr()
    before = tp.frames_sent
    sess.write(0x0013B4F4, struct.pack(">H", 0x1E00))
    assert tp.frames_sent == before
    assert mgr.cell_state(0x0013B4F4) == sdk.LiveSyncState.FAILED
    assert mgr.ram_diverged is True
    assert "active ECU map slot" in mgr.last_error
