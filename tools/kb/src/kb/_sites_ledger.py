"""Ledger site classification, call/fall-through relations, and `sites` check."""

from __future__ import annotations

import bisect
import collections
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import derive, l0_store, repo, sh2, store
from kb.model import SymbolKey

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kb.model import Meaning, Model, Symbol

# Ledger file suffix, subject column, and prose columns of each JK08A ledger.
LEDGERS: dict[str, tuple[str, tuple[str, ...]]] = {
    "funcs": ("addr", ("semantics", "contract", "note")),
    "vars": ("addr", ("semantics", "note")),
    "findings": ("addr", ("semantics", "note")),
    "maps": ("table", ("semantics", "diagnostic_context", "note")),
    "axes": ("addr", ("note",)),
    "diagnostic-bindings": ("firmware_addr", ("note",)),
}
KINDS = ("reference", "body", "pointer", "linked")
# The call instructions of SH-2E: a `bra` that a Ghidra flow override records
# as a call is a jump.
CALLS = ("jsr", "bsr", "bsrf")
# Transfers after whose delay slot execution does not continue in sequence.
NO_FALL_THROUGH = ("branch", "jump", "return")


@dataclass(frozen=True)
class Site:
    ledger: str
    subject: int
    site: int
    kind: str | None


def linked(subject: int, span: int, links: Sequence[tuple[int, int]]) -> set[int]:
    """Functions that L0 links to the addresses [subject, subject + span)."""
    start = bisect.bisect_left(links, (subject, -1))
    functions: set[int] = set()
    for position in range(start, len(links)):
        address, func = links[position]
        if address >= subject + span:
            break
        functions.add(func)
    return functions


def extent(ledger: str, row: Mapping[str, str]) -> int:
    """Bytes of the subject: the table size where the row states dimensions."""
    from kb import sites  # noqa: PLC0415

    size = sites.STORAGE_BYTES.get(row.get("storagetype", ""), 1)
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


def classify(  # noqa: PLR0913, PLR0917
    site: int,
    subject: int,
    span: int,
    named: set[int],
    found: Mapping[int, set[int]],
    owned: Mapping[int, set[int]],
    data: bytes,
    links: Sequence[tuple[int, int]],
) -> str | None:
    at = found.get(site, set())
    if any(subject <= address < subject + span for address in at) or (named & set(at)):
        return "reference"
    functions = owned.get(site, set())
    if functions & (named | {subject}):
        return "body"
    if site + 4 <= len(data):
        pointer = int.from_bytes(data[site : site + 4], "big")
        if pointer in named or subject <= pointer < subject + span:
            return "pointer"
    if functions & linked(subject, span, links):
        return "linked"
    return None


@dataclass(frozen=True)
class _SiteIndex:
    found: Mapping[int, set[int]]
    owned: Mapping[int, set[int]]
    data: bytes
    links: Sequence[tuple[int, int]]


def _evidence_sites_and_named(
    symbol: Symbol,
    layout_id: str,
) -> tuple[set[int], set[int]]:
    ev_sites: set[int] = set()
    named: set[int] = set()
    for item in symbol.evidence:
        kind = item.get("kind")
        if kind in ("l0", "l0-context", "unverified-site") and isinstance(item.get("at"), str):
            ev_sites.add(int(item["at"].split(":")[1], 16))
            if kind == "l0-context" and isinstance(item.get("value"), dict):
                named.update(
                    int(raw_addr, 16)
                    for raw_addr in item["value"].get("named", ())
                    if isinstance(raw_addr, str)
                )
        elif isinstance(item.get("at"), str) and ":" in item["at"]:
            named.add(int(item["at"].split(":")[1], 16))
        to = item.get("to")
        if isinstance(to, SymbolKey) and to.layout == layout_id:
            named.add(to.address)
    return ev_sites, named


def _native_symbol_sites(layout_id: str, root_path: Path, index: _SiteIndex) -> list[Site]:
    from kb import compile as kb_compile  # noqa: PLC0415
    from kb import sites  # noqa: PLC0415

    model = kb_compile.cached(root_path)
    collected: list[Site] = []
    ordered = sorted(model.symbols.items(), key=lambda pair: (pair[0].kind, pair[0].address))
    for key, symbol in ordered:
        if key.layout != layout_id or symbol.meaning is None:
            continue
        span = 1
        if key.kind == "tbl":
            cols = symbol.value("cols")
            rows = symbol.value("rows") or 1
            storage = str(symbol.value("storage") or "")
            elem = sites.STORAGE_BYTES.get("float" if storage == "float32" else storage, 1)
            if isinstance(cols, int) and cols > 0:
                span = cols * (rows if isinstance(rows, int) and rows > 0 else 1) * elem
        ev_sites, named = _evidence_sites_and_named(symbol, layout_id)
        collected.extend(
            Site(
                key.kind,
                key.address,
                site,
                classify(
                    site,
                    key.address,
                    span,
                    named,
                    index.found,
                    index.owned,
                    index.data,
                    index.links,
                ),
            )
            for site in sorted(ev_sites)
        )
    return collected


