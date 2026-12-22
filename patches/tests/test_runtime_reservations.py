from dataclasses import replace
from types import SimpleNamespace

import pytest

from patches import jk08a_runtime_reservations as reservations
from patches.launch_control import launch_control_layout


@pytest.fixture
def ledger():
    return reservations.load_ledger()


def _require_both_state_spans(actual):
    assert sorted(
        (item.span.start, item.span.end)
        for item in actual.active_ram
        if item.owner == "rolling_launch"
    ) == [
        (0xFFFF5D40, 0xFFFF5D6C),
        (0xFFFF6100, 0xFFFF6120),
        (0xFFFF6120, 0xFFFF6140),
    ]
    reservations.validate_ledger(
        replace(
            actual,
            active_ram=tuple(reversed(actual.active_ram)),
            future_ram=tuple(reversed(actual.future_ram)),
            future_rom=tuple(reversed(actual.future_rom)),
        )
    )


def test_abi_only_ledger_checks_both_rolling_launch_state_spans(monkeypatch):
    layout = launch_control_layout.load_layout()
    monkeypatch.setattr(
        reservations.launch_control_layout,
        "load_layout",
        lambda: replace(layout, payloads_ready=False),
    )

    def no_composition():
        pytest.fail("an ABI-only layout has no complete executable composition")

    monkeypatch.setattr(reservations.can_telemetry_compose, "compose", no_composition)
    _require_both_state_spans(reservations.load_ledger())


def test_ready_ledger_inspects_the_complete_composition(monkeypatch):
    assert launch_control_layout.load_layout().payloads_ready
    compose = reservations.can_telemetry_compose.compose
    calls = []

    def counted():
        calls.append(None)
        return compose()

    monkeypatch.setattr(reservations.can_telemetry_compose, "compose", counted)
    _require_both_state_spans(reservations.load_ledger())
    assert calls


@pytest.mark.parametrize("kind", ("active_ram", "future_rom", "future_ram"))
@pytest.mark.parametrize("owner", sorted(reservations.OWNERS))
def test_each_reservation_group_requires_every_owner(ledger, kind, owner):
    rows = tuple(item for item in getattr(ledger, kind) if item.owner != owner)
    with pytest.raises(ValueError, match="every runtime"):
        reservations.validate_ledger(replace(ledger, **{kind: rows}))


def test_active_state_cannot_omit_the_extension(ledger):
    rows = tuple(item for item in ledger.active_ram if item.span.start != 0xFFFF6100)
    with pytest.raises(ValueError, match="rolling_launch: active RAM differs"):
        reservations.validate_ledger(replace(ledger, active_ram=rows))


def test_same_owner_active_and_future_spans_cannot_overlap(ledger):
    rows = tuple(
        replace(item, span=replace(item.span, start=0xFFFF6130))
        if item.span.start == 0xFFFF6140
        else item
        for item in ledger.future_ram
    )
    with pytest.raises(ValueError, match="all RAM: rolling_launch overlaps rolling_launch"):
        reservations.validate_ledger(replace(ledger, future_ram=rows))


def test_ram_reserve_must_stay_inside_proven_free_space(ledger):
    rows = tuple(
        replace(item, span=replace(item.span, end=0xFFFF7001))
        if item.span.end == 0xFFFF7000
        else item
        for item in ledger.future_ram
    )
    with pytest.raises(ValueError, match="RAM lies outside the free range"):
        reservations.validate_ledger(replace(ledger, future_ram=rows))


def test_live_tuning_rom_reserve_cannot_drift_from_layout(ledger):
    rows = tuple(
        replace(item, span=replace(item.span, start=0x000DB010))
        if item.owner == "live_tuning"
        else item
        for item in ledger.future_rom
    )
    with pytest.raises(ValueError, match="Live Tuning ROM reserve differs"):
        reservations.validate_ledger(replace(ledger, future_rom=rows))


def test_live_tuning_claimed_rom_blocks_overlapping_future_reserve(ledger):
    rows = tuple(
        replace(item, span=replace(item.span, start=0x000DA000, end=0x000DA100))
        if item.owner == "rolling_launch"
        else item
        for item in ledger.future_rom
    )
    with pytest.raises(ValueError, match="ROM reserve overlaps active write"):
        reservations.validate_ledger(replace(ledger, future_rom=rows))


def test_additional_can_rom_span_cannot_hide_behind_the_declared_reserve(ledger):
    original = next(item for item in ledger.future_rom if item.owner == "can_telemetry")
    extra = replace(original, span=replace(original.span, start=0xD6000, end=0xD6010))
    with pytest.raises(ValueError, match="CAN telemetry ROM reserve differs"):
        reservations.validate_ledger(replace(ledger, future_rom=(extra, *ledger.future_rom)))


@pytest.mark.parametrize(
    "start,end,message",
    (
        (0, 4, "ROM reserve lies outside free ROM"),
        (0xD9E80, 0xDA000, "ROM reserve overlaps active write"),
    ),
)
def test_abi_only_layout_still_checks_rom_bounds_and_writes(ledger, start, end, message):
    rows = tuple(
        replace(item, span=replace(item.span, start=start, end=end))
        if item.owner == "rolling_launch"
        else item
        for item in ledger.future_rom
    )
    with pytest.raises(ValueError, match=message):
        reservations.validate_ledger(replace(ledger, future_rom=rows))


def test_abi_only_layout_still_excludes_checksum_bytes(ledger, monkeypatch):
    monkeypatch.setattr(reservations.checksums, "checksum_byte_offsets", lambda: (0xD9F00,))
    with pytest.raises(ValueError, match="ROM reserve overlaps a checksum"):
        reservations.validate_ledger(ledger)


@pytest.mark.parametrize("erased", (True, False))
def test_ready_layout_still_checks_the_complete_composition(ledger, monkeypatch, erased):
    layout = replace(launch_control_layout.load_layout(), payloads_ready=True)
    monkeypatch.setattr(reservations.launch_control_layout, "load_layout", lambda: layout)
    data = bytearray(b"\xff" * 0x100000)
    if not erased:
        data[ledger.future_rom[0].span.start] = 0
    calls = []

    def ri_composition(*_args, **_kwargs):
        calls.append("rotational_idle")
        return SimpleNamespace(data=b"\xff" * 0x100000)

    def lt_composition(*_args, **_kwargs):
        calls.append("live_tuning")
        return SimpleNamespace(data=data)

    monkeypatch.setattr(reservations.rotational_idle_compose, "compose", ri_composition)
    monkeypatch.setattr(reservations.live_tuning_compose, "compose", lt_composition)
    if erased:
        reservations.validate_ledger(ledger)
    else:
        with pytest.raises(ValueError, match="ROM reserve is not erased"):
            reservations.validate_ledger(ledger)
    assert calls == ["rotational_idle", "live_tuning"]
