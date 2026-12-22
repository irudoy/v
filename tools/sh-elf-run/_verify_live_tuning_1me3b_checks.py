"""Branch outcome coverage and IRQ atomicity passes for 1ME3B Live Tuning."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

import verify_map_switching as base_verifier
from _verify_live_tuning_1me3b_asm import VerificationError

from patches.live_tuning import live_tuning_assembly

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from patches.map_switching import map_switching_assembly


class _HasText(Protocol):
    @property
    def text(self) -> str: ...


CONDITIONAL_BRANCH_MNEMONICS = frozenset({"bt", "bf", "bt/s", "bf/s"})
CONDITIONAL_DELAYED_MNEMONICS = frozenset({"bt/s", "bf/s"})

# Defensive / precondition-unreachable single-outcome conditional branches.
# hooks MUST maintain 100% (15/15) both-outcome coverage with an empty allowlist.
# Any unexpected single-outcome or unexecuted conditional branch fails the gate.
ALLOWED_SINGLE_OUTCOME_BRANCHES: dict[str, dict[int, tuple[str, str]]] = {
    "hooks": {},
    "wrappers": {
        0x00140548: ("fallthrough", "lt_ram_init_tail: defensive total==0 scalar descriptor guard"),
        0x00140558: ("taken", "lt_ram_init_tail: 16-entry loop cap terminated at 7 by rom_addr==0"),
    },
    "protocol": {
        0x00140A8E: ("taken", "dispatch: final opcode 0x2B after 0x20..0x2C range check"),
        0x00140DB0: ("fallthrough", "OP_MAP_PREP: defensive max_slots==0 guard (1ME3B=16)"),
        0x00140E08: ("fallthrough", "OP_MAP_COMMIT: defensive slot>=max_slots re-check"),
        0x00140E16: ("fallthrough", "OP_MAP_COMMIT: defensive busy-slot re-check after PREP"),
        0x00140E6A: ("fallthrough", "OP_MAP_COMMIT: defensive window_count==0 guard (1ME3B=6)"),
        0x00140F92: ("fallthrough", "OP_UNMAP: defensive max_slots==0 guard (1ME3B=16)"),
        0x00141006: ("fallthrough", "OP_WRITE_SMALL: defensive max_slots==0 guard (1ME3B=16)"),
        0x001413C2: ("fallthrough", "OP_SCALAR_SET: defensive rom_addr==0 descriptor guard"),
        0x001414D2: ("fallthrough", "OP_SCALAR_REVERT: defensive rom_addr==0 descriptor guard"),
        0x0014160C: ("fallthrough", "lt_memcpy: defensive len==0 guard"),
        0x00141646: ("fallthrough", "lt_check_overlap: defensive max_slots==0 guard (1ME3B=16)"),
        0x00141686: ("taken", "lt_check_monotonic: defensive fallback when neither axis flag set"),
        0x00141692: ("fallthrough", "lt_mono_u8: defensive len<2 re-check"),
        0x001416B4: ("fallthrough", "lt_mono_u16: defensive len<4 re-check"),
        0x001416BA: ("fallthrough", "lt_mono_u16: defensive odd-len re-check"),
        0x001416E6: (
            "fallthrough",
            "lt_restore_all_direct_scalars: defensive scalar_count==0 guard",
        ),
        0x001416F0: ("fallthrough", "lt_restore_all_direct_scalars: defensive rom_addr==0 guard"),
        0x001416FE: ("fallthrough", "lt_restore_all_direct_scalars: defensive total==0 guard"),
    },
}


def _clean_simulator_env(**overrides: str) -> dict[str, str]:
    """Return a child environment stripped of inherited VQ_SH_* variables."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("VQ_SH_")}
    env.update(overrides)
    return env


def _base_sim_env(**extra: str) -> dict[str, str]:
    """Build exact 1ME3B simulator memory + M95320 EEPROM environment."""
    return _clean_simulator_env(
        VQ_SH_HIGH_RAM_BASE=f"{base_verifier.TEST_RAM_BASE:#x}",
        VQ_SH_M95320_BASE=f"{base_verifier.M95320_BASE:#x}",
        VQ_SH_M95320_SCI2_BASE="0xfffff010",
        VQ_SH_M95320_CS_ADDR="0xfffff73e",
        VQ_SH_M95320_CS_MASK="0x10",
        **extra,
    )


