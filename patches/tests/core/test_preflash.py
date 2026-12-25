"""Preflash qualifies only a HEAD build of a green, clean commit."""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import replace
from functools import cache
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

import pytest
from romcore import rom_checksums

from patches import build_rom, preflash, runtime_targets
from patches.launch_control import launch_control as rolling_launch
from patches.live_tuning import live_tuning
from patches.map_switching import map_switching_cruise_free, map_switching_eeprom
from patches.rotational_idle import rotational_idle

COMMIT = "0123456789abcdef0123456789abcdef01234567"
FW_COMMIT = "1111111111111111111111111111111111111111"
VERIFIED_COMMIT = "2222222222222222222222222222222222222222"
RUN_URL = "https://github.com/nulz-org/vq/actions/runs/7"


@cache
def target(rom):
    return runtime_targets.load_runtime_target(rom)


@cache
def built(rom):
    return build_rom.build_image(target(rom).stock_image.data, source_name=f"{rom} stock").data


def edited(rom, data, edits):
    data = bytearray(data)
    for address, value in edits:
        data[address] ^= value
    return bytes(rom_checksums.recalculate(data, target(rom).checksum_layout))


def map_edits(rom):
    return [(family.canonical_address, 0x01) for family in target(rom).map_layout.families]


def test_builder_output_qualifies_with_no_calibration():
    report = preflash.check_image(built("JK08A"), "JK08A")
    assert (report.rom, report.runtime, report.calibration_bytes) == ("JK08A", "current", 0)
    assert report.stock_sha256 == hashlib.sha256(target("JK08A").stock_image.data).hexdigest()


@pytest.mark.parametrize(
    ("rom", "base", "runtime"),
    (
        ("JK08A", "build", "current"),
        ("JK00D", "build", "current"),
        ("JK08A", "stock", "absent"),
        ("1EK7A", "build", "current"),
        ("1EK7A", "stock", "absent"),
    ),
)
def test_calibrated_image_qualifies_when_it_rebuilds(rom, base, runtime):
    data = built(rom) if base == "build" else target(rom).stock_image.data
    report = preflash.check_image(edited(rom, data, map_edits(rom)), rom)
    assert report.runtime == runtime
    assert report.calibration_bytes == len(target(rom).map_layout.families)


@pytest.mark.parametrize("rom", ("JK08A", "JK00D", "1ME3B"))
def test_non_default_map_switching_settings_qualify(rom):
    profile = replace(
        build_rom.builtin_profile(rom),
        map_switching=map_switching_cruise_free.CruiseFreeConfig(
            flags=(
                map_switching_cruise_free.FLAG_ASCD_ENABLED
                | map_switching_cruise_free.FLAG_CRUISE_FREE_ENABLED
                | map_switching_cruise_free.FLAG_TACH_ALLOWED
            ),
            cancel_hold_ticks=15,
            menu_timeout_ticks=400,
        ),
        map_switching_eeprom=map_switching_eeprom.EepromPersistenceConfig(
            flags=0,
            write_delay_ticks=200,
            wip_timeout_ticks=15,
            max_retries_per_slot=3,
        ),
    )
    data = build_rom.build_image(
        target(rom).stock_image.data,
        rom=rom,
        profile=profile,
        source_name=f"{rom} stock",
    ).data
    report = preflash.check_image(data, rom)
    assert (report.rom, report.runtime, report.calibration_bytes) == (rom, "current", 0)


def test_non_default_rotational_idle_settings_qualify():
    profile = replace(
        build_rom.builtin_profile("JK08A"),
        rotational_idle=rotational_idle.Calibration(
            enabled_maps=0b11110,
            q_max=192,
            slots=(
                rotational_idle.SlotConfig(),
                rotational_idle.SlotConfig(
                    target_rpm_native=56,
                    air_add_native=150,
                    fixed_ign_cmd=98,
                ),
                rotational_idle.SlotConfig(
                    target_rpm_native=58,
                    air_add_native=210,
                    fixed_ign_cmd=100,
                ),
                rotational_idle.SlotConfig(
                    target_rpm_native=54,
                    air_add_native=260,
                    fixed_ign_cmd=102,
                ),
                rotational_idle.SlotConfig(
                    target_rpm_native=88,
                    air_add_native=300,
                    fixed_ign_cmd=96,
                ),
            ),
        ),
        rotational_idle_explicit=True,
    )
    data = build_rom.build_image(
        target("JK08A").stock_image.data,
        rom="JK08A",
        profile=profile,
        source_name="JK08A stock",
    ).data
    report = preflash.check_image(data, "JK08A")
    assert (report.rom, report.runtime, report.calibration_bytes) == ("JK08A", "current", 0)


