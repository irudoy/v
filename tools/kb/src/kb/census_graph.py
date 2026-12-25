"""Native census map/axis/interpolator graph builder for `kb.graph`.

Materializes map and axis census geometry directly from the compiled KB model,
L0 accessor censuses (`l0/<layout>/accessors.<kernel>.csv`), and SHA-verified
stock ROM bytes (`romcore.rom`) without intermediate CSV rendering.
"""

from __future__ import annotations

import csv
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from romcore import rom as romkit

from kb import match, repo

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from kb.fingerprint import Fingerprint
    from kb.model import Model, Symbol

ROM_LO = 0x1000
ROM_HI = 0x180000
FAMILIES = frozenset({"explicit", "implicit", "implicit-2d"})
IMPLICIT = frozenset({"implicit", "implicit-2d"})
CENSUS_CODE = (
    "tools/kb/src/kb/census_graph.py",
    "tools/romcore/src/romcore/rom.py",
)


@dataclass(frozen=True)
class LayoutCensusRows:
    """Materialized Memgraph batch rows for one L0-backed layout."""

    interps: list[dict[str, object]]
    kernels: list[dict[str, object]]
    maps: list[dict[str, object]]
    axes: list[dict[str, object]]
    via: list[dict[str, object]]
    axis_x: list[dict[str, object]]
    axis_y: list[dict[str, object]]
    accesses: list[dict[str, object]]


def _rom_addr(value: str) -> str | None:
    if not value:
        return None
    return value if ROM_LO <= int(value, 16) < ROM_HI else None


def _geometry(entry: Mapping[str, str]) -> dict[str, object]:
    width = int(entry["width"])
    height = int(entry["height"]) if entry["height"] else None
    step: int | None = None
    limit: int | None = None
    storage: str | None = entry["storagetype"] or None
    if entry["family"] in IMPLICIT:
        step = int(entry["step"])
        limit = (width - 1) * step
    if entry["family"] == "implicit" and limit is not None:
        storage = "uint16" if limit >= 256 else "uint8"
    return {
        "dims": 2 if height is not None else 1,
        "width": width,
        "height": height,
        "step": step,
        "limit": limit,
        "storagetype": storage,
    }


def _validate_entry(layout_id: str, entry: Mapping[str, str]) -> None:
    wrapper = entry["wrapper"] or "?"
    family = entry["family"]
    if family not in FAMILIES:
        raise repo.KbError(f"{layout_id}: interp {wrapper} declares family {family!r}", code=6)
    if not (entry["kernel"] and entry["wrapper"] and entry["width"]):
        raise repo.KbError(
            f"{layout_id}: interp {wrapper} lacks a core, address, or point count", code=6
        )
    if family in IMPLICIT:
        _validate_implicit_entry(layout_id, entry, wrapper)
    else:
        _validate_explicit_entry(layout_id, entry, wrapper)


def _validate_implicit_entry(layout_id: str, entry: Mapping[str, str], wrapper: str) -> None:
    if not entry["step"]:
        raise repo.KbError(
            f"{layout_id}: {entry['family']} entry {wrapper} lacks an axis step", code=6
        )
    if entry["axistype_x"] or entry["axistype_y"]:
        raise repo.KbError(
            f"{layout_id}: {entry['family']} entry {wrapper} cannot declare axis element types",
            code=6,
        )
    if entry["family"] == "implicit":
        if entry["height"]:
            raise repo.KbError(f"{layout_id}: implicit entry {wrapper} has one dimension", code=6)
        if entry["storagetype"]:
            raise repo.KbError(
                f"{layout_id}: implicit entry {wrapper} determines element type from its limit",
                code=6,
            )
        return
    if entry["height"] != entry["width"]:
        raise repo.KbError(
            f"{layout_id}: implicit-2d entry {wrapper} must share width and height", code=6
        )
    if not entry["storagetype"]:
        raise repo.KbError(
            f"{layout_id}: implicit-2d entry {wrapper} lacks an element type", code=6
        )


