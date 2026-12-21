"""The service 0x22 table of the canonical layout (tools/kb/SPEC.md, sections
7.3, 7.5, and 7.6).

- `tools/diagnostics/sid22_inventory.py` decodes the DID tables of the JK08A
  image, whose publisher, table extents, and digests it fixes. Every other
  image of `7mfk` must decode to the same table.
- Each DID that the table declares gives the `did` symbol of `7mfk` at its
  table slot, in the meaning of its number, with `number`, `width` (the
  response length in bytes), and `did-table` evidence of the pointer words of
  the slot, which ground the level `code`.
- Each byte source gives a `source` link to the datum at its address. A DID
  that assembles its response from single bytes gives each link the position
  of its byte in the response as `offset`.
"""

from __future__ import annotations

import importlib.util
import sys
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

from kb import repo

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kb.model import Builder, SymbolKey

DECODER = Path("tools/diagnostics/sid22_inventory.py")
CANONICAL = "7mfk"
SOURCE_KINDS = ("ram", "reg", "tbl", "const")
ASSEMBLED = "paired"
SENTINEL = "ffffffff"
DYNAMIC = (
    f"The publisher builds the response in a dedicated branch; the table slot holds {SENTINEL}."
)


class _DidEntry(Protocol):
    did: int
    record_address: int
    width: int
    source_layout: str
    sources: Sequence[int]


class _Sid22Decoder(Protocol):
    def read_inventory(self, path: Path) -> Sequence[_DidEntry]: ...
    def build_inventory(self, data: bytes) -> Sequence[_DidEntry]: ...


def inputs(root: Path) -> list[str]:
    _ = root
    return [DECODER.as_posix()]


def _decoder(root: Path) -> _Sid22Decoder:
    name = "kb_sid22_inventory"
    spec = importlib.util.spec_from_file_location(name, root / DECODER)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {DECODER.as_posix()}")
    module = importlib.util.module_from_spec(spec)
    # The dataclasses of the module resolve their annotations through sys.modules.
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return cast("_Sid22Decoder", module)


def declare(b: Builder, root: Path) -> None:
    src = DECODER.as_posix()
    catalog = repo.images(root)
    layout = b.layouts[CANONICAL]
    decoder = _decoder(root)
    try:
        entries = decoder.read_inventory(catalog[layout.image].path)
    except ValueError as error:
        b.issue("schema", src, layout.image, str(error))
        return
    for rom in layout.images:
        if rom == layout.image:
            continue
        other = decoder.build_inventory(catalog[rom].path.read_bytes())
        differ = sorted({entry.did for entry in set(other) ^ set(entries)})
        if differ:
            b.issue(
                "audit",
                src,
                rom,
                f"the service 0x22 table differs from {layout.image} "
                f"at DID {', '.join(f'{did:04x}' for did in differ)}",
            )
    pending: list[tuple[SymbolKey, int, int, int | None]] = []
    for entry in entries:
        group = ("did", "number", entry.did)
        words = " ".join(f"{source:08x}" for source in entry.sources) or SENTINEL
        key = b.symbol(
            CANONICAL,
            "did",
            entry.record_address,
            src,
            group=group,
            evidence=[
                {
                    "kind": "did-table",
                    "supports": "identity",
                    "at": f"{CANONICAL}:{entry.record_address:08x}",
                    "value": words,
                }
            ],
        )
        b.props(group, {"number": entry.did, "width": entry.width, "level": "code"}, src)
        if not entry.sources:
            b.props(group, {"note": DYNAMIC}, src)
        assembled = entry.source_layout == ASSEMBLED
        pending.extend(
            (key, entry.did, source, offset if assembled else None)
            for offset, source in enumerate(entry.sources)
        )
    b.stash["dids"] = pending


def relate(b: Builder, root: Path) -> None:
    """Link each DID to its sources; `did_sources` of the stash gives the DIDs
    that return each source symbol."""
    _ = root
    src = DECODER.as_posix()
    returned = b.stash.setdefault("did_sources", defaultdict(set))
    for key, number, address, offset in b.stash.get("dids", ()):
        to = b.resolve(CANONICAL, address, SOURCE_KINDS, src)
        if to is None:
            b.issue(
                "references",
                src,
                key.key,
                f"source {address:08x} is no datum address of {CANONICAL}",
            )
            continue
        b.link(key, "source", to, src, props={} if offset is None else {"offset": offset})
        returned[to].add(number)
