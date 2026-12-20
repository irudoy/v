"""Homology matchers over L0 (tools/kb/SPEC.md, sections 7.3, 7.6, and 13).

The code of a layout is the masked instruction word at every instruction
address of its L0 bodies. Masking clears the operand bits that encode an
address that the layouts place differently: the displacements of PC-relative
loads, of `mova`, and of branches, and the displacements of GBR accesses. A
region is a maximal run of equal masked words that aligns an instruction of
one layout with an instruction of another. A region matches when it reaches
`[match] words` of `tools/kb/config.toml` and its words occur once on each
layout; a site aligns when one region matches and no other region of the site
is as long.

Aligned instructions relate the addresses they touch in the same way: the
address of a load, a store, or an update whose base register holds a pool
literal on every path (`kb.derive`), the literal of a PC-relative load, the
target of a call, and an operand of a census call in the same register.

- `verify` decides one evidence item of a symbol on L0 and the images.
- `grounded` computes the level up to which the evidence of symbols grounds
  them, on their own layout or through verified homology evidence.
- `search` lists the candidates for the counterpart of a symbol on another
  layout, with the evidence of each.
- `typed` picks the evidence item that types the homology of a symbol toward
  its counterpart, and `touching` lists the instructions that touch a symbol.
- `writers` is the writer gate.

`code` keeps the matching index of a layout in `.kb/cache/match/`, keyed by
the L0 files it indexes, the image, the census plan, and the sources of this
module and of the derivations.
"""

from array import array
import ast
import bisect
from collections import Counter, defaultdict
import collections.abc
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
import gc
import hashlib
import json
from pathlib import Path
import tomllib
import weakref

from kb import derive, evidence_ref, l0, l0_store, repo, sh2, sites, store, vocab
from kb.model import SymbolKey

DEFAULT_WORDS = 12
DEFAULT_BASE = 1024
# `ldc Rm,VBR` with the register field clear, and the 256 exception vectors
# of four bytes from VBR (SH7059/SH7058S hardware manual, section 7.2.6).
LDC_VBR = 0x402E
VECTOR_TABLE = 0x400
GBR_DISPLACEMENT = frozenset({0xC0, 0xC1, 0xC2, 0xC4, 0xC5, 0xC6})
CONDITIONAL = frozenset({0x89, 0x8B, 0x8D, 0x8F})
MOVA = 0xC7
CALL_REFERENCES = ("unconditional_call", "computed_call")
HASHES = ("exact", "mnemonic", "shape")
STORES = frozenset({"store", "update"})
STORAGE_BYTES = {**sites.STORAGE_BYTES, "float32": 4}
HOMOLOGY_KINDS = frozenset({"masked-match", "literal-pool", "bin-reader", "function-match",
                            "call-ordinal", "interp-contract", "did-table", "byte-identical",
                            "l0", "manual"})
# The repository files that the verifiers have read beyond the inputs of the
# compiler, such as the Python files of `test` items.
READ = set()
_READ_OBSERVER = ContextVar("plan_read_observer", default=None)
COUNTED = frozenset({"masked-match", "function-match", "call-ordinal"})
# Interpolation keys that two layouts share under one contract; `kernel` names
# a function of each layout.
CONTRACT_KEYS = ("access", "offset", "cols", "rows", "step", "storage", "x_storage", "y_storage")
CANDIDATE = vocab.LEVEL_RANK["candidate"]
CACHE = repo.STATE / "cache" / "match"
PACKAGE = Path(__file__).resolve().parent
SOURCES = ("match.py", "derive.py", "sh2.py", "sites.py", "l0.py", "l0_store.py", "repo.py")


@contextmanager
def observe_inputs(observer):
    """Report evidence input paths before they are read by a plan."""
    token = _READ_OBSERVER.set(observer)
    try:
        yield
    finally:
        _READ_OBSERVER.reset(token)


def record_input(root, path):
    READ.add(path)
    observer = _READ_OBSERVER.get()
    if observer is not None:
        observer(root, path)


def reset_indexes():
    """Start a write plan with indexes of the current source files."""
    for index in (_code, _image, _named, sites.references, sites.referenced,
                  sites.bodies, sites.owners, sites.linkers):
        index.cache_clear()


def masked(word):
    """The instruction word with its address-encoding displacement cleared."""
    top, high = word >> 12, word >> 8
    if top in (0x9, 0xD) or high in CONDITIONAL or high == MOVA or high in GBR_DISPLACEMENT:
        return word & 0xFF00
    if top in (0xA, 0xB):
        return word & 0xF000
    return word


def shape(word):
    """Register- and displacement-invariant SH-2E opcode shape of one word."""
    top = word >> 12
    if top in (0x9, 0xD, 0xA, 0xB, 0xE, 0x7, 0x1, 0x5):
        return word & 0xF000
    if top in (0x2, 0x3, 0x6):
        return word & 0xF00F
    if top == 0x0:
        return word & 0xF00F if (word & 0x000F) in (0x4, 0x5, 0x6, 0x7, 0xC, 0xD, 0xE, 0xF) else word
    if top == 0x4:
        return word & 0xF0FF
    if top in (0x8, 0xC):
        return word & 0xFF00
    return word


def words_setting(config):
    return int(config.get("match", {}).get("words", DEFAULT_WORDS))


@dataclass(frozen=True)
class Function:
    entry: int
    size: int
    instructions: int
    hashes: tuple


@dataclass(frozen=True)
class Region:
    """Equal masked words: `start` on the layout of the aligned site, `match`
    on the other layout, the site `offset` words from each start, and the
    occurrences of the words on the layout of the site (`count`) and on the
    other (`matches`)."""

    start: int
    match: int
    words: int
    offset: int
    count: int
    matches: int

    @property
    def unique(self):
        return self.count == 1 and self.matches == 1

    @property
    def site(self):
        return self.match + 2 * self.offset


class _OwnerMap(collections.abc.Mapping):
    """Compact interval map from instruction address to owning function entry.

    Instruction addresses lie on 2-byte steps; consecutive addresses owned by
    the same function collapse into half-open intervals [start, end).
    """

    __slots__ = ("_starts", "_ends", "_funcs", "_len")

    def __init__(self, pairs):
        starts = array("I")
        ends = array("I")
        funcs = array("I")
        total = 0
        for address, func in pairs:
            if starts and address == ends[-1] and func == funcs[-1]:
                ends[-1] = address + 2
            else:
                starts.append(address)
                ends.append(address + 2)
                funcs.append(func)
            total += 1
        self._starts = starts
        self._ends = ends
        self._funcs = funcs
        self._len = total

    def __getitem__(self, address):
        if not isinstance(address, int):
            raise KeyError(address)
        index = bisect.bisect_right(self._starts, address) - 1
        if index >= 0 and address < self._ends[index] and ((address - self._starts[index]) & 1) == 0:
            return self._funcs[index]
        raise KeyError(address)

    def get(self, address, default=None):
        if not isinstance(address, int):
            return default
        index = bisect.bisect_right(self._starts, address) - 1
        if index >= 0 and address < self._ends[index] and ((address - self._starts[index]) & 1) == 0:
            return self._funcs[index]
        return default

    def __contains__(self, address):
        if not isinstance(address, int):
            return False
        index = bisect.bisect_right(self._starts, address) - 1
        return index >= 0 and address < self._ends[index] and ((address - self._starts[index]) & 1) == 0

    def __len__(self):
        return self._len

    def __iter__(self):
        for start, end in zip(self._starts, self._ends):
            yield from range(start, end, 2)


