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

import bisect
import collections
import collections.abc
import csv
from dataclasses import dataclass
from functools import lru_cache
import gc
from pathlib import Path
import pickle
import re

from kb import derive, l0, repo, sh2

CACHE = repo.STATE / "cache" / "match"
PACKAGE = Path(__file__).resolve().parent
SOURCES = ("sites.py", "derive.py", "sh2.py", "l0.py", "repo.py")

# Ledger file suffix, subject column, and prose columns of each JK08A ledger.
LEDGERS = {
    "funcs": ("addr", ("semantics", "contract", "note")),
    "vars": ("addr", ("semantics", "note")),
    "findings": ("addr", ("semantics", "note")),
    "maps": ("table", ("semantics", "diagnostic_context", "note")),
    "axes": ("addr", ("note",)),
    "diagnostic-bindings": ("firmware_addr", ("note",)),
}
SITE_RE = re.compile(r"\bsite:([0-9a-f]{8})\b")
ADDRESS_RE = re.compile(r"(?<![0-9A-Za-z_])([0-9a-f]{8})(?![0-9A-Za-z_])")
STORAGE_BYTES = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4,
                 "float": 4}
CENSUS_ADDRESSES = ("kernel", "wrapper", "slot", "accessor", "bt_r4", "bt_r5", "bt_r6",
                    "df_r4", "df_r5", "df_r6", "df_r7")
CENSUS_OPERANDS = tuple(f"df_r{register}" for register in range(4, 8))
CENSUS_KINDS = frozenset({"pool", "const", "slice", "phi"})
KINDS = ("reference", "body", "pointer", "linked")
# The call instructions of SH-2E: a `bra` that a Ghidra flow override records
# as a call is a jump.
CALLS = ("jsr", "bsr", "bsrf")
# Transfers after whose delay slot execution does not continue in sequence.
NO_FALL_THROUGH = ("branch", "jump", "return")
# The delayed transfers whose slot runs before a census call.
CALL_TRANSFERS = ("call", "jump", "branch")
# Every delayed transfer: a call, a jump, a branch, a return, and bt/s or bf/s.
DELAYED_TRANSFERS = CALL_TRANSFERS + ("return", "cbranch")
# The values that an instruction derives from registers alone: a copy, a
# register sum or difference, an extension, and a shift. A Ghidra reference
# there names either the value of a source register, which another site may
# name, or a new value, such as an address that a sum computes. An immediate
# addition always produces a new address.
FORWARDED = frozenset({"copy", "add", "sub", "extu", "exts", "shl", "shr", "sar"})


@dataclass(frozen=True)
class Site:
    ledger: str
    subject: int
    site: int
    kind: str | None


def _rows(path):
    with path.open(newline="", encoding="utf-8") as source:
        yield from csv.DictReader(source)


def census_operands(row, data):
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
    for register, column in zip(range(4, 8), CENSUS_OPERANDS):
        value, kind = row.get(column), row.get(f"k{register}")
        if not value:
            continue
        fallback = complete and (kind in {"shared_sp", "shared_copy"}
                    or kind in {"sp", "copy"}
                    and row.get("verdict") != "selector" and not row.get("branch"))
        if kind in CENSUS_KINDS or fallback:
            yield column, int(value, 16)


def delay_slot(data, site, flows):
    """The decoded delay slot of a complete delayed transfer of `flows` at
    `site`, or None."""
    if not (0 <= site and site + 4 <= len(data)):
        return None
    transfer = sh2.decode(derive._word(data, site), site)
    if not (transfer.delayed and transfer.flow in flows):
        return None
    return sh2.decode(derive._word(data, site + 2), site + 2)


def forwards_in_slot(data, site, owned):
    """Whether `site` is the delay slot of a transfer of an L0 body that
    derives a register from registers alone."""
    if site - 2 not in owned:
        return False
    slot = delay_slot(data, site - 2, DELAYED_TRANSFERS)
    return slot is not None and slot.value is not None and slot.value[0] in FORWARDED


_DEFAULT_DEPS = (derive.literal_pairs, repo.layout, repo.images, l0.census)


