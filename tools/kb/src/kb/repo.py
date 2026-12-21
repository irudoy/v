"""Repository paths, the image catalog, the layouts, and the kb configuration."""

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

from kb import source_documents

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

    def __init__(self, parser=tomllib.loads, capacity=64 << 20):
        self.parser = parser
        self.capacity = capacity
        self.entries = OrderedDict()
        self.bytes = 0
        self.lock = Lock()

    def loads(self, text):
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


def _configuration_document(text):
    # A supplied parser owns its preparation and must execute on every call.
    if tomllib.loads is not _CONFIG_DOCUMENTS.parser:
        return tomllib.loads(text)
    return _CONFIG_DOCUMENTS.loads(text)


class KbError(Exception):
    """A usage or data error that a command reports with its exit code."""

    def __init__(self, message, code=1):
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
    images: tuple
    has_l0: bool = True


def has_l0(layout):
    """Whether a layout carries a tracked L0 export (defaults True for test mocks)."""
    return True if layout is None else bool(getattr(layout, "has_l0", True))


def _row_stage(row):
    if not row.get("rom"):
        return ""
    return (row.get("stage") or "").strip() or STAGE_ACTIVE


def active_catalog_bytes(data):
    """Canonical catalog bytes excluding parked ROM rows.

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
        if _row_stage(row) == STAGE_PARKED:
            continue
        writer.writerow({key: row.get(key, "") for key in fieldnames})
    return out.getvalue().encode("utf-8")


@lru_cache(maxsize=32)
def _images_from_bytes(root, data, include_parked):
    found = {}
    for row in csv.DictReader(io.StringIO(data.decode("utf-8"))):
        stage = _row_stage(row)
        if not include_parked and stage == STAGE_PARKED:
            continue
        found[row["rom"]] = Image(
            row["rom"], root / "rom-images" / row["path"], row["sha256"], stage
        )
    return found


def images(root=ROOT, *, include_parked=False):
    """Return {ROM key: Image} of the image catalog."""
    root = Path(root)
    data = (root / CATALOG).read_bytes()
    return dict(_images_from_bytes(root, data, include_parked))


def layouts(root=ROOT, overlay=None):
    """Return {layout id: Layout} in canonical order, from the family registry."""
    text = (overlay or {}).get(HOMOLOGY)
    if text is None:
        text = (root / HOMOLOGY).read_text(encoding="utf-8")
    document = tomllib.loads(text)
    found = {}
    for family, row in document["family"].items():
        has_l0 = bool(row.get("l0", True))
        for layout, image in row["layouts"].items():
            members = tuple(row["members"]) if row["same_address_inheritance"] else (image,)
            found[layout] = Layout(
                layout, family, row["kind"], row["mcu"], image, members, has_l0=has_l0
            )
    return dict(sorted(found.items()))


def layout(layout_id, root=ROOT, overlay=None):
    known = layouts(root, overlay)
    if layout_id not in known:
        raise KbError(f"unknown layout {layout_id!r}; layouts: {', '.join(known)}", code=5)
    return known[layout_id]


def config(root=ROOT, overlay=None):
    """Execution settings plus narrowly scoped knowledge-owner declarations."""
    overlay = overlay or {}
    text = overlay.get(CONFIG)
    if text is None:
        text = (root / CONFIG).read_text(encoding="utf-8")
    document = _configuration_document(text)
    if OWNER_CONFIG in overlay:
        owner_text = overlay[OWNER_CONFIG]
    elif (root / OWNER_CONFIG).is_file():
        owner_text = (root / OWNER_CONFIG).read_text(encoding="utf-8")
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
def _signatures_from_bytes(data):
    return {
        int(row["addr"], 16): (int(row["size"]), row["exact_sha256"])
        for row in csv.DictReader(io.StringIO(data.decode("utf-8")))
    }


def signatures(layout_id, root=ROOT):
    """{function entry: (size, SHA-256 of its exact bytes)} from the L0 of a layout."""
    path = Path(root) / L0 / layout_id / "function_signatures.csv"
    return _signatures_from_bytes(path.read_bytes())


def ghidra_version(root=ROOT):
    """The Ghidra release that the headless wrapper pins."""
    found = re.findall(
        r"^GHIDRA_VERSION=(\S+)$", (root / GHIDRA_PIN).read_text(encoding="utf-8"), re.MULTILINE
    )
    if len(found) != 1:
        raise KbError(f"{GHIDRA_PIN}: expected one GHIDRA_VERSION pin")
    return found[0]


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


CACHE_MAGIC = b"KBZ2"


@contextmanager
def cache_output(path, mode="w"):
    """Atomically replace a cache file, using a temporary file per writer."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = tempfile.NamedTemporaryFile(
        mode=mode,
        encoding=None if "b" in mode else "utf-8",
        dir=path.parent,
        prefix=f"{path.stem}.",
        suffix=".tmp",
        delete=False,
    )
    staged = Path(temporary.name)
    try:
        with temporary:
            yield temporary
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def load_cache(path, key):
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
                if pickle.loads(key_bytes) != key:
                    return None
                return pickle.loads(zlib.decompress(source.read()))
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


def save_cache(path, key, payload, level=1):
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
