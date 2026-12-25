"""Reject stock HCAN1 and diagnostic ID collisions before image output (v3)."""

from dataclasses import replace

import pytest
from romcore import rom_checksums

from patches import build_rom, runtime_targets
from patches.can_telemetry import can_telemetry, can_telemetry_compose


def build(target, can_id, *, enabled=True):
    profile = replace(
        build_rom.builtin_profile(target.family),
        telemetry=can_telemetry.Configuration(enabled=enabled, can_id=can_id),
    )
    return build_rom.build_image(target.stock_image.data, rom=target.rom, profile=profile)


@pytest.fixture(scope="module")
def jk08a_target():
    return runtime_targets.load_runtime_target("JK08A")


@pytest.mark.parametrize(
    "role,can_id,mailbox",
    (("frame2", 0x180, 7), ("frame9", 0x177, 8), ("control", 0x171, 8)),
)
def test_builder_rejects_stock_transmit_id(jk08a_target, role, can_id, mailbox):
    with pytest.raises(build_rom.BuildError) as caught:
        build(jk08a_target, can_id)
    assert f"telemetry {role} CAN ID" in str(caught.value)
    assert f"stock HCAN1 mailbox {mailbox} (TX," in str(caught.value)


def test_highest_permitted_base_id_builds(jk08a_target):
    result = build(jk08a_target, 0x6F0)
    assert result.profile.telemetry.can_id == 0x6F0
    assert result.profile.telemetry.control_can_id == 0x6FF
    assert rom_checksums.verify(result.data, jk08a_target.checksum_layout).valid
    assert jk08a_target.telemetry_layout.control_mailbox == 31


@pytest.mark.parametrize("can_id", (0x6F1, 0x700))
def test_builder_rejects_base_ids_above_0x6f0(jk08a_target, can_id):
    with pytest.raises(build_rom.BuildError):
        build(jk08a_target, can_id)


@pytest.mark.parametrize(
    "role,offset,identifier,mailbox,direction",
    (
        ("frame0", 0, 0x245, 16, "RX"),
        ("frame9", 9, 0x245, 16, "RX"),
        ("control", 0x0F, 0x551, 4, "TX"),
    ),
)
def test_receive_and_tx_records_reject_all_v3_ids(
    jk08a_target, role, offset, identifier, mailbox, direction
):
    with pytest.raises(build_rom.BuildError) as caught:
        build(jk08a_target, identifier - offset)
    assert f"telemetry {role} CAN ID {identifier:#05x}" in str(caught.value)
    assert f"stock HCAN1 mailbox {mailbox} ({direction}," in str(caught.value)


@pytest.mark.slow
def test_inactive_ids_are_image_local_within_an_exact_code_family():
    result = build(runtime_targets.load_runtime_target("JK00A"), 0x220)
    assert result.profile.telemetry.can_id == 0x220
    with pytest.raises(build_rom.BuildError, match="stock HCAN1 mailbox 1"):
        build(runtime_targets.load_runtime_target("JK08A"), 0x239)


@pytest.mark.parametrize("can_id", (0x177, 0x171))
def test_disabled_startup_does_not_allow_a_later_collision(jk08a_target, can_id):
    with pytest.raises(build_rom.BuildError, match="stock HCAN1 mailbox 8"):
        build(jk08a_target, can_id, enabled=False)


@pytest.fixture(scope="module")
def canonical_base():
    return can_telemetry_compose.build_base_composition()


@pytest.mark.parametrize("can_id", (0x177, 0x171))
@pytest.mark.parametrize("encoded", (False, True))
def test_composition_checks_model_and_encoded_configuration(canonical_base, can_id, encoded):
    configuration = can_telemetry.Configuration(can_id=can_id)
    if encoded:
        configuration = configuration.to_bytes()
    with pytest.raises(ValueError, match="stock HCAN1 mailbox 8"):
        can_telemetry_compose.compose(base=canonical_base, configuration=configuration)


def test_unreviewed_layout_and_record_type_fail_closed(jk08a_target):
    layout = jk08a_target.telemetry_layout
    with pytest.raises(ValueError, match="format has not been reviewed"):
        can_telemetry_compose._validated_configuration(
            None, layout=replace(layout, rom="UNREVIEWED"), base=jk08a_target.stock_image.data
        )
    source = bytearray(jk08a_target.stock_image.data)
    source[layout.mailbox_record_address - 25 * 4] = 0xA3
    with pytest.raises(ValueError, match="unreviewed stock HCAN1 record type"):
        can_telemetry_compose._validated_configuration(None, layout=layout, base=bytes(source))