def test_non_default_live_tuning_settings_and_calibration_qualify():
    profile = replace(
        build_rom.builtin_profile("JK08A"),
        live_tuning=live_tuning.default_jk08a_config(
            build_fingerprint=0x12345678,
            session_key=0xCAFEBABE,
        ),
        live_tuning_explicit=True,
    )
    built_img = build_rom.build_image(
        target("JK08A").stock_image.data,
        rom="JK08A",
        profile=profile,
        source_name="JK08A stock",
    ).data
    calibrated = edited("JK08A", built_img, map_edits("JK08A"))
    report = preflash.check_image(calibrated, "JK08A")
    assert (report.rom, report.runtime, report.calibration_bytes) == (
        "JK08A",
        "current",
        len(target("JK08A").map_layout.families),
    )
    assert "patches/tests/live_tuning/test_live_tuning.py" in preflash.TESTS


def test_pre_live_tuning_jk08a_image_is_refused_with_rebuild_guidance():
    from patches import runtime_endpoints

    jk08a = target("JK08A")
    base4 = runtime_endpoints.strip_live_tuning_endpoint(
        built("JK08A"),
        jk08a.live_tuning_layout,
        "current",
        jk08a.checksum_layout,
    )
    with pytest.raises(
        preflash.PreflashError,
        match=r"Live Tuning absent.*rebuild it at HEAD",
    ):
        preflash.check_image(base4, "JK08A")


def test_1me3b_non_default_live_tuning_settings_and_calibration_qualify():
    profile = replace(
        build_rom.builtin_profile("1ME3B"),
        live_tuning=live_tuning.default_1me3b_config(
            build_fingerprint=0x13572468,
            session_key=0x2468ACE0,
        ),
        live_tuning_explicit=True,
    )
    built_img = build_rom.build_image(
        target("1ME3B").stock_image.data,
        rom="1ME3B",
        profile=profile,
        source_name="1ME3B stock",
    ).data
    calibrated = edited("1ME3B", built_img, map_edits("1ME3B"))
    report = preflash.check_image(calibrated, "1ME3B")
    assert (report.rom, report.runtime, report.calibration_bytes) == (
        "1ME3B",
        "current",
        len(target("1ME3B").map_layout.families),
    )


def test_pre_live_tuning_1me3b_image_is_refused_with_rebuild_guidance():
    from patches import runtime_endpoints

    me3b = target("1ME3B")
    mscf_only = runtime_endpoints.strip_live_tuning_endpoint(
        built("1ME3B"),
        me3b.live_tuning_layout,
        "current",
        me3b.checksum_layout,
    )
    with pytest.raises(
        preflash.PreflashError,
        match=r"Live Tuning absent.*rebuild it at HEAD",
    ):
        preflash.check_image(mscf_only, "1ME3B")


def test_1me3b_tampered_ltcf_scalar_table_and_can_mailbox_are_refused():
    me3b = target("1ME3B")
    lt_layout = me3b.live_tuning_layout
    assert lt_layout is not None and lt_layout.can is not None
    base = built("1ME3B")

    # Tamper LTCF structural field (pool_size byte).
    bad_ltcf = edited("1ME3B", base, [(lt_layout.configuration.start + 9, 0x04)])
    with pytest.raises(preflash.PreflashError, match="Live Tuning state"):
        preflash.check_image(bad_ltcf, "1ME3B")

    # Tamper direct-scalar descriptor table (clear reject_zero flag on scalar_id 0).
    bad_tbl = edited("1ME3B", base, [(lt_layout.scalar_table.start + 7, 0x01)])
    with pytest.raises(preflash.PreflashError, match="Live Tuning state"):
        preflash.check_image(bad_tbl, "1ME3B")

    # Tamper standalone CAN RX mailbox 22 ROM record (make non-inactive).
    # Rejected both at the calibration-range boundary (pinned stock record) and
    # directly by runtime endpoint classification.
    from patches import runtime_endpoints

    bad_mb = edited("1ME3B", base, [(lt_layout.can.rx_mailbox_record_address, 0x04)])
    with pytest.raises(preflash.PreflashError, match="outside the calibration ranges"):
        preflash.check_image(bad_mb, "1ME3B")
    with pytest.raises(runtime_endpoints.EndpointError, match="Live Tuning state"):
        runtime_endpoints.classify_runtime(bad_mb, me3b, "bad-mb")


