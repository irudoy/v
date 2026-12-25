"""Runtime endpoint classification for absent and current Launch Control layers."""

from functools import cache

import pytest
from romcore import rom_checksums

from patches import (
    build_rom,
    runtime_endpoints,
    runtime_targets,
)
from patches.map_switching import map_switching_compose

# Restored stock words that former fuel-path endpoints overwrote.
RESTORED_ENDPOINT_WORDS = (
    (0x000219DC, 0x000D6000),
    (0x00022914, 0xFFFF5D54),
    (0x00022960, 0xFFFF5D58),
    (0x000202E4, 0x000D60C0),
)


@cache
def target(rom):
    return runtime_targets.load_runtime_target(rom)


@cache
def built_image():
    return build_rom.build_image(target("JK08A").stock_image.data, source_name="JK08A stock").data


def closed(data):
    return bytes(rom_checksums.recalculate(bytearray(data), target("JK08A").checksum_layout))


def installed_rolling_layer(rom, configuration):
    """Stock bytes with the current Launch Control units, hooks and DIDs."""
    layout = target(rom).launch_control_layout
    data = bytearray(target(rom).stock_image.data)
    for unit in layout.assembly_units:
        data[unit.span.start : unit.span.end] = target(rom).launch_control_payloads[unit.key]
    for hook in layout.hooks:
        data[hook.address : hook.address + hook.width] = hook.replacement.to_bytes(
            hook.width, layout.byte_order
        )
    for item in layout.diagnostics:
        data[item.pointer_address : item.pointer_address + 4] = item.target.to_bytes(
            4, layout.byte_order
        )
    data[layout.configuration.start : layout.configuration.end] = configuration
    return bytes(data)


@pytest.mark.parametrize("rom", runtime_targets.RELOCATED_ROMS)
def test_a_relocated_rom_has_no_rolling_launch_endpoint(rom):
    assert target(rom).launch_control_layout is None


@cache
def map_only_image():
    """The JK08A stock image with the current Map Switching runtime alone."""
    current = target("JK08A")
    return map_switching_compose.compose(
        layout=current.map_layout,
        image=current.stock_image,
        blobs=current.map_payloads,
    ).data


def absent_state(source):
    """Classify the Launch Control layer of ``source``."""
    layout = target("JK08A").launch_control_layout
    payloads = {unit.key: b"" for unit in layout.assembly_units}
    return runtime_endpoints.require_coherent_rolling_endpoint(
        source, layout, payloads, "map only", "JK08A"
    )


def test_map_only_image_has_an_absent_rolling_layer():
    assert {address for address, _ in RESTORED_ENDPOINT_WORDS} == {
        item.address for item in target("JK08A").launch_control_layout.restored_words
    }
    assert absent_state(map_only_image()) == "absent"


@pytest.mark.parametrize("address,value", RESTORED_ENDPOINT_WORDS)
def test_absent_rolling_layer_refuses_each_leftover_endpoint_word(address, value):
    data = bytearray(map_only_image())
    data[address : address + 4] = value.to_bytes(4, "big")
    with pytest.raises(
        runtime_endpoints.EndpointError,
        match="partial or unknown Rolling Launch state",
    ):
        absent_state(bytes(data))


@pytest.mark.parametrize("rom", runtime_targets.EXACT_ROMS)
def test_corrupt_configuration_is_a_named_state_on_every_rom(rom):
    layout = target(rom).launch_control_layout
    corrupt = bytes([0xA5]) * layout.configuration.size
    source = installed_rolling_layer(rom, corrupt)
    with pytest.raises(
        runtime_endpoints.EndpointError,
        match="partial or unknown Rolling Launch state",
    ):
        runtime_endpoints.require_coherent_rolling_endpoint(
            source, layout, target(rom).launch_control_payloads, "corrupt", rom
        )


def test_current_layout_holds_the_derived_table_and_the_restored_words():
    """The current layer composes the efficiency table, keeps its removed
    spans erased in stock ROM, and restores the stock words of the removed fuel path."""
    current = target("JK08A")
    layout = current.launch_control_layout
    for span in (layout.efficiency, *layout.erased_rom_ranges):
        assert current.stock_image.data[span.start : span.end] == bytes([0xFF]) * span.size, (
            span.key
        )
    assert layout.restored_words
    for item in layout.restored_words:
        value = item.value.to_bytes(item.width, layout.byte_order)
        assert current.stock_image.data[item.address : item.address + item.width] == value


def test_configuration_record_accepts_current_and_rejects_other_states():
    current = target("JK08A")
    layout = current.launch_control_layout
    source = built_image()
    span = layout.configuration
    assert (
        runtime_endpoints.configuration_record(source, layout, "current")
        == source[span.start : span.end]
    )
    with pytest.raises(runtime_endpoints.EndpointError, match="unsupported Rolling Launch"):
        runtime_endpoints.configuration_record(source, layout, "schema-5-fixed-trim")


def test_current_runtime_refuses_each_leftover_restored_word():
    """A current image keeps the restored stock words untouched."""
    current = target("JK08A")
    clean = built_image()
    assert runtime_endpoints.classify_runtime(clean, current, "clean").rolling == "current"
    for address, value in RESTORED_ENDPOINT_WORDS:
        leftover = bytearray(clean)
        leftover[address : address + 4] = value.to_bytes(4, "big")
        with pytest.raises(runtime_endpoints.EndpointError, match="partial or unknown"):
            runtime_endpoints.classify_runtime(closed(leftover), current, hex(address))


def test_current_runtime_keeps_retired_and_removed_spans_erased():
    current = target("JK08A")
    layout = current.launch_control_layout
    for span in (*layout.retired_configuration_spans, *layout.erased_rom_ranges):
        source = bytearray(built_image())
        source[span.end - 1] = 0x00
        with pytest.raises(
            runtime_endpoints.EndpointError,
            match="partial or unknown Rolling Launch state",
        ):
            runtime_endpoints.classify_runtime(closed(source), current, span.key)


def test_current_endpoint_rejects_corrupted_efficiency_table():
    """require_coherent_rolling_endpoint validates E[0..40] structurally."""
    t = target("JK08A")
    built = bytearray(built_image())
    eff_start = t.launch_control_layout.efficiency.start
    # Corrupt E[0] != 1000 so EfficiencyTable.from_bytes fails validation.
    built[eff_start : eff_start + 2] = (999).to_bytes(2, "big")
    with pytest.raises(runtime_endpoints.EndpointError):
        runtime_endpoints.require_coherent_rolling_endpoint(
            bytes(built),
            t.launch_control_layout,
            t.launch_control_payloads,
            "corrupted-efficiency",
            "JK08A",
        )
