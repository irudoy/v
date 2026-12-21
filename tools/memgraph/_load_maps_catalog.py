"""Interpolation registry, census assembly, manual findings, and Stage 4 characterization."""

from __future__ import annotations

import csv
import glob
import os
import re
import sys

_TOOLS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from mapkit import rom as romkit  # noqa: E402 - adjacent package is not installed
import rom_sources  # noqa: E402


# ROM bounds: interrupt vectors lie below ROM_LO, while small values recovered from r6/r7
# are runtime scalars (index or mask), not bases. ROM_HI is the image size.
ROM_LO = 0x1000
ROM_HI = 0x180000

FAMILIES = ("explicit", "implicit", "implicit-2d")  # access models understood by the census
IMPLICIT = ("implicit", "implicit-2d")  # families whose axes are arithmetic
ROLES = ("table", "threshold", "dead")  # base role in calibration
LEVELS = ("pattern", "candidate", "code", "silicon")  # section 5 confidence ladder
AXIS_KINDS = ("rpm", "load", "temp", "raw")  # axis semantics and Stage 5 match key
FINDING_FIELDS = [
    "addr",
    "family",
    "width",
    "height",
    "storagetype",
    "accessor",
    "confidence",
    "evidence",
    "role",
    "semantics",
    "units",
    "scale_expr",
    "to_byte",
    "scale_conf",
    "scale_evidence",
    "note",
]
AXIS_FIELDS = [
    "addr",
    "kind",
    "units",
    "scale_expr",
    "to_byte",
    "scale_conf",
    "scale_evidence",
    "note",
]

# Scaling-expression vocabulary: constants, x, and arithmetic. Nothing broader is needed
# because RomRaider evaluates the same expression; anything not reducible to it is not map
# scaling.
SCALE_CHARS = re.compile(r"^[0-9x+\-*/(). ]+$")


def scale_roundtrip(expr, to_byte):
    """Return an expression-pair mismatch, or None when the pair round-trips.

    The inverse expression is declared rather than derived: the loader has no symbolic
    algebra and must not guess the inverse of 1881.6/x. It does validate the pair
    numerically. Substitution x -> scale_expr -> to_byte must return x, catching a mismatch
    exactly when one expression is edited without the other.
    """
    for v in (1, 7, 64, 100, 255):
        try:
            y = eval(expr, {"__builtins__": {}}, {"x": v})
            back = eval(to_byte, {"__builtins__": {}}, {"x": y})
        except ZeroDivisionError:
            continue
        if abs(back - v) > 1e-6 * max(1.0, abs(v)):
            return f"x={v}: {expr} = {y}, inverse {to_byte} = {back}"
    return None


def check_scale(path, who, r, conf_col):
    """Validate scaling units, forward and inverse expressions, and claim confidence.

    Identity (x) asserts no units. It is an intentional absence of a claim rather than a
    candidate-level fact and therefore has no confidence. Conversely, nonempty scaling
    without confidence would present a multiplier as given.
    """
    units, expr, tb, conf = r["units"], r["scale_expr"], r["to_byte"], r[conf_col]
    if not expr:
        extra = [c for c in ("units", "to_byte", conf_col) if r[c]]
        if extra:
            sys.exit(f"{path}: {who} - {', '.join(extra)} without scale_expr")
        return
    if not (units and tb):
        sys.exit(f"{path}: {who} - scaling lacks units or an inverse expression")
    for e in (expr, tb):
        if not SCALE_CHARS.match(e):
            sys.exit(f"{path}: {who} - expression {e!r} is outside the scaling vocabulary")
    bad = scale_roundtrip(expr, tb)
    if bad:
        sys.exit(f"{path}: {who} - to_byte is not the inverse of scale_expr ({bad})")
    if expr.strip() == "x":
        if conf:
            sys.exit(f"{path}: {who} - identity x asserts no units and cannot have confidence")
    elif conf not in LEVELS:
        sys.exit(f"{path}: {who} - scaling confidence {conf!r} is outside the section 5 ladder")