class Code:
    """The L0 code of one layout for matching: `touch` maps an instruction to
    the (address, relation) pairs it touches, and `touched` the reverse."""

    def __init__(self, layout, data, bodies, functions, calls, pairs, operands, gram,
                 *, root=None, image_path=None):
        self.layout = layout
        self.gram = gram
        self._root = root
        self._image_path = image_path
        self._data = data if image_path is None else None
        self._bodies = ({func: tuple(addresses) for func, addresses in bodies.items()}
                        if root is None else None)
        self.functions = functions
        owner_raw = {}
        for func, addresses in sorted(bodies.items()):
            for address in addresses:
                owner_raw.setdefault(address, func)
        sorted_owner = sorted(owner_raw.items())
        self.owner = _OwnerMap(sorted_owner)
        starts = array("I")
        offsets = array("I", [0])
        flat_words = array("H")
        self.literals, self.call_sites = {}, set()
        targets = defaultdict(set)
        for site, target in calls:
            targets[site].add(target)
        previous = None
        for address, _ in sorted_owner:
            if previous is None or address != previous + 2:
                if previous is not None:
                    offsets.append(len(flat_words))
                starts.append(address)
            word = derive._word(data, address)
            flat_words.append(masked(word))
            previous = address
            insn = sh2.decode(word, address)
            if insn.flow == "call":
                self.call_sites.add(address)
                if insn.target is not None:
                    targets[address].add(insn.target)
            if insn.value and insn.value[0] == "pool":
                literal = self._pool(data, insn.value[1], insn.value[2])
                if literal is not None:
                    self.literals[address] = literal
        if previous is not None:
            offsets.append(len(flat_words))
        self.starts = starts
        self._words = flat_words
        self._offsets = offsets
        self._words_bytes = None
        self._index = None
        self.call_sites = frozenset(self.call_sites)
        touch = defaultdict(set)
        for pair in pairs:
            touch[pair.ins].add((pair.address, pair.mode))
        for site, (_, value) in self.literals.items():
            touch[site].add((value, "literal"))
        for site, found in targets.items():
            touch[site].update((target, "call") for target in found)
        for site, column, address in operands:
            touch[site].add((address, f"operand:{column}"))
        touched = defaultdict(set)
        for site, found in touch.items():
            for address, relation in found:
                touched[address].add((site, relation))
        pooled = defaultdict(set)
        for site, (pool, _) in self.literals.items():
            pooled[pool].add(site)
        self.touch = {k: tuple(sorted(v)) for k, v in touch.items()}
        self.touched = {k: tuple(sorted(v)) for k, v in touched.items()}
        self.pooled = {k: tuple(sorted(v)) for k, v in pooled.items()}
        self.hashed = {name: Counter(function.hashes[index] for function in functions.values())
                       for index, name in enumerate(HASHES)}
        self._found = {}

    def __getstate__(self):
        omit = {"_index", "_found", "_words_bytes", "_root", "_image_path"}
        if self._image_path is not None:
            omit.add("_data")
        if self._root is not None:
            omit.add("_bodies")
        return {k: v for k, v in self.__dict__.items() if k not in omit}

    def __setstate__(self, state):
        self.__dict__.update(state)
        self._index = None
        self._found = {}
        self._words_bytes = None
        self.__dict__.setdefault("_data", None)
        self.__dict__.setdefault("_bodies", None)
        self._root = None
        self._image_path = None

    @property
    def data(self):
        if self._data is not None:
            return self._data
        if self._image_path is None:
            raise RuntimeError(f"Code({self.layout!r}) has no bound image path")
        return _image(self._image_path)

    @property
    def bodies(self):
        if self._bodies is not None:
            return self._bodies
        if self._root is None:
            raise RuntimeError(f"Code({self.layout!r}) has no bound root for bodies")
        return sites.bodies(self.layout, self._root)

    @property
    def _wbytes(self):
        wb = self._words_bytes
        if wb is None:
            wb = self._words.tobytes()
            self._words_bytes = wb
        return wb

    @property
    def index(self):
        found = self._index
        if found is not None:
            return found
        collecting = gc.isenabled()
        gc.disable()
        try:
            wb = self._wbytes
            gram = self.gram
            span = 2 * gram
            offsets = self._offsets
            index = {}
            for number in range(len(self.starts)):
                run_start = offsets[number]
                run_end = offsets[number + 1]
                limit = run_end - gram + 1
                for flat_pos in range(run_start, limit):
                    key = wb[2 * flat_pos:2 * flat_pos + span]
                    existing = index.get(key)
                    if existing is None:
                        index[key] = flat_pos
                    elif type(existing) is int:
                        index[key] = array("I", (existing, flat_pos))
                    else:
                        existing.append(flat_pos)
            self._index = index
            return index
        finally:
            if collecting:
                gc.enable()
            else:
                gc.disable()

    @staticmethod
    def _pool(data, pool, size):
        if pool + size > len(data):
            return None
        if size == 4:
            return pool, derive._long(data, pool)
        return pool, sh2.sext(derive._word(data, pool), 16) & sh2.MASK

    @classmethod
    def load(cls, layout_id, root=repo.ROOT, gram=DEFAULT_WORDS):
        layout = repo.layout(layout_id, root)
        image_path = repo.images(root)[layout.image].path
        data = _image(image_path)
        base = root / repo.L0 / layout_id
        functions = {}
        for row in derive.read_rows(base / "function_signatures.csv"):
            entry = int(row["addr"], 16)
            functions[entry] = Function(entry, int(row["size"]), int(row["instructions"]),
                                        (row["exact_sha256"], row["mnemonic_sha256"],
                                         row["shape_sha256"]))
        calls = [(int(ref.ins_addr, 16), int(ref.ref_addr, 16))
                 for ref in l0_store.iter_references(
                     layout_id, root, data=data, need_ordinal=False,
                     include_pool_reads=False, include_flow_refs=True,
                 )
                 if ref.ref_type in CALL_REFERENCES]
        operands = []
        for kernel in l0.census(layout_id, root).kernels:
            for row in derive.read_rows(base / l0.Census.file(kernel)):
                site = int(row["callsite"], 16)
                operands.extend((site, column, address)
                                for column, address in sites.census_operands(row, data))
        return cls(layout_id, data, sites.bodies(layout_id, root),
                   functions, calls, derive.literal_pairs(layout_id, root), operands, gram,
                   root=root, image_path=image_path)

    def raw(self, address):
        return derive._word(self.data, address)

    def place(self, address):
        """(run, position) of an instruction address, or None."""
        number = bisect.bisect_right(self.starts, address) - 1
        if number < 0:
            return None
        position, odd = divmod(address - self.starts[number], 2)
        run_len = self._offsets[number + 1] - self._offsets[number]
        if odd or position >= run_len:
            return None
        return number, position

    def pattern(self, start, words):
        """The masked words from `start`, or None past the end of its run."""
        place = self.place(start)
        if place is None:
            return None
        number, position = place
        run_start = self._offsets[number]
        run_end = self._offsets[number + 1]
        if words < 0 or run_start + position + words > run_end:
            return None
        off = run_start + position
        return self._wbytes[2 * off:2 * (off + words)]

    def find(self, pattern):
        """Start addresses of every occurrence of a pattern of at least `gram` words."""
        key_bytes = pattern if type(pattern) is bytes else array("H", pattern).tobytes()
        found = self._found.get(key_bytes)
        if found is None:
            n_words = len(key_bytes) // 2
            if (len(key_bytes) & 1) or n_words < self.gram:
                return []
            hits = self.index.get(key_bytes[:2 * self.gram])
            if hits is None:
                found = []
            else:
                if type(hits) is int:
                    hits = (hits,)
                offsets = self._offsets
                starts = self.starts
                wb = self._wbytes
                span = 2 * n_words
                found = []
                for flat_pos in hits:
                    number = bisect.bisect_right(offsets, flat_pos) - 1
                    run_start = offsets[number]
                    run_end = offsets[number + 1]
                    if n_words == self.gram or (
                        flat_pos + n_words <= run_end
                        and wb[2 * flat_pos:2 * flat_pos + span] == key_bytes
                    ):
                        found.append(starts[number] + 2 * (flat_pos - run_start))
            self._found[key_bytes] = found
        return found

    def touches(self, site):
        return set(self.touch.get(site, ()))

    def sites_of(self, address):
        """{(site, relation)} of every instruction that touches `address`."""
        return set(self.touched.get(address, ()))

    def stores(self, address):
        return sorted(site for site, relation in self.sites_of(address) if relation in STORES)

    def ordinal(self, site):
        """(function, position) of an instruction in the body of its function."""
        func = self.owner.get(site)
        if func is None:
            return None
        body = self.bodies[func]
        return func, bisect.bisect_left(body, site)

    def call_ordinal(self, site):
        """(function, position) of a call among the calls of its function."""
        func = self.owner.get(site)
        if func is None or site not in self.call_sites:
            return None
        calls = [address for address in self.bodies[func] if address in self.call_sites]
        return func, calls.index(site)

    def align(self, site, other):
        """Regions of at least `gram` words that align `site` with an
        instruction of `other`, longest first."""
        place = self.place(site)
        if place is None:
            return []
        number, position = place
        run_start = self._offsets[number]
        run_end = self._offsets[number + 1]
        run_len = run_end - run_start
        gram = self.gram
        wb = self._wbytes
        other_index = other.index
        aligned = set()
        for start in range(max(0, position - gram + 1), min(position, run_len - gram) + 1):
            off = run_start + start
            hits = other_index.get(wb[2 * off:2 * (off + gram)])
            if hits is None:
                continue
            delta = position - start
            if type(hits) is int:
                aligned.add(hits + delta)
            else:
                for other_flat in hits:
                    aligned.add(other_flat + delta)
        regions = []
        words = self._words
        other_words = other._words
        other_offsets = other._offsets
        other_starts = other.starts
        for other_flat in aligned:
            other_number = bisect.bisect_right(other_offsets, other_flat) - 1
            o_start = other_offsets[other_number]
            o_end = other_offsets[other_number + 1]
            o_pos = other_flat - o_start
            o_len = o_end - o_start
            left = 0
            while (position - left > 0 and o_pos - left > 0
                   and words[run_start + position - left - 1] == other_words[o_start + o_pos - left - 1]):
                left += 1
            right = 0
            while (position + right + 1 < run_len and o_pos + right + 1 < o_len
                   and words[run_start + position + right + 1] == other_words[o_start + o_pos + right + 1]):
                right += 1
            size = left + right + 1
            p_start = run_start + position - left
            pattern = wb[2 * p_start:2 * (p_start + size)]
            regions.append(Region(
                self.starts[number] + 2 * (position - left),
                other_starts[other_number] + 2 * (o_pos - left),
                size, left, len(self.find(pattern)), len(other.find(pattern))))
        return sorted(regions, key=lambda region: (-region.words, region.match))

    def aligned(self, site, other):
        """The region that aligns `site` with one instruction of `other`, or None
        when no region matches or another region of the site is as long."""
        regions = self.align(site, other)
        if not regions or not regions[0].unique:
            return None
        if len(regions) > 1 and regions[1].words == regions[0].words:
            return None
        return regions[0]


def _cache_key(layout, root, gram):
    from kb import fingerprint

    plan = l0.census(layout.id, root)
    base = repo.L0 / layout.id
    image = repo.images(root)[layout.image]
    names = ("function_signatures.csv", "function_references.csv",
             l0_store.body_filename(root / base),
             *(l0.Census.file(kernel) for kernel in plan.kernels))
    paths = (image.path.relative_to(root), Path(plan.interp), *(base / name for name in names))
    hashes = fingerprint.Hashes(root)
    pairs = [(path.as_posix(), hashes.of(path.as_posix())) for path in paths]
    pairs.extend((name, fingerprint.blob((PACKAGE / name).read_bytes())) for name in SOURCES)
    hashes.save()
    return fingerprint.digest([*pairs, ("words", str(gram)), ("image", image.sha256),
                               ("code_format", "v2")])


def _attach_runtime(found, layout, root):
    if isinstance(found, Code):
        if found._bodies is None and found._root is None:
            found._root = root
        if found._data is None and found._image_path is None:
            found._image_path = repo.images(root)[layout.image].path
    return found


def code(layout_id, root=repo.ROOT):
    """The `Code` of a layout, from the cache when its key holds."""
    return _code(layout_id, root)


@lru_cache(maxsize=16)
def _code(layout_id, root):
    layout = repo.layout(layout_id, root)
    if not repo.has_l0(layout):
        raise repo.KbError(f"layout {layout_id!r} has no L0 export", code=5)
    gram = words_setting(repo.config(root))
    key = _cache_key(layout, root, gram)
    path = root / CACHE / f"{layout_id}.pickle"
    # Pause automatic collection while the index allocates. Restore the
    # caller's mode after successful and failed loads.
    from kb import lock
    collecting = gc.isenabled()
    gc.disable()
    try:
        cached = repo.load_cache(path, key)
        if cached is not None:
            return _attach_runtime(cached, layout, root)
        with lock.cache_lock(path):
            cached = repo.load_cache(path, key)
            if cached is not None:
                return _attach_runtime(cached, layout, root)
            found = Code.load(layout_id, root, gram)
            repo.save_cache(path, key, found)
            return _attach_runtime(found, layout, root)
    finally:
        if collecting:
            gc.enable()
        else:
            gc.disable()


def l0_digest(layout_id, root=repo.ROOT):
    """Identity of exported layout data, independent of preparation inputs.

    Hash the actual normalized files, not their manifest's claimed hashes.
    The L0 check separately validates the manifest and preparation contract.
    """
    directory = repo.L0 / layout_id
    path = directory / l0.MANIFEST
    record_input(root, path.as_posix())
    manifest = tomllib.loads((root / path).read_text(encoding="utf-8"))
    files = {}
    for name in sorted(manifest["files"]):
        if Path(name).name != name or name in (".", ".."):
            raise repo.KbError(f"L0 {layout_id}: invalid export filename {name!r}")
        path = directory / name
        record_input(root, path.as_posix())
        files[name] = repo.sha256_file(root / path)
    identity = {key: manifest[key] for key in ("layout", "image", "image_sha256")}
    identity["files"] = files
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(b"kb-l0-data-v1\n" + encoded).hexdigest()[:16]


