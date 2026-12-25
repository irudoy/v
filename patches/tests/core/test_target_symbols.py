"""Contract tests for per-target SH-2E .equ symbol headers and symbolic .s templates."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from patches import rom_address_profiles, runtime_targets, target_symbols
from patches.map_switching import map_switching_assembly

ROOT = Path(__file__).resolve().parents[3]

VERIFIER_SPEC = importlib.util.spec_from_file_location(
    "verify_map_switching_sym", ROOT / "tools/sh_elf_run/verify_map_switching.py"
)
assert VERIFIER_SPEC is not None and VERIFIER_SPEC.loader is not None
VERIFIER = importlib.util.module_from_spec(VERIFIER_SPEC)
sys.modules["verify_map_switching_sym"] = VERIFIER
VERIFIER_SPEC.loader.exec_module(VERIFIER)

SHARED_TEMPLATES = (
    "map-switching-adapter-helper.s",
    "map-switching-adapters.s",
    "map-switching-vq37-adapters.s",
    "map-switching-full-dfco-adapter.s",
    "map-switching-idle-ignition-adapter.s",
    "map-switching-secondary-cvtc-adapter.s",
    "map-switching-ignition-state-adapter.s",
    "map-switching-limiter-commit.s",
    "map-switching-vq37-limiter-commit.s",
    "map-switching-feedback-wrapper.s",
    "map-switching-jk08a-selector-host.s",
    "map-switching-jk08a-feedback-engine.s",
    "map-switching-jk08a-startup-wrapper.s",
    "map-switching-cruise-free.s",
    "map-switching-cruise-free-feedback.s",
    "map-switching-cruise-free-menu.s",
    "map-switching-eeprom.s",
    "can-telemetry-wrappers.s",
    "can-telemetry-capture.s",
    "can-telemetry-completion.s",
    "can-telemetry-control.s",
)


def test_target_symbols_loads_without_kb_or_site_packages():
    probe = (
        "import sys\n"
        "class NoKnowledgeImports:\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname == 'kb' or fullname.startswith('kb.'):\n"
        "            raise AssertionError('target_symbols imports ' + fullname)\n"
        "sys.meta_path.insert(0, NoKnowledgeImports())\n"
        "sys.path[:0] = sys.argv[1:]\n"
        "from patches import target_symbols\n"
        "for rom in target_symbols.SUPPORTED_ROMS:\n"
        "    hdr = target_symbols.render_equ_header(rom)\n"
        "    assert '.equ MS_SELECTOR_STATE,' in hdr\n"
    )
    res = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            probe,
            str(ROOT),
            str(ROOT / "tools/romcore/src"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("rom", target_symbols.SUPPORTED_ROMS)
def test_render_equ_header_cli_and_determinism(rom, tmp_path):
    out = tmp_path / f"{rom.lower()}.inc"
    rc = target_symbols.main(["--rom", rom, "--output", str(out)])
    assert rc == 0
    text = out.read_text(encoding="utf-8")
    assert text == target_symbols.render_equ_header(rom)
    assert f"for target {rom}." in text
    assert ".equ MS_SELECTOR_STATE," in text
    assert ".equ EE_VBAT_MIN_IMM," in text


def test_expand_includes_and_preprocess_handle_equ_and_conditionals():
    source = (
        ".equ BASE, 0x000D2300\n"
        ".equ MASK, 0x20\n"
        ".equ NEG_IMM, -0x76\n"
        ".equ POS_OFF, 0x04\n"
        ".equ USE_WORD, 1\n"
        ".org BASE + 0x20\n"
        "entry:\n"
        ".if USE_WORD\n"
        "mov.w @r1,r0\n"
        ".else\n"
        "mov.b @r1,r0\n"
        ".endif\n"
        "tst MASK,r0\n"
        "tst R0,R0\n"
        "add -POS_OFF,r1\n"
        "mov #NEG_IMM,r3\n"
        ".long BASE + 0x40\n"
    )
    parsed = map_switching_assembly.parse_source_text(source, "symbolic.s", 0x000D2300, 0x000D2340)
    assert parsed.labels == {"entry": 0x000D2320}
    assert [(s.kind, s.text) for s in parsed.statements] == [
        ("instruction", "mov.w @r1,r0"),
        ("instruction", "tst 0x20,r0"),
        ("instruction", "tst R0,R0"),
        ("instruction", "add -0x4,r1"),
        ("instruction", "mov #-0x76,r3"),
        ("long", "0x000D2340"),
    ]
    gnu = VERIFIER.preprocess_gnu_source(source)
    assert ".equ BASE, 0x000D2300" in gnu
    assert ".if USE_WORD" in gnu
    assert "tst #MASK,r0" in gnu
    assert "tst R0,R0" in gnu
    assert "tst #R0,R0" not in gnu
    assert "add #-POS_OFF,r1" in gnu
    assert "mov #NEG_IMM,r3" in gnu
    assert ".org BASE + 0x20" in gnu


def test_expand_includes_rejects_duplicate_else():
    bad = ".equ F, 1\n.if F\nnop\n.else\nnop\n.else\nnop\n.endif\n"
    with pytest.raises(ValueError, match="duplicate .else"):
        map_switching_assembly.expand_includes(bad, "dup.s")


def test_every_emitted_symbol_is_used_by_a_shared_template():
    used_tokens: set[str] = set()
    for name in SHARED_TEMPLATES:
        text = runtime_targets.resolve_patch_source(name).read_text(encoding="utf-8")
        for line in text.splitlines():
            code = line.split("//", 1)[0].split(";", 1)[0]
            used_tokens.update(re.findall(r"\b[A-Z][A-Z0-9_]*\b", code))
    emitted: set[str] = set()
    for rom in target_symbols.SUPPORTED_ROMS:
        emitted.update(target_symbols.symbols_for_rom(rom))
    unused = sorted(emitted - used_tokens)
    assert unused == [], f"unused symbols emitted by target_symbols.py: {unused}"


def test_relocated_can_telemetry_profile_symbols_and_tail_chain_parsing():
    base_profile = rom_address_profiles.profile_for_rom("JK00C")
    delta = base_profile.rom_delta
    fake_can_hooks = tuple(
        rom_address_profiles.HookBinding(
            key=key,
            address=0x00010000 + idx * 4,
            stock=0x00020000 + idx * 4,
            base=0x00030000 + idx * 4,
            replacement=0x00040000 + idx * 4,
        )
        for idx, key in enumerate(sorted(rom_address_profiles.CAN_HOOK_KEYS))
    )
    fake_can_symbols = tuple(
        (
            key,
            26
            if key == "mailbox_index"
            else 0x0400
            if key == "mailbox_mask"
            else 0xFFFF1000 + idx * 4,
        )
        for idx, key in enumerate(
            sorted(rom_address_profiles.CAN_SYMBOL_KEYS_BY_VARIANT["dual-cvtc"])
        )
    )
    synthetic = replace(
        base_profile,
        capabilities=replace(base_profile.capabilities, can_telemetry=True),
        can_hooks=fake_can_hooks,
        can_symbols=fake_can_symbols,
    )
    syms = target_symbols.symbols_for_profile(synthetic)
    assert syms["CAN_COMPLETION_TAIL_CHAIN"] == 1
    assert syms["CAN_KNOCK_COUNT"] == synthetic.can_symbol_by_key["knock_count"]
    assert syms["CAN_KNOCK_MASK"] == synthetic.can_symbol_by_key["knock_mask"]
    assert syms["CAN_MARGIN_SELECTOR"] == synthetic.can_symbol_by_key["knock_selector_config"]
    assert syms["CAN_MARGIN_CH_ALT"] == synthetic.can_symbol_by_key["knock_channel_alternate"]
    assert syms["CAN_MARGIN_CH_PRI"] == synthetic.can_symbol_by_key["knock_channel_primary"]
    assert syms["CAN_MARGIN_METRIC"] == synthetic.can_symbol_by_key["knock_metric_base"]
    assert syms["CAN_MARGIN_THRESHOLD"] == synthetic.can_symbol_by_key["knock_threshold_base"]
    assert syms["CAN_STOCK_SLE1_ISR"] == synthetic.can_hook_by_key["hcan1_sle1_vector"].base
    assert "CAN_STOCK_ACTIVITY_STATE" not in syms
    assert "CAN_STOCK_MB28_COMPLETE" not in syms

    # Verify completion template parses cleanly with CAN_COMPLETION_TAIL_CHAIN=1
    completion_src = runtime_targets.resolve_patch_source("can-telemetry-completion.s").read_text(
        encoding="utf-8"
    )
    parsed = map_switching_assembly.parse_source_text(
        completion_src,
        "can-telemetry-completion.s",
        0x000D4800 + delta,
        0x000D4C00 + delta,
        symbols=syms,
    )
    assert "telemetry_stock_sle1_isr" in parsed.labels
    assert "telemetry_isr_restore" not in parsed.labels


@pytest.mark.parametrize("filename", SHARED_TEMPLATES)
def test_shared_templates_are_symbolic_and_clarify_coordinate_ownership(filename):
    text = runtime_targets.resolve_patch_source(filename).read_text(encoding="utf-8")
    header = "\n".join(text.splitlines()[:6])
    assert "for exact JK08A" not in header, f"{filename}: misleading exact JK08A header"
    assert "target_symbols.py" in header, f"{filename}: missing target_symbols.py header note"
    assert not re.search(r"^\.org\s+0x[0-9A-Fa-f]+", text, re.MULTILINE), (
        f"{filename}: contains hardcoded numeric .org directive"
    )