@pytest.mark.parametrize("hook_key", ("hcan1_sle1_vector", "main_loop_transport"))
def test_1me3b_mscf_only_tampered_standalone_can_hooks_are_refused(hook_key):
    """On a 1-layer MSCF-only 1ME3B image, standalone CAN hooks (0x000203A0 and
    0x0002E4D4) are not owned by any lower layer and must equal stock."""
    from patches import extract_calibration, runtime_endpoints

    me3b = target("1ME3B")
    lt_layout = me3b.live_tuning_layout
    assert lt_layout is not None and lt_layout.standalone_can
    mscf_only = runtime_endpoints.strip_live_tuning_endpoint(
        built("1ME3B"),
        lt_layout,
        "current",
        me3b.checksum_layout,
    )
    hook = lt_layout.hook_by_key[hook_key]
    tampered = bytearray(mscf_only)
    bogus = 0x00123456
    assert bogus not in (hook.stock, hook.replacement)
    tampered[hook.address : hook.address + 4] = bogus.to_bytes(4, "big")
    tampered_bytes = bytes(rom_checksums.recalculate(tampered, me3b.checksum_layout))
    with pytest.raises(runtime_endpoints.EndpointError, match="Live Tuning state"):
        runtime_endpoints.classify_runtime(tampered_bytes, me3b, hook_key)
    with pytest.raises(extract_calibration.ExtractionError, match="Live Tuning state"):
        extract_calibration.extract(tampered_bytes, rom="1ME3B")


def built_with(rom, **changes):
    profile = build_rom.builtin_profile(rom)
    profile = replace(profile, calibration=replace(profile.calibration, **changes))
    return build_rom.build_image(
        target(rom).stock_image.data, rom=rom, profile=profile, source_name=f"{rom} stock"
    ).data


def without_hold_actuator(monkeypatch):
    stock = target("JK08A")
    patched = replace(
        stock,
        launch_control_layout=replace(stock.launch_control_layout, hold_actuator=False),
    )
    load = runtime_targets.load_runtime_target
    monkeypatch.setattr(
        runtime_targets,
        "load_runtime_target",
        lambda rom: patched if rom == "JK08A" else load(rom),
    )


def test_hold_mode_maps_qualify_with_the_hold_actuator():
    assert target("JK08A").launch_control_layout.hold_actuator is True
    data = built_with("JK08A", stationary_enable_mask=0x05, rolling_enable_mask=0x05)
    assert preflash.check_image(data, "JK08A").runtime == "current"


def test_hold_mode_map_is_refused_without_a_hold_actuator(monkeypatch):
    data = built_with("JK08A", rolling_enable_mask=0x05)
    without_hold_actuator(monkeypatch)
    with pytest.raises(preflash.PreflashError, match=r"has no hold actuator"):
        preflash.check_image(data, "JK08A")


def test_disabled_launch_control_qualifies_without_a_hold_actuator(monkeypatch):
    data = built_with("JK08A", stationary_enable_mask=0x00, rolling_enable_mask=0x00)
    without_hold_actuator(monkeypatch)
    report = preflash.check_image(data, "JK08A")
    assert (report.rom, report.runtime) == ("JK08A", "current")


def trimmed_map_4():
    slots = (rolling_launch.Slot(rolling_ki=2),) * 3 + (
        rolling_launch.Slot(rolling_ki=2, stationary_trim=20, rolling_trim=20, floor_command=120),
        rolling_launch.Slot(),
    )
    return built_with(
        "JK08A",
        stationary_enable_mask=0x0E,
        rolling_enable_mask=0x0E,
        slots=slots,
    )


def test_trimmed_slot_qualifies_with_the_efficiency_of_the_image():
    data = trimmed_map_4()
    assert preflash.check_image(data, "JK08A").runtime == "current"


@pytest.mark.parametrize("field", ("efficiency", "table"))
def test_trim_efficiency_that_differs_from_the_image_is_refused(field):
    if field == "efficiency":
        # The low byte of E[20] in the efficiency table.
        edit = (target("JK08A").launch_control_layout.efficiency.start + 2 * 20 + 1, 0x01)
    else:
        # The F point of a trim of 20 APC counts.
        edit = (build_rom.TRIM_TABLE_ADDRESS + 7, 0x01)
    data = edited("JK08A", trimmed_map_4(), [edit])
    with pytest.raises(preflash.PreflashError, match="--refresh-launch-control"):
        preflash.check_image(data, "JK08A")


