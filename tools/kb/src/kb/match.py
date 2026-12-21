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

import ast
import bisect
import collections.abc
import gc
import hashlib
import json
import tomllib
import weakref
from array import array
from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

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
HOMOLOGY_KINDS = frozenset(
    {
        "masked-match",
        "literal-pool",
        "bin-reader",
        "function-match",
        "call-ordinal",
        "interp-contract",
        "did-table",
        "byte-identical",
        "l0",
        "manual",
    }
)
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
    for index in (
        _code,
        _image,
        _named,
        sites.references,
        sites.referenced,
        sites.bodies,
        sites.owners,
        sites.linkers,
    ):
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
        return (
            word & 0xF00F if (word & 0x000F) in (0x4, 0x5, 0x6, 0x7, 0xC, 0xD, 0xE, 0xF) else word
        )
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

    __slots__ = ("_ends", "_funcs", "_len", "_starts")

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
        if (
            index >= 0
            and address < self._ends[index]
            and ((address - self._starts[index]) & 1) == 0
        ):
            return self._funcs[index]
        raise KeyError(address)

    def get(self, address, default=None):
        if not isinstance(address, int):
            return default
        index = bisect.bisect_right(self._starts, address) - 1
        if (
            index >= 0
            and address < self._ends[index]
            and ((address - self._starts[index]) & 1) == 0
        ):
            return self._funcs[index]
        return default

    def __contains__(self, address):
        if not isinstance(address, int):
            return False
        index = bisect.bisect_right(self._starts, address) - 1
        return (
            index >= 0
            and address < self._ends[index]
            and ((address - self._starts[index]) & 1) == 0
        )

    def __len__(self):
        return self._len

    def __iter__(self):
        for start, end in zip(self._starts, self._ends):
            yield from range(start, end, 2)


class Code:
    """The L0 code of one layout for matching: `touch` maps an instruction to
    the (address, relation) pairs it touches, and `touched` the reverse."""

    def __init__(
        self,
        layout,
        data,
        bodies,
        functions,
        calls,
        pairs,
        operands,
        gram,
        *,
        root=None,
        image_path=None,
    ):
        self.layout = layout
        self.gram = gram
        self._root = root
        self._image_path = image_path
        self._data = data if image_path is None else None
        self._bodies = (
            {func: tuple(addresses) for func, addresses in bodies.items()} if root is None else None
        )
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
        self.hashed = {
            name: Counter(function.hashes[index] for function in functions.values())
            for index, name in enumerate(HASHES)
        }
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
                    key = wb[2 * flat_pos : 2 * flat_pos + span]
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
            functions[entry] = Function(
                entry,
                int(row["size"]),
                int(row["instructions"]),
                (row["exact_sha256"], row["mnemonic_sha256"], row["shape_sha256"]),
            )
        calls = [
            (int(ref.ins_addr, 16), int(ref.ref_addr, 16))
            for ref in l0_store.iter_references(
                layout_id,
                root,
                data=data,
                need_ordinal=False,
                include_pool_reads=False,
                include_flow_refs=True,
            )
            if ref.ref_type in CALL_REFERENCES
        ]
        operands = []
        for kernel in l0.census(layout_id, root).kernels:
            for row in derive.read_rows(base / l0.Census.file(kernel)):
                site = int(row["callsite"], 16)
                operands.extend(
                    (site, column, address) for column, address in sites.census_operands(row, data)
                )
        return cls(
            layout_id,
            data,
            sites.bodies(layout_id, root),
            functions,
            calls,
            derive.literal_pairs(layout_id, root),
            operands,
            gram,
            root=root,
            image_path=image_path,
        )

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
        return self._wbytes[2 * off : 2 * (off + words)]

    def find(self, pattern):
        """Start addresses of every occurrence of a pattern of at least `gram` words."""
        key_bytes = pattern if type(pattern) is bytes else array("H", pattern).tobytes()
        found = self._found.get(key_bytes)
        if found is None:
            n_words = len(key_bytes) // 2
            if (len(key_bytes) & 1) or n_words < self.gram:
                return []
            hits = self.index.get(key_bytes[: 2 * self.gram])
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
                        and wb[2 * flat_pos : 2 * flat_pos + span] == key_bytes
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
            hits = other_index.get(wb[2 * off : 2 * (off + gram)])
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
            while (
                position - left > 0
                and o_pos - left > 0
                and words[run_start + position - left - 1]
                == other_words[o_start + o_pos - left - 1]
            ):
                left += 1
            right = 0
            while (
                position + right + 1 < run_len
                and o_pos + right + 1 < o_len
                and words[run_start + position + right + 1]
                == other_words[o_start + o_pos + right + 1]
            ):
                right += 1
            size = left + right + 1
            p_start = run_start + position - left
            pattern = wb[2 * p_start : 2 * (p_start + size)]
            regions.append(
                Region(
                    self.starts[number] + 2 * (position - left),
                    other_starts[other_number] + 2 * (o_pos - left),
                    size,
                    left,
                    len(self.find(pattern)),
                    len(other.find(pattern)),
                )
            )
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
    names = (
        "function_signatures.csv",
        "function_references.csv",
        "function_ranges.csv",
        *(l0.Census.file(kernel) for kernel in plan.kernels),
    )
    paths = (image.path.relative_to(root), Path(plan.interp), *(base / name for name in names))
    hashes = fingerprint.Hashes(root)
    pairs = [(path.as_posix(), hashes.of(path.as_posix())) for path in paths]
    pairs.extend((name, fingerprint.blob((PACKAGE / name).read_bytes())) for name in SOURCES)
    hashes.save()
    return fingerprint.digest(
        [*pairs, ("words", str(gram)), ("image", image.sha256), ("code_format", "v2")]
    )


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


