"""The L0 part of the graph: nodes and relationships of one layout's L0.

The rows of `l0_rows` depend only on the L0 files of the layout, its image, the
address spaces of its MCU, and the modules that build them, whose digest
decides when the loader replaces the L0 part of a layout.
"""

from __future__ import annotations

import csv
import re
import sys
import tomllib
from collections import Counter, defaultdict
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, cast

from kb import bitmasks, derive, fingerprint, l0, l0_store, lock, repo, sites
from kb import compile as kb_compile
from kb.values import properties

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    Spaces = Mapping[str, tuple[int, int]]
    AccessSitesMap = dict[int, dict[int, tuple[tuple[int, str], ...]]]
    SiteEntry = dict[str, object]
    AccessRow = dict[str, object]

CALL_REFERENCES = ("unconditional_call", "computed_call")
POINTER_REFERENCES = ("data", "param")
WIDTH = {"b": 1, "w": 2, "l": 4}
SUFFIX = re.compile(r"\.([bwl])$")
DERIVED_SRC = "literal-pairs"
CENSUS_SRC = "census-copies"
RAM_ACCESS_MODES = frozenset({"read", "write", "read_write", "load", "store", "update"})
FUNCTION_OMIT = frozenset({"exact_sha256", "mnemonic_sha256", "shape_sha256"})
ACCESS_OMIT = frozenset({"sites", "src"})
CACHE = repo.STATE / "cache" / "match"
PACKAGE = Path(__file__).resolve().parent
ACCESS_SITES_SOURCES = (
    "l0graph.py",
    "derive.py",
    "sites.py",
    "_sites_ledger.py",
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


def _read(path: Path) -> Iterator[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as source:
        for row in csv.DictReader(source):
            yield {str(k): str(v) for k, v in row.items() if k is not None}


def space_of(spaces: Spaces, address: int) -> str | None:
    for name in ("rom", "ram", "io"):
        start, end = spaces[name]
        if start <= address < end:
            return name
    return None


def width_of(mnemonic: str) -> int | None:
    match = SUFFIX.search(mnemonic)
    return WIDTH[match.group(1)] if match else None


def graph_functions(rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Compact Function node dicts for Memgraph, omitting signature hashes."""
    return [{k: v for k, v in row.items() if k not in FUNCTION_OMIT} for row in rows]


def graph_accesses(rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Compact ACCESS edge dicts for Memgraph, omitting sites and src."""
    out: list[dict[str, object]] = []
    for row in rows:
        raw_props = row["props"]
        props = (
            {k: v for k, v in raw_props.items() if k not in ACCESS_OMIT}
            if isinstance(raw_props, Mapping)
            else {}
        )
        out.append({"from": row["from"], "to": row["to"], "props": props})
    return out


def _access_sites_key(layout: repo.Layout, spaces: Spaces, root: Path) -> str:
    base = repo.L0 / layout.id
    manifest = tomllib.loads((root / base / l0.MANIFEST).read_text(encoding="utf-8"))
    kernels = manifest.get("census", {}).get("kernels", ())
    image = repo.images(root)[layout.image]
    paths = (
        base / "function_references.csv",
        base / "function_ranges.csv",
        base / l0.MANIFEST,
        image.path.relative_to(root),
        *(base / l0.Census.file(kernel) for kernel in kernels),
    )
    hashes = fingerprint.Hashes(root)
    pairs = [(path.as_posix(), hashes.of(path.as_posix())) for path in paths]
    pairs.extend(
        (name, fingerprint.blob((PACKAGE / name).read_bytes())) for name in ACCESS_SITES_SOURCES
    )
    bounds = ",".join(f"{name}={start:x}:{end:x}" for name, (start, end) in sorted(spaces.items()))
    pairs.extend(
        (
            ("image", image.sha256),
            ("spaces", bounds),
            ("access_sites", "v1"),
        )
    )
    hashes.save()
    return fingerprint.digest(pairs)


def census_copies(
    layout: repo.Layout, spaces: Spaces, root: str | Path = repo.ROOT
) -> defaultdict[tuple[int, int], list[SiteEntry]]:
    """{(function, ROM address): sites} of the census copy operands.

    A census `copy` or `shared_copy` operand names the ROM source of a reviewed
    byte copy into the stack buffer that a census call passes. The function whose body holds
    the call reads that source through the copy; its site is the census call,
    because the export records the operand there and not at the copy-helper
    call. Only operands that `sites.census_operands` trusts qualify.
    """
    root_path = Path(root)
    base = root_path / repo.L0 / layout.id
    manifest = tomllib.loads((base / l0.MANIFEST).read_text(encoding="utf-8"))
    data = derive.image_bytes(layout, root_path)
    owned = sites.owners(layout.id, root_path)
    found: defaultdict[tuple[int, int], list[SiteEntry]] = defaultdict(list)
    for kernel in manifest["census"]["kernels"]:
        for row in _read(base / l0.Census.file(kernel)):
            site = int(row["callsite"], 16)
            for column, address in sites.census_operands(row, data):
                if (
                    row[f"k{column[-1]}"] not in {"copy", "shared_copy"}
                    or space_of(spaces, address) != "rom"
                ):
                    continue
                for func in owned.get(site, ()):
                    found[(func, address)].append(
                        {
                            "site": site,
                            "mode": "copy",
                            "operand": column[-2:],
                            "kernel": int(row["kernel"], 16),
                            "wrapper": int(row["wrapper"], 16),
                        }
                    )
    return found


_DEFAULT_DEPS = (derive.literal_pairs, census_copies, repo.layout, repo.images, repo.config)


def _pack_access_sites(by_loc: Mapping[int, Mapping[int, set[tuple[int, str]]]]) -> AccessSitesMap:
    return {
        loc: {func: tuple(sorted(pairs)) for func, pairs in sorted(funcs.items())}
        for loc, funcs in sorted(by_loc.items())
    }


def _sites_from_accesses(accesses: Sequence[Mapping[str, object]]) -> AccessSitesMap:
    by_loc: defaultdict[int, defaultdict[int, set[tuple[int, str]]]] = defaultdict(
        lambda: defaultdict(set)
    )
    for access in accesses:
        from_key = str(access["from"])
        to_key = str(access["to"])
        func = int(from_key.rsplit(":", 1)[1], 16)
        loc = int(to_key.rsplit(":", 1)[1], 16)
        target = by_loc[loc][func]
        raw_props = access["props"]
        if isinstance(raw_props, Mapping):
            raw_sites = raw_props.get("sites", ())
            if isinstance(raw_sites, list | tuple):
                for site in raw_sites:
                    if isinstance(site, Mapping):
                        site_addr = site["site"]
                        mode = site["mode"]
                        if isinstance(site_addr, int) and isinstance(mode, str):
                            target.add((site_addr, sys.intern(mode)))
    return _pack_access_sites(by_loc)


def _add_ref_access_sites(
    layout: repo.Layout,
    spaces: Spaces,
    root: Path,
    by_loc: defaultdict[int, defaultdict[int, set[tuple[int, str]]]],
) -> None:
    for ref in l0_store.iter_references(
        layout.id,
        root,
        need_ordinal=False,
        include_pool_reads=True,
        include_flow_refs=True,
    ):
        kind = ref.ref_type
        if kind in CALL_REFERENCES:
            continue
        func, site = int(ref.func_addr, 16), int(ref.ins_addr, 16)
        target = int(ref.ref_addr, 16)
        space = space_of(spaces, target)
        if space in ("ram", "io") or (space == "rom" and kind in POINTER_REFERENCES):
            by_loc[target][func].add((site, sys.intern(kind)))
        if kind == "read" and ref.width == 4 and ref.value_hex:
            literal = int(ref.value_hex, 16)
            if space_of(spaces, literal) in ("ram", "io"):
                by_loc[literal][func].add((site, sys.intern("literal")))


def _build_access_sites(layout: repo.Layout, spaces: Spaces, root: Path) -> AccessSitesMap:
    by_loc: defaultdict[int, defaultdict[int, set[tuple[int, str]]]] = defaultdict(
        lambda: defaultdict(set)
    )
    _add_ref_access_sites(layout, spaces, root, by_loc)
    for pair in derive.literal_pairs(layout.id, root):
        if space_of(spaces, pair.address) is None:
            continue
        by_loc[pair.address][pair.func].add((pair.ins, sys.intern(pair.mode)))
    for (func, address), entries in census_copies(layout, spaces, root).items():
        target_set = by_loc[address][func]
        for entry in entries:
            site_addr = entry["site"]
            mode = entry["mode"]
            if isinstance(site_addr, int) and isinstance(mode, str):
                target_set.add((site_addr, sys.intern(mode)))
    return _pack_access_sites(by_loc)


@lru_cache(maxsize=16)
def _load_access_sites(layout_id: str, root: Path, key: str) -> AccessSitesMap:
    path = root / CACHE / f"{layout_id}.access-sites.pickle"
    cached = repo.load_cache(path, key)
    if isinstance(cached, dict):
        return cast("AccessSitesMap", cached)
    with lock.cache_lock(path):
        cached = repo.load_cache(path, key)
        if isinstance(cached, dict):
            return cast("AccessSitesMap", cached)
        layout = repo.layout(layout_id, root)
        spaces = kb_compile.spaces(repo.config(root))[layout.mcu]
        payload = _build_access_sites(layout, spaces, root)
        repo.save_cache(path, key, payload)
        return payload


class _AccessSitesLookup:
    """Cached per-layout mapping `{loc_addr: {func_addr: ((site, mode), ...)}}`."""

    def __call__(self, layout_id: str, root: str | Path = repo.ROOT) -> AccessSitesMap:
        resolved = Path(root).resolve()
        layout = repo.layout(layout_id, resolved)
        if not repo.has_l0(layout):
            return {}
        spaces = kb_compile.spaces(repo.config(resolved))[layout.mcu]
        if (
            derive.literal_pairs,
            census_copies,
            repo.layout,
            repo.images,
            repo.config,
        ) != _DEFAULT_DEPS:
            return _build_access_sites(layout, spaces, resolved)
        key = _access_sites_key(layout, spaces, resolved)
        return _load_access_sites(layout.id, resolved, key)

    def cache_clear(self) -> None:
        _load_access_sites.cache_clear()


access_sites = _AccessSitesLookup()


def write_access_sites(
    layout: repo.Layout,
    spaces: Spaces,
    accesses: Sequence[Mapping[str, object]],
    root: str | Path = repo.ROOT,
) -> None:
    """Persist the per-layout access-sites cache from l0_rows accesses."""
    if not repo.has_l0(layout):
        return
    resolved = Path(root).resolve()
    key = _access_sites_key(layout, spaces, resolved)
    path = resolved / CACHE / f"{layout.id}.access-sites.pickle"
    payload = _sites_from_accesses(accesses)
    with lock.cache_lock(path):
        repo.save_cache(path, key, payload)
    _load_access_sites.cache_clear()


def _node_key(layout_id: str, address: int) -> str:
    return f"{layout_id}:{address:08x}"


def _function_rows(layout_id: str, base: Path, funcs_src: str) -> list[dict[str, object]]:
    signatures = {row["addr"]: row for row in _read(base / "function_signatures.csv")}
    functions: list[dict[str, object]] = []
    for row in _read(base / "funcs.csv"):
        address = int(row["addr"], 16)
        signature = signatures.get(row["addr"], {})
        functions.append(
            properties(
                {
                    "key": _node_key(layout_id, address),
                    "layout": layout_id,
                    "address": address,
                    "size": int(row["size"]),
                    "thunk": row["is_thunk"] == "true",
                    "external": row["is_external"] == "true",
                    "instructions": int(signature["instructions"]) if signature else None,
                    "exact_sha256": signature.get("exact_sha256"),
                    "mnemonic_sha256": signature.get("mnemonic_sha256"),
                    "shape_sha256": signature.get("shape_sha256"),
                    "producer": "l0",
                    "src": funcs_src,
                }
            )
        )
    return functions


def _scan_direct_refs(
    layout: repo.Layout, spaces: Spaces, root: Path
) -> tuple[defaultdict[tuple[int, int], set[int]], defaultdict[tuple[int, int], list[SiteEntry]]]:
    call_sites: defaultdict[tuple[int, int], set[int]] = defaultdict(set)
    direct: defaultdict[tuple[int, int], list[SiteEntry]] = defaultdict(list)
    data = derive.image_bytes(layout, root)
    for ref in l0_store.iter_references(
        layout.id,
        root,
        data=data,
        need_ordinal=False,
        include_pool_reads=True,
        include_flow_refs=True,
    ):
        func, site = int(ref.func_addr, 16), int(ref.ins_addr, 16)
        target, kind = int(ref.ref_addr, 16), ref.ref_type
        if kind in CALL_REFERENCES:
            call_sites[(func, target)].add(site)
            continue
        space = space_of(spaces, target)
        if space in ("ram", "io"):
            direct[(func, target)].append(
                {"site": site, "mode": kind, "width": width_of(ref.mnemonic)}
            )
        elif space == "rom" and kind in POINTER_REFERENCES:
            direct[(func, target)].append({"site": site, "mode": kind})
        if kind == "read" and ref.width == 4 and ref.value_hex:
            literal = int(ref.value_hex, 16)
            if space_of(spaces, literal) in ("ram", "io"):
                direct[(func, literal)].append({"site": site, "mode": "literal", "pool": target})
    return call_sites, direct


def _call_rows(
    layout_id: str,
    base: Path,
    calls_src: str,
    call_sites: Mapping[tuple[int, int], set[int]],
) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []
    for row in _read(base / "calls.csv"):
        caller, callee = int(row["src"], 16), int(row["dst"], 16)
        calls.append(
            {
                "from": _node_key(layout_id, caller),
                "to": _node_key(layout_id, callee),
                "props": properties(
                    {
                        "sites": sorted(call_sites.get((caller, callee), ())),
                        "weight": 1,
                        "producer": "l0",
                        "src": calls_src,
                    }
                ),
            }
        )
    return calls


def _derived_sites(
    layout_id: str, spaces: Spaces, root: Path
) -> tuple[defaultdict[tuple[int, int], list[SiteEntry]], Counter[str]]:
    derived: defaultdict[tuple[int, int], list[SiteEntry]] = defaultdict(list)
    outside: Counter[str] = Counter()
    for pair in derive.literal_pairs(layout_id, root):
        if space_of(spaces, pair.address) is None:
            outside["derived"] += 1
            continue
        site: SiteEntry = {
            "site": pair.ins,
            "mode": pair.mode,
            "width": pair.size,
            "literal": pair.literal,
            "pool": pair.pool,
            "base": pair.base,
        }
        if pair.indexed:
            site["indexed"] = True
        derived[(pair.func, pair.address)].append(site)
    return derived, outside


def _collect_ram_bitmasks(
    layout_id: str,
    spaces: Spaces,
    sources: Sequence[Mapping[tuple[int, int], list[SiteEntry]]],
    root: Path,
) -> dict[tuple[int, int], tuple[int, int]]:
    byte_ram_sites: defaultdict[tuple[int, int], list[tuple[int, str]]] = defaultdict(list)
    for found in sources:
        for (func, address), site_list in found.items():
            if space_of(spaces, address) != "ram":
                continue
            rw_sites = [
                (site["site"], site["mode"])
                for site in site_list
                if isinstance(site["site"], int)
                and isinstance(site["mode"], str)
                and site["mode"] in RAM_ACCESS_MODES
                and site.get("width") in (None, 1)
            ]
            if rw_sites:
                byte_ram_sites[(func, address)].extend(rw_sites)
    return (
        bitmasks.extract_layout_bitmasks(layout_id, byte_ram_sites, root) if byte_ram_sites else {}
    )


def _site_sort_key(site: Mapping[str, object]) -> tuple[int, str]:
    raw_site = site["site"]
    raw_mode = site["mode"]
    return (raw_site if isinstance(raw_site, int) else 0, str(raw_mode))


def l0_rows(layout: repo.Layout, spaces: Spaces, root: Path = repo.ROOT) -> dict[str, object]:
    """Nodes and relationships of one layout's L0 and its literal pairs.

    - `Function` from funcs.csv with the hashes of function_signatures.csv.
    - `CALL` from calls.csv, with the call sites of function_references.csv.
    - `ACCESS` with producer `l0` from function_references.csv: every reference
      to RAM or a register with its reference type as mode, every data or
      parameter reference to ROM, and every pool literal that names RAM or a
      register, with mode `literal` and the pool address.
    - `ACCESS` with producer `derived` from the literal pairs of kb.derive.
    - `ACCESS` with producer `census` and mode `copy` from the census copy
      operands of `census_copies`.
    - `Location` at every accessed address inside the spaces of the MCU.
    """
    base = root / repo.L0 / layout.id
    src = {
        name: (repo.L0 / layout.id / name).as_posix()
        for name in ("funcs.csv", "calls.csv", "function_references.csv")
    }
    functions = _function_rows(layout.id, base, src["funcs.csv"])
    call_sites, direct = _scan_direct_refs(layout, spaces, root)
    calls = _call_rows(layout.id, base, src["calls.csv"], call_sites)
    derived, outside = _derived_sites(layout.id, spaces, root)
    ram_masks = _collect_ram_bitmasks(layout.id, spaces, (direct, derived), root)

    locations: dict[int, dict[str, object]] = {}
    accesses: list[AccessRow] = []
    for producer, found, origin in (
        ("l0", direct, src["function_references.csv"]),
        ("derived", derived, DERIVED_SRC),
        ("census", census_copies(layout, spaces, root), CENSUS_SRC),
    ):
        for (func, address), site_entries in sorted(found.items()):
            if address not in locations or (
                producer == "l0" and locations[address]["producer"] != "l0"
            ):
                locations[address] = {
                    "key": _node_key(layout.id, address),
                    "layout": layout.id,
                    "address": address,
                    "space": space_of(spaces, address),
                    "producer": producer,
                    "src": origin,
                }
            normalized_sites = sorted(
                (properties(entry) for entry in site_entries), key=_site_sort_key
            )
            modes = sorted({str(entry["mode"]) for entry in normalized_sites})
            acc_props: dict[str, object] = {
                "modes": modes,
                "sites": normalized_sites,
                "producer": producer,
                "src": origin,
            }
            if (func, address) in ram_masks and RAM_ACCESS_MODES.intersection(modes):
                rm, wm = ram_masks[(func, address)]
                acc_props["read_mask"] = rm
                acc_props["write_mask"] = wm
            accesses.append(
                {
                    "from": _node_key(layout.id, func),
                    "to": _node_key(layout.id, address),
                    "props": acc_props,
                }
            )
    return {
        "functions": functions,
        "calls": calls,
        "locations": [locations[address] for address in sorted(locations)],
        "accesses": accesses,
        "outside": dict(outside),
    }