def search_digest(layout_id, root=repo.ROOT):
    """Manifest identity shared by recorded searches and graph layout nodes."""
    path = repo.L0 / layout_id / l0.MANIFEST
    if not (root / path).is_file() and (root / repo.HOMOLOGY).is_file():
        layout = repo.layout(layout_id, root)
        if not repo.has_l0(layout):
            return repo.images(root)[layout.image].sha256[:16]
    record_input(root, path.as_posix())
    return repo.sha256_file(root / path)[:16]


def location(text):
    """(layout, address) of a location `<layout>:<address>`, or None."""
    if not isinstance(text, str) or ":" not in text:
        return None
    layout, _, address = text.partition(":")
    try:
        return layout, int(address, 16)
    except ValueError:
        return None


def _int(value):
    try:
        return int(str(value), 0) if str(value).startswith("0x") else int(str(value))
    except ValueError:
        return None


def storage_size(symbol):
    """Bytes of the storage of a data symbol from its geometry, or None."""
    meaning = symbol.meaning
    props = {**(meaning.props if meaning else {}), **symbol.props}
    width = STORAGE_BYTES.get(props.get("storage"))
    if width is None and props.get("width"):
        width = max(1, int(props["width"]) // 8)
    if width is None:
        return None
    if symbol.kind == "axis":
        return width * int(props["points"]) if props.get("points") else None
    if symbol.kind == "tbl":
        return width * int(props.get("cols") or 1) * int(props.get("rows") or 1)
    if symbol.kind == "const":
        return width * int(props.get("count") or 1)
    return width


@lru_cache(maxsize=64)
def _image(path):
    return path.read_bytes()


def layout_image_bytes(model, layout):
    """Bytes of the canonical ROM image of `layout` without loading `Code`."""
    info = model.layouts.get(layout) or repo.layout(layout, model.root)
    return _image(repo.images(model.root)[info.image].path)


def images(model, layout, only=None):
    """[(ROM key, bytes)] of every image of a layout, or of those of `only`."""
    catalog = repo.images(model.root)
    return [(rom, _image(catalog[rom].path)) for rom in model.layouts[layout].images
            if not only or rom in only]


def _images_of(ctx, layout):
    """The images of a layout that the symbol applies to."""
    only = ctx.symbol.props.get("images") if layout == ctx.symbol.layout else None
    return images(ctx.model, layout, only)


# Verification of one evidence item.

@dataclass
class Context:
    """An evidence item of `symbol`: `at` and `to` as (layout, address), and
    `other`, the symbol of the same meaning that `to` names or whose layout
    `to` locates; `named` when `to` is a reference."""

    model: object
    symbol: object
    item: dict
    at: tuple | None = None
    to: tuple | None = None
    other: object = None
    named: bool = False

    @property
    def minimum(self):
        return words_setting(self.model.config)

    def code(self, which):
        return code((self.at if which == "at" else self.to)[0], self.model.root)


def context(model, symbol, item):
    found = Context(model, symbol, item, location(item.get("at")))
    target = item.get("to")
    if isinstance(target, SymbolKey):
        found.named = True
        found.to = (target.layout, target.address)
        found.other = model.symbols.get(target)
    else:
        found.to = location(target)
        if found.to is not None and symbol.meaning is not None:
            found.other = symbol.meaning.symbols.get(found.to[0])
    return found


def archived(item):
    """Whether an evidence locator explicitly names a historical Git tag."""
    found = False
    for key in ("path", "key"):
        found |= evidence_ref.parse(item.get(key)) is not None
    return found


def passive(item):
    """Whether an item supplies no executable or structural dependency proof."""
    try:
        historical = archived(item)
    except ValueError:
        return True
    return (historical or item.get("kind") == "indirect" and item.get("mode") != "base"
            or item.get("kind") == "test" and item.get("supports") not in vocab.SUPPORTS)


def _freeze_value(value):
    if isinstance(value, dict):
        return tuple(sorted((k, _freeze_value(v)) for k, v in value.items()))
    if isinstance(value, list):
        return tuple(_freeze_value(v) for v in value)
    return value


@contextmanager
def verification_cache(model):
    """Reuse read-only evidence verifications and grounding across checks of one model."""
    stash = getattr(model, "stash", None)
    if not isinstance(stash, dict) or "_verify_cache" in stash:
        yield
        return
    stash["_verify_cache"] = {}
    stash["_grounding_cache"] = {}
    try:
        yield
    finally:
        stash.pop("_verify_cache", None)
        stash.pop("_grounding_cache", None)


def _verify_uncached(model, symbol, item):
    try:
        if archived(item):
            return None
    except ValueError as error:
        return str(error)
    check = VERIFIERS.get(item.get("kind"))
    if check is None:
        return None
    found = context(model, symbol, item)
    required, _ = vocab.EVIDENCE_KINDS[item["kind"]]
    absent = [key for key in required if item.get(key) in (None, "")]
    if absent:
        return f"lacks {', '.join(absent)}"
    return check(found)


def verify(model, symbol, item):
    """None when the evidence item holds on L0 and the images, else what
    fails. Kinds that L0 and the images do not decide hold here."""
    stash = getattr(model, "stash", None)
    cache = stash.get("_verify_cache") if isinstance(stash, dict) else None
    if cache is None:
        return _verify_uncached(model, symbol, item)
    cache_key = (symbol.key, _freeze_value(item))
    cached = cache.get(cache_key)
    if cached is not None:
        result, read_paths = cached
        READ.update(read_paths)
        return result
    previous = set(READ)
    READ.clear()
    try:
        result = _verify_uncached(model, symbol, item)
        added = frozenset(READ)
    finally:
        READ.update(previous)
    cache[cache_key] = (result, added)
    return result


def verify_status(model, layout, item):
    """None when an evidence item of a status on `layout` holds on L0 and the
    images, else what fails: an `l0` item places an instruction of the L0 of
    the layout at `at`, and a `rom-bytes` item finds `value` at `at` in every
    image of the layout. Other kinds hold here."""
    try:
        if archived(item):
            return None
    except ValueError as error:
        return str(error)
    kind = item.get("kind")
    if kind not in ("l0", "rom-bytes") or "legacy" in item:
        return None
    required, _ = vocab.EVIDENCE_KINDS[kind]
    absent = [key for key in required if item.get(key) in (None, "")]
    if absent:
        return f"lacks {', '.join(absent)}"
    at = location(item["at"])
    if at is None:
        return "`at` is no location"
    if at[0] != layout:
        return f"`at` lies on {at[0]}, not on {layout}"
    if kind == "l0":
        if not repo.has_l0(model.layouts.get(layout)):
            return f"layout {layout} has no L0 export"
        if at[1] in sites.owners(layout, model.root):
            return None
        return f"L0 of {layout} holds no instruction at {at[1]:08x}"
    try:
        expected = _hex_bytes(item["value"])
    except ValueError:
        return f"value {item['value']!r} is no hexadecimal byte string"
    for rom, data in images(model, layout):
        found = data[at[1]:at[1] + len(expected)]
        if found != expected:
            return f"{rom} holds {found.hex()} at {at[1]:08x}, not {expected.hex()}"
    return None


def _own(ctx):
    if ctx.at is None:
        return "`at` is no location"
    if ctx.at[0] != ctx.symbol.layout:
        return f"`at` lies on {ctx.at[0]}, not on the layout of the symbol"
    return None


def _counterpart(ctx):
    if ctx.to is None:
        return "`to` is neither a reference nor a location"
    if ctx.other is None:
        return "`to` names no symbol of the meaning"
    if ctx.other.meaning is not ctx.symbol.meaning:
        return f"`to` names {ctx.other.key.key}, a symbol of another meaning"
    if ctx.other.layout == ctx.symbol.layout:
        return "`to` names a symbol of the same layout"
    return None


def _compared(ctx):
    """Failures of an item that compares the location `at` of the symbol's
    layout with a location `to` of the counterpart's layout."""
    failure = _own(ctx) or _counterpart(ctx)
    if failure is None and ctx.named:
        failure = "`to` names a symbol; this kind compares locations"
    return failure


def _span(symbol):
    return 1 if symbol.kind == "fn" else storage_size(symbol) or 1


def _owned_data(model, symbol):
    """Data whose evidence the files own."""
    return symbol.kind in {"tbl", "axis", "const"} and store.owns(model, symbol)


def _image_reference(ctx, address, own_pool=False):
    """An exact aligned pointer word, or a constant's own PC-relative pool slot."""
    layout, site = ctx.at
    image = repo.images(ctx.model.root)[repo.layout(layout, ctx.model.root).image]
    data = _image(image.path)
    if 0 <= site and site % 4 == 0 and site + 4 <= len(data):
        if int.from_bytes(data[site:site + 4], "big") == address:
            return True
    if (own_pool and site in sites.owners(layout, ctx.model.root)
            and 0 <= site and site + 2 <= len(data)):
        insn = sh2.decode(derive._word(data, site), site)
        if insn.value and insn.value[0] == "pool":
            _, pool, size = insn.value
            return pool == address and pool + size <= len(data)
    return False


def _requires_l0(ctx, *layouts):
    for layout in layouts:
        if not repo.has_l0(ctx.model.layouts.get(layout)):
            return f"layout {layout} has no L0 export"
    return None


def _verify_l0(ctx):
    failure = _own(ctx)
    if failure:
        return failure
    layout, site = ctx.at
    failure = _requires_l0(ctx, layout)
    if failure:
        return failure
    symbol, root = ctx.symbol, ctx.model.root
    exact = _owned_data(ctx.model, symbol)
    found = sites.references(layout, root, effective=exact).get(site, ())
    span = 1 if exact else _span(symbol)
    if any(symbol.address <= address < symbol.address + span for address in found):
        return None
    if exact and _image_reference(ctx, symbol.address, symbol.kind == "const"):
        return None
    if symbol.kind == "fn" and symbol.address in sites.owners(layout, root).get(site, ()):
        return None
    return f"L0 of {layout} holds no reference to {symbol.address:08x} at {site:08x}"


def _verify_l0_context(ctx):
    """Reproduce a reviewed ledger site's explicit structured footprint.

    The footprint describes a code relationship and supplies no physical
    unit or conversion. Its recorded classification must hold on current L0.
    """
    failure = _own(ctx)
    if failure:
        return failure
    failure = _requires_l0(ctx, ctx.at[0])
    if failure:
        return failure
    footprint = ctx.item.get("value")
    if (not isinstance(footprint, dict) or "span" not in footprint
            or set(footprint) - {"span", "named"}):
        return "value is not a site footprint with span and named addresses"
    span, named = footprint["span"], footprint.get("named", [])
    if isinstance(span, bool) or not isinstance(span, int) or span < 1:
        return "the site footprint has no positive storage span"
    maximum = (storage_size(ctx.symbol) or 1) if ctx.symbol.kind == "tbl" else 1
    if span > maximum:
        return "the site footprint exceeds the symbol's storage span"
    if not isinstance(named, list) or any(not isinstance(address, str)
                                         or not vocab.ADDRESS.fullmatch(address)
                                         for address in named):
        return "the site footprint names no list of addresses"
    layout, site = ctx.at
    found = sites.classify(site, ctx.symbol.address, span,
                           {int(address, 16) for address in named},
                           sites.references(layout, ctx.model.root),
                           sites.owners(layout, ctx.model.root),
                           layout_image_bytes(ctx.model, layout),
                           sites.linkers(layout, ctx.model.root))
    if found != ctx.item.get("key") or found is None:
        return f"L0 reproduces {found or 'no relation'}, not {ctx.item.get('key')}"
    return None


def _hex_bytes(value):
    text = str(value).strip().lower().removeprefix("0x")
    return bytes.fromhex(("0" if len(text) % 2 else "") + text)


def _verify_rom_bytes(ctx):
    if ctx.at is None:
        return "`at` is no location"
    layout, address = ctx.at
    if layout not in ctx.model.layouts:
        return f"`at` names the unknown layout {layout}"
    try:
        expected = _hex_bytes(ctx.item["value"])
    except ValueError:
        return f"value {ctx.item['value']!r} is no hexadecimal byte string"
    for rom, data in _images_of(ctx, layout):
        found = data[address:address + len(expected)]
        if found != expected:
            return f"{rom} holds {found.hex()} at {address:08x}, not {expected.hex()}"
    return None


def _verify_did_table(ctx):
    failure = _own(ctx)
    if failure:
        return failure
    layout, address = ctx.at
    words = str(ctx.item["value"]).split()
    for rom, data in _images_of(ctx, layout):
        found = [f"{derive._long(data, address + 4 * index):08x}" for index in range(len(words))]
        if found != words:
            return f"{rom} holds {' '.join(found)} at {address:08x}, not {' '.join(words)}"
    return None


def _relation(ctx, here, there):
    """Whether the instructions `here` of the `at` layout and `there` of the
    `to` layout relate the symbol and its counterpart in the same way."""
    at_code, to_code = ctx.code("at"), ctx.code("to")
    symbol, other = ctx.symbol, ctx.other
    if (symbol.kind == "fn" and at_code.owner.get(here) == symbol.address
            and to_code.owner.get(there) == other.address):
        return True
    relations = {relation for address, relation in to_code.touches(there)
                 if address == other.address}
    return any(address == symbol.address and relation in relations
               for address, relation in at_code.touches(here))


def _functions(ctx):
    """The L0 functions at `at` and at `to`, or a failure."""
    here = ctx.code("at").functions.get(ctx.at[1])
    there = ctx.code("to").functions.get(ctx.to[1])
    if here is None:
        return None, f"{ctx.at[0]}:{ctx.at[1]:08x} is no function of L0"
    if there is None:
        return None, f"{ctx.to[0]}:{ctx.to[1]:08x} is no function of L0"
    return (here, there), None


def _stated_count(ctx, count):
    stated = _int(ctx.item.get("count"))
    if stated != count:
        return f"count {ctx.item.get('count')}; the layouts give {count}"
    return None


def _verify_function_match(ctx):
    failure = _own(ctx) or _counterpart(ctx)
    if failure:
        return failure
    failure = _requires_l0(ctx, ctx.at[0], ctx.to[0])
    if failure:
        return failure
    kind = ctx.item["value"]
    if kind not in HASHES:
        return f"hash class {kind!r}; the classes are {', '.join(HASHES)}"
    pair, failure = _functions(ctx)
    if failure:
        return failure
    here, there = pair
    index = HASHES.index(kind)
    if here.hashes[index] != there.hashes[index]:
        return f"the {kind} hashes of {ctx.at[1]:08x} and {ctx.to[1]:08x} differ"
    count = (ctx.code("at").hashed[kind][here.hashes[index]]
             * ctx.code("to").hashed[kind][there.hashes[index]])
    failure = _stated_count(ctx, count)
    if failure:
        return failure
    if ctx.symbol.kind == "fn":
        if (here.entry, there.entry) != (ctx.symbol.address, ctx.other.address):
            return "the functions are not the symbol and its counterpart"
        return None
    if here.instructions != there.instructions:
        return "the functions differ in length"
    first, second = ctx.code("at").bodies[here.entry], ctx.code("to").bodies[there.entry]
    if not any(_relation(ctx, a, b) for a, b in zip(first, second)):
        return "no instruction pair at one ordinal relates the symbol and its counterpart"
    return None


def _rom_range(data, address, size):
    """Whether a positive range lies wholly inside a ROM image."""
    return size > 0 and address >= 0 and address + size <= len(data)


def _verify_byte_identical(ctx):
    failure = _own(ctx) or _counterpart(ctx)
    if failure:
        return failure
    digest = ctx.item["sha256"]
    if ctx.symbol.kind == "fn":
        if (ctx.at[1], ctx.to[1]) != (ctx.symbol.address, ctx.other.address):
            return "the functions are not the symbol and its counterpart"
        at_l0 = repo.has_l0(ctx.model.layouts.get(ctx.at[0]))
        to_l0 = repo.has_l0(ctx.model.layouts.get(ctx.to[0]))
        if not to_l0:
            failure = _requires_l0(ctx, ctx.to[0])
            if failure:
                return failure
        if at_l0:
            functions = []
            for layout, address in (ctx.at, ctx.to):
                signature = repo.signatures(layout, ctx.model.root).get(address)
                if signature is None:
                    return f"{layout}:{address:08x} is no function of L0"
                functions.append(signature)
            spans = [(ctx.at, functions[0][0]), (ctx.to, functions[1][0])]
        else:
            donor_sig = repo.signatures(ctx.to[0], ctx.model.root).get(ctx.to[1])
            if donor_sig is None:
                return f"{ctx.to[0]}:{ctx.to[1]:08x} is no function of L0"
            functions = [donor_sig]
            spans = [(ctx.at, donor_sig[0]), (ctx.to, donor_sig[0])]
    else:
        if (ctx.at[1], ctx.to[1]) != (ctx.symbol.address, ctx.other.address):
            return "the ranges do not start at the symbol and its counterpart"
        size = storage_size(ctx.symbol)
        if size is None:
            return "the symbol states no storage size"
        if storage_size(ctx.other) != size:
            return "the symbol and its counterpart have different storage sizes"
        spans = [(ctx.at, size), (ctx.to, size)]
    compared = []
    for (layout, address), size in spans:
        if size < 1:
            return f"the range {layout}:{address:08x} has no positive byte size"
        selected = _images_of(ctx, layout)
        if not selected:
            return f"{layout} has no applicable ROM image for the byte comparison"
        compared.extend((layout, address, size, rom, data) for rom, data in selected)
    for layout, address, size, rom, data in compared:
        if not _rom_range(data, address, size):
            hint = ("; RAM identity requires reviewed access/address evidence"
                    if ctx.symbol.kind == "ram" else "")
            return (f"the {size}-byte range {layout}:{address:08x} is outside "
                    f"the {len(data)}-byte ROM image {rom}{hint}")
    if ctx.symbol.kind == "fn":
        if any(signature[1] != digest for signature in functions):
            return "the exact bytes of the functions differ from sha256"
        if repo.has_l0(ctx.model.layouts.get(ctx.at[0])):
            return None
    for _, address, size, rom, data in compared:
        if hashlib.sha256(data[address:address + size]).hexdigest() != digest:
            return f"the {size} bytes of {rom} at {address:08x} differ from sha256"
    return None


def _verify_masked_match(ctx):
    failure = _compared(ctx)
    if failure:
        return failure
    raw_value = ctx.item["value"]
    use_shape = False
    target_size_override = None
    match_offset = 0
    if isinstance(raw_value, dict):
        extra = sorted(set(raw_value) - {"words", "shape", "size", "offset"})
        if extra:
            return f"masked-match value has unknown keys {', '.join(extra)}"
        words = _int(raw_value.get("words"))
        use_shape = raw_value.get("shape", False)
        if not isinstance(use_shape, bool):
            return f"masked-match shape {use_shape!r} is not boolean"
        if "size" in raw_value:
            target_size_override = _int(raw_value["size"])
            if target_size_override is None or target_size_override <= 0 or target_size_override % 2 or target_size_override > 4096:
                return f"masked-match size {raw_value['size']!r} is invalid"
        if "offset" in raw_value:
            match_offset = _int(raw_value["offset"])
            if match_offset is None or match_offset < 0 or match_offset % 2:
                return f"masked-match offset {raw_value['offset']!r} is invalid"
    else:
        words = _int(raw_value)
    if words is None or words < ctx.minimum:
        return f"{ctx.item['value']} words; a match needs {ctx.minimum}"
    at_l0 = repo.has_l0(ctx.model.layouts.get(ctx.at[0]))
    if at_l0:
        if isinstance(raw_value, dict):
            return "L0 masked-match requires an integer word count"
        failure = _requires_l0(ctx, ctx.at[0], ctx.to[0])
        if failure:
            return failure
        at_code, to_code = ctx.code("at"), ctx.code("to")
        pattern = at_code.pattern(ctx.at[1], words)
        if pattern is None or pattern != to_code.pattern(ctx.to[1], words):
            return f"the {words} masked words at {ctx.at[1]:08x} and {ctx.to[1]:08x} differ"
        failure = _stated_count(ctx, len(at_code.find(pattern)) * len(to_code.find(pattern)))
        if failure:
            return failure
        if not any(_relation(ctx, ctx.at[1] + 2 * offset, ctx.to[1] + 2 * offset)
                   for offset in range(words)):
            return "no aligned instruction relates the symbol and its counterpart"
        return None
    if ctx.symbol.kind != "fn":
        return _requires_l0(ctx, ctx.at[0], ctx.to[0])
    failure = _requires_l0(ctx, ctx.to[0])
    if failure:
        return failure
    if (ctx.at[1], ctx.to[1]) != (ctx.symbol.address, ctx.other.address):
        return "the functions are not the symbol and its counterpart"
    if ctx.at[1] % 2:
        return "at must be a 2-byte aligned instruction address"
    donor_sig = repo.signatures(ctx.to[0], ctx.model.root).get(ctx.to[1])
    if donor_sig is None:
        return f"{ctx.to[0]}:{ctx.to[1]:08x} is no function of L0"
    donor_size = donor_sig[0]
    target_size = target_size_override if target_size_override is not None else donor_size
    if match_offset + 2 * words > min(donor_size, target_size):
        return f"{words} words at offset {match_offset} exceed function size ({donor_size}/{target_size})"
    donor_images = _images_of(ctx, ctx.to[0])
    if not donor_images:
        return f"{ctx.to[0]} has no applicable ROM image for masked-match verification"
    selected = _images_of(ctx, ctx.at[0])
    if not selected:
        return f"{ctx.at[0]} has no applicable ROM image for masked-match verification"
    mask_fn = shape if use_shape else masked
    donor_rom, donor_data = donor_images[0]
    if not _rom_range(donor_data, ctx.to[1], donor_size):
        return f"the {donor_size}-byte range {ctx.to[0]}:{ctx.to[1]:08x} is outside {donor_rom}"
    pattern = tuple(mask_fn(derive._word(donor_data, ctx.to[1] + match_offset + 2 * offset)) for offset in range(words))
    for other_rom, other_data in donor_images[1:]:
        if not _rom_range(other_data, ctx.to[1], donor_size):
            return f"the {donor_size}-byte range {ctx.to[0]}:{ctx.to[1]:08x} is outside {other_rom}"
        other_pat = tuple(mask_fn(derive._word(other_data, ctx.to[1] + match_offset + 2 * offset)) for offset in range(words))
        if other_pat != pattern:
            return f"{other_rom}: the {words} masked words at {ctx.to[1]:08x} disagree with {donor_rom}"
    donor_matches = _count_donor_pattern_matches(
        ctx.to[0], ctx.model.root, donor_rom, donor_data, pattern, words, use_shape,
        ctx.model.layouts[ctx.to[0]].image)
    failure = _stated_count(ctx, donor_matches)
    if failure:
        return failure
    digest = ctx.item.get("sha256")
    if target_size_override is not None and digest is None:
        return "masked-match with size override requires sha256"
    for rom, data in selected:
        if not _rom_range(data, ctx.at[1], target_size):
            return f"the {target_size}-byte range {ctx.at[0]}:{ctx.at[1]:08x} is outside {rom}"
        found = tuple(mask_fn(derive._word(data, ctx.at[1] + match_offset + 2 * offset)) for offset in range(words))
        if found != pattern:
            return f"{rom}: the {words} masked words at {ctx.at[1]:08x} and {ctx.to[1]:08x} differ"
        if digest is not None:
            actual = hashlib.sha256(data[ctx.at[1]:ctx.at[1] + target_size]).hexdigest()
            if actual != digest:
                return f"the {target_size} bytes of {rom} at {ctx.at[1]:08x} differ from sha256"
    return None


def homologous(model, layout, entry, other_layout, other_entry):
    """Functions of one `fn` meaning, or a pair whose hash of some class is
    unique on both layouts."""
    here = model.symbols.get(SymbolKey(layout, "fn", entry))
    there = model.symbols.get(SymbolKey(other_layout, "fn", other_entry))
    if here is not None and there is not None and here.meaning is there.meaning:
        return True
    left, right = code(layout, model.root), code(other_layout, model.root)
    first, second = left.functions.get(entry), right.functions.get(other_entry)
    if first is None or second is None:
        return False
    return any(first.hashes[index] == second.hashes[index]
               and left.hashed[name][first.hashes[index]] == 1
               and right.hashed[name][second.hashes[index]] == 1
               for index, name in enumerate(HASHES))


def _verify_literal_pool(ctx):
    failure = _compared(ctx)
    if failure:
        return failure
    failure = _requires_l0(ctx, ctx.at[0], ctx.to[0])
    if failure:
        return failure
    at_code, to_code = ctx.code("at"), ctx.code("to")
    value = _int("0x" + str(ctx.item["value"]).lower().removeprefix("0x"))
    here = derive._long(at_code.data, ctx.at[1])
    there = derive._long(to_code.data, ctx.to[1])
    if here != value:
        return f"the literal at {ctx.at[1]:08x} is {here:08x}, not {ctx.item['value']}"
    if (here, there) != (ctx.symbol.address, ctx.other.address):
        return "the literals are not the addresses of the symbol and its counterpart"
    for site in sorted(at_code.pooled.get(ctx.at[1], ())):
        region = at_code.aligned(site, to_code)
        if region is not None and to_code.literals.get(region.site, (None,))[0] == ctx.to[1]:
            return None
        place = at_code.ordinal(site)
        for other_site in sorted(to_code.pooled.get(ctx.to[1], ())):
            other_place = to_code.ordinal(other_site)
            if (place and other_place and place[1] == other_place[1]
                    and homologous(ctx.model, ctx.at[0], place[0], ctx.to[0], other_place[0])):
                return None
    return "no load of the pool at `at` aligns with a load of the pool at `to`"


def _verify_call_ordinal(ctx):
    failure = _compared(ctx)
    if failure:
        return failure
    failure = _requires_l0(ctx, ctx.at[0], ctx.to[0])
    if failure:
        return failure
    at_code, to_code = ctx.code("at"), ctx.code("to")
    here, there = at_code.call_ordinal(ctx.at[1]), to_code.call_ordinal(ctx.to[1])
    if here is None or there is None:
        return "`at` and `to` are not both calls of L0 functions"
    ordinal = _int(ctx.item["value"])
    if (here[1], there[1]) != (ordinal, ordinal):
        return (f"the calls are the calls {here[1]} and {there[1]} of their functions, "
                f"not {ctx.item['value']}")
    if not homologous(ctx.model, ctx.at[0], here[0], ctx.to[0], there[0]):
        return "the calling functions are neither one meaning nor a unique hash pair"
    mine = {relation for address, relation in at_code.touches(ctx.at[1])
            if address == ctx.symbol.address}
    if not mine:
        return f"the call at `at` does not relate {ctx.symbol.address:08x}"
    candidates = {address for address, relation in to_code.touches(ctx.to[1])
                  if relation in mine}
    if ctx.other.address not in candidates:
        return f"the call at `to` does not relate {ctx.other.address:08x} in the same way"
    return _stated_count(ctx, len(candidates))


def interp_entry(model, symbol):
    """(kernel, entry) of the `[interp]` of a function on its layout: the
    symbol of the kernel meaning there and the address of the kernel entry, or
    None."""
    table = symbol.value("interp")
    held = model.symbols.get(table.get("kernel")) if isinstance(table, dict) else None
    kernel = (held.meaning.symbols.get(symbol.layout)
              if held is not None and held.meaning is not None else None)
    if kernel is None:
        return None
    return kernel, kernel.address + (table.get("offset") or 0)


def kernel_calls(model, symbol, entry):
    """The instructions of the L0 body of a function that reference `entry`."""
    references = sites.references(symbol.layout, model.root)
    return [site for site in sites.bodies(symbol.layout, model.root).get(symbol.address, ())
            if entry in references.get(site, ())]


def _calls_kernel(model, symbol):
    """None when a wrapper is its own kernel or its L0 body references the
    kernel entry of its `[interp]`, else what fails."""
    found = interp_entry(model, symbol)
    if found is None:
        return f"the [interp] of {symbol.key.key} names no kernel on {symbol.layout}"
    kernel, entry = found
    if kernel is symbol or kernel_calls(model, symbol, entry):
        return None
    return f"L0 of {symbol.layout} holds no call of {entry:08x} in {symbol.address:08x}"


_WRAPPERS = weakref.WeakKeyDictionary()


def _wrappers(model):
    """{id of a kernel meaning: the meanings whose `[interp]` names it}."""
    found = _WRAPPERS.get(model)
    if found is None:
        found = defaultdict(list)
        for meaning in model.meanings:
            tables = [meaning.props.get("interp")]
            tables += [symbol.props.get("interp") for symbol in meaning.symbols.values()]
            kernels = {id(held.meaning) for held in (
                model.symbols.get(table.get("kernel")) for table in tables
                if isinstance(table, dict)) if held is not None and held.meaning is not None}
            for kernel in kernels:
                found[kernel].append(meaning)
        _WRAPPERS[model] = found
    return found


def _verify_interp_contract(ctx):
    failure = _counterpart(ctx)
    if failure:
        return failure
    failure = _requires_l0(ctx, ctx.symbol.layout, ctx.other.layout)
    if failure:
        return failure
    if ctx.symbol.kind != "fn":
        return "interp-contract evidence relates two functions"
    model, symbol, other = ctx.model, ctx.symbol, ctx.other
    if not ctx.named and ctx.to[1] != other.address:
        return f"`to` locates {ctx.to[1]:08x}, not {other.key.key}"
    key = _int("0x" + str(ctx.item["key"]).lower().removeprefix("0x"))
    mine, theirs = symbol.value("interp") or {}, other.value("interp") or {}
    if mine or theirs:
        if key != other.address:
            return f"key {ctx.item['key']} is not the address of {other.key.key}"
        differ = [name for name in CONTRACT_KEYS if mine.get(name) != theirs.get(name)]
        if differ:
            return f"the interpolation contracts differ in {', '.join(differ)}"
        return _calls_kernel(model, symbol) or _calls_kernel(model, other)
    for wrapper in _wrappers(model).get(id(symbol.meaning), ()):
        here, there = wrapper.symbols.get(symbol.layout), wrapper.symbols.get(other.layout)
        if here is None or there is None:
            continue
        mine, theirs = interp_entry(model, here), interp_entry(model, there)
        if (mine is not None and theirs is not None and mine[0] is symbol
                and theirs[0] is other and theirs[1] == key
                and _calls_kernel(model, here) is None and _calls_kernel(model, there) is None):
            return None
    return (f"no wrapper of one meaning on {symbol.layout} and {other.layout} calls the kernel "
            f"entry {ctx.item['key']} of {other.key.key}")


def mcu_manual(model, key):
    """Whether a `manual` key cites the hardware manual of the MCU: it starts
    with a prefix of `[manual] mcu` of tools/kb/config.toml."""
    prefixes = tuple(model.config.get("manual", {}).get("mcu", ()))
    return bool(prefixes) and str(key or "").startswith(prefixes)


def _verify_indirect(ctx):
    """A `base` item: the instruction or pool literal at `at` references the
    base, the address of the symbol minus `value`. Other modes hold here."""
    if ctx.item["mode"] != "base":
        return None
    failure = _own(ctx)
    if failure:
        return failure
    offset = _int(ctx.item.get("value"))
    if offset is None:
        return "a base item states the offset of the symbol from its base as `value`"
    layout, site = ctx.at
    failure = _requires_l0(ctx, layout)
    if failure:
        return failure
    base = (ctx.symbol.address - offset) & sh2.MASK
    exact = _owned_data(ctx.model, ctx.symbol)
    if (base in sites.references(layout, ctx.model.root, effective=exact).get(site, ())
            or exact and _image_reference(ctx, base)):
        return None
    return f"L0 of {layout} holds no reference to the base {base:08x} at {site:08x}"


def _verify_manual(ctx):
    """A homology item: the symbol and its counterpart lie at one address, and
    the counterpart cites the same key of the hardware manual of the MCU as
    identity evidence. Identity items hold here."""
    if ctx.item.get("supports", "identity") != "homology":
        return None
    failure = _counterpart(ctx)
    if failure:
        return failure
    key = ctx.item["key"]
    if not mcu_manual(ctx.model, key):
        return f"key {key} cites no hardware manual of the MCU"
    if ctx.other.address != ctx.symbol.address:
        return (f"{ctx.other.key.key} lies at {ctx.other.address:08x}, "
                f"not at {ctx.symbol.address:08x}")
    if not any(item.get("kind") == "manual" and item.get("key") == key
               and item.get("supports", "identity") == "identity"
               for item in ctx.other.evidence):
        return f"{ctx.other.key.key} cites no {key} as identity evidence"
    return None


_TEST_FUNCTION_CACHE_ENTRIES = 128
_TEST_FUNCTION_SOURCE_BYTES = 256 << 10
_TEST_AST_PARSE = ast.parse
_TEST_AST_WALK = ast.walk


def _read_function_names(path, source, parse, walk):
    tree = parse(source.decode("utf-8"), filename=str(path))
    return frozenset(node.name for node in walk(tree)
                     if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)))


