"""Daily Memgraph backup to an SMB NAS.

The script does not use a local intermediate archive:

1. checks the 24-hour interval against local state unless forced;
2. mounts the SMB share through macOS Keychain if it is not connected;
3. creates a native snapshot;
4. streams DUMP DATABASE through gzip directly to the NAS;
5. validates the dump, counts nodes/relationships/indexes, and writes a manifest;
6. publishes the set with an atomic rename within the SMB share.

Invocation:
  python3 -m tools.memgraph.backup --status
  python3 -m tools.memgraph.backup --if-due
  python3 -m tools.memgraph.backup --force
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import fcntl
import gzip
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlparse

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
MEMGRAPH_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = MEMGRAPH_DIR / "backup.local.toml"
DEFAULT_STATE = MEMGRAPH_DIR / "backup.state.json"
DEFAULT_LOCK = MEMGRAPH_DIR / "backup.lock"
SNAPSHOT_DIR = MEMGRAPH_DIR / "data" / "lib" / "snapshots"
FORMAT_VERSION = 1
MINIMUM_ALLOWED_INTERVAL_HOURS = 24
DOCKER_CONTEXT = "desktop-linux"


class BackupError(RuntimeError):
    pass


@dataclass(frozen=True)
class Config:
    smb_url: str
    mount_point: Path
    backup_subdir: PurePosixPath
    minimum_interval_hours: int
    container_name: str
    mount_timeout_seconds: int
    command_timeout_seconds: int

    @property
    def destination(self) -> Path:
        return self.mount_point.joinpath(*self.backup_subdir.parts)


@dataclass(frozen=True)
class BackupState:
    created_at: datetime
    destination: str
    bundle: str


@dataclass(frozen=True)
class DumpStats:
    lines: int
    nodes: int
    relationships: int
    indexes: int
    uncompressed_bytes: int


@dataclass(frozen=True)
class Snapshot:
    host_path: Path
    container_path: str
    timestamp: int
    creation_time: str


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso_utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def parse_utc(value: str) -> datetime:
    if not isinstance(value, str):
        raise TypeError("timestamp is not a string")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("timestamp does not contain a timezone")
    return parsed.astimezone(UTC)


def require_int(data: Mapping[str, object], key: str, default: int | None = None) -> int:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise BackupError(f"{key} must be an integer")
    return value


def _validate_smb_url(path: Path, smb_url: str) -> None:
    parsed_url = urlparse(smb_url)
    if parsed_url.scheme.lower() != "smb" or parsed_url.hostname is None or not parsed_url.hostname:
        raise BackupError(f"{path}: smb_url must have the form smb://server/share")
    if not parsed_url.path.strip("/"):
        raise BackupError(f"{path}: smb_url must identify a specific share")
    if any(char in smb_url for char in ('"', "\n", "\r")):
        raise BackupError(f"{path}: smb_url contains invalid characters")


def _validate_paths(path: Path, data: Mapping[str, object]) -> tuple[Path, PurePosixPath]:
    mount_point = Path(str(data["mount_point"]))
    if not mount_point.is_absolute():
        raise BackupError(f"{path}: mount_point must be absolute")

    backup_subdir = PurePosixPath(str(data["backup_subdir"]))
    if (
        backup_subdir.is_absolute()
        or not backup_subdir.parts
        or backup_subdir == PurePosixPath(".")
        or ".." in backup_subdir.parts
    ):
        raise BackupError(f"{path}: backup_subdir must be a safe relative path")
    return mount_point, backup_subdir


def load_config(path: Path) -> Config:
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError:
        raise BackupError(
            f"local configuration {path} not found; copy backup.example.toml"
        ) from None
    except tomllib.TOMLDecodeError as error:
        raise BackupError(f"{path}: invalid TOML: {error}") from error

    allowed = {
        "smb_url",
        "mount_point",
        "backup_subdir",
        "minimum_interval_hours",
        "container_name",
        "mount_timeout_seconds",
        "command_timeout_seconds",
    }
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise BackupError(f"{path}: unknown parameters: {', '.join(unknown)}")

    required = ("smb_url", "mount_point", "backup_subdir")
    missing = [key for key in required if not isinstance(data.get(key), str)]
    if missing:
        raise BackupError(f"{path}: missing string parameters: {', '.join(missing)}")

    smb_url = data["smb_url"]
    _validate_smb_url(path, smb_url)
    mount_point, backup_subdir = _validate_paths(path, data)

    minimum_interval_hours = require_int(
        data, "minimum_interval_hours", MINIMUM_ALLOWED_INTERVAL_HOURS
    )
    if minimum_interval_hours < MINIMUM_ALLOWED_INTERVAL_HOURS:
        raise BackupError(
            f"minimum_interval_hours cannot be less than {MINIMUM_ALLOWED_INTERVAL_HOURS}"
        )

    mount_timeout_seconds = require_int(data, "mount_timeout_seconds", 30)
    command_timeout_seconds = require_int(data, "command_timeout_seconds", 900)
    if mount_timeout_seconds <= 0 or command_timeout_seconds <= 0:
        raise BackupError("timeout must be positive")

    container_name = data.get("container_name", "vq-memgraph-mage")
    if not isinstance(container_name, str) or not container_name.strip():
        raise BackupError("container_name must be a nonempty string")

    return Config(
        smb_url=smb_url,
        mount_point=mount_point,
        backup_subdir=backup_subdir,
        minimum_interval_hours=minimum_interval_hours,
        container_name=container_name,
        mount_timeout_seconds=mount_timeout_seconds,
        command_timeout_seconds=command_timeout_seconds,
    )


def read_state(path: Path) -> BackupState | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as error:
        raise BackupError(f"{path}: cannot read local state: {error}") from error
    try:
        return BackupState(
            created_at=parse_utc(data["created_at_utc"]),
            destination=str(data["destination"]),
            bundle=str(data["bundle"]),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise BackupError(f"{path}: invalid local state: {error}") from error


def write_json_atomic(path: Path, data: object) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def write_state(path: Path, state: BackupState) -> None:
    write_json_atomic(
        path,
        {
            "created_at_utc": iso_utc(state.created_at),
            "destination": state.destination,
            "bundle": state.bundle,
        },
    )


def due_status(
    state: BackupState | None,
    destination: Path,
    minimum_interval_hours: int,
    now: datetime,
) -> tuple[bool, str, datetime | None]:
    if state is None:
        return True, "no local state", None
    if state.destination != str(destination):
        return True, "backup destination changed", None
    next_due = state.created_at + timedelta(hours=minimum_interval_hours)
    if now >= next_due:
        return True, "interval elapsed", next_due
    return False, "interval has not elapsed", next_due


@contextmanager
def exclusive_lock(path: Path) -> Generator[None, None, None]:
    with path.open("a+", encoding="utf-8") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupError("another backup process is already running") from None
        yield


def run_capture(
    args: Sequence[str],
    *,
    input_text: str | None = None,
    timeout: int = 30,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    try:
        result = subprocess.run(  # noqa: S603
            args,
            input=input_text,
            text=True,
            capture_output=True,
            timeout=timeout,
            cwd=cwd,
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise BackupError(f"command failed to run: {args[0]}: {error}") from error
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip() or "no diagnostics"
        raise BackupError(
            f"command exited with code {result.returncode}: {' '.join(args)}: {detail}"
        )
    return result.stdout


def docker_environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["DOCKER_CONTEXT"] = DOCKER_CONTEXT
    # DOCKER_HOST takes precedence over DOCKER_CONTEXT in the Docker CLI.
    environment.pop("DOCKER_HOST", None)
    return environment


def mount_record(mount_point: Path) -> str | None:
    output = run_capture(["/sbin/mount"], timeout=10)
    marker = f" on {mount_point} (smbfs,"
    for line in output.splitlines():
        if marker in line:
            return line
    return None


def mount_source(record: str) -> tuple[str | None, str]:
    source = record.split(" on ", 1)[0]
    parsed = urlparse(f"smb:{source}")
    return parsed.hostname, unquote(parsed.path).strip("/")


def matching_mount_record(config: Config) -> str | None:
    record = mount_record(config.mount_point)
    if record is None:
        return None
    actual_host, actual_share = mount_source(record)
    expected = urlparse(config.smb_url)
    expected_share = unquote(expected.path).strip("/")
    if (
        actual_host is None
        or expected.hostname is None
        or actual_host.casefold() != expected.hostname.casefold()
        or actual_share.casefold() != expected_share.casefold()
    ):
        raise BackupError(f"{config.mount_point} is occupied by another SMB share: {record}")
    return record


def ensure_smb_mount(config: Config) -> bool:
    if matching_mount_record(config) is not None:
        return False

    run_capture(
        ["/usr/bin/osascript", "-e", f'mount volume "{config.smb_url}"'],
        timeout=config.mount_timeout_seconds,
    )
    deadline = time.monotonic() + config.mount_timeout_seconds
    while time.monotonic() < deadline:
        if matching_mount_record(config) is not None:
            return True
        time.sleep(0.5)
    raise BackupError(f"SMB share {config.smb_url} did not appear at {config.mount_point}")


def require_smb_mount(config: Config) -> str:
    record = matching_mount_record(config)
    if record is None:
        raise BackupError(f"{config.mount_point} is not an SMB mount; write stopped")
    return record


def docker_mgconsole(config: Config, query: str, output_format: str) -> str:
    return run_capture(
        [
            "docker",
            "exec",
            "-i",
            config.container_name,
            "mgconsole",
            f"--output_format={output_format}",
            "--no_history",
        ],
        input_text=query,
        timeout=config.command_timeout_seconds,
        env=docker_environment(),
    )


def container_image(config: Config) -> str:
    running = run_capture(
        ["docker", "inspect", "--format={{.State.Running}}", config.container_name],
        timeout=30,
        env=docker_environment(),
    ).strip()
    if running != "true":
        raise BackupError(f"container {config.container_name} is not running")
    return run_capture(
        ["docker", "inspect", "--format={{.Config.Image}}", config.container_name],
        timeout=30,
        env=docker_environment(),
    ).strip()


def create_snapshot(config: Config) -> Snapshot:
    docker_mgconsole(config, "CREATE SNAPSHOT;\n", "csv")
    output = docker_mgconsole(config, "SHOW SNAPSHOTS;\n", "csv")
    return parse_snapshot_output(output)


def _extract_latest_snapshot_row(output: str) -> tuple[str, int, str]:
    reader = csv.DictReader(io.StringIO(output))
    required = {"path", "timestamp", "creation_time"}
    if reader.fieldnames is None or not required.issubset(reader.fieldnames):
        raise ValueError(f"header {reader.fieldnames}; expected {sorted(required)}")
    rows = list(reader)
    row = max(rows, key=lambda item: int(item["timestamp"]))
    return str(row["path"]).strip('"'), int(row["timestamp"]), str(row["creation_time"]).strip('"')


def parse_snapshot_output(
    output: str,
    snapshot_dir: Path | None = None,
) -> Snapshot:
    if snapshot_dir is None:
        snapshot_dir = SNAPSHOT_DIR
    try:
        container_path, timestamp, creation_time = _extract_latest_snapshot_row(output)
    except (KeyError, TypeError, ValueError) as error:
        raise BackupError(f"SHOW SNAPSHOTS returned an unexpected response: {error}") from error
    if not container_path:
        raise BackupError("SHOW SNAPSHOTS returned an empty path")
    host_path = snapshot_dir / Path(container_path).name
    if not host_path.is_file():
        raise BackupError(f"snapshot is absent from the bind mount: {host_path}")
    return Snapshot(host_path, container_path, timestamp, creation_time)


def stream_dump(config: Config, destination: Path) -> None:
    gzip_bin = shutil.which("gzip")
    if gzip_bin is None:
        raise BackupError("gzip is absent from PATH")
    command = [
        "docker",
        "exec",
        "-i",
        config.container_name,
        "mgconsole",
        "--output_format=cypherl",
        "--no_history",
    ]
    try:
        with destination.open("wb") as output:
            database = subprocess.Popen(  # noqa: S603
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=docker_environment(),
            )
            if database.stdout is None:
                raise BackupError("docker exec did not expose stdout pipe")
            compressor = subprocess.Popen(  # noqa: S603
                [gzip_bin, "-c"],
                stdin=database.stdout,
                stdout=output,
                stderr=subprocess.PIPE,
            )
            database.stdout.close()
            try:
                _, database_error = database.communicate(
                    input=b"DUMP DATABASE;\n",
                    timeout=config.command_timeout_seconds,
                )
                _, gzip_error = compressor.communicate(
                    timeout=config.command_timeout_seconds,
                )
            except subprocess.TimeoutExpired as error:
                database.kill()
                compressor.kill()
                database.wait()
                compressor.wait()
                raise BackupError("DUMP DATABASE exceeded the timeout") from error
    except OSError as error:
        raise BackupError(f"failed to write {destination}: {error}") from error

    if database.returncode:
        detail = database_error.decode("utf-8", errors="replace").strip()
        raise BackupError(f"DUMP DATABASE exited with code {database.returncode}: {detail}")
    if compressor.returncode:
        detail = gzip_error.decode("utf-8", errors="replace").strip()
        raise BackupError(f"gzip exited with code {compressor.returncode}: {detail}")


def _scan_dump_lines(path: Path) -> tuple[DumpStats, bool, bool]:
    lines = nodes = relationships = indexes = uncompressed_bytes = 0
    cleanup = drop_temporary_index = False
    with gzip.open(path, "rb") as fh:
        for line in fh:
            lines += 1
            uncompressed_bytes += len(line)
            if line.startswith(b"CREATE (:__mg_vertex__"):
                nodes += 1
            elif line.startswith(b"MATCH (u:__mg_vertex__), (v:__mg_vertex__)"):
                relationships += 1
            elif line.startswith(b"CREATE INDEX ON :") and b":__mg_vertex__" not in line:
                indexes += 1
            elif line.startswith(b"DROP INDEX ON :__mg_vertex__"):
                drop_temporary_index = True
            elif line.startswith(b"MATCH (u) REMOVE u:__mg_vertex__"):
                cleanup = True
    return (
        DumpStats(lines, nodes, relationships, indexes, uncompressed_bytes),
        cleanup,
        drop_temporary_index,
    )


def inspect_dump(path: Path) -> DumpStats:
    try:
        stats, cleanup, drop_temporary_index = _scan_dump_lines(path)
    except (OSError, EOFError, gzip.BadGzipFile) as error:
        raise BackupError(f"{path}: corrupt gzip: {error}") from error
    if stats.nodes <= 0:
        raise BackupError(f"{path}: dump contains no nodes")
    if stats.relationships <= 0:
        raise BackupError(f"{path}: dump contains no relationships")
    if not cleanup or not drop_temporary_index:
        raise BackupError(f"{path}: dump lacks final cleanup of temporary data")
    return stats


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def git_metadata() -> dict[str, object]:
    head = run_capture(["git", "rev-parse", "HEAD"], cwd=ROOT, timeout=30).strip()
    branch = run_capture(["git", "branch", "--show-current"], cwd=ROOT, timeout=30).strip()
    status = run_capture(["git", "status", "--porcelain=v1"], cwd=ROOT, timeout=30)
    return {
        "head": head,
        "branch": branch or None,
        "dirty": bool(status.strip()),
        "status_sha256": hashlib.sha256(status.encode("utf-8")).hexdigest(),
    }


def latest_remote_state(destination: Path) -> BackupState | None:
    if not destination.exists():
        return None
    latest = None
    try:
        children = list(destination.iterdir())
    except OSError as error:
        raise BackupError(f"cannot read {destination}: {error}") from error
    for child in children:
        if not child.is_dir() or child.name.startswith("."):
            continue
        manifest_path = child / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest["format_version"] != FORMAT_VERSION:
                continue
            files = manifest["files"]
            if not files or any(not (child / relative).is_file() for relative in files):
                continue
            created_at = parse_utc(manifest["created_at_utc"])
        except (
            FileNotFoundError,
            OSError,
            KeyError,
            TypeError,
            ValueError,
            json.JSONDecodeError,
        ):
            continue
        state = BackupState(created_at, str(destination), child.name)
        if latest is None or state.created_at > latest.created_at:
            latest = state
    return latest


def backup_name(created_at: datetime) -> str:
    return created_at.astimezone(UTC).strftime("%Y-%m-%dT%H-%M-%SZ")


def _copy_and_sha256(source: Path, destination: Path) -> str:
    """Copy a file while hashing its bytes from one open descriptor."""
    digest = hashlib.sha256()
    with source.open("rb") as inp, destination.open("wb") as out:
        for chunk in iter(lambda: inp.read(1 << 20), b""):
            digest.update(chunk)
            out.write(chunk)
    with contextlib.suppress(OSError):
        shutil.copystat(source, destination)
    return digest.hexdigest()


def _copy_verified_snapshot(source: Path, destination: Path) -> str:
    source_hash = _copy_and_sha256(source, destination)
    copied_hash = sha256(destination)
    if source_hash != copied_hash:
        raise BackupError(f"snapshot SHA-256 does not match after copying: {destination}")
    return copied_hash


def create_bundle(
    config: Config,
    created_at: datetime,
    *,
    forced: bool = False,
) -> BackupState:
    require_smb_mount(config)
    destination = config.destination
    destination.mkdir(parents=True, exist_ok=True)
    require_smb_mount(config)

    name = backup_name(created_at)
    final = destination / name
    partial = destination / f".{name}.partial-{os.getpid()}"
    if final.exists():
        raise BackupError(f"backup set already exists: {final}")
    if partial.exists():
        raise BackupError(f"temporary backup set already exists: {partial}")

    partial.mkdir()
    try:
        image = container_image(config)
        snapshot = create_snapshot(config)
        require_smb_mount(config)

        snapshot_dir = partial / "snapshot"
        snapshot_dir.mkdir()
        snapshot_path = snapshot_dir / snapshot.host_path.name
        copied_snapshot_hash = _copy_verified_snapshot(snapshot.host_path, snapshot_path)

        require_smb_mount(config)
        dump_path = partial / "database.cypherl.gz"
        stream_dump(config, dump_path)
        dump_stats = inspect_dump(dump_path)

        files = {
            "database.cypherl.gz": {
                "sha256": sha256(dump_path),
                "size": dump_path.stat().st_size,
                "uncompressed_size": dump_stats.uncompressed_bytes,
            },
            f"snapshot/{snapshot_path.name}": {
                "sha256": copied_snapshot_hash,
                "size": snapshot_path.stat().st_size,
            },
        }
        checksums = "".join(
            f"{details['sha256']}  {relative}\n" for relative, details in files.items()
        )
        (partial / "SHA256SUMS").write_text(checksums, encoding="ascii")

        manifest = {
            "format_version": FORMAT_VERSION,
            "project": "vq-hr-ecu",
            "created_at_utc": iso_utc(created_at),
            "minimum_interval_hours": config.minimum_interval_hours,
            "forced": forced,
            "source": {
                "container": config.container_name,
                "image": image,
                "mount": require_smb_mount(config),
            },
            "database": {
                "nodes": dump_stats.nodes,
                "relationships": dump_stats.relationships,
                "indexes": dump_stats.indexes,
                "dump_lines": dump_stats.lines,
            },
            "snapshot": {
                "container_path": snapshot.container_path,
                "timestamp": snapshot.timestamp,
                "creation_time": snapshot.creation_time,
                "filename": snapshot_path.name,
            },
            "git": git_metadata(),
            "files": files,
        }
        write_json_atomic(partial / "manifest.json", manifest)

        require_smb_mount(config)
        partial.rename(final)
    except Exception:
        with contextlib.suppress(OSError):
            if partial.exists():
                shutil.rmtree(partial)
        raise
    return BackupState(created_at, str(destination), final.name)


def print_status(config: Config, state: BackupState | None, now: datetime) -> bool:
    due, reason, next_due = due_status(
        state,
        config.destination,
        config.minimum_interval_hours,
        now,
    )
    parts = [f"due={'true' if due else 'false'}", f"reason={reason}"]
    if state is not None:
        parts.append(f"last_success={iso_utc(state.created_at)}")
    if next_due is not None:
        parts.append(f"next_due={iso_utc(next_due)}")
    parts.append(f"destination={config.destination}")
    print(" ".join(parts))
    return due


def run_backup(
    config: Config,
    state_path: Path,
    lock_path: Path,
    *,
    force: bool = False,
) -> int:
    with exclusive_lock(lock_path):
        now = utc_now()
        if not force:
            state = read_state(state_path)
            due, _, _ = due_status(
                state,
                config.destination,
                config.minimum_interval_hours,
                now,
            )
            if not due:
                print_status(config, state, now)
                return 0

        mounted_by_script = ensure_smb_mount(config)
        if not force:
            remote_state = latest_remote_state(config.destination)
            if remote_state is not None:
                remote_due, _, _ = due_status(
                    remote_state,
                    config.destination,
                    config.minimum_interval_hours,
                    now,
                )
                if not remote_due:
                    write_state(state_path, remote_state)
                    print_status(config, remote_state, now)
                    return 0

        created = create_bundle(config, now, forced=force)
        write_state(state_path, created)
        print(
            f"backup_created={created.bundle} destination={created.destination} "
            f"mounted_by_script={'true' if mounted_by_script else 'false'} "
            f"forced={'true' if force else 'false'}"
        )
        return 0


def parser() -> argparse.ArgumentParser:
    out = argparse.ArgumentParser(description=__doc__)
    mode = out.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--status",
        action="store_true",
        help="check the local 24-hour interval without connecting the NAS",
    )
    mode.add_argument(
        "--if-due",
        action="store_true",
        help="create a backup only when the interval has elapsed",
    )
    mode.add_argument(
        "--force",
        action="store_true",
        help="create a backup without applying the 24-hour interval",
    )
    out.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    out.add_argument("--state-file", type=Path, default=DEFAULT_STATE)
    out.add_argument("--lock-file", type=Path, default=DEFAULT_LOCK)
    return out


def main() -> int:
    args = parser().parse_args()
    try:
        config = load_config(args.config.expanduser().resolve())
        state_path = args.state_file.expanduser().resolve()
        if args.status:
            print_status(config, read_state(state_path), utc_now())
            return 0
        return run_backup(
            config,
            state_path,
            args.lock_file.expanduser().resolve(),
            force=args.force,
        )
    except BackupError as error:
        print(f"backup error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