def _sim_memory_args() -> list[str]:
    return [
        f"--memory-region={base_verifier.TEST_RAM_BASE:#x},64k",
        f"--memory-region={base_verifier.M95320_BASE:#x},8k",
    ]


def _elf_symbol_address(elf_path: Path, symbol: str) -> int:
    output = base_verifier.run_command(
        [base_verifier.NM, "-n", "--defined-only", str(elf_path)]
    ).stdout
    for line in output.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[2] == symbol:
            return int(parts[0], 16)
    raise VerificationError(f"{elf_path.name}: missing symbol {symbol!r}")


def _find_statement_pc(
    parsed_unit: map_switching_assembly.ParsedSource,
    start_label: str,
    insn_text: str,
) -> int:
    start_pc = parsed_unit.labels[start_label]
    for st in parsed_unit.statements:
        if st.kind == "instruction" and st.address >= start_pc and st.text == insn_text:
            return int(st.address)
    raise VerificationError(
        f"could not locate instruction {insn_text!r} after label {start_label!r}"
    )


def _verify_branch_outcomes(
    unit_keys: tuple[str, ...],
    conditional_branches: Mapping[int, tuple[str, _HasText, int]],
    branch_outcomes: Mapping[int, set[str]],
    *,
    allowed_single_outcome: Mapping[str, Mapping[int, tuple[str, str]]] = (
        ALLOWED_SINGLE_OUTCOME_BRANCHES
    ),
    verbose: bool = False,
) -> dict[str, tuple[int, int]]:
    """Enforce conditional branch (bt/bf/bt/s/bf/s) outcome coverage per unit."""
    branch_coverage: dict[str, tuple[int, int]] = {}
    failures: list[str] = []
    for unit_key in unit_keys:
        u_branches = sorted(pc for pc, (uk, _, _) in conditional_branches.items() if uk == unit_key)
        u_branch_set = set(u_branches)
        allow = allowed_single_outcome.get(unit_key, {})
        stale = sorted(set(allow) - u_branch_set)
        if stale:
            failures.append(
                f"{unit_key}: stale single-outcome branch allowlist entries: "
                + ", ".join(f"{pc:#010x}" for pc in stale)
            )
        u_both = [pc for pc in u_branches if branch_outcomes.get(pc) == {"taken", "fallthrough"}]
        u_incomplete = [
            pc for pc in u_branches if branch_outcomes.get(pc) != {"taken", "fallthrough"}
        ]
        branch_coverage[unit_key] = (len(u_both), len(u_branches))
        if verbose:
            b_ratio = len(u_both) / len(u_branches) if u_branches else 1.0
            print(
                f"  branches={unit_key}: {len(u_both)}/{len(u_branches)} both-outcomes "
                f"({100.0 * b_ratio:.2f}%, allowlisted={len(allow)})"
            )
        for pc in u_incomplete:
            st = conditional_branches[pc][1]
            seen = branch_outcomes.get(pc, set())
            seen_desc = ",".join(sorted(seen)) or "none"
            if pc in allow and seen == {allow[pc][0]}:
                if verbose:
                    print(
                        f"    allowlisted-branch {pc:#010x}: {st.text} "
                        f"[seen={seen_desc}; {allow[pc][1]}]"
                    )
                continue
            failures.append(f"{unit_key} {pc:#010x} ({st.text}): seen={seen_desc}")
    if failures:
        raise VerificationError(
            "1ME3B Live Tuning conditional branch outcome coverage failure: "
            + "; ".join(failures[:12])
        )
    return branch_coverage


