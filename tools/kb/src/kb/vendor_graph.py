"""Pure Memgraph loader for the external vendor vocabulary (`:VendorEntry`, `:VendorFact`)."""

from __future__ import annotations

import contextlib
import csv
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from neo4j.exceptions import Neo4jError

from kb import repo

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from contextlib import AbstractContextManager

ROOT_PATH = repo.ROOT
ROOT = str(ROOT_PATH)
CATALOG = str(ROOT_PATH / "refs" / "vendor" / "catalog.csv")
FACTS = str(ROOT_PATH / "refs" / "vendor" / "facts.csv")

ORIGINS = {"factory", "patch", "unknown"}
KINDS = {"const", "unit", "axis", "geometry", "mechanics", "hardware", "gap", "hypothesis"}


class _Result(Protocol):
    def single(self) -> Mapping[str, object]: ...
    def __iter__(self) -> Iterator[Mapping[str, object]]: ...


class _Transaction(Protocol):
    def run(self, query: str, /, **params: object) -> _Result: ...
    def commit(self) -> None: ...


class _Session(Protocol):
    def run(self, query: str, /, **params: object) -> _Result: ...
    def begin_transaction(self) -> AbstractContextManager[_Transaction]: ...


class DriverLike(Protocol):
    def session(self) -> AbstractContextManager[_Session]: ...


def read(path: Path | str) -> list[dict[str, str]]:
    with Path(path).open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def num(text: str) -> int | None:
    """Parse dims as an axis count, matching :Kb:CensusMap; empty means unspecified."""
    return int(text) if text and text.isdigit() else None


def build_entries(family: str, catalog: Path | str = CATALOG) -> list[dict[str, object]]:
    return [
        {
            "vendor": r["vendor"],
            "family": family,
            "name": r["name"],
            "doc": r["doc"],
            "section": r["section"],
            "group": r["group"],
            "dims": num(r["dims"]),
            "axis_x": r["axis_x"],
            "axis_y": r["axis_y"],
            "output": r["output"],
            "origin": r["origin"],
            "level": r["level"],
            "concept": r["concept"],
            "source": r["source"],
            "note": r["note"],
        }
        for r in read(catalog)
    ]


def build_facts(family: str, facts: Path | str = FACTS) -> list[dict[str, str]]:
    return [
        {
            "vendor": r["vendor"],
            "family": family,
            "subject": r["subject"],
            "doc": r["doc"],
            "kind": r["kind"],
            "concept": r["concept"],
            "statement": r["statement"],
            "value": r["value"],
            "units": r["units"],
            "applies_to": r["applies_to"],
            "anchor": r["anchor"],
            "note": r["note"],
        }
        for r in read(facts)
    ]


def check(entries: Sequence[dict[str, object]], facts: Sequence[dict[str, str]]) -> None:
    """Reject failures before loading when the graph could not distinguish them from facts."""
    bad = sorted({str(e["origin"]) for e in entries} - ORIGINS)
    if bad:
        raise repo.KbError(f"catalog.csv: unknown origin: {bad}", code=6)
    bad = sorted({f["kind"] for f in facts} - KINDS)
    if bad:
        raise repo.KbError(f"facts.csv: unknown kind: {bad}", code=6)

    seen: dict[tuple[str, str], int] = {}
    for entry in entries:
        key = (str(entry["vendor"]), str(entry["name"]))
        seen[key] = seen.get(key, 0) + 1
    dup = sorted(k for k, count in seen.items() if count > 1)
    if dup:
        raise repo.KbError(f"catalog.csv: nonunique (vendor, name), {len(dup)}: {dup[:5]}", code=6)

    seen = {}
    for fact in facts:
        key = (fact["vendor"], fact["subject"])
        seen[key] = seen.get(key, 0) + 1
    dup = sorted(k for k, count in seen.items() if count > 1)
    if dup:
        raise repo.KbError(f"facts.csv: nonunique (vendor, subject), {len(dup)}: {dup[:5]}", code=6)


def load(
    driver: DriverLike,
    family: str = "HR",
    catalog: Path | str = CATALOG,
    facts_path: Path | str = FACTS,
) -> dict[str, int]:
    """Load the tracked external vocabulary atomically without creating a connection."""
    entries = build_entries(family, catalog)
    facts = build_facts(family, facts_path)
    check(entries, facts)

    with driver.session() as session:
        for label, props in (
            ("VendorEntry", ("family", "vendor", "name", "concept", "origin")),
            ("VendorFact", ("family", "vendor", "subject", "concept", "kind")),
        ):
            for prop in props:
                with contextlib.suppress(Neo4jError):
                    session.run(f"CREATE INDEX ON :{label}({prop})")

        with session.begin_transaction() as tx:
            tx.run("MATCH (n:VendorEntry {family:$f}) DETACH DELETE n", f=family)
            tx.run("MATCH (n:VendorFact {family:$f}) DETACH DELETE n", f=family)
            tx.run(
                """
                UNWIND $rows AS r
                MERGE (e:VendorEntry {vendor:r.vendor, family:r.family, name:r.name})
                SET e.doc = r.doc, e.section = r.section, e.group = r.group,
                    e.dims = r.dims, e.axis_x = r.axis_x, e.axis_y = r.axis_y,
                    e.output = r.output, e.origin = r.origin, e.level = r.level,
                    e.concept = r.concept, e.source = r.source, e.note = r.note
                """,
                rows=entries,
            )
            tx.run(
                """
                UNWIND $rows AS r
                MERGE (f:VendorFact {vendor:r.vendor, family:r.family, subject:r.subject})
                SET f.doc = r.doc, f.kind = r.kind, f.concept = r.concept,
                    f.statement = r.statement, f.value = r.value, f.units = r.units,
                    f.applies_to = r.applies_to, f.anchor = r.anchor, f.note = r.note
                """,
                rows=facts,
            )
            entry_count = int(
                str(
                    tx.run(
                        "MATCH (e:VendorEntry {family:$f}) RETURN count(e) AS n",
                        f=family,
                    ).single()["n"]
                )
            )
            fact_count = int(
                str(
                    tx.run(
                        "MATCH (f:VendorFact {family:$f}) RETURN count(f) AS n",
                        f=family,
                    ).single()["n"]
                )
            )
            if entry_count != len(entries) or fact_count != len(facts):
                raise repo.KbError(
                    f"vendor vocabulary audit failed: VendorEntry={entry_count}/{len(entries)}, "
                    f"VendorFact={fact_count}/{len(facts)}",
                    code=6,
                )
            tx.commit()
    return {"VendorEntry": entry_count, "VendorFact": fact_count}
