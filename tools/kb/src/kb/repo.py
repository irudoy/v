"""Repository paths, the image catalog, the layouts, and the kb configuration."""

from __future__ import annotations

import csv
import gc
import hashlib
import io
import pickle
import re
import struct
import tempfile
import tomllib
import zlib
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any

from kb import source_documents

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping

ROOT = Path(__file__).resolve().parents[4]
CATALOG = Path("rom-images/roms.csv")
HOMOLOGY = Path("rom-images/homology.toml")
CONFIG = Path("tools/kb/config.toml")
OWNER_CONFIG = Path("tools/kb/owners.toml")
GHIDRA_PIN = Path("tools/ghidra/headless-analyze.sh")
GHIDRA_SCRIPTS = Path("tools/ghidra")
L0 = Path("l0")
STATE = Path(".kb")


class _ConfigurationDocuments:
    """Bounded immutable preparation of exact configuration text.

    Readers still select and read their sources on every call. Each result
    is separate, and owner validation executes after preparation. The budget
    counts UTF-8 source bytes and serialized documents, not object overhead.
    """

    def __init__(
        self,
        parser: Callable[[str], dict[str, Any]] = tomllib.loads,
        capacity: int = 64 << 20,
    ) -> None:
        self.parser = parser
        self.capacity = capacity
        self.entries: OrderedDict[str, tuple[bytes, int]] = OrderedDict()
        self.bytes = 0
        self.lock = Lock()

    def loads(self, text: str) -> dict[str, Any]:
        if type(text) is not str:
            return self.parser(text)
        with self.lock:
            held = self.entries.get(text)
            if held is not None:
                self.entries.move_to_end(text)
        if held is not None:
            return source_documents.thaw(held[0])
        document = self.parser(text)
        try:
            packed = source_documents.freeze(
                document, native=self.parser is source_documents.TOML_LOADS
            )
        except (pickle.PicklingError, TypeError, RecursionError):
            return document
        try:
            size = len(text.encode("utf-8")) + len(packed)
        except UnicodeError:
            return document
        if size <= self.capacity:
            with self.lock:
                if text not in self.entries:
                    while self.entries and self.bytes + size > self.capacity:
                        _, (_, removed) = self.entries.popitem(last=False)
                        self.bytes -= removed
                    self.entries[text] = packed, size
                    self.bytes += size
                self.entries.move_to_end(text)
        return document


_CONFIG_DOCUMENTS = _ConfigurationDocuments()


def _configuration_document(text: str) -> dict[str, Any]:
    # A supplied parser owns its preparation and must execute on every call.
    if tomllib.loads is not _CONFIG_DOCUMENTS.parser:
        return tomllib.loads(text)
    return _CONFIG_DOCUMENTS.loads(text)


class KbError(Exception):
    """A usage or data error that a command reports with its exit code."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


STAGE_ACTIVE = "active"
STAGE_PARKED = "parked"
STAGES = frozenset({STAGE_ACTIVE, STAGE_PARKED})


@dataclass(frozen=True)
class Image:
    rom: str
    path: Path
    sha256: str
    stage: str = STAGE_ACTIVE


@dataclass(frozen=True)
class Layout:
    id: str
    family: str
    kind: str
    mcu: str
    image: str
    images: tuple[str, ...]
    has_l0: bool = True


def has_l0(layout: object) -> bool:
    """Whether a layout carries a tracked L0 export (defaults True for test mocks)."""
    return True if layout is None else bool(getattr(layout, "has_l0", True))


def _row_stage(row: Mapping[str, str | None]) -> str:
    rom = row.get("rom")
    if rom is None or not rom:
        return ""
    return (row.get("stage") or "").strip() or STAGE_ACTIVE


def _is_rom_row(row: Mapping[str, str | None], *, include_parked: bool = False) -> bool:
    rom = (row.get("rom") or "").strip()
    if not rom:
        return False
    return include_parked or _row_stage(row) != STAGE_PARKED


def active_catalog_bytes(data: bytes) -> bytes:
    """Canonical catalog bytes excluding parked and non-ROM catalog rows.

    Arbitrary non-catalog fixture bytes are returned unchanged so boundary
    tests keep direct sensitivity to catalog file mutations.
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    reader = csv.DictReader(io.StringIO(text, newline=""))
    fieldnames = tuple(reader.fieldnames or ())
    if not {"path", "rom", "sha256"} <= set(fieldnames):
        return data
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    for row in reader:
        if not _is_rom_row(row, include_parked=False):
            continue
        writer.writerow({key: row.get(key, "") for key in fieldnames})
    return out.getvalue().encode("utf-8")