@lru_cache(maxsize=_TEST_FUNCTION_CACHE_ENTRIES)
def _functions_from_source(path, source):
    """Immutable function names bound to exact UTF-8 bytes and filename."""
    return _read_function_names(path, source, _TEST_AST_PARSE, _TEST_AST_WALK)


def _functions_of(path):
    """Read the current file; retain only bounded successful preparations."""
    source = path.read_bytes()
    parse, walk = ast.parse, ast.walk
    if (len(source) <= _TEST_FUNCTION_SOURCE_BYTES
            and parse is _TEST_AST_PARSE and walk is _TEST_AST_WALK):
        return _functions_from_source(path, source)
    return _read_function_names(path, source, parse, walk)


def _verify_test(ctx):
    """`path` is a Python file of the repository that defines the test
    function `key`."""
    record_input(ctx.model.root, str(ctx.item["path"]))
    path = ctx.model.root / str(ctx.item["path"])
    if path.suffix != ".py" or not path.is_file():
        return f"{ctx.item['path']} is no Python file of the repository"
    if ctx.item["key"] not in _functions_of(path):
        return f"{ctx.item['path']} defines no function {ctx.item['key']}"
    return None


_BIN_READER_REQUIRED = frozenset({"reader", "pool", "words"})
_BIN_READER_OPTIONAL = frozenset({"offset", "call", "wrapper", "anchor", "donor_anchor", "shape"})
_BIN_READER_MAX_SPAN = 0x2000
_BIN_READER_MAX_OFFSET = 0x1000
_BIN_READER_CALL_BACKTRACK = 48


