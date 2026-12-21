"""Core L0 schemas, CSV normalization, manifest rendering, and census plans."""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from kb import l0_store, repo
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

# Column types: `a` address, `i` decimal integer, `b` boolean, `h` hexadecimal
# bytes, `s` text; `?` allows an empty cell.
CORE: dict[str, tuple[tuple[str, str], ...]] = {
    "funcs.csv": (
        ("addr", "a"),
        ("size", "i"),
        ("is_thunk", "b"),
        ("is_external", "b"),
    ),
    "calls.csv": (("src", "a"), ("dst", "a")),
    "xrefs.csv": (("func_addr", "a"), ("periph_addr", "a"), ("kind", "s")),
    "function_signatures.csv": (
        ("addr", "a"),
        ("size", "i"),
        ("instructions", "i"),
        ("exact_sha256", "h"),
        ("mnemonic_sha256", "h"),
        ("shape_sha256", "h"),
    ),
    "function_ranges.csv": (
        ("func_addr", "a"),
        ("start", "a"),
        ("len", "i"),
    ),
    "function_references.csv": (
        ("func_addr", "a"),
        ("ins_addr", "a"),
        ("ref_addr", "a"),
        ("ref_type", "s"),
    ),
}
ACCESSORS: tuple[tuple[str, str], ...] = (
    ("kernel", "a"),
    ("wrapper", "a"),
    ("slot", "a?"),
    ("accessor", "a?"),
    ("callsite", "a"),
    ("func", "s"),
    ("bt_r4", "a?"),
    ("bt_r5", "a?"),
    ("bt_r6", "a?"),
    ("df_r4", "a?"),
    ("df_r5", "a?"),
    ("df_r6", "a?"),
    ("df_r7", "a?"),
    ("k4", "s"),
    ("k5", "s"),
    ("k6", "s"),
    ("k7", "s"),
    ("verdict", "s"),
    ("branch", "i?"),
)
# Export columns that L0 leaves out: RenameFuncs.java writes project names
# into programs, and names come from L1.
DROPPED = {"funcs.csv": {"name"}}
MANIFEST = "manifest.toml"
# The file of a raw stage that holds the census registry that the batch of
# the export renders.
PROPOSED = "proposed.interp.csv"
# The fragments that MergeFuncs.java joins into their functions, per layout.
MERGES = Path("tools/ghidra/merges")
MERGE_HEADER = ("entry", "fragment", "note")
ENTRY_RE = re.compile(r"[0-9a-f]{8}")
ADDRESS_RE = re.compile(r"[0-9a-fA-F]{1,8}")
HEX_RE = re.compile(r"[0-9a-fA-F]+")
INTEGER_RE = re.compile(r"-?[0-9]+")


@dataclass(frozen=True)
class Census:
    """The accessor census of a layout: one ResolveAccessors run per kernel."""

    interp: str
    kernels: tuple[str, ...]
    fused: tuple[str, ...]
    copy_helpers: tuple[str, ...]
    # The file that holds the rows of the plan in place of the registry
    # `interp`: the registry that a proposed change renders.
    source: Path | None = None

    @staticmethod
    def file(kernel: str) -> str:
        return f"accessors.{int(kernel, 16):x}.csv"


def census(layout_id: str, root: Path = repo.ROOT, source: str | Path | None = None) -> Census:
    """The census plan of a layout from the configuration and its registry,
    or from `source`, the registry of the layout that a proposed change
    renders."""
    settings = repo.config(root).get("l0", {}).get("census", {}).get(layout_id)
    if settings is None:
        raise KbError(f"{repo.CONFIG}: [l0.census.{layout_id}] is missing")
    interp = settings["interp"]
    kernels: set[str] = set()
    fused: set[str] = set()
    source_path = Path(source) if source is not None else None
    with (source_path or root / interp).open(newline="", encoding="utf-8") as rows:
        for row in csv.DictReader(rows):
            kernel = f"{int(row['kernel'], 16):08x}"
            kernels.add(kernel)
            if int(row["wrapper"], 16) == int(row["kernel"], 16):
                fused.add(kernel)
    helpers = tuple(f"{int(value, 16):08x}" for value in settings.get("copy_helpers", ()))
    return Census(interp, tuple(sorted(kernels)), tuple(sorted(fused)), helpers, source_path)


def expected_files(plan: Census) -> list[str]:
    return sorted(set(CORE) | {Census.file(kernel) for kernel in plan.kernels})


def columns_of(name: str) -> tuple[tuple[str, str], ...]:
    return ACCESSORS if name.startswith("accessors.") else CORE[name]


def _cell_typed(base: str, text: str, where: str) -> str:
    if base == "a":
        if not ADDRESS_RE.fullmatch(text):
            raise KbError(f"{where}: {text!r} is not an address")
        return f"{int(text, 16):08x}"
    if base == "i":
        if not INTEGER_RE.fullmatch(text):
            raise KbError(f"{where}: {text!r} is not an integer")
        return str(int(text))
    if base == "b":
        if text not in ("true", "false"):
            raise KbError(f"{where}: {text!r} is not a boolean")
        return text
    if base == "h":
        if not HEX_RE.fullmatch(text):
            raise KbError(f"{where}: {text!r} is not hexadecimal")
        return text.lower()
    return text