def ledger_sites(layout_id: str, rom: str, root: Path | str = repo.ROOT) -> list[Site]:
    """Every site token of `rom`, preferring tracked CSVs when present or native KB otherwise."""
    from kb import sites  # noqa: PLC0415

    root_path = Path(root)
    layout = repo.layout(layout_id, root_path)
    data = derive.image_bytes(layout, root_path)
    found = sites.references(layout_id, root_path)
    owned = sites.owners(layout_id, root_path)
    links = sites.linkers(layout_id, root_path)
    collected: list[Site] = []
    any_csv = False
    for ledger, (subject_column, prose) in LEDGERS.items():
        path = root_path / "defs" / "registries" / f"{rom}.{ledger}.csv"
        if not path.exists():
            continue
        any_csv = True
        for row in sites._rows(path):  # noqa: SLF001
            subject = int(row[subject_column], 16)
            named, span = row_footprint(ledger, row)
            listed = {
                int(value, 16)
                for column, text in row.items()
                if column not in prose
                for value in sites.SITE_RE.findall(text or "")
            }
            collected.extend(
                Site(
                    ledger,
                    subject,
                    site,
                    classify(site, subject, span, named, found, owned, data, links),
                )
                for site in sorted(listed)
            )
    if not any_csv:
        return _native_symbol_sites(layout_id, root_path, _SiteIndex(found, owned, data, links))
    return collected


def row_footprint(ledger: str, row: Mapping[str, str]) -> tuple[set[int], int]:
    """The structured addresses and storage span used to reproduce a row."""
    from kb import sites  # noqa: PLC0415

    _, prose = LEDGERS[ledger]
    structured = ";".join(value for column, value in row.items() if value and column not in prose)
    named = {int(value, 16) for value in sites.ADDRESS_RE.findall(structured)}
    named -= {int(value, 16) for value in sites.SITE_RE.findall(structured)}
    return named, extent(ledger, row)


@lru_cache(maxsize=6)
def calls(layout_id: str, root: Path | str = repo.ROOT) -> dict[int, set[int]]:
    """{function entry: the entries it calls and the entries that call it}, by
    the call instructions of the L0 references."""
    found: dict[int, set[int]] = collections.defaultdict(set)
    for ref in l0_store.iter_references(
        layout_id,
        Path(root),
        need_ordinal=False,
        include_pool_reads=False,
        include_flow_refs=True,
    ):
        if ref.ref_type in ("unconditional_call", "computed_call") and ref.mnemonic in CALLS:
            caller, callee = int(ref.func_addr, 16), int(ref.ref_addr, 16)
            found[caller].add(callee)
            found[callee].add(caller)
    return found


@lru_cache(maxsize=6)
def runs_into(layout_id: str, root: Path | str = repo.ROOT) -> dict[int, set[int]]:
    """{function entry: the entries its body continues into in sequence}: an
    instruction of the body that is no unconditional transfer or the delay
    slot of one continues at the next address, which can be the entry of
    another function."""
    from kb import sites  # noqa: PLC0415

    root_path = Path(root)
    data = derive.image_bytes(repo.layout(layout_id, root_path), root_path)
    every = sites.bodies(layout_id, root_path)

    def stops(address: int) -> bool:
        return sh2.decode(derive._word(data, address), address).flow in NO_FALL_THROUGH  # noqa: SLF001

    found: dict[int, set[int]] = {}
    for func, addresses in every.items():
        body = set(addresses)
        found[func] = {
            address + 2
            for address in addresses
            if address + 2 not in body
            and address + 2 in every
            and not stops(address)
            and not (address - 2 in body and stops(address - 2))
        }
    return found


def related(layout_id: str, func: int, root: Path | str = repo.ROOT) -> set[int]:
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


def inputs(root: Path | str = repo.ROOT) -> list[str]:
    """The files that the `sites` check reads: layouts, images, L0, and KB entity files."""
    root_path = Path(root)
    found = {repo.HOMOLOGY.as_posix(), repo.CATALOG.as_posix()}
    found.update(path.as_posix() for _, _, path in store.files(root_path))
    images = repo.images(root_path)
    for layout in repo.layouts(root_path).values():
        if not repo.has_l0(layout):
            continue
        csv_path = root_path / "defs" / "registries" / f"{layout.image}.funcs.csv"
        if csv_path.exists():
            found.add(csv_path.relative_to(root_path).as_posix())
        found.add(images[layout.image].path.relative_to(root_path).as_posix())
        found.update(
            path.relative_to(root_path).as_posix()
            for path in (root_path / repo.L0 / layout.id).glob("*")
            if path.is_file()
        )
    return sorted(found)


