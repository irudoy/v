"""Command option grammars (filesystem, diagnostics, search, editor, make) for `tools/kb/hook.py`."""

import glob
import os
from pathlib import Path
import re

from _hook_shell import ShellWord, _assignment, candidates, shell_value

# Search programs whose default input directory also needs a check.
SEARCHERS = {"ack", "ag", "egrep", "fgrep", "grep", "rg"}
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


def diagnostic_options(
    args,
    *,
    flags=(),
    data=(),
    files=(),
    optional=None,
    positional="files",
    plus=False,
    file_prefixes=None,
    terminals=(),
    recorded=None,
    literal_data=False,
    options_first=False,
    positionals=None,
    attached_only=(),
):
    """File operands of a closed option grammar, including short clusters.

    Optional values are consumed only when their finite lexical form matches.
    An unsupported option never receives a general data exemption.
    """
    optional = optional or {}
    paths, index, options, positional_seen = [], 0, True, False
    while index < len(args):
        word = args[index]
        index += 1
        if options and word == "--":
            if options_first and positional_seen:
                raise ValueError("option terminator follows a filename")
            options = False
            continue
        if options and word.startswith(("-", "+") if plus else ("-",)) and word != "-":
            if options_first and positional_seen:
                raise ValueError("options must precede filenames")
            if word.startswith("--"):
                option, separator, value = word.partition("=")
                parts = [(option, value if separator else None)]
            else:
                parts = []
                offset = 1
                while offset < len(word):
                    option = word[0] + word[offset]
                    offset += 1
                    value = None
                    if (
                        option in data
                        or option in files
                        or option in optional
                        or option in terminals
                    ):
                        value = word[offset:] or None
                    parts.append((option, value))
                    if value is not None:
                        break
            for option, value in parts:
                if value is not None:
                    value = ShellWord(
                        value,
                        **{
                            key: getattr(word, key, False)
                            for key in ("parameter", "expansion", "brace", "wildcard")
                        },
                    )
                if option in flags:
                    if value is not None:
                        raise ValueError(f"{option} takes no value")
                elif option in data or option in files or option in terminals:
                    if value is None:
                        if index == len(args):
                            raise ValueError(f"{option} requires a value")
                        value = args[index]
                        index += 1
                    if (
                        option in data
                        and literal_data
                        and any(
                            getattr(value, key, False)
                            for key in ("parameter", "expansion", "brace", "wildcard")
                        )
                    ):
                        raise ValueError(f"{option} requires literal data")
                    if option in terminals:
                        # BSD pgrep and ps probe device names; procps ps
                        # also stats absolute paths. Lists and /dev-relative
                        # traversal must not hide a protected device path.
                        for name in value.split(","):
                            paths.extend(
                                [name]
                                if os.path.isabs(name)
                                else [
                                    prefix + name
                                    for prefix in ("/dev/", "/dev/pts/", "/dev/tty", "/dev/pty")
                                ]
                            )
                    if option in files:
                        prefixes = (file_prefixes or {}).get(option, "")
                        if value[:1] in prefixes and value[1:]:
                            paths.append(value[1:])
                        paths.append(value)
                elif option in optional:
                    pattern = optional[option]
                    if (
                        value is None
                        and option not in attached_only
                        and index < len(args)
                        and re.fullmatch(pattern, args[index])
                    ):
                        value = args[index]
                        index += 1
                    if value is not None and not re.fullmatch(pattern, value):
                        raise ValueError(f"unsupported {option} value")
                else:
                    raise ValueError(f"unsupported option {option}")
                if recorded is not None:
                    recorded.append((option, value))
        elif positional in {"files", "data"}:
            if positional == "files":
                paths.append(word)
            if positionals is not None:
                positionals.append(word)
            positional_seen = True
        elif positional == "none":
            raise ValueError("unexpected positional argument")
        elif positional == "ps" and not re.fullmatch(r"[0-9,]+|[aAcdeEfghHjlLmnrSTuvwxXyZ]+", word):
            raise ValueError("unsupported ps selector")
    return paths


