"""Interpolation signatures owned by `fn` meanings and their symbols
(tools/kb/SPEC.md, sections 7.2 and 7.3).

`tools/kb/projections.toml` registers their generated registries and
correspondences.

- `interp` of `[l0.census.<layout>]` in `tools/kb/config.toml` names the
  registry of each layout. A registry belongs to the layout of the image in
  its file name; another layout that the census gives the same registry takes
  a row only where L0 hashes its wrapper and kernel functions to the same
  exact bytes, and those symbols join with `byte-identical` evidence.
- Each row gives `[interp]` of the meaning of its wrapper's `fn` symbol:
  `family` as `access`, `width` and `height` as `cols` and `rows`, `step`,
  `storagetype` as `storage`, and the axis types as `x_storage` and
  `y_storage`. `kernel` names the L0 function that holds the kernel entry,
  and `offset` gives the distance of the entry from that function's entry
  when the entry lies inside it, as the shift chains of the implicit kernels
  do.
- Each `mapped` row of `defs/registries/JK08A-<ROM>.interp-correspondence.csv` joins
  the wrapper and kernel symbols of the image's layout to the `7mfk` symbols
  of its source entry with `interp-contract` evidence; an `unsupported` row
  gives the source wrapper the status `unresolved` there.

The compiler leaves out this adapter (`adapters.CONVERTED`), so this module
is no compiler input, and `kb.convert` runs `declare` to compile the model
before the conversion. `registries` and `correspondences` render the files
as projections of the model: a registry row for every `fn` symbol of the
registry's layout with `[interp]`, a `mapped` row for every `interp-contract`
item of such a symbol that names a wrapper on `7mfk`, and an `unsupported`
row for every `unresolved` status with the method `interp-contract`.
"""

from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from kb import l0, l0_store, match, repo
from kb.model import SymbolKey

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from kb.model import Builder, Model, Symbol

DEFS = Path("defs/registries")
REGISTRY = re.compile(r"(?:.*/)?([0-9A-Z]+)\.interp\.csv")
CORRESPONDENCE = "JK08A-*.interp-correspondence.csv"
CANONICAL = "7mfk"
FIELDS = (
    "family",
    "kernel",
    "wrapper",
    "width",
    "height",
    "step",
    "storagetype",
    "axistype_x",
    "axistype_y",
)
PAIR_FIELDS = ("source_kernel", "source_wrapper", "target_kernel", "target_wrapper")
STATUSES = ("mapped", "unsupported")


@dataclass(frozen=True)
class _CopyTarget:
    path: str
    own: str
    layout: str


def census(config: Mapping[str, object]) -> dict[str, list[str]]:
    """{registry path: layouts} from `[l0.census.<layout>]` of the configuration."""
    found: dict[str, list[str]] = defaultdict(list)
    l0_cfg = config.get("l0")
    if not isinstance(l0_cfg, dict):
        return {}
    census_cfg = l0_cfg.get("census")
    if not isinstance(census_cfg, dict):
        return {}
    for layout, settings in sorted(census_cfg.items()):
        if isinstance(layout, str) and isinstance(settings, dict):
            interp_path = settings.get("interp")
            if isinstance(interp_path, str):
                found[interp_path].append(layout)
    return dict(found)


def inputs(root: Path) -> list[str]:
    paths = set(census(repo.config(root)))
    paths.update(path.relative_to(root).as_posix() for path in (root / DEFS).glob(CORRESPONDENCE))
    return sorted(paths)


def _rows(
    b: Builder,
    root: Path,
    path: str,
    fields: Sequence[tuple[str, ...]],
) -> list[dict[str, str]]:
    with (root / path).open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        header = tuple(reader.fieldnames or ())
        if header not in fields:
            b.issue(
                "schema",
                path,
                "header",
                f"columns {list(header)}; expected "
                + " or ".join(str(list(item)) for item in fields),
            )
            return []
        return [
            {str(k): "" if v is None else str(v) for k, v in row.items() if k is not None}
            for row in reader
        ]


def _owners(root: Path, layout: str, addresses: set[int]) -> dict[int, list[int]]:
    """{address: function entries} of the L0 functions whose bodies hold an
    instruction at each address."""
    if not addresses:
        return {}
    raw = l0_store.owners_of_addresses_from_dir(Path(root) / repo.L0 / layout, addresses, root=root)
    return {int(addr): [int(h) for h in holders] for addr, holders in raw.items()}