def _check_layout_funcs(
    layout: repo.Layout,
    root_path: Path,
    subject_column: str,
    prose: tuple[str, ...],
) -> list[str]:
    from kb import sites  # noqa: PLC0415

    path = root_path / "defs" / "registries" / f"{layout.image}.funcs.csv"
    if not path.exists():
        return []
    shown = path.relative_to(root_path).as_posix()
    found = sites.references(layout.id, root_path)
    owned = sites.owners(layout.id, root_path)
    failures: list[str] = []
    for row in sites._rows(path):  # noqa: SLF001
        subject = int(row[subject_column], 16)
        structured = ";".join(
            value for column, value in row.items() if value and column not in prose
        )
        listed = {int(value, 16) for value in sites.SITE_RE.findall(structured)}
        named = {int(value, 16) for value in sites.ADDRESS_RE.findall(structured)} - listed
        allowed = named | related(layout.id, subject, root_path)
        for site in sorted(listed):
            functions = owned.get(site, set())
            if not functions or (functions & allowed) or subject in found.get(site, set()):
                continue
            holders = ", ".join(f"{func:08x}" for func in sorted(functions))
            failures.append(
                f"{shown}: {subject:08x}: site:{site:08x} lies in the body of {holders}, "
                "which the row neither names nor reaches by a call or in sequence "
                "(cite the site under its own function, name that function, or repair "
                f"the bodies with MergeFuncs.java and tools/ghidra/export-l0.sh {layout.id})"
            )
    return failures


def _check_native_layout_funcs(
    layout: repo.Layout,
    root_path: Path,
    model: Model,
    links_by_meaning: Mapping[str, list[Meaning]],
) -> list[str]:
    from kb import sites  # noqa: PLC0415

    pending: list[tuple[SymbolKey, Symbol, Meaning, set[int], set[int]]] = []
    for key, symbol in sorted(model.symbols.items(), key=lambda pair: pair[0].address):
        if key.layout != layout.id or key.kind != "fn" or symbol.meaning is None:
            continue
        ev_sites, named = _evidence_sites_and_named(symbol, layout.id)
        if ev_sites:
            pending.append((key, symbol, symbol.meaning, ev_sites, named))
    if not pending:
        return []
    found = sites.references(layout.id, root_path)
    owned = sites.owners(layout.id, root_path)
    failures: list[str] = []
    for key, symbol, meaning, ev_sites, named in pending:
        for other in links_by_meaning.get(meaning.key, ()):
            if layout.id in other.symbols:
                named.add(other.symbols[layout.id].address)
        allowed = named | related(layout.id, key.address, root_path)
        src = ";".join(sorted(symbol.sources | meaning.sources)) or meaning.key
        for site in sorted(ev_sites):
            functions = owned.get(site, set())
            if not functions or (functions & allowed) or key.address in found.get(site, set()):
                continue
            holders = ", ".join(f"{func:08x}" for func in sorted(functions))
            failures.append(
                f"{src}: {key.address:08x}: site:{site:08x} lies in the body of {holders}, "
                "which the function neither names nor reaches by a call or in sequence "
                "(cite the site under its own function, name that function, or repair "
                f"the bodies with MergeFuncs.java and tools/ghidra/export-l0.sh {layout.id})"
            )
    return failures


def check(root: Path | str = repo.ROOT) -> list[str]:
    """The `sites` check over tracked function ledgers when present, or native KB `fn` symbols."""
    root_path = Path(root)
    subject_column, prose = LEDGERS["funcs"]
    failures: list[str] = []
    l0_layouts = [layout for layout in repo.layouts(root_path).values() if repo.has_l0(layout)]
    csv_layouts = [
        layout
        for layout in l0_layouts
        if (root_path / "defs" / "registries" / f"{layout.image}.funcs.csv").exists()
    ]
    if csv_layouts:
        for layout in csv_layouts:
            failures.extend(_check_layout_funcs(layout, root_path, subject_column, prose))
        return failures
    from kb import compile as kb_compile  # noqa: PLC0415

    model = kb_compile.cached(root_path)
    links_by_meaning: dict[str, list[Meaning]] = collections.defaultdict(list)
    for link in model.links:
        links_by_meaning[link.owner.key].append(link.to)
        links_by_meaning[link.to.key].append(link.owner)
    for layout in l0_layouts:
        failures.extend(_check_native_layout_funcs(layout, root_path, model, links_by_meaning))
    return failures


def summary(sites_list: Sequence[Site]) -> dict[str, collections.Counter[str | None]]:
    """{ledger or "all": Counter of kinds with None for unreproduced}."""
    counts: dict[str, collections.Counter[str | None]] = collections.defaultdict(
        collections.Counter
    )
    for site in sites_list:
        counts[site.ledger][site.kind] += 1
        counts["all"][site.kind] += 1
    return counts


def share(counter: Mapping[Any, int]) -> float:
    total = sum(counter.values())
    return (total - counter.get(None, 0)) / total if total else 1.0
