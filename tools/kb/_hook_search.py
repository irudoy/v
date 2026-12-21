"""Search, git-grep, and stream editor command grammars for `tools/kb/hook.py`."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from _hook_commands import diagnostic_options
from _hook_shell import ShellWord, _basename, candidates, has_shell_meta, shell_value

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

# Search programs whose default input directory also needs a check.
SEARCHERS = {"ack", "ag", "egrep", "fgrep", "grep", "rg"}

_GIT_GREP_FLAGS = {
    *("-" + char for char in "aIiwvhHEGPFnLlzocqprW"),
    "--text",
    "--ignore-case",
    "--word-regexp",
    "--invert-match",
    "--full-name",
    "--extended-regexp",
    "--basic-regexp",
    "--perl-regexp",
    "--fixed-strings",
    "--line-number",
    "--column",
    "--files-with-matches",
    "--files-without-match",
    "--null",
    "--only-matching",
    "--count",
    "--all-match",
    "--quiet",
    "--break",
    "--heading",
    "--show-function",
    "--function-context",
    "--cached",
    "--untracked",
    "--no-index",
    "--exclude-standard",
    "--no-exclude-standard",
    "--recursive",
    "--no-recursive",
    "--no-textconv",
    "--no-color",
    "--and",
    "--or",
    "--not",
}
_GIT_GREP_DATA = {
    "-e",
    "-A",
    "-B",
    "-C",
    "-m",
    "--after-context",
    "--before-context",
    "--context",
    "--max-count",
    "--max-depth",
    "--threads",
}
_GIT_GREP_FILES = {"-f"}


def file_operands(
    words: Sequence[str], environment: Mapping[str, str] | None = None
) -> tuple[str, list[str], list[str]]:
    program = _basename(words[0])
    if program in SEARCHERS:
        files, scopes = search_operands(words, environment)
        return "read", files, scopes
    # Unknown utilities have no data or option exemptions: BSD utilities may
    # treat any dash-prefixed word as a file after their option boundary.
    env = dict(environment) if environment is not None else {}
    return (
        "unknown",
        [part for word in words for part in candidates(shell_value(word, env))],
        [],
    )


@dataclass
class _EditorState:
    files: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    script: bool = False
    positional_script: bool = False
    inputs: bool = False
    terminated: bool = False
    mode: str = "read"


def _apply_editor_option(option: str, value: str, state: _EditorState) -> None:
    if option == "f":
        state.files.append(value)
        state.script = True
        return
    if has_shell_meta(value):
        raise ValueError("editor options require literal data")
    if option == "e":
        state.sources.append(value)
        state.script = True
    elif option in {"i", "I"}:
        if value:
            raise ValueError("editor backup suffixes are unsupported")
        state.mode = "edit"


def _parse_editor_options(
    words: Sequence[str],
    index: int,
    word: str,
    spec: tuple[set[str], set[str]],
    state: _EditorState,
) -> int:
    flags, values = spec
    rest = word[1:]
    while rest:
        option, rest = rest[0], rest[1:]
        if option in flags:
            continue
        if option not in values:
            raise ValueError(f"unsupported editor option -{option}")
        if rest:
            value: str = ShellWord.copy_flags(rest, word)
        elif index < len(words):
            value, index = words[index], index + 1
        else:
            raise ValueError(f"-{option} requires a value")
        rest = ""
        _apply_editor_option(option, value, state)
    return index


def _record_editor_script(word: str, state: _EditorState, *, positional: bool) -> None:
    if has_shell_meta(word):
        raise ValueError("the editor program must be literal")
    state.sources.append(word)
    state.script = True
    if positional:
        state.positional_script = True


def editor_inputs(words: Sequence[str]) -> tuple[str, list[str], list[str]]:
    """Closed sed/awk option subsets from the installed manual pages.

    A positional program closes option parsing. An explicit terminator keeps
    later words as filenames; BSD sed may also open the terminator itself.
    In-place edits accept an empty backup suffix only.
    """
    sed = _basename(words[0]) == "sed"
    spec = (set("EHalnru") if sed else set(), set("efiI") if sed else set("Fvf"))
    state = _EditorState()
    index = 1
    while index < len(words):
        word = words[index]
        index += 1
        if not state.terminated and not state.inputs and word == "--":
            if state.script:
                state.files.append(word)
            state.terminated = True
        elif state.terminated:
            if state.script:
                state.files.append(word)
            else:
                _record_editor_script(word, state, positional=False)
        elif word.startswith("-") and word != "-":
            if state.positional_script or state.inputs:
                raise ValueError(
                    "editor options must precede the positional program and input files"
                )
            index = _parse_editor_options(words, index, word, spec, state)
        elif not state.script:
            _record_editor_script(word, state, positional=True)
        else:
            state.files.append(word)
            state.inputs = True
    if not state.script:
        raise ValueError("an editor program is required")
    return state.mode, state.files, state.sources


def editor_file_actions(source: str, program: str) -> bool:
    """Finite embedded I/O forms; ordinary formatting text has no file operands."""
    if program != "sed":
        return bool(re.search(r">|\b(?:getline|system)\b|@(?:include|load)\b", source))
    for command in re.split(r"[;\n]", source):
        match = re.match(r"\s*(?:[\d$,!]+|/[^/]*/)?\s*s([^\w\s])", command)
        if match:
            # Skip the two delimited data fields; only flags can add I/O.
            fields = re.split(r"(?<!\\)" + re.escape(match[1]), command[match.end() :], maxsplit=2)
            if len(fields) == 3 and re.fullmatch(r"[gpiImM\d\s]*", fields[2]):
                continue
        # Unrecognized programs keep the conservative check of explicit paths.
        return True
    return False


def search_profile(program: str) -> dict[str, Any] | None:
    """Literal search subsets of the installed grep(1) and rg --help.

    File values and pattern values share cluster parsing, but only patterns
    are data. External preprocessors and link-following modes stay absent.
    """
    files = {"-f", "--file"}
    data = {
        "-e",
        "--regexp",
        "-A",
        "-B",
        "-C",
        "-m",
        "--after-context",
        "--before-context",
        "--context",
        "--max-count",
    }
    if program in {"grep", "egrep", "fgrep"}:
        flags = set("abcEFGHhIiLlnoOpqRrsvwxyUuVz")
        long_flags = {
            "--text",
            "--byte-offset",
            "--count",
            "--extended-regexp",
            "--fixed-strings",
            "--basic-regexp",
            "--no-filename",
            "--ignore-case",
            "--files-without-match",
            "--files-with-matches",
            "--line-buffered",
            "--line-number",
            "--only-matching",
            "--quiet",
            "--silent",
            "--recursive",
            "--no-messages",
            "--binary",
            "--version",
            "--invert-match",
            "--word-regexp",
            "--line-regexp",
            "--null-data",
        }
        data |= {
            "-D",
            "-d",
            "--binary-files",
            "--devices",
            "--directories",
            "--exclude",
            "--exclude-dir",
            "--include",
            "--include-dir",
            "--label",
        }
    elif program == "rg":
        flags = set("sFivxUPSawbnNI0opqHclhV.")
        long_flags = {
            "--case-sensitive",
            "--fixed-strings",
            "--ignore-case",
            "--invert-match",
            "--line-regexp",
            "--multiline",
            "--pcre2",
            "--smart-case",
            "--text",
            "--word-regexp",
            "--byte-offset",
            "--line-number",
            "--no-line-number",
            "--no-filename",
            "--null",
            "--only-matching",
            "--pretty",
            "--quiet",
            "--with-filename",
            "--count",
            "--count-matches",
            "--files-with-matches",
            "--files-without-match",
            "--json",
            "--stats",
            "--files",
            "--hidden",
            "--no-config",
            "--help",
            "--version",
        }
        data |= {
            "-E",
            "-j",
            "-g",
            "-d",
            "-t",
            "-T",
            "-M",
            "-r",
            "--encoding",
            "--threads",
            "--glob",
            "--iglob",
            "--max-depth",
            "--type",
            "--type-not",
            "--max-columns",
            "--replace",
            "--engine",
            "--colors",
            "--color",
            "--sort",
            "--sortr",
            "--path-separator",
            "--type-add",
            "--type-clear",
        }
        files.add("--ignore-file")
    else:
        return None
    optional = (
        {} if program == "rg" else {"--color": "auto|always|never", "--colour": "auto|always|never"}
    )
    return {
        "flags": {*("-" + char for char in flags), *long_flags},
        "data": data,
        "files": files,
        "optional": optional,
        "attached_only": set(optional),
        "options_first": program != "rg",
    }


def search_operands(
    words: Sequence[str], environment: Mapping[str, str] | None = None
) -> tuple[list[str], list[str]]:
    """Read paths and recursive search scopes, preserving explicit patterns."""
    program = _basename(words[0])
    profile = search_profile(program)
    if profile is None:
        # No documented pattern exemption for other search dialects.
        return [part for word in words[1:] for part in candidates(word)], []
    env: Mapping[str, str] = os.environ if environment is None else environment
    control = "RIPGREP_CONFIG_PATH" if program == "rg" else "GREP_OPTIONS"
    if env.get(control, ""):
        raise ValueError(f"search configuration via {control}")
    args: list[str] = []
    for word in words[1:]:
        if has_shell_meta(word):
            raise ValueError("search arguments require literal words; quote patterns")
        args.append(word)
    seen: list[tuple[str, str | None]] = []
    positionals: list[str] = []
    spec = {**profile, "positional": "data", "literal_data": True}
    paths = diagnostic_options(args, spec, recorded=seen, positionals=positionals)
    recursive = program != "rg" and any(
        option in {"-r", "-R", "--recursive"}
        or (option in {"-d", "--directories"} and value == "recurse")
        for option, value in seen
    )
    pattern = any(option in {"-e", "--regexp", "-f", "--file", "--files"} for option, _ in seen)
    # An empty search scope defaults to cwd even with pattern files.
    inputs = (positionals if pattern else positionals[1:]) or ["."]
    return (paths, inputs) if recursive else (paths + inputs, [])


def _git_grep_needs_value(word: str) -> bool:
    valued = _GIT_GREP_DATA | _GIT_GREP_FILES
    if word.startswith("--"):
        option, separator, _ = word.partition("=")
        return option in valued and not separator
    for offset, char in enumerate(word[1:], 2):
        if "-" + char in valued:
            return offset == len(word)
    return False


def _git_grep_prefix(args: Sequence[str]) -> tuple[list[str], int]:
    prefix: list[str] = []
    index = 0
    while index < len(args):
        word = args[index]
        if word in {"(", ")"}:
            index += 1
            continue
        if word == "--" or not word.startswith("-") or word == "-":
            break
        prefix.append(word)
        index += 1
        if _git_grep_needs_value(word):
            if index == len(args):
                raise ValueError("missing git grep option value")
            prefix.append(args[index])
            index += 1
    return prefix, index


def git_grep_operands(args: Sequence[str]) -> tuple[list[str], list[str]]:
    """Pattern files and search scopes of the installed git-grep(1) subset.

    Options and explicit expressions precede revisions. Only -- introduces
    pathspecs; earlier operands may be revisions and cannot narrow the scope.
    """
    if any(has_shell_meta(word) for word in args):
        raise ValueError("git grep requires literal arguments; quote patterns and pathspecs")
    prefix, index = _git_grep_prefix(args)
    optional = {"--color": "auto|always|never"}
    seen: list[tuple[str, str | None]] = []
    spec: dict[str, Any] = {
        "flags": _GIT_GREP_FLAGS,
        "data": _GIT_GREP_DATA,
        "files": _GIT_GREP_FILES,
        "optional": optional,
        "attached_only": set(optional),
        "literal_data": True,
    }
    paths = diagnostic_options(prefix, spec, recorded=seen)
    explicit = any(option in {"-e", "-f"} for option, _ in seen)
    rest = list(args[index:])
    if not explicit:
        if not rest or rest[0] == "--":
            raise ValueError("git grep requires a pattern")
        rest = rest[1:]
    marker = rest.index("--") if "--" in rest else len(rest)
    revisions = rest[:marker]
    if any(
        not re.fullmatch(r"[A-Za-z0-9_./@~^{}+-]+", value) or value.startswith("-")
        for value in revisions
    ):
        raise ValueError(
            "unsupported revision/expression; use explicit -e patterns and -- pathspecs"
        )
    scopes = rest[marker + 1 :] if marker < len(rest) else []
    return paths, scopes or ["."]
