"""Offscreen PySide6 tests for ROM Workbench Live Edit (Dynamic RamTune) UI (#250)."""

from __future__ import annotations

import csv
from pathlib import Path
from unittest import mock

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from tools.can_dashboard import cli
from tools.can_dashboard.plugins.vq_hr.live_tuning import (
    VqLiveTuningTransport,
    default_session_key_for_fingerprint,
)
from tools.can_dashboard.qt_ui.dialogs.flash_dialog import FlashDialog
from tools.can_dashboard.qt_ui.rom import install_rom_plugin
from tools.can_dashboard.qt_ui.rom import plugin as rom_plugin_mod
from tools.can_dashboard.qt_ui.rom.widgets import (
    Rom2DWidgetCard,
    Rom3DWidgetCard,
    RomParamsWidgetCard,
)
from tools.can_dashboard.qt_ui.shell import DashboardMainWindow
from tools.can_dashboard.rom import default_definition_pack_path
from tools.can_dashboard.rom.live_tuning import (
    DEFAULT_POOL_BASE,
    LiveSyncState,
    LiveTuningError,
    LiveTuningManager,
    LiveTuningStatus,
    LiveTuningTransportProvider,
)
from tools.logs.live_tuning_protocol import (
    CAP_AXIS_MONO_CHECK,
    CAP_DUAL_MAF,
    CAP_MSCF_PRESENT,
    MAX_SLOTS,
    PROTOCOL_VERSION,
    READ_REGION_MS_LIMITERS,
    READ_REGION_POOL,
    READ_REGION_SCALARS,
    Status,
    UNLOCK_MODE_LOCK_KEEP_RAM,
    UNLOCK_MODE_UNLOCK,
    HelloPage0,
    HelloPage1,
    HelloPage2,
)

ROOT = Path(__file__).resolve().parents[3]


def _stock_rom_path(rom_label: str) -> Path:
    registry = ROOT / "rom-images/roms.csv"
    with registry.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row.get("rom") == rom_label:
                return registry.parent / row["path"]
    raise KeyError(rom_label)


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest-qt-rom-live-tuning"])
    return app


