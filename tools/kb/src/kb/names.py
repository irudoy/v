"""Names of symbols and meanings (tools/kb/SPEC.md, section 5).

`kb/names.csv` holds the generated name of every symbol of an unnamed meaning
whose knowledge lives in a legacy registry. A row is a permanent reservation:
when the meaning of its symbol takes a semantic name, the generated name stays
reserved and resolves to the symbol as a former name. A symbol that a meaning
file holds takes its generated name and its former names from the file, and
its row leaves `kb/names.csv` in the conversion of its registry.
"""

from __future__ import annotations

import csv
import io
import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import repo, retirement, store, vocab
from kb.adapters import dids
from kb.model import Issue, Model, SymbolKey

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

PATH = Path("kb/names.csv")
DOMAIN = Path("tools/kb/domain-words.txt")
HEADER = ("layout", "kind", "address", "name", "former")
WORD = re.compile(r"[a-z]+")
HEX_WORD = re.compile(r"[a-f]+")


@dataclass(frozen=True, order=True)
class Row:
    layout: str
    kind: str
    address: int
    name: str
    former: tuple[str, ...] = ()

    @property
    def key(self) -> tuple[str, str, int]:
        return (self.layout, self.kind, self.address)


def inputs() -> list[str]:
    return [PATH.as_posix(), DOMAIN.as_posix()]


def read(
    root: Path = repo.ROOT,
    overlay: Mapping[Path, str | None] | None = None,
) -> list[Row]:
    """The rows of `kb/names.csv`, or of its text in `overlay` ({repository
    path: text}) when a change rewrites it."""
    if overlay is not None and PATH in overlay:
        text = overlay[PATH]
        return parse(text) if text is not None else []
    path = root / PATH
    if not path.exists():
        return []
    return parse(path.read_text(encoding="utf-8"))


def parse(text: str) -> list[Row]:
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if tuple(reader.fieldnames or ()) != HEADER:
        raise repo.KbError(f"{PATH}: header must be {','.join(HEADER)}")
    return [
        Row(
            row["layout"],
            row["kind"],
            int(row["address"], 16),
            row["name"],
            tuple(row["former"].split()),
        )
        for row in reader
    ]


def render(rows: Iterable[Row]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADER)
    for row in sorted(rows):
        writer.writerow(
            (row.layout, row.kind, f"{row.address:08x}", row.name, " ".join(row.former))
        )
    return out.getvalue()


def _parse_reservations(
    configured: Mapping[str, Any],
) -> tuple[dict[tuple[str, str, str], dict[str, Any]], list[Issue]]:
    reservations: dict[tuple[str, str, str], dict[str, Any]] = {}
    issues: list[Issue] = []
    for entry in configured.get("reserved", ()):
        if (
            not isinstance(entry, dict)
            or set(entry) != {"layout", "kind", "address", "name", "former", "reason"}
            or not isinstance(entry.get("reason"), str)
            or not entry["reason"].strip()
        ):
            issues.append(
                Issue(
                    "names",
                    repo.OWNER_CONFIG.as_posix(),
                    "reserved",
                    "a permanent reservation needs its full row and a reason",
                )
            )
            continue
        key = (str(entry["layout"]), str(entry["kind"]), str(entry["address"]))
        if key in reservations:
            issues.append(
                Issue(
                    "names",
                    repo.OWNER_CONFIG.as_posix(),
                    str(entry["name"]),
                    "duplicate permanent reservation owner",
                )
            )
        reservations[key] = entry
    return reservations, issues


def owner_check(model: Model) -> list[Issue]:
    """Remaining names belong to the decoder or an exact permanent reservation."""
    configured = model.config.get("names", {})
    if not configured.get("owners_checked"):
        return []
    reservations, issues = _parse_reservations(configured)
    consumed: set[tuple[str, str, str]] = set()
    for row in model.names:
        symbol = model.symbols.get(SymbolKey(*row.key))
        if symbol is not None:
            if symbol.sources <= {dids.DECODER.as_posix()}:
                continue
            issues.append(
                Issue(
                    "names",
                    PATH.as_posix(),
                    row.name,
                    "the remaining name has no declared decoder owner",
                )
            )
            continue
        key = (row.layout, row.kind, f"{row.address:08x}")
        entry = reservations.get(key)
        expected = {
            "layout": row.layout,
            "kind": row.kind,
            "address": f"{row.address:08x}",
            "name": row.name,
            "former": list(row.former),
        }
        if (
            entry is None
            or {name: value for name, value in entry.items() if name != "reason"} != expected
        ):
            issues.append(
                Issue(
                    "names",
                    PATH.as_posix(),
                    row.name,
                    "the inactive name lacks its exact permanent reservation owner",
                )
            )
        consumed.add(key)
    for key in reservations.keys() - consumed:
        issues.append(
            Issue(
                "names",
                repo.OWNER_CONFIG.as_posix(),
                str(reservations[key]["name"]),
                "the inactive reservation is absent or has an active owner",
            )
        )
    return issues


def write(rows: Iterable[Row], root: Path = repo.ROOT) -> None:
    store.write(root, {PATH: render(rows)})


def words(text: str) -> set[str]:
    return set(WORD.findall(text.lower()))


