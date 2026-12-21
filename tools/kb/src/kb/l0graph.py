"""The L0 part of the graph: nodes and relationships of one layout's L0.

The rows of `l0_rows` depend only on the L0 files of the layout, its image, the
address spaces of its MCU, and the modules that build them, whose digest
decides when the loader replaces the L0 part of a layout.
"""

from collections import Counter, defaultdict
import csv
from functools import lru_cache
from pathlib import Path
import re
import sys
import tomllib

from kb import bitmasks, derive, l0, l0_store, lock, repo, sites
from kb.values import properties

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
    "sh2.py",
    "l0.py",
    "l0_store.py",
    "repo.py",
)


def _read(path):
    with path.open(newline="", encoding="utf-8") as source:
        yield from csv.DictReader(source)


def space_of(spaces, address):
    for name in ("rom", "ram", "io"):
        start, end = spaces[name]
        if start <= address < end:
            return name
    return None


def width_of(mnemonic):
    match = SUFFIX.search(mnemonic)
    return WIDTH[match.group(1)] if match else None


def graph_functions(rows):
    """Compact Function node dicts for Memgraph, omitting signature hashes."""
    return [{k: v for k, v in row.items() if k not in FUNCTION_OMIT} for row in rows]


def graph_accesses(rows):
    """Compact ACCESS edge dicts for Memgraph, omitting sites and src."""
    return [
        {
            "from": row["from"],
            "to": row["to"],
            "props": {k: v for k, v in row["props"].items() if k not in ACCESS_OMIT},
        }
        for row in rows
    ]


def _access_sites_key(layout, spaces, root):
    from kb import fingerprint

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


def census_copies(layout, spaces, root=repo.ROOT):
    """{(function, ROM address): sites} of the census copy operands.

    A census `copy` or `shared_copy` operand names the ROM source of a reviewed
    byte copy into the stack buffer that a census call passes. The function whose body holds
    the call reads that source through the copy; its site is the census call,
    because the export records the operand there and not at the copy-helper
    call. Only operands that `sites.census_operands` trusts qualify.
    """
    base = Path(root) / repo.L0 / layout.id
    manifest = tomllib.loads((base / l0.MANIFEST).read_text(encoding="utf-8"))
    data = derive.image_bytes(layout, root)
    owned = sites.owners(layout.id, root)
    found = defaultdict(list)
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


def _pack_access_sites(by_loc):
    return {
        loc: {func: tuple(sorted(pairs)) for func, pairs in sorted(funcs.items())}
        for loc, funcs in sorted(by_loc.items())
    }


def _sites_from_accesses(accesses):
    by_loc = defaultdict(lambda: defaultdict(set))
    for access in accesses:
        func = int(access["from"].rsplit(":", 1)[1], 16)
        loc = int(access["to"].rsplit(":", 1)[1], 16)
        target = by_loc[loc][func]
        for site in access["props"]["sites"]:
            target.add((site["site"], sys.intern(site["mode"])))
    return _pack_access_sites(by_loc)


def _build_access_sites(layout, spaces, root):
    by_loc = defaultdict(lambda: defaultdict(set))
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
    for pair in derive.literal_pairs(layout.id, root):
        if space_of(spaces, pair.address) is None:
            continue
        by_loc[pair.address][pair.func].add((pair.ins, sys.intern(pair.mode)))
    for (func, address), entries in census_copies(layout, spaces, root).items():
        target = by_loc[address][func]
        for entry in entries:
            target.add((entry["site"], sys.intern(entry["mode"])))
    return _pack_access_sites(by_loc)


@lru_cache(maxsize=16)
def _load_access_sites(layout_id, root, key):
    from kb import compile

    path = root / CACHE / f"{layout_id}.access-sites.pickle"
    cached = repo.load_cache(path, key)
    if cached is not None:
        return cached
    with lock.cache_lock(path):
        cached = repo.load_cache(path, key)
        if cached is not None:
            return cached
        layout = repo.layout(layout_id, root)
        spaces = compile.spaces(repo.config(root))[layout.mcu]
        payload = _build_access_sites(layout, spaces, root)
        repo.save_cache(path, key, payload)
        return payload


def access_sites(layout_id, root=repo.ROOT):
    """Per-layout mapping {loc_addr: {func_addr: ((site, mode), ...)}}."""
    from kb import compile

    root = Path(root).resolve()
    layout = repo.layout(layout_id, root)
    if not repo.has_l0(layout):
        return {}
    spaces = compile.spaces(repo.config(root))[layout.mcu]
    if (
        derive.literal_pairs,
        census_copies,
        repo.layout,
        repo.images,
        repo.config,
    ) != _DEFAULT_DEPS:
        return _build_access_sites(layout, spaces, root)
    key = _access_sites_key(layout, spaces, root)
    return _load_access_sites(layout.id, root, key)


