"""Read-only manifest gates retain independent GNU reconstruction and locks."""

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

TOOL_DIR = Path(__file__).resolve().parents[1] / "sh-elf-run"
sys.path.insert(0, str(TOOL_DIR))
import generate_runtime_targets as generator

CONTENT = '# payload fixture\nschema_version = 1\n[units]\nentry = "0009000b"\n'


@pytest.fixture(params=["runtime", "telemetry", "rolling"])
def manifest(request, tmp_path, monkeypatch):
    path = tmp_path / "payloads.toml"
    calls = []
    if request.param == "telemetry":
        monkeypatch.setattr(generator.can_telemetry_assembly, "DEFAULT_PAYLOADS", path)
        monkeypatch.setattr(
            generator, "build_telemetry", lambda: calls.append("telemetry") or CONTENT
        )
        monkeypatch.setattr(generator, "build_rolling", lambda: pytest.fail("wrong payload family"))
        monkeypatch.setattr(
            generator, "build_locks", lambda rom: pytest.fail("wrong payload family")
        )
        flags = ["--telemetry"]
    elif request.param == "rolling":
        monkeypatch.setattr(generator.launch_control_assembly, "DEFAULT_PAYLOADS", path)
        monkeypatch.setattr(generator, "build_rolling", lambda: calls.append("rolling") or CONTENT)
        monkeypatch.setattr(
            generator, "build_telemetry", lambda: pytest.fail("wrong payload family")
        )
        monkeypatch.setattr(
            generator, "build_locks", lambda rom: pytest.fail("wrong payload family")
        )
        flags = ["--rolling"]
    else:
        monkeypatch.setattr(generator.runtime_targets, "DEFAULT_PAYLOADS", path)
        monkeypatch.setattr(generator.runtime_targets, "RELOCATED_ROMS", ("FIRST", "SECOND"))
        monkeypatch.setattr(generator, "build_locks", lambda rom: calls.append(rom) or rom)
        monkeypatch.setattr(
            generator, "render", lambda locks: CONTENT if locks == ["FIRST", "SECOND"] else ""
        )
        monkeypatch.setattr(
            generator, "build_telemetry", lambda: pytest.fail("wrong payload family")
        )
        monkeypatch.setattr(generator, "build_rolling", lambda: pytest.fail("wrong payload family"))
        flags = []
    return path, flags, calls


def test_exact_manifest_passes_without_writing(manifest, capsys):
    path, flags, calls = manifest
    path.write_bytes(CONTENT.encode())
    before = path.stat().st_mtime_ns
    assert generator.main([*flags, "--check"]) == 0
    assert path.read_bytes() == CONTENT.encode()
    assert path.stat().st_mtime_ns == before
    assert calls == (
        ["telemetry"]
        if "--telemetry" in flags
        else ["rolling"]
        if "--rolling" in flags
        else ["FIRST", "SECOND"]
    )
    assert "status=PASS" in capsys.readouterr().out


@pytest.mark.parametrize(
    "content",
    [
        CONTENT.replace("0009000b", "000b0009").encode(),
        CONTENT.replace("\n", "\r\n").encode(),
        CONTENT.replace("\n", "\r").encode(),
        CONTENT.encode() + b"\n",
        CONTENT.encode()[:-1],
        b"\xff" + CONTENT.encode(),
    ],
)
def test_different_bytes_fail_without_replacement(manifest, content, capsys):
    path, flags, _ = manifest
    path.write_bytes(content)
    before = path.stat().st_mtime_ns
    with pytest.raises(SystemExit) as error:
        generator.main([*flags, "--check"])
    assert error.value.code == 2
    assert path.read_bytes() == content
    assert path.stat().st_mtime_ns == before
    captured = capsys.readouterr()
    assert "status=PASS" not in captured.out
    assert "generated payloads differ" in captured.err


def test_missing_manifest_is_refused_without_creation(manifest, capsys):
    path, flags, _ = manifest
    with pytest.raises(SystemExit) as error:
        generator.main([*flags, "--check"])
    assert error.value.code == 2
    assert not path.exists()
    assert "status=PASS" not in capsys.readouterr().out


def test_explicit_output_is_compared_instead_of_default(manifest, tmp_path):
    default, flags, _ = manifest
    default.write_bytes(b"unrelated\n")
    output = tmp_path / "explicit.toml"
    output.write_bytes(CONTENT.encode())
    assert generator.main([*flags, "--output", str(output), "--check"]) == 0
    assert default.read_bytes() == b"unrelated\n"