def domain_dictionary(model: Model, root: Path = repo.ROOT) -> set[str]:
    """Words that a generated name must not contain: the domain word list and
    the words of semantic names, entity slugs, signal titles, and editor
    table names."""
    found: set[str] = set()
    for raw_line in (root / DOMAIN).read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if line:
            found |= words(line)
    for meaning in model.meanings:
        if meaning.semantic and meaning.name is not None:
            found |= words(meaning.name)
    for entity in model.entities.values():
        found |= words(entity.slug)
        if entity.kind == "signal":
            found |= words(str(entity.props.get("title", "")))
    for meaning in model.meanings:
        for props in (meaning.props, *(symbol.props for symbol in meaning.symbols.values())):
            editor = props.get("editor")
            if isinstance(editor, dict):
                found |= words(str(editor.get("name", "")))
    return found


class Taken:
    """Current and former names with a nearest-neighbour query under the
    Damerau-Levenshtein distance."""

    def __init__(self, names: Iterable[str]) -> None:
        self.names = set(names)
        self._list = sorted(self.names)

    def add(self, name: str) -> None:
        if name not in self.names:
            self.names.add(name)
            self._list.append(name)

    def near(self, name: str, distance: int = 2) -> str | None:
        if name in self.names:
            return name
        from rapidfuzz import process  # noqa: PLC0415
        from rapidfuzz.distance import DamerauLevenshtein  # noqa: PLC0415

        found = process.extractOne(
            name, self._list, scorer=DamerauLevenshtein.distance, score_cutoff=distance
        )
        return str(found[0]) if found is not None else None


def rejection(candidate: str, taken: Taken, domain: set[str]) -> str | None:
    """Why a candidate fails the rules of section 5.4, or None."""
    if not vocab.GENERATED_NAME.fullmatch(candidate):
        return "grammar"
    for word in candidate.split("-"):
        if HEX_WORD.fullmatch(word):
            return f"hexadecimal word {word}"
        if word in domain:
            return f"domain word {word}"
    near = taken.near(candidate)
    if near is not None:
        return f"within distance 2 of {near}"
    return None


def draw(
    taken: Taken,
    domain: set[str],
    attempts: int,
    rand: random.Random | None = None,
) -> str:
    """A generated name that passes every rule; it joins `taken`."""
    import coolname  # noqa: PLC0415

    generator = rand if rand is not None else random.SystemRandom()
    coolname.replace_random(generator)
    for _ in range(attempts):
        candidate = str(coolname.generate_slug(2))
        if rejection(candidate, taken, domain) is None:
            taken.add(candidate)
            return candidate
    raise repo.KbError(f"no generated name passed the rules in {attempts} attempts")


def assign(model: Model, rows: Iterable[Row]) -> None:
    """Give every symbol and meaning its name: the semantic name of the meaning,
    or the generated name of the symbol from its file or else from `rows`."""
    by_key = {row.key: row for row in rows}
    for symbol in model.symbols.values():
        named = model.file_names.get(symbol.key)
        if named is not None:
            symbol.generated, symbol.former = named[0], named[1]
            continue
        row = by_key.get((symbol.layout, symbol.kind, symbol.address))
        symbol.generated = row.name if row is not None else None
        symbol.former = row.former if row is not None else ()
    for meaning in model.meanings:
        if not meaning.semantic:
            home = meaning.home_symbol
            meaning.name = home.generated if home is not None else None
        for symbol in meaning.symbols.values():
            symbol.name = meaning.name if meaning.semantic else symbol.generated


def missing(model: Model, rows: Iterable[Row]) -> list[SymbolKey]:
    """Symbols of unnamed meanings that have no generated name."""
    known = {row.key for row in rows}
    known.update(
        (key.layout, key.kind, key.address)
        for key, (name, _, _) in model.file_names.items()
        if name is not None and name
    )
    return sorted(
        symbol.key
        for symbol in model.symbols.values()
        if symbol.meaning is not None
        and not symbol.meaning.semantic
        and (symbol.layout, symbol.kind, symbol.address) not in known
    )


def enroll(
    model: Model,
    rows: list[Row],
    root: Path = repo.ROOT,
    rand: random.Random | None = None,
) -> list[Row]:
    """Draw generated names for the symbols that lack one; returns the new rows."""
    needed = missing(model, rows)
    if not needed:
        return []
    attempts = int(repo.config(root).get("names", {}).get("attempts", 1000))
    domain = domain_dictionary(model, root)
    taken = Taken(reserved(model, rows))
    added = [
        Row(key.layout, key.kind, key.address, draw(taken, domain, attempts, rand))
        for key in needed
    ]
    assign(model, rows + added)
    return added


def reserved(model: Model, rows: Iterable[Row]) -> set[str]:
    """Every current and former name of any kind."""
    found = {row.name for row in rows}
    for row in rows:
        found.update(row.former)
    for name, former, _ in model.file_names.values():
        if name is not None and name:
            found.add(name)
        found.update(former)
    for meaning in model.meanings:
        if meaning.semantic and meaning.name is not None:
            found.add(meaning.name)
            found.update(name for name, _, _ in meaning.other_names)
    for entity in model.entities.values():
        found.add(entity.slug)
    for kind, name, document, _ in retirement.records(model):
        found.update(retirement.aliases(kind, name, document))
    return found
