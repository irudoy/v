"""Executable constants and registry bindings use machine owners."""

import subprocess

import pytest

from tools import single_source


def test_new_non_ignored_sources_are_checked_before_staging(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
    (tmp_path / "tracked.py").write_text("VALUE = 1\n")
    (tmp_path / ".gitignore").write_text("ignored.py\n")
    (tmp_path / "new.py").write_text("DEFAULT_CAN_ID = 0x6F2\n")
    (tmp_path / "ignored.py").write_text("DEFAULT_CAN_ID = 0x6F2\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "tracked.py", ".gitignore"],
                   check=True, capture_output=True)
    monkeypatch.setattr(single_source, "ROOT", tmp_path)
    monkeypatch.setattr(single_source, "telemetry_can_id", lambda: 0x6F0)
    assert list(single_source._tracked(".py")) == ["new.py", "tracked.py"]
    with pytest.raises(single_source.SourceError, match="new.py defaults"):
        single_source.check_can_id()
    subprocess.run(["git", "-C", str(tmp_path), "add", "new.py"],
                   check=True, capture_output=True)
    assert list(single_source._tracked(".py")) == ["new.py", "tracked.py"]
    with pytest.raises(single_source.SourceError, match="new.py defaults"):
        single_source.check_can_id()
    (tmp_path / "new.py").write_text("DEFAULT_CAN_ID = 0x6F0\n")
    single_source.check_can_id()


def _drift(monkeypatch, path, old, new):
    read = single_source._text

    def drifted(name):
        text = read(name)
        if name == path:
            assert old in text, f"{path} no longer carries {old!r}"
            return text.replace(old, new)
        return text

    monkeypatch.setattr(single_source, "_text", drifted)


@pytest.mark.parametrize("expected", [None, [], ["["], [".*"]])
def test_benchmark_content_contracts_are_required_by_the_source_gate(monkeypatch, expected):
    read = single_source._toml
    config = read(single_source.KB_BENCH)
    config["question"][-1]["expect"] = expected
    monkeypatch.setattr(single_source, "_toml", lambda path: config
                        if path == single_source.KB_BENCH else read(path))
    with pytest.raises(single_source.SourceError, match="question .*: expect"):
        single_source.check_kb_questions()


@pytest.mark.parametrize("needs", ["ghidra", ["docker"], ["ghidra", "ghidra"]])
def test_benchmark_needs_name_known_capabilities_in_the_source_gate(monkeypatch, needs):
    read = single_source._toml
    config = read(single_source.KB_BENCH)
    config["question"][-1]["needs"] = needs
    monkeypatch.setattr(single_source, "_toml", lambda path: config
                        if path == single_source.KB_BENCH else read(path))
    with pytest.raises(single_source.SourceError, match="question .*: needs"):
        single_source.check_kb_questions()


@pytest.mark.parametrize(
    "check, path, old, new",
    [
        (
            single_source.check_graph_endpoint,
            "tools/memgraph/docker-compose.yml",
            '"127.0.0.1:7687:7687"',
            '"127.0.0.1:7688:7687"',
        ),
        (
            single_source.check_can_id,
            "tools/logs/telemetry_model.py",
            "DEFAULT_CAN_ID = 0x6F0",
            "DEFAULT_CAN_ID = 0x6F2",
        ),
        (
            single_source.check_dashboard_import_boundary,
            "tools/logs/trc_to_mlg.py",
            "from tools.logs.telemetry_model import DashboardModel, FrameRecord",
            "from tools.can_dashboard.model import DashboardModel, FrameRecord",
        ),
        (
            single_source.check_dashboard_import_boundary,
            "tools/logs/trc_to_mlg.py",
            "from tools.logs.telemetry_model import DashboardModel, FrameRecord",
            "from ..can_dashboard.model import DashboardModel, FrameRecord",
        ),
        (
            single_source.check_dashboard_import_boundary,
            "tools/mapkit/definition_projections.py",
            "from tools.logs import can_telemetry",
            "from tools import can_dashboard",
        ),
        (
            single_source.check_dashboard_import_boundary,
            "tools/mapkit/definition_projections.py",
            "from tools.logs import can_telemetry",
            "import can_dashboard.model",
        ),
        (
            single_source.check_rom_registries,
            "defs/rom-identities.toml",
            "[rom.JK08A]",
            "[rom.JK09A]\n[rom.JK08A]",
        ),
    ],
)
def test_a_copy_that_leaves_its_owner_fails(monkeypatch, check, path, old, new):
    _drift(monkeypatch, path, old, new)
    with pytest.raises(single_source.SourceError) as error:
        check()
    assert path in str(error.value) or "unregistered" in str(error.value)
def test_machine_checks_do_not_read_markdown(monkeypatch):
    read = single_source._text

    def machine_input(path):
        assert not str(path).endswith(".md"), "documentation is not a machine input"
        return read(path)

    monkeypatch.setattr(single_source, "_text", machine_input)
    assert single_source.main(["--check"]) == 0


def test_parked_rom_requires_no_atlas_manifest_or_family(monkeypatch):
    read = single_source._text
    parked_row = (
        "23710-PK01A/1PK01A-20260101-stock.bin,PK01A,parked,"
        + "0" * 64
        + ',"synthetic parked stock"\n'
    )

    def with_parked(path):
        text = read(path)
        if path == single_source.IMAGE_REGISTRY:
            return text + parked_row
        return text

    monkeypatch.setattr(single_source, "_text", with_parked)
    assert "PK01A" not in single_source.registered_labels()
    assert "PK01A" in single_source.registered_labels(include_parked=True)
    assert single_source.check_rom_registries() == len(single_source.registered_labels())


def test_dashboard_import_boundary_resolves_package_init_relative_imports():
    assert (
        single_source._imports_can_dashboard(
            "tools/logs/__init__.py", "from ..can_dashboard import model\n"
        )
        is not None
    )
    assert (
        single_source._imports_can_dashboard(
            "tools/__init__.py", "from . import can_dashboard\n"
        )
        is not None
    )
    assert (
        single_source._imports_can_dashboard(
            "tools/logs/tests/__init__.py", "from ...can_dashboard import model\n"
        )
        is not None
    )
    # Relative import inside tools/logs/tests/__init__.py with level=2 targets tools.logs.can_dashboard, not tools.can_dashboard.
    assert (
        single_source._imports_can_dashboard(
            "tools/logs/tests/__init__.py", "from ..can_dashboard import model\n"
        )
        is None
    )


@pytest.mark.parametrize(
    ("supersede_toml", "pattern"),
    [
        (
            (
                'schema_version = 1\n'
                '[supersede.JK00A]\n'
                'target = "JK08A"\n'
                'mcu = "SH7058"\n'
                'flash_size = 0x100000\n'
                'required_key32 = [0xca908466]\n'
                'allowed_bootloader_sha256 = ["' + "a" * 64 + '"]\n'
                'trim_scope = "test"\n'
                'evidence = "test"\n'
            ),
            "collide with rom-images/homology.toml",
        ),
        (
            (
                'schema_version = 1\n'
                '[supersede.JK08A]\n'
                'target = "JK00D"\n'
                'mcu = "SH7058"\n'
                'flash_size = 0x100000\n'
                'required_key32 = [0xca908466]\n'
                'allowed_bootloader_sha256 = ["' + "a" * 64 + '"]\n'
                'trim_scope = "test"\n'
                'evidence = "test"\n'
            ),
            "collide with rom-images/homology.toml",
        ),
        (
            (
                'schema_version = 1\n'
                '[supersede.EY00C]\n'
                'target = "NOPE1"\n'
                'mcu = "SH7059"\n'
                'flash_size = 0x180000\n'
                'required_key32 = [0xf8f6b875]\n'
                'allowed_bootloader_sha256 = ["' + "a" * 64 + '"]\n'
                'trim_scope = "test"\n'
                'evidence = "test"\n'
            ),
            "is not an active image",
        ),
        (
            (
                'schema_version = 1\n'
                '[supersede.V100A]\n'
                'target = "V200B"\n'
                'mcu = "SH7058"\n'
                'flash_size = 0x100000\n'
                'required_key32 = [0xca908466]\n'
                'allowed_bootloader_sha256 = ["' + "a" * 64 + '"]\n'
                'trim_scope = "test"\n'
                'evidence = "test"\n'
                '[supersede.V200B]\n'
                'target = "JK08A"\n'
                'mcu = "SH7058"\n'
                'flash_size = 0x100000\n'
                'required_key32 = [0xca908466]\n'
                'allowed_bootloader_sha256 = ["' + "a" * 64 + '"]\n'
                'trim_scope = "test"\n'
                'evidence = "test"\n'
            ),
            "multi-hop or cyclic",
        ),
    ],
)
def test_supersession_registry_drift_fails_single_source(monkeypatch, supersede_toml, pattern):
    read = single_source._text

    def drifted(path):
        if path == single_source.SUPERSESSION_REGISTRY:
            return supersede_toml
        return read(path)

    monkeypatch.setattr(single_source, "_text", drifted)
    with pytest.raises(single_source.SourceError, match=pattern):
        single_source.check_rom_registries()