def read_registry(path):
    """Read the interpolation-entry registry, one entry with its geometry per row."""
    if not os.path.exists(path):
        sys.exit(f"interpolation-entry registry not found: {path}")
    with open(path, newline="") as f:
        reg = list(csv.DictReader(f))
    seen = set()
    for e in reg:
        w = e["wrapper"] or "?"
        if e["family"] not in FAMILIES:
            sys.exit(f"{path}: entry {w} declares family {e['family']!r}")
        if not (e["kernel"] and e["wrapper"] and e["width"]):
            sys.exit(f"{path}: entry {w} lacks a core, address, or point count")
        if e["wrapper"] in seen:
            sys.exit(f"{path}: entry {w} is declared twice")
        seen.add(e["wrapper"])
        if e["family"] in IMPLICIT:
            if not e["step"]:
                sys.exit(f"{path}: {e['family']} entry {w} lacks an axis step")
            if e["axistype_x"] or e["axistype_y"]:
                sys.exit(f"{path}: {e['family']} entry {w}: no axis array or axis element exists")
        if e["family"] == "implicit":
            if e["height"]:
                sys.exit(f"{path}: implicit entry {w}: a bank primitive has one dimension")
            if e["storagetype"]:
                sys.exit(f"{path}: implicit entry {w}: its limit determines element type")
        elif e["family"] == "implicit-2d":
            # One shift kernel indexes both inputs, so both axes share its point count
            # and step, and the finisher reads the element.
            if e["height"] != e["width"]:
                sys.exit(
                    f"{path}: implicit-2d entry {w}: one kernel indexes both inputs, "
                    f"so its axes have one point count"
                )
            if not e["storagetype"]:
                sys.exit(
                    f"{path}: implicit-2d entry {w} lacks an element type: its finisher reads it"
                )
        else:
            if e["step"]:
                sys.exit(f"{path}: explicit entry {w}: an array axis has no step")
            if not e["storagetype"]:
                sys.exit(
                    f"{path}: explicit entry {w} lacks an element type: a 1D entry "
                    f"reads it directly and a 2D entry uses its finisher"
                )
            if not e["axistype_x"]:
                sys.exit(f"{path}: explicit entry {w} lacks an r5 axis element type")
            # Exactly 2D entries have an r6 axis; 1D code has no second search.
            if bool(e["axistype_y"]) != bool(e["height"]):
                state = (
                    "declared without a second axis"
                    if e["axistype_y"]
                    else "not declared for the second axis"
                )
                sys.exit(f"{path}: explicit entry {w}: r6 axis element is {state}")
    return reg


def census_path(outdir, kernel):
    """Return a census filename; the resolver writes the core without leading zeroes."""
    return os.path.join(outdir, "accessors.%x.csv" % int(kernel, 16))