def _validate_explicit_entry(layout_id: str, entry: Mapping[str, str], wrapper: str) -> None:
    if entry["step"]:
        raise repo.KbError(
            f"{layout_id}: explicit entry {wrapper} cannot declare an axis step", code=6
        )
    if not entry["storagetype"]:
        raise repo.KbError(f"{layout_id}: explicit entry {wrapper} lacks an element type", code=6)
    if not entry["axistype_x"]:
        raise repo.KbError(
            f"{layout_id}: explicit entry {wrapper} lacks an r5 axis element type", code=6
        )
    if bool(entry["axistype_y"]) != bool(entry["height"]):
        raise repo.KbError(
            f"{layout_id}: explicit entry {wrapper} has inconsistent r6 axis element declaration",
            code=6,
        )


def _interp_owner_layout(model: Model, layout_id: str) -> str | None:
    census_cfg = model.config.get("l0", {}).get("census", {}).get(layout_id)
    if not isinstance(census_cfg, Mapping):
        return None
    interp_rel = str(census_cfg.get("interp") or "")
    if not interp_rel:
        return None
    stem = interp_rel.rsplit("/", 1)[-1].removesuffix(".interp.csv")
    for candidate in model.layouts.values():
        if stem in candidate.images:
            return candidate.id
    return layout_id


def interp_entries(model: Model, layout_id: str) -> list[dict[str, str]]:
    """Interpolation wrapper entries for `layout_id` directly from the compiled model."""
    owner_layout = _interp_owner_layout(model, layout_id)
    if owner_layout is None:
        return []
    wrappers = sorted(
        (
            symbol
            for key, symbol in model.symbols.items()
            if key.layout == owner_layout
            and key.kind == "fn"
            and symbol.meaning is not None
            and isinstance(symbol.value("interp"), dict)
        ),
        key=lambda symbol: symbol.address,
    )
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for symbol in wrappers:
        table = symbol.value("interp")
        if not isinstance(table, dict):
            continue
        found = match.interp_entry(model, symbol)
        kernel_hex = f"{int(found[1]):08x}" if found is not None else ""
        wrapper_hex = f"{symbol.address:08x}"
        if wrapper_hex in seen:
            raise repo.KbError(f"{layout_id}: duplicate interp wrapper {wrapper_hex}", code=6)
        seen.add(wrapper_hex)
        entry = {
            "family": str(table.get("access") or ""),
            "kernel": kernel_hex,
            "wrapper": wrapper_hex,
            "width": "" if table.get("cols") is None else str(table.get("cols")),
            "height": "" if table.get("rows") is None else str(table.get("rows")),
            "step": "" if table.get("step") is None else str(table.get("step")),
            "storagetype": str(table.get("storage") or ""),
            "axistype_x": str(table.get("x_storage") or ""),
            "axistype_y": str(table.get("y_storage") or ""),
        }
        _validate_entry(layout_id, entry)
        entries.append(entry)
    return entries


def _read_censuses(
    layout_id: str,
    l0_dir: Path,
    entries: Sequence[Mapping[str, str]],
) -> list[dict[str, str]]:
    declared = {(entry["kernel"], entry["wrapper"]): entry for entry in entries}
    known = {entry["wrapper"] for entry in entries}
    rows: list[dict[str, str]] = []
    taken: set[Path] = set()
    seen: set[tuple[str, str]] = set()
    unknown: dict[str, str] = {}
    for kernel in dict.fromkeys(entry["kernel"] for entry in entries):
        path = l0_dir / f"accessors.{int(kernel, 16):x}.csv"
        if not path.is_file():
            raise repo.KbError(
                f"{layout_id}: core {kernel} is declared but census {path.name} is absent", code=6
            )
        taken.add(path.resolve())
        with path.open(newline="", encoding="utf-8") as handle:
            for raw in csv.DictReader(handle):
                row = {str(k): str(v) for k, v in raw.items() if k is not None}
                entry = declared.get((kernel, row["wrapper"]))
                if entry is None:
                    if row["wrapper"] not in known and _rom_addr(row["df_r4"]) is not None:
                        unknown.setdefault(row["wrapper"], kernel)
                    continue
                for col in (
                    "family",
                    "width",
                    "height",
                    "step",
                    "storagetype",
                    "axistype_x",
                    "axistype_y",
                ):
                    row[col] = entry[col]
                rows.append(row)
                seen.add((kernel, row["wrapper"]))
    if unknown:
        detail = ", ".join(f"{w} (core {k})" for w, k in sorted(unknown.items()))
        raise repo.KbError(
            f"{layout_id}: census found tables through undeclared entry {detail}", code=6
        )
    idle = sorted(set(declared) - seen)
    if idle:
        detail = ", ".join(f"{w} (core {k})" for k, w in idle)
        raise repo.KbError(f"{layout_id}: interp entry declared with no sites: {detail}", code=6)
    extra = sorted(
        path.name for path in l0_dir.glob("accessors.*.csv") if path.resolve() not in taken
    )
    if extra:
        raise repo.KbError(
            f"{layout_id}: censuses outside the declared interp entries: {', '.join(extra)}",
            code=6,
        )
    return rows