def _bin_hex_addr(value, name, align=2):
    if not isinstance(value, str) or not vocab.ADDRESS.fullmatch(value):
        return None, f"{name} {value!r} is not an eight-digit lowercase hexadecimal address"
    addr = int(value, 16)
    if addr % align:
        return None, f"{name} {value} is not {align}-byte aligned"
    return addr, None


def _decode_pool4(data, site):
    """Decode a 32-bit PC-relative pool load at `site` -> (pool, literal, dest) or None."""
    if site < 0 or site + 2 > len(data) or site % 2:
        return None
    insn = sh2.decode(derive._word(data, site), site)
    if not (insn.value and insn.value[0] == "pool" and insn.value[2] == 4):
        return None
    pool = insn.value[1]
    if pool < 0 or pool + 4 > len(data):
        return None
    return pool, derive._long(data, pool), insn.dest


def _resolve_bin_call(data, reader, call_site):
    """Resolve `bsr disp` or `jsr @Rn` (via pool load in [reader, call_site)) directly from `.bin`."""
    if call_site < 0 or call_site + 2 > len(data) or call_site % 2:
        return None
    word = derive._word(data, call_site)
    insn = sh2.decode(word, call_site)
    if insn.flow == "call" and insn.target is not None:
        return insn.target
    if (word & 0xF0FF) == 0x400B:
        reg = (word >> 8) & 0xF
        floor = max(reader, call_site - 2 * _BIN_READER_CALL_BACKTRACK)
        for pc in range(call_site - 2, floor - 2, -2):
            prev = sh2.decode(derive._word(data, pc), pc)
            if reg in prev.writes:
                if prev.value and prev.value[0] == "pool" and prev.value[2] == 4:
                    pool = prev.value[1]
                    if 0 <= pool and pool + 4 <= len(data):
                        return derive._long(data, pool)
                return None
            if prev.flow == "return":
                return None
    return None