class Entries:
    """The L0 function that holds each kernel entry of a layout, read from L0
    on the first question."""

    def __init__(self, b: Builder, root: Path, layout: str, entries: set[int]) -> None:
        self.b, self.root, self.layout, self.entries = b, root, layout, entries
        self.found: dict[int, tuple[int, int]] | None = None

    def __call__(self, entry: int) -> tuple[int, int] | None:
        """(function entry, offset) of the function that holds the entry, or None."""
        if self.found is None:
            inner = {item for item in self.entries if not self.b.is_function(self.layout, item)}
            owners = _owners(self.root, self.layout, inner)
            self.found = {item: (item, 0) for item in self.entries if item not in inner}
            for item in inner:
                holders = owners.get(item, [])
                if len(holders) == 1:
                    self.found[item] = (holders[0], item - holders[0])
        return self.found.get(entry)


def declare(b: Builder, root: Path) -> None:
    layout_of = {rom: layout.id for layout in b.layouts.values() for rom in layout.images}
    entries: dict[str, Entries] = {}
    for path, layouts in sorted(census(b.config).items()):
        rom = REGISTRY.fullmatch(path)
        own = layout_of.get(rom.group(1)) if rom is not None else None
        if own is None or own not in layouts:
            b.issue(
                "schema",
                path,
                "registry",
                f"the registry of {own or 'no layout'} serves the census of {', '.join(layouts)}",
            )
            continue
        rows = _rows(b, root, path, (FIELDS,))
        kernels = {int(row["kernel"], 16) for row in rows}
        entries[own] = Entries(b, root, own, kernels)
        _declare_registry(b, path, own, rows, entries[own])
        for layout in layouts:
            if layout != own:
                entries[layout] = Entries(b, root, layout, kernels)
                _declare_copies(b, root, _CopyTarget(path, own, layout), rows, entries[own])
    for path in sorted((root / DEFS).glob(CORRESPONDENCE)):
        _declare_pairs(b, root, path.relative_to(root).as_posix(), layout_of, entries)


def _integer(text: str) -> int | None:
    return int(text) if text else None


def _declare_registry(
    b: Builder,
    path: str,
    layout: str,
    rows: Sequence[Mapping[str, str]],
    entries: Entries,
) -> None:
    seen: set[int] = set()
    for number, row in enumerate(rows, start=2):
        where = f"{path}:{number}"
        wrapper, kernel = int(row["wrapper"], 16), int(row["kernel"], 16)
        if wrapper in seen:
            b.issue("schema", where, row["wrapper"], "a second row of the wrapper")
            continue
        seen.add(wrapper)
        if not b.is_function(layout, wrapper):
            b.issue(
                "symbols",
                where,
                row["wrapper"],
                f"the wrapper is no function entry of l0/{layout}/funcs.csv",
            )
            continue
        holder = entries(kernel)
        if holder is None:
            b.issue(
                "symbols",
                where,
                row["kernel"],
                f"no function of l0/{layout} holds an instruction at the kernel entry",
            )
            continue
        function, offset = holder
        interp: dict[str, object] = {
            "access": row["family"],
            "kernel": b.symbol(layout, "fn", function, path),
            "offset": offset or None,
            "cols": _integer(row["width"]),
            "rows": _integer(row["height"]),
            "step": _integer(row["step"]),
            "storage": row["storagetype"] or None,
            "x_storage": row["axistype_x"] or None,
            "y_storage": row["axistype_y"] or None,
        }
        b.keys(
            b.symbol(layout, "fn", wrapper, path),
            {"interp": {name: value for name, value in interp.items() if value is not None}},
            path,
        )


def _declare_copies(
    b: Builder,
    root: Path,
    target: _CopyTarget,
    rows: Sequence[Mapping[str, str]],
    entries: Entries,
) -> None:
    """The symbols of a registry on another layout whose L0 functions carry the
    same exact bytes at the same entries."""
    ours = {entry: digest for entry, (_, digest) in repo.signatures(target.own, root).items()}
    theirs = {entry: digest for entry, (_, digest) in repo.signatures(target.layout, root).items()}
    functions: set[int] = set()
    for row in rows:
        functions.add(int(row["wrapper"], 16))
        holder = entries(int(row["kernel"], 16))
        if holder is not None:
            functions.add(holder[0])
    for function in sorted(functions):
        digest = ours.get(function)
        if digest is None:
            continue
        if theirs.get(function) != digest:
            b.issue(
                "audit",
                target.path,
                f"{target.layout}:{function:08x}",
                f"the function differs from {target.own}:{function:08x}, so the row does not "
                f"carry to {target.layout}",
            )
            continue
        origin = b.symbol(target.own, "fn", function, target.path)
        key = b.symbol(
            target.layout,
            "fn",
            function,
            target.path,
            evidence=[
                {
                    "kind": "byte-identical",
                    "supports": "homology",
                    "at": f"{target.layout}:{function:08x}",
                    "to": origin,
                    "sha256": digest,
                }
            ],
        )
        b.join(origin, key, target.path)


