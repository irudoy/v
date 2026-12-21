"""Native meanings and symbols (tools/kb/SPEC.md, sections 7.2 and 7.3).

`tools/kb/projections.toml` registers their generated native registries.

The table registry also covers SH7058 (8MFK/9MFK) and SH705828N images for
target-native tables that their relocated JK08A definition cannot state, such
as word curves on an explicit axis; the fuel-cut registry covers the VQ37VHR
images only.

- Each table and axis entry of `defs/registries/vq37-native-tables.toml` gives a `tbl`
  or `axis` symbol on the layout of its target image, and its id joins the
  symbols of every target into one meaning with the strength of a native
  table id and names it. The meaning takes `home` from the first target that
  carries the id. Geometry, scale, level, `semantics` as `summary`, and
  `[editor]` are keys of the symbol, which the meaning lifts from its home
  symbol, so a target whose text differs keeps its summary as an override;
  the images of one layout state one `semantics` text. `note` becomes the
  note of the symbol, prefixed with its image where the images of one layout
  state different text. An entry that only some images of a layout carry
  gives the symbol `images`.
- `values_sha256` must equal the digest of the block of the image that the
  geometry and the storage of the entry give.
- A pointer binding gives the symbol `l0` evidence at its site, or `indirect`
  evidence with mode `base` and the offset as `value` where the accessor
  displaces the literal, and a `reader` link to the accessor with the same
  evidence. The accessor takes `l0` identity evidence at the first census
  call of its layout that it makes with an entry bound to it as an operand.
  `axis_x` and `axis_y` give `axis` links with `l0` evidence at the first
  census call of the layout that passes the entry and the axis.
- `[target.<ROM>.absent]` gives the meaning of each id the status `absent`
  with `l0` evidence at each function entry of the layout that its text
  names, or else `registry` evidence.
- Each target of `defs/registries/vq37-native-fuel-cut.toml` gives the `fn`, `ram`,
  `tbl`, and `axis` symbols of its fuel-cut mechanism, joined across targets
  by registry key, and the state byte names its armed and active bits. The
  call site gives the predicate function `l0` evidence with the ordinal of
  the predicate in the coordinator as `value` and the target's `evidence` as
  `note`; the site lies the instruction ordinal of the call from the
  coordinator entry. The scheduler word gives the coordinator `rom-bytes`
  evidence with the coordinator address as `value`. Each datum takes `l0`
  evidence at the first instruction of the function body whose L0
  references hold its address. The curves take the axis as their `x` axis,
  with `l0` evidence at the first census call of the layout that passes
  both. The values of the axis, the caps, the curves, and the delay
  calibration must equal the image bytes, and their number gives the
  geometry of their symbols. Each pointer binding gives the symbol at its
  target `l0` evidence at its site and a `reader` link to the predicate
  function. The function size and digest must equal L0, and the targets of
  the images of one layout state one evidence text.
- The stock digest of every target must equal the image catalog.
- `render_tables` and `render_fuel_cut` write a registry document in the
  form of its file: targets, entries, and absent ids in document order, the
  keys of an entry in a fixed order, and addresses as eight uppercase
  hexadecimal digits. The files list the entries of a target by address,
  the pointer bindings of an entry by site and offset, and the absent ids by
  name.

The compiler leaves out this adapter (`adapters.CONVERTED`), so this module
is no compiler input, and `kb.convert` runs `declare` and `relate` to compile
the model before the conversion. `tables` and `fuel_cut` render the files as
projections of the model. The tables list for each target an entry of every
`tbl` and `axis` meaning with `[editor]` whose home is the layout of a
target, where the image carries its symbol: the keys of the symbol, the
pointer bindings from the evidence of its `reader` links with the role
`accessor`, the axes from its `axis` links that the layout states, the note
from the file entry of the symbol, and `values_sha256` from the image; and
the meanings absent on the layout. The fuel cut lists for each target the
symbols of the fuel-cut meanings on its layout, the call and the scheduler
word from their evidence, the masks from the bits of the state, the values
from the image by the geometry of their symbols, the size and the digest of
the function from L0, and the pointer bindings from the evidence of the
`reader` links to the function that carry no role.
"""

from __future__ import annotations

