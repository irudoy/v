"""Filesystem, link, and Make command grammars for `tools/kb/hook.py`."""

from __future__ import annotations

import glob
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from _hook_shell import (
    ShellWord,
    _assignment,
    _basename,
    _expanduser_str,
    has_shell_meta,
    shell_value,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

PAGER_ENV = (
    "LESS",
    "MORE",
    "LESSOPEN",
    "LESSCLOSE",
    "LESSKEY",
    "LESSKEY_SYSTEM",
    "LESSKEYIN",
    "LESSKEYIN_SYSTEM",
    "LESSKEY_CONTENT",
    "LESSHISTFILE",
    "LESS_IS_MORE",
)
_DEV_PREFIXES = ("/dev/", "/dev/pts/", "/dev/tty", "/dev/pty")


def _split_option_parts(
    word: str, valued: set[str] | frozenset[str]
) -> list[tuple[str, str | None]]:
    if word.startswith("--"):
        option, separator, value = word.partition("=")
        return [(option, value if separator else None)]
    parts: list[tuple[str, str | None]] = []
    offset = 1
    while offset < len(word):
        option = word[0] + word[offset]
        offset += 1
        attached = (word[offset:] or None) if option in valued else None
        parts.append((option, attached))
        if attached is not None:
            break
    return parts


def _terminal_paths(value: str) -> list[str]:
    # BSD pgrep and ps probe device names; procps ps also stats absolute paths.
    # Lists and /dev-relative traversal must not hide a protected device path.
    result: list[str] = []
    for name in value.split(","):
        if Path(name).is_absolute():
            result.append(name)
        else:
            result.extend(prefix + name for prefix in _DEV_PREFIXES)
    return result


def _consume_valued_option(
    option: str,
    attached: str | None,
    args: Sequence[str],
    index: int,
    spec: Mapping[str, Any],
) -> tuple[int, str, list[str]]:
    val = attached
    if val is None:
        if index == len(args):
            raise ValueError(f"{option} requires a value")
        val = args[index]
        index += 1
    if (
        option in spec.get("data", ())
        and bool(spec.get("literal_data", False))
        and has_shell_meta(val)
    ):
        raise ValueError(f"{option} requires literal data")
    found: list[str] = []
    if option in spec.get("terminals", ()):
        found.extend(_terminal_paths(val))
    if option in spec.get("files", ()):
        prefixes = (spec.get("file_prefixes") or {}).get(option, "")
        if val[:1] in prefixes and val[1:]:
            found.append(val[1:])
        found.append(val)
    return index, val, found


def _consume_optional_option(
    option: str,
    attached: str | None,
    args: Sequence[str],
    index: int,
    spec: Mapping[str, Any],
) -> tuple[int, str | None]:
    pattern = (spec.get("optional") or {})[option]
    attached_only = spec.get("attached_only", ())
    val = attached
    if (
        val is None
        and option not in attached_only
        and index < len(args)
        and re.fullmatch(pattern, args[index])
    ):
        val = args[index]
        index += 1
    if val is not None and not re.fullmatch(pattern, val):
        raise ValueError(f"unsupported {option} value")
    return index, val


def _consume_option_part(
    option: str,
    attached: str | None,
    args: Sequence[str],
    index: int,
    spec: Mapping[str, Any],
) -> tuple[int, str | None, list[str]]:
    if option in spec.get("flags", ()):
        if attached is not None:
            raise ValueError(f"{option} takes no value")
        return index, None, []
    if (
        option in spec.get("data", ())
        or option in spec.get("files", ())
        or option in spec.get("terminals", ())
    ):
        return _consume_valued_option(option, attached, args, index, spec)
    if option in (spec.get("optional") or {}):
        next_index, val = _consume_optional_option(option, attached, args, index, spec)
        return next_index, val, []
    raise ValueError(f"unsupported option {option}")


def _record_positional(
    word: str,
    positional: str,
    paths: list[str],
    positionals: list[str] | None,
) -> bool:
    if positional in {"files", "data"}:
        if positional == "files":
            paths.append(word)
        if positionals is not None:
            positionals.append(word)
        return True
    if positional == "none":
        raise ValueError("unexpected positional argument")
    if positional == "ps" and not re.fullmatch(r"[0-9,]+|[aAcdeEfghHjlLmnrSTuvwxXyZ]+", word):
        raise ValueError("unsupported ps selector")
    return False


def diagnostic_options(
    args: Sequence[str],
    spec: Mapping[str, Any],
    *,
    recorded: list[tuple[str, str | None]] | None = None,
    positionals: list[str] | None = None,
) -> list[str]:
    """File operands of a closed option grammar, including short clusters.

    Optional values are consumed only when their finite lexical form matches.
    An unsupported option never receives a general data exemption.
    """
    positional = spec.get("positional", "files")
    options_first = bool(spec.get("options_first", False))
    valued = (
        set(spec.get("data", ()))
        | set(spec.get("files", ()))
        | set(spec.get("optional") or {})
        | set(spec.get("terminals", ()))
    )
    prefixes = ("-", "+") if bool(spec.get("plus", False)) else ("-",)
    paths: list[str] = []
    index, options, positional_seen = 0, True, False
    while index < len(args):
        word = args[index]
        index += 1
        if options and word == "--":
            if options_first and positional_seen:
                raise ValueError("option terminator follows a filename")
            options = False
        elif options and word.startswith(prefixes) and word != "-":
            if options_first and positional_seen:
                raise ValueError("options must precede filenames")
            for option, raw_value in _split_option_parts(word, valued):
                attached = ShellWord.copy_flags(raw_value, word) if raw_value is not None else None
                index, parsed_value, found = _consume_option_part(
                    option, attached, args, index, spec
                )
                paths.extend(found)
                if recorded is not None:
                    recorded.append((option, parsed_value))
        else:
            positional_seen = (
                _record_positional(word, positional, paths, positionals) or positional_seen
            )
    return paths


def _fs_contract(
    mode: str,
    flags: str = "",
    data: str = "",
    **extra: set[str],
) -> dict[str, Any]:
    return {
        "mode": mode,
        "flags": {*("-" + char for char in flags), *extra.get("long_flags", set())},
        "data": {*("-" + char for char in data), *extra.get("long_data", set())},
        "files": set(extra.get("files", set())),
    }


def filesystem_profiles() -> dict[str, dict[str, Any]]:
    """Finite CLI subsets from the installed macOS 27.2 manual pages.

    Unlisted options, abbreviations and indirect modes receive no exemption.
    Mutating commands conservatively check their source operands as edits too.
    """
    return {
        "cat": _fs_contract("read", "belnstuv"),
        "head": _fs_contract("read", data="nc", long_data={"--lines", "--bytes"}),
        "tail": _fs_contract("read", "Ffrqv", data="bcn"),
        "cut": _fs_contract("read", "nsw", data="bcdf"),
        "sort": _fs_contract(
            "read",
            "bcCdfghiRMmnrsuVz",
            data="kSt",
            files={"-o", "--output", "-T", "--temporary-directory"},
            long_flags={"--help", "--version"},
        ),
        "wc": _fs_contract("read", "Lclmw"),
        # Recursive/dereferencing and cross-dialect valued flags stay absent.
        "ls": _fs_contract("read", "@ABCFGHOPSUWabcdefghiklmnopqrstuvxy1%,"),
        "find": {
            "mode": "read",
            "flags": {"-print"},
            "files": set(),
            "data": {"-name", "-iname", "-path", "-type", "-maxdepth", "-mindepth"},
        },
        # Logging, key files, tags and startup commands are not in the subset.
        "less": _fs_contract(
            "read", "cCeEfFgGiIJmMnNqQrRsSuUVwWX~", long_flags={"--help", "--version"}
        ),
        "more": _fs_contract("read"),
        "od": _fs_contract("read", "aBbcDdeFfHhIiLlOosvXx", data="AjNt"),
        "xxd": _fs_contract("read", "abCdeEhipruv", data="cglnosR"),
        "strings": _fs_contract("read", "ao", data="nt"),
        "cmp": _fs_contract(
            "read",
            "bhlsxz",
            data="in",
            long_flags={"--print-bytes", "--verbose", "--silent", "--quiet"},
            long_data={"--ignore-initial", "--bytes"},
        ),
        "diff": _fs_contract(
            "read",
            "aBbcdefinpqTtuwy",
            data="ACDFILUWx",
            files={"-X", "--exclude-from"},
            long_flags={
                "--brief",
                "--ed",
                "--forward-ed",
                "--expand-tabs",
                "--ignore-all-space",
                "--ignore-case",
                "--ignore-space-change",
                "--ignore-blank-lines",
                "--initial-tab",
                "--minimal",
                "--no-dereference",
                "--normal",
                "--rcs",
                "--show-c-function",
                "--strip-trailing-cr",
                "--text",
                "--side-by-side",
            },
            long_data={
                "--algorithm",
                "--ifdef",
                "--ignore-matching-lines",
                "--show-function-line",
                "--label",
                "--tabsize",
                "--width",
            },
        ),
        "cp": _fs_contract("edit", "acfinpPHLNRsvXxl"),
        "mv": _fs_contract("edit", "finhv"),
        "rm": _fs_contract("edit", "dfiIRrvWx"),
        "tee": _fs_contract("edit", "ai"),
        "touch": _fs_contract("edit", "achm", data="Adt", files={"-r"}),
        "truncate": _fs_contract("edit", "c", data="s", files={"-r"}),
        "install": _fs_contract("edit", "CcdpUv", data="mog"),
    }


def find_paths(args: Sequence[str], profile: Mapping[str, Any]) -> list[str]:
    """Starting paths and metadata-only predicates from the installed find(1)."""
    items = list(args[1:] if list(args[:1]) == ["--"] else args)
    paths: list[str] = []
    index = 0
    while (
        index < len(items)
        and not items[index].startswith("-")
        and items[index] not in {"!", "(", ")"}
    ):
        paths.append(items[index])
        index += 1
    if not paths:
        raise ValueError("find requires explicit starting paths; prefix dash names with ./")
    while index < len(items):
        option, index = items[index], index + 1
        if option in profile["flags"]:
            continue
        if option not in profile["data"] or index == len(items):
            raise ValueError(f"unsupported or incomplete find predicate {option}")
        value, index = items[index], index + 1
        if has_shell_meta(value):
            raise ValueError("find predicates require literal data; quote patterns")
        if option in {"-maxdepth", "-mindepth"} and not re.fullmatch(r"[0-9]+", value):
            raise ValueError("find depth requires a nonnegative integer")
        if option == "-type" and value not in set("bcdflps"):
            raise ValueError("unsupported find file type")
    return paths


def _is_dot_dir(path: str) -> bool:
    """Whether a path ends in a dot or root directory component."""
    return path in {".", "..", "/"} or path.endswith(("/.", "/.."))


def _resolve_fs_words(words: Sequence[str], variables: dict[str, str]) -> list[str]:
    resolved: list[str] = []
    for word in words:
        value = shell_value(word, variables)
        if getattr(word, "expansion", False):
            raise ValueError("command substitution in a filesystem argument")
        if getattr(word, "parameter", False) and (
            re.search(r"[$`\s*?\[{}]", value) or value == word
        ):
            raise ValueError("unresolved or splitting variable expansion")
        if value.startswith("@"):
            raise ValueError("response-file syntax")
        resolved.append(value)
    return resolved


def _validate_xxd_args(args: Sequence[str], data_options: set[str]) -> None:
    # xxd's lazy option parser does not have getopt short clusters.
    # Accept separate canonical short options and their next-word values.
    value_next, terminated = False, False
    for value in args:
        if value_next:
            value_next = False
        elif value == "--":
            terminated = True
        elif not terminated and value.startswith("-") and value != "-":
            if len(value) != 2:
                raise ValueError("xxd requires separate canonical short options")
            value_next = value in data_options


def _copy_move_operations(
    program: str,
    paths: list[str],
    seen: list[tuple[str, str | None]],
    cwd: Path,
) -> list[tuple[str, Any]]:
    if program == "install" and any(option == "-d" for option, _ in seen):
        return []
    if len(paths) < 2:
        raise ValueError(f"{program} requires sources and a destination")
    sources, target = paths[:-1], paths[-1]
    if any(glob.has_magic(path) or getattr(path, "brace", False) for path in sources):
        raise ValueError("copy/move/install requires literal sources")
    recursive = program == "cp" and any(option in {"-R", "-a"} for option, _ in seen)
    if recursive and any(option == "-L" for option, _ in seen):
        raise ValueError("recursive cp with -L is unsupported")
    dir_sources = [path for path in sources if (cwd / _expanduser_str(path)).is_dir()]
    if dir_sources and (program == "install" or (program == "cp" and not recursive)):
        raise ValueError(f"{program} requires literal non-directory sources")
    target_is_dir = (
        (cwd / _expanduser_str(target)).is_dir() or target.endswith("/") or len(sources) > 1
    )
    no_follow_target = program == "mv" and any(option == "-h" for option, _ in seen)
    extra: list[tuple[str, Any]] = []
    if target_is_dir:
        constructed = [
            str(Path(target) / Path(source).name)
            for source in sources
            if not (_is_dot_dir(source) or (program == "cp" and source.endswith("/")))
        ]
        if constructed:
            extra.append(("edit", constructed))
    if program == "mv" or recursive:
        scope_paths, copy_pairs = _recursive_move_scopes(
            program, sources, target, target_is_dir=target_is_dir, no_follow=no_follow_target
        )
        extra.append(("edit_scope", scope_paths))
        if copy_pairs:
            extra.append(("copy_dir", copy_pairs))
    return extra


def _recursive_move_scopes(
    program: str,
    sources: list[str],
    target: str,
    *,
    target_is_dir: bool,
    no_follow: bool,
) -> tuple[list[str], list[tuple[str, str]]]:
    scope_paths = list(sources)
    copy_pairs: list[tuple[str, str]] = []
    for source in sources:
        contents_only = program == "cp" and (source.endswith("/") or _is_dot_dir(source))
        if contents_only or _is_dot_dir(source) or not target_is_dir:
            dest = target
        else:
            if no_follow:
                scope_paths.append(target)
            dest = str(Path(target) / Path(source).name)
        scope_paths.append(dest)
        if program == "cp":
            copy_pairs.append((source, dest))
    return scope_paths, copy_pairs


def _validate_fs_operands(
    program: str,
    paths: list[str],
    cwd: Path,
) -> None:
    if program not in {"cat", "xxd"} and "-" in paths:
        raise ValueError("ambiguous '-' file operand; use an explicit filename")
    if program == "xxd" and len(paths) > 2:
        raise ValueError("xxd accepts at most an input and output file")
    if program in {"less", "more"} and any(path.startswith("+") for path in paths):
        raise ValueError("pager startup command")
    if program == "strings" and any("(" in path or ")" in path for path in paths):
        raise ValueError("archive-member syntax")
    if program == "diff" and any((cwd / path).is_dir() for path in paths):
        raise ValueError("diff requires individual files; directory comparisons are unsupported")


def _extra_fs_operations(
    program: str,
    paths: list[str],
    seen: list[tuple[str, str | None]],
    context: tuple[Mapping[str, Any], Mapping[str, str], Path],
) -> list[tuple[str, Any]]:
    profile, environment, cwd = context
    extra: list[tuple[str, Any]] = []
    if program == "ls" and not paths:
        extra.append(("read", [str(cwd)]))
    elif program == "sort":
        extra.append(
            (
                "edit",
                [
                    value
                    for option, value in seen
                    if option in profile["files"] and value is not None
                ],
            )
        )
        if environment.get("TMPDIR", ""):
            extra.append(("edit", [environment["TMPDIR"]]))
    elif program == "xxd":
        extra.append(("edit", paths[1:]))
    elif program == "rm" and (
        any(option in {"-d", "-R", "-r"} for option, _ in seen)
        or any((cwd / _expanduser_str(path)).is_dir() for path in paths)
    ):
        extra.append(("edit_scope", paths))
    elif program in {"cp", "mv", "install"}:
        extra.extend(_copy_move_operations(program, paths, seen, cwd))
    return extra


def filesystem_operations(
    words: Sequence[str],
    variables: dict[str, str],
    cwd: Path,
    environment: Mapping[str, str] | None = None,
) -> list[tuple[str, Any]] | None:
    """Explicit file checks for a supported filesystem command, or None.

    Sources, references and destinations retain path checks. Only confirmed
    data positions receive exemptions. Directory mutations (`rm -r/-R/-d`,
    `mv`, and `cp -R/-a`) require protected edit-scope checks; dereferencing
    recursive copies (`cp -RL`/`-r`) and indirect modes remain refused.
    """
    program = _basename(shell_value(words[0], variables))
    profile = filesystem_profiles().get(program)
    if profile is None:
        return None
    env = variables if environment is None else environment
    if program in {"less", "more"}:
        configured = next((name for name in PAGER_ENV if env.get(name, "")), None)
        if configured is not None:
            raise ValueError(f"pager configuration via {configured}")
    resolved = _resolve_fs_words(words, variables)
    mode = profile.pop("mode")
    if program == "find":
        return [(mode, find_paths(resolved[1:], profile))]
    seen: list[tuple[str, str | None]] = []
    args = resolved[1:]
    # These manuals document the initial legacy -number spelling.
    if program in {"strings", "head", "tail"} and args and re.fullmatch(r"-[0-9]+", args[0]):
        args = args[1:]
    if program == "xxd":
        _validate_xxd_args(args, profile["data"])
    spec = {**profile, "literal_data": True, "options_first": True}
    paths = diagnostic_options(args, spec, recorded=seen)
    _validate_fs_operands(program, paths, cwd)
    operations: list[tuple[str, Any]] = [(mode, paths)]
    operations.extend(_extra_fs_operations(program, paths, seen, (profile, env, cwd)))
    return operations


def link_targets(args: Sequence[str], cwd: Path) -> list[str]:
    """The paths that `ln` links to: a relative target resolves against the
    directory of its link, not against the working directory."""
    directory: str | None = None
    values: list[str] = []
    index, done = 0, False
    while index < len(args):
        word = args[index]
        index += 1
        # After `--` every word is an operand, also one that starts with `-`.
        if done or not word.startswith("-"):
            values.append(word)
        elif word == "--":
            done = True
        elif word in {"-t", "--target-directory"} and index < len(args):
            directory = args[index]
            index += 1
        elif word.startswith("--target-directory="):
            directory = word.split("=", 1)[1]
    if directory is None and len(values) > 1:
        link, values = values[-1], values[:-1]
        directory = link if link.endswith("/") or (cwd / link).is_dir() else str(Path(link).parent)
    base = cwd / _expanduser_str(directory or ".")
    return [value if Path(value).is_absolute() else str(base / value) for value in values]


def make_operands(words: Sequence[str], cwd: Path, root: Path) -> list[str]:
    """Repository correspondence exports keep their native runner input role.

    Other Make arguments retain conservative checks. Export values are single
    literal argv assignments, never recipe text or Make expressions.
    """
    args = words[1:]
    if any(word.startswith("-") for word in args):
        raise ValueError("Make options and alternate makefiles are unsupported")
    targets = [word for word in args if not _assignment(word)]
    native = (
        cwd.resolve() == root
        and bool(targets)
        and all(word in {"rom-correspondence", "census-homology"} for word in targets)
    )
    kept = [words[0]]
    for word in args:
        key, separator, value = word.partition("=")
        if (
            native
            and separator
            and key in {"CORRESPONDENCE_SOURCE_EXPORT", "CORRESPONDENCE_TARGET_EXPORT"}
        ):
            if value.startswith("-"):
                raise ValueError(f"{key} must not start with '-' (prefix the directory with './')")
            if has_shell_meta(word) or not re.fullmatch(r"[A-Za-z0-9_./-]+", value):
                raise ValueError("correspondence exports require literal directory paths")
            # The trusted recipe consumes these directories as input. No
            # option, output variable or recipe override receives this role.
            continue
        kept.append(word)
    return kept