def filesystem_profiles():
    """Finite CLI subsets from the installed macOS 27.2 manual pages.

    Unlisted options, abbreviations and indirect modes receive no exemption.
    Mutating commands conservatively check their source operands as edits too.
    """

    def contract(mode, flags="", data="", files=(), long_flags=(), long_data=()):
        return dict(
            mode=mode,
            flags={*("-" + char for char in flags), *long_flags},
            data={*("-" + char for char in data), *long_data},
            files=set(files),
        )

    return {
        "cat": contract("read", "belnstuv"),
        "head": contract("read", data="nc", long_data={"--lines", "--bytes"}),
        "tail": contract("read", "Ffrqv", "bcn"),
        "cut": contract("read", "nsw", "bcdf"),
        "sort": contract(
            "read",
            "bcCdfghiRMmnrsuVz",
            "kSt",
            {"-o", "--output", "-T", "--temporary-directory"},
            {"--help", "--version"},
        ),
        "wc": contract("read", "Lclmw"),
        # Recursive/dereferencing and cross-dialect valued flags stay absent.
        "ls": contract("read", "@ABCFGHOPSUWabcdefghiklmnopqrstuvxy1%,"),
        "find": dict(
            mode="read",
            flags={"-print"},
            files=set(),
            data={"-name", "-iname", "-path", "-type", "-maxdepth", "-mindepth"},
        ),
        # Logging, key files, tags and startup commands are not in the subset.
        "less": contract(
            "read", "cCeEfFgGiIJmMnNqQrRsSuUVwWX~", long_flags={"--help", "--version"}
        ),
        "more": contract("read"),
        "od": contract("read", "aBbcDdeFfHhIiLlOosvXx", "AjNt"),
        "xxd": contract("read", "abCdeEhipruv", "cglnosR"),
        "strings": contract("read", "ao", "nt"),
        "cmp": contract(
            "read",
            "bhlsxz",
            "in",
            long_flags={"--print-bytes", "--verbose", "--silent", "--quiet"},
            long_data={"--ignore-initial", "--bytes"},
        ),
        "diff": contract(
            "read",
            "aBbcdefinpqTtuwy",
            "ACDFILUWx",
            {"-X", "--exclude-from"},
            {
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
            {
                "--algorithm",
                "--ifdef",
                "--ignore-matching-lines",
                "--show-function-line",
                "--label",
                "--tabsize",
                "--width",
            },
        ),
        "cp": contract("edit", "acfinpPHLNRsvXxl"),
        "mv": contract("edit", "finhv"),
        "rm": contract("edit", "dfiIRrvWx"),
        "tee": contract("edit", "ai"),
        "touch": contract("edit", "achm", "Adt", {"-r"}),
        "truncate": contract("edit", "c", "s", {"-r"}),
        "install": contract("edit", "CcdpUv", "mog"),
    }


def find_paths(args, profile):
    """Starting paths and metadata-only predicates from the installed find(1)."""
    args = list(args[1:] if args[:1] == ["--"] else args)
    paths, index = [], 0
    while (
        index < len(args) and not args[index].startswith("-") and args[index] not in {"!", "(", ")"}
    ):
        paths.append(args[index])
        index += 1
    if not paths:
        raise ValueError("find requires explicit starting paths; prefix dash names with ./")
    while index < len(args):
        option, index = args[index], index + 1
        if option in profile["flags"]:
            continue
        if option not in profile["data"] or index == len(args):
            raise ValueError(f"unsupported or incomplete find predicate {option}")
        value, index = args[index], index + 1
        if any(
            getattr(value, key, False) for key in ("parameter", "expansion", "brace", "wildcard")
        ):
            raise ValueError("find predicates require literal data; quote patterns")
        if option in {"-maxdepth", "-mindepth"} and not re.fullmatch(r"[0-9]+", value):
            raise ValueError("find depth requires a nonnegative integer")
        if option == "-type" and value not in set("bcdflps"):
            raise ValueError("unsupported find file type")
    return paths


def _is_dot_dir(path):
    """Whether a path ends in a dot or root directory component."""
    return path in {".", "..", "/"} or path.endswith(("/.", "/.."))


def filesystem_operations(words, variables, cwd, environment=None):
    """Explicit file checks for a supported filesystem command, or None.

    Sources, references and destinations retain path checks. Only confirmed
    data positions receive exemptions. Directory mutations (`rm -r/-R/-d`,
    `mv`, and `cp -R/-a`) require protected edit-scope checks; dereferencing
    recursive copies (`cp -RL`/`-r`) and indirect modes remain refused.
    """
    program = os.path.basename(shell_value(words[0], variables))
    profile = filesystem_profiles().get(program)
    if profile is None:
        return None
    environment = variables if environment is None else environment
    if program in {"less", "more"}:
        configured = next((name for name in PAGER_ENV if environment.get(name)), None)
        if configured:
            raise ValueError(f"pager configuration via {configured}")
    resolved = []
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
    mode = profile.pop("mode")
    if program == "find":
        return [(mode, find_paths(resolved[1:], profile))]
    seen = []
    args = resolved[1:]
    # These manuals document the initial legacy -number spelling.
    if program in {"strings", "head", "tail"} and args and re.fullmatch(r"-[0-9]+", args[0]):
        args = args[1:]
    if program == "xxd":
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
                value_next = value in profile["data"]
    paths = diagnostic_options(
        args, recorded=seen, literal_data=True, options_first=True, **profile
    )
    if program not in {"cat", "xxd"} and "-" in paths:
        raise ValueError("ambiguous '-' file operand; use an explicit filename")
    operations = [(mode, paths)]
    if program == "ls" and not paths:
        operations.append(("read", [str(cwd)]))
    if program == "sort":
        operations.append(("edit", [value for option, value in seen if option in profile["files"]]))
        if environment.get("TMPDIR"):
            operations.append(("edit", [environment["TMPDIR"]]))
    if program == "xxd":
        if len(paths) > 2:
            raise ValueError("xxd accepts at most an input and output file")
        operations.append(("edit", paths[1:]))
    if program in {"less", "more"} and any(path.startswith("+") for path in paths):
        raise ValueError("pager startup command")
    if program == "strings" and any("(" in path or ")" in path for path in paths):
        raise ValueError("archive-member syntax")
    if program == "diff" and any((cwd / path).is_dir() for path in paths):
        raise ValueError("diff requires individual files; directory comparisons are unsupported")
    if program == "rm":
        if any(option in {"-d", "-R", "-r"} for option, _ in seen) or any(
            (cwd / os.path.expanduser(path)).is_dir() for path in paths
        ):
            operations.append(("edit_scope", paths))
    if program in {"cp", "mv", "install"}:
        mkdir = program == "install" and any(option == "-d" for option, _ in seen)
        if not mkdir:
            if len(paths) < 2:
                raise ValueError(f"{program} requires sources and a destination")
            sources, target = paths[:-1], paths[-1]
            if any(glob.has_magic(path) or getattr(path, "brace", False) for path in sources):
                raise ValueError("copy/move/install requires literal sources")
            recursive = program == "cp" and any(option in {"-R", "-a"} for option, _ in seen)
            if recursive and any(option == "-L" for option, _ in seen):
                raise ValueError("recursive cp with -L is unsupported")
            dir_sources = [path for path in sources if (cwd / os.path.expanduser(path)).is_dir()]
            if dir_sources and (program == "install" or (program == "cp" and not recursive)):
                raise ValueError(f"{program} requires literal non-directory sources")
            target_is_dir = (
                (cwd / os.path.expanduser(target)).is_dir()
                or target.endswith("/")
                or len(sources) > 1
            )
            no_follow_target = program == "mv" and any(option == "-h" for option, _ in seen)
            if target_is_dir:
                constructed = [
                    str(Path(target) / Path(source).name)
                    for source in sources
                    if not (_is_dot_dir(source) or (program == "cp" and source.endswith("/")))
                ]
                if constructed:
                    operations.append(("edit", constructed))
            if program == "mv" or recursive:
                scope_paths = list(sources)
                copy_pairs = []
                for source in sources:
                    contents_only = program == "cp" and (
                        source.endswith("/") or _is_dot_dir(source)
                    )
                    if contents_only or _is_dot_dir(source) or not target_is_dir:
                        dest = target
                    elif no_follow_target:
                        scope_paths.append(target)
                        dest = str(Path(target) / Path(source).name)
                    else:
                        dest = str(Path(target) / Path(source).name)
                    scope_paths.append(dest)
                    if recursive:
                        copy_pairs.append((source, dest))
                operations.append(("edit_scope", scope_paths))
                if copy_pairs:
                    operations.append(("copy_dir", copy_pairs))
    return operations


def process_diagnostic_options(program):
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
        return dict(
            flags=flags,
            data=data,
            files={"-F", "--pidfile", "--pid"},
            terminals={"-t", "--terminal"},
            positional="data",
        )
    if program == "ps":
        return dict(
            # -C and -M have different value contracts across ps dialects.
            flags={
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
            data={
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
            files={"-n", "-N", "--namelist"},
            terminals={"-t", "--tty"},
            positional="ps",
        )
    return None


def diagnostic_files(words):
    """Explicit file accesses of supported process diagnostics, or None.

    This is an operand contract, not authorization to signal a process or
    access a Docker daemon. Shell execution is checked by the caller first.
    """
    program, args = os.path.basename(words[0]), words[1:]
    if program not in {"pgrep", "pkill", "ps", "lsof", "docker"}:
        return None
    if program == "docker":
        # Persistent Docker options can precede or follow the subcommand.
        root_flags = {"-D", "--debug", "--tls", "--tlsverify"}
        root_data = {"-c", "--context", "-H", "--host", "-l", "--log-level"}
        root_files = {"--config", "--tlscacert", "--tlscert", "--tlskey"}
        index = 0
        while index < len(args) and args[index].startswith("-"):
            option = args[index].split("=", 1)[0]
            if option in root_data | root_files and "=" not in args[index]:
                index += 2
            elif option in root_flags | root_data | root_files:
                index += 1
            else:
                # Other Docker commands retain the general file checks.
                return None
        command = args[index : index + 1]
        length = 1
        if command == ["container"]:
            command, length = args[index + 1 : index + 2], 2
        if command not in (["ps"], ["ls"], ["stats"]):
            return None
        if command == ["ls"] and length != 2:
            return None
    # A data exemption must not hide shell pathname expansion or an unknown
    # parameter that could introduce an option with a file value.
    if any(
        getattr(word, "parameter", False)
        or getattr(word, "expansion", False)
        or getattr(word, "brace", False)
        or getattr(word, "wildcard", False)
        for word in words
    ):
        raise ValueError("dynamic arguments or pathname expansion")
    if program in {"pgrep", "pkill"}:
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
        return diagnostic_options(args, **profile)
    if program == "lsof":
        return diagnostic_options(
            args,
            flags={*(prefix + char for prefix in "-+" for char in "?abCEhHlnNOPQRtUvVwX")},
            data={*(prefix + char for prefix in "-+" for char in "cdpu")},
            files={"+d", "+D", "-D", "-A", "-k", "-m", "+m", "-e", "+e"},
            optional={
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
            plus=True,
            file_prefixes={"-D": "bru"},
        )
    flags = root_flags | {"-a", "--all", "--no-trunc"}
    data = root_data | {"--format"}
    if command == ["stats"]:
        flags |= {"--no-stream"}
        positional = "data"
    else:
        flags |= {"-q", "--quiet", "-s", "--size", "--latest"}
        data |= {"-f", "--filter", "-n", "--last"}
        flags.add("-l")
        data.discard("-l")
        positional = "none"
    # Parse the root prefix separately so its -l log level keeps its meaning.
    return diagnostic_options(
        args[:index], flags=root_flags, data=root_data, files=root_files, positional="none"
    ) + diagnostic_options(
        args[index + length :], flags=flags, data=data, files=root_files, positional=positional
    )


def file_operands(words, environment=None):
    program = os.path.basename(words[0])
    if program in SEARCHERS:
        files, scopes = search_operands(words, environment)
        return "read", files, scopes
    # Unknown utilities have no data or option exemptions: BSD utilities may
    # treat any dash-prefixed word as a file after their option boundary.
    return (
        "unknown",
        [part for word in words for part in candidates(shell_value(word, environment or {}))],
        [],
    )


def link_targets(args, cwd):
    """The paths that `ln` links to: a relative target resolves against the
    directory of its link, not against the working directory."""
    directory, values, index, done = None, [], 0, False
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
        directory = link if link.endswith("/") or (cwd / link).is_dir() else os.path.dirname(link)
    base = cwd / os.path.expanduser(directory or ".")
    return [value if os.path.isabs(value) else str(base / value) for value in values]


def editor_inputs(words):
    """Closed sed/awk option subsets from the installed manual pages.

    A positional program closes option parsing. An explicit terminator keeps
    later words as filenames; BSD sed may also open the terminator itself.
    In-place edits accept an empty backup suffix only.
    """
    sed = os.path.basename(words[0]) == "sed"
    flags = set("EHalnru") if sed else set()
    values = set("efiI") if sed else set("Fvf")
    files, sources, script, index = [], [], False, 1
    positional_script, inputs, terminated, mode = False, False, False, "read"
    while index < len(words):
        word = words[index]
        index += 1
        if not terminated and not inputs and word == "--":
            if script:
                files.append(word)
            terminated = True
            continue
        if terminated:
            if script:
                files.append(word)
            else:
                if any(
                    getattr(word, key, False)
                    for key in ("parameter", "expansion", "brace", "wildcard")
                ):
                    raise ValueError("the editor program must be literal")
                sources.append(word)
                script = True
            continue
        if word.startswith("-") and word != "-":
            if positional_script or inputs:
                raise ValueError(
                    "editor options must precede the positional program and input files"
                )
            rest = word[1:]
            while rest:
                option, rest = rest[0], rest[1:]
                if option in flags:
                    continue
                if option not in values:
                    raise ValueError(f"unsupported editor option -{option}")
                if rest:
                    value = ShellWord(
                        rest,
                        **{
                            key: getattr(word, key, False)
                            for key in ("parameter", "expansion", "brace", "wildcard")
                        },
                    )
                elif index < len(words):
                    value, index = words[index], index + 1
                else:
                    raise ValueError(f"-{option} requires a value")
                rest = ""
                if option == "f":
                    files.append(value)
                    script = True
                else:
                    if any(
                        getattr(value, key, False)
                        for key in ("parameter", "expansion", "brace", "wildcard")
                    ):
                        raise ValueError("editor options require literal data")
                    if option == "e":
                        sources.append(value)
                        script = True
                    elif option in {"i", "I"}:
                        if value:
                            raise ValueError("editor backup suffixes are unsupported")
                        mode = "edit"
        elif not script:
            if any(
                getattr(word, key, False) for key in ("parameter", "expansion", "brace", "wildcard")
            ):
                raise ValueError("the editor program must be literal")
            sources.append(word)
            script, positional_script = True, True
        else:
            files.append(word)
            inputs = True
    if not script:
        raise ValueError("an editor program is required")
    return mode, files, sources


def editor_file_actions(source, program):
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


def search_profile(program):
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
    return dict(
        flags={*("-" + char for char in flags), *long_flags},
        data=data,
        files=files,
        optional=optional,
        attached_only=set(optional),
        options_first=program != "rg",
    )


def search_operands(words, environment=None):
    """Read paths and recursive search scopes, preserving explicit patterns."""
    program = os.path.basename(words[0])
    profile = search_profile(program)
    if profile is None:
        # No documented pattern exemption for other search dialects.
        return [part for word in words[1:] for part in candidates(word)], []
    environment = os.environ if environment is None else environment
    control = "RIPGREP_CONFIG_PATH" if program == "rg" else "GREP_OPTIONS"
    if environment.get(control):
        raise ValueError(f"search configuration via {control}")
    args = []
    for word in words[1:]:
        if any(
            getattr(word, key, False) for key in ("parameter", "expansion", "brace", "wildcard")
        ):
            raise ValueError("search arguments require literal words; quote patterns")
        args.append(word)
    seen, positionals = [], []
    paths = diagnostic_options(
        args,
        positional="data",
        positionals=positionals,
        recorded=seen,
        literal_data=True,
        **profile,
    )
    recursive = program != "rg" and any(
        option in {"-r", "-R", "--recursive"}
        or option in {"-d", "--directories"}
        and value == "recurse"
        for option, value in seen
    )
    pattern = any(option in {"-e", "--regexp", "-f", "--file", "--files"} for option, _ in seen)
    # An empty search scope defaults to cwd even with pattern files.
    inputs = (positionals if pattern else positionals[1:]) or ["."]
    return (paths, inputs) if recursive else (paths + inputs, [])


def git_grep_operands(args):
    """Pattern files and search scopes of the installed git-grep(1) subset.

    Options and explicit expressions precede revisions. Only -- introduces
    pathspecs; earlier operands may be revisions and cannot narrow the scope.
    """
    flags = {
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
    data = {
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
    files = {"-f"}
    optional = {"--color": "auto|always|never"}
    if any(
        any(getattr(word, key, False) for key in ("parameter", "expansion", "brace", "wildcard"))
        for word in args
    ):
        raise ValueError("git grep requires literal arguments; quote patterns and pathspecs")
    prefix, index = [], 0
    while index < len(args):
        word = args[index]
        if word in {"(", ")"}:
            index += 1
            continue
        if word == "--" or not word.startswith("-") or word == "-":
            break
        prefix.append(word)
        index += 1
        if word.startswith("--"):
            option, separator, _ = word.partition("=")
            needs_value = option in data | files and not separator
        else:
            needs_value = False
            for offset, char in enumerate(word[1:], 2):
                if "-" + char in data | files:
                    needs_value = offset == len(word)
                    break
        if needs_value:
            if index == len(args):
                raise ValueError("missing git grep option value")
            prefix.append(args[index])
            index += 1
    seen = []
    paths = diagnostic_options(
        prefix,
        flags=flags,
        data=data,
        files=files,
        optional=optional,
        attached_only=set(optional),
        recorded=seen,
        literal_data=True,
    )
    explicit = any(option in {"-e", "-f"} for option, _ in seen)
    rest = args[index:]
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


def make_operands(words, cwd, root):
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
        and targets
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
            if any(
                getattr(word, name, False)
                for name in ("parameter", "expansion", "brace", "wildcard")
            ) or not re.fullmatch(r"[A-Za-z0-9_./-]+", value):
                raise ValueError("correspondence exports require literal directory paths")
            # The trusted recipe consumes these directories as input. No
            # option, output variable or recipe override receives this role.
            continue
        kept.append(word)
    return kept