from kb.adapters._native_core import (
    BINDINGS,
    BITS,
    EDITOR,
    ENTRY_KEYS,
    FUEL_CUT,
    FUEL_CUT_DATA,
    FUEL_CUT_KEYS,
    FUEL_CUT_SYMBOLS,
    FUEL_CUT_VALUE_KEYS,
    FUNCTION,
    GEOMETRY,
    INHERITED_TABLE_KEYS,
    KEYS,
    KINDS,
    NATIVE_TARGETS,
    OPERANDS,
    SCHEMA_VERSIONS,
    SYMBOL_KEYS,
    TABLES,
    TARGET_KEYS,
    census,
    census_call,
    inputs,
)
from kb.adapters._native_core import (
    entry_digest as _digest,
)
from kb.adapters._native_core import (
    format_location as _location,
)
from kb.adapters._native_core import (
    iter_targets as _targets,
)
from kb.adapters._native_core import (
    load_document as _document,
)
from kb.adapters._native_core import (
    load_native_targets_cached as _load_native_targets_cached,
)
from kb.adapters._native_core import (
    native_targets as _native_targets,
)
from kb.adapters._native_core import (
    read_image as _image,
)
from kb.adapters._native_core import (
    read_values as _values,
)
from kb.adapters._native_declare import (
    _binding,
    _declare_absent,
    _declare_data,
    _declare_id,
    _expand_fuel_cut_targets,
    _expand_table_targets,
    _keys,
    _notes,
    declare,
    declare_fuel_cut,
    declare_tables,
    relate,
)
from kb.adapters._native_project import (
    AXIS_ORDER,
    CURVE_ROW,
    ENTRY_ADDRESSES,
    FUEL_CUT_MEANINGS,
    FUEL_CUT_ORDER,
    STORAGE_TYPES,
    TABLE_ORDER,
    _accessor_bindings,
    _address,
    _axis,
    _bin_reader_donors,
    _entry_hashes,
    _entry_value,
    _function_bindings,
    _known,
    _note,
    _plain,
    _pointer,
    _site,
    _string,
    _strip_entry_hashes,
    _table_entry,
    file_notes,
    fuel_cut,
    fuel_cut_document,
    meanings,
    render_fuel_cut,
    render_tables,
    tables,
    tables_document,
    targets,
)

__all__ = [
    "AXIS_ORDER",
    "BINDINGS",
    "BITS",
    "CURVE_ROW",
    "EDITOR",
    "ENTRY_ADDRESSES",
    "ENTRY_KEYS",
    "FUEL_CUT",
    "FUEL_CUT_DATA",
    "FUEL_CUT_KEYS",
    "FUEL_CUT_MEANINGS",
    "FUEL_CUT_ORDER",
    "FUEL_CUT_SYMBOLS",
    "FUEL_CUT_VALUE_KEYS",
    "FUNCTION",
    "GEOMETRY",
    "INHERITED_TABLE_KEYS",
    "KEYS",
    "KINDS",
    "NATIVE_TARGETS",
    "OPERANDS",
    "SCHEMA_VERSIONS",
    "STORAGE_TYPES",
    "SYMBOL_KEYS",
    "TABLES",
    "TABLE_ORDER",
    "TARGET_KEYS",
    "_accessor_bindings",
    "_address",
    "_axis",
    "_bin_reader_donors",
    "_binding",
    "_declare_absent",
    "_declare_data",
    "_declare_id",
    "_digest",
    "_document",
    "_entry_hashes",
    "_entry_value",
    "_expand_fuel_cut_targets",
    "_expand_table_targets",
    "_function_bindings",
    "_image",
    "_keys",
    "_known",
    "_load_native_targets_cached",
    "_location",
    "_native_targets",
    "_note",
    "_notes",
    "_plain",
    "_pointer",
    "_site",
    "_string",
    "_strip_entry_hashes",
    "_table_entry",
    "_targets",
    "_values",
    "census",
    "census_call",
    "declare",
    "declare_fuel_cut",
    "declare_tables",
    "file_notes",
    "fuel_cut",
    "fuel_cut_document",
    "inputs",
    "meanings",
    "relate",
    "render_fuel_cut",
    "render_tables",
    "tables",
    "tables_document",
    "targets",
]


def __getattr__(name: str) -> tuple[str, ...] | tuple[frozenset[str], ...]:
    # Target images in canonical layout order, lazily expanded from
    # tools/mapkit/native_targets.py + rom-images/homology.toml so isolated
    # `kb` checkouts without `tools/mapkit` can import `kb.adapters.native`.
    if name == "FUEL_CUT_TARGETS":
        return _native_targets().fuel_cut_targets()
    if name == "TARGETS":
        return _native_targets().table_targets()
    if name == "TABLE_TARGET_FAMILIES":
        return _native_targets().table_target_families()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