def _render_to_image(widget) -> QImage:
    widget.resize(max(420, widget.width()), max(260, widget.height()))
    img = QImage(widget.size(), QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    widget.render(painter, QPoint(0, 0))
    painter.end()
    return img


def _assert_rendered_non_blank(img: QImage) -> None:
    """Verify a rendered offscreen widget image has real multi-color painted pixels."""
    assert not img.isNull()
    w, h = img.width(), img.height()
    assert w > 0 and h > 0
    step_x = max(1, w // 48)
    step_y = max(1, h // 32)
    opaque_colors: set[int] = set()
    opaque_count = 0
    for y in range(0, h, step_y):
        for x in range(0, w, step_x):
            argb = img.pixel(x, y)
            if (argb >> 24) & 0xFF:
                opaque_count += 1
                opaque_colors.add(argb)
    assert opaque_count > 0, "rendered widget image is completely transparent/blank"
    assert len(opaque_colors) >= 3, (
        f"rendered widget image has only {len(opaque_colors)} opaque color(s); expected real painted content"
    )


class _SimulatedLiveTuningProvider:
    """In-memory ``LiveTuningTransportProvider`` simulating a vq_ramtune_v1 ECU."""

    def __init__(
        self,
        flash_bytes: bytes,
        *,
        fingerprint: int = 0x12345678,
        pool_size: int = 3008,
        pool_base: int = DEFAULT_POOL_BASE,
    ) -> None:
        self.flash = bytes(flash_bytes)
        self.fingerprint = fingerprint
        self.pool_size = pool_size
        self.pool_base = pool_base
        self.pool = bytearray(pool_size)
        self.scalars = bytearray(64)
        self.ms_limiters = bytearray(44)
        self._seed_scalars_from_flash()
        self.slots: dict[int, tuple[int, int, int, int, int]] = {}
        self.unlocked = False
        self.locked_keep_ram = False
        self.write_count = 0
        self.revert_count = 0
        self.read_count = 0

    def _seed_scalars_from_flash(self) -> None:
        self.scalars[:] = bytes(len(self.scalars))
        self.ms_limiters[:] = bytes(len(self.ms_limiters))
        direct_specs = (
            (0x00009284, 0x00, 2),
            (0x00008A27, 0x02, 1),
            (0x00009534, 0x04, 2),
            (0x00008C9E, 0x06, 1),
            (0x000084F6, 0x07, 1),
            (0x000094E8, 0x08, 2),
            (0x000091DA, 0x0A, 8),
        )
        for rom_addr, off, size in direct_specs:
            if rom_addr + size <= len(self.flash):
                self.scalars[off : off + size] = self.flash[rom_addr : rom_addr + size]
        if 0x0000934E + 8 <= len(self.flash):
            self.ms_limiters[0x00:0x08] = self.flash[0x0000934E : 0x0000934E + 8]
        if 0x0000942C + 2 <= len(self.flash):
            self.ms_limiters[0x18:0x1A] = self.flash[0x0000942C : 0x0000942C + 2]

    def simulate_ecu_reset(self) -> None:
        self.slots.clear()
        self.pool[:] = bytes(self.pool_size)
        self._seed_scalars_from_flash()
        self.unlocked = False
        self.locked_keep_ram = False

    def hello(self, page: int) -> HelloPage0 | HelloPage1 | HelloPage2:
        if page == 0:
            return HelloPage0(
                protocol_version=PROTOCOL_VERSION,
                pool_size=self.pool_size,
                locked=not self.unlocked,
                stream_active=False,
                resp_overrun=False,
                active_count=len(self.slots),
            )
        if page == 1:
            return HelloPage1(build_fingerprint=self.fingerprint)
        return HelloPage2(
            max_slots=MAX_SLOTS,
            scalar_count=9,
            cap_flags=CAP_MSCF_PRESENT | CAP_DUAL_MAF | CAP_AXIS_MONO_CHECK,
        )

    def unlock(self, key: int, mode: int = UNLOCK_MODE_UNLOCK) -> int:
        if key == 0:
            return Status.ERR_ARG
        if mode == UNLOCK_MODE_LOCK_KEEP_RAM:
            self.unlocked = False
            self.locked_keep_ram = True
            return Status.OK
        self.unlocked = True
        self.locked_keep_ram = False
        return Status.OK

    def revert_all(self) -> int:
        self.revert_count += 1
        self.slots.clear()
        self.pool[:] = bytes(self.pool_size)
        self._seed_scalars_from_flash()
        self.unlocked = False
        self.locked_keep_ram = False
        return Status.OK

    def map_slot(
        self,
        slot: int,
        rom_addr: int,
        pool_off: int,
        length: int,
        flags: int,
        initial_bytes: bytes | None = None,
    ) -> int:
        if not self.unlocked:
            return Status.ERR_LOCKED
        self.write_count += 1
        if initial_bytes is not None:
            self.pool[pool_off : pool_off + length] = initial_bytes
        else:
            self.pool[pool_off : pool_off + length] = self.flash[
                rom_addr : rom_addr + length
            ]
        prev_gen = self.slots[slot][4] if slot in self.slots else 0
        self.slots[slot] = (rom_addr, pool_off, length, flags, (prev_gen + 1) & 0xFF)
        return Status.OK

    def unmap_slot(self, slot: int) -> int:
        if not self.unlocked:
            return Status.ERR_LOCKED
        self.slots.pop(slot, None)
        return Status.OK

    def write_small(self, pool_off: int, data: bytes, seq: int) -> int:
        del seq
        if not self.unlocked:
            return Status.ERR_LOCKED
        self.write_count += 1
        self.pool[pool_off : pool_off + len(data)] = data
        return Status.OK

    def write_staging(self, slot: int, pool_off: int, data: bytes) -> int:
        del slot
        if not self.unlocked:
            return Status.ERR_LOCKED
        self.write_count += 1
        self.pool[pool_off : pool_off + len(data)] = data
        return Status.OK

    def write_ping_pong(self, slot: int, new_pool_off: int, data: bytes) -> int:
        if not self.unlocked:
            return Status.ERR_LOCKED
        self.write_count += 1
        self.pool[new_pool_off : new_pool_off + len(data)] = data
        rom_addr, _old_off, length, flags, gen = self.slots[slot]
        self.slots[slot] = (rom_addr, new_pool_off, length, flags, (gen + 1) & 0xFF)
        return Status.OK

    def scalar_set(self, scalar_id: int, sub_off: int, data: bytes, seq: int) -> int:
        del seq
        if not self.unlocked:
            return Status.ERR_LOCKED
        self.write_count += 1
        if scalar_id in (7, 8):
            base = 0x00 if scalar_id == 7 else 0x10
            off = base + sub_off
            self.ms_limiters[off : off + len(data)] = data
        else:
            shadow_offs = {0: 0x00, 1: 0x02, 2: 0x04, 3: 0x06, 4: 0x07, 5: 0x08, 6: 0x0A}
            off = shadow_offs[scalar_id] + sub_off
            self.scalars[off : off + len(data)] = data
        return Status.OK

    def scalar_revert(self, scalar_id: int) -> int:
        del scalar_id
        if not self.unlocked:
            return Status.ERR_LOCKED
        return Status.OK

    def read_bytes(self, region: int, offset: int, length: int) -> bytes:
        self.read_count += 1
        if region == READ_REGION_POOL:
            return bytes(self.pool[offset : offset + length])
        if region == READ_REGION_SCALARS:
            return bytes(self.scalars[offset : offset + length])
        if region == READ_REGION_MS_LIMITERS:
            return bytes(self.ms_limiters[offset : offset + length])
        raise ValueError(f"unsupported read region {region}")

    def discover_slots(self) -> list[tuple[int, int, int, int, int, int]]:
        return [
            (slot, rom_addr, self.pool_base + pool_off, length, flags, gen)
            for slot, (rom_addr, pool_off, length, flags, gen) in sorted(
                self.slots.items()
            )
        ]

    @staticmethod
    def default_session_key_for_fingerprint(fingerprint: int) -> int:
        return default_session_key_for_fingerprint(fingerprint)


def _make_window_with_jk08a(tmp_path: Path):
    plan = cli.parse_cli(
        [
            "--demo",
            "--no-auto-connect",
            "--no-log-file",
            "--settings",
            str(tmp_path / "settings.json"),
        ]
    )
    assert isinstance(plan, cli.LaunchDashboard)
    window = DashboardMainWindow(plan)
    plugin = getattr(window, "rom_plugin", None) or install_rom_plugin(window)
    pack_path = default_definition_pack_path()
    assert pack_path is not None
    plugin.load_definition_pack(pack_path, persist=False)
    session = plugin.open_rom(
        _stock_rom_path("JK08A"),
        persist=False,
        reveal_dock=False,
        interactive=False,
    )
    assert session.definition.live_tuning is not None
    provider = _SimulatedLiveTuningProvider(session.stock_bytes)
    assert isinstance(provider, LiveTuningTransportProvider)
    mgr = LiveTuningManager(session, provider, expected_fingerprint=provider.fingerprint)
    plugin.set_live_tuning_manager(mgr)
    return window, plugin, session, provider, mgr


def _pick_jk08a_tables(session):
    live_2d = next(
        t
        for t in session.definition.tables
        if t.is_2d
        and t.live_tuning is not None
        and t.live_tuning.is_live_tunable
        and session.active_scaling(t.id).is_writable
    )
    flash_2d = next(
        t
        for t in session.definition.tables
        if t.is_2d
        and (t.live_tuning is None or not t.live_tuning.is_live_tunable)
        and session.active_scaling(t.id).is_writable
    )
    live_3d = next(
        t
        for t in session.definition.tables
        if t.is_3d
        and t.live_tuning is not None
        and t.live_tuning.is_live_tunable
        and session.active_scaling(t.id).is_writable
    )
    live_scalar = next(
        t
        for t in session.definition.tables
        if t.is_1d
        and t.live_tuning is not None
        and t.live_tuning.capability == "direct_scalar"
        and session.active_scaling(t.id).is_writable
    )
    return live_2d, flash_2d, live_3d, live_scalar


def test_live_tuning_arm_syncs_2d_and_rejects_flash_only_with_zero_ecu_writes(
    qt_app, tmp_path
) -> None:
    window, plugin, session, provider, mgr = _make_window_with_jk08a(tmp_path)
    try:
        live_2d, flash_2d, live_3d, live_scalar = _pick_jk08a_tables(session)

        # Initial disarmed state: pill visible with LIVE: OFF and tree markers present.
        assert not plugin.live_status_pill.isHidden()
        assert plugin.live_status_pill.text() == "LIVE: OFF"
        assert "[LIVE]" in plugin.tree_dock._table_items[live_2d.id].text(0)
        assert "[FLASH]" in plugin.tree_dock._table_items[flash_2d.id].text(0)
        assert "Live Tuning: LIVE" in plugin.tree_dock._table_items[live_2d.id].toolTip(0)
        assert "FLASH-ONLY" in plugin.tree_dock._table_items[flash_2d.id].toolTip(0)

        # Open 2D (live + flash-only), 3D (live), and Parameters cards.
        spec_live_2d = plugin.open_table_widget(live_2d.id)
        spec_flash_2d = plugin.open_table_widget(flash_2d.id)
        spec_live_3d = plugin.open_table_widget(live_3d.id)
        spec_params = plugin.open_params_widget(category=live_scalar.category)
        assert (
            spec_live_2d is not None
            and spec_flash_2d is not None
            and spec_live_3d is not None
            and spec_params is not None
        )
        qt_app.processEvents()

        cards = window.workspace_area.canvas._cards
        card_live_2d = cards[spec_live_2d.id]
        card_flash_2d = cards[spec_flash_2d.id]
        card_live_3d = cards[spec_live_3d.id]
        card_params = cards[spec_params.id]
        assert isinstance(card_live_2d, Rom2DWidgetCard)
        assert isinstance(card_flash_2d, Rom2DWidgetCard)
        assert isinstance(card_live_3d, Rom3DWidgetCard)
        assert isinstance(card_params, RomParamsWidgetCard)

        assert not card_live_2d.live_sync_badge.isHidden()
        assert card_live_2d.live_sync_badge.text() == "LIVE"
        assert card_flash_2d.live_sync_badge.text() == "FLASH-ONLY"
        assert card_live_3d.live_sync_badge.text() == "LIVE"
        assert card_params._row_refs[live_scalar.id]["live_badge"].text() == "LIVE"

        # Arm Live Edit and verify topbar pill + ROM menu state.
        status = plugin.arm_live_tuning()
        qt_app.processEvents()
        assert status is not None and status.armed
        assert plugin.live_status_pill.text() == "LIVE: ARMED (0/16, 0/3008 B)"
        arm_action = window._menu_actions["rom.live.toggle_arm"]
        assert arm_action.isChecked()
        assert "Disarm" in arm_action.text()

        # Edit a cell on the live-tunable 2D table -> syncs to ECU RAM and shows SYNCED.
        sc_live = session.active_scaling(live_2d.id)
        orig_val = session.read_cell(live_2d.id, 0, 0)
        assert session.write_table_cells(
            live_2d.id, {(0, 0): orig_val + sc_live.fine_step()}, label="Live 2D test"
        )
        qt_app.processEvents()

        assert provider.write_count >= 2  # map_slot + write_small
        assert mgr.table_state(live_2d.id) == LiveSyncState.SYNCED
        assert card_live_2d.live_sync_badge.text() == "SYNCED"
        assert "[SYNCED]" in plugin.tree_dock._table_items[live_2d.id].text(0)
        assert plugin.live_status_pill.text() == (
            f"LIVE: ARMED (1/16, {live_2d.byte_length}/3008 B)"
        )

        # Render 2D table canvas (with 3px cell sync indicator) in dark and day themes.
        card_live_2d.view_toggle_btn.setChecked(True)
        for theme_name in ("dark", "day"):
            window.apply_theme_name(theme_name)
            qt_app.processEvents()
            _assert_rendered_non_blank(_render_to_image(card_live_2d))
            _assert_rendered_non_blank(_render_to_image(card_live_3d))

        # Edit a cell on the flash_only 2D table -> fail-closed FAILED with ZERO ECU writes.
        toasts: list[str] = []
        orig_push = window.toasts.push

        def _record_toast(msg: str, *args, **kwargs):
            toasts.append(msg)
            return orig_push(msg, *args, **kwargs)

        writes_before = provider.write_count
        sc_flash = session.active_scaling(flash_2d.id)
        orig_flash_val = session.read_cell(flash_2d.id, 0, 0)
        with mock.patch.object(window.toasts, "push", side_effect=_record_toast):
            assert session.write_table_cells(
                flash_2d.id,
                {(0, 0): orig_flash_val + sc_flash.fine_step()},
                label="Flash-only edit test",
            )
            qt_app.processEvents()

            assert provider.write_count == writes_before
            assert mgr.table_state(flash_2d.id) == LiveSyncState.FAILED
            assert card_flash_2d.live_sync_badge.text() == "FAILED"
            assert "[FAILED]" in plugin.tree_dock._table_items[flash_2d.id].text(0)
            assert "flash_only" in mgr.last_error
            assert "flash_only" in plugin.live_status_pill.toolTip()
            assert len([m for m in toasts if "flash_only" in m]) == 1

            # Repeating the same rejected edit still surfaces a fresh toast.
            assert session.write_table_cells(
                flash_2d.id,
                {(0, 0): orig_flash_val + 2 * sc_flash.fine_step()},
                label="Flash-only repeat test",
            )
            qt_app.processEvents()
            assert len([m for m in toasts if "flash_only" in m]) == 2
    finally:
        window.shutdown()
        window.close()
        qt_app.processEvents()


def test_live_tuning_disconnect_ecu_reset_auto_disarm_and_revert_all(
    qt_app, tmp_path
) -> None:
    window, plugin, session, provider, mgr = _make_window_with_jk08a(tmp_path)
    try:
        live_2d, _flash_2d, _live_3d, _live_scalar = _pick_jk08a_tables(session)
        spec_live_2d = plugin.open_table_widget(live_2d.id)
        assert spec_live_2d is not None
        qt_app.processEvents()
        card_live_2d = window.workspace_area.canvas._cards[spec_live_2d.id]
        assert isinstance(card_live_2d, Rom2DWidgetCard)

        plugin.arm_live_tuning()
        sc_live = session.active_scaling(live_2d.id)
        orig_val = session.read_cell(live_2d.id, 0, 0)
        assert session.write_table_cells(
            live_2d.id, {(0, 0): orig_val + sc_live.fine_step()}, label="Live edit"
        )
        qt_app.processEvents()
        assert mgr.armed
        assert card_live_2d.live_sync_badge.text() == "SYNCED"

        # CAN bus disconnect auto-disarms fail-closed and shows DIVERGED.
        window.controller._emit_bus_lifecycle("disconnected")
        qt_app.processEvents()
        assert not mgr.armed
        assert mgr.ram_diverged
        assert plugin.live_status_pill.text() == "LIVE: DIVERGED (DISARMED)"

        # Re-arm recovers existing active slot via discover_slots.
        plugin.arm_live_tuning()
        qt_app.processEvents()
        assert mgr.armed
        assert len(mgr.active_slots) == 1
        assert f"1/16, {live_2d.byte_length}/3008 B" in plugin.live_status_pill.text()

        # Transient telemetry stall while ECU still holds active session is ignored.
        window.controller._emit_bus_lifecycle("ecu_reset")
        qt_app.processEvents()
        assert mgr.armed
        assert len(mgr.active_slots) == 1

        # Actual ECU reset clears ECU RAM overlays, auto-disarms, and marks cells FAILED/DIVERGED.
        provider.simulate_ecu_reset()
        window.controller._emit_bus_lifecycle("ecu_reset")
        qt_app.processEvents()
        assert not mgr.armed
        assert mgr.ram_diverged
        assert mgr.active_slots == ()
        assert plugin.live_status_pill.text() == "LIVE: DIVERGED (DISARMED)"
        assert card_live_2d.live_sync_badge.text() == "FAILED"

        # Revert All resets ECU RAM, clears divergence, and restores LIVE badge.
        rev_status = plugin.live_revert_all()
        qt_app.processEvents()
        assert rev_status is not None
        assert provider.revert_count == 1
        assert not mgr.armed
        assert not mgr.ram_diverged
        assert plugin.live_status_pill.text() == "LIVE: OFF"
        assert card_live_2d.live_sync_badge.text() == "LIVE"
        assert "[LIVE]" in plugin.tree_dock._table_items[live_2d.id].text(0)
    finally:
        window.shutdown()
        window.close()
        qt_app.processEvents()


def test_live_tuning_lock_ram_verify_reconnect_and_commit_to_flash_handoff(
    qt_app, tmp_path
) -> None:
    window, plugin, session, provider, mgr = _make_window_with_jk08a(tmp_path)
    try:
        live_2d, _flash_2d, _live_3d, live_scalar = _pick_jk08a_tables(session)
        spec_params = plugin.open_params_widget(category=live_scalar.category)
        assert spec_params is not None
        qt_app.processEvents()
        card_params = window.workspace_area.canvas._cards[spec_params.id]
        assert isinstance(card_params, RomParamsWidgetCard)

        # Arm, edit a 2D table and a direct scalar parameter.
        # Demo telemetry reports 1-based selected_map=1 which must map to 0-based map_slot=0.
        if window.controller.model.selected_map == 1:
            assert plugin._current_telemetry_map_slot() == 0
        plugin.arm_live_tuning()
        if window.controller.model.selected_map == 1:
            assert mgr._active_map_slot == 0
        sc_2d = session.active_scaling(live_2d.id)
        assert session.write_table_cells(
            live_2d.id,
            {(0, 0): session.read_cell(live_2d.id, 0, 0) + sc_2d.fine_step()},
            label="2D edit",
        )
        sc_1d = session.active_scaling(live_scalar.id)
        assert session.write_table_cells(
            live_scalar.id,
            {(0, 0): session.read_cell(live_scalar.id, 0, 0) + sc_1d.fine_step()},
            label="Direct scalar edit",
        )
        qt_app.processEvents()
        assert card_params._row_refs[live_scalar.id]["live_badge"].text() == "SYNCED"

        # Readback verification succeeds against simulated ECU RAM.
        assert plugin.live_verify_readback() is True

        # Disarm with revert=False locks ECU RAM overlays in place.
        lock_status = plugin.disarm_live_tuning(revert=False)
        qt_app.processEvents()
        assert lock_status is not None and lock_status.locked_keep_ram
        assert plugin.live_status_pill.text() == "LIVE: LOCKED (RAM)"

        # Reconnect / Discover RAM slots recovers mapped slot.
        discovered = plugin.live_reconnect_sync()
        assert len(discovered) == 1
        assert discovered[0].rom_addr == live_2d.address

        # Re-arm and verify Commit to ROM / Flash... disarms Live Edit and passes active working bytes.
        plugin.arm_live_tuning()
        assert mgr.armed
        captured: list[FlashDialog] = []

        def _fake_exec(dlg_self: FlashDialog) -> int:
            captured.append(dlg_self)
            return int(FlashDialog.DialogCode.Rejected)

        with mock.patch.object(FlashDialog, "exec", _fake_exec):
            plugin.commit_live_to_rom_flash()
        qt_app.processEvents()

        assert not mgr.armed
        assert len(captured) == 1
        assert captured[0]._target_image == bytes(session.working)
    finally:
        window.shutdown()
        window.close()
        qt_app.processEvents()


def test_non_live_tuning_rom_hides_live_ui_and_disables_actions(
    qt_app, tmp_path
) -> None:
    plan = cli.parse_cli(
        [
            "--demo",
            "--no-auto-connect",
            "--no-log-file",
            "--settings",
            str(tmp_path / "settings.json"),
        ]
    )
    assert isinstance(plan, cli.LaunchDashboard)
    window = DashboardMainWindow(plan)
    plugin = getattr(window, "rom_plugin", None) or install_rom_plugin(window)
    try:
        pack_path = default_definition_pack_path()
        assert pack_path is not None
        plugin.load_definition_pack(pack_path, persist=False)
        session = plugin.open_rom(
            _stock_rom_path("1ME3B"),
            persist=False,
            reveal_dock=False,
            interactive=False,
        )
        qt_app.processEvents()

        assert session.definition.live_tuning is None
        assert plugin.live_tuning is None
        assert plugin.live_status_pill.isHidden()

        for item in plugin.tree_dock._table_items.values():
            txt = item.text(0)
            assert "[LIVE]" not in txt
            assert "[FLASH]" not in txt

        tbl_2d = next(t for t in session.definition.tables if t.is_2d)
        tbl_3d = next(t for t in session.definition.tables if t.is_3d)
        tbl_param = next(t for t in session.definition.tables if t.is_param)
        spec_2d = plugin.open_table_widget(tbl_2d.id)
        spec_3d = plugin.open_table_widget(tbl_3d.id)
        spec_params = plugin.open_params_widget(category=tbl_param.category)
        assert spec_2d is not None and spec_3d is not None and spec_params is not None
        qt_app.processEvents()

        cards = window.workspace_area.canvas._cards
        card_2d = cards[spec_2d.id]
        card_3d = cards[spec_3d.id]
        card_params = cards[spec_params.id]
        assert isinstance(card_2d, Rom2DWidgetCard)
        assert isinstance(card_3d, Rom3DWidgetCard)
        assert isinstance(card_params, RomParamsWidgetCard)
        assert card_2d.live_sync_badge.isHidden()
        assert card_3d.live_sync_badge.isHidden()
        assert len(card_params._row_refs) > 0
        assert all(
            ref["live_badge"].isHidden() for ref in card_params._row_refs.values()
        )

        for action_id in (
            "rom.live.toggle_arm",
            "rom.live.revert_all",
            "rom.live.verify",
            "rom.live.reconnect",
        ):
            assert not window._menu_actions[action_id].isEnabled()
    finally:
        window.shutdown()
        window.close()
        qt_app.processEvents()


def test_real_transport_rom_switch_close_and_exception_cleanup_zero_leaks(
    qt_app, tmp_path
) -> None:
    plan = cli.parse_cli(
        [
            "--demo",
            "--no-auto-connect",
            "--no-log-file",
            "--settings",
            str(tmp_path / "settings.json"),
        ]
    )
    assert isinstance(plan, cli.LaunchDashboard)
    window = DashboardMainWindow(plan)
    plugin = getattr(window, "rom_plugin", None) or install_rom_plugin(window)
    ctrl = window.controller
    try:
        pack_path = default_definition_pack_path()
        assert pack_path is not None
        plugin.load_definition_pack(pack_path, persist=False)

        # Seed 1-based telemetry map number (Map 3 -> 0-based slot 2) before opening JK08A
        # so initial active_map_slot propagates with correct 1-based -> 0-based conversion.
        ctrl.model._recorded_selected_map = 3

        # Opening JK08A creates a real VqLiveTuningTransport registered on controller.
        plugin.open_rom(
            _stock_rom_path("JK08A"),
            persist=False,
            reveal_dock=False,
            interactive=False,
        )
        jk08a_sid = plugin.session_manager.active_session_id
        assert jk08a_sid is not None
        assert isinstance(plugin._live_tuning_transport, VqLiveTuningTransport)
        assert plugin.live_tuning is not None
        assert plugin.live_tuning._active_map_slot == 2
        assert len(ctrl._lt_rx_listeners) == 1
        assert len(ctrl._bus_lifecycle_listeners) == 2

        old_mgr = plugin.live_tuning

        # Opening a second ROM (non-live-tuning JK00D) tears down the JK08A transport cleanly.
        plugin.open_rom(
            _stock_rom_path("JK00D"),
            persist=False,
            reveal_dock=False,
            interactive=False,
        )
        jk00d_sid = plugin.session_manager.active_session_id
        assert jk00d_sid is not None
        assert plugin.live_tuning is None
        assert len(ctrl._lt_rx_listeners) == 0
        assert len(ctrl._bus_lifecycle_listeners) == 1

        # Stale status from the previous ROM's manager must be ignored (no toast pushed).
        stale_toasts: list[str] = []
        with mock.patch.object(
            window.toasts, "push", side_effect=lambda m, *a, **kw: stale_toasts.append(m)
        ):
            plugin._apply_live_tuning_status(
                old_mgr, LiveTuningStatus(last_error="stale error from old ROM")
            )
            qt_app.processEvents()
        assert stale_toasts == []

        # Switching back to JK08A attaches a fresh real transport without leaking previous ones.
        plugin.switch_active_rom(jk08a_sid)
        assert isinstance(plugin._live_tuning_transport, VqLiveTuningTransport)
        assert len(ctrl._lt_rx_listeners) == 1
        assert len(ctrl._bus_lifecycle_listeners) == 2

        # Switching to JK00D and provoking a LiveTuningManager constructor error closes transport.
        plugin.switch_active_rom(jk00d_sid)
        assert len(ctrl._lt_rx_listeners) == 0
        assert len(ctrl._bus_lifecycle_listeners) == 1

        with mock.patch.object(
            rom_plugin_mod,
            "LiveTuningManager",
            side_effect=RuntimeError("synthetic manager init failure"),
        ):
            with pytest.raises(RuntimeError, match="synthetic manager init failure"):
                plugin.switch_active_rom(jk08a_sid)
        assert len(ctrl._lt_rx_listeners) == 0
        assert len(ctrl._bus_lifecycle_listeners) == 1

        # Re-open cleanly on JK08A, then close the ROM -> zero transport listeners remain.
        plugin.switch_active_rom(jk08a_sid)
        assert len(ctrl._lt_rx_listeners) == 1
        assert plugin.close_rom(jk08a_sid, interactive=False)
        assert len(ctrl._lt_rx_listeners) == 0
        assert len(ctrl._bus_lifecycle_listeners) == 1
    finally:
        window.shutdown()
        window.close()
        qt_app.processEvents()

    # After shutdown, ZERO live-tuning or bus lifecycle listeners remain on controller,
    # and late bridge emissions / slot calls are guarded by window.closed.
    assert len(ctrl._lt_rx_listeners) == 0
    assert len(ctrl._bus_lifecycle_listeners) == 0
    plugin._handle_bus_lifecycle_event("disconnected")
    plugin._apply_live_tuning_status(
        plugin._live_tuning, LiveTuningStatus(last_error="post-shutdown error")
    )


def test_interactive_live_tuning_exceptions_and_lock_keep_ram_failure_toasts(
    qt_app, tmp_path
) -> None:
    window, plugin, session, provider, mgr = _make_window_with_jk08a(tmp_path)
    toasts: list[str] = []
    orig_push = window.toasts.push

    def _record_toast(msg: str, *args, **kwargs):
        toasts.append(msg)
        return orig_push(msg, *args, **kwargs)

    try:
        live_2d, _flash_2d, _live_3d, _live_scalar = _pick_jk08a_tables(session)
        with mock.patch.object(window.toasts, "push", side_effect=_record_toast):
            # 1. arm_live_tuning(interactive=True) when transport raises TimeoutError -> 1 toast, no raise.
            toasts.clear()
            with mock.patch.object(
                provider, "hello", side_effect=TimeoutError("hello timed out")
            ):
                st = plugin.arm_live_tuning(interactive=True)
            qt_app.processEvents()
            assert st is not None and not st.armed
            assert len(toasts) == 1
            assert "hello timed out" in toasts[0]

            # 2. arm_live_tuning(interactive=True) when mgr.arm raises LiveTuningError directly.
            toasts.clear()
            with mock.patch.object(
                mgr, "arm", side_effect=LiveTuningError("direct arm error")
            ):
                st = plugin.arm_live_tuning(interactive=True)
            qt_app.processEvents()
            assert st is not None and not st.armed
            assert len(toasts) == 1
            assert "direct arm error" in toasts[0]

            # 3. Arm normally and edit a 2D table so readback / revert have active state.
            toasts.clear()
            st = plugin.arm_live_tuning(interactive=True)
            assert st is not None and st.armed
            sc_2d = session.active_scaling(live_2d.id)
            assert session.write_table_cells(
                live_2d.id,
                {(0, 0): session.read_cell(live_2d.id, 0, 0) + sc_2d.fine_step()},
                label="Interactive exception setup edit",
            )
            qt_app.processEvents()

            # 4. live_verify_readback(interactive=True) when read_bytes raises TimeoutError -> 1 toast, False.
            toasts.clear()
            with mock.patch.object(
                provider, "read_bytes", side_effect=TimeoutError("readback timeout")
            ):
                ok = plugin.live_verify_readback(interactive=True)
            qt_app.processEvents()
            assert ok is False
            assert len(toasts) == 1
            assert "readback timeout" in toasts[0]

            # 5. live_verify_readback(interactive=True) when readback_verify_all raises LiveTuningError.
            toasts.clear()
            with mock.patch.object(
                mgr,
                "readback_verify_all",
                side_effect=LiveTuningError("verify transport fault"),
            ):
                ok = plugin.live_verify_readback(interactive=True)
            qt_app.processEvents()
            assert ok is False
            assert len(toasts) == 1
            assert "verify transport fault" in toasts[0]

            # 6. live_reconnect_sync(interactive=True) when discover_slots raises TimeoutError -> (), 1 toast.
            toasts.clear()
            with mock.patch.object(
                provider, "discover_slots", side_effect=TimeoutError("discover timeout")
            ):
                slots = plugin.live_reconnect_sync(interactive=True)
            qt_app.processEvents()
            assert slots == ()
            assert len(toasts) == 1
            assert "discover timeout" in toasts[0]

            # 7. live_revert_all(interactive=True) when transport raises TimeoutError -> 1 toast, no raise.
            toasts.clear()
            with mock.patch.object(
                provider, "revert_all", side_effect=TimeoutError("revert timeout")
            ):
                rev_st = plugin.live_revert_all(interactive=True)
            qt_app.processEvents()
            assert rev_st is not None and not rev_st.armed
            assert len(toasts) == 1
            assert "revert timeout" in toasts[0]

            # 8. disarm_live_tuning when LOCK_KEEP_RAM fails -> NO contradicting "Live Edit disarmed" toast!
            assert plugin.arm_live_tuning(interactive=True) is not None
            assert mgr.armed
            toasts.clear()
            orig_unlock = provider.unlock

            def _fail_lock_keep_ram(key: int, mode: int = UNLOCK_MODE_UNLOCK) -> int:
                if mode == UNLOCK_MODE_LOCK_KEEP_RAM:
                    return Status.ERR_LOCKED
                return orig_unlock(key, mode)

            with mock.patch.object(provider, "unlock", side_effect=_fail_lock_keep_ram):
                dis_st = plugin.disarm_live_tuning(revert=False, interactive=True)
            qt_app.processEvents()
            assert dis_st is not None and not dis_st.armed and not dis_st.locked_keep_ram
            assert "LOCK_KEEP_RAM" in dis_st.last_error
            assert len(toasts) == 1
            assert "LOCK_KEEP_RAM" in toasts[0]
            assert not any("Live Edit disarmed" in m for m in toasts)

            # 9. commit_live_to_rom_flash when LOCK_KEEP_RAM fails -> surfaces clear warning before FlashDialog.
            assert plugin.arm_live_tuning(interactive=True) is not None
            assert mgr.armed
            toasts.clear()
            with (
                mock.patch.object(provider, "unlock", side_effect=_fail_lock_keep_ram),
                mock.patch.object(
                    FlashDialog, "exec", return_value=int(FlashDialog.DialogCode.Rejected)
                ),
            ):
                plugin.commit_live_to_rom_flash()
            qt_app.processEvents()
            assert not mgr.armed
            assert any("LOCK_KEEP_RAM" in m for m in toasts)
            assert any("Warning: ECU RAM lock failed before flashing" in m for m in toasts)
            assert not any("Live Edit disarmed" in m for m in toasts)
    finally:
        window.shutdown()
        window.close()
        qt_app.processEvents()


def test_flash_dialog_shows_conflict_banner_while_live_tuning_armed(
    qt_app, tmp_path
) -> None:
    window, plugin, _session, _provider, mgr = _make_window_with_jk08a(tmp_path)
    try:
        plugin.arm_live_tuning()
        qt_app.processEvents()
        assert mgr.armed

        banner_visible_when_armed: list[bool] = []
        banner_texts: list[str] = []
        banner_hidden_after_disconnect: list[bool] = []

        def _inspect_and_reject(dlg_self: FlashDialog) -> int:
            banner_visible_when_armed.append(not dlg_self._bus_banner.isHidden())
            banner_texts.append(dlg_self.bus_conflict_label.text())
            window._disconnect_live_bus_for_flashing()
            dlg_self._refresh_bus_conflict_banner()
            banner_hidden_after_disconnect.append(dlg_self._bus_banner.isHidden())
            return int(FlashDialog.DialogCode.Rejected)

        with mock.patch.object(FlashDialog, "exec", _inspect_and_reject):
            window.open_flash_dialog()
        qt_app.processEvents()

        assert banner_visible_when_armed == [True]
        assert len(banner_texts) == 1
        assert "active Live Edit session" in banner_texts[0]
        assert not mgr.armed
        assert banner_hidden_after_disconnect == [True]
    finally:
        window.shutdown()
        window.close()
        qt_app.processEvents()
