"""Shell word tokenization, loop expansion, patch parsing, and path helpers for `tools/kb/hook.py`."""

import ast
import contextlib
import fnmatch
import os
import re
import signal
import threading
from pathlib import Path

# Prefixes that run the rest of the command line as a command, with their
# options that take the next word as their value. timeout also takes a
# duration before the command, and env -S splits its value into words.
WRAPPERS = {
    "command": frozenset(),
    "env": frozenset({"-C", "--chdir", "-S", "--split-string", "-u", "--unset"}),
    "exec": frozenset({"-a"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "nohup": frozenset(),
    "time": frozenset({"-f", "--format", "-o", "--output"}),
    "timeout": frozenset({"-k", "--kill-after", "-s", "--signal"}),
}
# Reserved words that start a condition or a body before a simple command.
KEYWORDS = frozenset({"!", "do", "elif", "else", "if", "then", "until", "while"})
# Options of `uv run` that take the next word as their value.
UV_VALUES = {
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


class Overrun(BaseException):
    """A decision that exceeds its path or time budget.

    It derives from BaseException so that no handler of an inspection step
    takes it for an ordinary failure of that step."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def slow(seconds):
    """The Overrun of a decision that runs longer than `seconds`."""
    return Overrun(
        f"the call takes more than {seconds:g} s to inspect; use explicit file operands."
    )


@contextlib.contextmanager
def time_budget(seconds):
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

    def expire(_signum, _frame):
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


def split(path):
    """(file, section) of a projection path `<file>#<section>`."""
    file, _, section = path.partition("#")
    return file, section or None


def expand(pattern, limit=EXPANSIONS):
    """The patterns of a path whose `{a,b}` lists alternatives, in order.
    More than `limit` alternatives raise ValueError instead of growing with
    the product of the lists."""
    found, pending = [], [pattern]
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


def matches(pattern, relative):
    """Whether a repository path matches a projection path pattern, segment by
    segment, so that `*` stays inside one directory."""
    names = relative.split("/")
    for option in expand(pattern):
        parts = option.split("/")
        if len(parts) == len(names) and all(
            fnmatch.fnmatchcase(name, part) for part, name in zip(parts, names)
        ):
            return True
    return False


def markers(name):
    return f"<!-- {name}:begin -->", f"<!-- {name}:end -->"


def knowledge(relative):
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

    def __new__(
        cls, value, *, operator=False, expansion=False, parameter=False, brace=False, wildcard=False
    ):
        instance = super().__new__(cls, value)
        instance.operator, instance.expansion, instance.parameter = operator, expansion, parameter
        instance.brace = brace
        instance.wildcard = wildcard
        return instance


def _assignment(word):
    name, sep, _ = word.partition("=")
    return bool(sep) and name.isidentifier()


def executed(words, executables=None):
    words = _unwrap(words)
    if words and executables is not None:
        executables.append(words[0])
    if words and os.path.basename(words[0]) == "uv" and words[1:2] == ["run"]:
        words = _uv_run(words[2:])
        if words and executables is not None:
            executables.append(words[0])
    return words


def shell_value(word, variables):
    value = re.sub(
        r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))",
        lambda match: variables.get(match.group(1) or match.group(2), match.group()),
        word,
    )
    return word if value == word else ShellWord(value, brace=getattr(word, "brace", False))


def option_files(words, options):
    found, index = [], 0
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


def api_files(words):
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


def xargs_command(words):
    """Only direct xargs commands, with an optional option terminator.

    Option-bearing, file-list, replacement and wrapper forms have no bounded
    filesystem contract. The no-command form invokes echo, as xargs(1) states.
    """
    if words[:1] == ["--"]:
        return words[1:] or ["echo"]
    if words and words[0].startswith("-"):
        raise ValueError("option-bearing xargs forms are unsupported")
    return words or ["echo"]


def redirections(words):
    kept, found, index = [], [], 0
    while index < len(words):
        word = words[index]
        if getattr(word, "operator", False) and word in {
            "<",
            ">",
            ">>",
            "<>",
            ">&",
            "<&",
            "&>",
            "&>>",
            "<<",
            "<<<",
        }:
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


def messaging_script(value):
    path = Path(value).expanduser().resolve()
    return any(
        path == Path.home() / root / "skills/codex-messaging/scripts/sessions.py"
        for root in (".codex", ".agents")
    )


def call_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return call_name(node.value) + "." + node.attr
    return ""


def _wrapped(words):
    """The words after one leading reserved word or wrapper and the values of
    the wrapper options, or None when the command starts with neither."""
    if words and words[0] in KEYWORDS:
        return list(words[1:]), []
    if not words or words[0] not in WRAPPERS:
        return None
    takes_value, rest, values = WRAPPERS[words[0]], list(words[1:]), []
    while rest and rest[0].startswith("-"):
        option = rest.pop(0)
        if option == "--":
            break
        # A value follows as the next word, after `=` of a long option, or
        # attached to a short option.
        name, value = option, None
        if option.startswith("--") and "=" in option:
            name, value = option.split("=", 1)
        elif not option.startswith("--") and option[:2] in takes_value and len(option) > 2:
            name, value = option[:2], option[2:]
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


def _unwrap(words):
    """The words of a simple command after its assignments and wrappers."""
    while words:
        if _assignment(words[0]):
            words = words[1:]
        elif (unwrapped := _wrapped(words)) is not None:
            words = unwrapped[0]
        else:
            break
    return words


def _uv_run(words):
    """The command that `uv run` runs, after its options."""
    while words and words[0].startswith("-"):
        words = words[2:] if words[0] in UV_VALUES else words[1:]
    return words


def commands(command):
    """Simple commands with their raw here-document bodies and quote state."""
    lines, bodies, kept = command.split("\n"), [], []
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        kept.append(line)
        for match in HEREDOC.finditer(line):
            body = []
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
    result = []
    for words in found:
        body = []
        for _ in range(sum(getattr(word, "operator", False) and word == "<<" for word in words)):
            if bodies:
                body.append(bodies.pop(0))
        result.append((words, body))
    return result


def literal_loops(items, budget=None):
    """Inspect each finite literal for-list; unknown iteration values stay unknown."""
    budget = [256] if budget is None else budget
    result, index = [], 0
    while index < len(items):
        words, documents = items[index]
        index += 1
        if len(words) < 2 or words[0] != "for" or not words[1].isidentifier():
            result.append((words, documents))
            continue
        body, depth, end = [], 1, index
        while end < len(items):
            nested, docs = items[end]
            if nested[:1] == ["do"]:
                piped = getattr(nested[0], "piped", False)
                nested = nested[1:]
                if nested:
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


def _substitution_end(text, start):
    """End of one balanced substitution; its contents remain shell source."""
    if text[start] == "`":
        index = start + 1
        while index < len(text):
            if text[index] == "\\":
                index += 2
            elif text[index] == "`":
                return index + 1
            else:
                index += 1
    else:
        depth, quote, index = 1, None, start + 2
        while index < len(text):
            char = text[index]
            if char == "\\" and quote != "'":
                index += 2
                continue
            if quote:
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


def _shell_words(text):
    """POSIX quote removal retains operators and executable substitutions."""
    tokens, value, quote, started, expansion, parameter, index = (
        [],
        "",
        None,
        False,
        False,
        False,
        0,
    )
    brace, wildcard = False, False

    def word():
        nonlocal value, started, expansion, parameter, brace, wildcard
        if started:
            tokens.append(
                ShellWord(
                    value, expansion=expansion, parameter=parameter, brace=brace, wildcard=wildcard
                )
            )
        value, started, expansion, parameter, brace, wildcard = (
            "",
            False,
            False,
            False,
            False,
            False,
        )

    while index < len(text):
        char = text[index]
        if quote == "'":
            if char == "'":
                quote = None
            else:
                value += char
            index += 1
            continue
        if char == "\\":
            if index + 1 == len(text):
                raise ValueError("trailing escape")
            next_char = text[index + 1]
            if quote == '"' and next_char not in '$`"\\\n':
                value += char
                index += 1
                continue
            if next_char != "\n":
                value += next_char
                started = True
            index += 2
            continue
        if char == "`" or text.startswith("$(", index):
            end = _substitution_end(text, index)
            value += text[index:end]
            started, expansion, index = True, True, end
            continue
        if char == "$":
            # Unquoted and double-quoted parameters expand; single quotes
            # and escapes keep a literal `$`.
            parameter = True
        if quote == '"':
            if char == '"':
                quote = None
            else:
                value += char
            index += 1
            continue
        if char in "'\"":
            quote, started = char, True
            index += 1
            continue
        if char == "#" and not started:
            end = text.find("\n", index)
            index = len(text) if end < 0 else end
            continue
        operator = SHELL_OPERATOR.match(text, index)
        if operator:
            word()
            tokens.append(ShellWord(operator.group(), operator=True))
            index = operator.end()
        elif char in " \t\r":
            word()
            index += 1
        else:
            value += char
            started = True
            brace = brace or char == "{"
            wildcard = wildcard or char in "*?["
            index += 1
    if quote:
        raise ValueError("unterminated quote")
    word()
    return tokens


def _simple(text):
    """Commands and subshell boundaries, without mistaking quoted data for operators."""
    found, words = [], []
    try:
        for token in _shell_words(text):
            if token.operator and token in {";", "&&", "||", "|", "&", "\n", "(", ")"}:
                if words:
                    words[0].piped = token == "|"
                    found.append(words)
                words = []
                if token in {"(", ")"}:
                    found.append([token])
            else:
                words.append(token)
    except ValueError:
        return [["__uninspectable_shell__", text]]
    if words:
        found.append(words)
    return found


def candidates(word):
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


def patch_files(command):
    """File operations of the apply_patch grammar, including rename targets."""
    if not isinstance(command, str):
        raise ValueError("patch command is not a string")
    lines = command.strip().splitlines()
    if len(lines) < 2 or lines[0] != "*** Begin Patch" or lines[-1] != "*** End Patch":
        raise ValueError("missing patch delimiters")
    changes, current = [], None
    for line in lines[1:-1]:
        match = re.fullmatch(r"\*\*\* (Add|Update|Delete) File: (.+)", line)
        if match:
            current = {"kind": match[1], "path": match[2], "body": []}
            changes.append(current)
        elif line.startswith("*** Move to: "):
            if current is None or current["kind"] != "Update" or "move" in current:
                raise ValueError("unexpected move target")
            current["move"] = line[len("*** Move to: ") :]
            if not current["move"]:
                raise ValueError("empty move target")
        elif current is None or current["kind"] == "Delete":
            raise ValueError("unexpected patch body")
        elif current["kind"] == "Add" and not line.startswith("+"):
            raise ValueError("unexpected added-file line")
        elif current["kind"] == "Update" and not (
            not line
            or line[0] in " +-"
            or line == "@@"
            or line.startswith("@@ ")
            or line == "*** End of File"
        ):
            raise ValueError("unexpected update line")
        else:
            current["body"].append(line)
    return changes


def _patch_index(lines, expected, start, eof=False):
    """Locate patch context, with the whitespace matching of apply_patch."""
    if not expected:
        return len(lines) if eof else start
    positions = range(start, len(lines) - len(expected) + 1)
    if eof:
        positions = [len(lines) - len(expected)]
    for normalize in (lambda line: line, str.rstrip, str.strip):
        wanted = [normalize(line) for line in expected]
        for index in positions:
            if (
                index >= start
                and [normalize(line) for line in lines[index : index + len(expected)]] == wanted
            ):
                return index
    if eof:
        return _patch_index(lines, expected, start)
    raise ValueError("patch context does not match")


def patched_text(text, body):
    """Reconstruct an update for the marked-section check; never apply it."""
    lines, chunks, cursor, index = text.splitlines(), [], 0, 0
    while index < len(body):
        header = body[index]
        if header == "@@" or header.startswith("@@ "):
            index += 1
            if header.startswith("@@ "):
                cursor = _patch_index(lines, [header[3:]], cursor) + 1
        before, after, eof = [], [], False
        while index < len(body):
            line = body[index]
            if line == "@@" or line.startswith("@@ "):
                break
            index += 1
            if line == "*** End of File":
                eof = True
                break
            prefix, value = (line[0], line[1:]) if line else (" ", "")
            if prefix in " -":
                before.append(value)
            if prefix in " +":
                after.append(value)
        position = _patch_index(lines, before, cursor, eof)
        chunks.append((position, len(before), after))
        cursor = position + len(before)
    for position, count, after in reversed(chunks):
        lines[position : position + count] = after
    return "\n".join(lines) + "\n"