def _count_donor_pattern_matches(layout_id, root, donor_rom, donor_data, pattern, words, use_shape, canonical_rom):
    if (not use_shape and donor_rom == canonical_rom
            and (root / repo.CONFIG).is_file()
            and layout_id in repo.config(root).get("l0", {}).get("census", {})):
        donor_code = code(layout_id, root)
        if words >= donor_code.gram and donor_data == donor_code.data:
            donor_owners = sites.owners(layout_id, root)
            donor_bodies = sites.bodies(layout_id, root)
            matches = 0
            span_bytes = 2 * (words - 1)
            for start_addr in donor_code.find(pattern):
                end_addr = start_addr + span_bytes
                for fn in donor_owners.get(start_addr, ()):
                    body = donor_bodies[fn]
                    idx = bisect.bisect_left(body, start_addr)
                    if (idx + words - 1 < len(body) and body[idx] == start_addr
                            and body[idx + words - 1] == end_addr):
                        matches += 1
            return matches
    mask_fn = shape if use_shape else masked
    donor_matches = 0
    for body in sites.bodies(layout_id, root).values():
        if len(body) < words:
            continue
        start_addr = body[0]
        if body[-1] - start_addr == 2 * (len(body) - 1) and _rom_range(donor_data, start_addr, 2 * len(body)):
            run = tuple(mask_fn((donor_data[start_addr + 2 * i] << 8) | donor_data[start_addr + 2 * i + 1])
                        for i in range(len(body)))
            for i in range(len(run) - words + 1):
                if run[i:i + words] == pattern:
                    donor_matches += 1
        else:
            body_words = [mask_fn((donor_data[a] << 8) | donor_data[a + 1]) for a in body]
            for i in range(len(body) - words + 1):
                if body[i + words - 1] - body[i] == 2 * (words - 1) and tuple(body_words[i:i + words]) == pattern:
                    donor_matches += 1
    return donor_matches


def _masked_bin_span(data_a, site_a, min_a, data_b, site_b, min_b, max_b=None, mask_fn=masked, stop=None):
    """Contiguous masked SH-2E instruction run containing `(site_a, site_b)`."""
    len_a = len(data_a)
    limit_b = len(data_b) if max_b is None else min(len(data_b), max_b)
    if (site_a < min_a or site_a + 2 > len_a
            or site_b < min_b or site_b + 2 > limit_b):
        return 0
    if mask_fn((data_a[site_a] << 8) | data_a[site_a + 1]) != mask_fn((data_b[site_b] << 8) | data_b[site_b + 1]):
        return 0
    left = 0
    pa, pb = site_a - 2, site_b - 2
    while (pa >= min_a and pb >= min_b
           and (stop is None or left + 1 < stop)
           and mask_fn((data_a[pa] << 8) | data_a[pa + 1])
           == mask_fn((data_b[pb] << 8) | data_b[pb + 1])):
        left += 1
        pa -= 2
        pb -= 2
    right = 0
    pa, pb = site_a + 2, site_b + 2
    while (pa + 2 <= len_a and pb + 2 <= limit_b
           and (stop is None or left + right + 1 < stop)
           and mask_fn((data_a[pa] << 8) | data_a[pa + 1])
           == mask_fn((data_b[pb] << 8) | data_b[pb + 1])):
        right += 1
        pa += 2
        pb += 2
    return left + right + 1


