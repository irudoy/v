"""Optional read-only ``vq_kb`` and ``vq_consult`` MCP extension for ``nulz.vq``.

Read-only repository proxy servers are mounted only when a local ``vq``
checkout containing ``tools/kb`` and/or ``tools/consult_kb.py`` is configured
(via plugin settings, ``agent_settings.repo_root``, or ``NULZ_VQ_REPO_ROOT``)
or auto-discovered from the plugin's own repository tree. Standalone installs
without a local checkout cleanly expose zero proxy servers while keeping the
VQ HR system prompt context active.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from nulz.mcp.errors import McpToolError, ValidationError
from nulz.mcp.protocol import McpProtocolHandler, ToolRegistry, ToolSpec
from nulz.sdk import McpExtensionProvider

CommandRunner = Callable[[Sequence[str], Path, float], tuple[int, str, str]]

VQ_REPO_ROOT_ENV_VAR = "NULZ_VQ_REPO_ROOT"

# Explicitly allow-listed read-only KB subcommands (excludes all writers such as `apply`).
READ_ONLY_KB_COMMANDS: tuple[str, ...] = (
    "brief",
    "coverage",
    "show",
    "at",
    "where",
    "impact",
    "path",
    "find",
    "gaps",
    "code",
    "suggest",
    "log",
)

# Explicitly allow-listed read-only CONSULT-III Plus query subcommands.
READ_ONLY_CONSULT_COMMANDS: tuple[str, ...] = (
    "did",
    "monitor",
    "dtc",
    "atws",
    "repro",
    "vehicle",
)

MAX_PROXY_OUTPUT_CHARS = 64_000


def _default_runner(cmd: Sequence[str], cwd: Path, timeout_s: float) -> tuple[int, str, str]:
    extra: dict[str, Any] = {}
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if creationflags:
            extra["creationflags"] = creationflags
    proc = subprocess.run(
        list(cmd),
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
        **extra,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _trim_output(text: str) -> str:
    if len(text) <= MAX_PROXY_OUTPUT_CHARS:
        return text
    return (
        text[:MAX_PROXY_OUTPUT_CHARS]
        + f"\n... <truncated {len(text) - MAX_PROXY_OUTPUT_CHARS} chars>"
    )


def detect_vq_repo_root(
    *configured_paths: str,
    search_ancestors: bool = True,
) -> Path | None:
    """Resolve a local ``vq`` repository root containing ``tools/kb`` or ``tools/consult_kb.py``."""
    candidates: list[Path] = []
    for raw in configured_paths:
        text = str(raw or "").strip()
        if text:
            candidates.append(Path(text).expanduser().resolve())
    env_root = os.environ.get(VQ_REPO_ROOT_ENV_VAR, "").strip()
    if env_root:
        candidates.append(Path(env_root).expanduser().resolve())
    if search_ancestors:
        here = Path(__file__).resolve()
        for parent in here.parents:
            candidates.append(parent)
    seen: set[Path] = set()
    for root in candidates:
        if root in seen:
            continue
        seen.add(root)
        if (root / "tools" / "kb").is_dir() or (root / "tools" / "consult_kb.py").is_file():
            return root
    return None


def _run_proxy_command(
    runner: CommandRunner,
    cmd: list[str],
    repo_root: Path,
    *,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    try:
        code, stdout, stderr = runner(cmd, repo_root, timeout_s)
    except subprocess.TimeoutExpired as error:
        raise McpToolError(
            f"Repository query timed out after {timeout_s:.0f}s "
            "(the KB index may be synchronizing under .kb/lock)."
        ) from error
    except OSError as error:
        raise McpToolError(f"Failed to launch repository query: {error}") from error
    if code != 0:
        detail = (stderr or stdout).strip() or f"exit code {code}"
        raise McpToolError(f"Repository query failed ({code}): {detail[:600]}")
    return {
        "ok": True,
        "output": _trim_output(stdout.strip()),
        "stderr": _trim_output(stderr.strip()) if stderr.strip() else "",
    }


def _resolve_repo_kb_cmd(repo_root: Path, subcmd: str, argv: list[str]) -> list[str]:
    if sys.platform == "win32":
        venv_kb = repo_root / ".venv" / "Scripts" / "kb.exe"
        venv_py = repo_root / ".venv" / "Scripts" / "python.exe"
    else:
        venv_kb = repo_root / ".venv" / "bin" / "kb"
        venv_py = repo_root / ".venv" / "bin" / "python"
    if venv_kb.is_file():
        return [str(venv_kb), subcmd, *argv]
    if venv_py.is_file():
        return [
            str(venv_py),
            "-c",
            "import sys; from kb.cli import main; raise SystemExit(main(sys.argv[1:]))",
            subcmd,
            *argv,
        ]
    uv_bin = shutil.which("uv")
    if uv_bin:
        return [uv_bin, "run", "kb", subcmd, *argv]
    return [
        sys.executable,
        "-c",
        "import sys; from kb.cli import main; raise SystemExit(main(sys.argv[1:]))",
        subcmd,
        *argv,
    ]


def _resolve_repo_python(repo_root: Path) -> str:
    venv_py = (
        repo_root / ".venv" / "Scripts" / "python.exe"
        if sys.platform == "win32"
        else repo_root / ".venv" / "bin" / "python"
    )
    if venv_py.is_file():
        return str(venv_py)
    if not getattr(sys, "frozen", False):
        return sys.executable
    return shutil.which("python3") or shutil.which("python") or sys.executable


def build_vq_kb_handler(
    repo_root: Path,
    *,
    runner: CommandRunner | None = None,
) -> McpProtocolHandler | None:
    """Build a strictly read-only MCP protocol handler wrapping ``tools/kb``."""
    if not (repo_root / "tools" / "kb").is_dir():
        return None
    exec_runner = runner or _default_runner
    registry = ToolRegistry()

    def _run_kb(subcmd: str, argv: list[str]) -> dict[str, Any]:
        if subcmd not in READ_ONLY_KB_COMMANDS:
            raise ValidationError(f"KB command {subcmd!r} is not permitted in read-only proxy.")
        cmd = _resolve_repo_kb_cmd(repo_root, subcmd, argv)
        return _run_proxy_command(exec_runner, cmd, repo_root, timeout_s=90.0)

    def _kb_brief(_args: dict[str, Any]) -> dict[str, Any]:
        return _run_kb("brief", [])

    def _kb_show(args: dict[str, Any]) -> dict[str, Any]:
        target = str(args.get("target", "")).strip()
        if not target:
            raise ValidationError("target is required.")
        return _run_kb("show", [target])

    def _kb_at(args: dict[str, Any]) -> dict[str, Any]:
        target = str(args.get("target", "")).strip()
        if not target:
            raise ValidationError("target is required (e.g. '7mfk:0003c3ac').")
        return _run_kb("at", [target])

    def _kb_where(args: dict[str, Any]) -> dict[str, Any]:
        meaning = str(args.get("meaning", "")).strip()
        if not meaning:
            raise ValidationError("meaning is required.")
        return _run_kb("where", [meaning])

    def _kb_find(args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query", "")).strip()
        if not query:
            raise ValidationError("query is required.")
        return _run_kb("find", query.split())

    def _kb_impact(args: dict[str, Any]) -> dict[str, Any]:
        target = str(args.get("target", "")).strip()
        if not target:
            raise ValidationError("target is required.")
        return _run_kb("impact", [target])

    def _kb_path(args: dict[str, Any]) -> dict[str, Any]:
        src = str(args.get("source", "")).strip()
        dst = str(args.get("target", "")).strip()
        if not src or not dst:
            raise ValidationError("source and target are required.")
        return _run_kb("path", [src, dst])

    def _kb_code(args: dict[str, Any]) -> dict[str, Any]:
        target = str(args.get("target", "")).strip()
        if not target:
            raise ValidationError("target is required.")
        return _run_kb("code", [target])

    def _kb_gaps(args: dict[str, Any]) -> dict[str, Any]:
        argv: list[str] = []
        if args.get("feature"):
            argv.extend(["--feature", str(args["feature"]).strip()])
        if args.get("layout"):
            argv.extend(["--layout", str(args["layout"]).strip()])
        return _run_kb("gaps", argv)

    def _kb_suggest(args: dict[str, Any]) -> dict[str, Any]:
        target = str(args.get("target", "")).strip()
        layout = str(args.get("layout", "")).strip()
        if not target or not layout:
            raise ValidationError("target and layout are required.")
        return _run_kb("suggest", [target, "--layout", layout])

    def _kb_log(args: dict[str, Any]) -> dict[str, Any]:
        target = str(args.get("target", "")).strip()
        if not target:
            raise ValidationError("target is required.")
        return _run_kb("log", [target])

    specs = (
        (
            "kb_brief",
            "Show summary of the ECU knowledge base.",
            {"type": "object", "properties": {}},
            _kb_brief,
        ),
        (
            "kb_show",
            "Show reviewed facts for a symbol, function, or table.",
            {
                "type": "object",
                "required": ["target"],
                "properties": {"target": {"type": "string"}},
            },
            _kb_show,
        ),
        (
            "kb_at",
            "Resolve what lives at a layout:address.",
            {
                "type": "object",
                "required": ["target"],
                "properties": {"target": {"type": "string"}},
            },
            _kb_at,
        ),
        (
            "kb_where",
            "Locate a semantic meaning across ROM layouts.",
            {
                "type": "object",
                "required": ["meaning"],
                "properties": {"meaning": {"type": "string"}},
            },
            _kb_where,
        ),
        (
            "kb_find",
            "Search KB entities by keywords.",
            {"type": "object", "required": ["query"], "properties": {"query": {"type": "string"}}},
            _kb_find,
        ),
        (
            "kb_impact",
            "Show downstream code/tables depending on a target.",
            {
                "type": "object",
                "required": ["target"],
                "properties": {"target": {"type": "string"}},
            },
            _kb_impact,
        ),
        (
            "kb_path",
            "Find call/data path between two symbols.",
            {
                "type": "object",
                "required": ["source", "target"],
                "properties": {"source": {"type": "string"}, "target": {"type": "string"}},
            },
            _kb_path,
        ),
        (
            "kb_code",
            "Read disassembly/code for a function.",
            {
                "type": "object",
                "required": ["target"],
                "properties": {"target": {"type": "string"}},
            },
            _kb_code,
        ),
        (
            "kb_gaps",
            "List missing feature/layout coverage.",
            {
                "type": "object",
                "properties": {"feature": {"type": "string"}, "layout": {"type": "string"}},
            },
            _kb_gaps,
        ),
        (
            "kb_suggest",
            "Suggest homologous candidates on another layout.",
            {
                "type": "object",
                "required": ["target", "layout"],
                "properties": {"target": {"type": "string"}, "layout": {"type": "string"}},
            },
            _kb_suggest,
        ),
        (
            "kb_log",
            "Show correction history of a KB entity.",
            {
                "type": "object",
                "required": ["target"],
                "properties": {"target": {"type": "string"}},
            },
            _kb_log,
        ),
    )
    for name, desc, schema, fn in specs:
        registry.register(
            ToolSpec(
                name=name,
                description=desc,
                input_schema=schema,
                handler=fn,
                read_only=True,
            )
        )
    return McpProtocolHandler(
        registry,
        server_name="vq_kb",
        instructions="Read-only ECU firmware knowledge base proxy (tools/kb).",
    )


def build_vq_consult_handler(
    repo_root: Path,
    *,
    runner: CommandRunner | None = None,
) -> McpProtocolHandler | None:
    """Build a strictly read-only MCP protocol handler wrapping ``tools/consult_kb.py``."""
    script = repo_root / "tools" / "consult_kb.py"
    if not script.is_file():
        return None
    exec_runner = runner or _default_runner
    registry = ToolRegistry()

    def _run_consult(subcmd: str, argv: list[str]) -> dict[str, Any]:
        if subcmd not in READ_ONLY_CONSULT_COMMANDS:
            raise ValidationError(f"CONSULT command {subcmd!r} is not permitted.")
        cmd = [_resolve_repo_python(repo_root), str(script), subcmd, *argv]
        return _run_proxy_command(exec_runner, cmd, repo_root)

    def _build_query_handler(subcmd: str):
        def _handler(args: dict[str, Any]) -> dict[str, Any]:
            argv: list[str] = []
            query = str(args.get("query", "")).strip()
            if subcmd == "vehicle" and not query:
                raise ValidationError(
                    "query is required for consult_vehicle (e.g. 'V36', 'VQ25HR', 'G37')."
                )
            if query:
                argv.append(query)
            if args.get("family") is not None:
                argv.extend(["--family", str(args["family"])])
            elif subcmd in {"did", "monitor", "dtc", "atws"}:
                argv.extend(["--family", "1"])
            if args.get("ev") is not None:
                argv.extend(["--ev", str(args["ev"])])
            if args.get("limit") is not None:
                argv.extend(["--limit", str(int(args["limit"]))])
            return _run_consult(subcmd, argv)

        return _handler

    consult_specs = (
        (
            "consult_did",
            "Lookup SID 0x22 DID definitions, scalings, and units in CONSULT-III Plus KB.",
        ),
        ("consult_monitor", "Search CONSULT-III Plus Data Monitor items."),
        ("consult_dtc", "Lookup DTC codes and descriptions in CONSULT-III Plus KB."),
        ("consult_atws", "Lookup Active Tests and Work Supports in CONSULT-III Plus KB."),
        ("consult_repro", "Lookup factory ECU reprogramming calibration chains."),
        ("consult_vehicle", "Search vehicle/engine variant identifiers in CONSULT-III Plus KB."),
    )
    for tool_name, desc in consult_specs:
        subcmd = tool_name.removeprefix("consult_")
        schema: dict[str, Any] = {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "family": {"type": ["integer", "string"]},
                "ev": {"type": ["integer", "string"]},
                "limit": {"type": "integer"},
            },
        }
        if subcmd == "vehicle":
            schema["required"] = ["query"]
        registry.register(
            ToolSpec(
                name=tool_name,
                description=desc,
                input_schema=schema,
                handler=_build_query_handler(subcmd),
                read_only=True,
            )
        )
    return McpProtocolHandler(
        registry,
        server_name="vq_consult",
        instructions="Read-only CONSULT-III Plus diagnostic reference proxy.",
    )


class VqMcpExtensionProvider(McpExtensionProvider):
    """Contributes optional read-only ``vq_kb``/``vq_consult`` proxies and VQ prompt context."""

    extension_id = "nulz.vq.mcp"
    display_name = "Nissan VQ HR / Hitachi Calibration Context"

    def __init__(
        self,
        *,
        settings_getter: Callable[[], Mapping[str, Any]] | None = None,
        runner: CommandRunner | None = None,
    ) -> None:
        self._settings_getter = settings_getter
        self._runner = runner

    def _configured_repo_root(self, agent_settings: Any) -> str:
        if callable(self._settings_getter):
            try:
                cfg = self._settings_getter() or {}
                val = str(cfg.get("vq_repo_root") or cfg.get("repo_root") or "").strip()
                if val:
                    return val
            except Exception:
                pass
        return str(getattr(agent_settings, "repo_root", "") or "").strip()

    def build_readonly_servers(self, agent_settings: Any) -> Mapping[str, Any]:
        configured = self._configured_repo_root(agent_settings)
        root = detect_vq_repo_root(configured)
        if root is None:
            return {}
        expose_kb = bool(getattr(agent_settings, "expose_vq_kb", True))
        expose_consult = bool(getattr(agent_settings, "expose_vq_consult", True))
        servers: dict[str, McpProtocolHandler] = {}
        if expose_kb:
            kb_handler = build_vq_kb_handler(root, runner=self._runner)
            if kb_handler is not None:
                servers["vq_kb"] = kb_handler
        if expose_consult:
            consult_handler = build_vq_consult_handler(root, runner=self._runner)
            if consult_handler is not None:
                servers["vq_consult"] = consult_handler
        return servers

    def system_prompt_fragment(self, agent_settings: Any = None) -> str:
        del agent_settings
        return (
            "Active platform plugin: Nissan/Infiniti VQ HR (Hitachi SH7058/SH7059) "
            "with CAN Telemetry v3 (0x6F0..0x6F9 + stock Nissan CAN), Nissan NCS/KWP2000 "
            "diagnostics (0x10 0xC0 / 0x22 / 0x21 / 0xAC / 0x3B), dual-bank fuel/MAF/CVTC "
            "calibration tables, and SH705x checksums. Never claim an image was flashed "
            "unless explicitly confirmed by hardware verification."
        )


__all__ = [
    "MAX_PROXY_OUTPUT_CHARS",
    "READ_ONLY_CONSULT_COMMANDS",
    "READ_ONLY_KB_COMMANDS",
    "VQ_REPO_ROOT_ENV_VAR",
    "VqMcpExtensionProvider",
    "build_vq_consult_handler",
    "build_vq_kb_handler",
    "detect_vq_repo_root",
]
