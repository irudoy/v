"""External Nissan VQ HR / Hitachi platform plugin (``id = "nulz.vq"``) for ``nulz``."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

if __package__ is None or not __package__:
    # When PluginHost loads a directory plugin with entrypoint "plugin:create_plugin",
    # __package__ is empty. Promoting this module into a package rooted at its own
    # directory makes relative imports work identically across directory, .zip, and
    # normal package imports while keeping all submodule names under <__name__>.* so
    # PluginHost.unload_plugin() purges them with zero sys.modules leaks.
    __path__ = [str(Path(__file__).resolve().parent)]  # type: ignore[name-defined]
    __package__ = __name__

from nulz.sdk import (  # ty: ignore[import-not-found]
    PLUGIN_API_VERSION,
    PluginContext,
    PluginManifest,
    SettingsSectionSpec,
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

if TYPE_CHECKING:
    from collections.abc import Mapping

VQ_PLUGIN_ID = "nulz.vq"
VQ_PLUGIN_NAME = "Nissan VQ HR / Hitachi Platform"
VQ_PLUGIN_VERSION = "1.3.0"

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
)


def _parse_can_id(text: str, *, default: int = VQ_DEFAULT_CAN_ID) -> int:
    cleaned = str(text or "").strip()
    if not cleaned:
        return default
    val = int(cleaned, 0)
    if not (0x001 <= val <= 0x6F0):
        raise ValueError(f"VQ base CAN ID must be within 0x001..0x6F0, got {cleaned!r}")
    return val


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
        self._base_can_id: int = VQ_DEFAULT_CAN_ID
        self._settings_snapshot: dict[str, Any] = {}
        self.watch_provider = VqDynamicWatchProvider(
            data_pack=self.data_pack,
            base_can_id_getter=lambda: self._base_can_id,
        )
        self.ncs_watch_provider = NissanNcsDynamicWatchProvider(
            data_pack=self.data_pack,
        )
        self.can_decoder = VqCanFrameDecoder(
            base_can_id=self._base_can_id,
            data_pack=self.data_pack,
            watch_provider=self.watch_provider,
        )
        self.demo_source = VqDemoSourceProvider(
            base_can_id_getter=lambda: self._base_can_id,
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
            default_base_can_id_getter=lambda: self._base_can_id,
        )
        self.preset_provider = VqPresetProvider(data_pack=self.data_pack)
        self.mcp_extension = VqMcpExtensionProvider(
            settings_getter=self._get_cached_settings,
        )

    def _get_cached_settings(self) -> Mapping[str, Any]:
        return dict(self._settings_snapshot)

    def _apply_settings(self, settings: Mapping[str, Any]) -> None:
        self._settings_snapshot = dict(settings or {})
        raw_can = self._settings_snapshot.get("base_can_id")
        if raw_can is not None and str(raw_can).strip():
            try:
                self._base_can_id = _parse_can_id(str(raw_can))
                self.can_decoder.base_can_id = self._base_can_id
            except ValueError:
                pass
        else:
            self._base_can_id = VQ_DEFAULT_CAN_ID
            self.can_decoder.base_can_id = self._base_can_id
        if self._explicit_data_pack is None:
            resolved = discover_default_data_pack(plugin_settings=self._settings_snapshot)
            self.data_pack = resolved
            self.watch_provider.set_data_pack(resolved)
            self.ncs_watch_provider.set_data_pack(resolved)
            self.can_decoder.set_data_pack(resolved)
            self.demo_source.set_data_pack(resolved)
            self.telemetry_protocol.set_data_pack(resolved)
            self.preset_provider.set_data_pack(resolved)

    def register_core(self, ctx: PluginContext) -> None:
        """Register all toolkit-free VQ / Nissan capabilities on ``PluginContext``."""
        self._apply_settings(ctx.get_plugin_settings())

        ctx.register_protocol(self.telemetry_protocol)
        ctx.register_protocol(self.ncs_protocol)
        ctx.register_protocol(self.tcm_kline_protocol)
        ctx.register_can_decoder(self.can_decoder)
        if hasattr(ctx, "register_demo_source"):
            ctx.register_demo_source(self.demo_source)
        if hasattr(ctx, "register_dynamic_watch"):
            ctx.register_dynamic_watch(self.watch_provider)
            ctx.register_dynamic_watch(self.ncs_watch_provider)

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

        ctx.register_diagnostics(VqDiagnosticsProvider())
        ctx.register_mcp_extension(self.mcp_extension)

    def _protocol_info_rows(self) -> tuple[list[tuple[str, str]], str]:
        exp_ver, exp_crc = self.can_decoder.expected_identity
        rep = self.can_decoder.reported_identity
        rep_text = f"v{rep[0]} / 0x{rep[1]:04X}" if rep is not None else "waiting"
        rows = [
            ("VQ Platform Plugin", f"{VQ_PLUGIN_ID} v{VQ_PLUGIN_VERSION}"),
            ("Telemetry v3 Schema", f"v{exp_ver} / 0x{exp_crc:04X} (ECU: {rep_text})"),
            (
                "Telemetry CAN IDs",
                (
                    f"0x{self._base_can_id:03X}..0x{self._base_can_id + 9:03X} "
                    f"(ctrl 0x{self._base_can_id + 0x0F:03X})"
                ),
            ),
            (
                "Bundled Assets",
                (
                    f"schema={'yes' if self.data_pack.has_telemetry_schema else 'no'}, "
                    f"telemetry_def={'yes' if self.data_pack.has_telemetry_def else 'no'}, "
                    f"watch={'yes' if self.data_pack.has_watch_catalog else 'no'}, "
                    f"rom_defs={'yes' if self.data_pack.has_rom_defs else 'no'}"
                ),
            ),
        ]
        note = "Nissan VQ HR / Hitachi SH7058/SH7059 external platform plugin."
        return (rows, note)

    def register_ui(self, ctx: UiPluginContext) -> None:
        """Register optional Qt settings and protocol info hooks via public UI APIs."""
        from PySide6.QtWidgets import (  # noqa: PLC0415  # ty: ignore[import-not-found]
            QFormLayout,
            QLabel,
            QLineEdit,
            QVBoxLayout,
            QWidget,
        )

        ctx.register_protocol_info_contributor("nulz.vq.info", self._protocol_info_rows)
        page_edits: dict[int, tuple[QLineEdit, QLineEdit, QLineEdit]] = {}

        def _build_settings_page(parent: QWidget) -> QWidget:
            page = QWidget(parent)
            outer = QVBoxLayout(page)
            outer.setContentsMargins(6, 4, 6, 4)
            outer.setSpacing(10)

            hdr = QLabel("Nissan VQ HR / Hitachi Platform", page)
            hdr.setStyleSheet("font-size: 13px; font-weight: 600;")
            outer.addWidget(hdr)

            hint = QLabel(
                "Configure base CAN Telemetry v3 ID and optional local data-pack or "
                "vq repository checkout path for read-only KB/CONSULT MCP proxies.",
                page,
            )
            hint.setWordWrap(True)
            outer.addWidget(hint)

            current = ctx.get_plugin_settings()
            form = QFormLayout()
            can_id_edit = QLineEdit(
                str(current.get("base_can_id") or f"0x{self._base_can_id:03X}"), page
            )
            can_id_edit.setPlaceholderText("0x6F0")
            data_pack_edit = QLineEdit(str(current.get("data_pack_path") or ""), page)
            data_pack_edit.setPlaceholderText("(bundled plugin data/)")
            repo_root_edit = QLineEdit(str(current.get("vq_repo_root") or ""), page)
            repo_root_edit.setPlaceholderText("(optional local vq checkout for vq_kb/vq_consult)")

            form.addRow("Base CAN Frame ID:", can_id_edit)
            form.addRow("Data Pack Override:", data_pack_edit)
            form.addRow("Local VQ Repo Path:", repo_root_edit)
            outer.addLayout(form)
            outer.addStretch(1)

            page_edits[id(page)] = (can_id_edit, data_pack_edit, repo_root_edit)
            return page

        def _validate_settings(page: QWidget) -> None:
            edits = page_edits.get(id(page))
            if edits is not None:
                _parse_can_id(edits[0].text())

        def _apply_ui_settings(page: QWidget) -> None:
            edits = page_edits.get(id(page))
            updated = dict(ctx.get_plugin_settings())
            if edits is not None:
                can_edit, dp_edit, repo_edit = edits
                parsed = _parse_can_id(can_edit.text())
                updated["base_can_id"] = f"0x{parsed:03X}"
                updated["data_pack_path"] = dp_edit.text().strip()
                updated["vq_repo_root"] = repo_edit.text().strip()
            ctx.set_plugin_settings(updated)
            self._apply_settings(updated)

        ctx.register_settings_section(
            SettingsSectionSpec(
                section_id="nulz.vq.settings",
                title="Nissan VQ HR",
                order=50,
                factory=_build_settings_page,
                validate=_validate_settings,
                on_apply=_apply_ui_settings,
            )
        )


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
