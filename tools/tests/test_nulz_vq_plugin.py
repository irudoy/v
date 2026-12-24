"""Unit tests for VqPlatformPlugin registration, UI hooks, and developer env overrides."""

from __future__ import annotations

import ast
import importlib
import json
import sys
import tomllib
import types
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tools.nulz_vq_plugin import data_pack
from tools.tests.test_nulz_vq_dtc import _install_nulz_diag_stubs, _StubModule
from tools.tests.test_nulz_vq_telemetry_v1 import _install_presets_and_events_stubs

if TYPE_CHECKING:
    import pytest

ROOT = Path(__file__).resolve().parents[2]
PLUGIN_DIR = ROOT / "tools" / "nulz_vq_plugin"

_PLUGIN_SUBMODULES: tuple[str, ...] = (
    "tools.nulz_vq_plugin.checksums",
    "tools.nulz_vq_plugin.demo",
    "tools.nulz_vq_plugin.diagnostics",
    "tools.nulz_vq_plugin.events",
    "tools.nulz_vq_plugin.flashers",
    "tools.nulz_vq_plugin.flashers_hitachi_support",
    "tools.nulz_vq_plugin.flashers_tcm",
    "tools.nulz_vq_plugin.live_tuning",
    "tools.nulz_vq_plugin.live_tuning_lifecycle",
    "tools.nulz_vq_plugin.live_tuning_pool",
    "tools.nulz_vq_plugin.live_tuning_transport",
    "tools.nulz_vq_plugin.live_tuning_tx",
    "tools.nulz_vq_plugin.live_tuning_types",
    "tools.nulz_vq_plugin.mcp_ext",
    "tools.nulz_vq_plugin.plugin",
    "tools.nulz_vq_plugin.presets",
    "tools.nulz_vq_plugin.protocols",
    "tools.nulz_vq_plugin.watch",
)


