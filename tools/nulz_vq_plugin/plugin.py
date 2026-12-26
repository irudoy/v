"""External Nissan VQ HR / Hitachi platform plugin (``id = "nulz.vq"``) for ``nulz``."""

from __future__ import annotations

from pathlib import Path

if __package__ is None or not __package__:
    # When PluginHost loads a directory plugin with entrypoint "plugin:create_plugin",
    # __package__ is empty. Promoting this module into a package rooted at its own
    # directory makes relative imports work identically across directory, .zip, and
    # normal package imports while keeping all submodule names under <__name__>.* so
    # PluginHost.unload_plugin() purges them with zero sys.modules leaks.
    __path__ = [str(Path(__file__).resolve().parent)]  # type: ignore[name-defined]
    __package__ = __name__

from nulz_studio_sdk import (
    PLUGIN_API_VERSION,
    PluginContext,
    PluginManifest,
    UiPluginContext,
)

from .checksums import HitachiSh705xChecksumProvider, NissanXmlChecksumProvider
from .data_pack import VqDataPack, discover_default_data_pack
from .demo import VqDemoSourceProvider
from .diagnostics import VqDiagnosticsProvider
from .events import VqEventRuleProvider
from .flashers import HitachiCanFlashProvider, NissanTcmFlashProvider
from .live_tuning import VqLiveTuningProvider
from .mcp_ext import VqMcpExtensionProvider
from .presets import (
    VQ_DYNO_PRESETS,
    VQ_QH0_AXIS_RULES,
    VqPresetProvider,
)
from .protocols import (
    VQ_DEFAULT_CAN_ID,
    NissanNcsProtocol,
    NissanTcmKlineProtocol,
    VqCanFrameDecoder,
    VqTelemetryV3Protocol,
)
from .watch import NissanNcsDynamicWatchProvider, VqDynamicWatchProvider

VQ_PLUGIN_ID = "nulz.vq"
VQ_PLUGIN_NAME = "Nissan VQ HR / Hitachi Platform"
VQ_PLUGIN_VERSION = "1.7.0"

VQ_PLUGIN_CAPABILITIES: tuple[str, ...] = (
    "protocol",
    "checksum",
    "flash",
    "live_tuning",
    "preset",
    "event_rule",
    "axis_binding",
    "diagnostics",
    "mcp_extension",
    "can_decoder",
    "demo_source",
    "dynamic_watch",
    "rom_definition_source",
)