def _verify_bin_reader(ctx):
    """Verify a compact reader/literal-pool/wrapper binding directly against stock `.bin` images."""
    failure = _compared(ctx)
    if failure:
        return failure
    spec = ctx.item.get("value")
    if not isinstance(spec, dict):
        return "value is not a bin-reader table"
    missing = sorted(_BIN_READER_REQUIRED - set(spec))
    if missing:
        return f"bin-reader value lacks {', '.join(missing)}"
    extra = sorted(set(spec) - _BIN_READER_REQUIRED - _BIN_READER_OPTIONAL)
    if extra:
        return f"bin-reader value has unknown keys {', '.join(extra)}"
    reader, err = _bin_hex_addr(spec["reader"], "reader", align=2)
    if err:
        return err
    pool, err = _bin_hex_addr(spec["pool"], "pool", align=4)
    if err:
        return err
    words = spec["words"]
    if isinstance(words, bool) or not isinstance(words, int) or words < ctx.minimum:
        return f"words {words!r}; bin-reader needs at least {ctx.minimum}"
    offset = spec.get("offset", 0)
    if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= _BIN_READER_MAX_OFFSET:
        return f"offset {offset!r} outside 0..{_BIN_READER_MAX_OFFSET}"
    if ("call" in spec) != ("wrapper" in spec):
        return "bin-reader call and wrapper must be stated together"
    call_site = wrapper = None
    if "call" in spec:
        call_site, err = _bin_hex_addr(spec["call"], "call", align=2)
        if err:
            return err
        wrapper, err = _bin_hex_addr(spec["wrapper"], "wrapper", align=2)
        if err:
            return err
    if ("anchor" in spec) != ("donor_anchor" in spec):
        return "bin-reader anchor and donor_anchor must be stated together"
    use_shape = spec.get("shape", False)
    if not isinstance(use_shape, bool):
        return f"bin-reader shape {use_shape!r} is not boolean"
    mask_fn = shape if use_shape else masked
    at_layout, at_site = ctx.at
    to_layout, to_site = ctx.to
    if at_site % 2 or to_site % 2:
        return "at and to must be 2-byte aligned instruction addresses"
    if not reader <= at_site < reader + _BIN_READER_MAX_SPAN:
        return f"at {at_site:08x} lies outside reader {reader:08x}..{reader + _BIN_READER_MAX_SPAN:08x}"
    if call_site is not None and not reader <= call_site < reader + _BIN_READER_MAX_SPAN:
        return f"call {call_site:08x} lies outside reader {reader:08x}..{reader + _BIN_READER_MAX_SPAN:08x}"
    explicit_anchor = "anchor" in spec
    if explicit_anchor:
        anchor, err = _bin_hex_addr(spec["anchor"], "anchor", align=2)
        if err:
            return err
        donor_anchor, err = _bin_hex_addr(spec["donor_anchor"], "donor_anchor", align=2)
        if err:
            return err
        if not reader <= anchor < reader + _BIN_READER_MAX_SPAN:
            return f"anchor {anchor:08x} lies outside reader {reader:08x}..{reader + _BIN_READER_MAX_SPAN:08x}"
        if abs(at_site - anchor) >= _BIN_READER_MAX_OFFSET:
            return f"anchor {anchor:08x} is too far from at {at_site:08x}"
    else:
        anchor, donor_anchor = at_site, to_site

    target_images = _images_of(ctx, at_layout)
    donor_images = _images_of(ctx, to_layout)
    if not target_images:
        return f"{at_layout} has no applicable ROM image"
    if not donor_images:
        return f"{to_layout} has no applicable ROM image"

    target_dests = set()
    for rom, data in target_images:
        if reader >= len(data):
            return f"{rom}: reader {reader:08x} lies outside image"
        decoded = _decode_pool4(data, at_site)
        if decoded is None:
            return f"{rom}: {at_site:08x} is not a 32-bit PC-relative pool load"
        found_pool, found_lit, dest = decoded
        if found_pool != pool:
            return f"{rom}: load at {at_site:08x} reads pool {found_pool:08x}, not {pool:08x}"
        effective = (found_lit + offset) & sh2.MASK
        if effective != ctx.symbol.address:
            return (f"{rom}: pool {pool:08x} holds {found_lit:08x} (+{offset:#x} = "
                    f"{effective:08x}), not {ctx.symbol.address:08x}")
        target_dests.add(dest)
        if call_site is not None:
            if wrapper >= len(data):
                return f"{rom}: wrapper {wrapper:08x} lies outside image"
            target_fn = _resolve_bin_call(data, reader, call_site)
            if target_fn != wrapper:
                shown = f"{target_fn:08x}" if target_fn is not None else "no call target"
                return f"{rom}: call at {call_site:08x} resolves to {shown}, not {wrapper:08x}"

    donor_min, donor_max = 0, None
    if repo.has_l0(ctx.model.layouts.get(to_layout)):
        owned = sites.owners(to_layout, ctx.model.root)
        to_funcs = owned.get(to_site, set())
        if not to_funcs:
            return f"L0 of {to_layout} holds no function instruction at {to_site:08x}"
        if explicit_anchor:
            common = to_funcs & owned.get(donor_anchor, set())
            if not common:
                return (f"donor_anchor {to_layout}:{donor_anchor:08x} does not share an L0 "
                        f"function with {to_layout}:{to_site:08x}")
            donor_funcs = common
        else:
            donor_funcs = to_funcs
        donor_bodies = sites.bodies(to_layout, ctx.model.root)
        donor_min = min(donor_bodies[fn][0] for fn in donor_funcs)
        donor_max = max(donor_bodies[fn][-1] for fn in donor_funcs) + 2

    for rom, donor_data in donor_images:
        src_decoded = _decode_pool4(donor_data, to_site)
        if src_decoded is None:
            return f"{rom}: donor {to_site:08x} is not a 32-bit PC-relative pool load"
        _, src_lit, src_dest = src_decoded
        src_effective = (src_lit + offset) & sh2.MASK
        if src_effective != ctx.other.address:
            return (f"{rom}: donor load at {to_site:08x} resolves {src_lit:08x} (+{offset:#x} = "
                    f"{src_effective:08x}), not {ctx.other.address:08x}")
        if not explicit_anchor and not use_shape and any(dest != src_dest for dest in target_dests):
            return f"{rom}: register mismatch between {at_layout}:{at_site:08x} and {to_layout}:{to_site:08x}"
        for target_rom, target_data in target_images:
            span = _masked_bin_span(target_data, anchor, reader, donor_data, donor_anchor, donor_min, donor_max, mask_fn=mask_fn, stop=words)
            if span < words:
                return (f"{target_rom} vs {rom}: masked homology at {anchor:08x}/{donor_anchor:08x} "
                        f"is {span} words, fewer than {words}")
    return None


VERIFIERS = {
    "l0": _verify_l0,
    "bin-reader": _verify_bin_reader,
    "l0-context": _verify_l0_context,
    "rom-bytes": _verify_rom_bytes,
    "did-table": _verify_did_table,
    "function-match": _verify_function_match,
    "byte-identical": _verify_byte_identical,
    "masked-match": _verify_masked_match,
    "literal-pool": _verify_literal_pool,
    "call-ordinal": _verify_call_ordinal,
    "interp-contract": _verify_interp_contract,
    "indirect": _verify_indirect,
    "manual": _verify_manual,
    "test": _verify_test,
}


# Grounding.

def rank(item, symbol=None, model=None, claim=None, *, origin=None):
    """The level rank that an evidence item of `symbol` grounds: its kind's
    level, `code` for `manual` identity evidence of a `reg` symbol from the
    hardware manual of the MCU, and at most `candidate` for a counted match
    whose count is not 1."""
    try:
        if archived(item):
            return -1
    except ValueError:
        return -1
    kind = item.get("kind")
    _, level = vocab.EVIDENCE_KINDS.get(kind, ((), None))
    if level is None:
        return -1
    found = vocab.LEVEL_RANK[level]
    if kind == "test":
        support = item.get("supports")
        name = getattr(claim, "name", claim)
        if (support not in vocab.SUPPORTS or symbol is None or model is None
                or name in vocab.SUPPORTS and support != name
                or verify(model, symbol, item) is not None):
            return -1
    if kind == "indirect":
        if item.get("mode") != "base":
            found = min(found, CANDIDATE)
        elif symbol is not None and model is not None and verify(model, symbol, item) is not None:
            return -1
    if (kind == "manual" and symbol is not None and symbol.kind == "reg"
            and item.get("supports", "identity") == "identity"
            and mcu_manual(model, item.get("key"))):
        found = vocab.LEVEL_RANK["code"]
    if kind in COUNTED and _int(item.get("count")) != 1:
        found = min(found, CANDIDATE)
    return found


def _complete(item):
    required, _ = vocab.EVIDENCE_KINDS.get(item.get("kind"), ((), None))
    return all(item.get(key) not in (None, "") for key in required)


def _anchor(model, symbol, failures):
    """The rank that identity evidence of the symbol's own layout grounds,
    or a `relies` link of its meaning with evidence of that layout."""
    best = -1
    for item in symbol.evidence:
        if item.get("supports", "identity") != "identity":
            continue
        if rank(item, symbol, model, "identity") <= best:
            continue
        at = location(item.get("at"))
        if at is not None and at[0] != symbol.layout:
            continue
        if not _complete(item):
            continue
        failure = verify(model, symbol, item)
        if failure is not None:
            failures.append((item, failure))
            continue
        best = rank(item, symbol, model, "identity")
    meaning = symbol.meaning
    for link in meaning.links if meaning is not None else ():
        if (link.owner is not meaning or not link.props.get("relies")
                or link.props.get("supports", "identity") != "identity"):
            continue
        for item in link.evidence:
            at = location(item.get("at"))
            if at is not None and at[0] == symbol.layout and _complete(item):
                failure = verify(model, symbol, item)
                if failure is not None:
                    failures.append((item, failure))
                else:
                    best = max(best, rank(item, symbol, model, "identity"))
    return best


def _grounding_node(model, key):
    stash = getattr(model, "stash", None)
    cache = stash.get("_grounding_cache") if isinstance(stash, dict) else None
    if cache is not None and key in cache:
        anchor_rank, node_edges, node_failures, read_paths = cache[key]
        READ.update(read_paths)
        return anchor_rank, node_edges, node_failures
    symbol = model.symbols[key]
    previous = set(READ) if cache is not None else None
    if cache is not None:
        READ.clear()
    try:
        node_failures = []
        anchor_rank = _anchor(model, symbol, node_failures)
        node_edges = []
        for item in symbol.evidence:
            if item.get("supports") != "homology":
                continue
            if item.get("kind") not in HOMOLOGY_KINDS:
                node_failures.append((item, f"{item.get('kind')} evidence supports no homology"))
                continue
            failure = verify(model, symbol, item)
            if failure is not None:
                node_failures.append((item, failure))
                continue
            other = context(model, symbol, item).other
            if other is not None and other.key != key:
                node_edges.append((other.key, rank(item, symbol, model)))
        if cache is not None:
            added = frozenset(READ)
    finally:
        if cache is not None:
            READ.update(previous)
    entry = (anchor_rank, tuple(node_edges), tuple(node_failures))
    if cache is not None:
        cache[key] = (*entry, added)
    return entry


def grounded(model, keys):
    """{symbol key: (rank, failures)} for the symbols of `keys` and every
    symbol their homology evidence reaches: the highest level rank that
    identity evidence of the symbol's own layout grounds, or homology evidence
    toward a grounded symbol, bounded by the rank of that evidence; -1 when
    nothing grounds the symbol. `failures` pairs each evidence item that does
    not verify with the reason."""
    anchors, edges, failures = {}, defaultdict(list), defaultdict(list)
    pending, seen = list(keys), set()
    while pending:
        key = pending.pop()
        if key in seen or key not in model.symbols:
            continue
        seen.add(key)
        anchor_rank, node_edges, node_failures = _grounding_node(model, key)
        anchors[key] = anchor_rank
        if node_failures:
            failures[key].extend(node_failures)
        for target_key, bound in node_edges:
            edges[key].append((target_key, bound))
            pending.append(target_key)
    level = dict(anchors)
    changed = True
    while changed:
        changed = False
        for key, targets in edges.items():
            for target, bound in targets:
                value = min(bound, level.get(target, -1))
                if value > level[key]:
                    level[key] = value
                    changed = True
    return {key: (level[key], failures[key]) for key in seen}


# Search.

@dataclass
class Candidate:
    """A candidate address with its strongest evidence item, the number of
    items that voted for it, and those items."""

    address: int
    evidence: dict
    votes: int = 0
    items: list = field(default_factory=list)


@dataclass
class Search:
    """The candidates for the counterpart of `symbol` on `layout`, by the
    evidence kind of `method`."""

    symbol: object
    layout: str
    method: str
    candidates: dict = field(default_factory=dict)

    @property
    def target(self):
        return self.symbol.key.location

    @property
    def count(self):
        return len(self.candidates)


def _function_pairs(home, other, entry):
    """{entry on `other`: hash class} of the functions whose hash equals that
    of `entry` on `home` and is unique on both layouts."""
    function = home.functions.get(entry)
    found = {}
    for index, name in enumerate(HASHES):
        if function is None or home.hashed[name][function.hashes[index]] != 1:
            continue
        for candidate, item in other.functions.items():
            if item.hashes[index] == function.hashes[index] and \
                    other.hashed[name][item.hashes[index]] == 1:
                found.setdefault(candidate, name)
    return found