def _install_full_nulz_stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_nulz_diag_stubs(monkeypatch)
    _install_presets_and_events_stubs(monkeypatch)

    sdk_mod = sys.modules["nulz.sdk"]

    @dataclass(frozen=True)
    class PluginManifest:
        plugin_id: str
        name: str
        version: str
        api_version: str = "1.0"
        description: str = ""
        author: str = ""
        capabilities: tuple[str, ...] = ()
        builtin: bool = False
        source: str = "external"
        default_enabled: bool = True
        requires_restart_on_toggle: bool = False
        homepage: str = ""
        tags: tuple[str, ...] = ()

    @dataclass(frozen=True)
    class FrameRecord:
        arbitration_id: int
        data: bytes
        timestamp: float | None = None
        received_monotonic: float | None = None
        is_extended_id: bool = False
        is_remote_frame: bool = False
        is_error_frame: bool = False
        dlc: int | None = None

    @dataclass(frozen=True)
    class DemoScenarioSpec:
        scenario_id: str
        label: str
        description: str = ""
        duration_seconds: float | None = None

    @dataclass(frozen=True)
    class ChecksumResult:
        ok: bool = True
        message: str = ""

    class _BaseProvider:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            del args, kwargs

    for name, obj in (
        ("PLUGIN_API_VERSION", "1.0"),
        ("PluginManifest", PluginManifest),
        ("PluginContext", object),
        ("UiPluginContext", object),
        ("FrameRecord", FrameRecord),
        ("DemoScenarioSpec", DemoScenarioSpec),
        ("ChecksumDomainStatus", _BaseProvider),
        ("ChecksumError", RuntimeError),
        ("ChecksumProvider", _BaseProvider),
        ("ChecksumReport", _BaseProvider),
        ("ChecksumResult", ChecksumResult),
        ("ChecksumUpdateResult", ChecksumResult),
        ("FlashCapabilities", _BaseProvider),
        ("FlashEcuIdentity", _BaseProvider),
        ("FlashError", RuntimeError),
        ("FlashOptions", _BaseProvider),
        ("FlashProgress", _BaseProvider),
        ("FlashProvider", _BaseProvider),
        ("FlashReadResult", _BaseProvider),
        ("FlashResult", _BaseProvider),
        ("FlashTargetSpec", _BaseProvider),
        ("FlashWriteResult", _BaseProvider),
        ("LiveAllocationItem", _BaseProvider),
        ("LiveResourceUsage", _BaseProvider),
        ("LiveSyncState", _BaseProvider),
        ("LiveTuningError", RuntimeError),
        ("LiveTuningProvider", _BaseProvider),
        ("LiveTuningRomMeta", _BaseProvider),
        ("LiveTuningStateListener", _BaseProvider),
        ("LiveTuningStatus", _BaseProvider),
        ("LiveTuningTableMeta", _BaseProvider),
        ("LiveTuningTransportProvider", _BaseProvider),
        ("McpExtensionProvider", _BaseProvider),
        ("TransportConfig", _BaseProvider),
        ("TransportError", RuntimeError),
    ):
        setattr(sdk_mod, name, obj)

    isotp_mod: Any = sys.modules["nulz.transport.isotp"]
    isotp_mod.IsoTpError = RuntimeError

    mcp_pkg = _StubModule("nulz.mcp")
    mcp_errors = _StubModule("nulz.mcp.errors")
    mcp_protocol = _StubModule("nulz.mcp.protocol")

    class McpToolError(RuntimeError):
        pass

    class ValidationError(ValueError):
        pass

    @dataclass(frozen=True)
    class ToolSpec:
        name: str
        description: str
        input_schema: dict[str, Any]
        handler: Any
        read_only: bool = True

    class ToolRegistry:
        def __init__(self) -> None:
            self.tools: list[ToolSpec] = []

        def register(self, spec: ToolSpec) -> None:
            self.tools.append(spec)

    class McpProtocolHandler:
        def __init__(self, registry: ToolRegistry, *, server_name: str, instructions: str) -> None:
            self.registry = registry
            self.server_name = server_name
            self.instructions = instructions

    mcp_errors.McpToolError = McpToolError
    mcp_errors.ValidationError = ValidationError
    mcp_protocol.ToolSpec = ToolSpec
    mcp_protocol.ToolRegistry = ToolRegistry
    mcp_protocol.McpProtocolHandler = McpProtocolHandler
    monkeypatch.setitem(sys.modules, "nulz.mcp", mcp_pkg)
    monkeypatch.setitem(sys.modules, "nulz.mcp.errors", mcp_errors)
    monkeypatch.setitem(sys.modules, "nulz.mcp.protocol", mcp_protocol)

    for mod_name in _PLUGIN_SUBMODULES:
        monkeypatch.delitem(sys.modules, mod_name, raising=False)


@dataclass
class _RecordingContext:
    plugin_settings: dict[str, Any] = field(default_factory=dict)
    protocols: list[Any] = field(default_factory=list)
    can_decoders: list[Any] = field(default_factory=list)
    demo_sources: list[Any] = field(default_factory=list)
    dynamic_watches: list[Any] = field(default_factory=list)
    rom_definition_sources: list[Path] = field(default_factory=list)
    checksums: list[Any] = field(default_factory=list)
    flashers: list[Any] = field(default_factory=list)
    live_tuning: list[Any] = field(default_factory=list)
    presets: list[Any] = field(default_factory=list)
    dyno_presets: dict[str, Any] = field(default_factory=dict)
    event_rules: list[Any] = field(default_factory=list)
    axis_bindings: list[Any] = field(default_factory=list)
    diagnostics: list[Any] = field(default_factory=list)
    mcp_extensions: list[Any] = field(default_factory=list)
    protocol_info_contributors: dict[str, Any] = field(default_factory=dict)
    settings_sections: list[Any] = field(default_factory=list)
    get_settings_calls: int = 0
    set_settings_calls: int = 0

    def get_plugin_settings(self) -> dict[str, Any]:
        self.get_settings_calls += 1
        return dict(self.plugin_settings)

    def set_plugin_settings(self, data: dict[str, Any]) -> None:
        self.set_settings_calls += 1
        self.plugin_settings = dict(data)

    def register_protocol(self, provider: Any) -> None:
        self.protocols.append(provider)

    def register_can_decoder(self, provider: Any) -> None:
        self.can_decoders.append(provider)

    def register_demo_source(self, provider: Any) -> None:
        self.demo_sources.append(provider)

    def register_dynamic_watch(self, provider: Any) -> None:
        self.dynamic_watches.append(provider)

    def register_rom_definition_source(self, path: Path | str) -> None:
        self.rom_definition_sources.append(Path(path))

    def register_checksum(self, provider: Any) -> None:
        self.checksums.append(provider)

    def register_flash(self, provider: Any) -> None:
        self.flashers.append(provider)

    def register_live_tuning(self, provider: Any) -> None:
        self.live_tuning.append(provider)

    def register_preset(self, provider: Any) -> None:
        self.presets.append(provider)

    def register_dyno_preset(self, preset_id: str, profile: Any) -> None:
        self.dyno_presets[preset_id] = profile

    def register_event_rule(self, provider: Any) -> None:
        self.event_rules.append(provider)

    def register_axis_binding(self, rule: Any) -> None:
        self.axis_bindings.append(rule)

    def register_diagnostics(self, provider: Any) -> None:
        self.diagnostics.append(provider)

    def register_mcp_extension(self, provider: Any) -> None:
        self.mcp_extensions.append(provider)

    def register_protocol_info_contributor(self, contributor_id: str, fn: Any) -> None:
        self.protocol_info_contributors[contributor_id] = fn

    def register_settings_section(self, spec: Any) -> None:
        self.settings_sections.append(spec)


