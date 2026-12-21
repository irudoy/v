"""`kb mcp`: the read commands and `kb apply` over the Model Context Protocol
on standard input and output (tools/kb/SPEC.md, section 12.6).

Each read command is one tool `kb_<command>`, and `kb_apply` applies a batch of
write operations; the input schema of a tool follows the arguments of its
command. A call runs the command in a fresh `kb` process, as `kb <command>`
runs it, with the same budgets, so that its answer follows the current `kb`
source and inputs of the working tree rather than the code and caches of the
server process. It returns the standard output of the command; a nonzero exit
code returns an error result that states the code and the error. The tool list
describes the commands of the source that the server started with. The
transport is newline-delimited JSON-RPC 2.0. Everything else that the server
process writes reaches the standard error, so that only protocol messages
reach the standard output.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING, Any

from kb import cli

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

# The read commands of section 12.2 that the current stage implements.
READ_COMMANDS = (
    "brief",
    "coverage",
    "show",
    "at",
    "where",
    "impact",
    "path",
    "cluster",
    "find",
    "gaps",
    "code",
    "suggest",
    "log",
    "raw",
    "cypher",
    "audit",
    "bench",
    "check",
)
# Writes reach MCP as batches (section 12.3).
WRITE_COMMANDS = ("apply",)
COMMANDS = READ_COMMANDS + WRITE_COMMANDS
VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
INSTRUCTIONS = (
    "Knowledge of the VQ HR ECU repository: symbols, meanings, links, statuses, and "
    "evidence of every layout. Each tool runs the `kb` command of its name with the same "
    "arguments and budgets. Answers state full references, one fact per line; a first "
    "line that reads TRUNCATED names the option that shows the rest. kb_apply applies a "
    "supported batch of write operations as one change, or checks it and returns its "
    "diff with dry_run."
)


def _subparsers(parser: argparse.ArgumentParser) -> argparse._SubParsersAction[Any]:
    return next(
        action
        for action in parser._actions  # noqa: SLF001
        if isinstance(action, argparse._SubParsersAction)  # noqa: SLF001
    )


def _property(action: argparse.Action) -> dict[str, Any]:
    """The JSON Schema of one argument."""
    schema: dict[str, Any]
    if isinstance(action, argparse._StoreTrueAction):  # noqa: SLF001
        schema = {"type": "boolean"}
    elif isinstance(action, argparse._AppendAction) or action.nargs == "+":  # noqa: SLF001
        item: dict[str, Any] = {
            "type": "integer"
            if action.type is int
            else "number"
            if action.type is float
            else "string"
        }
        if action.choices:
            item["enum"] = list(action.choices)
        schema = {"type": "array", "items": item}
        if action.nargs == "+":
            schema = {"oneOf": [{"type": "string"}, {**schema, "minItems": 1}]}
    else:
        schema = {
            "type": "integer"
            if action.type is int
            else "number"
            if action.type is float
            else "string"
        }
        if action.choices:
            schema["enum"] = list(action.choices)
    if action.help is not None and action.help:
        schema["description"] = action.help
    return schema


def _arguments(command: argparse.ArgumentParser) -> list[tuple[str, argparse.Action]]:
    """The arguments of a subparser without help: (dest, action) in order."""
    return [
        (action.dest, action)
        for action in command._actions  # noqa: SLF001
        if not isinstance(action, argparse._HelpAction)  # noqa: SLF001
    ]


def tools(parser: argparse.ArgumentParser | None = None) -> list[dict[str, Any]]:
    """The tool descriptions of the read commands and `kb_apply`."""
    active_parser = parser if parser is not None else cli.build_parser()
    commands = _subparsers(active_parser)
    helps = {choice.dest: choice.help for choice in commands._choices_actions}  # noqa: SLF001
    found: list[dict[str, Any]] = []
    for name in COMMANDS:
        properties: dict[str, Any] = {}
        required: list[str] = []
        for dest, action in _arguments(commands.choices[name]):
            properties[dest] = _property(action)
            if action.required or (not action.option_strings and action.nargs != "?"):
                required.append(dest)
        schema: dict[str, Any] = {
            "type": "object",
            "properties": properties,
            "additionalProperties": False,
        }
        if required:
            schema["required"] = required
        found.append(
            {
                "name": f"kb_{name}",
                "description": f"kb {name}: {helps[name]}",
                "inputSchema": schema,
            }
        )
    return found


def _validate_multi(dest: str, action: argparse.Action, value: Any) -> list[Any]:  # noqa: ANN401
    if action.nargs == "+":
        items = value.split() if isinstance(value, str) else value
        if not isinstance(items, list) or not items or any(type(item) is not str for item in items):
            raise ValueError(f"{dest} is a nonempty string or an array of strings")
        return items
    kind = int if action.type is int else str
    if not isinstance(value, list) or any(type(item) is not kind for item in value):
        raise ValueError(f"{dest} is an array of {kind.__name__} values")
    return value


def _validate_argument(dest: str, action: argparse.Action, value: Any) -> Any:  # noqa: ANN401
    if action.nargs == "+" or isinstance(action, argparse._AppendAction):  # noqa: SLF001
        return _validate_multi(dest, action, value)
    if isinstance(action, argparse._StoreTrueAction):  # noqa: SLF001
        if type(value) is not bool:
            raise ValueError(f"{dest} is a boolean")
        return value
    if action.type is float:
        if type(value) not in (int, float):
            raise ValueError(f"{dest} is a number")
        return value
    if type(value) is not (int if action.type is int else str):
        raise ValueError(f"{dest} is an {'integer' if action.type is int else 'string'}")
    return value


def _append_argument(
    action: argparse.Action,
    value: Any,  # noqa: ANN401
    line: list[str],
    options: list[str],
) -> None:
    if not action.option_strings:
        if action.nargs == "+":
            line.extend(value)
        else:
            line.append(str(value))
    elif isinstance(action, argparse._StoreTrueAction):  # noqa: SLF001
        if value:
            options.append(action.option_strings[-1])
    elif isinstance(action, argparse._AppendAction):  # noqa: SLF001
        for item in value:
            options.extend([action.option_strings[-1], str(item)])
    else:
        options.extend([action.option_strings[-1], str(value)])


def argv(
    name: str,
    arguments: object,
    parser: argparse.ArgumentParser | None = None,
) -> list[str]:
    """The command line of a tool call; a `KeyError` or `ValueError` names an
    argument that the command does not take or a value of the wrong type."""
    active_parser = parser if parser is not None else cli.build_parser()
    if not isinstance(arguments, dict) or any(not isinstance(key, str) for key in arguments):
        raise ValueError("arguments is not an object with string keys")
    known = dict(_arguments(_subparsers(active_parser).choices[name]))
    unknown = sorted(set(arguments) - set(known))
    if unknown:
        raise KeyError(f"kb {name} takes no argument {', '.join(unknown)}")
    line: list[str] = [name]
    options: list[str] = []
    for dest, action in known.items():
        if dest not in arguments:
            if action.required or (not action.option_strings and action.nargs != "?"):
                raise ValueError(f"kb {name} requires {dest}")
            continue
        value = _validate_argument(dest, action, arguments[dest])
        _append_argument(action, value, line, options)
    return line + options


def run(name: str, arguments: object) -> tuple[int, str]:
    """(exit code, text) of one tool call run in this process; a name that is
    no tool of this source fails, whatever the server listed."""
    if name not in COMMANDS:
        return 2, f"exit 2\nerror: kb {name} is no MCP tool of the current kb source\n"
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = int(cli.main(argv(name, arguments)))
        except SystemExit as stop:
            code = stop.code if isinstance(stop.code, int) else 2
        except (KeyError, ValueError) as error:
            sys.stderr.write(f"error: {error.args[0] if error.args else type(error).__name__}\n")
            code = 2
        except Exception as error:  # noqa: BLE001
            sys.stderr.write(f"error: kb {name} failed ({type(error).__name__}): {error}\n")
            code = 1
    if code == 0:
        return 0, out.getvalue()
    return code, f"exit {code}\n{err.getvalue()}{out.getvalue()}"


def call(name: str, arguments: object) -> tuple[int, str]:
    """(exit code, text) of one tool call run in a fresh process, which loads
    the current `kb` source. When that process ends without an answer, its
    standard error follows the exit code."""
    # A timestamp-based .pyc can survive a same-size edit within one second.
    with tempfile.TemporaryDirectory(prefix="kb-mcp-pycache-") as pycache:
        env = {**os.environ, "PYTHONPYCACHEPREFIX": pycache, "PYTHONDONTWRITEBYTECODE": "1"}
        result = subprocess.run(  # noqa: S603
            [sys.executable, "-P", "-m", "kb.mcp", name, json.dumps(arguments)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env=env,
            check=False,
        )
    code, text = result.returncode, result.stdout.decode("utf-8", "replace")
    if code != 0 and not text.startswith(f"exit {code}\n"):
        text = f"exit {code}\n{result.stderr.decode('utf-8', 'replace')}{text}"
    return code, text


def _error(ident: object, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}


def _dispatch_method(
    ident: object,
    method: str,
    params: dict[str, Any],
    state: dict[str, Any],
) -> dict[str, Any]:
    if method == "initialize":
        requested = params.get("protocolVersion")
        result: dict[str, Any] = {
            "protocolVersion": requested if requested in VERSIONS else VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "kb", "version": _version()},
            "instructions": INSTRUCTIONS,
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": state.setdefault("tools", tools())}
    elif method == "tools/call":
        name = str(params.get("name", ""))
        if not name.startswith("kb_") or name[3:] not in COMMANDS:
            return _error(ident, -32602, f"Unknown tool: {name}")
        arguments = params.get("arguments", {})
        if not isinstance(arguments, dict):
            return _error(ident, -32602, "arguments is not an object")
        code, text = call(name[3:], arguments)
        result = {"content": [{"type": "text", "text": text}], "isError": code != 0}
    else:
        return _error(ident, -32601, f"Method not found: {method}")
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def handle(message: object, state: dict[str, Any]) -> dict[str, Any] | None:
    """The response to one JSON-RPC message, or None for a notification."""
    if (
        not isinstance(message, dict)
        or message.get("jsonrpc") != "2.0"
        or not isinstance(message.get("method"), str)
    ):
        return _error(
            message.get("id") if isinstance(message, dict) else None, -32600, "Invalid Request"
        )
    ident, method = message.get("id"), message["method"]
    if "id" not in message:
        return None
    params = message.get("params", {})
    if not isinstance(params, dict):
        return _error(ident, -32602, "params is not an object")
    return _dispatch_method(ident, method, params, state)


def _version() -> str:
    try:
        return version("kb")
    except PackageNotFoundError:
        return "0"


def _response(message: object, state: dict[str, Any]) -> dict[str, Any] | None:
    """Contain one request failure without terminating the transport."""
    try:
        return handle(message, state)
    except Exception as error:  # noqa: BLE001
        if isinstance(message, dict) and "id" not in message:
            return None
        ident = message.get("id") if isinstance(message, dict) else None
        return _error(ident, -32603, f"Internal error ({type(error).__name__}): {error}")


def serve(source: Iterable[str], sink: io.TextIOBase) -> None:
    """Answer the messages of `source`, one JSON value per line, on `sink`."""
    state: dict[str, Any] = {}
    for line in source:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            responses: list[Any] = [_error(None, -32700, "Parse error")]
        else:
            batch = message if isinstance(message, list) else [message]
            if not batch:
                batch = [None]
            responses = [
                response
                for response in (_response(item, state) for item in batch)
                if response is not None
            ]
            if isinstance(message, list) and message and responses:
                responses = [responses]
        for response in responses:
            sink.write(json.dumps(response, separators=(",", ":")) + "\n")
            sink.flush()


def serve_stdio() -> int:
    """Serve on the process's standard input and output; the output descriptor
    of the process then leads to the standard error."""
    with os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8") as sink:
        sys.stdout.flush()
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        serve(io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8"), sink)
    return 0


def main(args: Sequence[str]) -> int:
    """Run the tool call `<name> <arguments as JSON>` of `call` and write its
    text to the standard output; the exit code is that of the command. The
    output descriptor of the process leads to the standard error meanwhile, so
    that the text holds only the answer."""
    name, arguments = args
    sink = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    sys.stdout.flush()
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    code, text = run(name, json.loads(arguments))
    with sink:
        sink.write(text.encode("utf-8"))
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