def _expected_post_unmask_pc(
    parsed_unit: map_switching_assembly.ParsedSource,
    unmask_pc: int,
) -> int:
    """Derive exact SH7059 Section 6.6 post-unmask IRQ acceptance PC."""
    common = live_tuning_assembly.common
    next_st = parsed_unit.statement_by_address.get(unmask_pc + 2)
    if next_st is None or next_st.kind != "instruction":
        raise VerificationError(f"missing instruction after SR unmask at {unmask_pc:#010x}")
    mnemonic = common._mnemonic(next_st)  # noqa: SLF001
    if mnemonic == "bra":
        return int(common._source_target(parsed_unit, next_st))  # noqa: SLF001
    if mnemonic in common.DELAYED_CONTROL_MNEMONICS:
        raise VerificationError(
            f"unsupported delayed transfer {next_st.text!r} after SR unmask at {unmask_pc:#010x}"
        )
    return unmask_pc + 4


@dataclass(frozen=True)
class _IrqPassSpec:
    target: str
    trigger_pc: int
    unmask_pc: int
    expected_accepted: int
    expected_handler: int


def _parse_irq_report(target: str, report_path: Path) -> tuple[int, int, int, int, int, int]:
    if not report_path.exists():
        raise VerificationError(f"IRQ atomicity pass {target} wrote no report")
    report_text = report_path.read_text(encoding="utf-8")
    if "status=PENDING" in report_text or "status=UNRETURNED" in report_text:
        raise VerificationError(f"IRQ atomicity pass {target} incomplete delivery:\n{report_text}")
    rows = report_text.splitlines()
    if len(rows) != 2:
        raise VerificationError(
            f"IRQ atomicity pass {target} expected 2 report lines, got {len(rows)}:\n{report_text}"
        )
    entry_match = re.fullmatch(
        r"triggered=([0-9a-fA-F]{8}) accepted=([0-9a-fA-F]{8}) "
        r"handler=([0-9a-fA-F]{8}) sr=([0-9a-fA-F]{8})",
        rows[0],
    )
    return_match = re.fullmatch(
        r"returned=([0-9a-fA-F]{8}) sp=([0-9a-fA-F]{8})",
        rows[1],
    )
    if not entry_match or not return_match:
        raise VerificationError(f"IRQ atomicity pass {target} malformed report:\n{report_text}")
    return (
        int(entry_match.group(1), 16),
        int(entry_match.group(2), 16),
        int(entry_match.group(3), 16),
        int(entry_match.group(4), 16),
        int(return_match.group(1), 16),
        int(return_match.group(2), 16),
    )


def _verify_irq_report(
    spec: _IrqPassSpec,
    report_path: Path,
    *,
    verbose: bool,
) -> dict[str, object]:
    rep_trig, rep_acc, rep_handler, rep_sr, rep_ret, rep_sp = _parse_irq_report(
        spec.target, report_path
    )
    if rep_trig != spec.trigger_pc:
        raise VerificationError(
            f"IRQ atomicity {spec.target}: triggered={rep_trig:#010x} != {spec.trigger_pc:#010x}"
        )
    if spec.trigger_pc <= rep_acc <= spec.unmask_pc:
        raise VerificationError(
            f"IRQ atomicity {spec.target}: IRQ accepted at {rep_acc:#010x} inside "
            f"masked critical section [{spec.trigger_pc:#010x}, {spec.unmask_pc:#010x}]"
        )
    if rep_acc != spec.expected_accepted:
        raise VerificationError(
            f"IRQ atomicity {spec.target}: accepted={rep_acc:#010x} != "
            f"expected post-unmask {spec.expected_accepted:#010x}"
        )
    if rep_handler != spec.expected_handler:
        raise VerificationError(
            f"IRQ atomicity {spec.target}: handler={rep_handler:#010x} != "
            f"_lt_irq_handler {spec.expected_handler:#010x}"
        )
    if (rep_sr & 0xF0) != 0:
        raise VerificationError(
            f"IRQ atomicity {spec.target}: accepted with masked SR={rep_sr:#010x}"
        )
    if rep_ret != rep_acc:
        raise VerificationError(
            f"IRQ atomicity {spec.target}: returned={rep_ret:#010x} != accepted={rep_acc:#010x}"
        )
    if rep_sp == 0 or (rep_sp & 3) != 0:
        raise VerificationError(f"IRQ atomicity {spec.target}: invalid returned sp={rep_sp:#010x}")
    if verbose:
        print(
            f"1ME3B IRQ atomicity {spec.target}: triggered={rep_trig:#010x} "
            f"unmask={spec.unmask_pc:#010x} accepted={rep_acc:#010x} "
            f"handler={rep_handler:#010x} returned={rep_ret:#010x} "
            f"sp={rep_sp:#010x} sr={rep_sr:#010x}"
        )
    return {
        "target": spec.target,
        "trigger_pc": spec.trigger_pc,
        "unmask_pc": spec.unmask_pc,
        "accepted_pc": rep_acc,
        "handler_pc": rep_handler,
        "returned_pc": rep_ret,
        "sp": rep_sp,
    }


