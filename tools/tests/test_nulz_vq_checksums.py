"""Regression tests for HitachiSh705xChecksumProvider across all active stock ROMs."""

from __future__ import annotations

import types
from typing import Any

import pytest
from romcore import rom as romkit
from romcore import rom_checksums

from tools.nulz_vq_plugin.checksums import HitachiSh705xChecksumProvider
from tools.nulz_vq_plugin.flashers import HitachiCanFlashProvider


def _definition_for(rom_name: str, *, for_build: bool = False) -> Any:
    layout = rom_checksums.layout_for_rom(rom_name, for_build=for_build)
    return types.SimpleNamespace(
        rom_id=types.SimpleNamespace(xmlid=rom_name),
        checksum_layout=layout,
    )


@pytest.mark.slow
def test_provider_verifies_all_187_active_stock_roms_with_retained_vector_sum16() -> None:
    provider = HitachiSh705xChecksumProvider()
    _, by_rom = rom_checksums.load_registry()
    assert len(by_rom) >= 187

    for rom_name in sorted(by_rom):
        stock = romkit.load(rom_name).data
        report = provider.verify(stock, _definition_for(rom_name, for_build=False))
        assert report.valid, f"{rom_name} failed: {report.mismatches}"
        by_key = {d.key: d for d in report.domains}
        if "boot_sum16" in by_key:
            assert by_key["boot_sum16"].retained is False
            assert by_key["boot_sum16"].stored == by_key["boot_sum16"].calculated
        if "vector_sum16" in by_key:
            assert by_key["vector_sum16"].retained is True


def test_provider_rejects_boot_sum16_corruption_even_without_stock_prefix() -> None:
    provider = HitachiSh705xChecksumProvider()
    stock = bytearray(romkit.load("1EK7A").data)
    defn = _definition_for("1EK7A", for_build=False)
    assert provider.verify(stock, defn).valid is True

    stock[0x1000] ^= 0xFF
    report = provider.verify(stock, defn)
    assert report.valid is False
    assert [d.key for d in report.mismatches] == ["boot_sum16"]


def test_provider_recalculate_updates_runtime_b_and_preserves_low_rom_prefix() -> None:
    provider = HitachiSh705xChecksumProvider()
    stock = romkit.load("1EK7A").data
    defn = _definition_for("1EK7A", for_build=False)

    edited = bytearray(stock)
    edited[0x9000] ^= 0x11
    edited[0x20500] ^= 0x22
    assert provider.verify(edited, defn).valid is False

    recalculated = provider.recalculate(edited, defn)
    assert recalculated[:0x8200] == stock[:0x8200]
    assert recalculated[0x9000] == edited[0x9000]
    assert recalculated[0x20500] == edited[0x20500]
    assert recalculated[0x20404:0x2040C] != stock[0x20404:0x2040C]
    report = provider.verify(recalculated, defn)
    assert report.valid is True


def test_flash_provider_omits_unsafe_raw_recalculate_and_keeps_dual_sum16_verify() -> None:
    provider = HitachiCanFlashProvider()
    assert not hasattr(provider, "recalculate_image_checksums")
    report = provider.verify_image_checksums(romkit.load("1EK7A").data)
    assert report is not None
    assert report.layout_key == "hitachi_dual_sum16"
    assert report.valid is True