def test_generation_writes_the_same_bytes(manifest):
    path, flags, _ = manifest
    assert generator.main(flags) == 0
    assert path.read_bytes() == CONTENT.encode()
    assert generator.main([*flags, "--check"]) == 0


def test_reconstruction_failure_cannot_publish_or_replace_output(manifest, monkeypatch, capsys):
    path, flags, _ = manifest
    path.write_bytes(b"previous\n")

    def fail(*args):
        raise generator.verify_map_switching.VerificationError("GNU assembly failure")

    monkeypatch.setattr(
        generator,
        "build_telemetry"
        if "--telemetry" in flags
        else "build_rolling"
        if "--rolling" in flags
        else "build_locks",
        fail,
    )
    with pytest.raises(
        generator.verify_map_switching.VerificationError, match="GNU assembly failure"
    ):
        generator.main([*flags, "--check"])
    assert path.read_bytes() == b"previous\n"
    assert "status=PASS" not in capsys.readouterr().out


@pytest.mark.parametrize("projected", [False, True])
def test_each_unit_uses_the_primary_fill_aware_assembler(projected, tmp_path, monkeypatch):
    units = (SimpleNamespace(key="first"), SimpleNamespace(key="second"))
    source_texts = {"first": "relocated first", "second": "relocated second"} if projected else {}
    layout = SimpleNamespace(assembly_units=units, source_text_by_unit=source_texts)
    parsed: dict[str, Any] = {"first": object(), "second": object()}
    calls = []

    def assemble(unit, instructions, directory, *, source_text):
        calls.append((unit.key, instructions, directory, source_text))
        return b"first" if unit.key == "first" else b"second"

    monkeypatch.setattr(generator.verify_map_switching, "assemble_unit", assemble)
    assert generator._assemble(layout, parsed, tmp_path, canonical=not projected) == {
        "first": b"first",
        "second": b"second",
    }
    assert calls == [
        ("first", parsed["first"], tmp_path, source_texts.get("first")),
        ("second", parsed["second"], tmp_path, source_texts.get("second")),
    ]


def test_relocated_unit_cannot_fall_back_to_canonical_source(tmp_path, monkeypatch):
    layout = SimpleNamespace(
        assembly_units=(SimpleNamespace(key="missing"),), source_text_by_unit={}
    )
    monkeypatch.setattr(
        generator.verify_map_switching,
        "assemble_unit",
        lambda *args, **kwargs: pytest.fail("missing projected source reaches GNU"),
    )
    missing_parsed: dict[str, Any] = {"missing": object()}
    with pytest.raises(KeyError, match="missing"):
        generator._assemble(layout, missing_parsed, tmp_path)


@pytest.mark.parametrize(
    "refuse",
    [
        None,
        "structure",
        "source",
        "assembly",
        "locks",
        "stale",
        "instructions",
        "composition",
        "render",
    ],
)
def test_telemetry_locks_precede_manifest_publication(refuse, monkeypatch):
    layout = object()
    parsed = object()
    blobs = object()
    locks = object()
    calls = []
    build_directory = []

    def step(name, value):
        calls.append(name)
        if name == refuse:
            raise ValueError(f"{name} lock fails")
        return value

    monkeypatch.setattr(generator.can_telemetry_layout, "load_layout", lambda: layout)
    monkeypatch.setattr(
        generator.can_telemetry_layout,
        "validate_structure",
        lambda actual: (
            step("structure", None) if actual is layout else pytest.fail("unexpected layout")
        ),
    )
    monkeypatch.setattr(
        generator.can_telemetry_assembly,
        "validate_assembly_sources",
        lambda actual: (
            step("source", parsed) if actual is layout else pytest.fail("unexpected layout")
        ),
    )

    def assemble(actual, instructions, directory, *, canonical):
        assert actual is layout and instructions is parsed
        assert canonical is True
        assert directory.is_dir()
        build_directory.append(directory)
        return step("assembly", blobs)

    monkeypatch.setattr(generator, "_assemble", assemble)
    monkeypatch.setattr(
        generator.can_telemetry_locks,
        "counted",
        lambda actual: actual if actual is layout else pytest.fail("unexpected layout"),
    )
    monkeypatch.setattr(
        generator.can_telemetry_locks,
        "derive",
        lambda actual, instructions, data: (
            step("locks", locks)
            if (actual is layout and instructions is parsed and data is blobs)
            else pytest.fail("unexpected lock inputs")
        ),
    )

    def changes(actual, derived):
        assert actual is layout and derived is locks
        step("stale", None)
        return ()

    monkeypatch.setattr(generator.can_telemetry_locks, "changes", changes)
    monkeypatch.setattr(
        generator.can_telemetry_assembly,
        "validate_instruction_semantics",
        lambda actual, instructions, data: (
            step("instructions", None)
            if (actual is layout and instructions is parsed and data is blobs)
            else pytest.fail("unexpected semantic inputs")
        ),
    )
    monkeypatch.setattr(
        generator.can_telemetry_compose,
        "compose",
        lambda **values: (
            step("composition", None)
            if values == {"layout": layout, "blobs": blobs}
            else pytest.fail("unexpected compose kwargs")
        ),
    )
    monkeypatch.setattr(
        generator.can_telemetry_assembly,
        "render_payloads",
        lambda actual, data: (
            step("render", CONTENT)
            if actual is layout and data is blobs
            else pytest.fail("unexpected render inputs")
        ),
    )
    stages = [
        "structure",
        "source",
        "assembly",
        "locks",
        "stale",
        "instructions",
        "composition",
        "render",
    ]
    if refuse:
        with pytest.raises(ValueError, match=f"{refuse} lock fails"):
            generator.build_telemetry()
        assert calls == stages[: stages.index(refuse) + 1]
    else:
        assert generator.build_telemetry() == CONTENT
        assert calls == stages
    assert all(not directory.exists() for directory in build_directory)