def read_censuses(outdir, reg, registry):
    """Read declared-core censuses; each row carries its entry geometry.

    An entry appears in the census of every core whose slot it holds. 0x26474 holds both
    kernel 0x26944 and finisher 0x26740, so the same 47 sites appear in both censuses.
    Look up each row by (core, entry) in the registry; counting only by entry address would
    count them twice.
    """
    declared = {(e["kernel"], e["wrapper"]): e for e in reg}
    known = {e["wrapper"] for e in reg}
    rows, taken, seen, unknown = [], set(), set(), {}
    for kernel in dict.fromkeys(e["kernel"] for e in reg):
        p = census_path(outdir, kernel)
        if not os.path.exists(p):
            sys.exit(f"core {kernel} is declared but census {os.path.basename(p)} is absent")
        taken.add(os.path.realpath(p))
        with open(p, newline="") as f:
            for r in csv.DictReader(f):
                e = declared.get((kernel, r["wrapper"]))
                if e is None:
                    # An entry that reads no tables is an internal interpolation node rather
                    # than a wrapper. Core 0x26740 has five: 2D finisher 0x26770 and four
                    # internal entries. An entry with a ROM base is a wrapper and its geometry
                    # must be declared.
                    if r["wrapper"] not in known and rom_addr(r["df_r4"]):
                        unknown.setdefault(r["wrapper"], kernel)
                    continue
                for c in (
                    "family",
                    "width",
                    "height",
                    "step",
                    "storagetype",
                    "axistype_x",
                    "axistype_y",
                ):
                    r[c] = e[c]
                rows.append(r)
                seen.add((kernel, r["wrapper"]))
    if unknown:
        sys.exit(
            "census found tables through an undeclared entry: "
            + ", ".join(f"{w} (core {k})" for w, k in sorted(unknown.items()))
            + f" - geometry is unknown; declare it in {os.path.basename(registry)}"
        )
    idle = sorted(set(declared) - seen)
    if idle:
        sys.exit(
            "entry is declared but has no sites: " + ", ".join(f"{w} (core {k})" for k, w in idle)
        )
    extra = sorted(
        os.path.basename(p)
        for p in glob.glob(os.path.join(outdir, "accessors.*.csv"))
        if os.path.realpath(p) not in taken
    )
    if extra:
        sys.exit(
            f"censuses outside the registry: {', '.join(extra)} - axis model is unknown; "
            f"declare entries in {os.path.basename(registry)}"
        )
    return rows, taken


def rom_addr(v):
    """Return a ROM address for a map base or axis, or None when the value cannot be a base."""
    if not v:
        return None
    return v if ROM_LO <= int(v, 16) < ROM_HI else None


def geometry(e):
    """Return entry geometry from the registry.

    Implicit axis: the axis is arithmetic, with points 0..(width-1) at step increments and
    the final point as its limit. The limit determines element type: chain merge 0x26a94
    applies SHLR8 R0; TST R0,R0 to the limit, and limit >= 256 selects the word branch.
    Both branches end with EXTU, making values unsigned. The code has no separate width flag.

    Implicit-2d: one shift kernel indexes both raw inputs, so both axes have the points
    0..(width-1) at the same step and limit. Like an explicit 2D entry, the entry tail-calls
    a 2D finisher, which reads the element type that the registry declares.

    Explicit axis: the axis is a breakpoint array with no step. Entry code supplies point
    count through the delay-slot clamp. A 1D entry reads its element itself (MOV.B/MOV.W
    before the tail branch); a 2D entry uses a finisher from its pool. All five 2D finishers
    read both interpolation operands as unsigned (EXTU.B or EXTU.W).
    """
    w = int(e["width"])
    h = int(e["height"]) if e["height"] else None
    g = {
        "dims": 2 if h else 1,
        "width": w,
        "height": h,
        "step": None,
        "limit": None,
        "storagetype": e["storagetype"] or None,
    }
    if e["family"] in IMPLICIT:
        g["step"] = int(e["step"])
        g["limit"] = (w - 1) * g["step"]
    if e["family"] == "implicit":
        g["storagetype"] = "uint16" if g["limit"] >= 256 else "uint8"
    return g


def check_dims(rows, declared):
    """Cross-check registry dimensions against the independent r6-axis signal.

    The signal separates JK08A explicit-axis entries by majority rather than perfectly:
    86 of 87 2D sites carry an axis in r6, while 15 of 240 1D sites do. The largest 1D
    share is one of seven sites at 0x26550. Therefore compare majorities: an isolated ROM
    value in r6 for a 1D entry is not an argument.
    """
    total, with_y = {}, {}
    for r in rows:
        if r["family"] != "explicit":
            continue
        w = r["wrapper"]
        total[w] = total.get(w, 0) + 1
        if rom_addr(r["df_r6"]):
            with_y[w] = with_y.get(w, 0) + 1
    bad = [
        f"{w}: registry {declared[w]}D, sites {2 if with_y.get(w, 0) * 2 > n else 1}D "
        f"({with_y.get(w, 0)} of {n} with an axis in r6)"
        for w, n in sorted(total.items())
        if (2 if with_y.get(w, 0) * 2 > n else 1) != declared[w]
    ]
    if bad:
        sys.exit("entry dimensions differ from its sites: " + "; ".join(bad))


