"""Shell word tokenization, loop expansion, and path helpers for `tools/kb/hook.py`."""

from __future__ import annotations

import ast
import contextlib
import fnmatch
import re
import signal
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, Self

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence
    from types import FrameType

# Prefixes that run the rest of the command line as a command, with their
# options that take the next word as their value. timeout also takes a
# duration before the command, and env -S splits its value into words.
WRAPPERS: dict[str, frozenset[str]] = {
    "command": frozenset(),
    "env": frozenset({"-C", "--chdir", "-S", "--split-string", "-u", "--unset"}),
    "exec": frozenset({"-a"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "nohup": frozenset(),
    "time": frozenset({"-f", "--format", "-o", "--output"}),
    "timeout": frozenset({"-k", "--kill-after", "-s", "--signal"}),
}
# Reserved words that start a condition or a body before a simple command.
KEYWORDS: frozenset[str] = frozenset({"!", "do", "elif", "else", "if", "then", "until", "while"})
# Options of `uv run` that take the next word as their value.
UV_VALUES: set[str] = {
    "--project",
    "--directory",
    "--package",
    "--with",
    "--with-editable",
    "--with-requirements",
    "--python",
    "-p",
    "--env-file",
    "--extra",
    "--group",
    "--index",
    "--default-index",
}
HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*(['\"]?)([^\s'\"<>|&;()]+)\2")
PATHLIKE = re.compile(r"[^\s'\"`()\[\]{},:;=<>|&$]+")
DYNAMIC = re.compile(r"\$\([^()]*\)|`[^`]*`|\$\{?\w+\}?")
BRACES = re.compile(r"\{([^{}]*)\}")
# A brace sequence such as `{0..9}` or `{a..z}`, which a shell expands.
SEQUENCE = re.compile(r"\{[^{},]*\.\.[^{},]*\}")
# The alternatives of one brace pattern that a path check expands at most.
EXPANSIONS = 256
SHELL_OPERATOR = re.compile(r"&&|\|\||<<<|<<|&>>|&>|>>|<>|>&|<&|[();|&\n<>]")
_REDIRECT_OPERATORS = frozenset({"<", ">", ">>", "<>", ">&", "<&", "&>", "&>>", "<<", "<<<"})
_COMMAND_DELIMITERS = frozenset({";", "&&", "||", "|", "&", "\n", "(", ")"})


class GuardProtocol(Protocol):
    root: Path
    cwd: Path
    trees: tuple[str, ...]
    git: tuple[str, ...]
    projections: list[dict[str, Any]]

    def relative(self, text: str | None, cwd: Path | None = None) -> str | None: ...
    def overdue(self) -> None: ...
    def path_check(self, path: str, mode: str) -> str | None: ...
    def bash(self, command: str, cwd: Path | None = None) -> str | None: ...
    def substitutions(self, text: str, cwd: Path) -> str | None: ...
    def shell_paths(self, values: Sequence[str], mode: str, cwd: Path) -> str | None: ...
    def search_scopes(self, values: Sequence[str], cwd: Path) -> str | None: ...
    def edit_scopes(self, values: Sequence[str], cwd: Path) -> str | None: ...
    def copy_directory_targets(self, pairs: Sequence[tuple[str, str]], cwd: Path) -> str | None: ...
    def passes(self, words: Sequence[str], cwd: Path | None = None) -> bool: ...
    def git_passes(self, words: Sequence[str]) -> bool: ...
    def git_operation(self, words: Sequence[str], cwd: Path) -> str | None: ...
    def jq_operation(
        self, words: Sequence[str], variables: dict[str, str], cwd: Path
    ) -> str | None: ...
    def python_operations(
        self, source: str, cwd: Path, extra_refs: Sequence[str] = ()
    ) -> str | None: ...


@dataclass(frozen=True, slots=True)
class WordFlags:
    operator: bool = False
    expansion: bool = False
    parameter: bool = False
    brace: bool = False
    wildcard: bool = False


def _basename(path: str) -> str:
    return "" if path.endswith("/") else Path(path).name


def _expanduser_str(path: str) -> str:
    if not path.startswith("~"):
        return path
    expanded = str(Path(path).expanduser())
    if path.endswith("/") and not expanded.endswith("/"):
        return expanded + "/"
    return expanded


def has_shell_meta(word: str) -> bool:
    return any(getattr(word, key, False) for key in ("parameter", "expansion", "brace", "wildcard"))


class Overrun(BaseException):
    """A decision that exceeds its path or time budget.

    It derives from BaseException so that no handler of an inspection step
    takes it for an ordinary failure of that step."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def slow(seconds: float) -> Overrun:
    """The Overrun of a decision that runs longer than `seconds`."""
    return Overrun(
        f"the call takes more than {seconds:g} s to inspect; use explicit file operands."
    )


@contextlib.contextmanager
def time_budget(seconds: float) -> Generator[None, None, None]:
    """Raise Overrun once `seconds` pass. The interruption needs SIGALRM in
    the main thread and no other real-time timer; elsewhere the decision
    checks its deadline at each shell path and at its end."""
    if (
        not hasattr(signal, "setitimer")
        or threading.current_thread() is not threading.main_thread()
        or signal.getitimer(signal.ITIMER_REAL)[0]
    ):
        yield
        return
    armed = True

    def expire(_signum: int, _frame: FrameType | None) -> None:
        if armed:
            raise slow(seconds)

    previous = signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        armed = False
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def split(path: str) -> tuple[str, str | None]:
    """(file, section) of a projection path `<file>#<section>`."""
    file, _, section = path.partition("#")
    return file, section or None


def expand(pattern: str, limit: int = EXPANSIONS) -> list[str]:
    """The patterns of a path whose `{a,b}` lists alternatives, in order.
    More than `limit` alternatives raise ValueError instead of growing with
    the product of the lists."""
    found: list[str] = []
    pending = [pattern]
    while pending:
        item = pending.pop()
        match = BRACES.search(item)
        if match is None:
            found.append(item)
        else:
            pending.extend(
                reversed(
                    [
                        item[: match.start()] + choice + item[match.end() :]
                        for choice in match.group(1).split(",")
                    ]
                )
            )
        # Every pending item yields at least one alternative.
        if len(found) + len(pending) > limit:
            raise ValueError(f"more than {limit} alternatives")
    return found


def matches(pattern: str, relative: str) -> bool:
    """Whether a repository path matches a projection path pattern, segment by
    segment, so that `*` stays inside one directory."""
    names = relative.split("/")
    for option in expand(pattern):
        parts = option.split("/")
        if len(parts) == len(names) and all(
            fnmatch.fnmatchcase(name, part) for part, name in zip(parts, names, strict=True)
        ):
            return True
    return False


def markers(name: str) -> tuple[str, str]:
    return f"<!-- {name}:begin -->", f"<!-- {name}:end -->"


def knowledge(relative: str) -> str:
    """The commands that answer a file under kb/."""
    parts = relative.split("/")
    if relative == "kb/names.csv":
        return (
            "ask `uv run kb show <layout>:<address>` or `uv run kb show <name>` for a "
            "generated name, and `uv run kb log <ref>` for its former names."
        )
    if len(parts) == 3 and parts[2].endswith(".toml"):
        ref = f"{parts[2][: -len('.toml')]}/{parts[1]}"
        return f"ask `uv run kb show {ref}` or `uv run kb raw {ref}`."
    return "ask `uv run kb show <ref>`, `uv run kb raw <ref>`, or `uv run kb find <words>`."


class ShellWord(str):
    """A shell word: an operator, or a word with an active command
    substitution (`expansion`), parameter expansion (`parameter`) or
    unquoted brace (`brace`) or pathname wildcard (`wildcard`)."""

    __slots__ = ("brace", "expansion", "operator", "parameter", "piped", "wildcard")
    operator: bool
    expansion: bool
    parameter: bool
    brace: bool
    wildcard: bool
    piped: bool

    def __new__(
        cls,
        value: str,
        *,
        operator: bool = False,
        brace: bool = False,
        flags: WordFlags | None = None,
    ) -> Self:
        instance = super().__new__(cls, value)
        if flags is not None:
            instance.operator = flags.operator
            instance.expansion = flags.expansion
            instance.parameter = flags.parameter
            instance.brace = flags.brace
            instance.wildcard = flags.wildcard
        else:
            instance.operator = operator
            instance.expansion = False
            instance.parameter = False
            instance.brace = brace
            instance.wildcard = False
        instance.piped = False
        return instance

    @classmethod
    def copy_flags(cls, value: str, source: str) -> ShellWord:
        return cls(
            value,
            flags=WordFlags(
                parameter=getattr(source, "parameter", False),
                expansion=getattr(source, "expansion", False),
                brace=getattr(source, "brace", False),
                wildcard=getattr(source, "wildcard", False),
            ),
        )


def _assignment(word: str) -> bool:
    name, sep, _ = word.partition("=")
    return bool(sep) and name.isidentifier()


def executed(words: Sequence[str], executables: list[str] | None = None) -> list[str]:
    unwrapped = _unwrap(words)
    if unwrapped and executables is not None:
        executables.append(unwrapped[0])
    if unwrapped and _basename(unwrapped[0]) == "uv" and unwrapped[1:2] == ["run"]:
        unwrapped = _uv_run(unwrapped[2:])
        if unwrapped and executables is not None:
            executables.append(unwrapped[0])
    return unwrapped


def shell_value(word: str, variables: dict[str, str]) -> str:
    value = re.sub(
        r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))",
        lambda match: variables.get(match.group(1) or match.group(2), match.group()),
        word,
    )
    return word if value == word else ShellWord(value, brace=getattr(word, "brace", False))


def option_files(words: Sequence[str], options: set[str]) -> list[str]:
    found: list[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        index += 1
        if word == "--":
            break
        if word in options and index < len(words):
            found.append(words[index])
            index += 1
        else:
            for option in options:
                if word.startswith(option + "="):
                    found.append(word[len(option) + 1 :])
                    break
                if len(option) == 2 and word.startswith(option) and len(word) > 2:
                    found.append(word[2:])
                    break
    return found


def api_files(words: Sequence[str]) -> list[str]:
    """The files that `gh api` reads: --input and the @file values of -F."""
    files = option_files(words, {"--input"})
    for field in option_files(words, {"-F", "--field"}):
        name, separator, value = field.partition("=")
        if not separator or re.search(r"[$`]", name) or re.match(r"[$`]", value):
            # An unknown name or value may expand to a @file value.
            files.append(field)
        elif value.startswith("@"):
            files.append(value[1:])
    return files


def xargs_command(words: Sequence[str]) -> list[str]:
    """Only direct xargs commands, with an optional option terminator.

    Option-bearing, file-list, replacement and wrapper forms have no bounded
    filesystem contract. The no-command form invokes echo, as xargs(1) states.
    """
    if list(words[:1]) == ["--"]:
        return list(words[1:]) or ["echo"]
    if words and words[0].startswith("-"):
        raise ValueError("option-bearing xargs forms are unsupported")
    return list(words) or ["echo"]


def redirections(words: Sequence[str]) -> tuple[list[str], list[tuple[str, str]]]:
    kept: list[str] = []
    found: list[tuple[str, str]] = []
    index = 0
    while index < len(words):
        word = words[index]
        if getattr(word, "operator", False) and word in _REDIRECT_OPERATORS:
            if index + 1 >= len(words):
                found.append((word, "$uninspectable_redirect"))
                break
            if kept and kept[-1].isdigit():
                kept.pop()
            if word != "<<":
                found.append((word, words[index + 1]))
            index += 2
        else:
            kept.append(word)
            index += 1
    return kept, found


def messaging_script(value: str) -> bool:
    path = Path(value).expanduser().resolve()
    return any(
        path == Path.home() / root / "skills/codex-messaging/scripts/sessions.py"
        for root in (".codex", ".agents")
    )


def call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return call_name(node.value) + "." + node.attr
    return ""


def _split_wrapper_option(option: str, takes_value: frozenset[str]) -> tuple[str, str | None]:
    if option.startswith("--") and "=" in option:
        name, value = option.split("=", 1)
        return name, value
    if not option.startswith("--") and option[:2] in takes_value and len(option) > 2:
        return option[:2], option[2:]
    return option, None


def _wrapped(words: Sequence[str]) -> tuple[list[str], list[str]] | None:
    """The words after one leading reserved word or wrapper and the values of
    the wrapper options, or None when the command starts with neither."""
    if words and words[0] in KEYWORDS:
        return list(words[1:]), []
    if not words or words[0] not in WRAPPERS:
        return None
    takes_value = WRAPPERS[words[0]]
    rest: list[str] = list(words[1:])
    values: list[str] = []
    while rest and rest[0].startswith("-"):
        option = rest.pop(0)
        if option == "--":
            break
        name, value = _split_wrapper_option(option, takes_value)
        if name not in takes_value:
            continue
        if value is None:
            if not rest:
                break
            value = rest.pop(0)
        if name in {"-S", "--split-string"}:
            rest = [*value.split(), *rest]
        else:
            values.append(value)
    if words[0] == "timeout" and rest:
        rest.pop(0)
    return rest, values


def _unwrap(words: Sequence[str]) -> list[str]:
    """The words of a simple command after its assignments and wrappers."""
    result = list(words)
    while result:
        if _assignment(result[0]):
            result = result[1:]
        elif (unwrapped := _wrapped(result)) is not None:
            result = unwrapped[0]
        else:
            break
    return result


def _uv_run(words: Sequence[str]) -> list[str]:
    """The command that `uv run` runs, after its options."""
    result = list(words)
    while result and result[0].startswith("-"):
        result = result[2:] if result[0] in UV_VALUES else result[1:]
    return result


def commands(command: str) -> list[tuple[list[str], list[tuple[str, bool]]]]:
    """Simple commands with their raw here-document bodies and quote state."""
    lines, bodies, kept = command.split("\n"), [], []
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        kept.append(line)
        for match in HEREDOC.finditer(line):
            body: list[str] = []
            while index < len(lines):
                text = lines[index]
                index += 1
                if (text.lstrip("\t") if match.group(1) else text) == match.group(3):
                    break
                body.append(text)
            bodies.append(("\n".join(body), bool(match.group(2))))
    found = _simple("\n".join(kept))
    if sum(
        getattr(word, "operator", False) and word == "<<" for words in found for word in words
    ) != len(bodies):
        # A here-document marker inside quotes: every line is a command.
        found, bodies = _simple(command), []
    result: list[tuple[list[str], list[tuple[str, bool]]]] = []
    for words in found:
        heredoc_count = sum(getattr(word, "operator", False) and word == "<<" for word in words)
        body_docs = [bodies.pop(0) for _ in range(heredoc_count) if bodies]
        result.append((words, body_docs))
    return result


def _collect_loop_body(
    items: list[tuple[list[str], list[tuple[str, bool]]]], start: int
) -> tuple[list[tuple[list[str], list[tuple[str, bool]]]], int, int]:
    body: list[tuple[list[str], list[tuple[str, bool]]]] = []
    depth, end = 1, start
    while end < len(items):
        nested, docs = items[end]
        if nested[:1] == ["do"]:
            piped = getattr(nested[0], "piped", False)
            nested = nested[1:]
            if nested and isinstance(nested[0], ShellWord):
                nested[0].piped = piped
        end += 1
        if nested[:1] == ["for"]:
            depth += 1
        elif nested[:1] == ["done"]:
            depth -= 1
            if not depth:
                break
        if nested:
            body.append((nested, docs))
    return body, depth, end


def literal_loops(
    items: list[tuple[list[str], list[tuple[str, bool]]]], budget: list[int] | None = None
) -> list[tuple[list[str], list[tuple[str, bool]]]]:
    """Inspect each finite literal for-list; unknown iteration values stay unknown."""
    budget = [256] if budget is None else budget
    result: list[tuple[list[str], list[tuple[str, bool]]]] = []
    index = 0
    while index < len(items):
        words, documents = items[index]
        index += 1
        if len(words) < 2 or words[0] != "for" or not words[1].isidentifier():
            result.append((words, documents))
            continue
        body, depth, end = _collect_loop_body(items, index)
        finite = (
            not depth
            and words[2:3] == ["in"]
            and not documents
            and all(not re.search(r"[$`*?\[{}]", value) for value in words[3:])
        )
        if finite:
            for value in words[3:]:
                budget[0] -= 1
                if budget[0] < 0:
                    return [([ShellWord("__uninspectable_loop__"), "$loop_limit"], [])]
                result.append(([ShellWord(f"{words[1]}={value}")], []))
                result.extend(literal_loops(body, budget))
            index = end
        else:
            result.append((words, documents))
            result.append(([ShellWord(f"{words[1]}=$unknown_loop_value")], []))
            if not depth:
                result.extend(literal_loops(body, budget))
                index = end
    return result


def _backtick_end(text: str, start: int) -> int:
    index = start + 1
    while index < len(text):
        if text[index] == "\\":
            index += 2
        elif text[index] == "`":
            return index + 1
        else:
            index += 1
    raise ValueError("unterminated command substitution")


def _substitution_end(text: str, start: int) -> int:
    """End of one balanced substitution; its contents remain shell source."""
    if text[start] == "`":
        return _backtick_end(text, start)
    depth, quote, index = 1, None, start + 2
    while index < len(text):
        char = text[index]
        if char == "\\" and quote != "'":
            index += 2
            continue
        if quote is not None:
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if not depth:
                return index + 1
        index += 1
    raise ValueError("unterminated command substitution")


@dataclass
class _LexerState:
    tokens: list[ShellWord]
    value: str = ""
    quote: str | None = None
    started: bool = False
    expansion: bool = False
    parameter: bool = False
    brace: bool = False
    wildcard: bool = False

    def flush(self) -> None:
        if self.started:
            self.tokens.append(
                ShellWord(
                    self.value,
                    flags=WordFlags(
                        expansion=self.expansion,
                        parameter=self.parameter,
                        brace=self.brace,
                        wildcard=self.wildcard,
                    ),
                )
            )
        self.value = ""
        self.started = False
        self.expansion = False
        self.parameter = False
        self.brace = False
        self.wildcard = False


def _step_escape(text: str, index: int, state: _LexerState) -> int:
    if index + 1 == len(text):
        raise ValueError("trailing escape")
    next_char = text[index + 1]
    if state.quote == '"' and next_char not in '$`"\\\n':
        state.value += "\\"
        return index + 1
    if next_char != "\n":
        state.value += next_char
        state.started = True
    return index + 2


def _step_unquoted(text: str, index: int, state: _LexerState) -> int:
    char = text[index]
    if char in "'\"":
        state.quote, state.started = char, True
        return index + 1
    if char == "#" and not state.started:
        end = text.find("\n", index)
        return len(text) if end < 0 else end
    operator = SHELL_OPERATOR.match(text, index)
    if operator:
        state.flush()
        state.tokens.append(ShellWord(operator.group(), operator=True))
        return operator.end()
    if char in " \t\r":
        state.flush()
        return index + 1
    state.value += char
    state.started = True
    state.brace = state.brace or char == "{"
    state.wildcard = state.wildcard or char in "*?["
    return index + 1


def _step_non_single_quote(text: str, index: int, state: _LexerState) -> int:
    char = text[index]
    if char == "$":
        # Unquoted and double-quoted parameters expand; single quotes and escapes keep literal `$`.
        state.parameter = True
    if state.quote == '"':
        if char == '"':
            state.quote = None
        else:
            state.value += char
        return index + 1
    return _step_unquoted(text, index, state)


def _shell_words(text: str) -> list[ShellWord]:
    """POSIX quote removal retains operators and executable substitutions."""
    state = _LexerState(tokens=[])
    index = 0
    while index < len(text):
        char = text[index]
        if state.quote == "'":
            if char == "'":
                state.quote = None
            else:
                state.value += char
            index += 1
        elif char == "\\":
            index = _step_escape(text, index, state)
        elif char == "`" or text.startswith("$(", index):
            end = _substitution_end(text, index)
            state.value += text[index:end]
            state.started, state.expansion, index = True, True, end
        else:
            index = _step_non_single_quote(text, index, state)
    if state.quote is not None:
        raise ValueError("unterminated quote")
    state.flush()
    return state.tokens


def _simple(text: str) -> list[list[str]]:
    """Commands and subshell boundaries, without mistaking quoted data for operators."""
    found: list[list[str]] = []
    words: list[str] = []
    try:
        for item in _shell_words(text):
            if item.operator and item in _COMMAND_DELIMITERS:
                if words:
                    if isinstance(words[0], ShellWord):
                        words[0].piped = item == "|"
                    found.append(words)
                words = []
                if item in {"(", ")"}:
                    found.append([item])
            else:
                words.append(item)
    except ValueError:
        return [["__uninspectable_shell__", text]]
    if words:
        found.append(words)
    return found


def candidates(word: str) -> list[str]:
    """The word and its path-like parts, such as the value of an option or a
    path in a quoted program."""
    found = dict.fromkeys([word, *PATHLIKE.findall(word)])
    if len(found) > EXPANSIONS:
        raise Overrun("too many possible file operands")
    for part in list(found):
        # An unknown short cluster has no declared value boundary. Check
        # every possible tail, including -cfFILE, with a finite budget.
        cluster = re.match(r"-[A-Za-z]+", part)
        if cluster:
            if cluster.end() > EXPANSIONS:
                raise Overrun("too many possible short-option file operands")
            for offset in range(2, cluster.end() + 1):
                found[part[offset:]] = None
        # @ may introduce an input file even inside an option value.
        for match in re.finditer("@", part):
            if len(found) >= EXPANSIONS:
                raise Overrun("too many possible file references")
            found[part[match.end() :]] = None
    if len(found) > EXPANSIONS:
        raise Overrun("too many possible file operands")
    return [item for item in found if item]
