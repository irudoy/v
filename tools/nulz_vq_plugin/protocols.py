"""VQ HR CAN Telemetry v3, stock Nissan CAN decoder, and Nissan NCS/KWP2000 protocols.

Built strictly on ``nulz_studio_sdk`` and ``nulz_telemetry`` with zero dependencies
on repository-internal packages.
"""

from __future__ import annotations

import contextlib
import math
import threading
import time
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from nulz_studio_sdk import (
    UDS_DEFAULT_RX_ID,
    UDS_DEFAULT_TX_ID,
    EcuInfo,
    IsoTpRequestClient,
    ProtocolCapabilities,
    ProtocolError,
    ProtocolParameter,
    ProtocolProvider,
    ProtocolSample,
    ProtocolSession,
    TransportConnection,
)
from nulz_telemetry import (
    TelemetryDef,
    TelemetryFrameDecoder,
    load_telemetry_def,
)

from .data_pack import VqDataPack, discover_default_data_pack
from .protocols_ncs import (
    NISSAN_DYNAMIC_LID,
    NISSAN_DYNAMIC_LID_MAX,
    NISSAN_DYNAMIC_LID_MAX_BYTES,
    NISSAN_DYNAMIC_LID_MIN,
    NISSAN_DYNAMIC_MODE_CLEAR,
    NISSAN_DYNAMIC_MODE_COMMON_ID,
    NISSAN_DYNAMIC_MODE_LOCAL_ID,
    NISSAN_DYNAMIC_MODE_MEMORY_ADDR,
    NISSAN_DYNAMIC_TXM_CONTINUOUS,
    NISSAN_DYNAMIC_TXM_SINGLE,
    NISSAN_IO_CONCURRENT_GROUP1_LIDS,
    NISSAN_IO_CONTROL_RETURN_TO_ECU,
    NISSAN_IO_CONTROL_SHORT_TERM,
    NISSAN_IO_CONTROL_STATUS,
    NISSAN_NCS_PROTOCOL_ID,
    NISSAN_NCS_SESSION_DEFAULT,
    NISSAN_NCS_SESSION_ENGINEERING,
    NISSAN_NCS_SESSION_EXTENDED,
    NISSAN_NCS_STANDARD_DIDS,
    NISSAN_ROUTINE_POLL,
    NISSAN_ROUTINE_START,
    NISSAN_ROUTINE_STATUS_ABORTED,
    NISSAN_ROUTINE_STATUS_COMPLETE,
    NISSAN_ROUTINE_STATUS_IN_PROGRESS,
    NISSAN_SH7058_RAM_WINDOW,
    NISSAN_SH7059_RAM_WINDOW,
    NISSAN_WORK_SUPPORT_APPLY,
    NISSAN_WORK_SUPPORT_FINISH,
    NISSAN_WORK_SUPPORT_STORE,
    NISSAN_WORK_SUPPORT_VIN_LID,
    NissanDiagnosticCapabilities,
    NissanKeepaliveLoop,
    NissanNcsProtocol,
    NissanNcsSession,
    _clean_ascii,
    _decode_kwp_dtc_status_label,  # noqa: F401
    check_io_control_conflict,
    decode_support_bitmap_bank,
    nissan_active_procedure_guard,
)
from .protocols_tcm import (
    NISSAN_TCM_KLINE_PROTOCOL_ID,
    NissanTcmKlineProtocol,
    NissanTcmKlineSession,
)

if TYPE_CHECKING:
    from .watch import VqDynamicWatchProvider

VQ_TELEMETRY_V3_PROTOCOL_ID = "vq-telemetry-v3"
VQ_CAN_DECODER_ID = "nulz.vq.can_v3"

VQ_DEFAULT_CAN_ID = 0x6F0
VQ_DYNAMIC_WATCH_OFFSET = 9
VQ_LIVE_TUNING_RESPONSE_OFFSET = 0x0E
VQ_CONTROL_OFFSET = 0x0F