class VqPlatformPlugin:
    """Self-contained Nissan VQ HR / Hitachi platform plugin for ``nulz`` Plugin API v1.0."""

    manifest = PluginManifest(
        plugin_id=VQ_PLUGIN_ID,
        name=VQ_PLUGIN_NAME,
        version=VQ_PLUGIN_VERSION,
        api_version=PLUGIN_API_VERSION,
        description=(
            "Hitachi SH7058/SH7059 ECU support for Nissan/Infiniti VQ25HR, VQ35HR, "
            "and VQ37VHR engines: CAN Telemetry v3 (0x6F0..0x6F9 + stock CAN), "
            "Nissan NCS/KWP2000 diagnostics, SH705x & XML checksums, Hitachi CAN & "
            "RE5R05A MPC555 TCM flashers, Dynamic RamTune (vq_ramtune_v1) Live "
            "Tuning, VQ workspace and Road Dyno presets, event rules, QH0 axis "
            "bindings, and optional local KB/CONSULT MCP proxies."
        ),
        author="nulz-org",
        capabilities=VQ_PLUGIN_CAPABILITIES,
        builtin=False,
        source="external",
        default_enabled=True,
        requires_restart_on_toggle=False,
        homepage="https://github.com/nulz-org/vq",
        tags=("nissan", "infiniti", "vq", "hitachi", "sh7058", "sh7059"),
    )

    def __init__(self, *, data_pack: VqDataPack | None = None) -> None:
        self._explicit_data_pack = data_pack
        self.data_pack: VqDataPack = data_pack or discover_default_data_pack()
        self.watch_provider = VqDynamicWatchProvider(
            data_pack=self.data_pack,
            base_can_id=VQ_DEFAULT_CAN_ID,
        )
        self.ncs_watch_provider = NissanNcsDynamicWatchProvider(
            data_pack=self.data_pack,
        )
        self.can_decoder = VqCanFrameDecoder(
            base_can_id=VQ_DEFAULT_CAN_ID,
            data_pack=self.data_pack,
            watch_provider=self.watch_provider,
        )
        self.demo_source = VqDemoSourceProvider(
            data_pack=self.data_pack,
        )
        self.telemetry_protocol = VqTelemetryV3Protocol(
            data_pack=self.data_pack,
            watch_provider=self.watch_provider,
        )
        self.ncs_protocol = NissanNcsProtocol()
        self.tcm_kline_protocol = NissanTcmKlineProtocol()
        self.hitachi_flasher = HitachiCanFlashProvider()
        self.tcm_flasher = NissanTcmFlashProvider()
        self.live_tuning_provider = VqLiveTuningProvider(
            default_base_can_id_getter=lambda: VQ_DEFAULT_CAN_ID,
        )
        self.preset_provider = VqPresetProvider(data_pack=self.data_pack)
        self.diagnostics_provider = VqDiagnosticsProvider(data_pack=self.data_pack)
        self.mcp_extension = VqMcpExtensionProvider()

    def _refresh_data_pack(self) -> None:
        if self._explicit_data_pack is not None:
            return
        resolved = discover_default_data_pack()
        if resolved == self.data_pack:
            return
        self.data_pack = resolved
        self.watch_provider.set_data_pack(resolved)
        self.ncs_watch_provider.set_data_pack(resolved)
        self.can_decoder.set_data_pack(resolved)
        self.demo_source.set_data_pack(resolved)
        self.telemetry_protocol.set_data_pack(resolved)
        self.preset_provider.set_data_pack(resolved)
        self.diagnostics_provider.set_data_pack(resolved)

    def register_core(self, ctx: PluginContext) -> None:
        """Register all toolkit-free VQ / Nissan capabilities on ``PluginContext``."""
        self._refresh_data_pack()

        ctx.register_protocol(self.telemetry_protocol)
        ctx.register_protocol(self.ncs_protocol)
        ctx.register_protocol(self.tcm_kline_protocol)
        ctx.register_can_decoder(self.can_decoder)
        if hasattr(ctx, "register_demo_source"):
            ctx.register_demo_source(self.demo_source)
        if hasattr(ctx, "register_dynamic_watch"):
            ctx.register_dynamic_watch(self.watch_provider)
            ctx.register_dynamic_watch(self.ncs_watch_provider)

        rom_defs_source = self.data_pack.rom_defs_source_path()
        if rom_defs_source is not None and hasattr(ctx, "register_rom_definition_source"):
            ctx.register_rom_definition_source(rom_defs_source)

        ctx.register_checksum(HitachiSh705xChecksumProvider())
        ctx.register_checksum(NissanXmlChecksumProvider())

        ctx.register_flash(self.hitachi_flasher)
        ctx.register_flash(self.tcm_flasher)
        ctx.register_live_tuning(self.live_tuning_provider)

        ctx.register_preset(self.preset_provider)
        for preset_id, dyno_profile in VQ_DYNO_PRESETS.items():
            ctx.register_dyno_preset(preset_id, dyno_profile)

        ctx.register_event_rule(VqEventRuleProvider())
        for rule in VQ_QH0_AXIS_RULES:
            ctx.register_axis_binding(rule)

        ctx.register_diagnostics(self.diagnostics_provider)
        ctx.register_mcp_extension(self.mcp_extension)

    def _protocol_info_rows(self) -> tuple[list[tuple[str, str]], str]:
        exp_ver, exp_crc = self.can_decoder.expected_identity
        rep = self.can_decoder.reported_identity
        rep_text = f"v{rep[0]} / 0x{rep[1]:04X}" if rep is not None else "waiting"
        rom_defs_source = self.data_pack.rom_defs_source_path()
        if rom_defs_source is not None:
            rom_defs_status = f"{self.data_pack.rom_defs_display_name} (v{self.data_pack.version})"
        elif self.data_pack.has_rom_defs:
            rom_defs_status = (
                f"{self.data_pack.rom_defs_display_name} (v{self.data_pack.version}; host fallback)"
            )
        else:
            rom_defs_status = "not in data pack (host fallback)"
        rows = [
            ("VQ Platform Plugin", f"{VQ_PLUGIN_NAME} ({VQ_PLUGIN_ID} v{VQ_PLUGIN_VERSION})"),
            ("Telemetry v3 Schema", f"v{exp_ver} / 0x{exp_crc:04X} (ECU: {rep_text})"),
            (
                "Telemetry CAN IDs",
                (
                    f"0x{VQ_DEFAULT_CAN_ID:03X}..0x{VQ_DEFAULT_CAN_ID + 9:03X} "
                    f"(ctrl 0x{VQ_DEFAULT_CAN_ID + 0x0F:03X}, "
                    f"live resp 0x{VQ_DEFAULT_CAN_ID + 0x0E:03X})"
                ),
            ),
            ("ROM Definition Pack", rom_defs_status),
            (
                "Bundled Assets",
                (
                    f"schema={'yes' if self.data_pack.has_telemetry_schema else 'no'}, "
                    f"telemetry_def={'yes' if self.data_pack.has_telemetry_def else 'no'}, "
                    f"watch={'yes' if self.data_pack.has_watch_catalog else 'no'}, "
                    f"dtc_catalog={'yes' if self.data_pack.has_dtc_catalog else 'no'}, "
                    f"rom_defs={'yes' if self.data_pack.has_rom_defs else 'no'}"
                ),
            ),
        ]
        note = (
            "Nissan VQ HR / Hitachi SH7058/SH7059 external platform plugin "
            "(fixed 0x6F0..0x6FF CAN wire contract)."
        )
        return (rows, note)

    def register_ui(self, ctx: UiPluginContext) -> None:
        """Register read-only protocol info hooks via public UI APIs."""
        ctx.register_protocol_info_contributor("nulz.vq.info", self._protocol_info_rows)


def create_plugin(*, data_pack: VqDataPack | None = None) -> VqPlatformPlugin:
    """Entrypoint factory referenced by ``plugin.toml`` (``plugin:create_plugin``)."""
    return VqPlatformPlugin(data_pack=data_pack)


__all__ = [
    "VQ_PLUGIN_CAPABILITIES",
    "VQ_PLUGIN_ID",
    "VQ_PLUGIN_NAME",
    "VQ_PLUGIN_VERSION",
    "VqPlatformPlugin",
    "create_plugin",
]
