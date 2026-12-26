"""Nissan VQ HR / Hitachi diagnostic targets and manufacturer DTC descriptions for ``nulz.vq``."""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING

from nulz_studio_sdk import DiagnosticsExtensionProvider, DiagnosticTargetSpec

from .dtc_catalog import load_dtc_catalog
from .protocols import NISSAN_NCS_PROTOCOL_ID, NISSAN_TCM_KLINE_PROTOCOL_ID

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .data_pack import VqDataPack

_EMPTY_DTC_MAP: Mapping[str, str] = MappingProxyType({})


def _build_vq_diagnostic_targets() -> tuple[DiagnosticTargetSpec, ...]:
    return (
        DiagnosticTargetSpec(
            target_id="nissan.vq.ecm",
            name="Nissan ECM (Engine)",
            protocol_id=NISSAN_NCS_PROTOCOL_ID,
            transport_hint="can",
            protocol_options={"tx_id": 0x7E0, "rx_id": 0x7E8},
            supports_clear=True,
            supports_freeze_frame=False,
            description="Engine Control Module (Nissan NCS)",
            order=20,
        ),
        DiagnosticTargetSpec(
            target_id="nissan.vq.tcm_can",
            name="Nissan TCM (7AT Transmission)",
            protocol_id=NISSAN_NCS_PROTOCOL_ID,
            transport_hint="can",
            protocol_options={"tx_id": 0x7E1, "rx_id": 0x7E9},
            supports_clear=True,
            supports_freeze_frame=False,
            description="7-speed automatic transmission control module",
            order=25,
        ),
        DiagnosticTargetSpec(
            target_id="nissan.vq.abs",
            name="Nissan ABS / VDC / TCS",
            protocol_id=NISSAN_NCS_PROTOCOL_ID,
            transport_hint="can",
            protocol_options={"tx_id": 0x740, "rx_id": 0x760},
            supports_clear=True,
            supports_freeze_frame=False,
            description="ABS, Vehicle Dynamic Control, and Traction Control module",
            order=30,
        ),
        DiagnosticTargetSpec(
            target_id="nissan.vq.meter",
            name="Nissan Combination Meter",
            protocol_id=NISSAN_NCS_PROTOCOL_ID,
            transport_hint="can",
            protocol_options={"tx_id": 0x743, "rx_id": 0x763},
            supports_clear=True,
            supports_freeze_frame=False,
            description="Unified Meter & A/C Amp / Instrument Cluster",
            order=35,
        ),
        DiagnosticTargetSpec(
            target_id="nissan.vq.bcm",
            name="Nissan BCM (Body Control)",
            protocol_id=NISSAN_NCS_PROTOCOL_ID,
            transport_hint="can",
            protocol_options={"tx_id": 0x745, "rx_id": 0x765},
            supports_clear=True,
            supports_freeze_frame=False,
            description="Body Control Module / NATS / Keyless",
            order=40,
        ),
        DiagnosticTargetSpec(
            target_id="nissan.vq.ipdm",
            name="Nissan IPDM E/R",
            protocol_id=NISSAN_NCS_PROTOCOL_ID,
            transport_hint="can",
            protocol_options={"tx_id": 0x74D, "rx_id": 0x76D},
            supports_clear=True,
            supports_freeze_frame=False,
            description="Intelligent Power Distribution Module (Engine Room)",
            order=45,
        ),
        DiagnosticTargetSpec(
            target_id="nissan.vq.tcm_kline",
            name="Nissan TCM (5AT K-Line)",
            protocol_id=NISSAN_TCM_KLINE_PROTOCOL_ID,
            transport_hint="kline",
            protocol_options={"target_addr": 0x18, "source_addr": 0xF1},
            supports_clear=True,
            supports_freeze_frame=False,
            description="5-speed automatic transmission control module (RE5R05A over K-Line)",
            order=55,
        ),
    )


NISSAN_VQ_DIAGNOSTIC_TARGETS: tuple[DiagnosticTargetSpec, ...] = _build_vq_diagnostic_targets()


class VqDiagnosticsProvider(DiagnosticsExtensionProvider):
    """Contributes Nissan VQ HR / VHR diagnostic module targets and DTC descriptions."""

    provider_id = "nulz.vq.diagnostics"
    display_name = "Nissan VQ HR / Hitachi Diagnostics"

    def __init__(self, *, data_pack: VqDataPack | None = None) -> None:
        self._data_pack = data_pack
        self._cached: tuple[Mapping[str, Mapping[str, str]], Mapping[str, str]] | None = None

    def set_data_pack(self, data_pack: VqDataPack | None) -> None:
        """Bind a refreshed ``VqDataPack`` and invalidate the cached DTC catalog."""
        self._data_pack = data_pack
        self._cached = None

    def _catalog(self) -> tuple[Mapping[str, Mapping[str, str]], Mapping[str, str]]:
        if self._cached is None:
            self._cached = load_dtc_catalog(self._data_pack)
        return self._cached

    def dtc_descriptions(self) -> Mapping[str, str]:
        return self._catalog()[1]

    def dtc_descriptions_for_target(self, target_id: str) -> Mapping[str, str]:
        """Return target-scoped DTC descriptions without cross-module code collisions."""
        return self._catalog()[0].get(target_id, _EMPTY_DTC_MAP)

    def diagnostic_targets(self) -> Sequence[DiagnosticTargetSpec]:
        return NISSAN_VQ_DIAGNOSTIC_TARGETS


def __getattr__(name: str) -> object:
    if name == "NISSAN_VQ_DTC_DESCRIPTIONS":
        return load_dtc_catalog()[1]
    if name == "NISSAN_VQ_DTC_DESCRIPTIONS_BY_TARGET":
        return load_dtc_catalog()[0]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "NISSAN_VQ_DIAGNOSTIC_TARGETS",
    "VqDiagnosticsProvider",
]