from kb._match_search import (  # noqa: E402, F401
    TYPED,
    Candidate,
    Contradiction,
    Search,
    _anchor,
    _base_item,
    _byte_identical,
    _call_ordinals,
    _complete,
    _function_pairs,
    _grounding_node,
    _literal_pools,
    _named,
    _typed_order,
    base_item,
    grounded,
    homology_items,
    loads,
    rank,
    referencing,
    search,
    touching,
    typed,
    vector_bases,
    vector_item,
    writers,
)
from kb._match_verifiers import (  # noqa: E402, F401
    _BIN_READER_CALL_BACKTRACK,
    _BIN_READER_MAX_OFFSET,
    _BIN_READER_MAX_SPAN,
    _BIN_READER_OPTIONAL,
    _BIN_READER_REQUIRED,
    _TEST_AST_PARSE,
    _TEST_AST_WALK,
    _TEST_FUNCTION_CACHE_ENTRIES,
    _TEST_FUNCTION_SOURCE_BYTES,
    _WRAPPERS,
    VERIFIERS,
    _bin_hex_addr,
    _calls_kernel,
    _count_donor_pattern_matches,
    _decode_pool4,
    _functions_from_source,
    _functions_of,
    _masked_bin_span,
    _read_function_names,
    _resolve_bin_call,
    _verify_bin_reader,
    _verify_call_ordinal,
    _verify_indirect,
    _verify_interp_contract,
    _verify_literal_pool,
    _verify_manual,
    _verify_masked_match,
    _verify_test,
    _wrappers,
    homologous,
    interp_entry,
    kernel_calls,
    mcu_manual,
)
from kb._match_verify import (  # noqa: E402, F401
    Context,
    _compared,
    _counterpart,
    _freeze_value,
    _functions,
    _hex_bytes,
    _image,
    _image_reference,
    _images_of,
    _int,
    _own,
    _owned_data,
    _relation,
    _requires_l0,
    _rom_range,
    _span,
    _stated_count,
    _verify_byte_identical,
    _verify_did_table,
    _verify_function_match,
    _verify_l0,
    _verify_l0_context,
    _verify_rom_bytes,
    _verify_uncached,
    archived,
    context,
    images,
    l0_digest,
    layout_image_bytes,
    location,
    passive,
    search_digest,
    storage_size,
    verification_cache,
    verify,
    verify_status,
)
