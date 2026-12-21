"""Graph instances by working tree (tools/kb/SPEC.md, section 11).

The main working tree uses the compose service of tools/memgraph/ on its
published port. A linked working tree gets a container from the image of the
compose file, with its data under `.kb/memgraph/` and a loopback port from
the range of `[instances]` in tools/kb/config.toml; `.kb/instance.toml`
records the container, the port, the image, and the time of last use.
`KB_BOLT` overrides the connection for tests against a scratch server.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import socket
import subprocess
import time
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from kb import repo

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

COMPOSE = Path("tools/memgraph/docker-compose.yml")
FILE = repo.STATE / "instance.toml"
DATA = repo.STATE / "memgraph"
REPO_LABEL = "vq.kb.repo"
TREE_LABEL = "vq.kb.worktree"
PORT_LABEL = "vq.kb.port"
BOLT_PORT = 7687
READY_SECONDS = 90


@dataclass(frozen=True)
class Compose:
    image: str
    container: str
    port: int
    flags: tuple[str, ...]


@dataclass(frozen=True)
class Container:
    name: str
    state: str
    worktree: str
    port: int | None

    @property
    def running(self) -> bool:
        return self.state == "running"


def compose(root: Path = repo.ROOT) -> Compose:
    """The image, container name, published Bolt port, and server flags of the
    memgraph service of the compose file."""
    text = (root / COMPOSE).read_text(encoding="utf-8")
    block = re.search(r"^  memgraph:\n(.*?)(?=^  \S|\Z)", text, re.MULTILINE | re.DOTALL)
    if block is None:
        raise repo.KbError(f"{COMPOSE}: no memgraph service")
    body = block.group(1)
    image_match = re.search(r"^\s+image:\s*(\S+)", body, re.MULTILINE)
    container_match = re.search(r"^\s+container_name:\s*(\S+)", body, re.MULTILINE)
    port_match = re.search(rf'^\s*- "127\.0\.0\.1:(\d+):{BOLT_PORT}"', body, re.MULTILINE)
    command_match = re.search(r"^\s+command:\n((?:\s+- .*\n)+)", body, re.MULTILINE)
    fields: dict[str, re.Match[str] | None] = {
        "image": image_match,
        "container": container_match,
        "port": port_match,
        "command": command_match,
    }
    absent = [name for name, match in fields.items() if match is None]
    if (
        absent
        or image_match is None
        or container_match is None
        or port_match is None
        or command_match is None
    ):
        raise repo.KbError(f"{COMPOSE}: the memgraph service lacks {', '.join(absent)}")
    return Compose(
        image_match.group(1),
        container_match.group(1),
        int(port_match.group(1)),
        tuple(re.findall(r'- "(--[^"]+)"', command_match.group(1))),
    )


def _git_path(root: Path, option: str) -> Path:
    git_bin = shutil.which("git") or "git"
    result = subprocess.run(  # noqa: S603
        [git_bin, "rev-parse", "--path-format=absolute", option],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise repo.KbError(f"git rev-parse {option}: {result.stderr.strip()}")
    return Path(result.stdout.strip()).resolve()


def common_dir(root: Path = repo.ROOT) -> Path:
    return _git_path(root, "--git-common-dir")


def is_main(root: Path = repo.ROOT) -> bool:
    """True in the main working tree, whose git directory is the common one."""
    return _git_path(root, "--git-dir") == common_dir(root)


def worktrees(root: Path = repo.ROOT) -> set[str]:
    git_bin = shutil.which("git") or "git"
    result = subprocess.run(  # noqa: S603
        [git_bin, "worktree", "list", "--porcelain"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return {
        str(Path(line.removeprefix("worktree ")).resolve())
        for line in result.stdout.splitlines()
        if line.startswith("worktree ")
    }


def settings(root: Path = repo.ROOT) -> dict[str, object]:
    raw = repo.config(root)["instances"]
    return {str(key): value for key, value in raw.items()} if isinstance(raw, dict) else {}


def container_name(root: Path = repo.ROOT) -> str:
    return "kb-" + hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:12]


def read(root: Path = repo.ROOT) -> dict[str, object] | None:
    try:
        loaded = tomllib.loads((root / FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return {str(key): value for key, value in loaded.items()}


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def write(root: Path, container: str, port: int, image: str) -> None:
    path = root / FILE
    with repo.cache_output(path) as output:
        output.write(
            f'container = "{container}"\nport = {port}\nimage = "{image}"\n'
            f'last_used = "{_now().isoformat().replace("+00:00", "Z")}"\n'
        )


def touch(root: Path, state: Mapping[str, object]) -> None:
    last = state.get("last_used")
    if isinstance(last, str):
        try:
            seen = datetime.fromisoformat(last)
            if 0 <= (_now() - seen).total_seconds() < 60:
                return
        except (ValueError, TypeError):
            pass
    port_val = state["port"]
    port = port_val if isinstance(port_val, int) else int(str(port_val))
    write(root, str(state["container"]), port, str(state["image"]))


def uri(root: Path = repo.ROOT) -> str:
    """The Bolt address of the working tree's instance."""
    override = os.environ.get("KB_BOLT")
    if override is not None and override:
        return override
    if is_main(root):
        return f"bolt://localhost:{compose(root).port}"
    state = read(root)
    if state is None:
        raise repo.KbError(
            "this linked working tree has no graph instance; run `uv run kb instance up`", code=6
        )
    touch(root, state)
    return f"bolt://localhost:{state['port']}"