def _declare_pairs(
    b: Builder,
    root: Path,
    path: str,
    layout_of: Mapping[str, str],
    entries: Mapping[str, Entries],
) -> None:
    rom = Path(path).name.split(".")[0].split("-", 1)[1]
    layout = layout_of.get(rom)
    if layout is None or layout not in entries or CANONICAL not in entries:
        b.issue("schema", path, rom, "no census registry of the image or of the canonical layout")
        return
    rows = _rows(
        b,
        root,
        path,
        ((*PAIR_FIELDS, "evidence"), (*PAIR_FIELDS, "status", "evidence")),
    )
    for number, row in enumerate(rows, start=2):
        where = f"{path}:{number}"
        status = row.get("status") or "mapped"
        subject = f"{row['source_kernel']}:{row['source_wrapper']}"
        if status not in STATUSES:
            b.issue("schema", where, subject, f"unknown status {status}")
            continue
        wrapper = b.symbol(CANONICAL, "fn", int(row["source_wrapper"], 16), path)
        if status == "unsupported":
            b.status(
                wrapper,
                layout,
                "unresolved",
                path,
                props={
                    "method": "interp-contract",
                    "target": wrapper.location,
                    "count": 0,
                    "note": row["evidence"],
                },
                evidence=[
                    {
                        "kind": "registry",
                        "supports": "identity",
                        "path": path,
                        "key": subject,
                        "note": row["evidence"],
                    }
                ],
            )
            continue
        source = entries[CANONICAL](int(row["source_kernel"], 16))
        target = entries[layout](int(row["target_kernel"], 16))
        if source is None or target is None:
            b.issue("symbols", where, subject, "no L0 function holds a kernel entry of the row")
            continue
        wrapper_address = int(row["target_wrapper"], 16)
        if not b.is_function(layout, wrapper_address):
            b.issue(
                "symbols",
                where,
                subject,
                f"the target wrapper is no function entry of l0/{layout}/funcs.csv",
            )
            continue
        for origin, target_address, key in (
            (wrapper, wrapper_address, row["source_wrapper"]),
            (b.symbol(CANONICAL, "fn", source[0], path), target[0], row["source_kernel"]),
        ):
            symbol = b.symbol(
                layout,
                "fn",
                target_address,
                path,
                evidence=[
                    {
                        "kind": "interp-contract",
                        "supports": "homology",
                        "to": origin,
                        "path": path,
                        "key": key,
                        "value": row["evidence"],
                        "legacy": f"{status}:{row['evidence']}",
                    }
                ],
            )
            b.join(origin, symbol, where)


def relate(b: Builder, root: Path) -> None:
    pass


# Projections -----------------------------------------------------------------


def registries(root: Path = repo.ROOT) -> dict[str, str]:
    """{path: text} of the registry of every layout that the census names."""
    from kb import compile as kb_compile  # noqa: PLC0415

    return render_registries(kb_compile.cached(root))


def correspondences(root: Path = repo.ROOT) -> dict[str, str]:
    """{path: text} of the correspondence of every layout with rows."""
    from kb import compile as kb_compile  # noqa: PLC0415

    return render_correspondences(kb_compile.cached(root))


def owners(model: Model) -> dict[str, str | None]:
    """{registry path: the layout of the image in its file name}."""
    layout_of = {rom: layout.id for layout in model.layouts.values() for rom in layout.images}
    found: dict[str, str | None] = {}
    for path in sorted(census(model.config)):
        named = REGISTRY.fullmatch(path)
        found[path] = layout_of.get(named.group(1)) if named is not None else None
    return found


def census_gaps(model: Model) -> Iterator[tuple[Symbol, str, str]]:
    """(symbol, layout, kernel) of every kernel entry that a registry row of
    the model plans for the census of a layout whose L0 lacks its census file.
    The census of every layout that reads a registry runs one session per
    kernel of its rows (`kb.l0.census`)."""
    layout_of = {rom: layout.id for layout in model.layouts.values() for rom in layout.images}
    for path, layouts in sorted(census(model.config).items()):
        named = REGISTRY.fullmatch(path)
        # The rows of a registry are the symbols of the layout of its image.
        owner = layout_of.get(named.group(1)) if named is not None else None
        for symbol in _wrappers(model, owner):
            entry = _entry(model, symbol)
            if entry is None:
                continue
            kernel = f"{entry:08x}"
            for layout in layouts:
                if not (model.root / repo.L0 / layout / l0.Census.file(kernel)).is_file():
                    yield symbol, layout, kernel