@pytest.mark.parametrize(
    "refuse", [None, "structure", "source", "assembly", "composition", "render"]
)
def test_rolling_locks_precede_manifest_publication(refuse, monkeypatch):
    layout = object()
    parsed = object()
    blobs = object()
    calls = []
    build_directory = []

    def step(name, value):
        calls.append(name)
        if name == refuse:
            raise ValueError(f"{name} lock fails")
        return value

    monkeypatch.setattr(generator.launch_control_layout, "load_layout", lambda: layout)
    monkeypatch.setattr(
        generator.launch_control_layout,
        "validate_structure",
        lambda actual: (
            step("structure", None) if actual is layout else pytest.fail("unexpected layout")
        ),
    )
    monkeypatch.setattr(
        generator.launch_control_assembly,
        "validate_assembly_sources",
        lambda actual: (
            step("source", parsed) if actual is layout else pytest.fail("unexpected layout")
        ),
    )

    def assemble(actual, instructions, directory, *, canonical):
        assert actual is layout and instructions is parsed
        assert canonical is True
        assert directory.is_dir()
        build_directory.append(directory)
        return step("assembly", blobs)

    monkeypatch.setattr(generator, "_assemble", assemble)
    monkeypatch.setattr(
        generator.launch_control_compose,
        "compose",
        lambda **values: (
            step("composition", None)
            if values == {"layout": layout, "blobs": blobs}
            else pytest.fail("unexpected compose kwargs")
        ),
    )
    monkeypatch.setattr(
        generator.launch_control_assembly,
        "render_payloads",
        lambda actual, data: (
            step("render", CONTENT)
            if actual is layout and data is blobs
            else pytest.fail("unexpected render inputs")
        ),
    )
    stages = ["structure", "source", "assembly", "composition", "render"]
    if refuse:
        with pytest.raises(ValueError, match=f"{refuse} lock fails"):
            generator.build_rolling()
        assert calls == stages[: stages.index(refuse) + 1]
    else:
        assert generator.build_rolling() == CONTENT
        assert calls == stages
    assert all(not directory.exists() for directory in build_directory)


def test_rolling_and_telemetry_modes_are_mutually_exclusive():
    with pytest.raises(SystemExit) as error:
        generator.main(["--rolling", "--telemetry", "--check"])
    assert error.value.code == 2