def build(rows):
    """Convert resolver censuses into calibration-layer nodes and relationships."""
    maps, axes, interps, accesses = {}, {}, {}, []
    kernels = {}  # entry -> core (:KERNEL relationship)
    dropped = 0  # r6 values at 1D entries are not axes

    for r in rows:
        kern, w, family = r["kernel"], r["wrapper"], r["family"]
        g = geometry(r)

        # A fused entry is its own core: one node carries the geometry and no :KERNEL
        # relationship exists.
        if kern != w:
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
            w,
            dict(
                g, addr=w, role="fused" if kern == w else "wrapper", family=family, slot=r["slot"]
            ),
        )
        kernels[w] = kern

        # An axis is an object only in the explicit-axis model. A bank axis and both axes of
        # an implicit-2d entry are arithmetic, and recovered r5/r6 values there are raw
        # inputs or residual register values rather than axis pointers.
        explicit = family == "explicit"
        ax = rom_addr(r["df_r5"]) if explicit else None
        ay = rom_addr(r["df_r6"]) if explicit and g["dims"] == 2 else None
        if explicit and g["dims"] == 1 and rom_addr(r["df_r6"]):
            dropped += 1

        base = rom_addr(r["df_r4"])
        if not base:
            continue
        # Create an axis only for a map. At a site without a base (kind=dyn), a recovered
        # pointer is an axis of an unknown object; a node without a relationship would be
        # the axis of no table. The value is retained in the census and returns with its base
        # in Stage 6. Axis length and element are not intrinsic facts: the entry clamp gives
        # point count and core code gives element type. Conflicting readers of one axis stop
        # loading here, like other geometry conflicts.
        for a, n, k, el in (
            (ax, g["width"], r["k5"], r["axistype_x"]),
            (ay, g["height"], r["k6"], r["axistype_y"]),
        ):
            if a:
                x = axes.setdefault(
                    a,
                    {
                        "addr": a,
                        "confidence": "pattern",
                        "kind": "",
                        "units": "",
                        "scale_expr": "",
                        "to_byte": "",
                        "scale_conf": "",
                        "scale_evidence": "",
                        "note": "",
                        "len": n,
                        "storagetype": el,
                    },
                )
                if x["storagetype"] != el:
                    sys.exit(
                        f"axis {a} is read by entries with different elements: "
                        f"{x['storagetype']} and {el}"
                    )
                if x["len"] != n:
                    sys.exit(
                        f"axis {a} is read by entries with different lengths: {x['len']} and {n}"
                    )
                if k not in {"sp", "shared_sp"}:
                    x["confidence"] = "candidate"
        m = maps.setdefault(
            base,
            dict(
                g,
                addr=base,
                family=family,
                confidence="candidate",
                resolver_kinds=[],
                evidence="",
                scale_evidence="",
                role="table",
                semantics="",
                note="",
                units="",
                scale_expr="",
                to_byte="",
                scale_conf="",
            ),
        )
        # A table read by both axis models or by entries of different shapes is a finding,
        # not normal variation: two incompatible mechanisms define its geometry.
        if m["family"] != family:
            sys.exit(f"table {base} is addressed by families {m['family']} and {family}")
        if (m["width"], m["height"], m["storagetype"], m["step"]) != (
            g["width"],
            g["height"],
            g["storagetype"],
            g["step"],
        ):
            sys.exit(
                f"table {base} is read by entries with different geometry: "
                f"{m['width']}x{m['height']}/{m['storagetype']}/step {m['step']} and "
                f"{g['width']}x{g['height']}/{g['storagetype']}/step {g['step']}"
            )
        if r["k4"] not in m["resolver_kinds"]:
            m["resolver_kinds"].append(r["k4"])
        accesses.append(
            {
                "accessor": r["accessor"],
                "callsite": r["callsite"],
                "base": base,
                "wrapper": w,
                "kernel": kern,
                "family": family,
                "kind": r["k4"],
                "kind5": r["k5"],
                "kind6": r["k6"],
                "verdict": r["verdict"],
                "r4": r["df_r4"],
                "r5": r["df_r5"],
                "r6": r["df_r6"],
                "axis_x": ax or "",
                "axis_y": ay or "",
            }
        )

    for m in maps.values():
        m["resolver_kinds"] = sorted(m["resolver_kinds"])
    return maps, axes, interps, kernels, accesses, dropped