def _check_dims(
    layout_id: str,
    rows: Sequence[Mapping[str, str]],
    entries: Sequence[Mapping[str, str]],
) -> None:
    declared = {entry["wrapper"]: 2 if entry["height"] else 1 for entry in entries}
    total: dict[str, int] = {}
    with_y: dict[str, int] = {}
    for row in rows:
        if row["family"] != "explicit":
            continue
        wrapper = row["wrapper"]
        total[wrapper] = total.get(wrapper, 0) + 1
        if _rom_addr(row["df_r6"]) is not None:
            with_y[wrapper] = with_y.get(wrapper, 0) + 1
    bad = [
        f"{w}: declared {declared[w]}D, sites {2 if with_y.get(w, 0) * 2 > n else 1}D "
        f"({with_y.get(w, 0)}/{n} with r6)"
        for w, n in sorted(total.items())
        if (2 if with_y.get(w, 0) * 2 > n else 1) != declared[w]
    ]
    if bad:
        raise repo.KbError(f"{layout_id}: entry dimensions differ from sites: {'; '.join(bad)}", 6)


def _record_axis(
    axes: dict[str, dict[str, Any]],
    addr: str | None,
    length: object,
    resolver_kind: str,
    storage: str,
) -> None:
    if addr is None:
        return
    axis = axes.setdefault(
        addr,
        {
            "addr": addr,
            "address": int(addr, 16),
            "confidence": "pattern",
            "len": length,
            "storagetype": storage,
        },
    )
    if axis["storagetype"] != storage:
        raise repo.KbError(
            f"axis {addr} read with conflicting elements: {axis['storagetype']} vs {storage}",
            code=6,
        )
    if axis["len"] != length:
        raise repo.KbError(
            f"axis {addr} read with conflicting lengths: {axis['len']} vs {length}", code=6
        )
    if resolver_kind not in {"sp", "shared_sp"}:
        axis["confidence"] = "candidate"


def _record_map(
    maps: dict[str, dict[str, Any]],
    base: str,
    family: str,
    geom: Mapping[str, object],
    resolver_kind: str,
) -> None:
    item = maps.setdefault(
        base,
        {
            **geom,
            "addr": base,
            "address": int(base, 16),
            "family": family,
            "resolver_kinds": [],
            "manual": False,
        },
    )
    if item["family"] != family:
        raise repo.KbError(
            f"table {base} addressed by families {item['family']} and {family}", code=6
        )
    if (item["width"], item["height"], item["storagetype"], item["step"]) != (
        geom["width"],
        geom["height"],
        geom["storagetype"],
        geom["step"],
    ):
        raise repo.KbError(f"table {base} read with conflicting geometry", code=6)
    kinds = item["resolver_kinds"]
    if resolver_kind not in kinds:
        kinds.append(resolver_kind)