access_sites.cache_clear = _load_access_sites.cache_clear


def write_access_sites(layout, spaces, accesses, root=repo.ROOT):
    """Persist the per-layout access-sites cache from l0_rows accesses."""
    if not repo.has_l0(layout):
        return
    root = Path(root).resolve()
    key = _access_sites_key(layout, spaces, root)
    path = root / CACHE / f"{layout.id}.access-sites.pickle"
    payload = _sites_from_accesses(accesses)
    with lock.cache_lock(path):
        repo.save_cache(path, key, payload)
    _load_access_sites.cache_clear()


def l0_rows(layout, spaces, root=repo.ROOT):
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
    key = lambda address: f"{layout.id}:{address:08x}"
    signatures = {row["addr"]: row for row in _read(base / "function_signatures.csv")}
    functions = []
    for row in _read(base / "funcs.csv"):
        address = int(row["addr"], 16)
        signature = signatures.get(row["addr"], {})
        functions.append(
            properties(
                {
                    "key": key(address),
                    "layout": layout.id,
                    "address": address,
                    "size": int(row["size"]),
                    "thunk": row["is_thunk"] == "true",
                    "external": row["is_external"] == "true",
                    "instructions": int(signature["instructions"]) if signature else None,
                    "exact_sha256": signature.get("exact_sha256"),
                    "mnemonic_sha256": signature.get("mnemonic_sha256"),
                    "shape_sha256": signature.get("shape_sha256"),
                    "producer": "l0",
                    "src": src["funcs.csv"],
                }
            )
        )
    call_sites = defaultdict(set)
    direct = defaultdict(list)
    outside = Counter()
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
    calls = []
    for row in _read(base / "calls.csv"):
        caller, callee = int(row["src"], 16), int(row["dst"], 16)
        calls.append(
            {
                "from": key(caller),
                "to": key(callee),
                "props": properties(
                    {
                        "sites": sorted(call_sites.get((caller, callee), ())),
                        "weight": 1,
                        "producer": "l0",
                        "src": src["calls.csv"],
                    }
                ),
            }
        )
    derived = defaultdict(list)
    for pair in derive.literal_pairs(layout.id, root):
        if space_of(spaces, pair.address) is None:
            outside["derived"] += 1
            continue
        site = {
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
    byte_ram_sites = defaultdict(list)
    for found in (direct, derived):
        for (func, address), site_list in found.items():
            if space_of(spaces, address) != "ram":
                continue
            rw_sites = [
                (site["site"], site["mode"])
                for site in site_list
                if site["mode"] in RAM_ACCESS_MODES and site.get("width") in (None, 1)
            ]
            if rw_sites:
                byte_ram_sites[(func, address)].extend(rw_sites)
    ram_masks = (
        bitmasks.extract_layout_bitmasks(layout.id, byte_ram_sites, root) if byte_ram_sites else {}
    )
    locations = {}
    accesses = []
    for producer, found, origin in (
        ("l0", direct, src["function_references.csv"]),
        ("derived", derived, DERIVED_SRC),
        ("census", census_copies(layout, spaces, root), CENSUS_SRC),
    ):
        for (func, address), sites in sorted(found.items()):
            if (
                address not in locations
                or producer == "l0"
                and locations[address]["producer"] != "l0"
            ):
                locations[address] = {
                    "key": key(address),
                    "layout": layout.id,
                    "address": address,
                    "space": space_of(spaces, address),
                    "producer": producer,
                    "src": origin,
                }
            sites = sorted(
                (properties(site) for site in sites), key=lambda s: (s["site"], s["mode"])
            )
            modes = sorted({site["mode"] for site in sites})
            acc_props = {"modes": modes, "sites": sites, "producer": producer, "src": origin}
            if (func, address) in ram_masks and RAM_ACCESS_MODES.intersection(modes):
                rm, wm = ram_masks[(func, address)]
                acc_props["read_mask"] = rm
                acc_props["write_mask"] = wm
            accesses.append({"from": key(func), "to": key(address), "props": acc_props})
    location_rows = [locations[address] for address in sorted(locations)]
    return {
        "functions": functions,
        "calls": calls,
        "locations": location_rows,
        "accesses": accesses,
        "outside": dict(outside),
    }