@lru_cache(maxsize=32)
def _images_from_bytes(root: Path, data: bytes, *, include_parked: bool) -> dict[str, Image]:
    found: dict[str, Image] = {}
    for row in csv.DictReader(io.StringIO(data.decode("utf-8"))):
        if not _is_rom_row(row, include_parked=include_parked):
            continue
        rom = (row.get("rom") or "").strip()
        stage = _row_stage(row)
        found[rom] = Image(rom, root / "rom-images" / row["path"], row["sha256"], stage)
    return found


def images(root: Path | str = ROOT, *, include_parked: bool = False) -> dict[str, Image]:
    """Return {ROM key: Image} of the image catalog."""
    root_path = Path(root)
    data = (root_path / CATALOG).read_bytes()
    return dict(_images_from_bytes(root_path, data, include_parked=include_parked))


def layouts(
    root: Path | str = ROOT,
    overlay: Mapping[Path, str | None] | None = None,
) -> dict[str, Layout]:
    """Return {layout id: Layout} in canonical order, from the family registry."""
    text = (overlay or {}).get(HOMOLOGY)
    if text is None:
        text = (Path(root) / HOMOLOGY).read_text(encoding="utf-8")
    document = tomllib.loads(text)
    found: dict[str, Layout] = {}
    for family, row in document["family"].items():
        layout_has_l0 = bool(row.get("l0", True))
        for layout_id, image in row["layouts"].items():
            members = tuple(row["members"]) if row["same_address_inheritance"] else (image,)
            found[layout_id] = Layout(
                layout_id, family, row["kind"], row["mcu"], image, members, has_l0=layout_has_l0
            )
    return dict(sorted(found.items()))


def layout(
    layout_id: str,
    root: Path | str = ROOT,
    overlay: Mapping[Path, str | None] | None = None,
) -> Layout:
    known = layouts(root, overlay)
    if layout_id not in known:
        raise KbError(f"unknown layout {layout_id!r}; layouts: {', '.join(known)}", code=5)
    return known[layout_id]


def config(
    root: Path | str = ROOT,
    overlay: Mapping[Path, str | None] | None = None,
) -> dict[str, Any]:
    """Execution settings plus narrowly scoped knowledge-owner declarations."""
    root_path = Path(root)
    overlay_map = overlay or {}
    text = overlay_map.get(CONFIG)
    if text is None:
        text = (root_path / CONFIG).read_text(encoding="utf-8")
    document = _configuration_document(text)
    if OWNER_CONFIG in overlay_map:
        owner_text = overlay_map[OWNER_CONFIG]
    elif (root_path / OWNER_CONFIG).is_file():
        owner_text = (root_path / OWNER_CONFIG).read_text(encoding="utf-8")
    else:
        owner_text = None
    if owner_text is not None:
        owners = _configuration_document(owner_text)
        if (
            set(owners) != {"schema_version", "names", "reconciliation"}
            or type(owners["schema_version"]) is not int
            or owners["schema_version"] != 1
            or not isinstance(owners["names"], dict)
            or set(owners["names"]) != {"owners_checked", "reserved"}
            or owners["names"]["owners_checked"] is not True
            or not isinstance(owners["names"]["reserved"], list)
            or any(
                not isinstance(owners[key], dict)
                or set(owners[key]) != {"enabled", "review"}
                or owners[key]["enabled"] is not True
                or not isinstance(owners[key]["review"], list)
                for key in ("reconciliation",)
            )
        ):
            raise KbError(
                f"{OWNER_CONFIG}: only name ownership and source-bound reviews are allowed"
            )
        document.setdefault("names", {}).update(owners["names"])
        document["reconciliation"] = owners["reconciliation"]
    return document


