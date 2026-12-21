"""Reproduction of the `site:` evidence of the ledgers from L0.

A `site:<a>` token of a ledger row reproduces from L0 when L0 and its image
connect the site to the row:

- `reference`: an L0 reference at the site, that is a Ghidra reference, a
  pool literal, a literal pair, or an argument of a census call, names the
  row's subject, an address within the subject's table, or an address the row
  names;
- `body`: the site is an instruction of a function whose entry is the subject
  or an address the row names;
- `pointer`: the image holds, at the site, a 32-bit address that is the
  subject or an address the row names;
- `linked`: the site is an instruction of a function that L0 links to the
  subject: its body references the subject or an address within its table,
  or a census call with such an argument runs through it as the calling
  function, the wrapper, or the kernel.

The addresses a row names are the eight-digit hexadecimal addresses of its
structured columns and evidence tokens; the prose columns do not name them.

`check` is the `sites` check of `kb check`: a `site:` token of a row of a
function ledger that is an instruction of an L0 function lies in the body of
a function related to the row, or references the row's function.
"""

from __future__ import annotations

import collections
import collections.abc
import csv
import re
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Generic, ParamSpec, TypeAlias, TypeVar, cast, overload

from kb import derive, l0, l0_store, repo, sh2
from kb._sites_ledger import (  # noqa: F401
    CALLS,
    KINDS,
    LEDGERS,
    NO_FALL_THROUGH,
    Site,
    calls,
    check,
    classify,
    extent,
    inputs,
    ledger_sites,
    linked,
    related,
    row_footprint,
    runs_into,
    share,
    summary,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Container, Iterator, Mapping

CACHE = repo.STATE / "cache" / "match"
PACKAGE = Path(__file__).resolve().parent
SOURCES = (
    "sites.py",
    "_sites_ledger.py",
    "derive.py",
    "sh2.py",
    "_sh2_disasm.py",
    "l0.py",
    "_l0_core.py",
    "_l0_check.py",
    "l0_store.py",
    "_l0_store_ranges.py",
    "_l0_store_refs.py",
    "repo.py",
)

SITE_RE = re.compile(r"\bsite:([0-9a-f]{8})\b")
ADDRESS_RE = re.compile(r"(?<![0-9A-Za-z_])([0-9a-f]{8})(?![0-9A-Za-z_])")
STORAGE_BYTES = {
    "uint8": 1,
    "int8": 1,
    "uint16": 2,
    "int16": 2,
    "uint32": 4,
    "int32": 4,
    "float": 4,
}
CENSUS_ADDRESSES = (
    "kernel",
    "wrapper",
    "slot",
    "accessor",
    "bt_r4",
    "bt_r5",
    "bt_r6",
    "df_r4",
    "df_r5",
    "df_r6",
    "df_r7",
)
CENSUS_OPERANDS = tuple(f"df_r{register}" for register in range(4, 8))
CENSUS_KINDS = frozenset({"pool", "const", "slice", "phi"})
# The delayed transfers whose slot runs before a census call.
CALL_TRANSFERS = ("call", "jump", "branch")
# Every delayed transfer: a call, a jump, a branch, a return, and bt/s or bf/s.
DELAYED_TRANSFERS = (*CALL_TRANSFERS, "return", "cbranch")
# The values that an instruction derives from registers alone: a copy, a
# register sum or difference, an extension, and a shift. A Ghidra reference
# there names either the value of a source register, which another site may
# name, or a new value, such as an address that a sum computes. An immediate
# addition always produces a new address.
FORWARDED = frozenset({"copy", "add", "sub", "extu", "exts", "shl", "shr", "sar"})

_P = ParamSpec("_P")
_R = TypeVar("_R")
_T = TypeVar("_T")


class _BundleCache(Generic[_P, _R]):
    """Callable cache facade exposing `cache_clear` and `cache_info`."""

    def __init__(
        self,
        fn: Callable[_P, _R],
        clear: Callable[[], None],
        info: Callable[[], Any],
    ) -> None:
        self._fn = fn
        self.__doc__ = fn.__doc__
        self.cache_clear = clear
        self.cache_info = info

    def __call__(self, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        return self._fn(*args, **kwargs)


def _rows(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(newline="", encoding="utf-8") as source:
        yield from csv.DictReader(source)


def census_operands(row: Mapping[str, str], data: bytes) -> Iterator[tuple[str, int]]:
    """Trustworthy (column, address) arguments of one normalized census row.

    Backtrack columns never qualify a reference. The sp/copy fallbacks hold
    at a complete delayed transfer without selector branches. shared_sp and
    shared_copy also hold on selector rows: their recovered call input has
    no merged dependencies and its value is shared by every tuple. A path-global
    fallback cannot qualify an individual incoming edge. The export evaluates
    the slot before the callee starts; pool/const/slice/phi describe the
    data-flow result itself.
    """
    complete = delay_slot(data, int(row["callsite"], 16), CALL_TRANSFERS) is not None
    for register, column in zip(range(4, 8), CENSUS_OPERANDS, strict=True):
        value, kind = row.get(column), row.get(f"k{register}")
        if value is None or not value:
            continue
        branch = row.get("branch")
        fallback = complete and (
            kind in {"shared_sp", "shared_copy"}
            or (
                kind in {"sp", "copy"}
                and row.get("verdict") != "selector"
                and (branch is None or not branch)
            )
        )
        if kind in CENSUS_KINDS or fallback:
            yield column, int(value, 16)


def delay_slot(data: bytes, site: int, flows: tuple[str, ...]) -> sh2.Insn | None:
    """The decoded delay slot of a complete delayed transfer of `flows` at
    `site`, or None."""
    if not (site >= 0 and site + 4 <= len(data)):
        return None
    transfer = sh2.decode(derive._word(data, site), site)  # noqa: SLF001
    if not (transfer.delayed and transfer.flow in flows):
        return None
    return sh2.decode(derive._word(data, site + 2), site + 2)  # noqa: SLF001


def forwards_in_slot(data: bytes, site: int, owned: Container[int]) -> bool:
    """Whether `site` is the delay slot of a transfer of an L0 body that
    derives a register from registers alone."""
    if site - 2 not in owned:
        return False
    slot = delay_slot(data, site - 2, DELAYED_TRANSFERS)
    return slot is not None and slot.value is not None and slot.value[0] in FORWARDED


_DEFAULT_DEPS = (derive.literal_pairs, repo.layout, repo.images, l0.census)


class _IntSetMap(collections.abc.Mapping[int, set[int]]):
    """Read-only mapping backed by GC-untracked ints/tuples, yielding sets on lookup."""

    __slots__ = ("_data",)

    def __init__(self, data: dict[int, int | tuple[int, ...]]) -> None:
        self._data = data

    def __getitem__(self, key: int) -> set[int]:
        val = self._data.get(key)
        if val is None:
            return set()
        return {val} if isinstance(val, int) else set(val)

    @overload
    def get(self, key: object, /) -> set[int] | None: ...

    @overload
    def get(self, key: object, default: _T, /) -> set[int] | _T: ...

    def get(self, key: object, default: Any = None, /) -> Any:
        if not isinstance(key, int):
            return default
        val = self._data.get(key)
        if val is None:
            return default
        return {val} if isinstance(val, int) else set(val)

    def __contains__(self, key: object) -> bool:
        return key in self._data

    def __iter__(self) -> Iterator[int]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)


def _compact_sets(mapping: Mapping[int, set[int]]) -> dict[int, int | tuple[int, ...]]:
    return {
        k: (next(iter(v)) if len(v) == 1 else tuple(sorted(v))) for k, v in mapping.items() if v
    }


def _bodies_cache_key(layout_id: str, root: Path) -> str:
    from kb import fingerprint  # noqa: PLC0415

    body = repo.L0 / layout_id / "function_ranges.csv"
    hashes = fingerprint.Hashes(root)
    layout = repo.layout(layout_id, root)
    image = repo.images(root)[layout.image]
    image_rel = image.path.relative_to(root).as_posix()
    pairs = [
        (body.as_posix(), hashes.of(body.as_posix())),
        (image_rel, hashes.of(image_rel)),
        ("image", image.sha256),
    ]
    pairs.extend(
        (name, fingerprint.blob((PACKAGE / name).read_bytes()))
        for name in (
            "sites.py",
            "_sites_ledger.py",
            "derive.py",
            "l0_store.py",
            "_l0_store_ranges.py",
            "_l0_store_refs.py",
            "sh2.py",
            "_sh2_disasm.py",
            "repo.py",
        )
    )
    hashes.save()
    return str(fingerprint.digest([*pairs, ("sites_bodies", "v2")]))


def _sites_cache_key(layout: repo.Layout, root: Path) -> str:
    from kb import fingerprint  # noqa: PLC0415

    plan = l0.census(layout.id, root)
    base = repo.L0 / layout.id
    image = repo.images(root)[layout.image]
    paths = (
        image.path.relative_to(root),
        Path(plan.interp),
        base / "function_ranges.csv",
        base / "function_references.csv",
        *(base / l0.Census.file(kernel) for kernel in plan.kernels),
    )
    hashes = fingerprint.Hashes(root)
    pairs = [(path.as_posix(), hashes.of(path.as_posix())) for path in paths]
    pairs.extend((name, fingerprint.blob((PACKAGE / name).read_bytes())) for name in SOURCES)
    hashes.save()
    return str(fingerprint.digest([*pairs, ("image", image.sha256), ("sites_bundle", "v3")]))


def _add_l0_ref(
    target: dict[int, set[int]],
    pools: dict[int, int],
    site: int,
    ref: Any,  # noqa: ANN401
) -> None:
    ref_addr = int(ref.ref_addr, 16)
    target[site].add(ref_addr)
    if ref.value_hex and ref.width in (2, 4):
        value = int(ref.value_hex, 16)
        if ref.width == 2:
            value = sh2.sext(value, 16) & sh2.MASK
        target[site].add(value)
        pools[ref_addr] = value


def _collect_pool_loads(  # noqa: PLR0913, PLR0917
    data: bytes,
    found_bodies: Mapping[int, tuple[int, ...]],
    refs_all: dict[int, set[int]],
    refs_eff: dict[int, set[int]],
    pools_all: dict[int, int],
    pools_eff: dict[int, int],
) -> None:
    data_len = len(data)
    for addresses in found_bodies.values():
        for site in addresses:
            word = (data[site] << 8) | data[site + 1]
            if (word >> 12) not in (0x9, 0xD):
                continue
            insn = sh2.decode(word, site)
            if insn.value is not None and insn.value[0] == "pool":
                _, pool, size = insn.value
                if pool + size <= data_len:
                    value = int.from_bytes(data[pool : pool + size], "big")
                    if size == 2:
                        value = sh2.sext(value, 16) & sh2.MASK
                    refs_all[site].add(value)
                    refs_eff[site].add(value)
                    pools_all[pool] = value
                    pools_eff[pool] = value


def _collect_census_refs(  # noqa: PLR0913, PLR0917
    layout_id: str,
    root: Path,
    base: Path,
    data: bytes,
    owned: Mapping[int, set[int]],
    refs_all: dict[int, set[int]],
    refs_eff: dict[int, set[int]],
    link_set: set[tuple[int, int]],
) -> None:
    plan = l0.census(layout_id, root)
    for kernel in plan.kernels:
        for row in _rows(base / l0.Census.file(kernel)):
            site = int(row["callsite"], 16)
            direct_addrs = [int(row[column], 16) for column in CENSUS_ADDRESSES[:4] if row[column]]
            operands = list(census_operands(row, data))
            if direct_addrs:
                refs_all[site].update(direct_addrs)
                refs_eff[site].update(direct_addrs)
            if operands:
                op_addrs = [address for _, address in operands]
                refs_all[site].update(op_addrs)
                refs_eff[site].update(op_addrs)
                path = {int(row["kernel"], 16), int(row["wrapper"], 16)}
                path |= owned.get(site, set())
                for address in op_addrs:
                    link_set.update((address, func) for func in path)


_Bundle: TypeAlias = tuple[
    dict[int, int | tuple[int, ...]],
    dict[int, int | tuple[int, ...]],
    tuple[tuple[int, int], ...],
]


def _build_bundle(layout_id: str, root: Path) -> _Bundle:
    layout = repo.layout(layout_id, root)
    if not repo.has_l0(layout):
        return {}, {}, ()
    base = root / repo.L0 / layout_id
    data = derive.image_bytes(layout, root)
    found_bodies = bodies(layout_id, root)
    owned = owners(layout_id, root)
    refs_all: dict[int, set[int]] = collections.defaultdict(set)
    refs_eff: dict[int, set[int]] = collections.defaultdict(set)
    pools_all: dict[int, int] = {}
    pools_eff: dict[int, int] = {}
    slots: list[tuple[int, Any]] = []

    for ref in l0_store.iter_references(
        layout_id,
        root,
        data=data,
        need_ordinal=False,
        include_pool_reads=True,
        include_flow_refs=True,
    ):
        site = int(ref.ins_addr, 16)
        _add_l0_ref(refs_all, pools_all, site, ref)
        if forwards_in_slot(data, site, owned):
            slots.append((site, ref))
        else:
            _add_l0_ref(refs_eff, pools_eff, site, ref)
    for pair in derive.literal_pairs(layout_id, root):
        refs_all[pair.ins].update((pair.address, pair.literal, pair.pool))
        pools_all[pair.pool] = pair.literal
        refs_eff[pair.ins].add(pair.address)
        pools_eff[pair.pool] = pair.literal
    _collect_pool_loads(data, found_bodies, refs_all, refs_eff, pools_all, pools_eff)
    link_set: set[tuple[int, int]] = set()
    _collect_census_refs(layout_id, root, base, data, owned, refs_all, refs_eff, link_set)
    produced = [
        (site, ref)
        for site, ref in slots
        if not any(
            int(ref.ref_addr, 16) in refs_eff.get(other, ())
            for func in owned[site - 2]
            for other in found_bodies[func]
            if other < site
        )
    ]
    for site, ref in produced:
        _add_l0_ref(refs_eff, pools_eff, site, ref)
    for pool, value in pools_all.items():
        refs_all[pool].add(value)
    for pool, value in pools_eff.items():
        refs_eff[pool].add(value)
    for site, addresses in refs_all.items():
        for func in owned.get(site, set()):
            link_set.update((address, func) for address in addresses)
    return _compact_sets(refs_all), _compact_sets(refs_eff), tuple(sorted(link_set))


@lru_cache(maxsize=16)
def _bundle(layout_id: str, root: Path | str = repo.ROOT) -> _Bundle:
    root_path = Path(root)
    layout = repo.layout(layout_id, root_path)
    if not repo.has_l0(layout):
        return {}, {}, ()
    current_deps = (
        getattr(derive, "literal_pairs", None),
        getattr(repo, "layout", None),
        getattr(repo, "images", None),
        getattr(l0, "census", None),
    )
    if current_deps != _DEFAULT_DEPS:
        return _build_bundle(layout_id, root_path)
    key = _sites_cache_key(layout, root_path)
    path = root_path / CACHE / f"{layout_id}.sites.pickle"
    from kb import lock  # noqa: PLC0415

    cached = repo.load_cache(path, key)
    if cached is not None:
        return cast("_Bundle", cached)
    with lock.cache_lock(path):
        cached = repo.load_cache(path, key)
        if cached is not None:
            return cast("_Bundle", cached)
        found = _build_bundle(layout_id, root_path)
        repo.save_cache(path, key, found)
        return found


@lru_cache(maxsize=32)
def _references(layout_id: str, root: Path | str, effective: bool) -> _IntSetMap:  # noqa: FBT001
    refs_all, refs_eff, _ = _bundle(layout_id, root)
    return _IntSetMap(refs_eff if effective else refs_all)


def _references_fn(
    layout_id: str,
    root: Path | str = repo.ROOT,
    effective: bool = False,  # noqa: FBT001, FBT002
) -> _IntSetMap:
    """{instruction or pool address: addresses L0 references there}.

    A literal-pair access references the address it accesses, its literal,
    and the pool slot of the literal. With `effective`, it references only the
    address it accesses; the load before it produces the literal. A Ghidra
    reference on a delay slot that derives a register from registers stays
    only when no site at a lower address of the body names the same address:
    an instruction outside such slots or a census operand of a call. The
    effective view leaves such a reference to that site.
    """
    return _references(layout_id, root, effective)


def _clear_references() -> None:
    _references.cache_clear()
    _bundle.cache_clear()


references = _BundleCache(_references_fn, _clear_references, _references.cache_info)


@lru_cache(maxsize=16)
def _referenced(layout_id: str, root: Path | str) -> frozenset[int]:
    return frozenset(address for found in references(layout_id, root).values() for address in found)


def _referenced_fn(layout_id: str, root: Path | str = repo.ROOT) -> frozenset[int]:
    """Every address that an L0 reference of the layout names."""
    return _referenced(layout_id, root)


def _clear_referenced() -> None:
    _referenced.cache_clear()
    _bundle.cache_clear()


referenced = _BundleCache(_referenced_fn, _clear_referenced, _referenced.cache_info)


@lru_cache(maxsize=16)
def _bodies(layout_id: str, root: Path | str) -> dict[int, tuple[int, ...]]:
    root_path = Path(root)
    if not repo.has_l0(repo.layout(layout_id, root_path)):
        return {}
    base = root_path / repo.L0 / layout_id
    disk = (
        getattr(repo, "layout", None) is _DEFAULT_DEPS[1]
        and getattr(repo, "images", None) is _DEFAULT_DEPS[2]
        and (base / "function_ranges.csv").is_file()
    )
    if disk:
        key = _bodies_cache_key(layout_id, root_path)
        path = root_path / CACHE / f"{layout_id}.bodies.pickle"
        from kb import lock  # noqa: PLC0415

        cached = repo.load_cache(path, key)
        if cached is not None:
            return cast("dict[int, tuple[int, ...]]", cached)
        with lock.cache_lock(path):
            cached = repo.load_cache(path, key)
            if cached is not None:
                return cast("dict[int, tuple[int, ...]]", cached)
            found = {
                func: tuple(addrs) for func, addrs in derive.bodies(layout_id, root_path).items()
            }
            repo.save_cache(path, key, found)
            return found
    return {func: tuple(addrs) for func, addrs in derive.bodies(layout_id, root_path).items()}


def _bodies_fn(layout_id: str, root: Path | str = repo.ROOT) -> dict[int, tuple[int, ...]]:
    """{function entry: sorted instruction addresses of its body}."""
    return _bodies(layout_id, root)


def _clear_bodies() -> None:
    _bodies.cache_clear()
    _bundle.cache_clear()


bodies = _BundleCache(_bodies_fn, _clear_bodies, _bodies.cache_info)


@lru_cache(maxsize=16)
def _owners(layout_id: str, root: Path | str) -> _IntSetMap:
    found: dict[int, int | tuple[int, ...]] = {}
    for func, addresses in bodies(layout_id, root).items():
        for address in addresses:
            existing = found.get(address)
            if existing is None:
                found[address] = func
            elif isinstance(existing, int):
                if existing != func:
                    found[address] = (existing, func) if existing < func else (func, existing)
            elif func not in existing:
                found[address] = tuple(sorted((*existing, func)))
    return _IntSetMap(found)


def _owners_fn(layout_id: str, root: Path | str = repo.ROOT) -> _IntSetMap:
    """{instruction address: entries of the functions whose body holds it}."""
    return _owners(layout_id, root)


def _clear_owners() -> None:
    _owners.cache_clear()
    _bundle.cache_clear()


owners = _BundleCache(_owners_fn, _clear_owners, _owners.cache_info)


@lru_cache(maxsize=16)
def _linkers(layout_id: str, root: Path | str) -> tuple[tuple[int, int], ...]:
    _, _, found = _bundle(layout_id, root)
    return found


def _linkers_fn(layout_id: str, root: Path | str = repo.ROOT) -> tuple[tuple[int, int], ...]:
    """Sorted (address, function) pairs: the functions that reach an address,
    by a reference in their body or as the path of a census call."""
    return _linkers(layout_id, root)


def _clear_linkers() -> None:
    _linkers.cache_clear()
    _bundle.cache_clear()


linkers = _BundleCache(_linkers_fn, _clear_linkers, _linkers.cache_info)