VQ_STOCK_CAN_IDS: tuple[int, ...] = (
    0x002,
    0x160,
    0x174,
    0x176,
    0x177,
    0x180,
    0x182,
    0x239,
    0x280,
    0x284,
    0x285,
    0x2A0,
    0x2B4,
    0x354,
    0x421,
    0x551,
)

_STOCK_DECODER_CACHE: list[TelemetryFrameDecoder] = []
_STOCK_DECODER_LOCK = threading.Lock()


def _default_stock_decoder() -> TelemetryFrameDecoder:
    if not _STOCK_DECODER_CACHE:
        raw_doc = discover_default_data_pack().load_telemetry_def()
        if raw_doc is None:
            raise RuntimeError("vq-telemetry-def.json is missing from the active VQ data pack")
        full = load_telemetry_def(raw_doc)
        stock_only = TelemetryDef(
            schema=full.schema,
            def_id="vq.stock_bus",
            display_name="VQ Stock Bus",
            frames=tuple(f for f in full.frames if f.group == "stock_bus"),
            derived=tuple(
                d for d in full.derived if d.key in ("tcm_speed_ratio", "tcm_shift_code")
            ),
        )
        _STOCK_DECODER_CACHE.append(TelemetryFrameDecoder(stock_only))
    return _STOCK_DECODER_CACHE[0]


def decode_stock_nissan_frame(can_id: int, data: bytes) -> dict[str, Any]:
    """Decode one standard 11-bit stock Nissan CAN frame via ``vq-telemetry-def.json``."""
    with _STOCK_DECODER_LOCK:
        dec = _default_stock_decoder()
        dec.reset()
        out = dec.decode_frame(can_id, data)
        result = dict(out) if out is not None else {}
        if can_id == 0x176 and len(data) >= 4:
            result.setdefault("tcm_speed_ratio", None)
        elif can_id == 0x174 and len(data) >= 4:
            result.setdefault("tcm_status", None)
        return result


_HOLD_LAST_ON_NONE_KEYS: frozenset[str] = frozenset(
    {
        "knock_margin_min_ch1",
        "knock_margin_min_ch2",
        "knock_margin_min_ch4",
        "knock_margin_min_ch6",
    }
)


def _raw_names_by_key(tdef: TelemetryDef) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for frame in tdef.frames:
        for sig in frame.signals:
            if sig.key not in mapping and getattr(sig, "raw_name", None):
                mapping[sig.key] = str(sig.raw_name)
    return mapping