def search(model, symbol, layout):
    """The counterparts of `symbol` on `layout`: for a function, the unique
    hash pairs and the functions that its aligned calls and body reach; for a
    datum, the addresses that aligned sites touch in the same way, and those
    at the same ordinal of a function whose hash pairs uniquely with one that
    touches the symbol."""
    home, other = code(symbol.layout, model.root), code(layout, model.root)
    result = Search(symbol, layout, "masked-match")
    votes, best, every = defaultdict(int), {}, defaultdict(list)

    def vote(address, item, strength):
        votes[address] += 1
        every[address].append(item)
        if address not in best or strength > best[address][0]:
            best[address] = (strength, item)

    if symbol.kind == "fn":
        for address, name in _function_pairs(home, other, symbol.address).items():
            vote(address, {"kind": "function-match", "supports": "homology",
                           "at": f"{layout}:{address:08x}", "to": symbol.key.location,
                           "count": 1, "value": name}, 1 << 20)
        seeds = [(site, "call") for site, relation in home.sites_of(symbol.address)
                 if relation == "call"]
        seeds += [(site, "body") for site in home.bodies.get(symbol.address, ())[::home.gram]]
    else:
        seeds = sorted(home.sites_of(symbol.address))
    for site, relation in sorted(seeds):
        region = home.aligned(site, other)
        if region is None:
            continue
        if relation == "body":
            found = {other.owner.get(region.site)} - {None}
        else:
            found = {address for address, kind in other.touches(region.site) if kind == relation}
        if symbol.kind == "fn":
            found &= set(other.functions)
        for address in found:
            vote(address, {"kind": "masked-match", "supports": "homology",
                           "at": f"{layout}:{region.match:08x}",
                           "to": f"{symbol.layout}:{region.start:08x}",
                           "count": region.count * region.matches, "value": region.words},
                 region.words)
    if symbol.kind != "fn":
        for site, relation in sorted(seeds):
            place = home.ordinal(site)
            if place is None:
                continue
            pairs = _function_pairs(home, other, place[0])
            for entry, name in pairs.items():
                if home.functions[place[0]].instructions != other.functions[entry].instructions:
                    continue
                mapped = other.bodies[entry][place[1]]
                for address, kind in other.touches(mapped):
                    if kind == relation:
                        vote(address, {"kind": "function-match", "supports": "homology",
                                       "at": f"{layout}:{entry:08x}",
                                       "to": f"{symbol.layout}:{place[0]:08x}",
                                       "count": 1, "value": name}, 0)
    if best and all(item["kind"] == "function-match" for _, item in best.values()):
        result.method = "function-match"
    for address, (_, item) in best.items():
        result.candidates[address] = Candidate(address, item, votes[address], every[address])
    return result


# Typing.

# The kinds that type the homology of a symbol toward its counterpart, in the
# order in which `typed` picks the item.
TYPED = ("call-ordinal", "literal-pool", "bin-reader", "masked-match", "function-match", "byte-identical")


def touching(model, symbol):
    """Sorted instructions of the symbol's layout that touch an address of its
    storage, or its entry for a function, in a relation of the matchers."""
    if not repo.has_l0(model.layouts.get(symbol.layout)):
        found = set()
        for item in symbol.evidence:
            if item.get("kind") == "bin-reader":
                place = location(item.get("at"))
                if place is not None and place[0] == symbol.layout:
                    found.add(place[1])
        return sorted(found)
    here = code(symbol.layout, model.root)
    return sorted({site for address in range(symbol.address, symbol.address + _span(symbol))
                   for site, _ in here.sites_of(address)})


@lru_cache(maxsize=16)
def _named(layout_id, root):
    """{address: places of L0 whose references name it}."""
    found = defaultdict(set)
    for site, addresses in sites.references(layout_id, root).items():
        for address in addresses:
            found[address].add(site)
    return found


def referencing(model, symbol):
    """Places of the symbol's layout whose L0 references name an address of
    its storage, or its entry for a function: the instructions in address
    order, then the pool words."""
    here = code(symbol.layout, model.root)
    named = _named(symbol.layout, model.root)
    found = {site for address in range(symbol.address, symbol.address + _span(symbol))
             for site in named.get(address, ())}
    return sorted(found, key=lambda site: (site not in here.owner, site))


def loads(model, symbol):
    """Sorted instructions of the symbol's layout that load a word of its
    storage from a literal pool."""
    here = code(symbol.layout, model.root)
    return sorted({site for address in range(symbol.address, symbol.address + _span(symbol))
                   for site in here.pooled.get(address, ())})


def vector_bases(found):
    """{site: base} of the PC-relative loads of `found`, a `Code`, whose
    register the next instruction moves into VBR."""
    bases = {}
    for site, (_, value) in found.literals.items():
        word = found.raw(site)
        if (word & 0xF000 == 0xD000 and site + 2 in found.owner
                and found.raw(site + 2) == LDC_VBR | word & 0x0F00):
            bases[site] = value
    return bases


def vector_item(model, symbol):
    """The `indirect` base item of a symbol in the vector table that VBR
    bases, at the first load of VBR; None outside the table."""
    found = code(symbol.layout, model.root)
    for site, base in sorted(vector_bases(found).items()):
        if 0 <= symbol.address - base < VECTOR_TABLE:
            return _base_item(symbol.layout, site, symbol.address - base)
    return None


def base_item(model, symbol):
    """The `indirect` base item of a symbol that no instruction of L0 touches:
    `vector_item` when the symbol lies in the vector table that VBR bases,
    else at the first instruction that touches the nearest address below the
    symbol, within `[match] base` bytes, as a literal, an access, or a census
    operand and references it in L0. None when neither holds."""
    vector = vector_item(model, symbol)
    if vector is not None:
        return vector
    layout = symbol.layout
    found = code(layout, model.root)
    references = sites.references(layout, model.root)
    limit = int(model.config.get("match", {}).get("base", DEFAULT_BASE))
    for base in range(symbol.address - 1, max(symbol.address - limit, 0) - 1, -1):
        held = sorted(site for site, relation in found.sites_of(base)
                      if relation != "call" and base in references.get(site, ()))
        if held:
            return _base_item(layout, held[0], symbol.address - base)
    return None


def _base_item(layout, site, offset):
    return {"kind": "indirect", "supports": "identity", "at": f"{layout}:{site:08x}",
            "mode": "base", "value": offset}


def _call_ordinals(model, symbol, other):
    here, there = code(symbol.layout, model.root), code(other.layout, model.root)
    for site in sorted({site for site, _ in here.sites_of(symbol.address)}):
        place = here.call_ordinal(site)
        if place is None:
            continue
        mine = {relation for address, relation in here.touches(site)
                if address == symbol.address}
        for other_site in sorted({site for site, relation in there.sites_of(other.address)
                                  if relation in mine}):
            other_place = there.call_ordinal(other_site)
            if other_place is None or other_place[1] != place[1]:
                continue
            count = len({address for address, relation in there.touches(other_site)
                         if relation in mine})
            yield {"kind": "call-ordinal", "supports": "homology",
                   "at": f"{symbol.layout}:{site:08x}", "to": f"{other.layout}:{other_site:08x}",
                   "count": count, "value": place[1]}


def _literal_pools(model, symbol, other):
    here, there = code(symbol.layout, model.root), code(other.layout, model.root)
    mine = sorted({pool for pool, value in here.literals.values() if value == symbol.address})
    theirs = sorted({pool for pool, value in there.literals.values() if value == other.address})
    for pool in mine:
        for other_pool in theirs:
            yield {"kind": "literal-pool", "supports": "homology",
                   "at": f"{symbol.layout}:{pool:08x}", "to": f"{other.layout}:{other_pool:08x}",
                   "value": f"{symbol.address:08x}"}


def _byte_identical(model, symbol, other):
    if symbol.kind == "fn":
        here = code(symbol.layout, model.root).functions.get(symbol.address)
        there = code(other.layout, model.root).functions.get(other.address)
        if here is None or there is None or here.hashes[0] != there.hashes[0]:
            return
        sizes, digest = (here.size, there.size), here.hashes[0]
    else:
        size = storage_size(symbol)
        if size is None or storage_size(other) != size:
            return
        sizes, digest = (size, size), None
    digests = set()
    for owner, size in zip((symbol, other), sizes):
        only = symbol.props.get("images") if owner is symbol else None
        selected = images(model, owner.layout, only)
        if size < 1 or not selected:
            return
        for _, data in selected:
            if not _rom_range(data, owner.address, size):
                return
            if digest is None:
                digests.add(hashlib.sha256(data[owner.address:owner.address + size]).hexdigest())
    if digest is not None or len(digests) == 1:
        yield {"kind": "byte-identical", "supports": "homology",
               "at": f"{symbol.layout}:{symbol.address:08x}",
               "to": f"{other.layout}:{other.address:08x}",
               "sha256": digest if digest is not None else digests.pop()}


def homology_items(model, symbol, other):
    """The evidence items of the kinds of `TYPED` that the matchers find for
    `symbol` toward `other`, a symbol of its meaning on another layout; they
    still need `verify`."""
    yield from _call_ordinals(model, symbol, other)
    yield from _literal_pools(model, symbol, other)
    hit = search(model, other, symbol.layout).candidates.get(symbol.address)
    if hit is not None:
        yield from hit.items
    yield from _byte_identical(model, symbol, other)


def _typed_order(item):
    return TYPED.index(item["kind"]), str(item.get("at")), str(item.get("to"))


def typed(model, symbol, other):
    """The evidence item that types the homology of `symbol` toward `other`:
    the first item of `homology_items`, by the order of `TYPED` and then by
    `at` and `to`, that verifies and grounds `code`; None when none does."""
    for item in sorted(homology_items(model, symbol, other), key=_typed_order):
        if rank(item) >= vocab.LEVEL_RANK["code"] and verify(model, symbol, item) is None:
            return item
    return None


# The writer gate.

@dataclass(frozen=True)
class Contradiction:
    """A store at `site` of one symbol of a meaning that aligns with a store
    of another address on the layout of the other symbol; `symbol` is the
    symbol other than the home symbol."""

    meaning: object
    symbol: object
    site: str
    message: str


def writers(model):
    """[Contradiction] of the `ram` and `reg` meanings, in both directions
    between the home symbol and each other symbol."""
    found = []
    for meaning in model.meanings:
        home = meaning.home_symbol
        if meaning.kind not in ("ram", "reg") or home is None:
            continue
        if not repo.has_l0(model.layouts.get(home.layout)):
            continue
        for layout, symbol in sorted(meaning.symbols.items()):
            if layout == home.layout or not repo.has_l0(model.layouts.get(layout)):
                continue
            for source, target in ((home, symbol), (symbol, home)):
                left = code(source.layout, model.root)
                right = code(target.layout, model.root)
                for site in left.stores(source.address):
                    region = left.aligned(site, right)
                    if region is None:
                        continue
                    stored = {address for address, relation in right.touches(region.site)
                              if relation in STORES}
                    if stored and target.address not in stored:
                        found.append(Contradiction(meaning, symbol, f"{source.layout}:{site:08x}", (
                            f"the store at {source.layout}:{site:08x} of {source.address:08x} "
                            f"aligns over {region.words} words with {target.layout}:"
                            f"{region.site:08x}, which stores "
                            f"{', '.join(f'{address:08x}' for address in sorted(stored))}, "
                            f"not {target.address:08x}")))
    return found
