"""Process diagnostic command grammars (pgrep, pkill, ps, lsof, docker) for `hook.py`."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from _hook_commands import diagnostic_options
from _hook_shell import _basename, has_shell_meta

if TYPE_CHECKING:
    from collections.abc import Sequence

_DOCKER_ROOT_FLAGS = {"-D", "--debug", "--tls", "--tlsverify"}
_DOCKER_ROOT_DATA = {"-c", "--context", "-H", "--host", "-l", "--log-level"}
_DOCKER_ROOT_FILES = {"--config", "--tlscacert", "--tlscert", "--tlskey"}
_LSOF_SPEC: dict[str, Any] = {
    "flags": {*(prefix + char for prefix in "-+" for char in "?abCEhHlnNOPQRtUvVwX")},
    "data": {*(prefix + char for prefix in "-+" for char in "cdpu")},
    "files": {"+d", "+D", "-D", "-A", "-k", "-m", "+m", "-e", "+e"},
    "optional": {
        "-F": r"[a-zA-Z0-9]+",
        "-i": r"[46]?(?:TCP|UDP)?(?:[@:][^/\s]+)?",
        "-g": r"\^?[0-9,]+",
        "-L": r"[0-9]+",
        "+L": r"[0-9]+",
        "-o": r"[0-9]+",
        "-r": r"[0-9]+",
        "+r": r"[0-9]+",
        "-s": r"(?:TCP|UDP):[A-Z,^]+",
        "-S": r"[0-9]+",
        "-T": r"[qsfw]+",
    },
    # -D selects a cache function followed by an optional filename.
    # Its read and update forms remain protected, also in clusters.
    "plus": True,
    "file_prefixes": {"-D": "bru"},
}


def process_diagnostic_options(program: str) -> dict[str, Any] | None:
    """Closed process-tool grammars shared with the long-option safety check.

    Accepted data/flag names must not abbreviate a file option on another
    supported version. In procps-ng 3.3.17 and 4.0.4, --pid abbreviates
    --pidfile; its value therefore keeps file checks on every version.
    """
    if program in {"pgrep", "pkill"}:
        flags = {
            *("-" + char for char in "aAcfhHiIlLmnoqvVwx"),
            "--list-full",
            "--ignore-ancestors",
            "--count",
            "--full",
            "--ignore-case",
            "--list-name",
            "--logpidfile",
            "--newest",
            "--oldest",
            "--inverse",
            "--lightweight",
            "--exact",
            "--require-handler",
            "--mrelease",
            "--help",
            "--version",
        }
        data = {
            *("-" + char for char in "dGgOPpsuU"),
            "--delimiter",
            "--group",
            "--pgroup",
            "--older",
            "--parent",
            "--session",
            "--euid",
            "--uid",
            "--signal",
            "--queue",
            "--ns",
            "--nslist",
            "--cgroup",
            "--env",
        }
        if program == "pkill":
            flags |= {"-e", "--echo"}
        else:
            data |= {"-r", "--runstates"}
        return {
            "flags": flags,
            "data": data,
            "files": {"-F", "--pidfile", "--pid"},
            "terminals": {"-t", "--terminal"},
            "positional": "data",
        }
    if program == "ps":
        return {
            # -C and -M have different value contracts across ps dialects.
            "flags": {
                *("-" + char for char in "AacdeEfhHjlLmrSTvwxXyZ"),
                "--deselect",
                "--forest",
                "--headers",
                "--no-headers",
                "--no-heading",
                "--context",
                "--threads",
                "--help",
                "--version",
            },
            "data": {
                *("-" + char for char in "GgOopUu"),
                "--pid",
                "--ppid",
                "--sid",
                "--group",
                "--Group",
                "--user",
                "--User",
                "--format",
                "--sort",
                "--cols",
                "--columns",
                "--rows",
                "--lines",
                "--quick-pid",
            },
            "files": {"-n", "-N", "--namelist"},
            "terminals": {"-t", "--tty"},
            "positional": "ps",
        }
    return None


def _docker_subcommand(args: Sequence[str]) -> tuple[int, int, list[str]] | None:
    # Persistent Docker options can precede or follow the subcommand.
    index = 0
    while index < len(args) and args[index].startswith("-"):
        option = args[index].split("=", 1)[0]
        if option in _DOCKER_ROOT_DATA | _DOCKER_ROOT_FILES and "=" not in args[index]:
            index += 2
        elif option in _DOCKER_ROOT_FLAGS | _DOCKER_ROOT_DATA | _DOCKER_ROOT_FILES:
            index += 1
        else:
            # Other Docker commands retain the general file checks.
            return None
    command = list(args[index : index + 1])
    length = 1
    if command == ["container"]:
        command, length = list(args[index + 1 : index + 2]), 2
    if command not in (["ps"], ["ls"], ["stats"]):
        return None
    if command == ["ls"] and length != 2:
        return None
    return index, length, command


def _docker_diagnostic_files(
    args: Sequence[str], index: int, length: int, command: list[str]
) -> list[str]:
    flags = _DOCKER_ROOT_FLAGS | {"-a", "--all", "--no-trunc"}
    data = _DOCKER_ROOT_DATA | {"--format"}
    if command == ["stats"]:
        flags |= {"--no-stream"}
        positional = "data"
    else:
        flags |= {"-q", "--quiet", "-s", "--size", "--latest", "-l"}
        data |= {"-f", "--filter", "-n", "--last"}
        data.discard("-l")
        positional = "none"
    # Parse the root prefix separately so its -l log level keeps its meaning.
    root_spec: dict[str, Any] = {
        "flags": _DOCKER_ROOT_FLAGS,
        "data": _DOCKER_ROOT_DATA,
        "files": _DOCKER_ROOT_FILES,
        "positional": "none",
    }
    sub_spec: dict[str, Any] = {
        "flags": flags,
        "data": data,
        "files": _DOCKER_ROOT_FILES,
        "positional": positional,
    }
    return diagnostic_options(args[:index], root_spec) + diagnostic_options(
        args[index + length :], sub_spec
    )


def diagnostic_files(words: Sequence[str]) -> list[str] | None:
    """Explicit file accesses of supported process diagnostics, or None.

    This is an operand contract, not authorization to signal a process or
    access a Docker daemon. Shell execution is checked by the caller first.
    """
    program, args = _basename(words[0]), list(words[1:])
    if program not in {"pgrep", "pkill", "ps", "lsof", "docker"}:
        return None
    docker_info: tuple[int, int, list[str]] | None = None
    if program == "docker":
        docker_info = _docker_subcommand(args)
        if docker_info is None:
            return None
    # A data exemption must not hide shell pathname expansion or an unknown
    # parameter that could introduce an option with a file value.
    if any(has_shell_meta(word) for word in words):
        raise ValueError("dynamic arguments or pathname expansion")
    if (
        program == "pkill"
        and args
        and re.fullmatch(
            r"-(?:[0-9]+|(?:SIG)?(?:HUP|INT|QUIT|KILL|TERM|STOP|CONT|USR1|USR2))", args[0]
        )
    ):
        args = args[1:]
    profile = process_diagnostic_options(program)
    if profile is not None:
        return diagnostic_options(args, profile)
    if program == "lsof":
        return diagnostic_options(args, _LSOF_SPEC)
    if docker_info is None:
        return None
    index, length, command = docker_info
    return _docker_diagnostic_files(args, index, length, command)