def _build_structure(
    rows: Sequence[Mapping[str, str]],
) -> tuple[
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[str, str],
    list[dict[str, str]],
]:
    maps: dict[str, dict[str, Any]] = {}
    axes: dict[str, dict[str, Any]] = {}
    interps: dict[str, dict[str, Any]] = {}
    kernels: dict[str, str] = {}
    accesses: list[dict[str, str]] = []
    for row in rows:
        kern, wrapper, family = row["kernel"], row["wrapper"], row["family"]
        geom = _geometry(row)
        if kern != wrapper:
            interps.setdefault(
                kern,
                {
                    "addr": kern,
                    "role": "kernel",
                    "family": None,
                    "slot": "",
                    "dims": None,
                    "width": None,
                    "height": None,
                    "step": None,
                    "limit": None,
                    "storagetype": None,
                },
            )
        interps.setdefault(
            wrapper,
            {
                **geom,
                "addr": wrapper,
                "role": "fused" if kern == wrapper else "wrapper",
                "family": family,
                "slot": row["slot"],
            },
        )
        kernels[wrapper] = kern

        explicit = family == "explicit"
        axis_x = _rom_addr(row["df_r5"]) if explicit else None
        axis_y = _rom_addr(row["df_r6"]) if explicit and geom["dims"] == 2 else None
        base = _rom_addr(row["df_r4"])
        if base is None:
            continue
        _record_axis(axes, axis_x, geom["width"], row["k5"], row["axistype_x"])
        _record_axis(axes, axis_y, geom["height"], row["k6"], row["axistype_y"])
        _record_map(maps, base, family, geom, row["k4"])
        accesses.append(
            {
                "accessor": row["accessor"],
                "callsite": row["callsite"],
                "base": base,
                "wrapper": wrapper,
                "kernel": kern,
                "family": family,
                "kind": row["k4"],
                "kind5": row["k5"],
                "kind6": row["k6"],
                "verdict": row["verdict"],
                "r4": row["df_r4"],
                "r5": row["df_r5"],
                "r6": row["df_r6"],
                "axis_x": axis_x or "",
                "axis_y": axis_y or "",
            }
        )
    for item in maps.values():
        item["resolver_kinds"] = sorted(item["resolver_kinds"])
    return maps, axes, interps, kernels, accesses


def _manual_accessor(symbol: Symbol, layout_id: str) -> str:
    meaning = symbol.meaning
    if meaning is None:
        return ""
    readers = [
        link.to.symbols[layout_id].address
        for link in meaning.links
        if link.owner is meaning
        and link.type == "reader"
        and "accessor" in link.roles
        and layout_id in link.to.symbols
    ]
    return f"{readers[0]:08x}" if len(readers) == 1 else ""


def manual_tables(model: Model, layout_id: str) -> list[dict[str, object]]:
    """Non-census table declarations owned on `layout_id` directly from the compiled model."""
    found: list[dict[str, object]] = []
    for key, symbol in sorted(model.symbols.items(), key=lambda pair: pair[0].address):
        if key.layout != layout_id or key.kind != "tbl" or symbol.meaning is None:
            continue
        local_access = symbol.props.get("access")
        if local_access is not None:
            access = local_access
        elif symbol.meaning.home == layout_id:
            access = symbol.meaning.props.get("access")
        else:
            continue
        if not isinstance(access, str) or not access or access in FAMILIES:
            continue
        cols = symbol.value("cols")
        storage = symbol.value("storage")
        if cols is None or not storage:
            continue
        rows = symbol.value("rows")
        storage_name = "float" if storage == "float32" else str(storage)
        if storage_name not in romkit.ELEM:
            continue
        found.append(
            {
                "addr": f"{symbol.address:08x}",
                "address": symbol.address,
                "family": access,
                "dims": 2 if rows not in (None, 0) else 1,
                "width": int(cols),
                "height": int(rows) if rows not in (None, 0) else None,
                "storagetype": storage_name,
                "accessor": _manual_accessor(symbol, layout_id),
            }
        )
    return found


def _merge_manual_tables(
    manual: Sequence[Mapping[str, object]],
    maps: dict[str, dict[str, Any]],
    accesses: list[dict[str, str]],
) -> None:
    for item in manual:
        addr = str(item["addr"])
        if addr in maps:
            continue
        maps[addr] = {
            "addr": addr,
            "address": int(addr, 16),
            "family": str(item["family"]),
            "resolver_kinds": ["manual"],
            "dims": item["dims"],
            "width": item["width"],
            "height": item["height"],
            "storagetype": item["storagetype"],
            "step": None,
            "limit": None,
            "manual": True,
        }
        accessor = str(item["accessor"])
        if accessor:
            accesses.append(
                {
                    "accessor": accessor,
                    "callsite": "",
                    "base": addr,
                    "wrapper": "",
                    "kernel": "",
                    "family": str(item["family"]),
                    "kind": "manual",
                    "kind5": "manual",
                    "kind6": "manual",
                    "verdict": "",
                    "r4": "",
                    "r5": "",
                    "r6": "",
                    "axis_x": "",
                    "axis_y": "",
                }
            )