class VqCanFrameDecoder:
    """``CanFrameDecoderProvider`` driven by ``vq-telemetry-def.json`` and ``nulz_telemetry``."""

    decoder_id: str = VQ_CAN_DECODER_ID
    display_name: str = "VQ HR CAN Telemetry v3 (0x6F0..0x6F9 + Stock Nissan CAN)"
    priority: int = 20

    def __init__(
        self,
        *,
        base_can_id: int = VQ_DEFAULT_CAN_ID,
        data_pack: VqDataPack | None = None,
        watch_provider: VqDynamicWatchProvider | None = None,
        variant_context: Mapping[str, Any] | None = None,
    ) -> None:
        self._base_can_id = int(base_can_id) & 0x7FF
        self._data_pack = data_pack or discover_default_data_pack()
        self._watch_provider = watch_provider
        self._variant_context: dict[str, Any] = dict(variant_context or {})
        self._tdef: TelemetryDef | None = None
        self._engine: TelemetryFrameDecoder | None = None
        self._watch_offset: int = VQ_DYNAMIC_WATCH_OFFSET
        self._watch_generation: int | None = None
        self._watch_groups: tuple[tuple[Mapping[str, Any], ...], ...] = ()
        self._last_watch_token: Any = None
        self._supported_ids: frozenset[int] = frozenset()
        self._ecu_stream_ids: frozenset[int] = frozenset()
        self._identity_frame_id: int | None = None
        self._latest_values: dict[str, Any] = {}
        self._load_definition()

    @property
    def base_can_id(self) -> int:
        return self._base_can_id

    @base_can_id.setter
    def base_can_id(self, value: int) -> None:
        new_id = int(value)
        if not (0x001 <= new_id <= 0x6F0):
            raise ValueError(f"VQ base CAN ID must be within 0x001..0x6F0, got 0x{new_id:X}")
        if new_id != self._base_can_id:
            self._base_can_id = new_id
            self._rebuild_engine()

    def _load_definition(self) -> None:
        raw_doc = self._data_pack.load_telemetry_def()
        self._tdef = load_telemetry_def(raw_doc) if raw_doc is not None else None
        schema = self._data_pack.load_telemetry_schema()
        if isinstance(schema, Mapping):
            watch = schema.get("watch")
            if isinstance(watch, Mapping) and isinstance(watch.get("frame_offset"), int):
                self._watch_offset = int(watch["frame_offset"])
        self._rebuild_engine()

    def _rebuild_engine(self) -> None:
        self._latest_values.clear()
        self._last_watch_token = None
        if self._tdef is None:
            self._engine = None
            ids = set(VQ_STOCK_CAN_IDS)
            ids.add(self._base_can_id + self._watch_offset)
            self._supported_ids = frozenset(ids)
            self._ecu_stream_ids = frozenset()
            self._identity_frame_id = None
            return
        self._engine = TelemetryFrameDecoder(
            self._tdef,
            base_can_id=self._base_can_id,
            variant_context=self._variant_context or None,
            priority=self.priority,
        )
        ids = set(self._engine.supported_can_ids())
        ids.add(self._base_can_id + self._watch_offset)
        self._supported_ids = frozenset(ids)
        ecu_ids: set[int] = set()
        id_frame: int | None = None
        wi = self._tdef.wire_identity
        for frame in self._tdef.frames:
            if frame.group == "ecu_stream":
                cid = frame.resolved_can_id(self._base_can_id)
                ecu_ids.add(cid)
                if wi is not None and any(s.key == wi.crc_key for s in frame.signals):
                    id_frame = cid
        self._ecu_stream_ids = frozenset(ecu_ids)
        self._identity_frame_id = id_frame

    def set_data_pack(self, data_pack: VqDataPack) -> None:
        self._data_pack = data_pack
        self._load_definition()

    def set_variant_context(self, context: Mapping[str, Any] | None) -> None:
        self._variant_context = dict(context or {})
        self._rebuild_engine()

    def _clear_watch_values(self) -> None:
        for key in [k for k in self._latest_values if k.startswith("watch:")]:
            self._latest_values.pop(key, None)

    def _sync_watch_provider_state(self) -> None:
        if self._watch_provider is None:
            return
        rev = getattr(self._watch_provider, "revision", None)
        if rev is not None:
            token: Any = ("rev", rev)
        else:
            st = self._watch_provider.status()
            token = ("gen", st.generation if st.active else None)
        if token != self._last_watch_token:
            if self._last_watch_token is not None:
                self._clear_watch_values()
            self._last_watch_token = token

    def set_watch_session(
        self,
        generation: int | None,
        groups: Sequence[Sequence[Mapping[str, Any]]] = (),
    ) -> None:
        self._watch_generation = None if generation is None else (int(generation) & 0x3F)
        self._watch_groups = tuple(tuple(dict(slot) for slot in grp) for grp in groups)
        self._clear_watch_values()

    @property
    def telemetry_def(self) -> TelemetryDef | None:
        return self._tdef

    def supported_parameters(self) -> tuple[ProtocolParameter, ...]:
        """Return channel descriptors decoded by this CAN frame decoder."""
        if self._tdef is None:
            return ()
        raw_names = _raw_names_by_key(self._tdef)
        params: list[ProtocolParameter] = []
        seen: set[str] = set()
        for ch in self._tdef.all_channel_defs():
            if ch.key in seen:
                continue
            seen.add(ch.key)
            params.append(
                ProtocolParameter(
                    key=ch.key,
                    param_id=raw_names.get(ch.key, ch.key),
                    label=ch.label,
                    group=ch.group,
                    unit=ch.unit,
                    digits=ch.digits,
                    numeric=ch.is_numeric,
                    description=ch.description,
                    logparam=ch.key,
                )
            )
        return tuple(params)

    def channel_defs(self) -> tuple[ProtocolParameter, ...]:
        """Alias of ``supported_parameters()`` for workbench CAN decoder discovery."""
        return self.supported_parameters()

    @property
    def expected_identity(self) -> tuple[int, int]:
        if self._engine is not None and self._engine.expected_identity is not None:
            return self._engine.expected_identity
        return (3, 0)

    @property
    def reported_identity(self) -> tuple[int, int] | None:
        return None if self._engine is None else self._engine.reported_identity

    @property
    def schema_verified(self) -> bool:
        return False if self._engine is None else self._engine.schema_verified

    def supported_can_ids(self) -> frozenset[int]:
        return self._supported_ids

    def can_handle_frame(self, can_id: int, *, is_extended_id: bool = False) -> bool:
        if is_extended_id:
            return False
        return can_id in self._supported_ids

    def reset(self) -> None:
        if self._engine is not None:
            self._engine.reset()
        self._latest_values.clear()
        self._last_watch_token = None

    def _decode_legacy_watch_frame(self, payload: bytes) -> dict[str, Any]:
        if len(payload) != 8 or self._watch_generation is None:
            return {}
        header = payload[0]
        gen = header & 0x3F
        sub_group = (header >> 6) & 0x03
        if gen != self._watch_generation or sub_group >= len(self._watch_groups):
            return {}
        out: dict[str, Any] = {}
        offset = 1
        for slot in self._watch_groups[sub_group]:
            width = int(slot.get("width", 1))
            if offset + width > 8:
                break
            val = int.from_bytes(
                payload[offset : offset + width],
                "big",
                signed=bool(slot.get("signed", False)),
            )
            name = str(slot.get("name", f"slot_{offset}"))
            out[f"watch:{name}"] = val
            offset += width
        return out

    def latest_value(self, key: str) -> object:
        return self._latest_values.get(key)

    def _record_decoded_values(self, decoded: Mapping[str, Any]) -> None:
        for k, v in decoded.items():
            if v is None:
                self._latest_values.pop(k, None)
            else:
                self._latest_values[k] = v

    def _decode_watch_channel(self, payload: bytes) -> Mapping[str, Any] | None:
        decoded: dict[str, Any] = {}
        if self._watch_provider is not None:
            decoded = self._watch_provider.decode_watch_frame(payload)
        if not decoded and self._watch_generation is not None:
            decoded = self._decode_legacy_watch_frame(payload)
        if not decoded:
            return None
        self._record_decoded_values(decoded)
        return decoded

    def _decode_engine_frame(
        self,
        can_id: int,
        payload: bytes,
        *,
        is_extended_id: bool,
        timestamp: float,
    ) -> Mapping[str, Any] | None:
        if self._engine is None:
            return None
        if (
            can_id in self._ecu_stream_ids
            and can_id != self._identity_frame_id
            and self.reported_identity is not None
            and not self.schema_verified
        ):
            return None
        raw_out = self._engine.decode_frame(
            can_id, payload, is_extended_id=is_extended_id, timestamp=timestamp
        )
        if raw_out is None or not raw_out:
            return None
        decoded = {
            k: v for k, v in raw_out.items() if not (v is None and k in _HOLD_LAST_ON_NONE_KEYS)
        }
        if not decoded:
            return None
        if self._watch_provider is not None and "watch_state" in decoded:
            ws = decoded["watch_state"]
            if isinstance(ws, (int, float)):
                self._watch_provider.update_watch_state_echo(int(ws))
                self._sync_watch_provider_state()
        self._record_decoded_values(decoded)
        return decoded

    def decode_frame(
        self,
        can_id: int,
        data: bytes,
        *,
        is_extended_id: bool = False,
        timestamp: float = 0.0,
    ) -> Mapping[str, Any] | None:
        if is_extended_id:
            return None
        payload = bytes(data)
        self._sync_watch_provider_state()
        if can_id == self._base_can_id + self._watch_offset:
            return self._decode_watch_channel(payload)
        return self._decode_engine_frame(
            can_id,
            payload,
            is_extended_id=is_extended_id,
            timestamp=timestamp,
        )

    def start_stream(self, connection: object, **options: object) -> bool:
        if self._engine is None:
            return False
        return self._engine.start_stream(connection, **options)

    def stop_stream(self, connection: object) -> None:
        if self._engine is not None:
            self._engine.stop_stream(connection)

    def handle_control(self, command: str, payload: object = None) -> bytes | None:
        if self._engine is None:
            return None
        return self._engine.handle_control(command, payload)