def _run_irq_atomicity_passes(
    irq_elf: Path,
    parsed_by_unit: Mapping[str, map_switching_assembly.ParsedSource],
    build_dir: Path,
    *,
    verbose: bool = False,
) -> list[dict[str, object]]:
    """Run 4 dedicated VQ_SH_IRQ_* passes proving SR.I=15 deferral & atomicity."""
    expected_handler = _elf_symbol_address(irq_elf, "_lt_irq_handler")
    proto_parsed = parsed_by_unit["protocol"]
    wrap_parsed = parsed_by_unit["wrappers"]
    specs = (
        (
            "map_commit",
            proto_parsed,
            _find_statement_pc(proto_parsed, "lt_mc_publish", "mov.l r7,@r1"),
            _find_statement_pc(proto_parsed, "lt_mc_pub_done", "ldc r3,sr"),
        ),
        (
            "stream_commit_pp",
            proto_parsed,
            _find_statement_pc(proto_parsed, "lt_sc_m1_swap", "mov.l r4,@(0x4,r1)"),
            _find_statement_pc(proto_parsed, "lt_sc_m1_swap", "ldc r3,sr"),
        ),
        (
            "revert_all",
            proto_parsed,
            _find_statement_pc(proto_parsed, "lt_rev_args_ok", "mov.b r0,@(0x1,r8)"),
            _find_statement_pc(proto_parsed, "lt_rev_done", "ldc r13,sr"),
        ),
        (
            "hcan1_init",
            wrap_parsed,
            _find_statement_pc(wrap_parsed, "lt_hcan1_init_wrapper", "mov.w r0,@r1"),
            _find_statement_pc(wrap_parsed, "lt_hcan1_init_wrapper", "ldc r8,sr"),
        ),
    )
    results: list[dict[str, object]] = []
    for target, unit_parsed, trigger_pc, unmask_pc in specs:
        if trigger_pc >= unmask_pc:
            raise VerificationError(
                f"IRQ atomicity {target}: trigger {trigger_pc:#010x} >= unmask {unmask_pc:#010x}"
            )
        expected_accepted = _expected_post_unmask_pc(unit_parsed, unmask_pc)
        report_path = build_dir / f"lt_1me3b_irq_{target}.report"
        env = _base_sim_env(
            VQ_SH_IRQ_PC=f"{trigger_pc:x}",
            VQ_SH_IRQ_COUNT="1",
            VQ_SH_IRQ_LEVEL="8",
            VQ_SH_IRQ_VECTOR="80",
            VQ_SH_IRQ_REPORT=str(report_path),
        )
        proc = subprocess.run(  # noqa: S603
            [base_verifier.RUN, *_sim_memory_args(), str(irq_elf)],
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
            check=False,
        )
        out = proc.stdout + proc.stderr
        if proc.returncode != 0:
            raise VerificationError(
                f"IRQ atomicity pass {target} exited {proc.returncode}:\n{out.strip()}"
            )
        expected_marker = f"VQ_SH_ELF_LT_1ME3B_IRQ_ATOM status=PASS target={target} hits=1"
        if expected_marker not in out:
            raise VerificationError(
                f"IRQ atomicity pass {target} missing {expected_marker!r}:\n{out.strip()}"
            )
        spec = _IrqPassSpec(target, trigger_pc, unmask_pc, expected_accepted, expected_handler)
        results.append(_verify_irq_report(spec, report_path, verbose=verbose))
    return results