def target_roms(layout: repo.Layout) -> tuple[str, ...]:
    """ROM images whose census bytes are characterized on `layout`.

    7mfk characterizes every exact-code sibling image because its images carry
    distinct calibration tables and diagnostic bindings; other L0 layouts
    characterize their canonical layout image.
    """
    if layout.id == "7mfk":
        return tuple(sorted(layout.images))
    return (layout.image,)


def census_digest(
    fp: Fingerprint,
    model: Model,
    layout: repo.Layout,
    root: Path,
) -> str | None:
    """Digest of one layout's census inputs, or None if the layout has no census."""
    entries = interp_entries(model, layout.id)
    if not entries:
        return None
    catalog = repo.images(root)
    roms = target_roms(layout)
    image_paths = {catalog[rom].path.relative_to(root).as_posix() for rom in roms if rom in catalog}
    prefix = f"{repo.L0.as_posix()}/{layout.id}/accessors."
    code_paths = set(CENSUS_CODE)
    files_digest = fp.part(
        lambda path: path.startswith(prefix) or path in image_paths or path in code_paths
    )
    model_slice = json.dumps(
        {
            "entries": entries,
            "manual": manual_tables(model, layout.id),
            "roms": list(roms),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    payload = f"{files_digest}\n{model_slice}\n"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _clean_props(raw: Mapping[str, object]) -> dict[str, object]:
    return {k: v for k, v in raw.items() if v is not None}


def _characterize_image(
    rom_name: str,
    layout_id: str,
    maps: Mapping[str, Mapping[str, Any]],
    axes: Mapping[str, Mapping[str, Any]],
    root: Path,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    img = romkit.load(rom_name, root / repo.CATALOG)
    map_rows: list[dict[str, object]] = []
    for addr, item in sorted(maps.items()):
        try:
            cells = img.table(addr, item["width"], item["height"], item["storagetype"])
        except ValueError as error:
            raise repo.KbError(
                f"{rom_name}: map {addr} ({item['width']}x{item['height']} {item['storagetype']}): "
                f"{error}",
                code=6,
            ) from None
        measured = romkit.measure([val for row in cells for val in row])
        map_rows.append(
            _clean_props(
                {
                    "key": f"{rom_name}:{addr}",
                    "rom": rom_name,
                    "layout": layout_id,
                    "addr": addr,
                    "address": item["address"],
                    "dims": int(item["dims"]),
                    "family": item["family"],
                    "width": item["width"],
                    "height": item["height"],
                    "step": item.get("step"),
                    "limit": item.get("limit"),
                    "storagetype": item["storagetype"],
                    "resolver_kinds": list(item["resolver_kinds"]),
                    "manual": bool(item.get("manual", False)),
                    "vmin": measured["vmin"],
                    "vmax": measured["vmax"],
                    "values_hash": measured["values_hash"],
                    "producer": "census",
                    "src": "census",
                }
            )
        )
    axis_rows: list[dict[str, object]] = []
    for addr, item in sorted(axes.items()):
        try:
            values = img.values(addr, item["len"], item["storagetype"])
        except ValueError as error:
            raise repo.KbError(
                f"{rom_name}: axis {addr} ({item['len']} x {item['storagetype']}): {error}",
                code=6,
            ) from None
        axis_rows.append(
            _clean_props(
                {
                    "key": f"{rom_name}:{addr}",
                    "rom": rom_name,
                    "layout": layout_id,
                    "addr": addr,
                    "address": item["address"],
                    "confidence": item["confidence"],
                    "len": item["len"],
                    "storagetype": item["storagetype"],
                    "values": values,
                    "monotonic": romkit.monotone(values),
                    "producer": "census",
                    "src": "census",
                }
            )
        )
    return map_rows, axis_rows


def build_layout_rows(
    model: Model,
    layout: repo.Layout,
    root: Path = repo.ROOT,
) -> LayoutCensusRows | None:
    """Build native `:Kb:Census*` node and edge rows for one L0-backed layout."""
    entries = interp_entries(model, layout.id)
    if not entries:
        return None
    l0_dir = root / repo.L0 / layout.id
    rows = _read_censuses(layout.id, l0_dir, entries)
    _check_dims(layout.id, rows, entries)
    maps, axes, interps, kernels, accesses = _build_structure(rows)
    _merge_manual_tables(manual_tables(model, layout.id), maps, accesses)

    interp_rows = [
        _clean_props(
            {
                **item,
                "key": f"{layout.id}:{addr}",
                "layout": layout.id,
                "producer": "census",
                "src": "census",
            }
        )
        for addr, item in sorted(interps.items())
    ]
    kernel_rows: list[dict[str, object]] = [
        {"from": f"{layout.id}:{w}", "to": f"{layout.id}:{k}", "props": {"producer": "census"}}
        for w, k in sorted(kernels.items())
        if w != k
    ]

    all_maps: list[dict[str, object]] = []
    all_axes: list[dict[str, object]] = []
    via_rows: list[dict[str, object]] = []
    axis_x_rows: list[dict[str, object]] = []
    axis_y_rows: list[dict[str, object]] = []
    access_rows: list[dict[str, object]] = []

    known_funcs = model.functions.get(layout.id, frozenset())
    for rom_name in target_roms(layout):
        rom_maps, rom_axes = _characterize_image(rom_name, layout.id, maps, axes, root)
        all_maps.extend(rom_maps)
        all_axes.extend(rom_axes)

        seen_via: set[tuple[str, str]] = set()
        seen_ax: set[tuple[str, str]] = set()
        seen_ay: set[tuple[str, str]] = set()
        seen_acc: set[tuple[str, str, str]] = set()
        for acc in accesses:
            map_key = f"{rom_name}:{acc['base']}"
            if acc["wrapper"] and (map_key, acc["wrapper"]) not in seen_via:
                seen_via.add((map_key, acc["wrapper"]))
                via_rows.append(
                    {
                        "from": map_key,
                        "to": f"{layout.id}:{acc['wrapper']}",
                        "props": {"producer": "census"},
                    }
                )
            if acc["axis_x"] and (map_key, acc["axis_x"]) not in seen_ax:
                seen_ax.add((map_key, acc["axis_x"]))
                axis_x_rows.append(
                    {
                        "from": map_key,
                        "to": f"{rom_name}:{acc['axis_x']}",
                        "props": {"reg": "r5", "producer": "census"},
                    }
                )
            if acc["axis_y"] and (map_key, acc["axis_y"]) not in seen_ay:
                seen_ay.add((map_key, acc["axis_y"]))
                axis_y_rows.append(
                    {
                        "from": map_key,
                        "to": f"{rom_name}:{acc['axis_y']}",
                        "props": {"reg": "r6", "producer": "census"},
                    }
                )
            accessor_int = int(acc["accessor"], 16)
            acc_sig = (acc["accessor"], acc["callsite"], acc["base"])
            if accessor_int in known_funcs and acc_sig not in seen_acc:
                seen_acc.add(acc_sig)
                access_rows.append(
                    {
                        "from": f"{layout.id}:{acc['accessor']}",
                        "to": map_key,
                        "props": {
                            "callsite": acc["callsite"],
                            "base": acc["base"],
                            "r4": acc["r4"],
                            "r5": acc["r5"],
                            "r6": acc["r6"],
                            "kind": acc["kind"],
                            "kind5": acc["kind5"],
                            "kind6": acc["kind6"],
                            "verdict": acc["verdict"],
                            "producer": "census",
                        },
                    }
                )

    return LayoutCensusRows(
        interps=interp_rows,
        kernels=kernel_rows,
        maps=all_maps,
        axes=all_axes,
        via=via_rows,
        axis_x=axis_x_rows,
        axis_y=axis_y_rows,
        accesses=access_rows,
    )