def _hex(address: int | None) -> str:
    return "" if address is None else f"{address:08x}"


def _entry(model: Model, symbol: Symbol | None) -> int | None:
    found = match.interp_entry(model, symbol) if symbol is not None else None
    return int(found[1]) if found is not None else None


def _text(header: Sequence[str], rows: Sequence[tuple[int, Sequence[object]]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(row for _, row in sorted(rows))
    return out.getvalue()


def _wrappers(model: Model, layout: str | None) -> list[Symbol]:
    """The `fn` symbols of a layout with `[interp]`, by address."""
    return sorted(
        (
            symbol
            for key, symbol in model.symbols.items()
            if key.layout == layout
            and key.kind == "fn"
            and symbol.meaning is not None
            and isinstance(symbol.value("interp"), dict)
        ),
        key=lambda symbol: symbol.address,
    )


def render_registries(model: Model) -> dict[str, str]:
    found: dict[str, str] = {}
    for path, layout in owners(model).items():
        rows: list[tuple[int, tuple[object, ...]]] = []
        for symbol in _wrappers(model, layout):
            table = symbol.value("interp")
            if not isinstance(table, dict):
                continue
            rows.append(
                (
                    symbol.address,
                    (
                        table.get("access", ""),
                        _hex(_entry(model, symbol)),
                        _hex(symbol.address),
                        table.get("cols", ""),
                        table.get("rows", ""),
                        table.get("step", ""),
                        table.get("storage", ""),
                        table.get("x_storage", ""),
                        table.get("y_storage", ""),
                    ),
                )
            )
        found[path] = _text(FIELDS, rows)
    return found


def _mapped_correspondence_rows(model: Model, layout: str) -> list[tuple[int, tuple[object, ...]]]:
    rows: list[tuple[int, tuple[object, ...]]] = []
    for symbol in _wrappers(model, layout):
        for item in symbol.evidence:
            if item.get("kind") != "interp-contract":
                continue
            other = match.context(model, symbol, item).other
            if other is None or other.layout != CANONICAL:
                continue
            rows.append(
                (
                    other.address,
                    (
                        _hex(_entry(model, other)),
                        _hex(other.address),
                        _hex(_entry(model, symbol)),
                        _hex(symbol.address),
                        "mapped",
                        item.get("value", ""),
                    ),
                )
            )
    return rows


def _unsupported_correspondence_rows(
    model: Model,
    layout: str,
) -> list[tuple[int, tuple[object, ...]]]:
    rows: list[tuple[int, tuple[object, ...]]] = []
    for meaning in model.meanings:
        status = meaning.statuses.get(layout)
        if status is None:
            continue
        if status.state == "unresolved" and status.props.get("method") == "interp-contract":
            target = match.location(status.props.get("target"))
            other = model.symbols.get(SymbolKey(target[0], "fn", target[1])) if target else None
        elif status.state == "absent":
            other = meaning.symbols.get(CANONICAL)
            if other is None or not isinstance(other.value("interp"), dict):
                other = None
        else:
            continue
        if other is None:
            continue
        rows.append(
            (
                other.address,
                (
                    _hex(_entry(model, other)),
                    _hex(other.address),
                    "",
                    "",
                    "unsupported",
                    status.props.get("note", ""),
                ),
            )
        )
    return rows


def _correspondence_rows(model: Model, layout: str) -> list[tuple[int, tuple[object, ...]]]:
    return [
        *_mapped_correspondence_rows(model, layout),
        *_unsupported_correspondence_rows(model, layout),
    ]


def render_correspondences(model: Model) -> dict[str, str]:
    registries_of = owners(model)
    source = next((path for path, layout in registries_of.items() if layout == CANONICAL), None)
    if source is None:
        return {}
    found: dict[str, str] = {}
    for path, layout in registries_of.items():
        if layout is None or layout == CANONICAL:
            continue
        rows = _correspondence_rows(model, layout)
        if rows:
            named = REGISTRY.fullmatch(path)
            if named is None:
                continue
            rom = named.group(1)
            found[(DEFS / CORRESPONDENCE.replace("*", rom, 1)).as_posix()] = _text(
                (*PAIR_FIELDS, "status", "evidence"), rows
            )
    return found
