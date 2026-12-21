"""Constants, masking primitives, input observers, and Code cache for `kb.match`."""

from __future__ import annotations

import gc
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from kb import l0, repo, sites, vocab

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping

    from kb.match import Code

DEFAULT_WORDS = 12
DEFAULT_BASE = 1024
# `ldc Rm,VBR` with the register field clear, and the 256 exception vectors
# of four bytes from VBR (SH7059/SH7058S hardware manual, section 7.2.6).
LDC_VBR = 0x402E
VECTOR_TABLE = 0x400
GBR_DISPLACEMENT = frozenset({0xC0, 0xC1, 0xC2, 0xC4, 0xC5, 0xC6})
CONDITIONAL = frozenset({0x89, 0x8B, 0x8D, 0x8F})
MOVA = 0xC7
CALL_REFERENCES = ("unconditional_call", "computed_call")
HASHES = ("exact", "mnemonic", "shape")
STORES = frozenset({"store", "update"})
STORAGE_BYTES = {**sites.STORAGE_BYTES, "float32": 4}
HOMOLOGY_KINDS = frozenset(
    {
        "masked-match",
        "literal-pool",
        "bin-reader",
        "function-match",
        "call-ordinal",
        "interp-contract",
        "did-table",
        "byte-identical",
        "l0",
        "manual",
    }
)
# The repository files that the verifiers have read beyond the inputs of the
# compiler, such as the Python files of `test` items.
READ: set[str] = set()
_READ_OBSERVER: ContextVar[Callable[[Path, str], Any] | None] = ContextVar(
    "plan_read_observer", default=None
)
COUNTED = frozenset({"masked-match", "function-match", "call-ordinal"})
# Interpolation keys that two layouts share under one contract; `kernel` names
# a function of each layout.
CONTRACT_KEYS = ("access", "offset", "cols", "rows", "step", "storage", "x_storage", "y_storage")
CANDIDATE = vocab.LEVEL_RANK["candidate"]
CACHE = repo.STATE / "cache" / "match"
PACKAGE = Path(__file__).resolve().parent
SOURCES = (
    "match.py",
    "_match_bin_reader.py",
    "_match_cache.py",
    "_match_search.py",
    "_match_verifiers.py",
    "_match_verify.py",
    "derive.py",
    "sh2.py",
    "_sh2_disasm.py",
    "sites.py",
    "_sites_ledger.py",
    "l0.py",
    "_l0_core.py",
    "_l0_check.py",
    "l0_store.py",
    "_l0_store_ranges.py",
    "_l0_store_refs.py",
    "repo.py",
)


@contextmanager
def observe_inputs(observer: Callable[[Path, str], Any]) -> Generator[None, None, None]:
    """Report evidence input paths before they are read by a plan."""
    token = _READ_OBSERVER.set(observer)
    try:
        yield
    finally:
        _READ_OBSERVER.reset(token)


def record_input(root: Path, path: str) -> None:
    from kb import match  # noqa: PLC0415

    match.READ.add(path)
    observer = _READ_OBSERVER.get()
    if observer is not None:
        observer(root, path)


def reset_indexes() -> None:
    """Start a write plan with indexes of the current source files."""
    from kb._match_search import _named  # noqa: PLC0415
    from kb._match_verify import _image  # noqa: PLC0415

    for index in (
        _code,
        _image,
        _named,
        sites.references,
        sites.referenced,
        sites.bodies,
        sites.owners,
        sites.linkers,
    ):
        index.cache_clear()


def masked(word: int) -> int:
    """The instruction word with its address-encoding displacement cleared."""
    top, high = word >> 12, word >> 8
    if top in (0x9, 0xD) or high in CONDITIONAL or high == MOVA or high in GBR_DISPLACEMENT:
        return word & 0xFF00
    if top in (0xA, 0xB):
        return word & 0xF000
    return word


def shape(word: int) -> int:
    """Register- and displacement-invariant SH-2E opcode shape of one word."""
    top = word >> 12
    if top in (0x9, 0xD, 0xA, 0xB, 0xE, 0x7, 0x1, 0x5):
        return word & 0xF000
    if top in (0x2, 0x3, 0x6):
        return word & 0xF00F
    if top == 0x0:
        return (
            word & 0xF00F if (word & 0x000F) in (0x4, 0x5, 0x6, 0x7, 0xC, 0xD, 0xE, 0xF) else word
        )
    if top == 0x4:
        return word & 0xF0FF
    if top in (0x8, 0xC):
        return word & 0xFF00
    return word


def words_setting(config: Mapping[str, Any]) -> int:
    return int(config.get("match", {}).get("words", DEFAULT_WORDS))


def _cache_key(layout: repo.Layout, root: Path, gram: int) -> str:
    from kb import fingerprint, match  # noqa: PLC0415

    plan = l0.census(layout.id, root)
    base = repo.L0 / layout.id
    image = repo.images(root)[layout.image]
    names = (
        "function_signatures.csv",
        "function_references.csv",
        "function_ranges.csv",
        *(l0.Census.file(kernel) for kernel in plan.kernels),
    )
    paths = (image.path.relative_to(root), Path(plan.interp), *(base / name for name in names))
    hashes = fingerprint.Hashes(root)
    pairs = [(path.as_posix(), hashes.of(path.as_posix())) for path in paths]
    pairs.extend(
        (name, fingerprint.blob((match.PACKAGE / name).read_bytes())) for name in match.SOURCES
    )
    hashes.save()
    return str(
        fingerprint.digest(
            [*pairs, ("words", str(gram)), ("image", image.sha256), ("code_format", "v2")]
        )
    )


def _attach_runtime(found: Any, layout: repo.Layout, root: Path) -> Code:  # noqa: ANN401
    from kb.match import Code  # noqa: PLC0415

    if isinstance(found, Code):
        if found._bodies is None and found._root is None:  # noqa: SLF001
            found._root = root  # noqa: SLF001
        if found._data is None and found._image_path is None:  # noqa: SLF001
            found._image_path = repo.images(root)[layout.image].path  # noqa: SLF001
    return cast("Code", found)


def code(layout_id: str, root: Path | str = repo.ROOT) -> Code:
    """The `Code` of a layout, from the cache when its key holds."""
    return _code(layout_id, Path(root))


@lru_cache(maxsize=16)
def _code(layout_id: str, root: Path) -> Code:
    from kb import match  # noqa: PLC0415

    layout = repo.layout(layout_id, root)
    if not repo.has_l0(layout):
        raise repo.KbError(f"layout {layout_id!r} has no L0 export", code=5)
    gram = match.words_setting(repo.config(root))
    key = match._cache_key(layout, root, gram)  # noqa: SLF001
    path = root / CACHE / f"{layout_id}.pickle"
    # Pause automatic collection while the index allocates. Restore the
    # caller's mode after successful and failed loads.
    from kb import lock  # noqa: PLC0415

    collecting = gc.isenabled()
    gc.disable()
    try:
        cached = repo.load_cache(path, key)
        if cached is not None:
            return match._attach_runtime(cached, layout, root)  # noqa: SLF001
        with lock.cache_lock(path):
            cached = repo.load_cache(path, key)
            if cached is not None:
                return match._attach_runtime(cached, layout, root)  # noqa: SLF001
            found = match.Code.load(layout_id, root, gram)
            repo.save_cache(path, key, found)
            return match._attach_runtime(found, layout, root)  # noqa: SLF001
    finally:
        if collecting:
            gc.enable()
        else:
            gc.disable()
