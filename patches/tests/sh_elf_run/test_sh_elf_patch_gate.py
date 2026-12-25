"""Patch-only orchestration, dependency boundaries and literal-consumer fixtures."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from patches.core import assembly as core_assembly
from tools import sh_elf_run as sh_elf_run_pkg
from tools.sh_elf_run import (
    execution_report,
    verify_ignition_consumers,
    verify_live_tuning_1me3b,
    verify_map_switching,
    verify_simulator_irq,
)

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def driver():
    return verify_map_switching


@pytest.fixture
def consumers():
    return verify_ignition_consumers


@pytest.fixture
def pipeline(driver, monkeypatch, tmp_path):
    events = []
    monkeypatch.setattr(driver, "require_toolchain_version", lambda: ("simulator", "gcc"))
    monkeypatch.setattr(driver, "verify_simulator_memory", lambda: None)
    monkeypatch.setattr(driver, "verify_simulator_irq", lambda: None)
    monkeypatch.setattr(driver, "verify_eep_kernel", lambda verbose=False: None)
    monkeypatch.setattr(
        driver.map_switching, "load_layout", lambda: SimpleNamespace(assembly_units=())
    )
    monkeypatch.setattr(driver.map_switching, "validate_assembly_sources", lambda layout: {})
    monkeypatch.setattr(driver, "assemble_all_units", lambda *args, **kwargs: {})
    audit = SimpleNamespace(
        instructions=3,
        delayed_transfers=5,
        pc_relative_references=7,
        direct_branches=11,
        indirect_transfers=13,
    )
    monkeypatch.setattr(driver.map_switching, "validate_instruction_semantics", lambda *args: audit)
    monkeypatch.setattr(
        driver, "require_composition", lambda *args: SimpleNamespace(sha256="composition", data=b"")
    )
    monkeypatch.setattr(
        driver, "verify_fuel_cut_consumer_binding", lambda *args: events.append("fuel_cut_binding")
    )
    monkeypatch.setattr(
        driver,
        "verify_throttle_scalar_consumer_binding",
        lambda *args: events.append("throttle_scalar_binding"),
    )
    monkeypatch.setattr(
        driver,
        "verify_throttle_cluster_binding",
        lambda *args: events.append("throttle_cluster_binding"),
    )
    monkeypatch.setattr(driver, "build_dynamic_fixture", lambda *args, **kwargs: (b"", 0, 0, ()))
    monkeypatch.setattr(
        driver, "build_and_run_dynamic_harness", lambda *args, **kwargs: "CONTROLLED_MAP_PASS"
    )
    monkeypatch.setattr(driver, "verify_delay_slot_incident", lambda *args: "controlled signal")
    temporary = driver.tempfile.TemporaryDirectory
    monkeypatch.setattr(
        driver.tempfile, "TemporaryDirectory", lambda **kwargs: temporary(dir=tmp_path, **kwargs)
    )

    def invoke(name, **kwargs):
        events.append(name)
        if name == "verify_runtime_targets":
            return [{"dynamic_cases": 31}]
        if name == "verify_rotational_idle":
            return {"instruction_count": 1268, "covered_instructions": 1252}
        if name == "verify_live_tuning":
            return {
                "instruction_count": 480,
                "covered_instructions": 480,
                "entries": 27,
                "covered_entries": 27,
                "cases": 40,
            }
        if name == "verify_live_tuning_1me3b":
            return {
                "instruction_count": 2134,
                "covered_instructions": 2129,
                "entries": 51,
                "covered_entries": 51,
                "cases": 22453,
            }
        if name == "verify_launch_control":
            return {"instruction_count": 2163, "covered_instructions": 2163}
        return {"audit": SimpleNamespace(instructions=1245), "dynamic_cases": 19}

    for name in (
        "verify_launch_control",
        "verify_can_telemetry",
        "verify_rotational_idle",
        "verify_live_tuning",
        "verify_live_tuning_1me3b",
        "verify_runtime_targets",
    ):
        stub = SimpleNamespace(verify=lambda name=name, **kw: invoke(name, **kw))
        monkeypatch.setitem(sys.modules, f"tools.sh_elf_run.{name}", stub)
        monkeypatch.setattr(sh_elf_run_pkg, name, stub, raising=False)
    return driver, events


def test_default_gate_runs_each_patch_stage_without_stock_or_receipt_modules(pipeline, capsys):
    driver, events = pipeline
    driver.verify()
    report = capsys.readouterr().out
    assert [
        (row["start"]["kind"], row["start"]["name"])
        for row in execution_report.read(report, require_complete=True)
    ] == [
        ("pipeline", "toolchain"),
        ("pipeline", "simulator_memory"),
        ("pipeline", "simulator_irq"),
        ("pipeline", "eep_kernel"),
        ("pipeline", "reconstruction_fixture"),
        ("pipeline", "map_switching"),
        ("pipeline", "delay_slot_probe"),
        ("pipeline", "launch_control"),
        ("pipeline", "can_telemetry"),
        ("pipeline", "rotational_idle"),
        ("pipeline", "live_tuning"),
        ("pipeline", "relocated_runtime_targets"),
        ("pipeline", "live_tuning_1me3b"),
    ]
    assert events == [
        "fuel_cut_binding",
        "throttle_scalar_binding",
        "throttle_cluster_binding",
        "verify_launch_control",
        "verify_can_telemetry",
        "verify_rotational_idle",
        "verify_live_tuning",
        "verify_runtime_targets",
        "verify_live_tuning_1me3b",
    ]
    assert "VQ_SH_ELF_VERIFY status=PASS scope=full " in report and "stock_code_" not in report
    assert "live_tuning_instructions=480 live_tuning_covered=480" in report
    assert "live_tuning_1me3b_instructions=2134 live_tuning_1me3b_covered=2129" in report


def _stages(report):
    return [row["start"]["name"] for row in execution_report.read(report, require_complete=True)]


def test_exact_rom_scope_runs_the_native_stages_only(pipeline, capsys):
    driver, events = pipeline
    assert driver.main(["--rom", "JK03B"]) == 0
    report = capsys.readouterr().out
    assert _stages(report) == [
        "toolchain",
        "simulator_memory",
        "simulator_irq",
        "eep_kernel",
        "reconstruction_fixture",
        "map_switching",
        "delay_slot_probe",
        "launch_control",
        "can_telemetry",
        "rotational_idle",
        "live_tuning",
    ]
    assert "verify_runtime_targets" not in events
    assert "VQ_SH_ELF_VERIFY status=PASS scope=rom:JK03B " in report
    assert "live_tuning_instructions=480 live_tuning_covered=480" in report
    assert "runtime_targets=" not in report


def test_failed_launch_control_prevents_telemetry_and_target_execution(
    pipeline, monkeypatch, capsys
):
    driver, events = pipeline

    def fail(**kwargs):
        raise driver.VerificationError("controlled launch control failure")

    monkeypatch.setattr(sys.modules["tools.sh_elf_run.verify_launch_control"], "verify", fail)
    assert driver.main([]) == 1
    assert not {
        "verify_can_telemetry",
        "verify_rotational_idle",
        "verify_live_tuning",
        "verify_runtime_targets",
        "verify_live_tuning_1me3b",
    } & set(events)
    rows = execution_report.read(capsys.readouterr().out)
    assert rows[-1]["start"]["name"] == "launch_control"
    assert rows[-1]["finish"] is not None
    assert rows[-1]["finish"]["status"] == "failed"


def test_relocated_rom_scope_runs_its_target_only(pipeline, monkeypatch, capsys):
    driver, events = pipeline
    requested = []

    def runtime(**kwargs):
        requested.append(kwargs["roms"])
        return [{"dynamic_cases": 31}]

    monkeypatch.setattr(sys.modules["tools.sh_elf_run.verify_runtime_targets"], "verify", runtime)
    assert driver.main(["--rom", "JK00D"]) == 0
    report = capsys.readouterr().out
    assert _stages(report) == [
        "toolchain",
        "simulator_memory",
        "simulator_irq",
        "eep_kernel",
        "delay_slot_probe",
        "relocated_runtime_targets",
    ]
    assert events == [] and requested == [("JK00D",)]
    assert "VQ_SH_ELF_VERIFY status=PASS scope=rom:JK00D " in report
    assert "runtime_targets=1 runtime_target_cases=31" in report
    assert "live_tuning_1me3b_" not in report
    assert "composition_sha256=" not in report


def test_1me3b_rom_scope_runs_runtime_target_and_live_tuning_1me3b(pipeline, monkeypatch, capsys):
    driver, events = pipeline
    requested = []

    def runtime(**kwargs):
        requested.append(kwargs["roms"])
        return [{"dynamic_cases": 31}]

    monkeypatch.setattr(sys.modules["tools.sh_elf_run.verify_runtime_targets"], "verify", runtime)
    assert driver.main(["--rom", "1ME3B"]) == 0
    report = capsys.readouterr().out
    assert _stages(report) == [
        "toolchain",
        "simulator_memory",
        "simulator_irq",
        "eep_kernel",
        "delay_slot_probe",
        "relocated_runtime_targets",
        "live_tuning_1me3b",
    ]
    assert events == ["verify_live_tuning_1me3b"] and requested == [("1ME3B",)]
    assert "VQ_SH_ELF_VERIFY status=PASS scope=rom:1ME3B " in report
    assert "runtime_targets=1 runtime_target_cases=31" in report
    assert "live_tuning_1me3b_instructions=2134 live_tuning_1me3b_covered=2129" in report
    assert "composition_sha256=" not in report


def test_unknown_rom_scope_is_refused_before_execution(pipeline, monkeypatch):
    driver, events = pipeline
    with pytest.raises(driver.VerificationError, match="unsupported ROM"):
        driver.verify(rom="JK99Z")
    monkeypatch.setattr(
        driver, "verify", lambda **kwargs: pytest.fail("an unknown ROM executes no gate")
    )
    with pytest.raises(SystemExit) as error:
        driver.main(["--rom", "JK99Z"])
    assert error.value.code == 2
    assert events == []


def test_simulator_memory_wrapper_preserves_the_probe_failure(driver, monkeypatch):
    def fail():
        raise RuntimeError("controlled memory probe failure")

    stub = SimpleNamespace(verify=fail)
    monkeypatch.setitem(sys.modules, "tools.sh_elf_run.verify_simulator_memory", stub)
    monkeypatch.setattr(sh_elf_run_pkg, "verify_simulator_memory", stub, raising=False)
    with pytest.raises(driver.VerificationError, match="simulator memory gate failed") as error:
        driver.verify_simulator_memory()
    assert isinstance(error.value.__cause__, RuntimeError)


def test_failed_simulator_memory_probe_prevents_patch_execution(pipeline, monkeypatch, capsys):
    driver, events = pipeline

    def fail():
        raise driver.VerificationError("controlled simulator memory failure")

    monkeypatch.setattr(driver, "verify_simulator_memory", fail)
    assert driver.main([]) == 1
    assert events == []
    report = capsys.readouterr().out
    assert "VQ_SH_ELF_VERIFY status=PASS" not in report
    rows = execution_report.read(report)
    assert rows[-1]["start"]["name"] == "simulator_memory"
    assert rows[-1]["finish"] is not None
    assert rows[-1]["finish"]["status"] == "failed"


def test_irq_probe_environment_is_disabled_by_default(driver, monkeypatch):
    import os

    simulator = verify_simulator_irq
    for name in simulator.VARIABLES:
        monkeypatch.setenv(name, "inherited request")
    child = simulator.environment()
    assert not (set(simulator.VARIABLES) & child.keys())
    assert all(os.environ[name] == "inherited request" for name in simulator.VARIABLES)
    requested = simulator.environment(
        {"PC": "1234", "COUNT": 3, "LEVEL": 8, "VECTOR": 80, "REPORT": "irq.report"}
    )
    assert {name: requested[name] for name in simulator.VARIABLES} == {
        "VQ_SH_IRQ_PC": "1234",
        "VQ_SH_IRQ_COUNT": "3",
        "VQ_SH_IRQ_LEVEL": "8",
        "VQ_SH_IRQ_VECTOR": "80",
        "VQ_SH_IRQ_REPORT": "irq.report",
    }


def test_irq_wrapper_preserves_the_original_probe_failure(driver, monkeypatch):
    def fail():
        raise RuntimeError("controlled IRQ probe failure")

    stub = SimpleNamespace(verify=fail)
    monkeypatch.setitem(sys.modules, "tools.sh_elf_run.verify_simulator_irq", stub)
    monkeypatch.setattr(sh_elf_run_pkg, "verify_simulator_irq", stub, raising=False)
    with pytest.raises(driver.VerificationError, match="simulator IRQ gate failed") as error:
        driver.verify_simulator_irq()
    assert isinstance(error.value.__cause__, RuntimeError)


def test_failed_irq_probe_prevents_patch_execution(pipeline, monkeypatch, capsys):
    driver, events = pipeline

    def fail():
        raise driver.VerificationError("controlled IRQ failure")

    monkeypatch.setattr(driver, "verify_simulator_irq", fail)
    assert driver.main([]) == 1
    assert not events
    report = capsys.readouterr().out
    assert "VQ_SH_ELF_VERIFY status=PASS" not in report
    rows = execution_report.read(report)
    assert rows[-1]["start"]["name"] == "simulator_irq"
    assert rows[-1]["finish"] is not None
    assert rows[-1]["finish"]["status"] == "failed"


def test_failed_fuel_cut_binding_prevents_execution(pipeline, monkeypatch, capsys):
    driver, events = pipeline

    def fail(*args):
        raise driver.VerificationError("controlled fuel-cut byte mismatch")

    monkeypatch.setattr(driver, "verify_fuel_cut_consumer_binding", fail)
    assert driver.main([]) == 1
    assert events == []
    assert "VQ_SH_ELF_VERIFY status=PASS" not in capsys.readouterr().out


def test_failed_throttle_scalar_binding_prevents_execution(pipeline, monkeypatch, capsys):
    driver, events = pipeline

    def fail(*args):
        raise driver.VerificationError("controlled throttle scalar byte mismatch")

    monkeypatch.setattr(driver, "verify_throttle_scalar_consumer_binding", fail)
    assert driver.main([]) == 1
    assert events == ["fuel_cut_binding"]
    assert "VQ_SH_ELF_VERIFY status=PASS" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "stage",
    (
        "verify_launch_control",
        "verify_can_telemetry",
        "verify_rotational_idle",
        "verify_live_tuning",
        "verify_runtime_targets",
        "verify_live_tuning_1me3b",
    ),
)
def test_any_failed_patch_stage_prevents_the_gate_pass(pipeline, stage, monkeypatch, capsys):
    driver, _ = pipeline

    def fail(**kwargs):
        raise ValueError("controlled execution failure")

    monkeypatch.setattr(sys.modules[f"tools.sh_elf_run.{stage}"], "verify", fail)
    assert driver.main([]) == 1
    assert "VQ_SH_ELF_VERIFY status=PASS" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "option",
    (
        "--can-copy-witness",
        "--sid22-witness",
        "--native-test-witness",
        "--can-copy-early",
        "--coherent-copy-early",
        "--injection-copy-early",
    ),
)
def test_patch_entrypoint_rejects_stock_proof_modes(driver, monkeypatch, option):
    monkeypatch.setattr(
        driver, "verify", lambda **kwargs: pytest.fail("a removed mode executes no gate")
    )
    with pytest.raises(SystemExit) as error:
        driver.main([option])
    assert error.value.code == 2


@pytest.mark.parametrize("load_targets", (False, True))
def test_patch_gate_import_and_profile_loading_need_no_knowledge_package(load_targets):
    script = f"""