def test_efficiency_check_compares_the_whole_table_with_f():
    data = trimmed_map_4()
    extraction = cast("Any", SimpleNamespace(rolling=rolling_launch.Calibration()))
    preflash.require_trim_efficiency(data, target("JK08A"), extraction)
    span = target("JK08A").launch_control_layout.efficiency
    for word in (0, 1, 40):
        stale = bytearray(data)
        stale[span.start + 2 * word + 1] ^= 0x01
        with pytest.raises(
            preflash.PreflashError,
            match="trim efficiency table differs from the F table",
        ):
            preflash.require_trim_efficiency(bytes(stale), target("JK08A"), extraction)
    # An image without Rolling Launch settings carries no table to compare.
    preflash.require_trim_efficiency(
        bytes(stale), target("JK08A"), cast("Any", SimpleNamespace(rolling=None))
    )


def test_misfire_calibration_equal_to_the_marker_is_refused():
    address = rolling_launch.MISFIRE_CALIBRATION_ADDRESS
    stock = target("JK08A").stock_image.data[address]
    data = edited("JK08A", built("JK08A"), [(address, stock ^ rolling_launch.MISFIRE_MARKER)])
    with pytest.raises(preflash.PreflashError, match="misfire marker"):
        preflash.check_image(data, "JK08A")


def test_image_of_another_rom_is_refused():
    with pytest.raises(preflash.PreflashError, match="identity is JK00D, not JK08A"):
        preflash.check_image(built("JK00D"), "JK08A")


def test_change_outside_the_calibration_ranges_is_refused():
    with pytest.raises(preflash.PreflashError, match="outside the calibration ranges"):
        preflash.check_image(edited("JK08A", built("JK08A"), [(0x200, 0x01)]), "JK08A")


def test_invalid_checksum_is_refused():
    data = bytearray(edited("JK08A", built("JK08A"), map_edits("JK08A")))
    data[target("JK08A").map_layout.families[0].canonical_address] ^= 0x01
    with pytest.raises(preflash.PreflashError, match="checksum"):
        preflash.check_image(data, "JK08A")


def test_1ek7a_rebuilt_image_requires_its_exact_stock_prefix():
    data = bytearray(built("1EK7A"))
    assert data[0x6EFE:0x6F00] == bytes.fromhex("7c56")
    data[0x6EFE:0x6F00] = bytes.fromhex("73da")
    with pytest.raises(preflash.PreflashError, match=r"below 0x8200 differ from stock"):
        preflash.check_image(data, "1EK7A")


def test_damaged_runtime_payload_is_refused():
    unit = target("JK08A").map_layout.assembly_units[0]
    with pytest.raises(preflash.PreflashError):
        preflash.check_image(edited("JK08A", built("JK08A"), [(unit.span.start, 0x01)]), "JK08A")


def test_image_that_does_not_rebuild_is_refused(monkeypatch):
    original = preflash._rebuild

    def drift(stock, target, extraction):
        data, runtime = original(stock, target, extraction)
        data = bytearray(data)
        data[0x400] ^= 0x01
        return bytes(data), runtime

    monkeypatch.setattr(preflash, "_rebuild", drift)
    with pytest.raises(preflash.PreflashError, match="differs from its rebuild at 0x400"):
        preflash.check_image(built("JK08A"), "JK08A")


