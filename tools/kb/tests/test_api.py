"""Unit and graph regression tests for `kb.api` calibration facts and diagnostic bindings."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from kb.model import SymbolKey
from romcore import rom as romkit

from kb import _match_search, match
from kb import api as kb_api

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path


class _SiblingSession:
    def __init__(self, canonical: str, layout: str) -> None:
        self.canonical = canonical
        self.layout = layout
        self.diag_params: list[dict[str, object]] = []

    def run(
        self,
        query: str,
        parameters: Mapping[str, Any] | None = None,
        **kwargs: object,
    ) -> Iterable[Mapping[str, Any]]:
        _ = parameters
        if "AS fallback_rom" in query:
            return [{"layout": self.layout, "own_maps": 0, "fallback_rom": self.canonical}]
        if "MATCH (m:Kb:CensusMap {rom: $rom}) RETURN" in query:
            return [
                {
                    "a": "00001000",
                    "m": {
                        "key": f"{self.canonical}:00001000",
                        "rom": self.canonical,
                        "layout": self.layout,
                        "addr": "00001000",
                        "address": 0x1000,
                        "dims": 1,
                        "width": 4,
                        "height": None,
                        "storagetype": "uint8",
                        "vmin": 1,
                        "vmax": 4,
                        "values_hash": "stale-canonical-hash",
                    },
                }
            ]
        if "MATCH (x:Kb:CensusAxis {rom: $rom}) RETURN" in query:
            return [
                {
                    "a": "00001100",
                    "x": {
                        "key": f"{self.canonical}:00001100",
                        "rom": self.canonical,
                        "layout": self.layout,
                        "addr": "00001100",
                        "address": 0x1100,
                        "len": 4,
                        "storagetype": "uint8",
                        "values": [1, 2, 3, 4],
                        "monotonic": False,
                    },
                }
            ]
        if "DiagnosticBinding" in query:
            self.diag_params.append(dict(kwargs))
            return []
        return []


def test_calibration_facts_recharacterizes_exact_code_sibling_from_own_rom_bytes(
    tmp_path: Path,
) -> None:
    sibling_bytes = bytearray(0x2000)
    sibling_bytes[0x1000:0x1004] = bytes([50, 60, 70, 80])
    sibling_bytes[0x1100:0x1104] = bytes([10, 20, 30, 40])
    img_dir = tmp_path / "rom-images" / "SYN"
    img_dir.mkdir(parents=True)
    (img_dir / "SYN1B.bin").write_bytes(bytes(sibling_bytes))
    digest = hashlib.sha256(bytes(sibling_bytes)).hexdigest()
    (tmp_path / "rom-images" / "roms.csv").write_text(
        f"path,rom,stage,sha256,note\nSYN/SYN1B.bin,SYN1B,active,{digest},\n",
        encoding="utf-8",
    )

    session = _SiblingSession(canonical="SYN1A", layout="syn")
    maps, axes = kb_api.calibration_facts("SYN1B", session=session, root=tmp_path)

    m = maps["00001000"]
    assert m["rom"] == "SYN1B"
    assert m["key"] == "SYN1B:00001000"
    assert m["vmin"] == 50
    assert m["vmax"] == 80
    assert m["values_hash"] == romkit.measure([50, 60, 70, 80])["values_hash"]

    x = axes["00001100"]
    assert x["rom"] == "SYN1B"
    assert x["key"] == "SYN1B:00001100"
    assert x["values"] == [10, 20, 30, 40]
    assert x["monotonic"] is True

    assert len(session.diag_params) == 4
    assert all(params == {"rom": "SYN1B", "census_rom": "SYN1A"} for params in session.diag_params)


def test_diagnostic_bindings_respects_meaning_home_layout() -> None:
    assert len(kb_api.diagnostic_bindings("7mfk")) == 205
    for foreign in ("1nd", "jk78c", "1me3b"):
        assert kb_api.diagnostic_bindings(foreign) == [], foreign


def test_layout_symbols_filters_links_by_layouts_and_present_endpoints() -> None:
    fns = kb_api.layout_symbols("7mfk", "fn")
    assert fns
    for entry in fns.values():
        for link in entry["links"]:
            assert link["other_addr"] is not None, (entry["meaning"], link)
    scheduler = next(
        entry for entry in fns.values() if entry["meaning"] == "apc_reset_compare_scheduler/fn"
    )
    assert not any(
        link["direction"] == "out" and link["other"] == "apc_reset_command_builder/fn"
        for link in scheduler["links"]
    ), scheduler["links"]
    assert any(
        link["direction"] == "in"
        and link["other"] == "apc_reset_command_builder/fn"
        and "consumer" in link["roles"]
        for link in scheduler["links"]
    ), scheduler["links"]

    jk78c_fns = kb_api.layout_symbols("jk78c", "fn")
    jk78c_scheduler = next(
        entry
        for entry in jk78c_fns.values()
        if entry["meaning"] == "apc_reset_compare_scheduler/fn"
    )
    assert any(
        link["direction"] == "out"
        and link["other"] == "apc_reset_command_builder/fn"
        and "apc-plus-reset-offset" in link["roles"]
        for link in jk78c_scheduler["links"]
    ), jk78c_scheduler["links"]
    assert not any(
        link["direction"] == "in" and link["other"] == "apc_reset_command_builder/fn"
        for link in jk78c_scheduler["links"]
    ), jk78c_scheduler["links"]


def test_match_writers_groups_by_layout_pair_and_preserves_meaning_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _sym(layout: str, addr: int) -> Any:
        return SimpleNamespace(layout=layout, address=addr, key=SymbolKey(layout, "ram", addr))

    m1 = SimpleNamespace(
        kind="ram",
        home_symbol=_sym("7mfk", 0xFFFF1000),
        symbols={
            "7mfk": _sym("7mfk", 0xFFFF1000),
            "1me3b": _sym("1me3b", 0xFFFF2000),
            "jk78c": _sym("jk78c", 0xFFFF3000),
        },
    )
    m2 = SimpleNamespace(
        kind="ram",
        home_symbol=_sym("7mfk", 0xFFFF1004),
        symbols={
            "7mfk": _sym("7mfk", 0xFFFF1004),
            "1me3b": _sym("1me3b", 0xFFFF2004),
            "jk78c": _sym("jk78c", 0xFFFF3004),
        },
    )
    fake_model = SimpleNamespace(
        meanings=[m1, m2],
        layouts={
            "7mfk": SimpleNamespace(l0=True),
            "1me3b": SimpleNamespace(l0=True),
            "jk78c": SimpleNamespace(l0=True),
        },
    )
    call_pairs: list[tuple[str, str]] = []

    def fake_pair(_model: Any, meaning: Any, symbol: Any, source: Any, target: Any) -> list[Any]:
        if source is meaning.home_symbol:
            call_pairs.append((source.layout, target.layout))
            return [f"{meaning.home_symbol.address:x}->{symbol.layout}"]
        return []

    monkeypatch.setattr(_match_search, "_pair_contradictions", fake_pair)
    result = match.writers(cast("Any", fake_model))
    # All (7mfk, 1me3b) pairs execute contiguously before (7mfk, jk78c).
    assert call_pairs == [
        ("7mfk", "1me3b"),
        ("7mfk", "1me3b"),
        ("7mfk", "jk78c"),
        ("7mfk", "jk78c"),
    ]
    # Returned order matches original meaning-outer, layout-inner ordering.
    assert result == [
        "ffff1000->1me3b",
        "ffff1000->jk78c",
        "ffff1004->1me3b",
        "ffff1004->jk78c",
    ]


@pytest.mark.graph
def test_sibling_1nd3b_calibration_facts_match_own_stock_rom_bytes() -> None:
    maps, axes = kb_api.calibration_facts("1ND3B")
    img = romkit.load("1ND3B")
    assert maps
    assert axes
    assert all(m["rom"] == "1ND3B" for m in maps.values())
    assert all(x["rom"] == "1ND3B" for x in axes.values())
    checked_maps = 0
    for addr, m in maps.items():
        storage = m.get("storagetype")
        width = m.get("width")
        if not isinstance(storage, str) or not isinstance(width, int):
            continue
        height = m.get("height")
        height_arg = height if isinstance(height, int) else None
        expected = romkit.measure(
            [v for r in img.table(addr, width, height_arg, storage) for v in r]
        )
        assert m["values_hash"] == expected["values_hash"], addr
        checked_maps += 1
    assert checked_maps > 700
    checked_axes = 0
    for addr, x in axes.items():
        storage = x.get("storagetype")
        length = x.get("len")
        if not isinstance(storage, str) or not isinstance(length, int):
            continue
        assert x["values"] == img.values(addr, length, storage), addr
        checked_axes += 1
    assert checked_axes > 400


@pytest.mark.graph
def test_jk08a_map_diagnostic_context_preserves_incoming_lookup_and_axis_roles() -> None:
    maps, _ = kb_api.calibration_facts("JK08A")
    expected = (
        ("00009284", "CID=1208H_B/FUEL SCHDL", "map_evidence", ["writes"]),
        ("0000b33a", "CID=1166H_T_VTC_ANGL_EX", "map_evidence", ["writes"]),
        ("0000b33a", "ENG SPEED", "axis_evidence", ["indexed_by"]),
        ("000147da", "Ign Adv", "map_evidence", ["writes"]),
    )
    for addr, name, relation, roles in expected:
        bindings = maps[addr]["diagnostic_bindings"]
        matched = [
            b
            for b in bindings
            if b.get("diagnostic_name") == name
            and b.get("relation") == relation
            and b.get("relation_roles") == roles
        ]
        assert matched, (addr, name, bindings)
        assert max(int(b["priority"]) for b in matched) >= 90, (addr, matched)