def test_all_mode_checks_every_payload_family_in_one_run(tmp_path, monkeypatch, capsys):
    paths = {
        "rolling": tmp_path / "rolling.toml",
        "telemetry": tmp_path / "telemetry.toml",
        "rotational_idle": tmp_path / "rotational.toml",
        "live_tuning": tmp_path / "live_tuning.toml",
        "live_tuning_1me3b": tmp_path / "live_tuning_1me3b.toml",
        "relocated": tmp_path / "relocated.toml",
    }
    for path in paths.values():
        path.write_bytes(CONTENT.encode())
    monkeypatch.setattr(generator.launch_control_assembly, "DEFAULT_PAYLOADS", paths["rolling"])
    monkeypatch.setattr(generator.can_telemetry_assembly, "DEFAULT_PAYLOADS", paths["telemetry"])
    monkeypatch.setattr(
        generator.rotational_idle_assembly, "DEFAULT_PAYLOADS", paths["rotational_idle"]
    )
    monkeypatch.setattr(generator.live_tuning_assembly, "DEFAULT_PAYLOADS", paths["live_tuning"])
    monkeypatch.setattr(generator.live_tuning_assembly, "ME3B_PAYLOADS", paths["live_tuning_1me3b"])
    monkeypatch.setattr(generator.runtime_targets, "DEFAULT_PAYLOADS", paths["relocated"])
    monkeypatch.setattr(generator.runtime_targets, "RELOCATED_ROMS", ("FIRST", "SECOND"))
    monkeypatch.setattr(generator, "build_rolling", lambda: CONTENT)
    monkeypatch.setattr(generator, "build_telemetry", lambda: CONTENT)
    monkeypatch.setattr(generator, "build_rotational_idle", lambda: CONTENT)
    monkeypatch.setattr(generator, "build_live_tuning", lambda: CONTENT)
    monkeypatch.setattr(generator, "build_live_tuning_1me3b", lambda: CONTENT)
    monkeypatch.setattr(generator, "build_locks", lambda rom: rom)
    monkeypatch.setattr(
        generator, "render", lambda locks: CONTENT if locks == ["FIRST", "SECOND"] else ""
    )
    assert generator.main(["--all", "--check"]) == 0
    out = capsys.readouterr().out
    assert "family=launch_control" in out
    assert "family=telemetry" in out
    assert "family=rotational_idle" in out
    assert "family=live_tuning" in out
    if generator.live_tuning_layout.load_layout("1ME3B").payloads_ready:
        assert "family=live_tuning_1me3b" in out
    assert "targets=2" in out
    with pytest.raises(SystemExit) as error:
        generator.main(["--all", "--telemetry", "--check"])
    assert error.value.code == 2
    with pytest.raises(SystemExit) as error_lt:
        generator.main(["--all", "--live-tuning", "--check"])
    assert error_lt.value.code == 2


def test_live_tuning_mode_checks_both_jk08a_and_1me3b(tmp_path, monkeypatch, capsys):
    jk08a = tmp_path / "jk08a.toml"
    me3b = tmp_path / "1me3b.toml"
    calls = []
    monkeypatch.setattr(generator.live_tuning_assembly, "DEFAULT_PAYLOADS", jk08a)
    monkeypatch.setattr(generator.live_tuning_assembly, "ME3B_PAYLOADS", me3b)
    monkeypatch.setattr(generator, "build_live_tuning", lambda: calls.append("JK08A") or CONTENT)
    monkeypatch.setattr(
        generator, "build_live_tuning_1me3b", lambda: calls.append("1ME3B") or CONTENT
    )
    assert generator.main(["--live-tuning"]) == 0
    assert jk08a.read_bytes() == CONTENT.encode()
    assert me3b.read_bytes() == CONTENT.encode()
    assert generator.main(["--live-tuning", "--check"]) == 0
    assert calls == ["JK08A", "1ME3B", "JK08A", "1ME3B"]
    out = capsys.readouterr().out
    assert "family=live_tuning" in out
    assert "family=live_tuning_1me3b" in out


def test_eep_kernel_mode_checks_and_writes_without_update(tmp_path, monkeypatch, capsys):
    path = tmp_path / "eep_kernel_payload.py"
    calls = []
    monkeypatch.setattr(generator.verify_eep_kernel, "PAYLOAD_PY", path)
    monkeypatch.setattr(
        generator, "build_eep_kernel", lambda: calls.append("eep_kernel") or CONTENT
    )
    assert generator.main(["--eep-kernel"]) == 0
    assert path.read_bytes() == CONTENT.encode()
    assert generator.main(["--eep-kernel", "--check"]) == 0
    assert calls == ["eep_kernel", "eep_kernel"]
    assert "family=eep_kernel" in capsys.readouterr().out
    with pytest.raises(SystemExit) as err_update:
        generator.main(["--eep-kernel", "--update"])
    assert err_update.value.code == 2
    with pytest.raises(SystemExit) as err_all:
        generator.main(["--all", "--eep-kernel", "--check"])
    assert err_all.value.code == 2
