"""Unit tests for the static AST architecture boundary and cycle gate."""

from __future__ import annotations

from typing import TYPE_CHECKING

from tools import check_architecture

if TYPE_CHECKING:
    from pathlib import Path


def _write(root: Path, rel: str, content: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def test_clean_layered_tree_passes(tmp_path: Path) -> None:
    _write(tmp_path, "tools/romcore/src/romcore/rom.py", "X = 1\n")
    _write(tmp_path, "tools/protocols/crc16.py", "def crc16(b): return 0\n")
    _write(tmp_path, "tools/protocols/live_tuning_protocol.py", "from .crc16 import crc16\n")
    _write(tmp_path, "tools/hitachi_flasher/crypto.py", "KEY = 1\n")
    _write(tmp_path, "tools/hitachi_flasher/protocol.py", "from .crypto import KEY\n")
    _write(tmp_path, "tools/kb/src/kb/family.py", "from romcore import rom\n")
    _write(
        tmp_path,
        "tools/diagnostics/coverage.py",
        "from tools.protocols import crc16\nfrom kb import family\n",
    )
    _write(
        tmp_path,
        "patches/build.py",
        "from romcore import rom\nfrom tools.protocols import crc16\n",
    )
    _write(tmp_path, "tools/logs/tool.py", "from tools.protocols import crc16\n")
    _write(
        tmp_path,
        "tools/mapkit/model.py",
        "from romcore import rom\nfrom patches import build\n",
    )
    _write(
        tmp_path,
        "tools/nulz_vq_plugin/plugin.py",
        "from tools.protocols import live_tuning_protocol\n",
    )
    assert check_architecture.check_repository(tmp_path) == []


def test_detects_upward_layer_violation_and_cycle(tmp_path: Path) -> None:
    _write(tmp_path, "patches/a.py", "from tools.logs import b\n")
    _write(tmp_path, "tools/logs/b.py", "from patches import a\n")
    violations = check_architecture.check_repository(tmp_path)
    kinds = {v.kind for v in violations}
    assert "layer-violation" in kinds
    assert "cycle" in kinds


def test_detects_kb_tools_import(tmp_path: Path) -> None:
    _write(tmp_path, "tools/kb/src/kb/family.py", "def f():\n    from tools import rom_homology\n")
    violations = check_architecture.check_repository(tmp_path)
    assert any(v.kind == "kb-tools-ban" for v in violations)


def test_detects_diagnostics_to_patches_and_romcore_upward_imports(tmp_path: Path) -> None:
    _write(tmp_path, "tools/diagnostics/sig.py", "from patches.can_telemetry import profile\n")
    _write(tmp_path, "tools/romcore/src/romcore/bad.py", "from kb import repo\n")
    violations = check_architecture.check_repository(tmp_path)
    paths = {v.path for v in violations if v.kind == "layer-violation"}
    assert paths == {
        "tools/diagnostics/sig.py",
        "tools/romcore/src/romcore/bad.py",
    }


def test_detects_non_relative_bundled_import_and_plugin_patches_path_leak(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "tools/hitachi_flasher/protocol.py",
        "from tools.hitachi_flasher.crypto import KEY\n",
    )
    _write(
        tmp_path,
        "tools/protocols/live_tuning_protocol.py",
        "from tools.protocols.crc16 import crc16\n",
    )
    _write(
        tmp_path,
        "tools/nulz_vq_plugin/data_pack.py",
        'SCHEMA = "patches/can_telemetry/can-telemetry-schema.json"\n',
    )
    violations = check_architecture.check_repository(tmp_path)
    kinds = {v.kind for v in violations}
    assert "bundle-self-contained" in kinds
    assert "plugin-path-leak" in kinds


def test_detects_relative_escapes_and_unclassified_tools_in_layer0(tmp_path: Path) -> None:
    _write(tmp_path, "tools/protocols/crc16.py", "from ..logs import mlg_bindings\n")
    _write(tmp_path, "tools/hitachi_flasher/__init__.py", "from ..protocols import crc16\n")
    _write(
        tmp_path,
        "tools/romcore/src/romcore/bad.py",
        "from tools import rom_sources\nfrom tools.romviz import model\n",
    )
    violations = check_architecture.check_repository(tmp_path)
    by_path = {(v.path, v.kind) for v in violations}
    assert ("tools/protocols/crc16.py", "layer-violation") in by_path
    assert ("tools/protocols/crc16.py", "bundle-self-contained") in by_path
    assert ("tools/hitachi_flasher/__init__.py", "layer-violation") in by_path
    assert ("tools/hitachi_flasher/__init__.py", "bundle-self-contained") in by_path
    assert ("tools/romcore/src/romcore/bad.py", "layer-violation") in by_path


def test_detects_retired_apply_cli_core_boundary_and_private_facade_imports(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "patches/map_switching/map_switching_layout.py", "X = 1\n")
    _write(tmp_path, "patches/map_switching/apply_map_switching.py", "X = 1\n")
    _write(tmp_path, "patches/can_telemetry/can_telemetry_layout.py", "Y = 1\n")
    _write(tmp_path, "patches/can_telemetry/can_telemetry_compose.py", "Z = 1\n")
    _write(
        tmp_path,
        "patches/core/bad_core.py",
        "from patches import target_symbols\nfrom patches import map_switching\n",
    )
    _write(
        tmp_path,
        "patches/launch_control/launch_control_layout.py",
        "from patches.map_switching import map_switching_layout\n",
    )
    _write(
        tmp_path,
        "patches/rotational_idle/rotational_idle_compose.py",
        "from patches.can_telemetry import can_telemetry_compose\n",
    )
    _write(
        tmp_path,
        "tools/sh_elf_run/verify_bad.py",
        "from patches.can_telemetry import can_telemetry_layout\n",
    )
    _write(
        tmp_path,
        "tools/mapkit/bad_consumer.py",
        "from patches.map_switching.map_switching_layout import X\n",
    )
    _write(
        tmp_path,
        "tools/romviz/good_consumer.py",
        "from patches import map_switching\nfrom patches.core import assembly\n",
    )
    violations = check_architecture.check_repository(tmp_path)
    by_path = {(v.path, v.kind) for v in violations}
    assert ("patches/map_switching/apply_map_switching.py", "patches-apply-cli-retired") in by_path
    assert ("patches/core/bad_core.py", "patches-core-isolation") in by_path
    assert ("patches/launch_control/launch_control_layout.py", "patches-core-boundary") in by_path
    assert (
        "patches/rotational_idle/rotational_idle_compose.py",
        "patches-core-boundary",
    ) in by_path
    assert ("tools/sh_elf_run/verify_bad.py", "patches-public-facade") in by_path
    assert ("tools/mapkit/bad_consumer.py", "patches-public-facade") in by_path
    assert all(v.path != "tools/romviz/good_consumer.py" for v in violations)


def test_detects_romviz_internal_kb_imports_and_memgraph_diagnostics_cycles(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "tools/romviz/good.py", "from kb import api as kb_api\n")
    _write(tmp_path, "tools/romviz/bad_from.py", "from kb import repo, graph\n")
    _write(tmp_path, "tools/romviz/bad_mod.py", "from kb.model import SymbolKey\n")
    _write(
        tmp_path,
        "tools/romviz/bad_dyn.py",
        'import importlib\nimportlib.import_module("kb.compile")\n',
    )
    _write(tmp_path, "tools/romviz/bad_memgraph.py", "from tools.memgraph import load_vendor\n")
    _write(
        tmp_path,
        "tools/memgraph/ingest_diagnostics.py",
        "from kb import diagnostics_graph\n",
    )
    _write(
        tmp_path,
        "tools/memgraph/bad_private.py",
        'import importlib\nimportlib.import_module("kb._graph_external")\n',
    )
    _write(
        tmp_path,
        "tools/diagnostics/bad_cycle.py",
        "from tools.memgraph import ingest_diagnostics\n",
    )
    _write(
        tmp_path,
        "tools/diagnostics/bad_private_kb.py",
        "from kb import _graph_external\n",
    )
    _write(
        tmp_path,
        "tools/kb/src/kb/bad_dynamic.py",
        'import importlib, sys\nsys.path.append(".")\n'
        'importlib.import_module("tools.memgraph.load_vendor")\n',
    )
    violations = check_architecture.check_repository(tmp_path)
    by_path = {(v.path, v.kind) for v in violations}
    assert all(v.path != "tools/romviz/good.py" for v in violations)
    assert all(v.path != "tools/memgraph/ingest_diagnostics.py" for v in violations)
    assert ("tools/romviz/bad_from.py", "romviz-kb-api-only") in by_path
    assert ("tools/romviz/bad_mod.py", "romviz-kb-api-only") in by_path
    assert ("tools/romviz/bad_dyn.py", "romviz-kb-api-only") in by_path
    assert ("tools/romviz/bad_memgraph.py", "layer-violation") in by_path
    assert ("tools/memgraph/bad_private.py", "kb-private-import") in by_path
    assert ("tools/diagnostics/bad_cycle.py", "layer-violation") in by_path
    assert ("tools/diagnostics/bad_private_kb.py", "kb-private-import") in by_path
    assert ("tools/kb/src/kb/bad_dynamic.py", "kb-tools-ban") in by_path
    assert ("tools/kb/src/kb/bad_dynamic.py", "sys-path-mutation") in by_path
    assert any(v.kind == "cycle" for v in violations)