# Docker ----------------------------------------------------------------------


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    docker_bin = shutil.which("docker") or "docker"
    try:
        result = subprocess.run(  # noqa: S603
            [docker_bin, *args], capture_output=True, text=True, check=False
        )
    except FileNotFoundError:
        raise repo.KbError("docker is not installed", code=6) from None
    if check and result.returncode != 0:
        raise repo.KbError(f"docker {' '.join(args[:2])}: {result.stderr.strip()}", code=6)
    return result


def containers(root: Path = repo.ROOT) -> list[Container]:
    """The containers of the linked working trees of this repository."""
    fmt = "\t".join(
        (
            "{{.Names}}",
            "{{.State}}",
            f'{{{{.Label "{TREE_LABEL}"}}}}',
            f'{{{{.Label "{PORT_LABEL}"}}}}',
        )
    )
    result = _docker(
        "ps", "-a", "--filter", f"label={REPO_LABEL}={common_dir(root)}", "--format", fmt
    )
    found: list[Container] = []
    for line in result.stdout.splitlines():
        name, state, tree, port = line.split("\t")
        found.append(Container(name, state, tree, int(port) if port else None))
    return sorted(found, key=lambda item: item.name)


def state_of(name: str) -> str | None:
    result = _docker("inspect", "--format", "{{.State.Status}}", name, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def running_count(root: Path = repo.ROOT) -> int:
    main = state_of(compose(root).container) == "running"
    return int(main) + sum(item.running for item in containers(root))


def _free_port(root: Path) -> int:
    ports = settings(root)["ports"]
    if not isinstance(ports, list) or len(ports) != 2:
        raise repo.KbError("[instances] ports must be [start, end]", code=6)
    start, end = int(str(ports[0])), int(str(ports[1]))
    taken = {item.port for item in containers(root)}
    for port in range(start, end):
        if port in taken:
            continue
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    raise repo.KbError(f"no free port in {start}..{end - 1} of [instances] ports", code=6)


def wait_ready(address: str, seconds: float = READY_SECONDS) -> None:
    from neo4j import GraphDatabase  # noqa: PLC0415
    from neo4j.exceptions import ServiceUnavailable  # noqa: PLC0415

    deadline = time.monotonic() + seconds
    while True:
        try:
            with GraphDatabase.driver(address, auth=("", "")) as driver:
                driver.verify_connectivity()
        except (ServiceUnavailable, OSError):
            if time.monotonic() >= deadline:
                raise repo.KbError(
                    f"no graph answers at {address} after {seconds} s", code=6
                ) from None
            time.sleep(1)
        else:
            return


def prune(root: Path = repo.ROOT, log: Callable[..., object] = print) -> None:
    """Remove the containers of working trees that no longer exist and stop
    containers idle longer than `[instances] idle_days`."""
    alive = worktrees(root)
    raw_idle = settings(root)["idle_days"]
    idle_days = raw_idle if isinstance(raw_idle, (int, float)) else float(str(raw_idle))
    idle = timedelta(days=idle_days)
    for item in containers(root):
        if str(Path(item.worktree).resolve()) not in alive:
            _docker("rm", "-f", item.name)
            log(f"removed {item.name}: working tree {item.worktree} no longer exists")
            continue
        if not item.running:
            continue
        state = read(Path(item.worktree))
        last_raw = state.get("last_used") if state is not None else None
        last = datetime.fromisoformat(last_raw) if isinstance(last_raw, str) else None
        if last is None or _now() - last > idle:
            _docker("stop", item.name)
            log(
                f"stopped {item.name}: idle since {last_raw if last_raw is not None else 'unknown'}"
            )


def _launch_linked_container(
    root: Path,
    name: str,
    state: str | None,
    record: Mapping[str, object] | None,
    service: Compose,
) -> int:
    raw_limit = settings(root)["max_running"]
    limit = raw_limit if isinstance(raw_limit, int) else int(str(raw_limit))
    if running_count(root) >= limit:
        raise repo.KbError(
            f"{limit} instances run, the limit of [instances] max_running; stop one "
            f"with `uv run kb instance down` in its working tree",
            code=6,
        )
    if state is not None and record is not None:
        _docker("start", name)
        port_val = record["port"]
        return port_val if isinstance(port_val, int) else int(str(port_val))
    if state is not None:
        _docker("rm", "-f", name)
    port = _free_port(root)
    data = root / DATA
    for part in ("lib", "log"):
        (data / part).mkdir(parents=True, exist_ok=True)
    _docker(
        "run",
        "-d",
        "--name",
        name,
        "--user",
        "root",
        "--label",
        f"{REPO_LABEL}={common_dir(root)}",
        "--label",
        f"{TREE_LABEL}={Path(root).resolve()}",
        "--label",
        f"{PORT_LABEL}={port}",
        "-p",
        f"127.0.0.1:{port}:{BOLT_PORT}",
        "-v",
        f"{data / 'lib'}:/var/lib/memgraph",
        "-v",
        f"{data / 'log'}:/var/log/memgraph",
        service.image,
        *service.flags,
    )
    return port


def up(root: Path = repo.ROOT, log: Callable[..., object] = print) -> str:
    service = compose(root)
    if is_main(root):
        if state_of(service.container) != "running":
            _docker("compose", "-f", str(root / COMPOSE), "up", "-d")
        address = uri(root)
        wait_ready(address)
        log(f"main instance {service.container} at {address}")
        return address
    prune(root, log)
    name = container_name(root)
    state = state_of(name)
    record = read(root)
    if state == "running" and record is not None:
        touch(root, record)
    else:
        port = _launch_linked_container(root, name, state, record, service)
        write(root, name, port, service.image)
    address = uri(root)
    wait_ready(address)
    log(f"instance {name} at {address}")
    return address


def down(root: Path = repo.ROOT, log: Callable[..., object] = print) -> None:
    if is_main(root):
        _docker("compose", "-f", str(root / COMPOSE), "down")
        log(f"stopped the main instance {compose(root).container}")
        return
    name = container_name(root)
    if state_of(name) is not None:
        _docker("rm", "-f", name)
        log(f"removed {name}; the graph data stays in {DATA}")
    (root / FILE).unlink(missing_ok=True)


def status(root: Path = repo.ROOT) -> list[str]:
    service = compose(root)
    lines: list[str] = []
    if is_main(root):
        lines.append(
            f"working tree: main; instance {service.container} "
            f"{state_of(service.container) or 'absent'} at {uri(root)}"
        )
    else:
        record = read(root)
        name = container_name(root)
        where = (
            f"port {record['port']}, last used {record['last_used']}"
            if record is not None
            else "no record"
        )
        lines.append(f"working tree: linked; instance {name} {state_of(name) or 'absent'}, {where}")
    lines.append(f"main instance {service.container}: {state_of(service.container) or 'absent'}")
    lines.extend(
        f"{item.name}: {item.state}, port {item.port}, working tree {item.worktree}"
        for item in containers(root)
    )
    lines.append(
        f"running: {running_count(root)} of [instances] max_running {settings(root)['max_running']}"
    )
    return lines