def _cell(kind: str, text: str, where: str) -> str:
    optional = kind.endswith("?")
    base = kind.rstrip("?")
    if text == "":
        if optional or base == "s":
            return ""
        raise KbError(f"{where}: empty cell")
    return _cell_typed(base, text, where)


def _key(
    columns: Sequence[tuple[str, str]], row: Sequence[str]
) -> tuple[tuple[int, int | str], ...]:
    key: list[tuple[int, int | str]] = []
    for (_, kind), value in zip(columns, row, strict=True):
        base = kind.rstrip("?")
        if value == "":
            key.append((0, 0 if base in "ai" else ""))
        elif base == "a":
            key.append((1, int(value, 16)))
        elif base == "i":
            key.append((1, int(value)))
        else:
            key.append((1, value))
    return tuple(key)


def render(columns: Sequence[tuple[str, str]], rows: Iterable[tuple[str, ...]]) -> tuple[str, int]:
    """The normal form: one header, minimal quoting, LF, unique sorted rows."""
    unique = sorted(set(rows), key=lambda row: _key(columns, row))
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([name for name, _ in columns])
    writer.writerows(unique)
    return out.getvalue(), len(unique)


def normalize(name: str, text: str, where: str) -> tuple[str, int]:
    """Normalize the rows of one export file; returns (text, rows)."""
    columns = columns_of(name)
    reader = csv.reader(io.StringIO(text, newline=""))
    header = next(reader, None)
    if header is None:
        raise KbError(f"{where}: empty file")
    wanted = [column for column, _ in columns]
    extra = set(header) - set(wanted) - DROPPED.get(name, set())
    missing = set(wanted) - set(header)
    if extra or missing:
        raise KbError(f"{where}: columns differ; missing={sorted(missing)} extra={sorted(extra)}")
    index = [header.index(column) for column in wanted]
    rows: list[tuple[str, ...]] = []
    for number, raw in enumerate(reader, 2):
        if len(raw) != len(header):
            raise KbError(f"{where}:{number}: {len(raw)} cells, header has {len(header)}")
        rows.append(
            tuple(
                _cell(kind, raw[position], f"{where}:{number}:{column}")
                for (column, kind), position in zip(columns, index, strict=True)
            )
        )
    return render(columns, rows)


def _toml_string(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def _toml_array(key: str, values: Iterable[object]) -> str:
    items = list(values)
    inline = f"{key} = [{', '.join(_toml_string(value) for value in items)}]"
    if len(inline) <= 78:
        return inline + "\n"
    body = "".join(f"    {_toml_string(value)},\n" for value in items)
    return f"{key} = [\n{body}]\n"


def render_manifest(manifest: Mapping[str, object]) -> str:
    census_section = manifest["census"]
    scripts_section = manifest["scripts"]
    files_section = manifest["files"]
    if (
        not isinstance(census_section, dict)
        or not isinstance(scripts_section, dict)
        or not isinstance(files_section, dict)
    ):
        raise KbError("malformed manifest sections")
    lines = [
        f"layout = {_toml_string(manifest['layout'])}\n",
        f"image = {_toml_string(manifest['image'])}\n",
        f"image_sha256 = {_toml_string(manifest['image_sha256'])}\n",
        f"program = {_toml_string(manifest['program'])}\n",
        f"ghidra = {_toml_string(manifest['ghidra'])}\n",
        "\n[census]\n",
        f"interp = {_toml_string(census_section['interp'])}\n",
        _toml_array("kernels", census_section["kernels"]),
        _toml_array("fused", census_section["fused"]),
        _toml_array("copy_helpers", census_section["copy_helpers"]),
        "\n[scripts]\n",
    ]
    lines += [
        f"{_toml_string(script)} = {_toml_string(digest)}\n"
        for script, digest in sorted(scripts_section.items())
    ]
    if "preparation" in manifest:
        prep = manifest["preparation"]
        if isinstance(prep, dict) and isinstance(prep.get("inputs"), dict):
            lines += ["\n[preparation]\n", "schema_version = 1\n", "\n[preparation.inputs]\n"]
            lines += [
                f"{_toml_string(path)} = {_toml_string(digest)}\n"
                for path, digest in sorted(prep["inputs"].items())
            ]
    for name, entry in sorted(files_section.items()):
        lines.append(f"\n[files.{_toml_string(name)}]\n")
        lines.append(f"sha256 = {_toml_string(entry['sha256'])}\n")
        lines.append(f"rows = {entry['rows']}\n")
    return "".join(lines)


def scripts(root: Path = repo.ROOT) -> dict[str, str]:
    names = repo.config(root)["l0"]["scripts"]
    return {name: repo.sha256_file(root / repo.GHIDRA_SCRIPTS / name) for name in names}


def _functions(
    base: str | Path, *, image_data: bytes | None = None, root: Path = repo.ROOT
) -> tuple[dict[int, int], dict[int, set[int]]]:
    """{entry: size} and {entry: instruction addresses} of an L0 directory."""
    with (Path(base) / "funcs.csv").open(newline="", encoding="utf-8") as source:
        sizes = {int(row["addr"], 16): int(row["size"]) for row in csv.DictReader(source)}
    bodies = {
        entry: set(addrs)
        for entry, addrs in l0_store.bodies_from_dir(base, image_data=image_data, root=root).items()
    }
    return sizes, bodies