import importlib.abc,sys
sys.path[:0]=[{str(ROOT)!r},{str(ROOT / "tools/romcore/src")!r}]
class NoKnowledge(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname=='kb' or fullname.startswith('kb.'):
   raise AssertionError('patch gate imports '+fullname)
sys.meta_path.insert(0,NoKnowledge())
from tools.sh_elf_run import (
 docker_lifecycle,
 verify_can_telemetry,
 verify_ignition_consumers,
 verify_launch_control,
 verify_live_tuning,
 verify_live_tuning_1me3b,
 verify_map_switching,
 verify_runtime_targets,
)
if {load_targets!r}:
 targets=verify_runtime_targets.runtime_targets
 locks=targets.load_payload_locks()
 for rom in targets.RELOCATED_ROMS:
  target=targets.load_runtime_target(rom)
  assert target.rom==rom and rom in locks
assert not any(name=='kb' or name.startswith('kb.') for name in sys.modules)
assert 'verify_stock_code' not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture
def small_fixture(consumers):
    image = bytes(range(64))
    baseline = bytearray(image)
    baseline[24:28] = bytes.fromhex("12345678")
    declared = {
        "code": ((8, 12),),
        "pools": (24,),
        "source": consumers.SOURCES[1],
        "stock_lookups": (consumers.contract.STATE_LOOKUP, consumers.contract.LOOKUP),
        "windows": [{"end": 12, "literal": 24, "adapter": 0x12345678}],
    }
    return declared, image, bytes(baseline)


def test_consumer_fixture_retains_instructions_and_real_composed_literal(consumers, small_fixture):
    declared, image, baseline = small_fixture
    fixture = consumers.prepare_fixture(declared, image, baseline, {40: bytes.fromhex("000b0009")})
    assert fixture[8:12] == image[8:12]
    assert fixture[24:28] == baseline[24:28]
    assert fixture[12:20] == consumers.RETURN_BOUNDARY
    assert fixture[:8] == image[:8] and fixture[28:40] == image[28:40]


@pytest.mark.parametrize(
    "fault",
    (
        "instruction",
        "literal",
        "short-image",
        "return-overlap",
        "stub-code",
        "stub-pool",
        "stub-outside",
        "stock-reference",
        "stub-stock-reference",
    ),
)
def test_consumer_fixture_refuses_a_changed_operand_or_overlapping_stub(
    consumers, small_fixture, fault
):
    declared, image, baseline = small_fixture
    baseline = bytearray(baseline)
    stubs = {40: b"\x00\x0b\x00\x09"}
    if fault == "instruction":
        baseline[8] ^= 1
    elif fault == "literal":
        baseline[24] ^= 1
    elif fault == "short-image":
        baseline = baseline[:16]
    elif fault == "return-overlap":
        declared["code"] = ((8, 12), (16, 18))
    elif fault == "stub-code":
        stubs = {8: stubs[40]}
    elif fault == "stub-pool":
        stubs = {24: stubs[40]}
    elif fault == "stub-outside":
        stubs = {64: stubs[40]}
    elif fault == "stock-reference":
        declared["stock_spans"] = ((32, 36),)
        baseline[32] ^= 1
    else:
        declared["stock_spans"] = ((40, 44),)
    with pytest.raises(ValueError):
        consumers.prepare_fixture(declared, image, baseline, stubs)


@pytest.mark.parametrize("fault", (None, "instruction", "pool", "truncated"))
def test_independent_consumer_reconstruction_checks_each_code_and_pool_span(
    consumers, small_fixture, tmp_path, monkeypatch, fault
):
    declared, image, _ = small_fixture
    raw = bytearray(image[8:28])
    if fault == "instruction":
        raw[0] ^= 1
    elif fault == "pool":
        raw[16] ^= 1
    elif fault == "truncated":
        raw = raw[:2]

    def command(args, **kwargs):
        if args[0] == consumers.base.OBJCOPY:
            Path(args[-1]).write_bytes(raw)

    monkeypatch.setattr(consumers.base, "run_command", command)
    if fault is None:
        consumers.require_reconstruction(declared, image, tmp_path, tmp_path / "source.s")
    else:
        with pytest.raises(ValueError, match="reconstruction differs"):
            consumers.require_reconstruction(declared, image, tmp_path, tmp_path / "source.s")


@pytest.mark.parametrize("value", ("", "0", "121", "-1", "true"))
def test_consumer_execution_refuses_an_unbounded_or_unknown_timeout(consumers, monkeypatch, value):
    monkeypatch.setenv("VQ_SH_ELF_STOCK_TIMEOUT_SECONDS", value)
    with pytest.raises(ValueError):
        consumers.execution_timeout()


@pytest.mark.parametrize("value", ("120", "240"))
def test_consumer_execution_preserves_the_supported_timeout_contract(consumers, monkeypatch, value):
    monkeypatch.setenv("VQ_SH_ELF_STOCK_TIMEOUT_SECONDS", value)
    assert consumers.execution_timeout() == int(value)


@pytest.fixture
def consumer_process(consumers, small_fixture, monkeypatch, tmp_path):
    declared, image, baseline = small_fixture
    image_end = max(consumers.contract.LOOKUP, consumers.contract.STATE_LOOKUP) + 64
    image, baseline = image.ljust(image_end, b"\0"), baseline.ljust(image_end, b"\0")
    source_dir = tmp_path / "sources"
    source_dir.mkdir()
    for name in consumers.SOURCES:
        (source_dir / name).write_bytes(name.encode())
    monkeypatch.setattr(consumers, "TOOL_DIR", source_dir)
    monkeypatch.setattr(consumers, "declaration", lambda target: declared)
    monkeypatch.setattr(consumers, "render_header", lambda value: "controlled input header\n")
    monkeypatch.setattr(consumers, "require_reconstruction", lambda *args: None)
    monkeypatch.setattr(consumers, "assemble_callee", lambda *args: bytes.fromhex("000b0009"))
    monkeypatch.setattr(consumers, "require_separate_storage", lambda *args: None)
    state = SimpleNamespace(fault=None, commands=[])
    marker = (
        f"VQ_SH_ELF_IGNITION_LITERAL_CONSUMERS status=PASS "
        f"cases={len(declared['windows']) * len(consumers.SELECTORS) * len(consumers.INPUTS)} "
        f"windows={len(declared['windows'])}"
    )

    def command(args, **kwargs):
        state.commands.append(args)
        if args[0] == consumers.base.GCC:
            assert "-DVQ_PATCH_GATE=1" in args
            Path(args[args.index("-o") + 1]).write_bytes(b"controlled executable")
        if args[0] != consumers.base.RUN:
            return SimpleNamespace(stdout="")
        if state.fault == "gnu-failure":
            raise consumers.base.VerificationError("controlled simulator failure")
        if state.fault == "fixture":
            (Path(args[-1]).parent / "fixture.bin").write_bytes(b"changed fixture")
        elif state.fault == "executable":
            Path(args[-1]).write_bytes(b"changed executable")
        elif state.fault == "source":
            (source_dir / consumers.SOURCES[0]).write_bytes(b"changed source")
        elif state.fault == "consumed-source":
            (Path(args[-1]).parent / "consumed" / consumers.SOURCES[0]).write_bytes(
                b"changed private source"
            )
        stdout = marker + "\n"
        if state.fault == "missing-marker":
            stdout = ""
        elif state.fault == "duplicate-marker":
            stdout += stdout
        elif state.fault == "raw-evidence-stream":
            stdout = "raw observation\n" + stdout
        return SimpleNamespace(stdout=stdout)

    monkeypatch.setattr(consumers.base, "run_command", command)
    target = SimpleNamespace(stock_image=SimpleNamespace(data=image))
    return state, target, baseline, tmp_path, marker


def test_consumer_process_requires_a_complete_patch_only_terminal(consumers, consumer_process):
    state, target, baseline, directory, marker = consumer_process
    assert consumers.verify(target, baseline, directory) == marker
    assert any(args[0] == consumers.base.RUN for args in state.commands)


@pytest.mark.parametrize(
    "fault",
    (
        "gnu-failure",
        "fixture",
        "executable",
        "source",
        "consumed-source",
        "missing-marker",
        "duplicate-marker",
        "raw-evidence-stream",
    ),
)
def test_consumer_process_refuses_failed_or_changed_execution(consumers, consumer_process, fault):
    state, target, baseline, directory, _ = consumer_process
    state.fault = fault
    with pytest.raises((ValueError, consumers.base.VerificationError)):
        consumers.verify(target, baseline, directory)


@pytest.fixture
def lt_1me3b():
    return verify_live_tuning_1me3b


@pytest.mark.parametrize(
    ("name", "asm"),
    (
        (
            "uppercase-label-direct",
            "mov.l @(HCAN_TXACK1,pc),r1\nmov.l r0,@r1\n.align 4\nHCAN_TXACK1:\n.long 0xFFFFD830\n",
        ),
        (
            "register-copy-base",
            (
                "mov.l @(hcan_mb26,pc),r1\nmov r1,r2\nmov.l r0,@r2\n"
                ".align 4\nhcan_mb26:\n.long 0xFFFFDC40\n"
            ),
        ),
        (
            "pre-decrement-store",
            "mov.l @(hcan_mb22,pc),r1\nmov.l r0,@-r1\n.align 4\nhcan_mb22:\n.long 0xFFFFDBC4\n",
        ),
        (
            "displaced-load",
            "mov.l @(HCAN_REG,pc),r1\nmov.l @(0x4,r1),r0\n.align 4\nHCAN_REG:\n.long 0xFFFFD800\n",
        ),
        (
            "displaced-store-end-of-range",
            "mov.l @(hcan_top,pc),r1\nmov.l r0,@(0x4,r1)\n.align 4\nhcan_top:\n.long 0xFFFFDDF8\n",
        ),
    ),
)
def test_require_no_hcan_reg_movl_rejects_prohibited_32bit_accesses(lt_1me3b, name, asm):
    parsed = core_assembly.parse_source_text(asm, f"{name}.s", 0x001405A0, 0x00140600)
    with pytest.raises(lt_1me3b.VerificationError, match="prohibited 32-bit mov.l"):
        lt_1me3b.require_no_hcan_reg_movl({"unit": parsed})


def test_require_no_hcan_reg_movl_allows_16bit_and_overwritten_base(lt_1me3b):
    asm = (
        "mov.l @(HCAN_TXACK1,pc),r1\n"
        "mov.w @(0x8,r1),r0\n"
        "mov.l r1,@-r15\n"
        "mov r3,r1\n"
        "mov.l r0,@r1\n"
        "mov.l @(RAM_ADDR,pc),r2\n"
        "mov.l r0,@r2\n"
        ".align 4\n"
        "HCAN_TXACK1:\n"
        ".long 0xFFFFD830\n"
        "RAM_ADDR:\n"
        ".long 0xFFFF1000\n"
    )
    parsed = core_assembly.parse_source_text(asm, "valid.s", 0x001405A0, 0x00140600)
    lt_1me3b.require_no_hcan_reg_movl({"unit": parsed})


def test_expected_post_unmask_pc_handles_linear_bra_and_rejects_unsupported(lt_1me3b):
    parse = core_assembly.parse_source_text

    linear = parse("ldc r8,sr\nmov.l @r15+,r8\nrts\nnop\n", "linear.s", 0x00140600, 0x00140620)
    assert lt_1me3b._expected_post_unmask_pc(linear, 0x00140600) == 0x00140604

    bra_unit = parse(
        "ldc r3,sr\nbra target_lbl\nnop\nnop\ntarget_lbl:\nrts\nnop\n",
        "bra.s",
        0x00140600,
        0x00140620,
    )
    assert lt_1me3b._expected_post_unmask_pc(bra_unit, 0x00140600) == bra_unit.labels["target_lbl"]

    rts_unit = parse("ldc r3,sr\nrts\nnop\n", "rts.s", 0x00140600, 0x00140620)
    with pytest.raises(lt_1me3b.VerificationError, match="unsupported delayed transfer"):
        lt_1me3b._expected_post_unmask_pc(rts_unit, 0x00140600)

    missing_unit = parse("ldc r3,sr\n", "missing.s", 0x00140600, 0x00140620)
    with pytest.raises(lt_1me3b.VerificationError, match="missing instruction"):
        lt_1me3b._expected_post_unmask_pc(missing_unit, 0x00140600)


def test_assert_unstubbed_regions_intact_protects_owned_rom_and_startup_pools(lt_1me3b):
    layout = SimpleNamespace(owned_rom=SimpleNamespace(start=0x00140000, end=0x00142800))
    composed = bytes(0x00143000)
    lt_1me3b._assert_unstubbed_regions_intact(composed, composed, layout)

    protected_names = {name for name, _, _ in lt_1me3b.PROTECTED_UNSTUBBED_RANGES}
    assert {"stock_cold_pool", "stock_warm_pool"} <= protected_names

    for addr, expected_msg in (
        (0x00140000, "owned_rom"),
        (0x0002E18C, "stock_cold_pool"),
        (0x0002E098, "stock_warm_pool"),
        (0x000288B4, "stock_fused_interp"),
    ):
        mutated = bytearray(composed)
        mutated[addr] ^= 0xFF
        with pytest.raises(lt_1me3b.VerificationError, match=expected_msg):
            lt_1me3b._assert_unstubbed_regions_intact(bytes(mutated), composed, layout)


def test_verify_branch_outcomes_enforces_both_outcomes_and_exact_allowlist(lt_1me3b):
    st_a = SimpleNamespace(text="bt target_a")
    st_b = SimpleNamespace(text="bf target_b")
    branches = {
        0x140010: ("hooks", st_a, 0x140020),
        0x140548: ("wrappers", st_b, 0x140550),
    }
    allow = {"hooks": {}, "wrappers": {0x140548: ("fallthrough", "defensive guard")}}

    cov = lt_1me3b._verify_branch_outcomes(
        ("hooks", "wrappers"),
        branches,
        {0x140010: {"taken", "fallthrough"}, 0x140548: {"fallthrough"}},
        allowed_single_outcome=allow,
    )
    assert cov == {"hooks": (1, 1), "wrappers": (0, 1)}

    with pytest.raises(lt_1me3b.VerificationError, match="hooks 0x00140010"):
        lt_1me3b._verify_branch_outcomes(
            ("hooks", "wrappers"),
            branches,
            {0x140010: {"taken"}, 0x140548: {"fallthrough"}},
            allowed_single_outcome=allow,
        )

    with pytest.raises(lt_1me3b.VerificationError, match="stale single-outcome"):
        lt_1me3b._verify_branch_outcomes(
            ("hooks", "wrappers"),
            branches,
            {0x140010: {"taken", "fallthrough"}, 0x140548: {"taken", "fallthrough"}},
            allowed_single_outcome={"hooks": {0x140099: ("taken", "stale")}, "wrappers": {}},
        )