def apply_findings(path, maps, accesses, source_model=None):
    """Apply the manual layer: facts established by a person that the census cannot supply.

    A row with a nonempty family declares a map outside the access models. No declared
    entry reads it, so the resolver does not find it (0x8fdc is a direct word comparator
    without a lookup). An empty family is a finding about a map found by the resolver.

    The direct-row-major family represents direct access to a rectangular map whose X
    dimension is inner in the array: width corresponds to sizex and height to sizey. The
    definition's presentation layer supplies static labels for both axes because this access
    has no :AXIS_X/:AXIS_Y relationships.

    The file contains only what the graph cannot state. A census-derived map's wrapper,
    geometry, axes, and accessor are graph facts; repeating them in a finding would create
    a second source for one fact. A trace raises confidence here: the census supplies the
    whole candidate layer and only analysis can promote it.

    Scaling (units/scale_expr/to_byte) belongs here for the same reason: a call operand says
    where a table is, not how engine arithmetic transforms its byte. Scaling has independent
    confidence. Code establishes the address and shape of 0xB61A, while the x-64 multiplier
    comes from the A2L catalog; map confidence does not cover it.
    """
    if not os.path.exists(path):
        sys.exit(f"manual layer not found: {path}")
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != FINDING_FIELDS:
            sys.exit(f"{path}: header {reader.fieldnames}; expected {FINDING_FIELDS}")
        rows = list(reader)
    if source_model is not None:
        rows = rom_sources.materialize_rows(source_model, "Map", rows)
    declared = 0
    for r in rows:
        a, fam = r["addr"], r["family"]
        if r["confidence"] not in LEVELS:
            sys.exit(
                f"{path}: {a} - confidence {r['confidence']!r} is outside the section 5 ladder"
            )
        if r["role"] not in ROLES:
            sys.exit(f"{path}: {a} - role {r['role']!r} is outside vocabulary {ROLES}")
        check_scale(path, a, r, "scale_conf")
        if fam:
            if fam in FAMILIES:
                sys.exit(
                    f"{path}: {a} declares family {fam!r}, which is an access model; "
                    f"its maps come from the census rather than findings"
                )
            if a in maps:
                sys.exit(
                    f"{path}: {a} is declared manually but the resolver found it through "
                    f"{maps[a]['family']}; remove the stale declaration row"
                )
            if not (r["width"] and r["storagetype"]):
                sys.exit(
                    f"{path}: {a} is declared without a point count or element type; "
                    f"its row cannot read the map from the image"
                )
            declared += 1
            maps[a] = {
                "addr": a,
                "family": fam,
                "resolver_kinds": ["manual"],
                "dims": 2 if r["height"] else 1,
                "width": int(r["width"]) if r["width"] else None,
                "height": int(r["height"]) if r["height"] else None,
                "storagetype": r["storagetype"] or None,
                "step": None,
                "limit": None,
            }
            maps[a].update(
                units="", scale_expr="", to_byte="", scale_conf="", evidence="", scale_evidence=""
            )
            if r["accessor"]:
                accesses.append(
                    {
                        "accessor": r["accessor"],
                        "callsite": "",
                        "base": a,
                        "wrapper": "",
                        "kernel": "",
                        "family": fam,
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
        elif a not in maps:
            sys.exit(
                f"{path}: finding refers to map {a}, which is absent from the graph; "
                f"either the address is wrong or the row outlived its map"
            )
        else:
            dup = [c for c in ("width", "height", "storagetype", "accessor") if r[c]]
            if dup:
                sys.exit(
                    f"{path}: {a} - the census supplies {', '.join(dup)}; "
                    f"a finding must not override this field"
                )
        maps[a].update(
            confidence=r["confidence"],
            evidence=r["evidence"],
            role=r["role"],
            semantics=r["semantics"],
            note=r["note"],
            units=r["units"],
            scale_expr=r["scale_expr"],
            to_byte=r["to_byte"],
            scale_conf=r["scale_conf"],
            scale_evidence=r["scale_evidence"],
        )
    return len(rows), declared


def apply_axis_facts(path, axes, source_model=None):
    """Apply the manual axis layer: axis semantics and units.

    The census supplies the axis object through an r5/r6 pointer, and the core supplies its
    element type. Neither says what the axis represents or how it is measured; a consumer
    trace does. This requires a separate file rather than map-layer columns because several
    maps share an axis (all three ignition maps use 0x11B6B). Declaring it per map would
    duplicate one fact across rows.
    """
    if not os.path.exists(path):
        sys.exit(f"axis layer not found: {path}")
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != AXIS_FIELDS:
            sys.exit(f"{path}: header {reader.fieldnames}; expected {AXIS_FIELDS}")
        rows = list(reader)
    if source_model is not None:
        rows = rom_sources.materialize_rows(source_model, "Axis", rows)
    seen = set()
    for r in rows:
        a = r["addr"]
        if a in seen:
            sys.exit(f"{path}: axis {a} is declared twice")
        seen.add(a)
        if a not in axes:
            sys.exit(
                f"{path}: finding refers to axis {a}, which is absent from the graph; "
                f"either the address is wrong or the row outlived its axis"
            )
        if r["kind"] not in AXIS_KINDS:
            sys.exit(f"{path}: axis {a} - kind {r['kind']!r} is outside vocabulary {AXIS_KINDS}")
        check_scale(path, f"axis {a}", r, "scale_conf")
        axes[a].update(
            kind=r["kind"],
            units=r["units"],
            scale_expr=r["scale_expr"],
            to_byte=r["to_byte"],
            scale_conf=r["scale_conf"],
            scale_evidence=r["scale_evidence"],
            note=r["note"],
        )
    return len(rows)


def characterize(img, maps, axes):
    """Stage 4: measure what the image itself says about the layer.

    Run this in the same pass that creates nodes for the same reason as the manual layer:
    a measurement lives on the same node as its census fact and would disappear when the
    node is recreated. No second source exists here because the image is the source; the
    census only says which address and shape to read.

    An axis stores all its points because it is short and those points define it. Shared axes
    converge by list comparison, and an RPM progression is visible in the graph without
    reading the image. A map stores its range and hash: putting 256 cells on a node would
    duplicate image contents in the graph, while a hash identifies identical maps.

    A read miss stops loading. A map absent from the image is not a map but a wrong address
    or shape, leaving nothing to measure. The census bounds bases to 0x1000..0x180000,
    the largest family dump rather than this image; only the image knows its actual bound.
    """
    for a, m in sorted(maps.items()):
        try:
            rows = img.table(a, m["width"], m["height"], m["storagetype"])
        except ValueError as e:
            sys.exit(f"map {a} ({m['width']}x{m['height']} {m['storagetype']}): {e}")
        m.update(romkit.measure([v for r in rows for v in r]))
    for a, x in sorted(axes.items()):
        try:
            vals = img.values(a, x["len"], x["storagetype"])
        except ValueError as e:
            sys.exit(f"axis {a} ({x['len']} x {x['storagetype']}): {e}")
        x.update(values=vals, monotonic=romkit.monotone(vals))