class VqTelemetryV3Session(ProtocolSession):
    """ProtocolSession binding a CAN transport to ``VqCanFrameDecoder``."""

    protocol_id = VQ_TELEMETRY_V3_PROTOCOL_ID

    def __init__(
        self,
        connection: TransportConnection,
        *,
        can_id: int = VQ_DEFAULT_CAN_ID,
        data_pack: VqDataPack | None = None,
        parameters: tuple[ProtocolParameter, ...] = (),
        watch_provider: VqDynamicWatchProvider | None = None,
    ) -> None:
        super().__init__(connection)
        self.can_id = int(can_id) & 0x7FF
        self.data_pack = data_pack or discover_default_data_pack()
        self._parameters = parameters
        self.decoder = VqCanFrameDecoder(
            base_can_id=self.can_id,
            data_pack=self.data_pack,
            watch_provider=watch_provider,
        )

    def available_parameters(self) -> tuple[ProtocolParameter, ...]:
        return self._parameters

    def _probe_obd_cal_id(self, client: IsoTpRequestClient, timeout_s: float) -> EcuInfo | None:
        with contextlib.suppress(Exception):
            resp = client.request(b"\x09\x04", timeout_s=timeout_s, handle_nrc78=False)
            if len(resp) >= 4 and resp[0] == 0x49 and resp[1] == 0x04:
                cal = _clean_ascii(resp[3:])
                if cal:
                    return EcuInfo(
                        protocol_id=self.protocol_id,
                        cal_id=cal,
                        ecu_id=cal,
                    )
        return None

    def _probe_ncs_ecu_info(self, client: IsoTpRequestClient, timeout_s: float) -> EcuInfo | None:
        session_opened = False
        try:
            for open_ncs in (False, True):
                if open_ncs:
                    opened = False
                    with contextlib.suppress(Exception):
                        sresp = client.request(
                            bytes((0x10, NISSAN_NCS_SESSION_EXTENDED)),
                            timeout_s=timeout_s,
                        )
                        opened = len(sresp) >= 2 and sresp[0] == 0x50
                    if not opened:
                        break
                    session_opened = True
                with contextlib.suppress(Exception):
                    resp = client.request(b"\x21\x10", timeout_s=timeout_s)
                    if len(resp) >= 3 and resp[0] == 0x61 and resp[1] == 0x10:
                        txt = _clean_ascii(resp[2:]) or resp[2:].hex().upper()
                        return EcuInfo(
                            protocol_id=self.protocol_id,
                            cal_id=txt,
                            ecu_id=txt,
                            part_number=txt,
                        )
        finally:
            if session_opened:
                with contextlib.suppress(Exception):
                    client.send_only(bytes((0x10, NISSAN_NCS_SESSION_DEFAULT)))
        return None

    def read_ecu_info(self, *, timeout_s: float = 1.0) -> EcuInfo:
        """Probe ECU calibration/part identity via OBD 09 04 -> Nissan 21 10 -> 10 C0 / 21 10."""
        client = IsoTpRequestClient(
            self.connection,
            tx_id=UDS_DEFAULT_TX_ID,
            rx_id=UDS_DEFAULT_RX_ID,
            pad_byte=0x00,
        )
        per_step = max(0.05, min(0.4, float(timeout_s) / 3.0))
        obd_info = self._probe_obd_cal_id(client, per_step)
        if obd_info is not None:
            return obd_info
        ncs_info = self._probe_ncs_ecu_info(client, per_step)
        if ncs_info is not None:
            return ncs_info
        return EcuInfo(protocol_id=self.protocol_id)

    def poll_once(self, *, timeout_s: float = 1.0) -> ProtocolSample:
        """Drain waiting CAN frames through ``VqCanFrameDecoder`` and return numeric channels."""
        now = time.monotonic()
        first_timeout = min(0.02, max(0.0, float(timeout_s)))
        for idx in range(32):
            try:
                frame = self.connection.recv_frame(timeout_s=first_timeout if idx == 0 else 0.0)
            except Exception as exc:
                raise ProtocolError(f"failed to read CAN frame: {exc}") from exc
            if frame is None:
                break
            if frame.is_remote_frame or frame.is_error_frame:
                continue
            self.decoder.decode_frame(
                frame.arbitration_id,
                bytes(frame.data),
                is_extended_id=frame.is_extended_id,
                timestamp=frame.timestamp or now,
            )
        selected = self.selected_parameters() or tuple(p.key for p in self._parameters)
        values: dict[str, float] = {}
        for key in selected:
            val = self.decoder.latest_value(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
                values[key] = float(val)
        return ProtocolSample(
            protocol_id=self.protocol_id,
            timestamp=now,
            values=values,
            logparam_values=dict(values),
        )


class VqTelemetryV3Protocol(ProtocolProvider):
    """ProtocolProvider for Nissan/Infiniti VQ HR CAN Telemetry v3 + Stock CAN."""

    protocol_id = VQ_TELEMETRY_V3_PROTOCOL_ID
    display_name = "VQ HR CAN Telemetry v3 (0x6F0..0x6F9 + Stock CAN)"
    capabilities = ProtocolCapabilities(
        live_polling=True,
        fast_poll=True,
        read_dtc=False,
        clear_dtc=False,
        read_ecu_info=True,
        read_memory=False,
        active_tests=False,
        work_support=False,
        supported_transports=("can",),
    )
    _data_pack: VqDataPack

    def __init__(
        self,
        *,
        data_pack: VqDataPack | None = None,
        watch_provider: VqDynamicWatchProvider | None = None,
    ) -> None:
        self._data_pack: VqDataPack = data_pack or discover_default_data_pack()
        self._watch_provider = watch_provider
        self._cached_params: tuple[ProtocolParameter, ...] | None = None

    @property
    def data_pack(self) -> VqDataPack:
        return self._data_pack

    def set_data_pack(self, data_pack: VqDataPack) -> None:
        self._data_pack = data_pack
        self._cached_params = None

    def create_session(
        self,
        connection: TransportConnection,
        **options: object,
    ) -> VqTelemetryV3Session:
        raw_can_id = options.get("can_id", VQ_DEFAULT_CAN_ID)
        can_id = (
            int(raw_can_id)
            if isinstance(raw_can_id, (int, float, str)) and not isinstance(raw_can_id, bool)
            else VQ_DEFAULT_CAN_ID
        )
        return VqTelemetryV3Session(
            connection,
            can_id=can_id,
            data_pack=self._data_pack,
            parameters=self.supported_parameters(),
            watch_provider=self._watch_provider,
        )

    def supported_parameters(self) -> tuple[ProtocolParameter, ...]:
        if self._cached_params is not None:
            return self._cached_params
        raw_doc = self._data_pack.load_telemetry_def()
        if raw_doc is None:
            self._cached_params = ()
            return self._cached_params
        tdef = load_telemetry_def(raw_doc)
        raw_names = _raw_names_by_key(tdef)
        params: list[ProtocolParameter] = []
        seen: set[str] = set()
        for ch in tdef.all_channel_defs():
            if ch.key in seen:
                continue
            seen.add(ch.key)
            params.append(
                ProtocolParameter(
                    key=ch.key,
                    param_id=raw_names.get(ch.key, ch.key),
                    label=ch.label,
                    group=ch.group,
                    unit=ch.unit,
                    digits=ch.digits,
                    numeric=ch.is_numeric,
                    description=ch.description,
                    logparam=ch.key,
                )
            )
        self._cached_params = tuple(params)
        return self._cached_params

    def metadata(self) -> Mapping[str, Any]:
        return {
            "protocol_id": self.protocol_id,
            "default_can_id": VQ_DEFAULT_CAN_ID,
            "watch_offset": VQ_DYNAMIC_WATCH_OFFSET,
            "live_tuning_response_offset": VQ_LIVE_TUNING_RESPONSE_OFFSET,
            "control_offset": VQ_CONTROL_OFFSET,
            "stock_can_ids": VQ_STOCK_CAN_IDS,
            "data_pack_id": self._data_pack.pack_id,
            "data_pack_version": self._data_pack.version,
        }


__all__ = [
    "NISSAN_DYNAMIC_LID",
    "NISSAN_DYNAMIC_LID_MAX",
    "NISSAN_DYNAMIC_LID_MAX_BYTES",
    "NISSAN_DYNAMIC_LID_MIN",
    "NISSAN_DYNAMIC_MODE_CLEAR",
    "NISSAN_DYNAMIC_MODE_COMMON_ID",
    "NISSAN_DYNAMIC_MODE_LOCAL_ID",
    "NISSAN_DYNAMIC_MODE_MEMORY_ADDR",
    "NISSAN_DYNAMIC_TXM_CONTINUOUS",
    "NISSAN_DYNAMIC_TXM_SINGLE",
    "NISSAN_IO_CONCURRENT_GROUP1_LIDS",
    "NISSAN_IO_CONTROL_RETURN_TO_ECU",
    "NISSAN_IO_CONTROL_SHORT_TERM",
    "NISSAN_IO_CONTROL_STATUS",
    "NISSAN_NCS_PROTOCOL_ID",
    "NISSAN_NCS_SESSION_ENGINEERING",
    "NISSAN_NCS_STANDARD_DIDS",
    "NISSAN_ROUTINE_POLL",
    "NISSAN_ROUTINE_START",
    "NISSAN_ROUTINE_STATUS_ABORTED",
    "NISSAN_ROUTINE_STATUS_COMPLETE",
    "NISSAN_ROUTINE_STATUS_IN_PROGRESS",
    "NISSAN_SH7058_RAM_WINDOW",
    "NISSAN_SH7059_RAM_WINDOW",
    "NISSAN_TCM_KLINE_PROTOCOL_ID",
    "NISSAN_WORK_SUPPORT_APPLY",
    "NISSAN_WORK_SUPPORT_FINISH",
    "NISSAN_WORK_SUPPORT_STORE",
    "NISSAN_WORK_SUPPORT_VIN_LID",
    "VQ_CAN_DECODER_ID",
    "VQ_CONTROL_OFFSET",
    "VQ_DEFAULT_CAN_ID",
    "VQ_DYNAMIC_WATCH_OFFSET",
    "VQ_LIVE_TUNING_RESPONSE_OFFSET",
    "VQ_STOCK_CAN_IDS",
    "VQ_TELEMETRY_V3_PROTOCOL_ID",
    "NissanDiagnosticCapabilities",
    "NissanKeepaliveLoop",
    "NissanNcsProtocol",
    "NissanNcsSession",
    "NissanTcmKlineProtocol",
    "NissanTcmKlineSession",
    "VqCanFrameDecoder",
    "VqTelemetryV3Protocol",
    "VqTelemetryV3Session",
    "check_io_control_conflict",
    "decode_stock_nissan_frame",
    "decode_support_bitmap_bank",
    "nissan_active_procedure_guard",
]
