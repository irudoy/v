"""Relations the compiler derives from L0 (tools/kb/SPEC.md, section 8.5).

Literal pairing propagates register values through the control flow of each
function body: a register holds a pool literal at an instruction when every
path from the function entry reaches it with that literal, copied or offset by
immediates. An access through such a register yields the accessed address,
the literal, its pool address, and the base register, and `stc gbr,Rn` with
such a literal in GBR yields the address that it takes into the register.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from functools import _CacheInfo, lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, cast

from kb import l0_store, lock, repo, sh2

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from kb.repo import Layout

UNKNOWN = None
CACHE = repo.STATE / "cache" / "match"
_RegKey = int | str
_RegValue = tuple[int, int | None, int | None]
_State = dict[_RegKey, _RegValue]


@dataclass(frozen=True, order=True)
class Pair:
    """An access whose base register holds a pool literal on every path, or a
    `stc gbr,Rn` that takes such a literal from GBR, with mode literal."""

    func: int
    ins: int
    address: int
    literal: int
    pool: int
    base: str
    mode: str
    size: int
    indexed: bool


def read_rows(path: Path) -> Iterator[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as source:
        for row in csv.DictReader(source):
            yield {str(key): str(value) for key, value in row.items()}


def bodies(
    layout_id: str,
    root: Path = repo.ROOT,
    *,
    image_data: bytes | None = None,
) -> dict[int, tuple[int, ...]]:
    """{function entry: sorted instruction addresses} from L0."""
    return l0_store.bodies(layout_id, root, image_data=image_data)


def image_bytes(layout: Layout, root: Path = repo.ROOT) -> bytes:
    image = repo.images(root)[layout.image]
    data = image.path.read_bytes()
    if repo.sha256_file(image.path) != image.sha256:
        raise repo.KbError(f"{image.path}: digest differs from the image catalog")
    return data


def _word(data: bytes, address: int) -> int:
    return (data[address] << 8) | data[address + 1]


def _long(data: bytes, address: int) -> int:
    return int.from_bytes(data[address : address + 4], "big")


def _successors(address: int, insns: Mapping[int, sh2.Insn], body: set[int]) -> list[int]:
    """Successors in the flow graph; a delayed transfer leaves from its slot."""
    insn = insns[address]
    if insn.delayed:
        return [address + 2] if address + 2 in body else []
    return _after(address, insn, body)


def _after(
    address: int,
    insn: sh2.Insn,
    body: set[int],
    slot: int | None = None,
) -> list[int]:
    fall = (slot if slot is not None else address) + 2
    targets: list[int] = []
    if insn.flow in (None, "call", "cbranch"):
        targets.append(fall)
    if insn.flow in ("branch", "cbranch") and insn.target is not None:
        targets.append(insn.target)
    return [target for target in targets if target in body]


def _transfer_shift(kind: str, current: _RegValue, bits: int) -> _RegValue:
    if kind == "shl":
        number = current[0] << bits
    elif kind == "shr":
        number = current[0] >> bits
    else:
        number = int(sh2.sext(current[0], 32)) >> bits
    return (number & sh2.MASK, None, None)


def _transfer_arithmetic(
    kind: str,
    spec: tuple[object, ...],
    dest: _RegKey,
    state: Mapping[_RegKey, _RegValue],
) -> _RegValue | None:
    result: _RegValue | None = None
    if kind == "addi" and isinstance(spec[1], int):
        current = state.get(dest)
        if current is not None:
            result = ((current[0] + spec[1]) & sh2.MASK, *current[1:])
    elif kind in ("add", "sub") and isinstance(spec[1], (int, str)):
        left, right = state.get(dest), state.get(spec[1])
        if left is not None and right is not None:
            total = left[0] + right[0] if kind == "add" else left[0] - right[0]
            source = left if left[1] is not None else right
            result = (total & sh2.MASK, *source[1:])
    elif kind in ("extu", "exts") and isinstance(spec[1], int) and isinstance(spec[2], (int, str)):
        source = state.get(spec[2])
        if source is not None:
            bits = spec[1]
            number = source[0] & ((1 << bits) - 1)
            if kind == "exts":
                number = int(sh2.sext(number, bits)) & sh2.MASK
            result = (number, *source[1:])
    elif kind in ("shl", "shr", "sar") and isinstance(spec[1], int):
        # A shifted value is known but no longer a pool literal.
        current = state.get(dest)
        if current is not None:
            result = _transfer_shift(kind, current, spec[1])
    return result


def _transfer_value(
    spec: tuple[object, ...],
    dest: _RegKey,
    state: Mapping[_RegKey, _RegValue],
    data: bytes,
) -> _RegValue | None:
    kind = str(spec[0])
    if kind in ("const", "mova") and isinstance(spec[1], int):
        return (spec[1], None, None)
    if kind == "pool" and isinstance(spec[1], int) and isinstance(spec[2], int):
        pool, size = spec[1], spec[2]
        if pool + size <= len(data):
            literal = (
                _long(data, pool) if size == 4 else int(sh2.sext(_word(data, pool), 16)) & sh2.MASK
            )
            return (literal, pool, literal)
        return None
    if kind == "copy" and isinstance(spec[1], (int, str)):
        return state.get(spec[1])
    if kind == "gbr":
        return state.get("gbr")
    return _transfer_arithmetic(kind, spec, dest, state)


def _transfer(state: Mapping[_RegKey, _RegValue], insn: sh2.Insn, data: bytes) -> _State:
    """The register state after one instruction.

    A known register holds (value, pool address, pool literal); a value that
    no pool literal feeds carries None for both."""
    out: _State = dict(state)
    if insn.gbr is not None:
        value = state.get(insn.gbr[1]) if insn.gbr[0] == "copy" else UNKNOWN
        if value is UNKNOWN:
            out.pop("gbr", None)
        else:
            out["gbr"] = value
    for register in insn.writes:
        out.pop(register, None)
    if insn.dest is None or insn.value is None:
        return out
    computed = _transfer_value(insn.value, insn.dest, state, data)
    if computed is not None:
        out[insn.dest] = computed
    return out


def _meet(left: Mapping[_RegKey, _RegValue], right: Mapping[_RegKey, _RegValue]) -> _State:
    return {key: value for key, value in left.items() if right.get(key) == value}


def _clobber(state: Mapping[_RegKey, _RegValue]) -> _State:
    return {key: value for key, value in state.items() if key not in sh2.CALLER_SAVED}


def _flow_edges(
    addresses: Sequence[int],
    insns: Mapping[int, sh2.Insn],
    body: set[int],
) -> dict[int, list[tuple[int, bool]]]:
    # A delay slot inherits the transfer of the instruction before it.
    owner = {
        address + 2: address
        for address, insn in insns.items()
        if insn.delayed and address + 2 in body
    }
    edges: dict[int, list[tuple[int, bool]]] = {}
    for address in addresses:
        if address in owner:
            branch = insns[owner[address]]
            edges[address] = [
                (target, branch.flow == "call")
                for target in _after(owner[address], branch, body, address)
            ]
        else:
            edges[address] = [(target, False) for target in _successors(address, insns, body)]
    return edges


def _solve_entering(
    func: int,
    addresses: Sequence[int],
    insns: Mapping[int, sh2.Insn],
    edges: Mapping[int, list[tuple[int, bool]]],
    data: bytes,
) -> dict[int, _State]:
    # The entry, and code that no edge reaches (a jump-table case, a body
    # fragment), start with every register unknown.
    reached = {target for targets in edges.values() for target, _ in targets}
    entering: dict[int, _State] = {
        address: {} for address in addresses if address == func or address not in reached
    }
    work = list(entering)
    while work:
        address = work.pop()
        out = _transfer(entering[address], insns[address], data)
        for target, call in edges[address]:
            state = _clobber(out) if call else out
            if target not in entering:
                entering[target] = state
            else:
                merged = _meet(entering[target], state)
                if merged == entering[target]:
                    continue
                entering[target] = merged
            work.append(target)
    return entering


def function_pairs(func: int, addresses: Sequence[int], data: bytes) -> list[Pair]:
    """Literal pairs of one function body."""
    body = set(addresses)
    insns = {address: sh2.decode(_word(data, address), address) for address in addresses}
    edges = _flow_edges(addresses, insns, body)
    entering = _solve_entering(func, addresses, insns, edges, data)
    pairs: list[Pair] = []
    for address in addresses:
        state = entering.get(address)
        if state is None:
            continue
        insn = insns[address]
        if insn.value == ("gbr",):
            # `stc gbr,Rn` takes the block that GBR addresses into a register,
            # which passes it on, for example as the source of a block copy.
            held = state.get("gbr")
            if held is not None and held[1] is not None and held[2] is not None:
                pairs.append(
                    Pair(
                        func,
                        address,
                        held[0],
                        held[2],
                        held[1],
                        "gbr",
                        "literal",
                        4,
                        indexed=False,
                    )
                )
            continue
        access = insn.access
        if access is None:
            continue
        base = state.get(access.base)
        if base is None or base[1] is None or base[2] is None:
            continue
        accessed = (base[0] + access.disp) & sh2.MASK
        if access.indexed:
            index = state.get(0)
            if index is not None:
                accessed = (accessed + index[0]) & sh2.MASK
        name = "gbr" if access.base == "gbr" else f"r{access.base}"
        pairs.append(
            Pair(
                func,
                address,
                accessed,
                base[2],
                base[1],
                name,
                access.mode,
                access.size,
                access.indexed and state.get(0) is None,
            )
        )
    return pairs


_DEFAULT_FUNCTION_PAIRS = function_pairs


def _compute_pairs(layout_id: str, root: Path, digest: str) -> tuple[Pair, ...]:
    layout = repo.layout(layout_id, root)
    data = image_bytes(layout, root)
    pairs: list[Pair] = []
    for func, addresses in bodies(layout_id, root, image_data=data).items():
        pairs.extend(function_pairs(func, addresses, data))
    if _pair_digest(layout_id, root) != digest:
        raise repo.KbError("literal-pair inputs change during derivation", code=3)
    return tuple(sorted(pairs))


@lru_cache(maxsize=16)
def _literal_pairs(layout_id: str, root: Path, digest: str) -> tuple[Pair, ...]:
    """Every literal pair of a layout, sorted."""
    disk = globals().get("function_pairs") is _DEFAULT_FUNCTION_PAIRS
    cache_path = root / CACHE / f"{layout_id}.pairs.pickle"
    if disk:
        cached = repo.load_cache(cache_path, digest)
        if cached is not None:
            return cast("tuple[Pair, ...]", cached)
        with lock.cache_lock(cache_path):
            cached = repo.load_cache(cache_path, digest)
            if cached is not None:
                return cast("tuple[Pair, ...]", cached)
            result = _compute_pairs(layout_id, root, digest)
            repo.save_cache(cache_path, digest, result)
            return result
    return _compute_pairs(layout_id, root, digest)


def _pair_digest(layout_id: str, root: Path) -> str:
    """Bind the exact dependencies of literal-pair derivation."""
    from kb import fingerprint  # noqa: PLC0415

    layout = repo.layout(layout_id, root)
    image = repo.images(root)[layout.image]
    body_file = repo.L0 / layout_id / "function_ranges.csv"
    paths = (
        repo.CONFIG,
        repo.HOMOLOGY,
        repo.CATALOG,
        body_file,
        image.path.relative_to(root),
        Path("tools/kb/src/kb/derive.py"),
        Path("tools/kb/src/kb/l0_store.py"),
        Path("tools/kb/src/kb/_l0_store_ranges.py"),
        Path("tools/kb/src/kb/_l0_store_refs.py"),
        Path("tools/kb/src/kb/sh2.py"),
        Path("tools/kb/src/kb/_sh2_disasm.py"),
        Path("tools/kb/src/kb/repo.py"),
    )
    hashes = fingerprint.Hashes(root)
    pairs = [(path.as_posix(), hashes.of(path.as_posix())) for path in paths]
    pairs.append(("image", image.sha256))
    pairs.append(("pairs_format", "v2"))
    digest = fingerprint.digest(pairs)
    hashes.save()
    return digest


class _CachedLiteralPairs:
    """Reuse pairs only for the exact L0, image and producer inputs."""

    def __call__(self, layout_id: str, root: Path | str = repo.ROOT) -> tuple[Pair, ...]:
        resolved = Path(root).resolve()
        return _literal_pairs(layout_id, resolved, _pair_digest(layout_id, resolved))

    def cache_clear(self) -> None:
        _literal_pairs.cache_clear()

    def cache_info(self) -> _CacheInfo:
        return _literal_pairs.cache_info()


literal_pairs = _CachedLiteralPairs()