@lru_cache(maxsize=64)
def _signatures_from_bytes(data: bytes) -> dict[int, tuple[int, str]]:
    return {
        int(row["addr"], 16): (int(row["size"]), row["exact_sha256"])
        for row in csv.DictReader(io.StringIO(data.decode("utf-8")))
    }


def signatures(layout_id: str, root: Path | str = ROOT) -> dict[int, tuple[int, str]]:
    """{function entry: (size, SHA-256 of its exact bytes)} from the L0 of a layout."""
    path = Path(root) / L0 / layout_id / "function_signatures.csv"
    return _signatures_from_bytes(path.read_bytes())


def ghidra_version(root: Path | str = ROOT) -> str:
    """The Ghidra release that the headless wrapper pins."""
    found = re.findall(
        r"^GHIDRA_VERSION=(\S+)$",
        (Path(root) / GHIDRA_PIN).read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    if len(found) != 1:
        raise KbError(f"{GHIDRA_PIN}: expected one GHIDRA_VERSION pin")
    return str(found[0])


def sha256_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


CACHE_MAGIC = b"KBZ2"


@contextmanager
def cache_output(path: Path, mode: str = "w") -> Generator[Any, None, None]:
    """Atomically replace a cache file, using a temporary file per writer."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode=mode,
        encoding=None if "b" in mode else "utf-8",
        dir=path.parent,
        prefix=f"{path.stem}.",
        suffix=".tmp",
        delete=False,
    ) as temporary:
        staged = Path(temporary.name)
        try:
            yield temporary
        except BaseException:
            temporary.close()
            staged.unlink(missing_ok=True)
            raise
    try:
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def load_cache(path: Path | str, key: object) -> Any:  # noqa: ANN401
    """Read a zlib-compressed pickle cache entry when its key matches."""
    collecting = gc.isenabled()
    gc.disable()
    try:
        try:
            with Path(path).open("rb") as source:
                header = source.read(8)
                if len(header) != 8 or header[:4] != CACHE_MAGIC:
                    return None
                (key_len,) = struct.unpack(">I", header[4:8])
                key_bytes = source.read(key_len)
                if len(key_bytes) != key_len:
                    return None
                if pickle.loads(key_bytes) != key:  # noqa: S301
                    return None
                return pickle.loads(zlib.decompress(source.read()))  # noqa: S301
        except (
            OSError,
            EOFError,
            zlib.error,
            pickle.UnpicklingError,
            ImportError,
            AttributeError,
            KeyError,
            IndexError,
            ValueError,
            TypeError,
            struct.error,
        ):
            pass
    finally:
        if collecting:
            gc.enable()
        else:
            gc.disable()
    return None


def save_cache(path: Path | str, key: object, payload: object, level: int = 1) -> None:
    """Atomically write a zlib-compressed pickle cache entry."""
    collecting = gc.isenabled()
    gc.disable()
    try:
        key_bytes = pickle.dumps(key, protocol=pickle.HIGHEST_PROTOCOL)
        payload_bytes = zlib.compress(
            pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL),
            level=level,
        )
        with cache_output(Path(path), "wb") as target:
            target.write(CACHE_MAGIC)
            target.write(struct.pack(">I", len(key_bytes)))
            target.write(key_bytes)
            target.write(payload_bytes)
    finally:
        if collecting:
            gc.enable()
        else:
            gc.disable()