class _IntSetMap(collections.abc.Mapping):
    """Read-only mapping backed by GC-untracked ints/tuples, yielding sets on lookup."""
    __slots__ = ("_data",)

    def __init__(self, data):
        self._data = data

    def __getitem__(self, key):
        val = self._data.get(key)
        if val is None:
            return set()
        return {val} if type(val) is int else set(val)

    def get(self, key, default=None):
        val = self._data.get(key)
        if val is None:
            return default
        return {val} if type(val) is int else set(val)

    def __contains__(self, key):
        return key in self._data

    def __iter__(self):
        return iter(self._data)

    def __len__(self):
        return len(self._data)

    def items(self):
        for k, v in self._data.items():
            yield k, ({v} if type(v) is int else set(v))

    def values(self):
        for v in self._data.values():
            yield {v} if type(v) is int else set(v)


def _compact_sets(mapping):
    return {k: (next(iter(v)) if len(v) == 1 else tuple(sorted(v)))
            for k, v in mapping.items() if v}


def _bodies_cache_key(layout_id, root):
    from kb import fingerprint

    tokens = repo.L0 / layout_id / "function_tokens.csv"
    hashes = fingerprint.Hashes(root)
    pairs = [(tokens.as_posix(), hashes.of(tokens.as_posix()))]
    pairs.extend((name, fingerprint.blob((PACKAGE / name).read_bytes()))
                 for name in ("sites.py", "derive.py"))
    hashes.save()
    return fingerprint.digest([*pairs, ("sites_bodies", "v1")])


def _sites_cache_key(layout, root):
    from kb import fingerprint

    plan = l0.census(layout.id, root)
    base = repo.L0 / layout.id
    image = repo.images(root)[layout.image]
    paths = (image.path.relative_to(root), Path(plan.interp),
             base / "function_tokens.csv", base / "function_references.csv",
             *(base / l0.Census.file(kernel) for kernel in plan.kernels))
    hashes = fingerprint.Hashes(root)
    pairs = [(path.as_posix(), hashes.of(path.as_posix())) for path in paths]
    pairs.extend((name, fingerprint.blob((PACKAGE / name).read_bytes())) for name in SOURCES)
    hashes.save()
    return fingerprint.digest([*pairs, ("image", image.sha256), ("sites_bundle", "v2")])


def _build_bundle(layout_id, root):
    layout = repo.layout(layout_id, root)
    if not repo.has_l0(layout):
        return {}, {}, []
    base = root / repo.L0 / layout_id
    data = derive.image_bytes(layout, root)
    found_bodies = bodies(layout_id, root)
    owned = owners(layout_id, root)
    refs_all = collections.defaultdict(set)
    refs_eff = collections.defaultdict(set)
    pools_all = {}
    pools_eff = {}
    slots = []

    def add(target, pools, site, row):
        target[site].add(int(row["ref_addr"], 16))
        if row["value_hex"] and row["width"] in ("2", "4"):
            value = int(row["value_hex"], 16)
            if row["width"] == "2":
                value = sh2.sext(value, 16) & sh2.MASK
            target[site].add(value)
            pools[int(row["ref_addr"], 16)] = value

    for row in _rows(base / "function_references.csv"):
        site = int(row["ins_addr"], 16)
        add(refs_all, pools_all, site, row)
        if forwards_in_slot(data, site, owned):
            slots.append((site, row))
        else:
            add(refs_eff, pools_eff, site, row)
    for pair in derive.literal_pairs(layout_id, root):
        refs_all[pair.ins].update((pair.address, pair.literal, pair.pool))
        pools_all[pair.pool] = pair.literal
        refs_eff[pair.ins].add(pair.address)
        pools_eff[pair.pool] = pair.literal
    data_len = len(data)
    for addresses in found_bodies.values():
        for site in addresses:
            word = (data[site] << 8) | data[site + 1]
            if (word >> 12) not in (0x9, 0xD):
                continue
            insn = sh2.decode(word, site)
            if insn.value and insn.value[0] == "pool":
                _, pool, size = insn.value
                if pool + size <= data_len:
                    value = int.from_bytes(data[pool:pool + size], "big")
                    if size == 2:
                        value = sh2.sext(value, 16) & sh2.MASK
                    refs_all[site].add(value)
                    refs_eff[site].add(value)
                    pools_all[pool] = value
                    pools_eff[pool] = value
    link_set = set()
    plan = l0.census(layout_id, root)
    for kernel in plan.kernels:
        for row in _rows(base / l0.Census.file(kernel)):
            site = int(row["callsite"], 16)
            direct_addrs = [int(row[column], 16) for column in CENSUS_ADDRESSES[:4]
                            if row[column]]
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
    produced = [(site, row) for site, row in slots
                if not any(int(row["ref_addr"], 16) in refs_eff.get(other, ())
                           for func in owned[site - 2]
                           for other in found_bodies[func] if other < site)]
    for site, row in produced:
        add(refs_eff, pools_eff, site, row)
    for pool, value in pools_all.items():
        refs_all[pool].add(value)
    for pool, value in pools_eff.items():
        refs_eff[pool].add(value)
    for site, addresses in refs_all.items():
        for func in owned.get(site, ()):
            link_set.update((address, func) for address in addresses)
    return _compact_sets(refs_all), _compact_sets(refs_eff), tuple(sorted(link_set))


