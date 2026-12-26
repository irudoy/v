"""Nissan NCS CAN diagnostic service helpers: 0x30/0x31/0x32/0x3B, VIN CRC-16, keepalive."""

from __future__ import annotations

import contextlib
import importlib
import struct
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, Self, cast

from nulz_studio_sdk import NegativeResponseError, ProtocolError

from .protocols_ncs_codec import (
    NISSAN_WORK_SUPPORT_APPLY,
    NISSAN_WORK_SUPPORT_FINISH,
    NISSAN_WORK_SUPPORT_STORE,
)
from .protocols_ncs_dids import (
    NISSAN_NCS_EXCLUDED_DIDS,
    NISSAN_NCS_UNADVERTISED_PROBE_OVERRIDES,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Generator


class _Crc16Module(Protocol):
    def vin_write_payload(self, vin: str | bytes) -> bytes: ...
    def verify_vin_readback(self, payload: bytes | bytearray | memoryview) -> tuple[str, bool]: ...


class _KeepaliveTarget(Protocol):
    def tester_present(self, *, suppress_response: bool = ..., timeout_s: float = ...) -> None: ...


class _GuardTarget(Protocol):
    def release_active_procedures(
        self, *, return_default_session: bool = ..., timeout_s: float = ...
    ) -> None: ...


NISSAN_IO_CONTROL_STATUS = 0x01
NISSAN_IO_CONTROL_RETURN_TO_ECU = 0x11
NISSAN_IO_CONTROL_SHORT_TERM = 0x20

NISSAN_ROUTINE_START = 0x00
NISSAN_ROUTINE_POLL = 0x01
NISSAN_ROUTINE_STATUS_IN_PROGRESS = 0x01
NISSAN_ROUTINE_STATUS_COMPLETE = 0x02
NISSAN_ROUTINE_STATUS_ABORTED = 0x04

NISSAN_WORK_SUPPORT_VIN_LID = 0x81

# Silicon-verified Group 1 concurrent allowlist from the identical 32-byte SID 0x30 conflict
# matrix across all 34 layouts (JK08A:0x022DE8 / 1EK7A:0x02331C). Every other IOLID is Group 0
# (strict single-slot: conflict returns NRC 0x22 AND resets all active tests via 0x0002E76E).
NISSAN_IO_CONCURRENT_GROUP1_LIDS: frozenset[int] = frozenset(
    {0x05, 0x06, 0x0C, 0x0D, 0x0E, 0x0F, 0x2B, 0x33, 0x34, 0x41, 0x42, 0x61, 0x62}
)


def _import_crc16() -> _Crc16Module:
    """Resolve bundled ``crc16`` module in zip, directory, or repo mode."""
    pkg = __package__ if (__package__ is not None and __package__) else ""
    candidates = (
        *((f"{pkg}.vq_protocols.crc16",) if pkg else ()),
        "vq_protocols.crc16",
        "tools.protocols.crc16",
    )
    for mod_name in candidates:
        try:
            mod = importlib.import_module(mod_name)
        except ImportError:
            continue
        return cast("_Crc16Module", mod)
    raise RuntimeError("crc16 protocol helper is not bundled or installed")


def check_io_control_conflict(
    active_lids: Collection[int],
    candidate_lid: int,
) -> frozenset[int]:
    """Return active IOLIDs conflicting with ``candidate_lid`` under the 32-byte ECU mask.

    Starting any conflicting IOLID causes Hitachi CAN firmware to return NRC ``0x22``
    and immediately reset all active ``0x30`` outputs; callers must release conflicting
    LIDs with ``30 <LID> 11`` first.
    """
    cand = int(candidate_lid) & 0xFF
    others = {int(lid) & 0xFF for lid in active_lids} - {cand}
    if not others:
        return frozenset()
    if cand in NISSAN_IO_CONCURRENT_GROUP1_LIDS:
        return frozenset(lid for lid in others if lid not in NISSAN_IO_CONCURRENT_GROUP1_LIDS)
    return frozenset(others)


def decode_support_bitmap_bank(base_id: int, bitmap4: bytes) -> tuple[frozenset[int], bool]:
    """Decode one 4-byte MSB-first Nissan support bitmap bank into ``(ids, has_next_bank)``."""
    if len(bitmap4) < 4:
        raise ProtocolError(
            f"support bitmap bank 0x{base_id:X} requires 4 bytes, got {len(bitmap4)}"
        )
    supported: set[int] = set()
    for offset in range(1, 32):
        byte_idx = (offset - 1) // 8
        bit_mask = 0x80 >> ((offset - 1) % 8)
        if bitmap4[byte_idx] & bit_mask:
            supported.add(base_id + offset)
    has_next = bool(bitmap4[3] & 0x01)
    return frozenset(supported), has_next


@dataclass(frozen=True)
class NissanDiagnosticCapabilities:
    """Live capability snapshot queried via CAN ``0x30``/``0x31``/``0x32``/``0x3B``/``0x22``."""

    io_control_lids: frozenset[int]
    routine_start_rids: frozenset[int]
    routine_stop_rids: frozenset[int]
    work_support_lids: frozenset[int]
    work_support_banks: int
    supported_dids: frozenset[int]
    probed_unadvertised_dids: frozenset[int]
    nats_locked: bool


class NissanKeepaliveLoop:
    """Background ``3E 01`` TesterPresent loop protecting extended session against S3=5.0 s."""

    def __init__(
        self,
        session: _KeepaliveTarget,
        *,
        interval_s: float = 1.5,
        timeout_s: float = 0.5,
    ) -> None:
        if interval_s <= 0.0 or interval_s >= 4.5:
            raise ValueError(f"keepalive interval must be in (0, 4.5) s, got {interval_s}")
        self._session = session
        self._interval_s = float(interval_s)
        self._timeout_s = float(timeout_s)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.sent_count = 0
        self.last_error: str = ""

    def _run(self) -> None:
        while not self._stop.wait(self._interval_s):
            if not getattr(self._session, "is_open", True):
                break
            try:
                self._session.tester_present(suppress_response=False, timeout_s=self._timeout_s)
                self.sent_count += 1
            except Exception as exc:  # noqa: BLE001
                if not getattr(self._session, "is_open", True):
                    break
                self.last_error = str(exc)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        reg = getattr(self._session, "_register_keepalive", None)
        if callable(reg):
            reg(self)
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="nissan-ncs-keepalive", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            if self._thread is not threading.current_thread():
                self._thread.join(timeout=max(0.5, self._interval_s + 0.5))
            self._thread = None
        unreg = getattr(self._session, "_unregister_keepalive", None)
        if callable(unreg):
            unreg(self)

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()


@contextlib.contextmanager
def nissan_active_procedure_guard(
    session: _GuardTarget,
    *,
    return_default_session: bool = False,
    timeout_s: float = 0.5,
) -> Generator[None]:
    """Guarantee release of tracked ``0x30`` IOLIDs and ``0x31`` routines on exit."""
    try:
        yield
    finally:
        session.release_active_procedures(
            return_default_session=return_default_session,
            timeout_s=timeout_s,
        )


class _NissanNcsServicesMixin:
    """Service methods (0x30/0x31/0x32/0x3B/VIN/discovery/keepalive) for ``NissanNcsSession``."""

    if TYPE_CHECKING:
        _lock: threading.RLock
        _active_session: int
        _active_io_lids: set[int]
        _active_rids: set[int]
        _keepalives: list[NissanKeepaliveLoop]
        _keepalives_lock: threading.Lock
        _sleep: Callable[[float], None]

        def _is_listen_only(self) -> bool: ...
        def _invalidate_session_cache(self) -> None: ...
        def _enter_after_sales_session_best_effort(self, *, timeout_s: float = ...) -> None: ...
        def uds_request(self, sid: int, data: bytes = ..., *, timeout_s: float = ...) -> bytes: ...
        def read_data_by_local_identifier(
            self, lid: int, params: bytes = ..., *, timeout_s: float = ...
        ) -> bytes: ...
        def read_data_by_identifier(self, dids: list[int], *, timeout_s: float = ...) -> bytes: ...
        def tester_present(
            self, *, suppress_response: bool = ..., timeout_s: float = ...
        ) -> None: ...

    def _require_writable(self, label: str) -> None:
        if self._is_listen_only():
            raise ProtocolError(f"cannot run {label} in listen-only mode")

    def nissan_io_control(
        self,
        lid: int,
        control_option: int,
        state: bytes = b"",
        *,
        check_conflict: bool = True,
        timeout_s: float = 1.0,
    ) -> bytes:
        """Execute CAN SID ``0x30`` IO Control with Group-0/Group-1 conflict guard."""
        with self._lock:
            self._require_writable("Active Test (0x30)")
            self._enter_after_sales_session_best_effort(timeout_s=timeout_s)
            lid_b, opt_b = int(lid) & 0xFF, int(control_option) & 0xFF
            conflicts = (
                check_io_control_conflict(self._active_io_lids, lid_b)
                if opt_b == NISSAN_IO_CONTROL_SHORT_TERM
                else frozenset()
            )
            if check_conflict and conflicts:
                joined = ", ".join(f"0x{x:02X}" for x in sorted(conflicts))
                raise ProtocolError(
                    f"Active Test 0x{lid_b:02X} conflicts with active IOLIDs [{joined}]; "
                    "release via 30 <LID> 11 first to prevent ECU reset of all active outputs"
                )
            req = bytes((lid_b, opt_b)) + bytes(state)
            try:
                resp = bytes(self.uds_request(0x30, req, timeout_s=timeout_s))
            except NegativeResponseError as exc:
                if exc.nrc == 0x22 and conflicts:
                    self._active_io_lids.clear()
                raise
            if opt_b == NISSAN_IO_CONTROL_SHORT_TERM:
                self._active_io_lids.add(lid_b)
            elif opt_b == NISSAN_IO_CONTROL_RETURN_TO_ECU:
                self._active_io_lids.discard(lid_b)
            return resp

    def nissan_work_support(
        self,
        lid: int,
        value: int = 0,
        control: int = NISSAN_WORK_SUPPORT_APPLY,
        *,
        timeout_s: float = 1.0,
    ) -> bytes:
        """Execute CAN SID ``0x3B`` Work Support (bitmap banks 0..3, u8 LIDs, Bank 3 LID 0x63)."""
        with self._lock:
            self._require_writable("Work Support (0x3B)")
            self._enter_after_sales_session_best_effort(timeout_s=timeout_s)
            lid_byte = int(lid) & 0xFF
            if lid_byte in (0x00, 0x20, 0x40, 0x60):
                body = self.uds_request(0x3B, bytes((lid_byte,)), timeout_s=timeout_s)
                if not body or body[0] != lid_byte:
                    raise ProtocolError(
                        f"unexpected 0x3B 0x{lid_byte:02X} response: {body.hex(' ')}"
                    )
                return bytes(body[1:])
            ctrl_byte = int(control)
            if ctrl_byte not in (
                NISSAN_WORK_SUPPORT_APPLY,
                NISSAN_WORK_SUPPORT_STORE,
                NISSAN_WORK_SUPPORT_FINISH,
            ):
                raise ProtocolError(f"invalid Work Support control byte 0x{ctrl_byte:X}")
            payload = (
                struct.pack(">BHB", lid_byte, int(value) & 0xFFFF, ctrl_byte)
                if lid_byte == 0x63
                else bytes((lid_byte, int(value) & 0xFF, ctrl_byte))
            )
            body = self.uds_request(0x3B, payload, timeout_s=timeout_s)
            if not body or body[0] != lid_byte:
                raise ProtocolError(f"unexpected 0x3B response for LID 0x{lid_byte:02X}")
            return bytes(body[1:])

    def nissan_start_routine(
        self,
        rid: int,
        *,
        option: int = NISSAN_ROUTINE_START,
        params: bytes = b"",
        timeout_s: float = 1.0,
    ) -> int:
        """Start CAN SID ``0x31`` routine (``31 <RID> <opt> [params]``) and return status."""
        with self._lock:
            self._require_writable("Routine Control (0x31)")
            rid_b = int(rid) & 0xFF
            if rid_b == 0x00:
                raise ProtocolError("use nissan_discover_capabilities() to query 0x31 0x00")
            self._enter_after_sales_session_best_effort(timeout_s=timeout_s)
            req = bytes((rid_b, int(option) & 0xFF)) + bytes(params)
            body = self.uds_request(0x31, req, timeout_s=timeout_s)
            if len(body) < 2 or body[0] != rid_b:
                raise ProtocolError(
                    f"unexpected 0x31 response for RID 0x{rid_b:02X}: {body.hex(' ')}"
                )
            status = int(body[1])
            if status == NISSAN_ROUTINE_STATUS_IN_PROGRESS:
                self._active_rids.add(rid_b)
            else:
                self._active_rids.discard(rid_b)
            return status

    def nissan_poll_routine(self, rid: int, *, timeout_s: float = 1.0) -> int:
        """Poll running CAN SID ``0x31`` routine status via ``31 <RID> 01`` (no CAN 0x33)."""
        with self._lock:
            self._require_writable("Routine Control poll (0x31)")
            self._enter_after_sales_session_best_effort(timeout_s=timeout_s)
            rid_b = int(rid) & 0xFF
            if rid_b == 0x00:
                raise ProtocolError("cannot poll routine status on bitmap RID 0x00")
            body = self.uds_request(0x31, bytes((rid_b, NISSAN_ROUTINE_POLL)), timeout_s=timeout_s)
            if len(body) < 2 or body[0] != rid_b:
                raise ProtocolError(
                    f"unexpected 0x31 poll response for RID 0x{rid_b:02X}: {body.hex(' ')}"
                )
            status = int(body[1])
            if status in (NISSAN_ROUTINE_STATUS_COMPLETE, NISSAN_ROUTINE_STATUS_ABORTED):
                self._active_rids.discard(rid_b)
            return status

    def nissan_stop_routine(self, rid: int, *, option: int = 0x00, timeout_s: float = 1.0) -> bytes:
        """Stop CAN SID ``0x32`` routine via ``32 <RID> 00``."""
        with self._lock:
            self._require_writable("Stop Routine (0x32)")
            self._enter_after_sales_session_best_effort(timeout_s=timeout_s)
            rid_b = int(rid) & 0xFF
            if rid_b == 0x00:
                raise ProtocolError("cannot stop bitmap RID 0x00")
            body = self.uds_request(0x32, bytes((rid_b, int(option) & 0xFF)), timeout_s=timeout_s)
            if not body or body[0] != rid_b:
                raise ProtocolError(
                    f"unexpected 0x32 response for RID 0x{rid_b:02X}: {body.hex(' ')}"
                )
            self._active_rids.discard(rid_b)
            return bytes(body[1:])

    def nissan_write_vin(
        self,
        vin: str | bytes,
        *,
        verify_readback: bool = True,
        timeout_s: float = 2.0,
    ) -> str:
        """Write 17-char ASCII VIN + 2B LE CRC-16/X-25 via ``3B 81`` and verify via ``21 81``."""
        crc_mod = _import_crc16()
        payload19 = crc_mod.vin_write_payload(vin)
        expected_vin = payload19[:17].decode("ascii")
        with self._lock:
            self._require_writable("VIN Registration (0x3B 0x81)")
            self._enter_after_sales_session_best_effort(timeout_s=min(timeout_s, 1.0))
            body = self.uds_request(
                0x3B, bytes((NISSAN_WORK_SUPPORT_VIN_LID,)) + payload19, timeout_s=timeout_s
            )
            if not body or body[0] != NISSAN_WORK_SUPPORT_VIN_LID:
                raise ProtocolError(f"unexpected 0x3B 0x81 response: {body.hex(' ')}")
            if verify_readback:
                readback = self.read_data_by_local_identifier(
                    NISSAN_WORK_SUPPORT_VIN_LID, timeout_s=timeout_s
                )
                got_vin, crc_ok = crc_mod.verify_vin_readback(readback)
                if not crc_ok or got_vin != expected_vin:
                    raise ProtocolError(
                        f"VIN 0x21 0x81 readback mismatch: got {got_vin!r} (crc_ok={crc_ok}), "
                        f"expected {expected_vin!r}"
                    )
            return expected_vin

    def _query_local_bitmap_banks(
        self,
        sid: int,
        bases: tuple[int, ...],
        *,
        probe_all_banks: bool = False,
        timeout_s: float = 1.0,
    ) -> tuple[frozenset[int], int, bool]:
        found: set[int] = set()
        banks_read = 0
        nats_locked = False
        for idx, base in enumerate(bases):
            try:
                body = self.uds_request(sid, bytes((base,)), timeout_s=timeout_s)
            except NegativeResponseError as exc:
                if exc.nrc == 0x80:
                    raise
                if exc.nrc == 0x22 and idx == 0:
                    nats_locked = True
                break
            if len(body) < 5 or body[0] != base:
                break
            ids, has_next = decode_support_bitmap_bank(base, body[1:5])
            found.update(ids)
            banks_read += 1
            if not has_next and not probe_all_banks:
                break
        return frozenset(found), banks_read, nats_locked

    def _query_sid22_bitmap_family(
        self,
        family_hi: int,
        max_banks: int,
        *,
        timeout_s: float = 1.0,
    ) -> frozenset[int]:
        found: set[int] = set()
        for bank in range(max_banks):
            base_did = (family_hi << 8) | (bank * 0x20)
            try:
                body = self.read_data_by_identifier([base_did], timeout_s=timeout_s)
            except NegativeResponseError as exc:
                if exc.nrc == 0x80:
                    raise
                break
            except ProtocolError:
                break
            if len(body) < 6 or ((body[0] << 8) | body[1]) != base_did:
                break
            ids, has_next = decode_support_bitmap_bank(base_did, body[2:6])
            found.update(ids)
            if not has_next:
                break
        return frozenset(found)

    def _probe_unadvertised_dids(
        self,
        advertised: frozenset[int],
        *,
        timeout_s: float = 1.0,
    ) -> frozenset[int]:
        probed: set[int] = set()
        for did in NISSAN_NCS_UNADVERTISED_PROBE_OVERRIDES:
            if did in advertised or did in NISSAN_NCS_EXCLUDED_DIDS:
                continue
            if did == 0x1166 and not ({0x1164, 0x1165} & advertised):
                continue
            try:
                body = self.read_data_by_identifier([did], timeout_s=timeout_s)
            except (NegativeResponseError, ProtocolError):
                continue
            if len(body) >= 3 and ((body[0] << 8) | body[1]) == did:
                probed.add(did)
        return frozenset(probed)

    def nissan_discover_capabilities(
        self,
        *,
        probe_unadvertised_dids: bool = True,
        timeout_s: float = 1.0,
    ) -> NissanDiagnosticCapabilities:
        """Query live ECU bitmaps across ``0x30``, ``0x31``, ``0x32``, ``0x3B``, and ``0x22``."""
        with self._lock:
            self._require_writable("diagnostic capability discovery")
            self._enter_after_sales_session_best_effort(timeout_s=timeout_s)
            io_lids, _b30, nats30 = self._query_local_bitmap_banks(
                0x30, (0x00, 0x20, 0x40, 0x60), timeout_s=timeout_s
            )
            r_start, _b31, _n31 = self._query_local_bitmap_banks(0x31, (0x00,), timeout_s=timeout_s)
            r_stop, _b32, _n32 = self._query_local_bitmap_banks(0x32, (0x00,), timeout_s=timeout_s)
            ws_lids, ws_banks, nats3b = self._query_local_bitmap_banks(
                0x3B, (0x00, 0x20, 0x40, 0x60), probe_all_banks=True, timeout_s=timeout_s
            )
            dids: set[int] = set()
            for fam, max_b in ((0x11, 5), (0x12, 5), (0x13, 1), (0x15, 1)):
                dids.update(self._query_sid22_bitmap_family(fam, max_b, timeout_s=timeout_s))
            dids.difference_update(NISSAN_NCS_EXCLUDED_DIDS)
            advertised = frozenset(dids)
            probed = (
                self._probe_unadvertised_dids(advertised, timeout_s=timeout_s)
                if probe_unadvertised_dids
                else frozenset()
            )
            return NissanDiagnosticCapabilities(
                io_control_lids=io_lids,
                routine_start_rids=r_start,
                routine_stop_rids=r_stop,
                work_support_lids=ws_lids,
                work_support_banks=ws_banks,
                supported_dids=advertised | probed,
                probed_unadvertised_dids=probed,
                nats_locked=nats30 or nats3b,
            )

    def _stop_routine_with_retry(
        self,
        rid: int,
        *,
        timeout_s: float,
        stop_retries: int,
        stop_retry_delay_s: float,
    ) -> None:
        for attempt in range(max(1, int(stop_retries))):
            try:
                self.nissan_stop_routine(rid, option=0x00, timeout_s=timeout_s)
            except NegativeResponseError as exc:
                if exc.nrc != 0x23 or attempt + 1 >= max(1, int(stop_retries)):
                    return
                if stop_retry_delay_s > 0.0:
                    self._sleep(stop_retry_delay_s)
            except Exception:  # noqa: BLE001
                return
            else:
                return

    def release_active_procedures(
        self,
        *,
        return_default_session: bool = False,
        timeout_s: float = 0.5,
        stop_retries: int = 5,
        stop_retry_delay_s: float = 0.02,
    ) -> None:
        """Best-effort release of tracked ``0x30`` IOLIDs and ``0x31`` routines."""
        with self._lock:
            for lid in sorted(self._active_io_lids):
                with contextlib.suppress(Exception):
                    self.nissan_io_control(
                        lid,
                        NISSAN_IO_CONTROL_RETURN_TO_ECU,
                        b"",
                        check_conflict=False,
                        timeout_s=timeout_s,
                    )
            for rid in sorted(self._active_rids):
                self._stop_routine_with_retry(
                    rid,
                    timeout_s=timeout_s,
                    stop_retries=stop_retries,
                    stop_retry_delay_s=stop_retry_delay_s,
                )
            if return_default_session:
                with contextlib.suppress(Exception):
                    self.uds_request(0x10, b"\x81", timeout_s=timeout_s)
                    self._invalidate_session_cache()

    def _register_keepalive(self, loop: NissanKeepaliveLoop) -> None:
        with self._keepalives_lock:
            if loop not in self._keepalives:
                self._keepalives.append(loop)

    def _unregister_keepalive(self, loop: NissanKeepaliveLoop) -> None:
        with self._keepalives_lock:
            if loop in self._keepalives:
                self._keepalives.remove(loop)

    def _stop_attached_keepalives(self) -> None:
        with self._keepalives_lock:
            loops = list(self._keepalives)
            self._keepalives.clear()
        for loop in loops:
            with contextlib.suppress(Exception):
                loop.stop()

    def nissan_keepalive(
        self, *, interval_s: float = 1.5, timeout_s: float = 0.5
    ) -> NissanKeepaliveLoop:
        return NissanKeepaliveLoop(self, interval_s=interval_s, timeout_s=timeout_s)

    def nissan_procedure_guard(
        self,
        *,
        return_default_session: bool = False,
        timeout_s: float = 0.5,
    ) -> contextlib.AbstractContextManager[None]:
        return nissan_active_procedure_guard(
            self, return_default_session=return_default_session, timeout_s=timeout_s
        )


__all__ = [
    "NISSAN_IO_CONCURRENT_GROUP1_LIDS",
    "NISSAN_IO_CONTROL_RETURN_TO_ECU",
    "NISSAN_IO_CONTROL_SHORT_TERM",
    "NISSAN_IO_CONTROL_STATUS",
    "NISSAN_ROUTINE_POLL",
    "NISSAN_ROUTINE_START",
    "NISSAN_ROUTINE_STATUS_ABORTED",
    "NISSAN_ROUTINE_STATUS_COMPLETE",
    "NISSAN_ROUTINE_STATUS_IN_PROGRESS",
    "NISSAN_WORK_SUPPORT_VIN_LID",
    "NissanDiagnosticCapabilities",
    "NissanKeepaliveLoop",
    "_NissanNcsServicesMixin",
    "check_io_control_conflict",
    "decode_support_bitmap_bank",
    "nissan_active_procedure_guard",
]