class Runner:
    """Answer the commands of preflash and record them in order."""

    def __init__(
        self,
        *,
        status="",
        head=COMMIT,
        fw_commit=COMMIT,
        runs=None,
        success_runs=None,
        ancestors=(),
        pytest=0,
        gate=0,
    ):
        self.status = status
        self.head = head
        self.fw_commit = fw_commit
        self.runs = runs
        self.success_runs = success_runs
        self.ancestors = set(ancestors)
        self.pytest_code = pytest
        self.gate_code = gate
        self.commands = []

    def _gh_run_list(self, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if "--status" in args:
            runs = [] if self.success_runs is None else self.success_runs
        elif self.runs is None:
            runs = [
                {
                    "databaseId": 7,
                    "status": "completed",
                    "conclusion": "success",
                    "url": RUN_URL,
                    "headSha": self.head,
                }
            ]
        else:
            runs = self.runs
        return subprocess.CompletedProcess(args, 0, json.dumps(runs), "")

    def __call__(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        capture_output: bool = False,
        text: bool = False,
        check: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        command = list(args)
        self.commands.append(command)
        if command[:2] == ["git", "status"]:
            return subprocess.CompletedProcess(command, 0, self.status, "")
        if command[:2] == ["git", "rev-parse"]:
            return subprocess.CompletedProcess(command, 0, self.head + "\n", "")
        if command[:2] == ["git", "log"]:
            return subprocess.CompletedProcess(command, 0, self.fw_commit + "\n", "")
        if command[:3] == ["git", "merge-base", "--is-ancestor"]:
            pair = (command[3], command[4])
            ok = pair[0] == pair[1] or pair in self.ancestors
            return subprocess.CompletedProcess(command, 0 if ok else 1, "", "")
        if command[:3] == ["gh", "run", "list"]:
            return self._gh_run_list(command)
        code = self.gate_code if command[0].endswith("run.sh") else self.pytest_code
        return subprocess.CompletedProcess(command, code, "", "")


def test_green_run_checks_exact_commit_first():
    runner = Runner()
    assert preflash.green_run(COMMIT, runner)["url"] == RUN_URL
    [command] = runner.commands
    assert command[command.index("--branch") + 1] == "master"
    assert command[command.index("--commit") + 1] == COMMIT
    assert command[command.index("--workflow") + 1] == "Verify"


def test_green_run_accepts_descendant_commit_covering_firmware_commit():
    runner = Runner(
        head=COMMIT,
        fw_commit=FW_COMMIT,
        runs=[],
        success_runs=[
            {
                "databaseId": 9,
                "status": "completed",
                "conclusion": "success",
                "url": RUN_URL,
                "headSha": VERIFIED_COMMIT,
            }
        ],
        ancestors={(FW_COMMIT, VERIFIED_COMMIT), (VERIFIED_COMMIT, COMMIT)},
    )
    run = preflash.green_run(FW_COMMIT, runner, head=COMMIT)
    assert run["databaseId"] == 9
    assert run["headSha"] == VERIFIED_COMMIT


def test_green_run_rejects_older_success_predating_firmware_commit():
    older = "9999999999999999999999999999999999999999"
    runner = Runner(
        head=COMMIT,
        fw_commit=FW_COMMIT,
        runs=[],
        success_runs=[
            {
                "databaseId": 5,
                "status": "completed",
                "conclusion": "success",
                "url": RUN_URL,
                "headSha": older,
            }
        ],
        ancestors={(older, FW_COMMIT), (older, COMMIT)},
    )
    with pytest.raises(preflash.PreflashError, match="has no green Verify run"):
        preflash.green_run(FW_COMMIT, runner, head=COMMIT)


@pytest.mark.parametrize(
    ("runs", "message"),
    (
        ([], "has no green Verify run"),
        (
            [{"databaseId": 7, "status": "in_progress", "conclusion": "", "url": RUN_URL}],
            "has not finished",
        ),
        (
            [{"databaseId": 7, "status": "completed", "conclusion": "failure", "url": RUN_URL}],
            "concluded failure",
        ),
        (
            [{"databaseId": 7, "status": "completed", "conclusion": "cancelled", "url": RUN_URL}],
            "concluded cancelled",
        ),
    ),
)
def test_commit_without_a_green_run_is_refused(runs, message):
    with pytest.raises(preflash.PreflashError, match=message):
        preflash.green_run(COMMIT, Runner(runs=runs))


def test_any_green_run_of_the_commit_qualifies_it():
    runs = [
        {"databaseId": 8, "status": "completed", "conclusion": "failure", "url": "failed"},
        {"databaseId": 7, "status": "completed", "conclusion": "success", "url": RUN_URL},
    ]
    assert preflash.green_run(COMMIT, Runner(runs=runs))["databaseId"] == 7


def test_green_run_rejects_pull_request_event_runs():
    pr_run = {
        "databaseId": 10,
        "status": "completed",
        "conclusion": "success",
        "event": "pull_request",
        "url": RUN_URL,
        "headSha": COMMIT,
    }
    with pytest.raises(preflash.PreflashError, match="has no green Verify run"):
        preflash.green_run(COMMIT, Runner(runs=[pr_run]))
    runner = Runner(
        head=COMMIT,
        fw_commit=FW_COMMIT,
        runs=[],
        success_runs=[{**pr_run, "headSha": VERIFIED_COMMIT}],
        ancestors={(FW_COMMIT, VERIFIED_COMMIT), (VERIFIED_COMMIT, COMMIT)},
    )
    with pytest.raises(preflash.PreflashError, match="has no green Verify run"):
        preflash.green_run(FW_COMMIT, runner, head=COMMIT)


def test_dirty_firmware_worktree_is_refused():
    runner = Runner(status=" M patches/build_rom.py\n")
    with pytest.raises(preflash.PreflashError, match="tracked firmware files differ from HEAD"):
        preflash.firmware_commit(runner)
    status_cmd = runner.commands[0]
    assert status_cmd[:4] == ["git", "status", "--porcelain", "--untracked-files=no"]
    assert tuple(status_cmd[5:]) == preflash.FIRMWARE_PATHS
    assert {
        "defs/telemetry/",
        "defs/rom-supersessions.toml",
        "defs/registries/vq37-native-fuel-cut.toml",
        "tools/romcore/",
        "tools/protocols/",
        "tools/rom_supersessions.py",
    } <= set(preflash.FIRMWARE_PATHS)


@pytest.fixture
def image(tmp_path):
    path = tmp_path / "JK08A-built.bin"
    path.write_bytes(built("JK08A"))
    return path


def test_default_preflash_skips_duplicate_local_gates_when_ci_is_green(image, capsys):
    runner = Runner(head=COMMIT, fw_commit=FW_COMMIT)
    assert preflash.main([str(image), "--rom", "JK08A"], runner) == 0
    assert [cmd[:2] for cmd in runner.commands] == [
        ["git", "status"],
        ["git", "rev-parse"],
        ["git", "log"],
        ["gh", "run"],
    ]
    image_sha256 = hashlib.sha256(built("JK08A")).hexdigest()
    final = capsys.readouterr().out.splitlines()[-1]
    assert final.startswith(f"PREFLASH status=PASS rom=JK08A image_sha256={image_sha256} ")
    assert final.endswith(f" commit={FW_COMMIT} ci_run={RUN_URL}")


def test_image_only_preflash_runs_no_git_or_ci_command(image, capsys):
    runner = Runner()
    assert preflash.main([str(image), "--rom", "JK08A", "--image-only"], runner) == 0
    assert runner.commands == []
    final = capsys.readouterr().out.splitlines()[-1]
    assert final.endswith(" mode=image-only")


def test_local_gates_flag_runs_the_rom_tests_then_the_rom_gate(image, capsys):
    runner = Runner()
    assert (
        preflash.main(
            [str(image), "--rom", "JK08A", "--local-gates", "--pytest", "uv run pytest"],
            runner,
        )
        == 0
    )
    tests, gate = runner.commands[4:]
    assert tests[:4] == ["uv", "run", "pytest", "-q"]
    assert tests[tests.index("--rom") + 1] == "JK08A" and set(preflash.TESTS) <= set(tests)
    assert gate == [str(preflash.GATE), "--rom", "JK08A"]
    image_sha256 = hashlib.sha256(built("JK08A")).hexdigest()
    final = capsys.readouterr().out.splitlines()[-1]
    assert final.startswith(f"PREFLASH status=PASS rom=JK08A image_sha256={image_sha256} ")
    assert final.endswith(f" commit={COMMIT} ci_run={RUN_URL}")


@pytest.mark.parametrize(
    ("argv_extra", "answers", "executed"),
    (
        ([], {"runs": []}, 4),
        (["--local-gates"], {"pytest": 1}, 5),
        (["--local-gates"], {"gate": 1}, 6),
    ),
)
def test_refusal_stops_the_qualification(image, capsys, argv_extra, answers, executed):
    runner = Runner(**answers)
    assert preflash.main([str(image), "--rom", "JK08A", *argv_extra], runner) == 1
    assert len(runner.commands) == executed
    assert "PREFLASH status=REFUSE rom=JK08A" in capsys.readouterr().err


def test_refused_image_runs_no_command(tmp_path, capsys):
    path = tmp_path / "JK00D-built.bin"
    path.write_bytes(built("JK00D"))
    runner = Runner()
    assert preflash.main([str(path), "--rom", "JK08A"], runner) == 1
    assert runner.commands == []
    assert "identity is JK00D" in capsys.readouterr().err


def test_auto_rom_selector_is_not_accepted(image):
    with pytest.raises(SystemExit) as error:
        preflash.main([str(image), "--rom", "auto"], Runner())
    assert error.value.code == 2


def test_every_configured_preflash_test_path_exists():
    for relative in preflash.TESTS:
        assert (preflash.ROOT / relative).is_file(), f"missing preflash test path: {relative}"