@lru_cache(maxsize=None)
def _bundle(layout_id, root=repo.ROOT):
    root = Path(root)
    layout = repo.layout(layout_id, root)
    if not repo.has_l0(layout):
        return {}, {}, []
    disk = (derive.literal_pairs, repo.layout, repo.images, l0.census) == _DEFAULT_DEPS
    if not disk:
        return _build_bundle(layout_id, root)
    key = _sites_cache_key(layout, root)
    path = root / CACHE / f"{layout_id}.sites.pickle"
    from kb import lock
    collecting = gc.isenabled()
    gc.disable()
    try:
        try:
            with path.open("rb") as source:
                if pickle.load(source) == key:
                    return pickle.load(source)
        except (OSError, EOFError, pickle.UnpicklingError, AttributeError, ValueError):
            pass
        with lock.cache_lock(path):
            try:
                with path.open("rb") as source:
                    if pickle.load(source) == key:
                        return pickle.load(source)
            except (OSError, EOFError, pickle.UnpicklingError, AttributeError, ValueError):
                pass
            found = _build_bundle(layout_id, root)
            with repo.cache_output(path, "wb") as target:
                pickle.dump(key, target, protocol=pickle.HIGHEST_PROTOCOL)
                pickle.dump(found, target, protocol=pickle.HIGHEST_PROTOCOL)
            return found
    finally:
        if collecting:
            gc.enable()
        else:
            gc.disable()


@lru_cache(maxsize=None)
def _references(layout_id, root, effective):
    refs_all, refs_eff, _ = _bundle(layout_id, root)
    return _IntSetMap(refs_eff if effective else refs_all)


def references(layout_id, root=repo.ROOT, effective=False):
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


def _clear_references():
    _references.cache_clear()
    _bundle.cache_clear()


references.cache_clear = _clear_references
references.cache_info = _references.cache_info


@lru_cache(maxsize=None)
def _referenced(layout_id, root):
    return frozenset(address for found in references(layout_id, root).values()
                     for address in found)


def referenced(layout_id, root=repo.ROOT):
    """Every address that an L0 reference of the layout names."""
    return _referenced(layout_id, root)


def _clear_referenced():
    _referenced.cache_clear()
    _bundle.cache_clear()


referenced.cache_clear = _clear_referenced
referenced.cache_info = _referenced.cache_info


@lru_cache(maxsize=None)
def _bodies(layout_id, root):
    root = Path(root)
    if not repo.has_l0(repo.layout(layout_id, root)):
        return {}
    disk = (repo.layout is _DEFAULT_DEPS[1]) and (root / repo.L0 / layout_id / "function_tokens.csv").is_file()
    if disk:
        key = _bodies_cache_key(layout_id, root)
        path = root / CACHE / f"{layout_id}.bodies.pickle"
        from kb import lock
        collecting = gc.isenabled()
        gc.disable()
        try:
            try:
                with path.open("rb") as source:
                    if pickle.load(source) == key:
                        return pickle.load(source)
            except (OSError, EOFError, pickle.UnpicklingError, AttributeError, ValueError):
                pass
            with lock.cache_lock(path):
                try:
                    with path.open("rb") as source:
                        if pickle.load(source) == key:
                            return pickle.load(source)
                except (OSError, EOFError, pickle.UnpicklingError, AttributeError, ValueError):
                    pass
                found = {func: tuple(addrs) for func, addrs in derive.bodies(layout_id, root).items()}
                with repo.cache_output(path, "wb") as target:
                    pickle.dump(key, target, protocol=pickle.HIGHEST_PROTOCOL)
                    pickle.dump(found, target, protocol=pickle.HIGHEST_PROTOCOL)
                return found
        finally:
            if collecting:
                gc.enable()
            else:
                gc.disable()
    return {func: tuple(addrs) for func, addrs in derive.bodies(layout_id, root).items()}