def test_plugin_omits_settings_tab_ignores_legacy_settings_and_keeps_protocol_info(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_full_nulz_stubs(monkeypatch)
    monkeypatch.delenv(data_pack.VQ_DATA_PACK_ENV_VAR, raising=False)

    plugin_mod = importlib.import_module("tools.nulz_vq_plugin.plugin")
    plugin = plugin_mod.create_plugin()

    # Legacy persisted plugin_settings must be ignored so stale values never break 0x6F0.
    ctx = _RecordingContext(
        plugin_settings={
            "base_can_id": "0x6A0",
            "data_pack_path": "/nonexistent/legacy-override",
            "vq_repo_root": "/nonexistent/legacy-repo",
        }
    )
    plugin.register_core(ctx)
    plugin.register_ui(ctx)

    assert ctx.settings_sections == []
    assert ctx.get_settings_calls == 0
    assert ctx.set_settings_calls == 0
    assert plugin.can_decoder.base_can_id == 0x6F0
    assert plugin.watch_provider.base_can_id == 0x6F0
    assert plugin.demo_source._base_can_id() == 0x6F0
    assert ctx.rom_definition_sources == [(ROOT / "defs" / "rom-defs").resolve()]

    # Live Tuning transport uses the fixed 0x6F0 wire contract even when controller has another ID.
    dummy_ctrl: Any = types.SimpleNamespace(model=types.SimpleNamespace(can_id=0x6A0))
    lt_transport = plugin.live_tuning_provider.create_transport(dummy_ctrl)
    assert lt_transport.base_can_id == 0x6F0

    # Protocol & Schema Info stays read-only with contract IDs, ROM pack name, and bundled status.
    assert list(ctx.protocol_info_contributors) == ["nulz.vq.info"]
    rows, note = ctx.protocol_info_contributors["nulz.vq.info"]()
    rows_map = dict(rows)
    assert plugin_mod.VQ_PLUGIN_ID in rows_map["VQ Platform Plugin"]
    assert plugin_mod.VQ_PLUGIN_VERSION in rows_map["VQ Platform Plugin"]
    assert "v3 / 0x94E7" in rows_map["Telemetry v3 Schema"]
    assert "0x6F0..0x6F9" in rows_map["Telemetry CAN IDs"]
    assert "0x6FF" in rows_map["Telemetry CAN IDs"]
    assert "0x6FE" in rows_map["Telemetry CAN IDs"]
    assert data_pack.VQ_ROM_DEFS_NAME in rows_map["ROM Definition Pack"]
    assert "schema=yes" in rows_map["Bundled Assets"]
    assert "telemetry_def=yes" in rows_map["Bundled Assets"]
    assert "watch=yes" in rows_map["Bundled Assets"]
    assert "rom_defs=yes" in rows_map["Bundled Assets"]
    assert "0x6F0..0x6FF" in note

    # Every core capability registered by register_core() is declared in plugin.toml and plugin.py.
    registered_core_caps = {
        cap
        for cap, items in (
            ("protocol", ctx.protocols),
            ("can_decoder", ctx.can_decoders),
            ("demo_source", ctx.demo_sources),
            ("dynamic_watch", ctx.dynamic_watches),
            ("rom_definition_source", ctx.rom_definition_sources),
            ("checksum", ctx.checksums),
            ("flash", ctx.flashers),
            ("live_tuning", ctx.live_tuning),
            ("preset", ctx.presets or ctx.dyno_presets),
            ("event_rule", ctx.event_rules),
            ("axis_binding", ctx.axis_bindings),
            ("diagnostics", ctx.diagnostics),
            ("mcp_extension", ctx.mcp_extensions),
        )
        if items
    }
    assert set(plugin_mod.VQ_PLUGIN_CAPABILITIES) == registered_core_caps
    plugin_toml = tomllib.loads((PLUGIN_DIR / "plugin.toml").read_text(encoding="utf-8"))["plugin"]
    assert set(plugin_toml["capabilities"]) == registered_core_caps
    assert not hasattr(plugin, "rom_definition_metadata")

    # plugin.py stays toolkit-free and omits PySide6 and SettingsSectionSpec imports.
    tree = ast.parse((PLUGIN_DIR / "plugin.py").read_text(encoding="utf-8"))
    imported_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module is not None and node.module:
                imported_names.add(node.module)
            imported_names.update(alias.name for alias in node.names)
    assert "PySide6" not in imported_names
    assert "PySide6.QtWidgets" not in imported_names
    assert "SettingsSectionSpec" not in imported_names


def test_env_var_overrides_data_pack_and_repo_root(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_full_nulz_stubs(monkeypatch)
    plugin_mod = importlib.import_module("tools.nulz_vq_plugin.plugin")
    mcp_ext_mod = importlib.import_module("tools.nulz_vq_plugin.mcp_ext")

    # 1. NULZ_VQ_DATA_PACK overrides bundled/repo data pack and ROM definition metadata.
    custom_pack_dir = tmp_path / "custom-vq-pack"
    (custom_pack_dir / "rom-defs").mkdir(parents=True)
    (custom_pack_dir / "pack.toml").write_text(
        "[pack]\n"
        'id = "custom.vq"\n'
        'name = "Custom VQ Dev Pack"\n'
        'rom_defs_name = "Custom VQ ROM Definitions"\n'
        'version = "9.9.9"\n'
        'rom_defs = "rom-defs"\n',
        encoding="utf-8",
    )
    (custom_pack_dir / "rom-defs" / "custom.romdef.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "roms": [
                    {
                        "rom_id": {
                            "xmlid": "TEST1",
                            "internal_id_address": 0,
                            "internal_id_string": "TEST1",
                            "file_size": 64,
                        },
                        "tables": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(data_pack.VQ_DATA_PACK_ENV_VAR, str(custom_pack_dir))

    plugin = plugin_mod.create_plugin()
    ctx = _RecordingContext()
    plugin.register_core(ctx)
    plugin.register_ui(ctx)

    assert plugin.data_pack.pack_id == "custom.vq"
    assert plugin.data_pack.display_name == "Custom VQ Dev Pack"
    assert plugin.data_pack.rom_defs_display_name == "Custom VQ ROM Definitions"
    assert ctx.rom_definition_sources == [(custom_pack_dir / "rom-defs").resolve()]
    rows_map = dict(ctx.protocol_info_contributors["nulz.vq.info"]()[0])
    assert rows_map["ROM Definition Pack"] == "Custom VQ ROM Definitions (v9.9.9)"

    # 2. NULZ_VQ_REPO_ROOT overrides saved agent_settings.repo_root; unsetting falls back.
    configured_repo = tmp_path / "configured-vq-checkout"
    (configured_repo / "tools" / "kb").mkdir(parents=True)
    env_repo = tmp_path / "env-vq-checkout"
    (env_repo / "tools" / "kb").mkdir(parents=True)
    (env_repo / "tools" / "consult_kb.py").write_text("# stub\n", encoding="utf-8")
    monkeypatch.setenv(mcp_ext_mod.VQ_REPO_ROOT_ENV_VAR, str(env_repo))

    assert (
        mcp_ext_mod.detect_vq_repo_root(str(configured_repo), search_ancestors=False)
        == env_repo.resolve()
    )
    servers = plugin.mcp_extension.build_readonly_servers(
        types.SimpleNamespace(repo_root=str(configured_repo))
    )
    assert set(servers) == {"vq_kb", "vq_consult"}

    # Unsetting NULZ_VQ_REPO_ROOT falls back to agent_settings.repo_root (kb only here).
    monkeypatch.delenv(mcp_ext_mod.VQ_REPO_ROOT_ENV_VAR, raising=False)
    assert (
        mcp_ext_mod.detect_vq_repo_root(str(configured_repo), search_ancestors=False)
        == configured_repo.resolve()
    )
    fallback_servers = plugin.mcp_extension.build_readonly_servers(
        types.SimpleNamespace(repo_root=str(configured_repo))
    )
    assert set(fallback_servers) == {"vq_kb"}

    # Without env override, agent_settings.repo_root, or discoverable repo checkout: zero proxies.
    monkeypatch.setattr(mcp_ext_mod, "detect_vq_repo_root", lambda *_args, **_kw: None)
    assert plugin.mcp_extension.build_readonly_servers(types.SimpleNamespace(repo_root="")) == {}


def test_plugin_without_studio_rom_defs_skips_rom_source_registration(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_full_nulz_stubs(monkeypatch)
    plugin_mod = importlib.import_module("tools.nulz_vq_plugin.plugin")

    # 1. Partial data pack without rom-defs skips explicit registration so studio falls back
    #    to the installed plugin's bundled data/rom-defs instead of overriding with nothing.
    empty_dir = tmp_path / "empty-rom-defs"
    empty_dir.mkdir()
    empty_pack = data_pack.VqDataPack(
        pack_id="nulz.vq",
        version="1.0",
        rom_defs_path=empty_dir,
        source_dir=tmp_path,
    )
    assert empty_pack.has_rom_defs is False
    assert empty_pack.rom_defs_source_path() is None

    plugin = plugin_mod.create_plugin(data_pack=empty_pack)
    ctx = _RecordingContext()
    plugin.register_core(ctx)
    plugin.register_ui(ctx)

    assert ctx.rom_definition_sources == []
    rows_map = dict(ctx.protocol_info_contributors["nulz.vq.info"]()[0])
    assert rows_map["ROM Definition Pack"] == "not in data pack (host fallback)"
    assert "rom_defs=no" in rows_map["Bundled Assets"]

    # 2. Legacy data/vq-rom-defs.json inside a .zip is not loadable by studio NativeJsonProvider;
    #    VqDataPack still reads it internally, but omits register_rom_definition_source() so
    #    studio keeps its bundled fallback instead of silently dropping ROM definitions.
    legacy_zip = tmp_path / "legacy-vq.zip"
    with zipfile.ZipFile(legacy_zip, "w") as zf:
        zf.writestr("data/pack.toml", '[pack]\nid = "nulz.vq"\nrom_defs = "vq-rom-defs.json"\n')
        zf.writestr(
            "data/vq-rom-defs.json",
            json.dumps(
                {
                    "schema_version": 1,
                    "roms": [
                        {
                            "rom_id": {
                                "xmlid": "LEG1",
                                "internal_id_address": 0,
                                "internal_id_string": "LEG1",
                                "file_size": 64,
                            },
                            "tables": [],
                        }
                    ],
                }
            ),
        )
    legacy_pack = data_pack.load_data_pack_from_zip(legacy_zip)
    assert legacy_pack.has_rom_defs is True
    assert legacy_pack.rom_defs_source_path() is None

    legacy_plugin = plugin_mod.create_plugin(data_pack=legacy_pack)
    legacy_ctx = _RecordingContext()
    legacy_plugin.register_core(legacy_ctx)
    legacy_plugin.register_ui(legacy_ctx)
    assert legacy_ctx.rom_definition_sources == []
    legacy_rows = dict(legacy_ctx.protocol_info_contributors["nulz.vq.info"]()[0])
    assert "host fallback" in legacy_rows["ROM Definition Pack"]
    assert "rom_defs=yes" in legacy_rows["Bundled Assets"]
