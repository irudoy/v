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

from __future__ import annotations

import bisect
import collections.abc
import gc
from array import array
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar, overload

from kb import derive, l0, l0_store, repo, sh2, sites
from kb._match_cache import (  # noqa: F401
    _READ_OBSERVER,
    CACHE,
    CALL_REFERENCES,
    CANDIDATE,
    CONDITIONAL,
    CONTRACT_KEYS,
    COUNTED,
    DEFAULT_BASE,
    DEFAULT_WORDS,
    GBR_DISPLACEMENT,
    HASHES,
    HOMOLOGY_KINDS,
    LDC_VBR,
    MOVA,
    PACKAGE,
    READ,
    SOURCES,
    STORAGE_BYTES,
    STORES,
    VECTOR_TABLE,
    _attach_runtime,
    _cache_key,
    _code,
    code,
    masked,
    observe_inputs,
    record_input,
    reset_indexes,
    shape,
    words_setting,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence

_T = TypeVar("_T")


@dataclass(frozen=True)
class Function:
    entry: int
    size: int
    instructions: int
    hashes: tuple[str, str, str]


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
    def unique(self) -> bool:
        return self.count == 1 and self.matches == 1

    @property
    def site(self) -> int:
        return self.match + 2 * self.offset


class _OwnerMap(collections.abc.Mapping[int, int]):
    """Compact interval map from instruction address to owning function entry.

    Instruction addresses lie on 2-byte steps; consecutive addresses owned by
    the same function collapse into half-open intervals [start, end).
    """

    __slots__ = ("_ends", "_funcs", "_len", "_starts")

    def __init__(self, pairs: Iterable[tuple[int, int]]) -> None:
        starts: array[int] = array("I")
        ends: array[int] = array("I")
        funcs: array[int] = array("I")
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

    def __getitem__(self, address: int) -> int:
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

    @overload
    def get(self, key: object, /) -> int | None: ...

    @overload
    def get(self, key: object, default: _T, /) -> int | _T: ...

    def get(self, key: object, default: Any = None, /) -> Any:
        if not isinstance(key, int):
            return default
        index = bisect.bisect_right(self._starts, key) - 1
        if index >= 0 and key < self._ends[index] and ((key - self._starts[index]) & 1) == 0:
            return self._funcs[index]
        return default

    def __contains__(self, address: object) -> bool:
        if not isinstance(address, int):
            return False
        index = bisect.bisect_right(self._starts, address) - 1
        return (
            index >= 0
            and address < self._ends[index]
            and ((address - self._starts[index]) & 1) == 0
        )

    def __len__(self) -> int:
        return self._len

    def __iter__(self) -> Iterator[int]:
        for start, end in zip(self._starts, self._ends, strict=True):
            yield from range(start, end, 2)


class Code:
    """The L0 code of one layout for matching: `touch` maps an instruction to
    the (address, relation) pairs it touches, and `touched` the reverse."""

    def __init__(  # noqa: PLR0913, PLR0917
        self,
        layout: str,
        data: bytes,
        bodies: Mapping[int, Sequence[int]],
        functions: dict[int, Function],
        calls: Iterable[tuple[int, int]],
        pairs: Iterable[Any],
        operands: Iterable[tuple[int, str, int]],
        gram: int,
        *,
        root: Path | None = None,
        image_path: Path | None = None,
    ) -> None:
        self.layout = layout
        self.gram = gram
        self._root = root
        self._image_path = image_path
        self._data: bytes | None = data if image_path is None else None
        self._bodies: dict[int, tuple[int, ...]] | None = (
            {func: tuple(addresses) for func, addresses in bodies.items()} if root is None else None
        )
        self.functions = functions
        owner_raw: dict[int, int] = {}
        for func, addresses in sorted(bodies.items()):
            for address in addresses:
                owner_raw.setdefault(address, func)
        sorted_owner = sorted(owner_raw.items())
        self.owner = _OwnerMap(sorted_owner)
        targets: dict[int, set[int]] = defaultdict(set)
        for site, target in calls:
            targets[site].add(target)
        starts, offsets, flat_words, literals, call_sites = self._scan_instructions(
            data, sorted_owner, targets
        )
        self.starts = starts
        self._words = flat_words
        self._offsets = offsets
        self._words_bytes: bytes | None = None
        self._index: dict[bytes, int | array[int]] | None = None
        self.literals = literals
        self.call_sites = frozenset(call_sites)
        self.touch, self.touched, self.pooled = self._build_relations(
            pairs, literals, targets, operands
        )
        self.hashed = {
            name: Counter(function.hashes[index] for function in functions.values())
            for index, name in enumerate(HASHES)
        }
        self._found: dict[bytes, list[int]] = {}

    @classmethod
    def _scan_instructions(
        cls,
        data: bytes,
        sorted_owner: list[tuple[int, int]],
        targets: dict[int, set[int]],
    ) -> tuple[array[int], array[int], array[int], dict[int, tuple[int, int]], set[int]]:
        starts: array[int] = array("I")
        offsets: array[int] = array("I", [0])
        flat_words: array[int] = array("H")
        literals: dict[int, tuple[int, int]] = {}
        call_sites: set[int] = set()
        previous: int | None = None
        for address, _ in sorted_owner:
            if previous is None or address != previous + 2:
                if previous is not None:
                    offsets.append(len(flat_words))
                starts.append(address)
            word = derive._word(data, address)  # noqa: SLF001
            flat_words.append(masked(word))
            previous = address
            insn = sh2.decode(word, address)
            if insn.flow == "call":
                call_sites.add(address)
                if insn.target is not None:
                    targets[address].add(insn.target)
            if insn.value is not None and insn.value[0] == "pool":
                literal = cls._pool(data, insn.value[1], insn.value[2])
                if literal is not None:
                    literals[address] = literal
        if previous is not None:
            offsets.append(len(flat_words))
        return starts, offsets, flat_words, literals, call_sites

    @staticmethod
    def _build_relations(
        pairs: Iterable[Any],
        literals: Mapping[int, tuple[int, int]],
        targets: Mapping[int, set[int]],
        operands: Iterable[tuple[int, str, int]],
    ) -> tuple[
        dict[int, tuple[tuple[int, str], ...]],
        dict[int, tuple[tuple[int, str], ...]],
        dict[int, tuple[int, ...]],
    ]:
        touch: dict[int, set[tuple[int, str]]] = defaultdict(set)
        for pair in pairs:
            touch[pair.ins].add((pair.address, pair.mode))
        for site, (_, value) in literals.items():
            touch[site].add((value, "literal"))
        for site, found in targets.items():
            touch[site].update((target, "call") for target in found)
        for site, column, address in operands:
            touch[site].add((address, f"operand:{column}"))
        touched: dict[int, set[tuple[int, str]]] = defaultdict(set)
        for site, found_pairs in touch.items():
            for address, relation in found_pairs:
                touched[address].add((site, relation))
        pooled: dict[int, set[int]] = defaultdict(set)
        for site, (pool, _) in literals.items():
            pooled[pool].add(site)
        return (
            {k: tuple(sorted(v)) for k, v in touch.items()},
            {k: tuple(sorted(v)) for k, v in touched.items()},
            {k: tuple(sorted(v)) for k, v in pooled.items()},
        )

    def __getstate__(self) -> dict[str, Any]:
        omit = {"_index", "_found", "_words_bytes", "_root", "_image_path"}
        if self._image_path is not None:
            omit.add("_data")
        if self._root is not None:
            omit.add("_bodies")
        return {k: v for k, v in self.__dict__.items() if k not in omit}

    def __setstate__(self, state: dict[str, Any]) -> None:
        self.__dict__.update(state)
        self._index = None
        self._found = {}
        self._words_bytes = None
        self.__dict__.setdefault("_data", None)
        self.__dict__.setdefault("_bodies", None)
        self._root = None
        self._image_path = None

    @property
    def data(self) -> bytes:
        if self._data is not None:
            return self._data
        if self._image_path is None:
            raise RuntimeError(f"Code({self.layout!r}) has no bound image path")
        return _image(self._image_path)

    @property
    def bodies(self) -> dict[int, tuple[int, ...]]:
        if self._bodies is not None:
            return self._bodies
        if self._root is None:
            raise RuntimeError(f"Code({self.layout!r}) has no bound root for bodies")
        return sites.bodies(self.layout, self._root)

    @property
    def _wbytes(self) -> bytes:
        wb = self._words_bytes
        if wb is None:
            wb = self._words.tobytes()
            self._words_bytes = wb
        return wb

    @property
    def index(self) -> dict[bytes, int | array[int]]:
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
            index: dict[bytes, int | array[int]] = {}
            for number in range(len(self.starts)):
                run_start = offsets[number]
                run_end = offsets[number + 1]
                limit = run_end - gram + 1
                for flat_pos in range(run_start, limit):
                    key = wb[2 * flat_pos : 2 * flat_pos + span]
                    existing = index.get(key)
                    if existing is None:
                        index[key] = flat_pos
                    elif isinstance(existing, int):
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
    def _pool(data: bytes, pool: int, size: int) -> tuple[int, int] | None:
        if pool + size > len(data):
            return None
        if size == 4:
            return pool, derive._long(data, pool)  # noqa: SLF001
        return pool, sh2.sext(derive._word(data, pool), 16) & sh2.MASK  # noqa: SLF001

    @classmethod
    def load(
        cls,
        layout_id: str,
        root: Path | str = repo.ROOT,
        gram: int = DEFAULT_WORDS,
    ) -> Code:
        root_path = Path(root)
        layout = repo.layout(layout_id, root_path)
        image_path = repo.images(root_path)[layout.image].path
        data = _image(image_path)
        base = root_path / repo.L0 / layout_id
        functions: dict[int, Function] = {}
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
                root_path,
                data=data,
                need_ordinal=False,
                include_pool_reads=False,
                include_flow_refs=True,
            )
            if ref.ref_type in CALL_REFERENCES
        ]
        operands: list[tuple[int, str, int]] = []
        for kernel in l0.census(layout_id, root_path).kernels:
            for row in derive.read_rows(base / l0.Census.file(kernel)):
                site = int(row["callsite"], 16)
                operands.extend(
                    (site, column, address) for column, address in sites.census_operands(row, data)
                )
        return cls(
            layout_id,
            data,
            sites.bodies(layout_id, root_path),
            functions,
            calls,
            derive.literal_pairs(layout_id, root_path),
            operands,
            gram,
            root=root_path,
            image_path=image_path,
        )

    def raw(self, address: int) -> int:
        return derive._word(self.data, address)  # noqa: SLF001

    def place(self, address: int) -> tuple[int, int] | None:
        """(run, position) of an instruction address, or None."""
        number = bisect.bisect_right(self.starts, address) - 1
        if number < 0:
            return None
        position, odd = divmod(address - self.starts[number], 2)
        run_len = self._offsets[number + 1] - self._offsets[number]
        if odd or position >= run_len:
            return None
        return number, position

    def pattern(self, start: int, words: int) -> bytes | None:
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

    def find(self, pattern: bytes | Sequence[int]) -> list[int]:
        """Start addresses of every occurrence of a pattern of at least `gram` words."""
        key_bytes = pattern if isinstance(pattern, bytes) else array("H", pattern).tobytes()
        found = self._found.get(key_bytes)
        if found is None:
            n_words = len(key_bytes) // 2
            if (len(key_bytes) & 1) or n_words < self.gram:
                return []
            hits = self.index.get(key_bytes[: 2 * self.gram])
            if hits is None:
                found = []
            else:
                hit_list: Iterable[int] = (hits,) if isinstance(hits, int) else hits
                offsets = self._offsets
                starts = self.starts
                wb = self._wbytes
                span = 2 * n_words
                found = []
                for flat_pos in hit_list:
                    number = bisect.bisect_right(offsets, flat_pos) - 1
                    run_start = offsets[number]
                    run_end = offsets[number + 1]
                    if n_words == self.gram or (
                        flat_pos + n_words <= run_end
                        and wb[2 * flat_pos : 2 * flat_pos + span] == key_bytes
                    ):
                        found.append(starts[number] + 2 * (flat_pos - run_start))
            self._found[key_bytes] = found
        return list(found)

    def touches(self, site: int) -> set[tuple[int, str]]:
        return set(self.touch.get(site, ()))

    def sites_of(self, address: int) -> set[tuple[int, str]]:
        """{(site, relation)} of every instruction that touches `address`."""
        return set(self.touched.get(address, ()))

    def stores(self, address: int) -> list[int]:
        return sorted(site for site, relation in self.sites_of(address) if relation in STORES)

    def ordinal(self, site: int) -> tuple[int, int] | None:
        """(function, position) of an instruction in the body of its function."""
        func = self.owner.get(site)
        if func is None:
            return None
        body = self.bodies[func]
        return func, bisect.bisect_left(body, site)

    def call_ordinal(self, site: int) -> tuple[int, int] | None:
        """(function, position) of a call among the calls of its function."""
        func = self.owner.get(site)
        if func is None or site not in self.call_sites:
            return None
        calls = [address for address in self.bodies[func] if address in self.call_sites]
        return func, calls.index(site)

    def _expand_region(
        self,
        number: int,
        position: int,
        other: Code,
        other_flat: int,
    ) -> Region:
        run_start = self._offsets[number]
        run_len = self._offsets[number + 1] - run_start
        other_number = bisect.bisect_right(other._offsets, other_flat) - 1
        o_start = other._offsets[other_number]
        o_len = other._offsets[other_number + 1] - o_start
        o_pos = other_flat - o_start
        words = self._words
        other_words = other._words
        left = 0
        while (
            position - left > 0
            and o_pos - left > 0
            and words[run_start + position - left - 1] == other_words[o_start + o_pos - left - 1]
        ):
            left += 1
        right = 0
        while (
            position + right + 1 < run_len
            and o_pos + right + 1 < o_len
            and words[run_start + position + right + 1] == other_words[o_start + o_pos + right + 1]
        ):
            right += 1
        size = left + right + 1
        p_start = run_start + position - left
        pattern = self._wbytes[2 * p_start : 2 * (p_start + size)]
        return Region(
            self.starts[number] + 2 * (position - left),
            other.starts[other_number] + 2 * (o_pos - left),
            size,
            left,
            len(self.find(pattern)),
            len(other.find(pattern)),
        )

    def align(self, site: int, other: Code) -> list[Region]:
        """Regions of at least `gram` words that align `site` with an
        instruction of `other`, longest first."""
        place = self.place(site)
        if place is None:
            return []
        number, position = place
        run_start = self._offsets[number]
        run_len = self._offsets[number + 1] - run_start
        gram = self.gram
        wb = self._wbytes
        other_index = other.index
        aligned: set[int] = set()
        for start in range(max(0, position - gram + 1), min(position, run_len - gram) + 1):
            off = run_start + start
            hits = other_index.get(wb[2 * off : 2 * (off + gram)])
            if hits is None:
                continue
            delta = position - start
            if isinstance(hits, int):
                aligned.add(hits + delta)
            else:
                aligned.update(other_flat + delta for other_flat in hits)
        regions = [
            self._expand_region(number, position, other, other_flat) for other_flat in aligned
        ]
        return sorted(regions, key=lambda region: (-region.words, region.match))

    def aligned(self, site: int, other: Code) -> Region | None:
        """The region that aligns `site` with one instruction of `other`, or None
        when no region matches or another region of the site is as long."""
        regions = self.align(site, other)
        if not regions or not regions[0].unique:
            return None
        if len(regions) > 1 and regions[1].words == regions[0].words:
            return None
        return regions[0]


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