def bodies(layout_id, root=repo.ROOT):
    """{function entry: sorted instruction addresses of its body}."""
    return _bodies(layout_id, root)


def _clear_bodies():
    _bodies.cache_clear()
    _bundle.cache_clear()


bodies.cache_clear = _clear_bodies
bodies.cache_info = _bodies.cache_info


@lru_cache(maxsize=None)
def _owners(layout_id, root):
    found = {}
    for func, addresses in bodies(layout_id, root).items():
        for address in addresses:
            existing = found.get(address)
            if existing is None:
                found[address] = func
            elif type(existing) is int:
                if existing != func:
                    found[address] = (existing, func) if existing < func else (func, existing)
            elif func not in existing:
                found[address] = tuple(sorted((*existing, func)))
    return _IntSetMap(found)


def owners(layout_id, root=repo.ROOT):
    """{instruction address: entries of the functions whose body holds it}."""
    return _owners(layout_id, root)


def _clear_owners():
    _owners.cache_clear()
    _bundle.cache_clear()


owners.cache_clear = _clear_owners
owners.cache_info = _owners.cache_info


@lru_cache(maxsize=None)
def _linkers(layout_id, root):
    _, _, found = _bundle(layout_id, root)
    return found


def linkers(layout_id, root=repo.ROOT):
    """Sorted (address, function) pairs: the functions that reach an address,
    by a reference in their body or as the path of a census call."""
    return _linkers(layout_id, root)


def _clear_linkers():
    _linkers.cache_clear()
    _bundle.cache_clear()


linkers.cache_clear = _clear_linkers
linkers.cache_info = _linkers.cache_info


def linked(subject, span, links):
    """Functions that L0 links to the addresses [subject, subject + span)."""
    start = bisect.bisect_left(links, (subject, -1))
    functions = set()
    for position in range(start, len(links)):
        address, func = links[position]
        if address >= subject + span:
            break
        functions.add(func)
    return functions


def extent(ledger, row):
    """Bytes of the subject: the table size where the row states dimensions."""
    size = STORAGE_BYTES.get(row.get("storagetype", ""), 1)
    if ledger == "maps":
        dim = row["dim"]
        if dim.startswith("1D-"):
            return int(dim[3:]) * size
        if "x" in dim:
            width, height = dim.split("x")
            return int(width) * int(height) * size
    if ledger == "findings" and row["width"]:
        return int(row["width"]) * int(row["height"] or 1) * size
    return 1


def classify(site, subject, span, named, found, owned, data, links):
    at = found.get(site, ())
    if any(subject <= address < subject + span for address in at) or named & set(at):
        return "reference"
    functions = owned.get(site, set())
    if functions & (named | {subject}):
        return "body"
    if site + 4 <= len(data):
        pointer = int.from_bytes(data[site:site + 4], "big")
        if pointer in named or subject <= pointer < subject + span:
            return "pointer"
    if functions & linked(subject, span, links):
        return "linked"
    return None


def ledger_sites(layout_id, rom, root=repo.ROOT):
    """Every site token of the ledgers of `rom`, with its reproduction kind."""
    layout = repo.layout(layout_id, root)
    data = derive.image_bytes(layout, root)
    found = references(layout_id, root)
    owned = owners(layout_id, root)
    links = linkers(layout_id, root)
    sites = []
    for ledger, (subject_column, prose) in LEDGERS.items():
        path = root / "defs" / "registries" / f"{rom}.{ledger}.csv"
        if not path.exists():
            continue
        for row in _rows(path):
            subject = int(row[subject_column], 16)
            named, span = row_footprint(ledger, row)
            listed = {int(value, 16) for column, text in row.items()
                      if column not in prose for value in SITE_RE.findall(text or "")}
            for site in sorted(listed):
                sites.append(Site(ledger, subject, site,
                                  classify(site, subject, span, named, found, owned, data, links)))
    return sites


def row_footprint(ledger, row):
    """The structured addresses and storage span used to reproduce a row."""
    _, prose = LEDGERS[ledger]
    structured = ";".join(value for column, value in row.items()
                          if value and column not in prose)
    named = {int(value, 16) for value in ADDRESS_RE.findall(structured)}
    named -= {int(value, 16) for value in SITE_RE.findall(structured)}
    return named, extent(ledger, row)


@lru_cache(maxsize=None)
def calls(layout_id, root=repo.ROOT):
    """{function entry: the entries it calls and the entries that call it}, by
    the call instructions of the L0 references."""
    found = collections.defaultdict(set)
    for row in _rows(root / repo.L0 / layout_id / "function_references.csv"):
        if row["ref_type"] in ("unconditional_call", "computed_call") \
                and row["mnemonic"] in CALLS:
            caller, callee = int(row["func_addr"], 16), int(row["ref_addr"], 16)
            found[caller].add(callee)
            found[callee].add(caller)
    return found


@lru_cache(maxsize=None)
def runs_into(layout_id, root=repo.ROOT):
    """{function entry: the entries its body continues into in sequence}: an
    instruction of the body that is no unconditional transfer or the delay
    slot of one continues at the next address, which can be the entry of
    another function."""
    data = derive.image_bytes(repo.layout(layout_id, root), root)
    every = bodies(layout_id, root)

    def stops(address):
        return sh2.decode(derive._word(data, address), address).flow in NO_FALL_THROUGH

    found = {}
    for func, addresses in every.items():
        body = set(addresses)
        found[func] = {
            address + 2 for address in addresses
            if address + 2 not in body and address + 2 in every and not stops(address)
            and not (address - 2 in body and stops(address - 2))
        }
    return found


def related(layout_id, func, root=repo.ROOT):
    """The functions whose bodies hold the work of `func`: itself, the
    functions it continues into, transitively, and those it calls or that
    call it."""
    into = runs_into(layout_id, root)
    found, pending = {func}, [func]
    while pending:
        for entry in into.get(pending.pop(), ()):
            if entry not in found:
                found.add(entry)
                pending.append(entry)
    return found | calls(layout_id, root).get(func, set())


def inputs(root=repo.ROOT):
    """The files that the `sites` check reads: the layouts, the image catalog,
    and the function ledger, the L0, and the image of each layout."""
    found = {repo.HOMOLOGY.as_posix(), repo.CATALOG.as_posix()}
    images = repo.images(root)
    for layout in repo.layouts(root).values():
        if not repo.has_l0(layout):
            continue
        found.add(f"defs/registries/{layout.image}.funcs.csv")
        found.add(images[layout.image].path.relative_to(root).as_posix())
        found.update(path.relative_to(root).as_posix()
                     for path in (root / repo.L0 / layout.id).glob("*") if path.is_file())
    return sorted(found)


def check(root=repo.ROOT):
    """The `sites` check over the function ledger `defs/registries/<image>.funcs.csv` of
    the L0 image of each layout: every `site:` token that is an instruction of
    an L0 function lies in the body of the row's function, of a function the
    row names, or of a function related to the row's function, or its
    instruction references the row's function."""
    subject_column, prose = LEDGERS["funcs"]
    failures = []
    for layout in repo.layouts(root).values():
        if not repo.has_l0(layout):
            continue
        path = root / "defs" / "registries" / f"{layout.image}.funcs.csv"
        if not path.exists():
            continue
        shown = path.relative_to(root).as_posix()
        found = references(layout.id, root)
        owned = owners(layout.id, root)
        for row in _rows(path):
            subject = int(row[subject_column], 16)
            structured = ";".join(value for column, value in row.items()
                                  if value and column not in prose)
            listed = {int(value, 16) for value in SITE_RE.findall(structured)}
            named = {int(value, 16) for value in ADDRESS_RE.findall(structured)} - listed
            allowed = named | related(layout.id, subject, root)
            for site in sorted(listed):
                functions = owned.get(site, set())
                if not functions or functions & allowed or subject in found.get(site, ()):
                    continue
                holders = ", ".join(f"{func:08x}" for func in sorted(functions))
                failures.append(
                    f"{shown}: {subject:08x}: site:{site:08x} lies in the body of {holders}, "
                    "which the row neither names nor reaches by a call or in sequence "
                    "(cite the site under its own function, name that function, or repair "
                    f"the bodies with MergeFuncs.java and tools/ghidra/export-l0.sh {layout.id})")
    return failures


def summary(sites):
    """{ledger or "all": Counter of kinds with None for unreproduced}."""
    counts = collections.defaultdict(collections.Counter)
    for site in sites:
        counts[site.ledger][site.kind] += 1
        counts["all"][site.kind] += 1
    return counts


def share(counter):
    total = sum(counter.values())
    return (total - counter[None]) / total if total else 1.0
